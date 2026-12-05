"""QR sessions and the student scan → attend → mark flow."""

import time
import uuid
from datetime import timedelta

from itsdangerous import TimestampSigner

from attendqr.extensions import db
from attendqr.models import Attendance, ClassSession, Student, Teacher, User
from attendqr.services.qr import make_qr_token
from attendqr.utils import utc_now
from conftest import PASSWORD, login, post, post_json


def create_session(client, data, **overrides):
    form = {
        'class_mode': 'regular',
        'department_id': data.mca_id,
        'semester_id': data.sem1_id,
        'subject_id': data.subject_id,
        'duration': 30,
    }
    form.update(overrides)
    response = post(client, '/sessions', form)
    assert response.status_code == 302, response.get_data(as_text=True)
    return ClassSession.query.order_by(ClassSession.id.desc()).first()


def scan_and_mark(client, class_session):
    scan = client.get(f'/scan/{make_qr_token(class_session.id)}')
    assert scan.status_code == 302 and scan.headers['Location'].endswith('/attend')
    return post_json(client, '/attend/mark')


def test_full_scan_flow_marks_attendance_once(data, client_for):
    class_session = create_session(client_for(data.teacher), data)
    student = client_for(data.student)

    attend = student.get(f'/scan/{make_qr_token(class_session.id)}', follow_redirects=True)
    assert 'Mark My Attendance' in attend.get_data(as_text=True)

    result = post_json(student, '/attend/mark').get_json()
    assert result == {'success': True, 'message': 'Attendance marked for Rahul Das'}
    assert Attendance.query.filter_by(session_id=class_session.id).count() == 1
    assert db.session.get(Student, data.student_id).device_id

    again = scan_and_mark(student, class_session).get_json()
    assert again['success'] is False and 'already' in again['message'].lower()


def test_scan_survives_login_and_first_password_change(app, data, client_for):
    """A student who is not logged in still has time to log in and replace the roll-number password."""
    class_session = create_session(client_for(data.teacher), data)
    account = User.query.filter_by(username=data.student).one()
    account.must_change_password = True
    db.session.commit()

    phone = app.test_client()
    scan = phone.get(f'/scan/{make_qr_token(class_session.id)}')
    attend = phone.get(scan.headers['Location'])
    assert '/login?next=%2Fattend' in attend.headers['Location']

    login_page = phone.get(attend.headers['Location']).get_data(as_text=True)
    assert 'name="next" value="/attend"' in login_page
    after_login = post(phone, '/login', {'username': data.student, 'password': PASSWORD, 'next': '/attend'})
    assert after_login.headers['Location'].endswith('/attend')
    forced = phone.get('/attend')
    assert forced.headers['Location'].endswith('/account?next=/attend')

    changed = post(
        phone,
        '/account',
        {
            'current_password': PASSWORD,
            'new_password': 'MyOwnPass1',
            'confirm_password': 'MyOwnPass1',
            'next': '/attend',
        },
    )
    assert changed.headers['Location'].endswith('/attend')
    assert post_json(phone, '/attend/mark').get_json()['success'] is True


def test_logged_in_student_who_must_change_password_keeps_the_scan(app, data, client_for):
    class_session = create_session(client_for(data.teacher), data)
    account = User.query.filter_by(username=data.student).one()
    account.must_change_password = True
    db.session.commit()

    phone = app.test_client()
    login(phone, data.student)
    scan = phone.get(f'/scan/{make_qr_token(class_session.id)}')
    assert scan.headers['Location'].endswith('/attend')
    assert phone.get('/attend').headers['Location'].endswith('/account?next=/attend')

    post(
        phone,
        '/account',
        {
            'current_password': PASSWORD,
            'new_password': 'MyOwnPass1',
            'confirm_password': 'MyOwnPass1',
            'next': '/attend',
        },
    )
    assert post_json(phone, '/attend/mark').get_json()['success'] is True


def test_one_phone_cannot_mark_for_several_students(app, data, client_for):
    class_session = create_session(client_for(data.teacher), data)
    phone = app.test_client()

    login(phone, data.student)
    assert scan_and_mark(phone, class_session).get_json()['success'] is True
    post(phone, '/logout')

    login(phone, data.student2)  # same browser, same device cookie
    page = phone.get(f'/scan/{make_qr_token(class_session.id)}', follow_redirects=True)
    assert 'Device Verification Failed' in page.get_data(as_text=True)
    response = post_json(phone, '/attend/mark')
    assert response.status_code == 403
    assert 'already registered to another student' in response.get_json()['message']
    assert Attendance.query.filter_by(session_id=class_session.id).count() == 1


