"""Ids no record can have, in addresses, query strings and forms: an answer, never a server error.

Past 64 bits SQLite refuses the value itself (OverflowError); past 32 bits PostgreSQL's INTEGER columns
cannot hold it. The test client raises unhandled errors, so a plain status check is enough.
"""

import io
from datetime import date, time

import pytest

from attendqr.extensions import db
from attendqr.models import Attendance, BellSchedule, Holiday, Student, Timetable, TimetableEntry
from attendqr.services.occurrences import find
from attendqr.utils import MAX_DB_INT, bounded_int, parse_int_value
from conftest import add_session, post

TOO_LARGE = [2**31, 2**63, 10**30]


@pytest.mark.parametrize('value', TOO_LARGE)
def test_numbers_are_limited_to_what_the_database_holds(value):
    assert bounded_int(str(value)) == MAX_DB_INT
    assert parse_int_value(str(-value)) == -MAX_DB_INT
    assert parse_int_value('42') == 42
    assert parse_int_value('abc') is None


@pytest.mark.parametrize('value', TOO_LARGE)
def test_an_oversized_id_in_any_address_is_like_any_unknown_id(app, data, client_for, value):
    client = client_for(data.principal)

    def answer(rule, record_id):
        arguments = {name: record_id if name.endswith('id') else 'x' for name in rule.arguments}
        with app.test_request_context():
            address = rule.build(arguments)[1]
        return (client.get(address) if 'GET' in rule.methods else post(client, address)).status_code

    checked = 0
    for rule in app.url_map.iter_rules():
        if '<int:' not in rule.rule:
            continue
        status = answer(rule, value)
        assert status == answer(rule, 999999), rule.rule
        assert status < 500, rule.rule
        checked += 1
    assert checked > 50


@pytest.mark.parametrize('value', TOO_LARGE)
@pytest.mark.parametrize(
    'address, names',
    [
        ('/students', ('department_id', 'semester_id', 'page')),
        ('/sessions', ('session_id',)),
        ('/reports', ('department_id', 'semester_id', 'subject_id', 'page')),
        ('/reports/analytics', ('department_id', 'semester_id', 'subject_id')),
        ('/reports/integrity', ('department_id', 'semester_id')),
        ('/reports/eligibility', ('department_id', 'semester_id')),
        ('/reports/shortage', ('department_id', 'semester_id')),
        ('/reports/routine', ('semester_id', 'teacher_id')),
        ('/reports/routine/export', ('semester_id', 'teacher_id')),
    ],
)
def test_an_oversized_id_in_a_query_string(data, client_for, address, names, value):
    client = client_for(data.principal)
    for name in names:
        assert client.get(f'{address}?{name}={value}').status_code in (200, 302, 404), name


def test_an_oversized_filter_matches_nothing_rather_than_everything(data, client_for):
    client = client_for(data.principal)
    assert 'Rahul Das' in client.get('/students').text
    assert 'Rahul Das' not in client.get(f'/students?department_id={10**30}').text


def test_marking_an_oversized_student_id_present_changes_nothing(data, client_for):
    class_session = add_session(data)
    response = post(
        client_for(data.teacher),
        f'/sessions/{class_session.id}/attendance',
        {'student_id': str(10**20), 'note': 'phone battery died'},
    )
    assert response.status_code == 302
    assert Attendance.query.count() == 0


def test_an_oversized_semester_in_a_student_form_is_refused(data, client_for):
    response = post(
        client_for(data.principal),
        f'/students/{data.student_id}/edit',
        {
            'name': 'Changed',
            'roll_no': 'MCA001',
            'email': data.student,
            'department_id': str(data.mca_id),
            'semester_id': str(10**20),
        },
    )
    assert response.status_code < 500
    db.session.expire_all()
    student = db.session.get(Student, data.student_id)
    assert (student.name, student.semester_id) == ('Rahul Das', data.sem1_id)


def test_an_oversized_semester_id_in_a_student_import(data, client_for):
    csv = f'name,roll_no,email,department_id,semester_id\nNew One,MCA900,new@example.com,{data.mca_id},{10**20}\n'
    response = post(
        client_for(data.principal),
        '/students/import',
        {'file': (io.BytesIO(csv.encode()), 'students.csv')},
        content_type='multipart/form-data',
    )
    assert response.status_code < 500
    assert Student.query.filter_by(roll_no='MCA900').count() == 0


@pytest.mark.parametrize('key', [f'extra-{10**30}', f'entry-{10**30}-2026-01-05'])
def test_an_oversized_id_in_a_class_key_names_no_class(app, data, key):
    assert find(key) is None


def test_a_class_key_at_the_end_of_the_calendar_names_no_class(app, data):
    version = Timetable(
        department_id=data.mca_id,
        semester_id=data.sem1_id,
        status='published',
        effective_from=date(2026, 1, 1),
    )
    entry = TimetableEntry(
        timetable=version, weekday=0, start_time=time(10), end_time=time(11), subject_id=data.subject_id
    )
    db.session.add_all([version, entry])
    db.session.commit()
    assert find(f'entry-{entry.id}-9999-12-31') is None


@pytest.mark.parametrize('scope', ['999999', str(10**30), 'abc', '²'])
def test_a_schedule_or_holiday_for_a_missing_department_is_not_found(data, client_for, scope):
    client = client_for(data.principal)
    holiday = {'scope': scope, 'title': 'Founders Day', 'start_date': '2026-08-03', 'end_date': '2026-08-03'}
    assert post(client, '/calendar/schedules', {'scope': scope, 'name': 'Weekday'}).status_code == 404
    assert post(client, '/calendar/holidays', holiday).status_code == 404
    assert BellSchedule.query.filter_by(name='Weekday').count() == 0
    assert Holiday.query.count() == 0


def test_a_schedule_for_a_department_that_exists_is_still_added(data, client_for):
    response = post(
        client_for(data.principal), '/calendar/schedules', {'scope': str(data.mca_id), 'name': 'MCA weekday'}
    )
    assert response.status_code == 302
    assert BellSchedule.query.filter_by(name='MCA weekday').one().department_id == data.mca_id
