"""Replacing SECRET_KEY without losing what depends on it: `flask rotate-secret-key`.

Everything signed or encrypted with SECRET_KEY reacts differently to a new key:

- Sessions and QR tokens use only the current key, so a rotation signs everyone out and a QR
  code on screen is replaced within seconds. After a rotation forced by a leaked key, the old
  key must not still sign people in or hand out scan grants.
- Two-step secrets are re-encrypted under the new key here. Any left behind (a server still
  running the old key wrote one) are read with the old key, which stays in OLD_SECRET_KEYS.
- The activity log keeps the hashes it was sealed with. The old key stays to verify them;
  new entries are sealed with the new key (services/audit.py).

The rotation itself is logged and sealed with the new key. The old key is written down first,
so a failure at any later step leaves it usable.
"""

import os
import secrets

from flask import current_app

from ..extensions import db
from ..models import ActivityLog, User
from ..security import old_secret_keys_path, secret_key_path
from ..utils import utc_now
from . import two_factor
from .audit import seal_pending


class RotationError(RuntimeError):
    """A rotation that cannot be done here; the message says what to do instead."""


ENVIRONMENT_KEY_MESSAGE = (
    "SECRET_KEY is set in the environment (.env or the server), so rotate it there: add its value to the end of "
    "OLD_SECRET_KEYS (comma-separated, oldest first), set a new SECRET_KEY, restart the app, then run "
    "`flask rotate-secret-key --reencrypt-only`."
)


def _write_private(path, text):
    """Replace `path` with `text` at once, readable by the server's account only."""
    temporary = f'{path}.new'
    fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(text)
    os.replace(temporary, path)


def reencrypt_two_step_secrets():
    """Re-encrypt every stored two-step secret under the current key and commit. Returns (done, unreadable)."""
    users = User.query.filter(db.or_(User.totp_secret.isnot(None), User.totp_pending_secret.isnot(None))).all()
    result = two_factor.reencrypt_secrets(users)
    db.session.commit()
    return result


def rotate_secret_key():
    """Replace the generated key in the instance folder with a new one. Returns (re-encrypted, unreadable)."""
    config = current_app.config
    if not config.get('SECRET_KEY_FROM_FILE'):
        raise RotationError(ENVIRONMENT_KEY_MESSAGE)

    replaced = config['SECRET_KEY']
    old_keys = [*(config.get('OLD_SECRET_KEYS') or ()), replaced]
    new_key = secrets.token_hex(32)
    _write_private(old_secret_keys_path(current_app), ''.join(f'{key}\n' for key in old_keys))
    _write_private(secret_key_path(current_app), new_key)
    config['SECRET_KEY'], config['OLD_SECRET_KEYS'] = new_key, old_keys

    done, unreadable = reencrypt_two_step_secrets()
    db.session.add(
        ActivityLog(
            actor_username='System',
            action='secret_key_rotated',
            created_at=utc_now(),
            description=f"Replaced the secret key (now {len(old_keys)} old key(s) kept to read older records); "
            f"re-encrypted {done} two-step secret(s). Everyone was signed out.",
        )
    )
    db.session.commit()
    seal_pending()  # outside a request nothing seals on its own; this entry is the first under the new key
    return done, unreadable
