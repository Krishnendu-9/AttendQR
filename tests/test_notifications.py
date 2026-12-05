"""Students hear about changes someone else made to their attendance, leave or eligibility."""

import html
from datetime import timedelta

from attendqr.extensions import db
from attendqr.models import Condonation, Department, LeaveRequest, Notification, Semester, SpotCheck, Student, User
from attendqr.services import notifications
from attendqr.utils import local_now, utc_now
from conftest import add_session, make_student, post


def page(response):
    return html.unescape(response.get_data(as_text=True))


def notices(username):
    account = User.query.filter_by(username=username).one()
    return Notification.query.filter_by(user_id=account.id).order_by(Notification.id).all()


def test_a_student_hears_when_marked_present_by_hand_and_reads_it_once(data, client_for):
    class_session = add_session(data)
    post(
        client_for(data.teacher),
        f'/sessions/{class_session.id}/attendance',
        {'student_id': data.student_id, 'note': 'Phone battery died'},
    )

    (notice,) = notices(data.student)
    assert notice.kind == 'attendance_added' and 'Phone battery died' in notice.message
    assert 'MCA101 - DBMS' in notice.message and notice.read_at is None

    student = client_for(data.student)
    assert 'Notifications, 1 new' in page(student.get('/student/attendance'))
    listed = page(student.get('/notifications'))
    assert 'Phone battery died' in listed and 'New' in listed
    assert notices(data.student)[0].read_at is not None
    assert 'Notifications, 1 new' not in page(student.get('/student/attendance'))


def test_a_student_hears_when_their_attendance_is_removed(data, client_for):
    class_session = add_session(data, present=[data.student_id])
    entry = class_session.attendances[0]
    post(
        client_for(data.teacher),
        f'/sessions/{class_session.id}/attendance/{entry.id}/remove',
        {'note': 'Marked by mistake'},
    )

    (notice,) = notices(data.student)
    assert notice.kind == 'attendance_removed' and 'Marked by mistake' in notice.message


def test_a_failed_spot_check_is_explained_to_the_student(data, client_for):
    class_session = add_session(data, present=[data.student_id])
    teacher = client_for(data.teacher)
    post(teacher, f'/sessions/{class_session.id}/spot-checks')
    check = SpotCheck.query.filter_by(session_id=class_session.id).one()
    post(teacher, f'/sessions/{class_session.id}/spot-checks/{check.id}', {'result': 'absent'})

    (notice,) = notices(data.student)
    assert notice.kind == 'spot_check_failed' and 'not in the room' in notice.message


def test_a_passed_spot_check_says_nothing(data, client_for):
    class_session = add_session(data, present=[data.student_id])
    teacher = client_for(data.teacher)
    post(teacher, f'/sessions/{class_session.id}/spot-checks')
    check = SpotCheck.query.filter_by(session_id=class_session.id).one()
    post(teacher, f'/sessions/{class_session.id}/spot-checks/{check.id}', {'result': 'present'})
    assert notices(data.student) == []


def test_everyone_whose_record_goes_with_a_deleted_session_hears_why(data, client_for):
    class_session = add_session(data, present=[data.student_id, data.student2_id])
    post(client_for(data.hod), f'/sessions/{class_session.id}/delete', {'note': 'Started for the wrong class'})

    for username in (data.student, data.student2):
        (notice,) = notices(username)
        assert notice.kind == 'session_deleted' and 'Started for the wrong class' in notice.message


def test_leave_decisions_and_reopening_reach_the_student(data, client_for):
    today = local_now().date()
    leave = LeaveRequest(
        student_id=data.student_id,
        start_date=today,
        end_date=today,
        kind='medical',
        reason='Fever',
        status=LeaveRequest.PENDING,
    )
    db.session.add(leave)
    db.session.commit()
    hod = client_for(data.hod)

    post(hod, f'/leave/{leave.id}/decide', {'decision': 'approve', 'note': 'Get well soon'})
    post(hod, f'/leave/{leave.id}/reopen', {'note': 'Approved the wrong request'})
    post(hod, f'/leave/{leave.id}/decide', {'decision': 'reject', 'note': 'No certificate'})

    approved, reopened, rejected = notices(data.student)
    assert approved.kind == 'leave_approved' and 'Get well soon' in approved.message
    assert reopened.kind == 'leave_reopened' and 'Approved the wrong request' in reopened.message
    assert rejected.kind == 'leave_rejected' and 'No certificate' in rejected.message
    assert approved.link == '/leave'


