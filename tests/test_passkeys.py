"""Passkeys (PASSKEYS=1): attendance confirmed with a key on the student's phone (services/passkeys.py).

SoftAuthenticator plays the phone: an EC P-256 key that answers WebAuthn registration and
sign-in requests as a platform authenticator does, so the server verifies real signatures.
"""

import base64
import hashlib
import json
import secrets

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec

from attendqr.extensions import db
from attendqr.models import ActivityLog, Attendance, Passkey, Student
from attendqr.services import passkeys
from attendqr.services.qr import make_qr_token
from conftest import add_session, login, post, post_json

ORIGIN = 'https://attendqr.test'
RP_ID = 'attendqr.test'

# Authenticator data flags (WebAuthn §6.1).
USER_PRESENT, USER_VERIFIED, ATTESTED_CREDENTIAL = 0x01, 0x04, 0x40


def b64url(data):
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


class SoftAuthenticator:
    """A passkey on a phone: one key pair and its credential id."""

    def __init__(self, rp_id=RP_ID, origin=ORIGIN):
        self.rp_id, self.origin = rp_id, origin
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.credential_id = secrets.token_bytes(16)
        self.sign_count = 0

    def _cose_public_key(self):
        numbers = self.key.public_key().public_numbers()
        # kty EC2, alg ES256, crv P-256, x, y
        return cbor2.dumps({1: 2, 3: -7, -1: 1, -2: numbers.x.to_bytes(32, 'big'), -3: numbers.y.to_bytes(32, 'big')})

    def _authenticator_data(self, flags, attested=False):
        data = hashlib.sha256(self.rp_id.encode()).digest() + bytes([flags]) + self.sign_count.to_bytes(4, 'big')
        if attested:
            credential = len(self.credential_id).to_bytes(2, 'big') + self.credential_id + self._cose_public_key()
            data += bytes(16) + credential  # an all-zero AAGUID, as with "none" attestation
        return data

    def _client_data(self, kind, challenge):
        return json.dumps({'type': kind, 'challenge': challenge, 'origin': self.origin, 'crossOrigin': False}).encode()

    def create(self, options):
        """navigator.credentials.create(): a new passkey for the options the server sent."""
        client_data = self._client_data('webauthn.create', options['challenge'])
        flags = USER_PRESENT | USER_VERIFIED | ATTESTED_CREDENTIAL
        attestation = cbor2.dumps({'fmt': 'none', 'attStmt': {}, 'authData': self._authenticator_data(flags, True)})
        return {
            'id': b64url(self.credential_id),
            'rawId': b64url(self.credential_id),
            'type': 'public-key',
            'clientExtensionResults': {},
            'response': {'clientDataJSON': b64url(client_data), 'attestationObject': b64url(attestation)},
        }

    def get(self, options, user_verified=True):
        """navigator.credentials.get(): sign the server's challenge."""
        self.sign_count += 1
        client_data = self._client_data('webauthn.get', options['challenge'])
        auth_data = self._authenticator_data(USER_PRESENT | (USER_VERIFIED if user_verified else 0))
        signature = self.key.sign(auth_data + hashlib.sha256(client_data).digest(), ec.ECDSA(hashes.SHA256()))
        return {
            'id': b64url(self.credential_id),
            'rawId': b64url(self.credential_id),
            'type': 'public-key',
            'clientExtensionResults': {},
            'response': {
                'clientDataJSON': b64url(client_data),
                'authenticatorData': b64url(auth_data),
                'signature': b64url(signature),
            },
        }


@pytest.fixture
def passkeys_on(app):
    app.config.update(PASSKEYS=True, APP_BASE_URL=ORIGIN)


def scan(client, class_session):
    assert client.get(f'/scan/{make_qr_token(class_session.id)}').status_code == 302


def signed_in_phone(app, data, class_session, email=None):
    phone = app.test_client()
    scan(phone, class_session)
    login(phone, email or data.student)
    return phone


def options(phone):
    response = phone.get('/attend/passkey')
    assert response.status_code == 200, response.get_json()
    return response.get_json()


def register(phone, authenticator):
    wanted = options(phone)
    assert wanted['mode'] == 'register'
    return post_json(phone, '/attend/passkey', {'credential': authenticator.create(wanted['options'])})


