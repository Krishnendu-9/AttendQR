"""Database setup: Alembic migrations and the first Principal."""

import os
import secrets

from flask import current_app
from flask_migrate import upgrade
from sqlalchemy.exc import IntegrityError
from werkzeug.security import check_password_hash, generate_password_hash

from .extensions import db
from .models import User
from .utils import normalize_email

# Published in earlier versions of .env.example and the README, so never used as a real password.
PLACEHOLDER_PRINCIPAL_PASSWORDS = frozenset({'ChangeMe123!'})
INITIAL_PASSWORD_FILENAME = 'initial_principal_password'  # noqa: S105 - a file name, not a password


def prepare_database():
    """Bring the database to the latest schema and make sure a Principal exists."""
    upgrade()
    db.session.remove()
    ensure_default_principal()
    discard_used_initial_password()


def _has_accounts():
    return db.session.query(User.query.exists()).scalar()


def ensure_default_principal():
    if _has_accounts():
        return
    email = normalize_email(current_app.config['DEFAULT_PRINCIPAL_EMAIL'])
    password, write_file = initial_principal_password()
    account = User(
        username=email,
        password=generate_password_hash(password),
        role='principal',
        is_active=True,
        # Whoever set up the server knows this password, so the Principal must replace it.
        must_change_password=True,
    )
    db.session.add(account)
    try:
        db.session.commit()
    except IntegrityError:
        # Several worker processes starting together: another one created the account
        # first. Its password file is the right one, so leave the file alone.
        db.session.rollback()
        current_app.logger.info("The initial Principal account was created by another process.")
        return

    password_file = None
    if write_file:
        # Written only after the account exists, so a process that lost the race above
        # can never replace the file with a password that no account has.
        try:
            password_file = write_initial_password_file(password)
        except OSError:
            # Without the file nobody could log in; remove the account so the next start retries.
            db.session.delete(account)
            db.session.commit()
            raise
    source = f"the one-time password in {password_file}" if password_file else "DEFAULT_PRINCIPAL_PASSWORD"
    current_app.logger.warning(
        "Created the initial Principal account %s with %s; it must be changed at first login.",
        email,
        source,
    )


# ── First Principal password ─────────────────────────────────


def initial_password_path():
    return current_app.config.get('INITIAL_PRINCIPAL_PASSWORD_FILE') or os.path.join(
        current_app.instance_path,
        INITIAL_PASSWORD_FILENAME,
    )


def _configured_principal_password():
    """DEFAULT_PRINCIPAL_PASSWORD, unless it is empty or the published placeholder."""
    configured = current_app.config.get('DEFAULT_PRINCIPAL_PASSWORD') or ''
    if configured in PLACEHOLDER_PRINCIPAL_PASSWORDS:
        current_app.logger.warning("Ignoring DEFAULT_PRINCIPAL_PASSWORD: it is a published placeholder.")
        return None
    return configured if configured.strip() else None


def initial_principal_password():
    """Return (password, write_file): the configured password and False, or a new random one and True.

    Call write_initial_password_file() once the account using it is committed.
    """
    configured = _configured_principal_password()
    if configured:
        return configured, False
    return secrets.token_urlsafe(18), True


def write_initial_password_file(password):
    """Write the generated first password and return the file's path.

    Only the path is ever logged. The file is readable by the app's user only
    (on Windows it inherits the instance folder's permissions).
    """
    path = initial_password_path()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w', encoding='utf-8') as handle:
        handle.write(f"{password}\n")
    os.chmod(path, 0o600)  # The mode given to os.open does not apply to a file that already existed.
    return path


def discard_used_initial_password():
    """Delete the generated password file once it no longer opens any account. Returns True if deleted."""
    path = initial_password_path()
    try:
        with open(path, encoding='utf-8') as handle:
            password = handle.read().strip()
    except FileNotFoundError:
        return False
    waiting = User.query.filter_by(role='principal', must_change_password=True).all()
    if password and any(check_password_hash(account.password, password) for account in waiting):
        return False
    os.remove(path)
    current_app.logger.warning("Deleted %s: the initial Principal password has been replaced.", path)
    return True
