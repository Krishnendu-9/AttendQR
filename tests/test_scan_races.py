"""Two confirmations at the same moment: the database decides, and the loser gets a clear answer.

Every check in mark_attendance runs before the insert, so two requests can both pass them.
These tests hold both requests at the insert (a barrier in place of the timestamp call, which
comes after the last check) and release them together. The unique indexes on (student, session),
the scan grant and the device must then keep exactly one row, and the request that lost must
get a 409 or 403 with the right message, never a 500.

They run on SQLite by default and on PostgreSQL in CI (TEST_DATABASE_URL), where the second
insert waits on the first one's row lock instead of SQLite's write lock.
"""

import threading
from concurrent.futures import ThreadPoolExecutor

import pytest

from attendqr.blueprints.attendance import scan
from attendqr.extensions import db
from attendqr.models import Attendance, Student
from attendqr.services.qr import make_qr_token
from conftest import add_session, csrf_token, login

BARRIER_TIMEOUT_SECONDS = 10


@pytest.fixture
def confirm_together(app, monkeypatch):
    """Send /attend/mark from every client at once, each request in its own thread and app context.

    Returns [(status, json)] in the order of the clients.
    """

    def run(*clients):
        barrier = threading.Barrier(len(clients), timeout=BARRIER_TIMEOUT_SECONDS)
        real_now = scan.utc_now

        def now_after_everyone_passed_the_checks():
            barrier.wait()
            return real_now()

        monkeypatch.setattr(scan, 'utc_now', now_after_everyone_passed_the_checks)
        headers = [{'X-CSRFToken': csrf_token(client)} for client in clients]

        def confirm(index):
            # A thread has no app context; its own one gives the request its own database session.
            with app.app_context():
                response = clients[index].post('/attend/mark', json={}, headers=headers[index])
                return response.status_code, response.get_json()

        with ThreadPoolExecutor(len(clients)) as pool:
            results = list(pool.map(confirm, range(len(clients))))
        db.session.expire_all()
        return results

    return run


def scan_on_new_phone(app, class_session):
    phone = app.test_client()
    assert phone.get(f'/scan/{make_qr_token(class_session.id)}').status_code == 302
    return phone


def copy_of(app, source, *cookies):
    browser = app.test_client()
    for name in cookies:
        browser.set_cookie(name, source.get_cookie(name).value)
    return browser


def statuses(results):
    return sorted(status for status, _ in results)


def loser(results):
    return next(body for status, body in results if status != 200)


def test_a_double_tap_marks_once_and_the_second_tap_hears_it_is_already_marked(app, data, confirm_together):
    class_session = add_session(data)
    phone = scan_on_new_phone(app, class_session)
    login(phone, data.student)
    second_tab = copy_of(app, phone, 'session', 'device_id')

    results = confirm_together(phone, second_tab)

    assert statuses(results) == [200, 409]
    assert loser(results)['message'] == scan.ALREADY_MARKED_MESSAGE
    assert Attendance.query.filter_by(session_id=class_session.id).count() == 1


def test_a_copied_grant_used_by_two_students_at_once_marks_only_one(app, data, confirm_together):
    class_session = add_session(data)
    phone = scan_on_new_phone(app, class_session)
    first = copy_of(app, phone, 'session', 'device_id')
    second = copy_of(app, phone, 'session', 'device_id')
    login(first, data.student)
    login(second, data.student2)

    results = confirm_together(first, second)

    assert statuses(results) == [200, 409]
    assert loser(results)['message'] == scan.GRANT_USED_MESSAGE
    entries = Attendance.query.filter_by(session_id=class_session.id).all()
    assert len(entries) == 1
    # The phone went to whoever won, and only to them.
    owners = Student.query.filter(Student.device_id.isnot(None)).all()
    assert [owner.id for owner in owners] == [entries[0].student_id]


def test_one_phone_registering_for_two_students_at_once_goes_to_one_of_them(app, data, confirm_together):
    class_session = add_session(data)
    phone = scan_on_new_phone(app, class_session)
    # A second browser with the same device cookie, which scans for itself: a different grant.
    other_browser = copy_of(app, phone, 'device_id')
    assert other_browser.get(f'/scan/{make_qr_token(class_session.id)}').status_code == 302
    login(phone, data.student)
    login(other_browser, data.student2)

    results = confirm_together(phone, other_browser)

    assert statuses(results) == [200, 403]
    assert loser(results)['message'] == scan.DEVICE_TAKEN_MESSAGE
    assert Attendance.query.filter_by(session_id=class_session.id).count() == 1
    assert Student.query.filter(Student.device_id.isnot(None)).count() == 1
