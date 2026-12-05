"""The activity log: writing entries (log_activity), and the hash chain that makes it tamper-evident.

Every activity log entry is sealed into a hash chain: its hash is an HMAC, keyed with a
key derived from SECRET_KEY, over the entry and the previous entry's hash. Changing or
deleting a sealed entry breaks the chain from that point, and without the key (which is
not in the database) nobody can compute a valid replacement. `flask verify-audit`
walks the chain.

- Entries are sealed right after the request that wrote them, in a short transaction that
  first locks the one-row audit_chain table, so concurrent requests extend the chain one at a
  time. The chain follows sealing order (chain_seq), not row ids.
- The two columns a foreign key may set to NULL on its own (the actor's account and the
  department, when those are deleted) are not hashed; the actor's username is.
- Removing the newest entries and rewinding audit_chain to match is undetectable from the
  database alone. A head recorded earlier shows it: every SQLite backup holds the head of
  its moment (`flask backup-db` prints it), and `flask verify-audit --head` compares the
  live chain with a backup file or a SEQ:HASH value kept elsewhere.
"""

import hashlib
import hmac
import json
import re
import sqlite3
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path

from flask import current_app, g, has_request_context
from flask_login import current_user
from sqlalchemy import event
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from ..extensions import db
from ..models import ActivityLog, AuditChain
from ..security import secret_keys
from ..utils import utc_now

# ── Writing entries ──────────────────────────────────────────

SIGN_IN_ATTEMPT_ACTOR = 'Sign-in attempt'


# A bound, not a column limit: the longest entries (names, a session title and a 200-character
# reason) stay far below it, so the reason at the end is always kept.
MAX_ACTIVITY_DESCRIPTION = 2000


def log_activity(action, description, target_type=None, target_id=None, department_id=None, anonymous_actor='System'):
    authenticated = current_user.is_authenticated
    db.session.add(
        ActivityLog(
            actor_user_id=current_user.id if authenticated else None,
            actor_username=current_user.username if authenticated else anonymous_actor,
            department_id=department_id,
            action=action,
            target_type=target_type,
            target_id=target_id,
            description=description[:MAX_ACTIVITY_DESCRIPTION],
            created_at=utc_now(),
        )
    )


GENESIS = ''


def _key_for(secret_key):
    return hmac.new(str(secret_key).encode(), b'attendqr-audit-chain', hashlib.sha256).digest()


def _key():
    """The key new entries are sealed with: from the current SECRET_KEY."""
    return _key_for(current_app.config['SECRET_KEY'])


def _keys():
    """The keys entries may have been sealed with, oldest first: OLD_SECRET_KEYS, then SECRET_KEY."""
    return [_key_for(secret_key) for secret_key in secret_keys()]


def entry_digest(previous_hash, seq, entry, key=None):
    payload = json.dumps(
        [
            seq,
            entry.actor_username,
            entry.action,
            entry.target_type,
            entry.target_id,
            entry.description,
            entry.created_at.isoformat(timespec='microseconds') if entry.created_at else None,
        ],
        ensure_ascii=False,
        separators=(',', ':'),
    )
    message = f'{previous_hash}\n{payload}'.encode()
    return hmac.new(key or _key(), message, hashlib.sha256).hexdigest()


# ── Sealing after each request ───────────────────────────────
# A request seals only entries it has committed, and only when it has nothing else
# flushed or pending: sealing commits, and must never commit a view's half-done work.
# Entries it skips are sealed by the next request that seals (all pending ones go together).


@event.listens_for(Session, 'after_flush')
def _after_flush(session, flush_context):
    if not has_request_context():
        return
    g.audit_uncommitted = True
    if any(isinstance(obj, ActivityLog) for obj in session.new):
        g.audit_written = True


@event.listens_for(Session, 'after_commit')
def _after_commit(session):
    if not has_request_context():
        return
    g.audit_uncommitted = False
    if g.pop('audit_written', False):
        g.audit_pending = True


@event.listens_for(Session, 'after_rollback')
def _after_rollback(session):
    if has_request_context():
        g.audit_uncommitted = False
        g.pop('audit_written', None)


def init_app(app):
    @app.after_request
    def seal_audit_log(response):
        session = db.session
        if (
            g.pop('audit_pending', False)
            and not g.get('audit_uncommitted')
            and not (session.new or session.dirty or session.deleted)
        ):
            try:
                seal_pending()
            except SQLAlchemyError:
                session.rollback()
                app.logger.exception("Could not seal the activity log; the next request will try again.")
        return response


def _has_sealed_entries():
    return db.session.query(ActivityLog.query.filter(ActivityLog.chain_seq.isnot(None)).exists()).scalar()


def _chain_head():
    """The head row, started afresh if it is missing and nothing was ever sealed (as after a reset that
    deleted every row), or None. With sealed entries it is never recreated: its loss is for verify_chain
    to report, since a new head would hide that the newest entries can no longer be checked."""
    head = db.session.get(AuditChain, 1)
    if head is None and not _has_sealed_entries():
        head = AuditChain(id=1, last_seq=0, last_hash=GENESIS)
        db.session.add(head)
        db.session.flush()
    return head


