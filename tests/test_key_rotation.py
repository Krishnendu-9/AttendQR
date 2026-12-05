"""flask rotate-secret-key: a new SECRET_KEY, with the old one kept only to read what it wrote."""

import pytest
from flask import Flask
from test_two_factor import code, enable, password_step

from attendqr.extensions import db
from attendqr.models import ActivityLog, AuditChain, User
from attendqr.security import configure_secret_key
from attendqr.services import two_factor
from attendqr.services.audit import _key_for, entry_digest, verify_chain
from attendqr.utils import utc_now
from conftest import post


@pytest.fixture
def key_file(app, tmp_path):
    """The app's key as if generated in the instance folder (the default), in a folder of the test's own."""
    path = tmp_path / 'keys' / 'secret_key'
    path.parent.mkdir()
    path.write_text(app.config['SECRET_KEY'])
    app.config.update(SECRET_KEY_FILE=str(path), SECRET_KEY_FROM_FILE=True)
    return path


def rotate(app):
    result = app.test_cli_runner().invoke(args=['rotate-secret-key', '--yes'])
    assert result.exit_code == 0, result.output
    return result


def logged_actions(client, data, prefix, count=2):
    for n in range(count):
        post(client, '/semesters', {'name': f'{prefix} {n}', 'department_id': data.mca_id})


def test_rotation_replaces_the_key_and_keeps_the_old_one_beside_it(app, data, key_file):
    old_key = app.config['SECRET_KEY']
    result = rotate(app)

    new_key = key_file.read_text()
    assert new_key != old_key and len(new_key) == 64 and app.config['SECRET_KEY'] == new_key
    assert (key_file.parent / 'old_secret_keys').read_text().split() == [old_key]
    assert app.config['OLD_SECRET_KEYS'] == [old_key]
    assert 'old_secret_keys' in result.output

    entry = ActivityLog.query.filter_by(action='secret_key_rotated').one()
    assert entry.entry_hash and 'signed out' in entry.description  # sealed, under the new key
    assert verify_chain().ok


def test_a_second_rotation_keeps_every_old_key_in_order(app, data, key_file):
    first = app.config['SECRET_KEY']
    rotate(app)
    second = app.config['SECRET_KEY']
    rotate(app)
    assert (key_file.parent / 'old_secret_keys').read_text().split() == [first, second]
    assert verify_chain().ok


def test_two_step_sign_in_keeps_working_after_a_rotation(app, data, client_for, key_file):
    secret, _ = enable(client_for(data.teacher), data.teacher)
    old_stored = User.query.filter_by(username=data.teacher).one().totp_secret

    result = rotate(app)
    assert 'Re-encrypted 1 two-step secret(s)' in result.output

    stored = User.query.filter_by(username=data.teacher).one().totp_secret
    assert stored != old_stored
    app.config['OLD_SECRET_KEYS'] = []  # re-encrypted: the new key alone reads it
    assert two_factor.decrypt_secret(stored) == secret

    client, _ = password_step(app, data.teacher)
    assert post(client, '/login/two-step', {'code': code(secret, 1)}).status_code == 302
    assert client.get('/').status_code == 200


def test_a_secret_written_under_the_old_key_is_still_read(app, data, client_for, key_file):
    """A server still running the old key may write one after the rotation re-encrypted the rest."""
    secret, _ = enable(client_for(data.teacher), data.teacher)
    old_key = app.config['SECRET_KEY']
    stored_under_old_key = User.query.filter_by(username=data.teacher).one().totp_secret
    rotate(app)

    assert app.config['OLD_SECRET_KEYS'] == [old_key]
    assert two_factor.decrypt_secret(stored_under_old_key) == secret


def test_a_rotation_signs_everyone_out(app, data, client_for, key_file):
    client = client_for(data.principal)
    assert client.get('/').status_code == 200
    rotate(app)
    response = client.get('/')
    assert response.status_code == 302 and '/login' in response.headers['Location']


def test_the_activity_log_verifies_across_a_rotation(app, data, client_for, key_file):
    logged_actions(client_for(data.principal), data, 'Before')
    rotate(app)
    logged_actions(client_for(data.principal), data, 'After')

    check = verify_chain()
    assert check.ok and check.unsealed == 0

    app.config['OLD_SECRET_KEYS'] = []  # without the old key, the entries it sealed cannot be checked
    assert not verify_chain().ok


