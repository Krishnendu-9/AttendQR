"""Property-based tests (Hypothesis): rules that must hold for every input, not just the examples we thought of.

- classes_needed_for_target gives the smallest number of classes that reaches the target.
- The student dashboard, the report matrix and the shortage list agree on every student's
  numbers, for random classes with late joiners, approved leave, void sessions and subjects
  that do not count. The README promises "one counting rule"; this checks the three places
  that count give the same answer.
- They also match a plain reference (expected_counts), written from the rules as the README
  and GUIDE state them, with no code shared with services/counting.py. Three views agreeing
  would not catch a mistake in the rule they share; this would.
- Marking a student present never lowers their percentage.

Each example builds its own semester in the test's database, so examples do not see each other.
"""

import itertools
from datetime import timedelta

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from attendqr.extensions import db
from attendqr.models import Attendance, ClassSession, LeaveRequest, Semester, Student, Subject
from attendqr.services.leave import approve
from attendqr.services.reports import (
    ReportFilters,
    build_attendance_matrix,
    build_shortage_report,
    build_student_attendance_summary,
    classes_needed_for_target,
)
from attendqr.utils import local_now, to_local, utc_now

# Database examples are slow; enough of them to find the corners, few enough for a quick suite.
DATABASE_EXAMPLES = settings(
    max_examples=30,
    deadline=None,
    suppress_health_check=[HealthCheck.function_scoped_fixture, HealthCheck.too_slow],
)

# ── classes_needed_for_target ────────────────────────────────


@given(total=st.integers(0, 5000), target=st.integers(1, 99), choice=st.data())
def test_classes_needed_is_the_fewest_that_reach_the_target(total, target, choice):
    attended = choice.draw(st.integers(0, total))
    needed = classes_needed_for_target(attended, total, target)

    def reaches(extra):
        return (attended + extra) * 100 >= target * (total + extra)

    assert needed >= 0
    if total == 0:
        assert needed == 0
    else:
        assert reaches(needed)
        assert needed == 0 or not reaches(needed - 1)


# ── Random classes ───────────────────────────────────────────

MAX_STUDENTS, MAX_SESSIONS, DAYS = 4, 8, 20
# How a session's subject counts: two ordinary subjects, one that does not count, one special.
SUBJECT_KINDS = ('counted', 'counted_too', 'not_counted', 'special')

students_strategy = st.lists(
    st.fixed_dictionaries(
        {
            # None: in the class from the start; otherwise added this many days ago.
            'joined_days_ago': st.none() | st.integers(0, DAYS),
            # None, or approved leave starting this many days ago and lasting this many extra days.
            'leave': st.none() | st.tuples(st.integers(0, DAYS), st.integers(0, 5)),
        }
    ),
    min_size=1,
    max_size=MAX_STUDENTS,
)
sessions_strategy = st.lists(
    st.fixed_dictionaries(
        {
            'days_ago': st.integers(0, DAYS),
            'kind': st.sampled_from(SUBJECT_KINDS),
            # A deactivated session with nobody present is void and counts for no one.
            'active': st.booleans(),
        }
    ),
    min_size=1,
    max_size=MAX_SESSIONS,
)
present_strategy = st.sets(st.tuples(st.integers(0, MAX_STUDENTS - 1), st.integers(0, MAX_SESSIONS - 1)))

_class_numbers = itertools.count(1)


def build_class(data, students, sessions, present):
    """A new semester in the MCA department holding the generated class. Returns (semester, students, sessions)."""
    number = next(_class_numbers)
    semester = Semester(name=f'Property {number}', department_id=data.mca_id)
    db.session.add(semester)
    db.session.flush()

    subjects = {}
    for kind in SUBJECT_KINDS:
        subjects[kind] = Subject(
            name=f'{kind} {number}',
            paper_code=f'P{number}{kind[:3].upper()}',
            department_id=data.mca_id,
            semester_id=semester.id,
            teacher_id=data.teacher_id,
            counts_towards_attendance=kind != 'not_counted',
            is_special=kind == 'special',
        )
    db.session.add_all(subjects.values())

    now, today = utc_now(), local_now().date()
    student_rows = []
    for index, spec in enumerate(students):
        joined = spec['joined_days_ago']
        student = Student(
            name=f'Student {number}-{index}',
            roll_no=f'P{number}S{index}',
            email=f'p{number}s{index}@example.com',
            department_id=data.mca_id,
            semester_id=semester.id,
            class_joined_at=None if joined is None else now - timedelta(days=joined),
        )
        db.session.add(student)
        student_rows.append(student)
    db.session.flush()

    for student, spec in zip(student_rows, students, strict=True):
        if spec['leave']:
            starts_ago, extra_days = spec['leave']
            start = today - timedelta(days=starts_ago)
            leave = LeaveRequest(
                student_id=student.id,
                start_date=start,
                end_date=start + timedelta(days=extra_days),
                kind='medical',
                reason='Property test',
            )
            approve(leave)
            db.session.add(leave)

    session_rows = []
    for spec in sessions:
        created = now - timedelta(days=spec['days_ago'], minutes=len(session_rows))
        class_session = ClassSession(
            subject_id=subjects[spec['kind']].id,
            teacher_id=data.teacher_id,
            created_at=created,
            expires_at=created + timedelta(minutes=30),
            is_active=spec['active'],
        )
        db.session.add(class_session)
        session_rows.append(class_session)
    db.session.flush()

    for student_index, session_index in present:
        if student_index < len(student_rows) and session_index < len(session_rows):
            db.session.add(
                Attendance(
                    student_id=student_rows[student_index].id,
                    session_id=session_rows[session_index].id,
                    timestamp=session_rows[session_index].created_at,
                )
            )
    db.session.commit()
    return semester, student_rows, session_rows