def test_registered_student_cannot_use_another_device(app, data, client_for):
    class_session = create_session(client_for(data.teacher), data)
    assert scan_and_mark(client_for(data.student), class_session).get_json()['success'] is True

    second_session = create_session(client_for(data.teacher), data, subject_id=data.subject2_id)
    other_phone = client_for(data.student)
    response = scan_and_mark(other_phone, second_session)
    assert response.status_code == 403
    assert 'locked to a different device' in response.get_json()['message']


def test_teacher_can_reset_device_lock(data, client_for):
    student = db.session.get(Student, data.student_id)
    student.device_id = '11111111-2222-3333-4444-555555555555'
    db.session.commit()
    post(client_for(data.teacher), f'/students/{data.student_id}/reset-device')
    assert db.session.get(Student, data.student_id).device_id is None


def test_teacher_resets_device_locks_only_in_classes_they_teach(data, client_for):
    """The teacher has subjects in Semester 1 only; the HOD may reset anyone in the department."""
    device = '11111111-2222-3333-4444-555555555555'
    other_class = Student.query.filter_by(email=data.sem2_student).one()
    other_class.device_id = device
    db.session.commit()
    teacher = client_for(data.teacher)

    assert 'Reset device' not in teacher.get(f'/students/{other_class.id}').get_data(as_text=True)
    assert 'Reset device' in teacher.get(f'/students/{data.student_id}').get_data(as_text=True)
    assert post(teacher, f'/students/{other_class.id}/reset-device').status_code == 403
    db.session.expire_all()
    assert db.session.get(Student, other_class.id).device_id == device

    post(client_for(data.hod), f'/students/{other_class.id}/reset-device')
    db.session.expire_all()
    assert db.session.get(Student, other_class.id).device_id is None


def test_expired_qr_token_is_rejected(monkeypatch, data, client_for):
    class_session = create_session(client_for(data.teacher), data)
    monkeypatch.setattr(TimestampSigner, 'get_timestamp', lambda self: int(time.time()) - 120)
    stale = make_qr_token(class_session.id)
    monkeypatch.undo()

    response = client_for(data.student).get(f'/scan/{stale}')
    assert response.status_code == 410
    assert 'QR Expired' in response.get_data(as_text=True)


def test_permanent_session_token_no_longer_works(data, client_for):
    # The first version put a permanent random id (a UUID) in the QR; only signed, expiring tokens work now.
    create_session(client_for(data.teacher), data)
    legacy_token = str(uuid.uuid4())
    student = client_for(data.student)
    assert student.get(f'/scan/{legacy_token}').status_code == 404
    assert post_json(student, '/attend/mark', {'token': legacy_token}).status_code == 410


def test_marking_requires_a_fresh_scan(data, client_for):
    create_session(client_for(data.teacher), data)
    response = post_json(client_for(data.student), '/attend/mark')
    assert response.status_code == 410


def test_wrong_class_is_refused(data, client_for):
    class_session = create_session(client_for(data.teacher), data)
    late = client_for(data.sem2_student)
    page = late.get(f'/scan/{make_qr_token(class_session.id)}', follow_redirects=True)
    assert 'Wrong Class' in page.get_data(as_text=True)
    assert post_json(late, '/attend/mark').status_code == 403


def test_deactivated_session_stops_accepting_scans(data, client_for):
    teacher = client_for(data.teacher)
    class_session = create_session(teacher, data)
    token = make_qr_token(class_session.id)
    post(teacher, f'/sessions/{class_session.id}/deactivate')
    response = client_for(data.student).get(f'/scan/{token}')
    assert response.status_code == 410
    assert 'QR Deactivated' in response.get_data(as_text=True)


def test_session_qr_endpoint(data, client_for):
    teacher = client_for(data.teacher)
    class_session = create_session(teacher, data)

    body = teacher.get(f'/api/sessions/{class_session.id}/qr').get_json()
    assert body['image'].startswith('data:image/png;base64,')
    assert body['present'] == 0  # the session view compares this to refresh its attendance list
    page = teacher.get(f'/sessions?session_id={class_session.id}').get_data(as_text=True)
    assert 'id="qr-attendance" data-present="0"' in page
    assert body['scan_url'].startswith('http://attendqr.test/scan/')

    assert client_for(data.student).get(f'/api/sessions/{class_session.id}/qr').status_code == 403
    assert client_for(data.other_teacher).get(f'/api/sessions/{class_session.id}/qr').status_code == 403

    class_session.expires_at = utc_now() - timedelta(minutes=1)
    db.session.commit()
    assert teacher.get(f'/api/sessions/{class_session.id}/qr').status_code == 410