def test_a_replaced_key_cannot_add_entries_after_the_rotation(app, data, client_for, key_file):
    """A leaked old key could compute valid-looking hashes; the chain refuses it after a newer key sealed."""
    old_key = app.config['SECRET_KEY']
    rotate(app)
    logged_actions(client_for(data.principal), data, 'After', count=1)

    head = db.session.get(AuditChain, 1)
    forged = ActivityLog(
        actor_username='intruder',
        action='attendance_marked_manually',
        description='Forged with the old key.',
        created_at=utc_now(),
    )
    db.session.add(forged)
    db.session.flush()
    forged.chain_seq = head.last_seq + 1
    forged.entry_hash = entry_digest(head.last_hash, forged.chain_seq, forged, _key_for(old_key))
    head.last_seq, head.last_hash = forged.chain_seq, forged.entry_hash
    db.session.commit()

    problems = verify_chain().problems
    assert any(f'Entry {forged.chain_seq}' in problem and 'changed' in problem for problem in problems)


def test_a_key_from_the_environment_is_rotated_there(app, data):
    result = app.test_cli_runner().invoke(args=['rotate-secret-key', '--yes'])
    assert result.exit_code != 0 and 'OLD_SECRET_KEYS' in result.output
    assert not ActivityLog.query.filter_by(action='secret_key_rotated').count()


def test_reencrypt_only_moves_secrets_to_a_key_changed_by_hand(app, data, client_for):
    """SECRET_KEY set in the environment: the old value goes to OLD_SECRET_KEYS, then --reencrypt-only."""
    secret, _ = enable(client_for(data.teacher), data.teacher)
    old_key = app.config['SECRET_KEY']
    app.config.update(SECRET_KEY='a-new-key-set-by-hand-' + 'y' * 40, OLD_SECRET_KEYS=[old_key])

    result = app.test_cli_runner().invoke(args=['rotate-secret-key', '--reencrypt-only'])
    assert result.exit_code == 0 and 'Re-encrypted 1' in result.output, result.output

    app.config['OLD_SECRET_KEYS'] = []
    assert two_factor.decrypt_secret(User.query.filter_by(username=data.teacher).one().totp_secret) == secret


def test_reencrypt_only_reports_secrets_no_key_opens(app, data, client_for):
    enable(client_for(data.teacher), data.teacher)
    app.config.update(SECRET_KEY='unrelated-' + 'z' * 50, OLD_SECRET_KEYS=[])
    result = app.test_cli_runner().invoke(args=['rotate-secret-key', '--reencrypt-only'])
    assert result.exit_code == 0 and 'could not be read with any known key' in result.output


def test_rotation_asks_before_signing_everyone_out(app, data, key_file):
    old_key = app.config['SECRET_KEY']
    result = app.test_cli_runner().invoke(args=['rotate-secret-key'], input='n\n')
    assert result.exit_code != 0 and 'Stop the app first' in result.output
    assert key_file.read_text() == old_key


# ── Where old keys come from ─────────────────────────────────


def _bare_app(tmp_path, **config):
    app = Flask(__name__, instance_path=str(tmp_path))
    app.config.update(config)
    return app


def test_old_keys_are_read_from_the_file_a_rotation_wrote(tmp_path):
    (tmp_path / 'secret_key').write_text('k' * 64)
    (tmp_path / 'old_secret_keys').write_text('first\nsecond\n\n')
    app = _bare_app(tmp_path, SECRET_KEY=None)
    configure_secret_key(app)
    assert app.config['SECRET_KEY'] == 'k' * 64 and app.config['SECRET_KEY_FROM_FILE']
    assert app.config['OLD_SECRET_KEYS'] == ['first', 'second']


def test_old_keys_from_the_environment_come_first_and_never_include_the_current_key(tmp_path):
    (tmp_path / 'old_secret_keys').write_text('from-the-file\n')
    current = 'a-long-random-value-from-the-environment'
    app = _bare_app(tmp_path, SECRET_KEY=current, OLD_SECRET_KEYS=('older', current, 'older'))
    configure_secret_key(app)
    assert app.config['OLD_SECRET_KEYS'] == ['older'] and not app.config['SECRET_KEY_FROM_FILE']


def test_nothing_new_is_signed_with_an_old_key(app, data, client_for):
    """Sessions use SECRET_KEY alone: a cookie signed with a replaced key is not a session."""
    client = client_for(data.principal)
    old_key = app.config['SECRET_KEY']
    app.config.update(SECRET_KEY='replacement-' + 'q' * 50, OLD_SECRET_KEYS=[old_key])
    assert app.config.get('SECRET_KEY_FALLBACKS') is None  # Flask's own fallbacks would accept it
    assert client.get('/').status_code == 302