def mark(phone, passkey=None):
    return post_json(phone, '/attend/mark', {'passkey': passkey} if passkey else {})


def first_class(app, data, authenticator):
    """The student's first scan with passkeys on: registers this phone's passkey and marks attendance."""
    class_session = add_session(data)
    phone = signed_in_phone(app, data, class_session)
    assert register(phone, authenticator).get_json()['success'] is True
    assert mark(phone).get_json()['success'] is True
    return phone


def test_the_first_scan_registers_a_passkey_and_marks_attendance(app, data, passkeys_on):
    phone = first_class(app, data, SoftAuthenticator())

    entry = Passkey.query.one()
    assert entry.student_id == data.student_id
    assert Attendance.query.filter_by(student_id=data.student_id).count() == 1
    assert ActivityLog.query.filter_by(action='passkey_registered').count() == 1
    # One registration per student: another phone needs a device lock reset first.
    second = add_session(data, subject_id=data.subject2_id)
    scan(phone, second)
    assert post_json(phone, '/attend/passkey', {'credential': {}}).status_code == 409


def test_later_scans_need_the_passkey(app, data, passkeys_on):
    authenticator = SoftAuthenticator()
    phone = first_class(app, data, authenticator)
    second = add_session(data, subject_id=data.subject2_id)
    scan(phone, second)

    wanted = options(phone)
    assert wanted['mode'] == 'confirm'
    refused = mark(phone)
    assert refused.status_code == 403 and refused.get_json()['message'] == passkeys.PASSKEY_REQUIRED_MESSAGE

    assert mark(phone, authenticator.get(wanted['options'])).get_json()['success'] is True
    passkey = Passkey.query.one()
    assert passkey.sign_count == authenticator.sign_count and passkey.last_used_at is not None


def test_copied_cookies_are_no_longer_enough(app, data, passkeys_on):
    phone = first_class(app, data, SoftAuthenticator())
    second = add_session(data, subject_id=data.subject2_id)
    scan(phone, second)
    # A friend copies the session and device cookies, but cannot copy the key out of the phone.
    friend = app.test_client()
    for name in ('session', 'device_id'):
        friend.set_cookie(name, phone.get_cookie(name).value)
    wanted = options(friend)
    # Another key claiming the registered passkey's id: the signature does not match its public key.
    forged_passkey = SoftAuthenticator().get(wanted['options'])
    forged_passkey['id'] = forged_passkey['rawId'] = Passkey.query.one().credential_id

    assert mark(friend).status_code == 403
    response = mark(friend, forged_passkey)
    assert response.status_code == 403 and response.get_json()['message'] == passkeys.PASSKEY_FAILED_MESSAGE
    assert Attendance.query.filter_by(session_id=second.id).count() == 0


def test_a_signature_from_another_scan_cannot_be_replayed(app, data, passkeys_on):
    authenticator = SoftAuthenticator()
    phone = first_class(app, data, authenticator)
    second = add_session(data, subject_id=data.subject2_id)
    scan(phone, second)
    old_signature = authenticator.get(options(phone)['options'])

    third = add_session(data, subject_id=data.subject2_id, days_ago=0)
    scan(phone, third)  # a new scan grant, so a new challenge
    assert mark(phone, old_signature).status_code == 403
    assert Attendance.query.filter_by(session_id=third.id).count() == 0


def test_the_phone_must_check_it_is_the_owner(app, data, passkeys_on):
    authenticator = SoftAuthenticator()
    phone = first_class(app, data, authenticator)
    second = add_session(data, subject_id=data.subject2_id)
    scan(phone, second)
    # A tap without the fingerprint or screen lock (user present, not verified).
    unverified = authenticator.get(options(phone)['options'], user_verified=False)
    assert mark(phone, unverified).status_code == 403


def test_a_passkey_for_another_site_is_refused(app, data, passkeys_on):
    class_session = add_session(data)
    phone = signed_in_phone(app, data, class_session)
    response = register(phone, SoftAuthenticator(origin='https://evil.example'))
    assert response.status_code == 400 and response.get_json()['message'] == passkeys.PASSKEY_FAILED_MESSAGE
    assert Passkey.query.count() == 0


