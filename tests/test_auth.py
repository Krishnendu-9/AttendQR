"""Login, sessions, passwords, redirects, secret key, and response headers."""

import io
import time

import pytest
from flask import Flask
from werkzeug.security import check_password_hash

from attendqr.extensions import db
from attendqr.models import ActivityLog, Student, User
from attendqr.security import configure_secret_key, is_safe_redirect_target, password_policy_error
from conftest import PASSWORD, login, post


@pytest.mark.parametrize(
    'target, safe',
    [
        ('/students', True),
        ('/students?page=2', True),
        ('/\\evil.com', False),
        ('/\\/evil.com', False),
        ('//evil.com', False),
        ('https://evil.com/', False),
        ('javascript:alert(1)', False),
        ('/\t/evil.com', False),
        ('students', False),
        ('', False),
        (None, False),
    ],
)
def test_safe_redirect_targets(target, safe):
    assert is_safe_redirect_target(target) is safe


def test_login_ignores_backslash_open_redirect(app, data):
    response = post(
        app.test_client(),
        '/login',
        {
            'username': data.principal,
            'password': PASSWORD,
            'next': '/\\evil.com',
        },
    )
    assert response.status_code == 302
    assert response.headers['Location'] == '/'


def test_login_errors_do_not_reveal_whether_account_exists(app, data):
    client = app.test_client()
    unknown = login(client, 'nobody@example.com', 'whatever1', expect_success=False).get_data(as_text=True)
    wrong = login(client, data.teacher, 'wrong-pass1', expect_success=False).get_data(as_text=True)
    assert 'Invalid email or password.' in unknown
    assert 'Invalid email or password.' in wrong


def test_inactive_account_is_only_revealed_with_correct_password(app, data):
    account = User.query.filter_by(username=data.teacher).one()
    account.is_active = False
    db.session.commit()
    client = app.test_client()
    assert 'inactive' not in login(client, data.teacher, 'wrong-pass1', expect_success=False).get_data(as_text=True)
    assert 'inactive' in login(client, data.teacher, PASSWORD, expect_success=False).get_data(as_text=True)


def test_lockout_is_per_address_so_others_cannot_lock_a_user_out(app, data):
    attacker = app.test_client()
    for _ in range(app.config['LOGIN_IP_FAILURE_LIMIT']):
        login(attacker, data.student, 'wrong-pass1', expect_success=False, environ_base={'REMOTE_ADDR': '10.0.0.66'})
    blocked = login(attacker, data.student, PASSWORD, expect_success=False, environ_base={'REMOTE_ADDR': '10.0.0.66'})
    assert 'Too many failed sign-in attempts' in blocked.get_data(as_text=True)

    # The real student on their own phone is unaffected.
    login(app.test_client(), data.student, PASSWORD, environ_base={'REMOTE_ADDR': '10.0.0.7'})


def fail_from(app, username, address, times=1):
    for _ in range(times):
        login(app.test_client(), username, 'wrong-pass1', expect_success=False, environ_base={'REMOTE_ADDR': address})


def signed_out_browser(app, username, address):
    """A browser that signed in to `username` once, then signed out."""
    browser = app.test_client()
    login(browser, username, environ_base={'REMOTE_ADDR': address})
    post(browser, '/logout', environ_base={'REMOTE_ADDR': address})
    return browser


def test_failures_from_many_addresses_cannot_lock_the_owner_out_of_their_own_browser(app, data):
    app.config['LOGIN_ACCOUNT_FAILURE_LIMIT'] = 6
    teachers_laptop = signed_out_browser(app, data.teacher, '10.0.0.7')
    students_phone = signed_out_browser(app, data.student, '10.0.0.8')
    # Under the per-address limit at each address, but enough for the account-wide one.
    for n in range(3):
        fail_from(app, data.teacher, f'198.51.100.{n}', times=2)

    def attempt(browser, address):
        response = login(browser, data.teacher, PASSWORD, expect_success=False, environ_base={'REMOTE_ADDR': address})
        return response.status_code, 'Too many failed sign-in attempts' in response.get_data(as_text=True)

    # A new browser is paused: the account-wide limit still bounds guessing from many addresses.
    assert attempt(app.test_client(), '203.0.113.5') == (200, True)
    # So is a browser known for another account, or one with a made-up mark.
    assert attempt(students_phone, '10.0.0.8') == (200, True)
    forged = app.test_client()
    forged.set_cookie('known_browser', 'a' * 32)
    assert attempt(forged, '203.0.113.6') == (200, True)
    # The teacher's own browser is not, from any address.
    assert attempt(teachers_laptop, '192.0.2.44') == (302, False)