def test_condonation_granted_and_withdrawn_reach_the_student(data, client_for):
    department, semester = db.session.get(Department, data.mca_id), db.session.get(Semester, data.sem1_id)
    third = make_student('Third Student', 'MCA003', 'third@example.com', department, semester)
    db.session.commit()
    for n in range(10):
        add_session(data, days_ago=n, present=[third.id] if n < 7 else [])  # 70%: in the condonation band

    hod = client_for(data.hod)
    post(hod, f'/reports/eligibility/{data.sem1_id}/students/{third.id}/condone', {'note': 'Hospitalised in October'})
    condonation = Condonation.query.filter_by(student_id=third.id).one()
    post(hod, f'/reports/eligibility/condonations/{condonation.id}/revoke')

    granted, revoked = notices('third@example.com')
    assert granted.kind == 'condonation_granted' and 'may sit the exams' in granted.message
    assert 'Hospitalised' not in granted.message  # the reason may be private; the student is told the outcome
    assert revoked.kind == 'condonation_revoked'


def test_a_change_refused_for_a_locked_semester_leaves_no_notice(data, client_for):
    class_session = add_session(data)
    db.session.get(Semester, data.sem1_id).attendance_locked_at = utc_now()
    db.session.commit()
    post(
        client_for(data.teacher),
        f'/sessions/{class_session.id}/attendance',
        {'student_id': data.student_id, 'note': 'Phone battery died'},
    )
    assert notices(data.student) == []


def test_a_student_without_an_active_login_gets_no_notice(data, client_for):
    User.query.filter_by(username=data.student).one().is_active = False
    db.session.commit()
    class_session = add_session(data)
    post(
        client_for(data.teacher),
        f'/sessions/{class_session.id}/attendance',
        {'student_id': data.student_id, 'note': 'Phone battery died'},
    )
    assert class_session.attendances  # the change itself went ahead
    assert notices(data.student) == []


def test_each_student_sees_only_their_own(data, client_for):
    class_session = add_session(data)
    post(
        client_for(data.teacher),
        f'/sessions/{class_session.id}/attendance',
        {'student_id': data.student_id, 'note': 'Phone battery died'},
    )
    other = page(client_for(data.student2).get('/notifications'))
    assert 'Phone battery died' not in other and 'Nothing yet' in other
    assert notices(data.student)[0].read_at is None  # Priya's visit marks nothing of Rahul's


def test_staff_have_no_bell(data, client_for):
    teacher = client_for(data.teacher)
    assert 'aria-label="Notifications' not in page(teacher.get('/'))
    assert 'Nothing yet' in page(teacher.get('/notifications'))


def test_notices_past_the_keep_period_are_deleted(data):
    account = User.query.filter_by(username=data.student).one()
    old = Notification(
        user_id=account.id,
        kind='attendance_added',
        message='Old',
        created_at=utc_now() - timedelta(days=notifications.KEEP_DAYS + 1),
    )
    recent = Notification(user_id=account.id, kind='attendance_added', message='Recent', created_at=utc_now())
    db.session.add_all([old, recent])
    db.session.commit()

    assert notifications.purge_old() == 1
    db.session.expire_all()
    assert [n.message for n in notices(data.student)] == ['Recent']


def test_a_long_message_is_shortened_to_fit(data):
    notice = notifications.notify_student(db.session.get(Student, data.student_id), 'attendance_added', 'x' * 400)
    assert len(notice.message) == notifications.MAX_MESSAGE and notice.message.endswith('…')
