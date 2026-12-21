"""DEMO_MODE: a public demo that one visitor cannot break for the next (services/demo_mode.py)."""

import pytest

from attendqr.extensions import db
from attendqr.models import Student, User
from attendqr.security import _throttle_rules
from attendqr.services import demo_mode
from attendqr.services.demo import DEFAULT_DEMO_PASSWORD, seed_demo
from conftest import post

NEW_PASSWORD = 'Another-demo-pass-42'


@pytest.fixture
def demo(app):
    app.config['DEMO_MODE'] = True
    summary = seed_demo(DEFAULT_DEMO_PASSWORD, weeks=1)
    return summary


def sign_in(app, key, next_url=''):
    client = app.test_client()
    response = post(client, '/login', {'demo_account': key, 'next': next_url})
    return client, response


def signed_in_user(client):
    with client.session_transaction() as session:
        user_id = session.get('_user_id', '')
    return db.session.get(User, int(user_id.partition(':')[0])) if user_id else None


def test_every_page_says_it_is_a_demo(app, demo):
    page = app.test_client().get('/login').get_data(as_text=True)
    assert 'Public demo:' in page and 'Try the demo' in page
    client, _ = sign_in(app, 'principal')
    assert 'Public demo:' in client.get('/').get_data(as_text=True)


def test_nothing_changes_without_demo_mode(app, data):
    page = app.test_client().get('/login').get_data(as_text=True)
    assert 'Public demo' not in page and 'Try the demo' not in page
    # The one-click field is ignored: no email and password, no sign-in.
    response = post(app.test_client(), '/login', {'demo_account': 'principal'})
    assert response.status_code == 200 and 'Enter your email and password' in response.get_data(as_text=True)


def test_the_offered_accounts_are_the_ones_seed_demo_creates(app, demo):
    offered = {(sign_in.role, sign_in.username) for sign_in in demo_mode.demo_sign_ins()}
    assert offered == {(role, username) for role, username, _ in demo.logins}


@pytest.mark.parametrize('key', ['principal', 'hod', 'teacher', 'student'])
def test_one_click_signs_in(app, demo, key):
    client, response = sign_in(app, key)
    assert response.status_code == 302
    assert client.get('/').status_code == 200
    user = signed_in_user(client)
    assert user is not None and user.role == ('student' if key == 'student' else key)


def test_each_visitor_gets_a_student_whose_phone_is_free(app, demo):
    first, _ = sign_in(app, 'student')
    assert signed_in_user(first).username == demo_mode.example_student_email()

    # Their phone is registered once they mark attendance; the next visitor gets another student.
    example = Student.query.filter_by(email=demo_mode.example_student_email()).one()
    example.device_id = '6f1d2c3b-0a9e-4c8d-8b7a-123456789abc'
    db.session.commit()
    second, _ = sign_in(app, 'student')
    other = signed_in_user(second)
    assert other.role == 'student' and other.username != demo_mode.example_student_email()


def test_visitors_cannot_change_sign_in_details(app, demo):
    client, _ = sign_in(app, 'principal')
    response = post(
        client,
        '/account',
        {'current_password': DEFAULT_DEMO_PASSWORD, 'new_password': NEW_PASSWORD, 'confirm_password': NEW_PASSWORD},
        follow_redirects=True,
    )
    assert 'sign-in details cannot be changed' in response.get_data(as_text=True)
    # The demo password still works for the next visitor.
    assert sign_in(app, 'principal')[1].status_code == 302

    teacher = User.query.filter_by(username=demo_mode.demo_sign_ins()[2].username).one()
    response = post(client, f'/accounts/{teacher.id}/toggle-active', follow_redirects=True)
    assert 'sign-in details cannot be changed' in response.get_data(as_text=True)
    db.session.expire_all()
    assert teacher.is_active is True


def test_signing_out_does_not_sign_out_other_visitors(app, demo):
    first, _ = sign_in(app, 'teacher')
    second, _ = sign_in(app, 'teacher')
    post(first, '/logout')
    assert first.get('/').status_code == 302
    assert second.get('/').status_code == 200


def test_failed_sign_ins_never_pause_a_demo_account_for_everyone(app):
    app.config['DEMO_MODE'] = True
    with app.test_request_context():
        assert not any(key.startswith('acct:') for key, *_ in _throttle_rules('a@example.com', '10.0.0.1'))
    app.config['DEMO_MODE'] = False
    with app.test_request_context():
        assert any(key.startswith('acct:') for key, *_ in _throttle_rules('a@example.com', '10.0.0.1'))


def test_seeding_again_is_not_blocked_by_the_guard(app, demo):
    # The nightly `flask seed-demo --reset --yes` runs outside a request, so the guard lets it through.
    seed_demo(DEFAULT_DEMO_PASSWORD, weeks=1, reset=True)
    assert sign_in(app, 'hod')[1].status_code == 302