def test_the_address_wide_limit_still_pauses_a_known_browser(app, data):
    app.config['LOGIN_IP_TOTAL_FAILURE_LIMIT'] = 4
    teachers_laptop = signed_out_browser(app, data.teacher, '10.0.0.7')
    # One machine tries a password against several accounts.
    for n in range(4):
        fail_from(app, f'someone{n}@example.com', '10.0.0.66')

    response = login(
        teachers_laptop, data.teacher, PASSWORD, expect_success=False, environ_base={'REMOTE_ADDR': '10.0.0.66'}
    )
    assert 'Too many failed sign-in attempts' in response.get_data(as_text=True)


def test_password_reset_by_admin_unlocks_account(app, data, client_for):
    for _ in range(app.config['LOGIN_IP_FAILURE_LIMIT']):
        login(app.test_client(), data.teacher, 'wrong-pass1', expect_success=False)
    hod = client_for(data.hod)
    assert 'Locked' in hod.get('/accounts').get_data(as_text=True)
    target = User.query.filter_by(username=data.teacher).one()
    post(hod, f'/accounts/{target.id}/reset-password')
    assert 'Locked' not in hod.get('/accounts').get_data(as_text=True)


def test_logout_requires_post(data, client_for):
    client = client_for(data.teacher)
    assert client.get('/logout').status_code == 405
    assert post(client, '/logout').status_code == 302
    assert client.get('/').status_code == 302


def test_logout_invalidates_a_copied_session_cookie(app, data, client_for):
    client = client_for(data.teacher)
    copy = app.test_client()
    copy.set_cookie('session', client.get_cookie('session').value)
    assert copy.get('/').status_code == 200

    post(client, '/logout')
    response = copy.get('/')
    assert response.status_code == 302 and '/login' in response.headers['Location']
    # Logging in again works as usual.
    assert client_for(data.teacher).get('/').status_code == 200


def test_failed_logins_across_accounts_pause_the_address(app, data):
    app.config['LOGIN_IP_TOTAL_FAILURE_LIMIT'] = 3
    attacker = {'environ_base': {'REMOTE_ADDR': '10.1.1.1'}}
    for username in ('nobody1@example.com', data.student, 'nobody2@example.com'):
        login(app.test_client(), username, 'guess-123', expect_success=False, **attacker)

    # Even a correct password is refused from that address for now...
    page = login(app.test_client(), data.teacher, expect_success=False, **attacker).get_data(as_text=True)
    assert 'Too many failed sign-in attempts' in page
    # ...but other addresses are unaffected.
    login(app.test_client(), data.teacher, environ_base={'REMOTE_ADDR': '10.1.1.2'})


def test_address_wide_limit_can_be_turned_off(app, data):
    from attendqr.models import LoginThrottle

    app.config['LOGIN_IP_TOTAL_FAILURE_LIMIT'] = 0
    login(app.test_client(), 'nobody@example.com', 'guess-123', expect_success=False)
    assert not LoginThrottle.query.filter(LoginThrottle.key.like('ipall:%')).count()


def change_password(client, current, new='Fresh-Phrase-42'):
    return post(
        client,
        '/account',
        {
            'current_password': current,
            'new_password': new,
            'confirm_password': new,
        },
    )


def test_wrong_current_password_is_throttled(app, data, client_for):
    client = client_for(data.teacher)
    for _ in range(app.config['LOGIN_IP_FAILURE_LIMIT']):
        assert 'Current password is incorrect' in change_password(client, 'not-it-123').get_data(as_text=True)

    # Paused now, even with the right password, and the pause is logged.
    page = change_password(client, PASSWORD).get_data(as_text=True)
    assert 'Too many failed sign-in attempts' in page
    account = User.query.filter_by(username=data.teacher).one()
    assert account.must_change_password is False
    db.session.refresh(account)
    assert check_password_hash(account.password, PASSWORD)
    assert ActivityLog.query.filter_by(action='login_locked', target_id=account.id).count() == 1


