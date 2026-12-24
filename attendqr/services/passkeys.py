"""Passkeys (WebAuthn): attendance confirmed with a key held by the student's phone (PASSKEYS=1).

Without passkeys the phone a student marks attendance from is recognised by a device cookie
(services/qr.py). A cookie can be copied out of one browser into another. A passkey cannot:
its private key stays in the phone's secure hardware (or the student's own password manager),
and every use needs the phone's screen lock or fingerprint (user verification).

Flow, on the confirmation page after a valid scan:

1. A student without a passkey registers one on this phone, during the scan (in class, on the
   campus network, within the scan grant's time), then confirms. Registration counts as the
   proof for that one confirmation, so the phone asks only once.
2. A student with a passkey signs the scan grant's id with it. The grant id is random, stored with
   the attendance it produces and usable once, so a signature cannot be replayed for another scan.
3. A phone without WebAuthn support falls back to the device cookie, but only for a student who has
   no passkey: once one is registered, attendance needs it. With PASSKEYS_REQUIRED there is no
   fallback: a student without a passkey must register one, or staff mark them by hand. Otherwise a
   proxy ring could simply never register one.

Staff resetting a student's device lock also removes their passkeys. Passkeys need a secure
origin: APP_BASE_URL on HTTPS (http://localhost for development). The RP ID is its host name.

What remains (docs/THREAT_MODEL.md): whoever registers first still owns the binding, and a student
can deliberately share a passkey (iOS passkey sharing, a shared password manager) or hand over the
unlocked phone with its PIN.
"""

import secrets
import time
from urllib.parse import urlsplit

from flask import current_app, session
from webauthn import (
    base64url_to_bytes,
    generate_authentication_options,
    generate_registration_options,
    options_to_json,
    verify_authentication_response,
    verify_registration_response,
)
from webauthn.helpers import bytes_to_base64url
from webauthn.helpers.exceptions import WebAuthnException
from webauthn.helpers.structs import (
    AuthenticatorSelectionCriteria,
    PublicKeyCredentialDescriptor,
    ResidentKeyRequirement,
    UserVerificationRequirement,
)

from ..extensions import db
from ..models import Passkey
from ..utils import utc_now

REGISTRATION_KEY = 'passkey_registration'
# The scan grant a passkey was registered with: registering proved the phone for that confirmation.
REGISTERED_FOR_GRANT_KEY = 'passkey_registered_grant'
CEREMONY_TIMEOUT_MS = 120_000

PASSKEY_REQUIRED_MESSAGE = 'Confirm with the passkey on your phone (fingerprint or screen lock), then try again.'
ALREADY_REGISTERED_MESSAGE = (
    'This account already has a passkey. To use another phone, ask your teacher to reset your device lock.'
)
NO_PASSKEY_MESSAGE = (
    'This college requires a passkey to mark attendance, and this phone has not made one. Use a phone '
    'with a screen lock and an up-to-date browser, or ask your teacher to mark you present by hand.'
)
PASSKEY_FAILED_MESSAGE = (
    'The passkey could not be checked. Try again on the phone you registered, or ask your teacher '
    'to reset your device lock.'
)


class PasskeyConfigError(ValueError):
    pass


def enabled():
    return bool(current_app.config.get('PASSKEYS'))


def relying_party(config):
    """(rp_id, origin) from APP_BASE_URL, or raise PasskeyConfigError when it cannot carry passkeys."""
    base_url = (config.get('APP_BASE_URL') or '').strip()
    parts = urlsplit(base_url)
    host = parts.hostname or ''
    # Browsers treat http://localhost as secure too, for development and the browser tests.
    secure = (parts.scheme == 'https' and host) or (parts.scheme == 'http' and host == 'localhost')
    if not secure:
        raise PasskeyConfigError(
            f"PASSKEYS needs APP_BASE_URL on HTTPS (or http://localhost for development); got {base_url!r}."
        )
    return host, f'{parts.scheme}://{parts.netloc}'


def check_config(config):
    """Problems with the passkey settings, for create_app to refuse to start on."""
    if not config.get('PASSKEYS'):
        # Refused rather than ignored: a security setting that silently does nothing is worse than none.
        return ['PASSKEYS_REQUIRED needs PASSKEYS=1.'] if config.get('PASSKEYS_REQUIRED') else []
    try:
        relying_party(config)
    except PasskeyConfigError as exc:
        return [str(exc)]
    return []


def required():
    """True when a student without a passkey cannot mark attendance (PASSKEYS_REQUIRED)."""
    return enabled() and bool(current_app.config.get('PASSKEYS_REQUIRED'))


def _rp():
    return relying_party(current_app.config)


def has_passkey(student):
    return db.session.query(Passkey.query.filter_by(student_id=student.id).exists()).scalar()


