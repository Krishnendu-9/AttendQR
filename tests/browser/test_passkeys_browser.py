"""Passkeys in a real browser: Chromium's virtual authenticator plays the phone's fingerprint sensor.

The server tests (tests/test_passkeys.py) check the cryptography with a software authenticator.
This checks the page's JavaScript: that it asks the server what to do, calls WebAuthn with the
options it gets, and sends back what the browser returns. Browsers allow passkeys only on a
secure origin, so the server is reached as http://localhost.

    python -m pytest -m browser tests/browser
"""

import re
import threading
from datetime import timedelta

import pytest
from playwright.sync_api import expect
from werkzeug.serving import make_server

from attendqr import create_app
from attendqr.extensions import db
from attendqr.models import Attendance, ClassSession, Passkey, Student, Subject, Teacher
from attendqr.services.demo import DEFAULT_DEMO_PASSWORD, seed_demo
from attendqr.services.qr import make_qr_token
from attendqr.utils import utc_now

pytestmark = pytest.mark.browser

STUDENT = 'mca2024003@college.example'  # Chocolate, MCA Semester 1
SUBJECT = 'Programming Concept with C'


@pytest.fixture(scope='module')
def passkey_server(tmp_path_factory):
    """The demo college with PASSKEYS on, served at http://localhost:<port>. Yields (base_url, app)."""
    folder = tmp_path_factory.mktemp('passkeys')
    app = create_app(
        {
            'SECRET_KEY': 'browser-tests-secret-key-not-for-real-use',
            'SQLALCHEMY_DATABASE_URI': f"sqlite:///{(folder / 'demo.db').as_posix()}",
            'DEFAULT_PRINCIPAL_PASSWORD': 'Initial123',
            'INITIAL_PRINCIPAL_PASSWORD_FILE': str(folder / 'initial_principal_password'),
            'ALLOWED_STAFF_DOMAINS': ['@college.example'],
            'SCAN_ALLOWED_NETWORKS': '127.0.0.0/8,::1/128',
            'TOTP_REQUIRED_ROLES': (),
            'ACCESS_LOG': False,
            'PASSKEYS': True,
            'APP_BASE_URL': 'http://localhost',  # the port is added below, once known
        }
    )
    with app.app_context():
        seed_demo(DEFAULT_DEMO_PASSWORD, weeks=1)
        db.session.remove()
    server = make_server('localhost', 0, app, threaded=True)
    base_url = f'http://localhost:{server.server_port}'
    app.config['APP_BASE_URL'] = base_url
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield base_url, app
    server.shutdown()
    thread.join(timeout=10)
    with app.app_context():
        db.engine.dispose()


def scan_link(app, base_url):
    """A new live session of the student's class, and the link its QR code shows."""
    with app.app_context():
        subject = Subject.query.filter_by(name=SUBJECT).one()
        teacher = db.session.get(Teacher, subject.teacher_id)
        now = utc_now()
        class_session = ClassSession(
            subject_id=subject.id, teacher_id=teacher.id, created_at=now, expires_at=now + timedelta(minutes=30)
        )
        db.session.add(class_session)
        db.session.commit()
        link = f'{base_url}/scan/{make_qr_token(class_session.id)}'
        db.session.remove()
    return link


def stored(app, query):
    with app.app_context():
        result = query()
        db.session.remove()
        return result


def test_a_phone_registers_a_passkey_then_confirms_with_it(passkey_server, browser, playwright):
    base_url, app = passkey_server
    context = browser.new_context(**playwright.devices['Pixel 7'])
    phone = context.new_page()
    # A platform authenticator with a fingerprint sensor that always recognises its owner.
    cdp = context.new_cdp_session(phone)
    cdp.send('WebAuthn.enable')
    cdp.send(
        'WebAuthn.addVirtualAuthenticator',
        {
            'options': {
                'protocol': 'ctap2',
                'transport': 'internal',
                'hasResidentKey': True,
                'hasUserVerification': True,
                'isUserVerified': True,
                'automaticPresenceSimulation': True,
            }
        },
    )

    phone.goto(scan_link(app, base_url))
    expect(phone).to_have_url(re.compile(r'/login'))
    phone.locator('#username').fill(STUDENT)
    phone.locator('#password').fill(DEFAULT_DEMO_PASSWORD)
    phone.get_by_role('button', name='Sign in').click()

    confirm = phone.get_by_role('button', name='Mark My Attendance')
    expect(phone.get_by_text('fingerprint or screen lock')).to_be_visible()
    confirm.click()
    expect(phone.locator('#msg')).to_contain_text('Attendance marked for Chocolate')
    assert stored(app, lambda: Passkey.query.count()) == 1

    # The next class: the same phone signs the new scan with its passkey.
    phone.goto(scan_link(app, base_url))
    phone.get_by_role('button', name='Mark My Attendance').click()
    expect(phone.locator('#msg')).to_contain_text('Attendance marked for Chocolate')
    passkey = stored(app, lambda: Passkey.query.one())
    assert passkey.last_used_at is not None
    marked = stored(
        app,
        lambda: (
            Attendance.query.join(Student)
            .filter(Student.email == STUDENT, Attendance.timestamp >= passkey.created_at)
            .count()
        ),
    )
    assert marked == 2
    context.close()