def test_post_without_csrf_token_is_rejected(data, client_for):
    client = client_for(data.principal)
    assert client.post('/departments', data={'branch': 'X', 'name': 'Y'}).status_code == 400


def test_password_change_signs_out_other_sessions(app, data, client_for):
    laptop = client_for(data.teacher)
    phone = client_for(data.teacher)

    response = post(
        laptop,
        '/account',
        {
            'current_password': PASSWORD,
            'new_password': 'NewPass99',
            'confirm_password': 'NewPass99',
        },
        follow_redirects=True,
    )
    assert 'Password updated successfully.' in response.get_data(as_text=True)

    assert laptop.get('/account').status_code == 200  # the session that changed it stays in
    assert phone.get('/account').status_code == 302  # every other session is signed out
    login(app.test_client(), data.teacher, PASSWORD, expect_success=False)
    login(app.test_client(), data.teacher, 'NewPass99')


def test_new_password_must_follow_policy(data, client_for):
    client = client_for(data.student)
    for weak, message in [('short1', 'at least 8'), ('lettersonly', 'letter and one number')]:
        response = post(
            client,
            '/account',
            {
                'current_password': PASSWORD,
                'new_password': weak,
                'confirm_password': weak,
            },
        )
        assert message in response.get_data(as_text=True), weak


def test_password_may_not_equal_roll_number_or_email(app):
    assert 'roll number' in password_policy_error('MCA2026001', ['student@example.com', 'mca2026001'])
    assert password_policy_error('Different2026', ['student@example.com', 'MCA2026001']) is None


def test_admin_reset_and_deactivation_end_existing_sessions(data, client_for):
    teacher = client_for(data.teacher)
    hod = client_for(data.hod)
    account = User.query.filter_by(username=data.teacher).one()

    post(hod, f'/accounts/{account.id}/reset-password')
    assert teacher.get('/sessions').status_code == 302
    assert hod.get('/accounts').status_code == 200  # the HOD's own session is unaffected

    teacher = client_for(data.other_teacher)
    other = User.query.filter_by(username=data.other_teacher).one()
    post(client_for(data.principal), f'/accounts/{other.id}/toggle-active')
    assert teacher.get('/sessions').status_code == 302


def test_must_change_password_is_enforced(app, data):
    account = User.query.filter_by(username=data.teacher).one()
    account.must_change_password = True
    db.session.commit()

    client = app.test_client()
    login(client, data.teacher)
    response = client.get('/reports?department_id=1')
    assert response.status_code == 302
    assert '/account?next=' in response.headers['Location']
    assert client.get('/api/departments/1/teachers').status_code == 403
    assert client.get('/account').status_code == 200

    response = post(
        client,
        '/account',
        {
            'current_password': PASSWORD,
            'new_password': 'Changed123',
            'confirm_password': 'Changed123',
            'next': '/reports',
        },
    )
    assert response.headers['Location'].endswith('/reports')
    assert client.get('/reports').status_code == 200


def test_default_principal_must_change_password(app):
    principal = User.query.filter_by(username='principal@example.com').one()
    assert principal.must_change_password


def test_security_headers(data, client_for):
    response = client_for(data.principal).get('/')
    csp = response.headers['Content-Security-Policy']
    script_src = next(part for part in csp.split(';') if part.strip().startswith('script-src'))
    assert script_src.strip() == "script-src 'self'"
    assert response.headers['X-Frame-Options'] == 'DENY'
    assert response.headers['Cache-Control'] == 'no-store'
    assert response.headers['Referrer-Policy'] == 'same-origin'