def seal_pending():
    """Seal every entry that has no hash yet, in id order. Returns how many were sealed. Commits."""
    head = _chain_head()
    if head is None:
        return 0
    # Taking the row lock first serialises sealers (SQLite: the write lock; PostgreSQL: the row).
    db.session.execute(db.update(AuditChain).where(AuditChain.id == 1).values(last_seq=AuditChain.last_seq))
    db.session.refresh(head)
    pending = ActivityLog.query.filter(ActivityLog.entry_hash.is_(None)).order_by(ActivityLog.id).all()
    if not pending:
        db.session.commit()
        return 0
    key = _key()
    seq, previous = head.last_seq, head.last_hash
    for entry in pending:
        seq += 1
        previous = entry_digest(previous, seq, entry, key)
        entry.chain_seq, entry.entry_hash = seq, previous
    head.last_seq, head.last_hash = seq, previous
    db.session.commit()
    return len(pending)


@dataclass
class ChainCheck:
    entries: int = 0
    unsealed: int = 0
    head_seq: int = 0
    head_hash: str = ''
    problems: list = field(default_factory=list)

    @property
    def ok(self):
        return not self.problems


def verify_chain(max_problems=20, recorded_head=None):
    """Recompute the whole chain. Unsealed entries are counted, not trusted.

    recorded_head: (seq, hash) from earlier (read_head()); the chain must still hold that entry
    unchanged, which catches the newest entries being cut off together with the head.
    """
    check = _walk_chain(max_problems)
    if recorded_head is not None:
        check.problems.extend(recorded_head_problems(*recorded_head))
    return check


def _walk_chain(max_problems):
    check = ChainCheck()
    head = db.session.get(AuditChain, 1)
    check.head_seq, check.head_hash = (head.last_seq, head.last_hash) if head else (0, GENESIS)
    check.unsealed = ActivityLog.query.filter(ActivityLog.entry_hash.is_(None)).count()
    if head is None:
        # Without it nothing is sealed, so "intact" would only mean that nothing was checked.
        if _has_sealed_entries():
            check.problems.append(
                "The chain's head record is missing, so new entries are not sealed and the "
                "newest sealed ones cannot be checked: it was deleted."
            )
            return check
        if check.unsealed:
            check.problems.append(
                "The chain's head record is missing, so no entry has been sealed. Nothing was "
                "sealed before, so `flask verify-audit --seal` starts the chain."
            )

    keys = _keys()
    generation = 0  # index in `keys` of the newest key that has sealed an entry so far
    expected_seq, previous = 0, GENESIS
    for entry in (
        ActivityLog.query.filter(ActivityLog.chain_seq.isnot(None)).order_by(ActivityLog.chain_seq).yield_per(500)
    ):
        expected_seq += 1
        check.entries += 1
        if entry.chain_seq != expected_seq:
            check.problems.append(
                f"Entries {expected_seq} to {entry.chain_seq - 1} of the chain are missing (deleted)."
            )
            expected_seq = entry.chain_seq
        # An entry may be sealed with the key of its time or a newer one, never an older one: once a
        # newer key has sealed, a replaced (perhaps leaked) key cannot add or rewrite what follows.
        sealed_by = next(
            (
                index
                for index in range(generation, len(keys))
                if hmac.compare_digest(
                    entry_digest(previous, entry.chain_seq, entry, keys[index]), entry.entry_hash or ''
                )
            ),
            None,
        )
        if sealed_by is None:
            check.problems.append(
                f"Entry {entry.chain_seq} (log id {entry.id}, '{entry.action}') was changed after it was sealed."
            )
        else:
            generation = sealed_by
        previous = entry.entry_hash or ''
        if len(check.problems) >= max_problems:
            break
    if check.ok and (expected_seq, previous) != (check.head_seq, check.head_hash):
        check.problems.append(
            f"The chain ends at entry {expected_seq} but the head records entry {check.head_seq}: "
            "the newest entries were removed, or the head was changed."
        )
    return check


# ── A head recorded earlier ──────────────────────────────────


class HeadError(ValueError):
    """A recorded head that cannot be read; the message says why."""


_HEAD_VALUE = re.compile(r'^(\d+):([0-9a-f]{64})$')


def format_head(seq, head_hash):
    """The head as `verify-audit --head` takes it."""
    return f'{seq}:{head_hash}'


def backup_head(path):
    """(seq, hash) of the chain's head in a SQLite backup, read without changing the file."""
    try:
        uri = Path(path).resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(uri, uri=True)) as backup:
            row = backup.execute("SELECT last_seq, last_hash FROM audit_chain WHERE id = 1").fetchone()
    except sqlite3.Error as exc:
        raise HeadError(f"Cannot read the activity log head from {path}: {exc}.") from None
    # No head row: nothing had been sealed when the backup was taken.
    return (int(row[0]), row[1]) if row else (0, GENESIS)


def read_head(value):
    """(seq, hash) from SEQ:HASH (as backup-db and verify-audit print it) or from a SQLite backup file."""
    match = _HEAD_VALUE.fullmatch(value.strip().lower())
    if match:
        return int(match[1]), match[2]
    if not Path(value).is_file():
        raise HeadError(f"{value!r} is neither SEQ:HASH (as backup-db prints it) nor a backup file.")
    return backup_head(value)


def recorded_head_problems(seq, head_hash):
    """What a head recorded earlier shows about the chain now: nothing if that entry is still there, unchanged."""
    if seq == 0:
        return []  # recorded before anything was sealed
    entry = ActivityLog.query.filter(ActivityLog.chain_seq == seq).first()
    if entry is None:
        return [
            (
                f"Entry {seq}, the newest when the head was recorded, is no longer in the chain: "
                "the newest entries were removed since."
            )
        ]
    if not hmac.compare_digest(entry.entry_hash or '', head_hash):
        return [f"Entry {seq} differs from the head recorded earlier: the chain was rewritten from there or before."]
    return []
