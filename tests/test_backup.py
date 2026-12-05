"""flask backup-db: a consistent copy of the SQLite database, taken while the app runs."""

import os
import sqlite3
import stat
from contextlib import closing

import pytest

from attendqr.extensions import db
from attendqr.models import ActivityLog, AuditChain
from attendqr.services.backup import _BACKUP_NAME
from conftest import post

# backup-db copies SQLite files; other databases use their own tools (pg_dump).
pytestmark = pytest.mark.sqlite_only


def test_backup_contains_the_data(app, data, tmp_path):
    target = tmp_path / 'copy.db'
    result = app.test_cli_runner().invoke(args=['backup-db', '--output', str(target)])
    assert result.exit_code == 0, result.output
    assert 'Backed up the database' in result.output
    # sqlite3's own `with` only commits; closing() closes the file as well.
    with closing(sqlite3.connect(target)) as copy:
        assert copy.execute("SELECT COUNT(*) FROM student").fetchone()[0] == 3
        assert copy.execute("SELECT version_num FROM alembic_version").fetchone()[0]


@pytest.mark.skipif(os.name == 'nt', reason='Windows has no POSIX permission bits; the file inherits the folder ACL')
def test_backup_is_readable_by_the_owner_only(app, data, tmp_path):
    target = tmp_path / 'private' / 'copy.db'
    result = app.test_cli_runner().invoke(args=['backup-db', '--output', str(target)])
    assert result.exit_code == 0, result.output
    assert stat.S_IMODE(target.stat().st_mode) == 0o600
    assert stat.S_IMODE(target.parent.stat().st_mode) == 0o700


def test_backup_never_overwrites_a_file(app, tmp_path):
    target = tmp_path / 'copy.db'
    target.write_text('keep me')
    result = app.test_cli_runner().invoke(args=['backup-db', '--output', str(target)])
    assert result.exit_code != 0 and 'already exists' in result.output
    assert target.read_text() == 'keep me'


def test_default_backups_are_named_by_time_and_pruned(app, monkeypatch, tmp_path):
    monkeypatch.setattr('attendqr.services.backup.default_backup_dir', lambda: str(tmp_path / 'backups'))
    folder = tmp_path / 'backups'
    folder.mkdir()
    for stamp in ('20260101-080000', '20260102-080000', '20260103-080000'):
        (folder / f'attendance-{stamp}.db').write_bytes(b'')
    (folder / 'notes.txt').write_text('not a backup')

    result = app.test_cli_runner().invoke(args=['backup-db', '--keep', '2'])
    assert result.exit_code == 0, result.output
    names = sorted(os.listdir(folder))
    backups = [name for name in names if _BACKUP_NAME.fullmatch(name)]
    assert len(backups) == 2 and 'attendance-20260103-080000.db' in backups
    assert 'notes.txt' in names


def test_backup_holds_the_activity_log_head_to_check_against_later(app, data, client_for, tmp_path):
    """Cutting off the newest log entries with the head cannot be seen in the database alone;
    a backup taken before shows it."""
    client = client_for(data.principal)
    for n in range(3):
        post(client, '/semesters', {'name': f'Extra {n}', 'department_id': data.mca_id})
    head = db.session.get(AuditChain, 1)
    target = tmp_path / 'copy.db'

    result = app.test_cli_runner().invoke(args=['backup-db', '--output', str(target)])
    assert result.exit_code == 0 and f'{head.last_seq}:{head.last_hash}' in result.output, result.output
    result = app.test_cli_runner().invoke(args=['verify-audit', '--head', str(target)])
    assert result.exit_code == 0 and 'intact' in result.output, result.output

    newest, previous = ActivityLog.query.order_by(ActivityLog.chain_seq.desc()).limit(2).all()
    head.last_seq, head.last_hash = previous.chain_seq, previous.entry_hash
    db.session.delete(newest)
    db.session.commit()

    result = app.test_cli_runner().invoke(args=['verify-audit', '--head', str(target)])
    assert result.exit_code == 1 and 'newest entries were removed since' in result.output


def test_verify_audit_says_when_a_file_is_not_a_backup(app, tmp_path):
    target = tmp_path / 'notes.db'
    target.write_text('not a database')
    result = app.test_cli_runner().invoke(args=['verify-audit', '--head', str(target)])
    assert result.exit_code != 0 and 'Cannot read the activity log head' in result.output