def test_resetting_the_device_lock_removes_the_passkey(app, data, passkeys_on, client_for):
    first_class(app, data, SoftAuthenticator())
    teacher = client_for(data.teacher)
    post(teacher, f'/students/{data.student_id}/reset-device')
    assert Passkey.query.count() == 0
    assert db.session.get(Student, data.student_id).device_id is None

    # A new phone registers its own passkey.
    second = add_session(data, subject_id=data.subject2_id)
    new_phone = signed_in_phone(app, data, second)
    assert register(new_phone, SoftAuthenticator()).get_json()['success'] is True
    assert mark(new_phone).get_json()['success'] is True


def test_a_phone_without_passkeys_still_works_until_one_is_registered(app, data, passkeys_on):
    class_session = add_session(data)
    phone = signed_in_phone(app, data, class_session)
    assert mark(phone).get_json()['success'] is True  # no passkey yet: the device cookie decides


def test_passkeys_off_changes_nothing(app, data):
    class_session = add_session(data)
    phone = signed_in_phone(app, data, class_session)
    assert phone.get('/attend/passkey').status_code == 404
    assert mark(phone).get_json()['success'] is True


@pytest.fixture
def passkeys_required(app, passkeys_on):
    app.config['PASSKEYS_REQUIRED'] = True


def test_required_passkeys_refuse_a_phone_that_never_makes_one(app, data, passkeys_required):
    class_session = add_session(data)
    phone = signed_in_phone(app, data, class_session)
    assert options(phone)['mode'] == 'register'

    # A phone without passkey support, or a student who closes the prompt: the device cookie is not enough.
    refused = mark(phone)
    assert refused.status_code == 403 and refused.get_json()['message'] == passkeys.NO_PASSKEY_MESSAGE
    assert Attendance.query.count() == 0
    assert db.session.get(Student, data.student_id).device_id is None


def test_required_passkeys_accept_the_scan_that_registers_one(app, data, passkeys_required):
    authenticator = SoftAuthenticator()
    phone = first_class(app, data, authenticator)
    assert Attendance.query.filter_by(student_id=data.student_id).count() == 1

    # Later scans sign with it, as when passkeys are optional.
    second = add_session(data, subject_id=data.subject2_id)
    scan(phone, second)
    wanted = options(phone)
    assert mark(phone).status_code == 403
    assert mark(phone, authenticator.get(wanted['options'])).get_json()['success'] is True


def test_requiring_passkeys_without_turning_them_on_changes_nothing(app, data):
    app.config['PASSKEYS_REQUIRED'] = True
    class_session = add_session(data)
    phone = signed_in_phone(app, data, class_session)
    assert mark(phone).get_json()['success'] is True


def test_requiring_passkeys_without_turning_them_on_stops_the_app_starting():
    assert passkeys.check_config({'PASSKEYS': False, 'PASSKEYS_REQUIRED': True}) == [
        'PASSKEYS_REQUIRED needs PASSKEYS=1.'
    ]
    assert passkeys.check_config({'PASSKEYS': True, 'PASSKEYS_REQUIRED': True, 'APP_BASE_URL': ORIGIN}) == []


@pytest.mark.parametrize(
    'base_url, ok',
    [
        ('https://attendqr.example.com', True),
        ('http://localhost:5000', True),
        ('http://192.168.0.170:5000', False),
        ('', False),
    ],
)
def test_passkeys_need_a_secure_origin(base_url, ok):
    problems = passkeys.check_config({'PASSKEYS': True, 'APP_BASE_URL': base_url})
    assert (problems == []) is ok


def test_the_demo_never_offers_a_student_who_has_a_passkey(app, passkeys_on):
    from attendqr.services import demo_mode
    from attendqr.services.demo import DEFAULT_DEMO_PASSWORD, seed_demo

    app.config['DEMO_MODE'] = True
    seed_demo(DEFAULT_DEMO_PASSWORD, weeks=1)
    example = Student.query.filter_by(email=demo_mode.example_student_email()).one()
    # A visitor registered a passkey and left before marking attendance: no device lock yet.
    db.session.add(Passkey(student_id=example.id, credential_id='abc', public_key=b'key', sign_count=0))
    db.session.commit()
    with app.test_request_context():
        username, _ = demo_mode.sign_in_for('student')
    assert username != example.email
