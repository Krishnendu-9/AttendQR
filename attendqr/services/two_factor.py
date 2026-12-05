"""Two-step sign-in for staff: a 6-digit code from an authenticator app (TOTP, RFC 6238).

Works with any authenticator: Google, Microsoft, Zoho, 2FAS, Aegis, password managers.

- Setup: a new secret waits in totp_pending_secret, shown as a QR code, until the user
  types a code from their app. Only then does it become totp_secret, so a half-finished
  setup never locks anyone out.
- A code is accepted for its 30-second step and one step either side (clock drift),
  and each step only once (totp_last_step), so a code seen over a shoulder cannot be reused.
- Ten single-use recovery codes, stored as SHA-256 hashes (they are random, so a fast
  hash is enough), for a lost phone.
- TOTP_REQUIRED_ROLES (default: Principal and HOD) must set it up before using the app;
  other staff may turn it on. Students never use it.
- Secrets are stored encrypted with Fernet (AES with an HMAC), under a key derived from
  SECRET_KEY, which is not in the database. A copy of the database alone cannot produce codes.
  Secrets written under a key that `flask rotate-secret-key` replaced are still read with it
  (OLD_SECRET_KEYS), and the rotation re-encrypts them all under the new one. A key that is
  simply lost makes them unreadable: those accounts sign in with a recovery code, or the
  Principal resets their two-step sign-in.
"""

import base64
import hashlib
import hmac
import json
import re
import secrets
import time

import pyotp
from cryptography.fernet import Fernet, InvalidToken, MultiFernet
from flask import current_app
from pyotp.totp import TOTP

from ..models import STAFF_ROLES
from ..security import TEMPORARY_PASSWORD_ALPHABET, secret_keys
from ..utils import utc_now

STEP_SECONDS = 30
RECOVERY_CODE_COUNT = 10
# Kept in step with migrations/versions/0016_encrypt_totp_secrets.py, which encrypts existing secrets.
SECRET_KEY_PURPOSE = b'attendqr-totp-secrets'


def is_required(user):
    return user.role in current_app.config['TOTP_REQUIRED_ROLES']


def can_use(user):
    return user.role in STAFF_ROLES


def is_enabled(user):
    return bool(user.totp_secret)


# ── Encryption at rest ───────────────────────────────────────


def _fernet_for(secret_key):
    key = hmac.new(str(secret_key).encode(), SECRET_KEY_PURPOSE, hashlib.sha256).digest()
    return Fernet(base64.urlsafe_b64encode(key))


def _fernet():
    """Encrypts under the current SECRET_KEY; decrypts under it or any of OLD_SECRET_KEYS (newest first)."""
    return MultiFernet([_fernet_for(key) for key in reversed(secret_keys())])


def reencrypt_secrets(users):
    """Re-encrypt the given accounts' stored secrets under the current key.

    Returns (re-encrypted, unreadable): a secret no known key opens is left as it is.
    """
    fernet, done, unreadable = _fernet(), 0, 0
    for user in users:
        for attribute in ('totp_secret', 'totp_pending_secret'):
            stored = getattr(user, attribute)
            if not stored:
                continue
            try:
                setattr(user, attribute, fernet.rotate(stored.encode()).decode('ascii'))
                done += 1
            except InvalidToken:
                unreadable += 1
    return done, unreadable


def encrypt_secret(secret):
    return _fernet().encrypt(secret.encode()).decode('ascii')


def decrypt_secret(stored):
    """The plain secret, or None when there is none or it cannot be read (SECRET_KEY changed)."""
    if not stored:
        return None
    try:
        return _fernet().decrypt(stored.encode()).decode()
    except InvalidToken:
        current_app.logger.warning("A stored two-step secret could not be decrypted; was SECRET_KEY changed?")
        return None


# ── Setup ────────────────────────────────────────────────────


def pending_secret(user):
    """The secret being set up (plain), created on first use and stored encrypted."""
    secret = decrypt_secret(user.totp_pending_secret)
    if secret is None:
        secret = pyotp.random_base32()
        user.totp_pending_secret = encrypt_secret(secret)
    return secret


def provisioning_uri(user, secret):
    """otpauth:// link encoded in the setup QR code."""
    return TOTP(secret).provisioning_uri(name=user.username, issuer_name=current_app.config['TOTP_ISSUER'])


def grouped(secret):
    """The key as the user types it by hand: groups of four."""
    return ' '.join(secret[i : i + 4] for i in range(0, len(secret), 4))


def enable(user, code):
    """Turn on two-step sign-in if `code` matches the pending secret. Returns the recovery codes, or None."""
    secret = decrypt_secret(user.totp_pending_secret)
    if not secret or not _accept(user, secret, code):
        return None
    user.totp_secret, user.totp_pending_secret = user.totp_pending_secret, None
    user.totp_enabled_at = utc_now()
    return new_recovery_codes(user)


def disable(user):
    user.totp_secret = user.totp_pending_secret = user.recovery_codes = None
    user.totp_enabled_at = user.totp_last_step = None


# ── Codes ────────────────────────────────────────────────────


def _digits(code):
    return re.sub(r'\s', '', str(code or ''))


def _accept(user, secret, code):
    code = _digits(code)
    if not re.fullmatch(r'\d{6}', code):
        return False
    totp = TOTP(secret)
    now_step = int(time.time()) // STEP_SECONDS
    for step in (now_step - 1, now_step, now_step + 1):
        if user.totp_last_step is not None and step <= user.totp_last_step:
            continue  # already used, or older than a code that was
        if hmac.compare_digest(totp.at(step * STEP_SECONDS), code):
            user.totp_last_step = step
            return True
    return False


def verify_code(user, code):
    """A current authenticator code for an account with two-step sign-in on. Marks it used."""
    secret = decrypt_secret(user.totp_secret) if is_enabled(user) else None
    return bool(secret) and _accept(user, secret, code)


# ── Recovery codes ───────────────────────────────────────────


def _normalise_recovery(code):
    return re.sub(r'[^A-Z0-9]', '', str(code or '').upper())


def _hash(code):
    return hashlib.sha256(_normalise_recovery(code).encode()).hexdigest()


def new_recovery_codes(user):
    """Replace the recovery codes; returns the new ones (shown once, never stored in clear)."""
    codes = []
    for _ in range(RECOVERY_CODE_COUNT):
        chars = ''.join(secrets.choice(TEMPORARY_PASSWORD_ALPHABET) for _ in range(10))
        codes.append(f'{chars[:5]}-{chars[5:]}')
    user.recovery_codes = json.dumps([_hash(code) for code in codes])
    return codes


def recovery_codes_left(user):
    return len(json.loads(user.recovery_codes or '[]'))


def use_recovery_code(user, code):
    """Sign in with a recovery code instead of an authenticator code; each works once."""
    if not is_enabled(user) or len(_normalise_recovery(code)) != 10:
        return False
    hashes = json.loads(user.recovery_codes or '[]')
    wanted = _hash(code)
    for stored in hashes:
        if hmac.compare_digest(stored, wanted):
            hashes.remove(stored)
            user.recovery_codes = json.dumps(hashes)
            return True
    return False