def test_scripts_come_from_files_only(app):
    import pathlib
    import re

    # The CSP runs only script files, so an inline block or on...= handler would silently do nothing.
    # The one kind of inline <script> allowed holds data: type="application/json".
    templates = pathlib.Path(app.template_folder)
    offenders = []
    for path in templates.rglob('*.html'):
        text = path.read_text(encoding='utf-8')
        tags = re.findall(r'<script\b[^>]*>', text)
        inline_script = any('src=' not in tag and 'type="application/json"' not in tag for tag in tags)
        if inline_script or re.search(r'\son[a-z]+=', text):
            offenders.append(str(path.relative_to(templates)))
    assert offenders == []


def test_page_scripts_are_loaded(data, client_for):
    html = client_for(data.principal).get('/sessions').get_data(as_text=True)
    assert '/static/js/pages/generate-qr.js' in html and '<script nonce' not in html


def test_pages_use_local_assets_only(data, client_for):
    html = client_for(data.principal).get('/').get_data(as_text=True)
    assert 'cdn.jsdelivr.net' not in html and 'fonts.googleapis.com' not in html and 'unpkg.com' not in html
    assert '/static/css/app.css' in html and '/static/vendor/alpinejs/alpine-csp.min.js' in html


# ── Secret key ───────────────────────────────────────────────


def _bare_app(tmp_path, **config):
    app = Flask(__name__, instance_path=str(tmp_path))
    app.config.update(config)
    return app


def test_missing_secret_key_is_generated_once_and_persisted(tmp_path):
    first = _bare_app(tmp_path, SECRET_KEY=None)
    configure_secret_key(first)
    second = _bare_app(tmp_path, SECRET_KEY=None)
    configure_secret_key(second)
    assert len(first.config['SECRET_KEY']) == 64
    assert first.config['SECRET_KEY'] == second.config['SECRET_KEY']
    assert (tmp_path / 'secret_key').read_text().strip() == first.config['SECRET_KEY']


def test_published_placeholder_secret_key_is_refused_in_production(tmp_path):
    app = _bare_app(tmp_path, SECRET_KEY='attendance-system-secret-key')
    with pytest.raises(RuntimeError, match='placeholder'):
        configure_secret_key(app)


def test_explicit_secret_key_is_used(tmp_path):
    app = _bare_app(tmp_path, SECRET_KEY='a-long-random-value-from-the-environment')
    configure_secret_key(app)
    assert app.config['SECRET_KEY'] == 'a-long-random-value-from-the-environment'
    assert not (tmp_path / 'secret_key').exists()


def test_health_check_needs_no_login_and_checks_the_database(app):
    response = app.test_client().get('/healthz')
    assert response.status_code == 200 and response.get_json() == {'status': 'ok'}


def test_simultaneous_first_failures_do_not_crash_the_login(app, data, monkeypatch):
    """Two failed logins at once can both try to insert the same throttle row; the loser retries."""
    from attendqr import security
    from attendqr.models import LoginThrottle

    login(app.test_client(), data.student, 'wrong-password', expect_success=False)  # rows now exist
    real_lookup = security._throttle_row
    calls = {'n': 0}

    def stale_lookup(key):
        # The first lookups behave as if the other request had not committed yet.
        calls['n'] += 1
        return None if calls['n'] <= 2 else real_lookup(key)

    monkeypatch.setattr(security, '_throttle_row', stale_lookup)
    response = login(app.test_client(), data.student, 'wrong-password', expect_success=False)
    assert response.status_code == 200 and 'Invalid email or password.' in response.get_data(as_text=True)
    assert LoginThrottle.query.filter_by(username=data.student).count() == 2
    assert max(row.failures for row in LoginThrottle.query.filter_by(username=data.student)) == 2


def test_browser_password_check_uses_the_configured_minimum(app, data, client_for):
    import json
    import re

    app.config['MIN_PASSWORD_LENGTH'] = 12
    page = client_for(data.student).get('/account').get_data(as_text=True)
    config = json.loads(re.search(r'<script id="app-config" type="application/json">(.*?)</script>', page).group(1))
    assert config['minPasswordLength'] == 12


def _app_with(tmp_path, **settings):
    from attendqr import create_app

    return create_app(
        {
            'TESTING': True,
            'SECRET_KEY': 'x' * 32,
            'SQLALCHEMY_DATABASE_URI': f"sqlite:///{(tmp_path / 'settings.db').as_posix()}",
            'AUTO_MIGRATE': False,
            **settings,
        }
    )