def test_arbitrary_qr_image_endpoint_is_gone(data, client_for):
    assert client_for(data.teacher).get('/qr-code-image?text=hello').status_code == 404


def test_generate_qr_validation_shows_message_instead_of_bare_400(data, client_for):
    teacher = client_for(data.teacher)
    response = post(
        teacher,
        '/sessions',
        {
            'class_mode': 'regular',
            'department_id': data.mca_id,
            'semester_id': data.sem1_id,
            'subject_id': data.subject_id,
            'duration': 999,
        },
        follow_redirects=True,
    )
    assert response.status_code == 200
    assert 'Duration must be between 1 and 180 minutes.' in response.get_data(as_text=True)
    assert ClassSession.query.count() == 0


def test_no_qr_png_files_are_written(app, data, client_for):
    import os

    qr_dir = os.path.join(app.static_folder, 'qrcodes')
    before = set(os.listdir(qr_dir)) if os.path.isdir(qr_dir) else set()
    create_session(client_for(data.teacher), data)
    after = set(os.listdir(qr_dir)) if os.path.isdir(qr_dir) else set()
    assert after == before


def test_teacher_names_are_not_injected_as_html(data, client_for):
    teacher = db.session.get(Teacher, data.teacher_id)
    teacher.name = '<img src=x onerror=alert(1)>'
    db.session.commit()
    principal = client_for(data.principal)
    subjects = principal.get(f'/api/semesters/{data.sem1_id}/subjects').get_json()
    assert subjects[0]['teacher_name'] == '<img src=x onerror=alert(1)>'  # data only; rendered with new Option()
    html = principal.get('/sessions').get_data(as_text=True)
    assert 'innerHTML = `<option' not in html
    assert '<img src=x' not in principal.get('/teachers').get_data(as_text=True)


def test_special_class_without_teacher(data, client_for):
    class_session = create_session(
        client_for(data.hod), data, class_mode='special', special_title='Aptitude <Workshop> & Q&A', subject_id=''
    )
    assert class_session.special_title == 'Aptitude <Workshop> & Q&A'
    assert class_session.teacher_id is None


def test_a_generate_form_sent_twice_opens_the_first_session(data, client_for):
    """A double click, or the browser sending the form again, must not hold the class twice."""
    import re

    teacher = client_for(data.teacher)
    token = re.search(
        r'name="create_token" value="([0-9a-f]{32})"', teacher.get('/sessions').get_data(as_text=True)
    ).group(1)
    form = {
        'class_mode': 'regular',
        'department_id': data.mca_id,
        'semester_id': data.sem1_id,
        'subject_id': data.subject_id,
        'duration': 30,
        'create_token': token,
    }
    first = post(teacher, '/sessions', form)
    second = post(teacher, '/sessions', form)
    assert ClassSession.query.count() == 1
    assert first.headers['Location'] == second.headers['Location']

    # Another form (a new token), or one without a token, is another class.
    post(teacher, '/sessions', {**form, 'create_token': uuid.uuid4().hex})
    post(teacher, '/sessions', {key: value for key, value in form.items() if key != 'create_token'})
    assert ClassSession.query.count() == 3


def test_someone_elses_token_opens_nothing_of_theirs(data, client_for):
    """The HOD of another department sends a token they saw: they get their own session, not a way in."""
    from attendqr.models import Subject

    first = ClassSession(
        subject_id=data.subject_id, expires_at=utc_now() + timedelta(minutes=30), create_token='a' * 32
    )
    db.session.add(first)
    db.session.commit()
    other_subject = Subject(
        name='Maths',
        department_id=data.other_id,
        semester_id=data.other_sem_id,
        teacher_id=Teacher.query.filter_by(email='ravi@college.example').one().id,
    )
    db.session.add(other_subject)
    db.session.commit()
    ravi = client_for(data.other_teacher)
    response = post(
        ravi,
        '/sessions',
        {
            'class_mode': 'regular',
            'department_id': data.other_id,
            'semester_id': data.other_sem_id,
            'subject_id': other_subject.id,
            'duration': 30,
            'create_token': 'a' * 32,
        },
    )
    created = ClassSession.query.filter_by(subject_id=other_subject.id).one()
    assert response.headers['Location'].endswith(f'session_id={created.id}')
    assert created.create_token is None