def whole_class(data, semester):
    return ReportFilters(
        department_id=data.mca_id,
        semester_id=semester.id,
        subject_id=None,
        parsed_from=None,
        parsed_to=None,
        date_from='',
        date_to='',
        error=None,
    )


@DATABASE_EXAMPLES
@given(students=students_strategy, sessions=sessions_strategy, present=present_strategy)
def test_dashboard_report_and_shortage_list_agree(app, data, students, sessions, present):
    semester, student_rows, _ = build_class(data, students, sessions, present)
    with app.test_request_context():
        _, matrix = build_attendance_matrix(whole_class(data, semester))
        # At 100%, everyone who missed any counted class is on the list.
        shortage = build_shortage_report(whole_class(data, semester), 100)['rows']
    matrix_by_id = {row['student'].id: row for row in matrix}
    shortage_by_id = {row['student'].id: row for row in shortage}

    for student in student_rows:
        summary = build_student_attendance_summary(student)
        dashboard = (summary['overall_attended'], summary['overall_total'])
        row = matrix_by_id[student.id]

        assert dashboard == (row['total'], row['counted'])
        assert 0 <= dashboard[0] <= dashboard[1] <= len(sessions)
        if student.id in shortage_by_id:
            listed = shortage_by_id[student.id]
            assert (listed['attended'], listed['total']) == dashboard
        else:
            assert dashboard[0] == dashboard[1]


def expected_counts(sessions, present, student_rows, session_rows):
    """{student id: (attended, held)}, worked out from the generated class alone.

    The rules, as the README and GUIDE state them:
    - subjects that do not count, and special classes, are never classes held;
    - a session deactivated with nobody present is void;
    - a session held before a student joined is not theirs, unless they were marked present;
    - a session on a day of approved leave counts neither way, even if they were marked present;
    - every other session is held, and attended if they were marked present.
    """
    present = {(s, c) for s, c in present if s < len(student_rows) and c < len(session_rows)}
    sessions_with_anyone = {c for _, c in present}
    leave_days = {
        row.student_id: (row.start_date, row.end_date)
        for row in LeaveRequest.query.filter(LeaveRequest.student_id.in_([s.id for s in student_rows]))
    }
    counts = {}
    for s, student in enumerate(student_rows):
        attended = held = 0
        for c, (spec, row) in enumerate(zip(sessions, session_rows, strict=True)):
            marked = (s, c) in present
            if spec['kind'] in ('not_counted', 'special'):
                continue
            if not spec['active'] and c not in sessions_with_anyone:
                continue
            if not marked and student.class_joined_at is not None and row.created_at < student.class_joined_at:
                continue
            if student.id in leave_days:
                first, last = leave_days[student.id]
                if first <= to_local(row.created_at).date() <= last:
                    continue
            held += 1
            attended += marked
        counts[student.id] = (attended, held)
    return counts


@DATABASE_EXAMPLES
@given(students=students_strategy, sessions=sessions_strategy, present=present_strategy)
def test_the_counting_rule_matches_a_plain_reference(app, data, students, sessions, present):
    semester, student_rows, session_rows = build_class(data, students, sessions, present)
    expected = expected_counts(sessions, present, student_rows, session_rows)
    with app.test_request_context():
        _, matrix = build_attendance_matrix(whole_class(data, semester))
    matrix_by_id = {row['student'].id: row for row in matrix}

    for student in student_rows:
        summary = build_student_attendance_summary(student)
        assert (summary['overall_attended'], summary['overall_total']) == expected[student.id]
        assert (matrix_by_id[student.id]['total'], matrix_by_id[student.id]['counted']) == expected[student.id]


@DATABASE_EXAMPLES
@given(students=students_strategy, sessions=sessions_strategy, present=present_strategy, choice=st.data())
def test_marking_a_student_present_never_lowers_their_percentage(app, data, students, sessions, present, choice):
    _, student_rows, session_rows = build_class(data, students, sessions, present)
    student = choice.draw(st.sampled_from(student_rows))
    marked = {entry.session_id for entry in Attendance.query.filter_by(student_id=student.id)}
    unmarked = [s for s in session_rows if s.id not in marked]
    if not unmarked:
        return
    class_session = choice.draw(st.sampled_from(unmarked))

    before = build_student_attendance_summary(student)['overall_percentage']
    db.session.add(Attendance(student_id=student.id, session_id=class_session.id, timestamp=class_session.created_at))
    db.session.commit()
    after = build_student_attendance_summary(student)['overall_percentage']

    assert after >= before