@pytest.mark.parametrize(
    'settings, message',
    [
        ({'QR_REFRESH_SECONDS': 30, 'QR_TOKEN_MAX_AGE': 30}, 'must be less than QR_TOKEN_MAX_AGE'),
        ({'QR_REFRESH_SECONDS': 0}, 'QR_REFRESH_SECONDS must be at least 1'),
        ({'QR_TOKEN_MAX_AGE': 2, 'QR_REFRESH_SECONDS': 1}, 'QR_TOKEN_MAX_AGE must be at least 5'),
        ({'SCAN_GRANT_SECONDS': 5}, 'SCAN_GRANT_SECONDS must be at least 30'),
    ],
)
def test_inconsistent_qr_timings_stop_the_app_starting(tmp_path, settings, message):
    with pytest.raises(ValueError, match=message):
        _app_with(tmp_path, **settings)


def test_non_numeric_settings_are_reported_not_ignored(monkeypatch):
    from attendqr.config import env_int

    monkeypatch.setenv('QR_TOKEN_MAX_AGE', '30s')
    with pytest.raises(ValueError, match="QR_TOKEN_MAX_AGE must be a whole number"):
        env_int('QR_TOKEN_MAX_AGE', 30)
    monkeypatch.setenv('QR_TOKEN_MAX_AGE', ' 45 ')
    assert env_int('QR_TOKEN_MAX_AGE', 30) == 45
    monkeypatch.setenv('QR_TOKEN_MAX_AGE', '')
    assert env_int('QR_TOKEN_MAX_AGE', 30) == 30


def test_secret_key_written_by_another_worker_a_moment_later_is_used(tmp_path):
    """A worker may open the key file just after another created it but before it wrote the key."""
    import threading

    path = tmp_path / 'secret_key'
    path.write_text('')  # created by the other worker, not yet written
    timer = threading.Timer(0.2, lambda: path.write_text('k' * 64))
    timer.start()
    try:
        app = _bare_app(tmp_path, SECRET_KEY=None)
        configure_secret_key(app)
    finally:
        timer.join()
    assert app.config['SECRET_KEY'] == 'k' * 64


def test_styles_come_from_stylesheets_only(app, data, client_for):
    import pathlib

    csp = client_for(data.teacher).get('/sessions').headers['Content-Security-Policy']
    style_src = next(part for part in csp.split(';') if part.strip().startswith('style-src'))
    assert style_src.strip() == "style-src 'self'"
    # The CSP would silently ignore these, so keep them out of the templates.
    templates = pathlib.Path(app.template_folder)
    offenders = [
        str(p.relative_to(templates))
        for p in templates.rglob('*.html')
        if 'style="' in p.read_text(encoding='utf-8') or '<style' in p.read_text(encoding='utf-8')
    ]
    assert offenders == []


def _pretend_idle_for(client, minutes):
    import time as _time

    with client.session_transaction() as sess:
        sess['_last_seen'] = int(_time.time()) - minutes * 60


def test_idle_session_is_signed_out(app, data, client_for):
    client = client_for(data.teacher)
    assert client.get('/students').status_code == 200
    _pretend_idle_for(client, 61)
    response = client.get('/students')
    assert response.status_code == 302 and '/login' in response.headers['Location']
    assert response.headers['Location'].endswith('/login?next=/students')
    page = client.get(response.headers['Location']).get_data(as_text=True)
    assert 'signed out after a period of inactivity' in page
    assert client.get('/students').status_code == 302  # still signed out


def test_idle_api_call_gets_json(app, data, client_for):
    client = client_for(data.teacher)
    _pretend_idle_for(client, 61)
    response = client.get(f'/api/departments/{data.mca_id}/semesters')
    assert response.status_code == 401 and 'inactivity' in response.get_json()['message']


def test_activity_keeps_the_session_and_zero_disables_the_limit(app, data, client_for):
    client = client_for(data.teacher)
    _pretend_idle_for(client, 59)
    assert client.get('/students').status_code == 200
    app.config['SESSION_IDLE_MINUTES'] = 0
    _pretend_idle_for(client, 600)
    assert client.get('/students').status_code == 200