def _descriptors(student):
    return [
        PublicKeyCredentialDescriptor(id=base64url_to_bytes(passkey.credential_id))
        for passkey in Passkey.query.filter_by(student_id=student.id)
    ]


# ── Registering a passkey ────────────────────────────────────


def registration_options(student, grant):
    """Options for navigator.credentials.create(), as JSON text. The challenge waits in the session."""
    rp_id, _ = _rp()
    challenge = secrets.token_bytes(32)
    session[REGISTRATION_KEY] = {
        'challenge': bytes_to_base64url(challenge),
        'student': student.id,
        'grant': grant['id'],
        'expires': int(time.time()) + CEREMONY_TIMEOUT_MS // 1000,
    }
    options = generate_registration_options(
        rp_id=rp_id,
        rp_name='AttendQR',
        # An opaque handle: the phone stores it with the key, so it carries no personal data.
        user_id=f'attendqr-student-{student.id}'.encode(),
        user_name=student.email,
        user_display_name=student.name,
        challenge=challenge,
        timeout=CEREMONY_TIMEOUT_MS,
        authenticator_selection=AuthenticatorSelectionCriteria(
            resident_key=ResidentKeyRequirement.DISCOURAGED,
            user_verification=UserVerificationRequirement.REQUIRED,
        ),
        exclude_credentials=_descriptors(student),
    )
    return options_to_json(options)


def register(student, grant, credential):
    """Store the passkey in `credential` (the browser's JSON) for `student`. Returns None, or why it failed."""
    pending = session.pop(REGISTRATION_KEY, None)
    if (
        not isinstance(pending, dict)
        or pending.get('student') != student.id
        or pending.get('grant') != grant['id']
        or not isinstance(pending.get('expires'), int)
        or pending['expires'] < time.time()
    ):
        return 'Start again: scan the QR code shown in class.'
    rp_id, origin = _rp()
    try:
        verified = verify_registration_response(
            credential=credential,
            expected_challenge=base64url_to_bytes(pending['challenge']),
            expected_rp_id=rp_id,
            expected_origin=origin,
            require_user_verification=True,
        )
    except WebAuthnException as exc:
        current_app.logger.warning("Passkey registration refused: %s", exc)
        return PASSKEY_FAILED_MESSAGE
    db.session.add(
        Passkey(
            student_id=student.id,
            credential_id=bytes_to_base64url(verified.credential_id),
            public_key=verified.credential_public_key,
            sign_count=verified.sign_count,
            created_at=utc_now(),
        )
    )
    session[REGISTERED_FOR_GRANT_KEY] = grant['id']
    return None


# ── Confirming attendance with it ────────────────────────────


def authentication_options(student, grant):
    """Options for navigator.credentials.get(), as JSON text: sign this scan grant's id."""
    rp_id, _ = _rp()
    options = generate_authentication_options(
        rp_id=rp_id,
        challenge=bytes.fromhex(grant['id']),
        timeout=CEREMONY_TIMEOUT_MS,
        allow_credentials=_descriptors(student),
        user_verification=UserVerificationRequirement.REQUIRED,
    )
    return options_to_json(options)


def confirmation_error(student, grant, credential):
    """None when this confirmation is proven by the student's passkey (or needs none), else a message.

    Updates the passkey's counter and last use; the caller commits with the attendance.
    """
    if not enabled():
        return None
    if session.get(REGISTERED_FOR_GRANT_KEY) == grant['id']:
        return None  # registered on this phone during this very scan
    passkeys = {p.credential_id: p for p in Passkey.query.filter_by(student_id=student.id)}
    if not passkeys:
        # No passkey yet (or a phone without WebAuthn): the device cookie decides, unless one is required.
        return NO_PASSKEY_MESSAGE if required() else None
    if not isinstance(credential, dict):
        return PASSKEY_REQUIRED_MESSAGE
    passkey = passkeys.get(str(credential.get('id', '')))
    if passkey is None:
        return PASSKEY_FAILED_MESSAGE
    rp_id, origin = _rp()
    try:
        verified = verify_authentication_response(
            credential=credential,
            expected_challenge=bytes.fromhex(grant['id']),
            expected_rp_id=rp_id,
            expected_origin=origin,
            credential_public_key=passkey.public_key,
            credential_current_sign_count=passkey.sign_count,
            require_user_verification=True,
        )
    except WebAuthnException as exc:
        current_app.logger.warning("Passkey confirmation refused: %s", exc)
        return PASSKEY_FAILED_MESSAGE
    passkey.sign_count = verified.new_sign_count
    passkey.last_used_at = utc_now()
    return None


def forget_registration():
    session.pop(REGISTRATION_KEY, None)
    session.pop(REGISTERED_FOR_GRANT_KEY, None)


def remove_for(student):
    """Delete the student's passkeys (a device lock reset). Returns how many there were."""
    return Passkey.query.filter_by(student_id=student.id).delete(synchronize_session=False)