# ── Students on their registered phone (STUDENT_SESSION_DAYS) ──

STUDENT_PHONE = '6f1d2c3b-0a9e-4c8d-8b7a-123456789abc'


def _student_on_registered_phone(data, client_for):
    student = db.session.get(Student, data.student_id)
    student.device_id = STUDENT_PHONE
    db.session.commit()
    client = client_for(data.student)
    client.set_cookie('device_id', STUDENT_PHONE)
    return client


def _session_cookie(response):
    return next(header for header in response.headers.getlist('Set-Cookie') if header.startswith('session='))


def test_a_student_on_their_registered_phone_stays_signed_in_for_days(app, data, client_for):
    client = _student_on_registered_phone(data, client_for)
    response = client.get('/')
    assert response.status_code == 200
    # A dated cookie survives closing the browser.
    assert 'Expires=' in _session_cookie(response)

    _pretend_idle_for(client, 3 * 24 * 60)
    assert client.get('/').status_code == 200
    _pretend_idle_for(client, (app.config['STUDENT_SESSION_DAYS'] + 1) * 24 * 60)
    response = client.get('/')
    assert response.status_code == 302 and '/login' in response.headers['Location']


def test_a_student_on_any_other_browser_is_signed_out_like_staff(app, data, client_for):
    student = db.session.get(Student, data.student_id)
    student.device_id = STUDENT_PHONE
    db.session.commit()
    client = client_for(data.student)
    client.set_cookie('device_id', '00000000-0000-4000-8000-000000000000')

    response = client.get('/')
    assert response.status_code == 200 and 'Expires=' not in _session_cookie(response)
    _pretend_idle_for(client, 61)
    assert client.get('/').status_code == 302


def test_staff_sessions_never_outlive_the_browser(app, data, client_for):
    client = client_for(data.teacher)
    client.set_cookie('device_id', STUDENT_PHONE)
    response = client.get('/students')
    assert response.status_code == 200 and 'Expires=' not in _session_cookie(response)


def test_resetting_the_device_lock_ends_the_long_session(app, data, client_for):
    client = _student_on_registered_phone(data, client_for)
    _pretend_idle_for(client, 2 * 60)
    student = db.session.get(Student, data.student_id)
    student.device_id = None  # staff reset the device lock
    db.session.commit()
    assert client.get('/').status_code == 302


def test_zero_student_session_days_treats_students_like_staff(app, data, client_for):
    app.config['STUDENT_SESSION_DAYS'] = 0
    client = _student_on_registered_phone(data, client_for)
    assert 'Expires=' not in _session_cookie(client.get('/'))
    _pretend_idle_for(client, 61)
    assert client.get('/').status_code == 302


@pytest.mark.parametrize('days', [-1, 91])
def test_student_session_days_out_of_range_stops_the_app_starting(tmp_path, days):
    with pytest.raises(ValueError, match='STUDENT_SESSION_DAYS must be from 0'):
        _app_with(tmp_path, STUDENT_SESSION_DAYS=days)


def test_sign_ins_are_audited(app, data, client_for):
    login(app.test_client(), data.teacher, 'wrong-password', expect_success=False)
    login(app.test_client(), 'nobody@example.com', 'wrong-password', expect_success=False)
    client_for(data.teacher)
    client_for(data.student)

    actions = [(log.action, log.target_id) for log in ActivityLog.query.order_by(ActivityLog.id)]
    teacher_id = User.query.filter_by(username=data.teacher).one().id
    assert ('login_failed', teacher_id) in actions
    assert ('login_succeeded', teacher_id) in actions
    # Unknown usernames and student sign-ins are not recorded.
    assert len([a for a in actions if a[0].startswith('login_')]) == 2


def test_lockout_is_audited_and_shown_to_the_account_owner(app, data, client_for):
    from attendqr.models import LoginThrottle

    for _ in range(app.config['LOGIN_IP_FAILURE_LIMIT']):
        login(app.test_client(), data.teacher, 'wrong-password', expect_success=False)
    assert ActivityLog.query.filter_by(action='login_locked').count() == 1

    # The pause is per address and every test client shares one, so lift it to sign in.
    LoginThrottle.query.delete()
    db.session.commit()
    page = client_for(data.teacher).get('/account').get_data(as_text=True)
    assert 'paused after repeated failed attempts' in page
    assert 'Failed sign-in attempt' in page


def test_error_pages_are_friendly_and_keep_their_status(app, data, client_for):
    teacher = client_for(data.teacher)
    page = teacher.get('/accounts')
    assert page.status_code == 403 and 'Access Denied' in page.get_data(as_text=True)
    missing = teacher.get('/no-such-page')
    assert missing.status_code == 404 and 'Page Not Found' in missing.get_data(as_text=True)
    assert 'Content-Security-Policy' in missing.headers

    csrf = teacher.post('/students', data={'name': 'x'})
    assert csrf.status_code == 400 and 'Security token expired' in csrf.get_data(as_text=True)


def test_api_errors_stay_json(data, client_for):
    response = client_for(data.teacher).get('/api/departments/999999/semesters')
    assert response.status_code == 403 and response.get_json()['success'] is False


def test_oversized_upload_explains_the_limit(app, data, client_for):
    app.config['MAX_CONTENT_LENGTH'] = 1024 * 1024
    big = io.BytesIO(b'x' * (1024 * 1024 + 10))
    response = post(
        client_for(data.hod), '/students/import', {'student_file': (big, 'big.csv')}, content_type='multipart/form-data'
    )
    assert response.status_code == 413 and '1 MB limit' in response.get_data(as_text=True)


def test_unexpected_errors_show_a_page_and_roll_back(app):
    app.config['PROPAGATE_EXCEPTIONS'] = False

    def boom():
        raise RuntimeError('boom')

    app.add_url_rule('/boom-for-test', 'boom_for_test', boom)
    response = app.test_client().get('/boom-for-test')
    assert response.status_code == 500 and 'Something Went Wrong' in response.get_data(as_text=True)


@pytest.mark.parametrize(
    'password',
    [
        'Password123',
        'Welcome@2026',
        'India@123',
        'qwerty123',
        'P@ssw0rd',
        '1q2w3e4r5t',
        'Student2026!',
    ],
)
def test_common_passwords_are_refused(app, password):
    assert 'too common' in password_policy_error(password, ['someone@example.com'])


def test_passwords_containing_the_email_name_or_roll_number_are_refused(app):
    assert 'email name' in password_policy_error('asha2026!', ['asha@college.example'])
    assert 'roll number' in password_policy_error('x-MCA2026001-y', ['s@example.com', 'MCA2026001'])
    # Very short email names are not treated as contained.
    assert password_policy_error('Bright7Lamp', ['al@example.com']) is None


def test_common_words_padded_with_symbols_are_refused_quickly(app):
    assert 'too common' in password_policy_error('!!2026__Welcome__2026!!', ['someone@example.com'])
    # The earlier pattern was quadratic in a run of symbols.
    started = time.perf_counter()
    assert password_policy_error('a' + '!' * 200_000 + 'b1', ['someone@example.com']) is None
    assert time.perf_counter() - started < 1


def test_ordinary_strong_passwords_are_accepted(app):
    for password in ('Bright7Lamp', 'Harbor-2026-own', 'MyOwnPass1', 'tea and 2 biscuits'):
        assert password_policy_error(password, ['someone@example.com', 'MCA001']) is None


def test_throttling_treats_ipv4_mapped_addresses_as_the_same_address(app, data):
    from attendqr.models import LoginThrottle

    login(
        app.test_client(),
        data.teacher,
        'wrong-password',
        expect_success=False,
        environ_base={'REMOTE_ADDR': '::ffff:192.0.2.9'},
    )
    keys = {row.key for row in LoginThrottle.query.filter_by(username=data.teacher)}
    assert f'ip:192.0.2.9|{data.teacher}' in keys


# ── Resetting another Principal's sign-in ────────────────────


def second_principal():
    from conftest import make_account

    account = make_account('second.principal@college.example', 'principal')
    db.session.commit()
    return account


def test_resetting_another_principals_password_needs_your_own_password(data, client_for):
    other = second_principal()
    old_hash = other.password
    principal = client_for(data.principal)
    accounts_page = principal.get('/accounts').get_data(as_text=True)
    assert 'principal-reset-dialog' in accounts_page and 'Your password' in accounts_page
    response = post(
        principal, f'/accounts/{other.id}/reset-password', {'current_password': 'wrong'}, follow_redirects=True
    )
    assert 'Enter your own password' in response.get_data(as_text=True)
    db.session.expire_all()
    assert db.session.get(User, other.id).password == old_hash

    post(principal, f'/accounts/{other.id}/reset-password', {'current_password': PASSWORD})
    db.session.expire_all()
    assert db.session.get(User, other.id).password != old_hash


def test_resetting_another_principals_two_step_needs_your_own_password(data, client_for):
    other = second_principal()
    other.totp_secret = 'encrypted-secret'
    db.session.commit()
    principal = client_for(data.principal)
    post(principal, f'/accounts/{other.id}/reset-two-step', {'current_password': 'wrong'})
    db.session.expire_all()
    assert db.session.get(User, other.id).totp_secret == 'encrypted-secret'
    post(principal, f'/accounts/{other.id}/reset-two-step', {'current_password': PASSWORD})
    db.session.expire_all()
    assert db.session.get(User, other.id).totp_secret is None


def test_resetting_a_teacher_password_needs_no_extra_password(data, client_for):
    teacher = User.query.filter_by(username=data.teacher).one()
    old_hash = teacher.password
    post(client_for(data.principal), f'/accounts/{teacher.id}/reset-password')
    db.session.expire_all()
    assert db.session.get(User, teacher.id).password != old_hash


def test_signing_in_starts_a_fresh_session_with_a_new_csrf_token(app, data):
    client = app.test_client()
    client.get('/login')
    with client.session_transaction() as sess:
        before = sess['_csrf_token']
        sess['leftover'] = 'from before sign-in'
    login(client, data.student)
    client.get('/')
    with client.session_transaction() as sess:
        assert sess.get('_csrf_token') != before
        assert 'leftover' not in sess


def test_signing_out_clears_the_whole_session(app, data, client_for):
    client = client_for(data.teacher)
    client.get('/')
    with client.session_transaction() as sess:
        before = sess['_csrf_token']
        sess['leftover'] = 'from the signed-in session'

    post(client, '/logout')
    with client.session_transaction() as sess:
        assert '_csrf_token' not in sess and 'leftover' not in sess
    # The login page hands out a new token, and signing in again works.
    client.get('/login')
    with client.session_transaction() as sess:
        assert sess['_csrf_token'] != before
    assert client_for(data.teacher).get('/').status_code == 200


def test_every_login_attempt_checks_a_password_at_both_costs(app, data, monkeypatch):
    """Temporary passwords use a cheaper hash. If only the real hash were checked, a failed sign-in would
    come back faster for an account still on its one-time password than for an unknown email."""
    from werkzeug.security import generate_password_hash

    from attendqr.blueprints import auth
    from attendqr.security import TEMPORARY_PASSWORD_HASH_METHOD, hash_temporary_password

    default_method = generate_password_hash('x').split('$', 1)[0]
    on_first_password = User.query.filter_by(username=data.student).one()
    on_first_password.password = hash_temporary_password('K7RM-2XQD-9HFA')
    chosen = User.query.filter_by(username=data.student2).one()
    chosen.password = generate_password_hash('Chosen-pass-9')
    db.session.commit()

    checked = []
    real_check = auth.check_password_hash
    monkeypatch.setattr(
        auth,
        'check_password_hash',
        lambda stored, password: checked.append(stored.split('$', 1)[0]) or real_check(stored, password),
    )
    for username in ('nobody@example.com', data.student, data.student2):
        checked.clear()
        login(app.test_client(), username, 'wrong-pass1', expect_success=False)
        assert sorted(checked) == sorted([default_method, TEMPORARY_PASSWORD_HASH_METHOD]), username

    # The extra check never changes the answer.
    assert auth.check_login_password(on_first_password, 'K7RM-2XQD-9HFA')
    assert auth.check_login_password(chosen, 'Chosen-pass-9')
    assert not auth.check_login_password(None, 'K7RM-2XQD-9HFA')
