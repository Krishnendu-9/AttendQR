"""The tamper-evident activity log, and locking a semester's attendance."""

import html
from datetime import timedelta

from attendqr.extensions import db
from attendqr.models import ActivityLog, AuditChain, LeaveRequest, Semester, SpotCheck, Student, User
from attendqr.services.audit import seal_pending, verify_chain
from attendqr.services.qr import make_qr_token
from attendqr.utils import local_now
from conftest import add_session, post, post_json


def page(response):
    return html.unescape(response.get_data(as_text=True))


def logged_actions(client, data, count=3):
    """Make `count` logged changes through real requests (each seals its own entry)."""
    for n in range(count):
        post(client, '/semesters', {'name': f'Extra {n}', 'department_id': data.mca_id})


# ── Audit chain ──────────────────────────────────────────────


def test_entries_are_sealed_by_the_request_that_wrote_them(data, client_for):
    logged_actions(client_for(data.principal), data)

    entries = ActivityLog.query.order_by(ActivityLog.chain_seq).all()
    assert entries and all(e.chain_seq and len(e.entry_hash) == 64 for e in entries)
    check = verify_chain()
    assert check.ok and check.unsealed == 0 and check.entries == len(entries)
    head = db.session.get(AuditChain, 1)
    assert (head.last_seq, head.last_hash) == (entries[-1].chain_seq, entries[-1].entry_hash)


def test_changing_a_sealed_entry_is_detected(data, client_for):
    logged_actions(client_for(data.principal), data)
    entry = ActivityLog.query.filter(ActivityLog.action == 'semester_created').first()
    entry.description = 'Nothing happened here.'
    db.session.commit()

    check = verify_chain()
    assert not check.ok and f"Entry {entry.chain_seq}" in check.problems[0] and 'changed' in check.problems[0]


def test_deleting_a_sealed_entry_is_detected(data, client_for):
    logged_actions(client_for(data.principal), data)
    middle = ActivityLog.query.order_by(ActivityLog.chain_seq).all()[1]
    db.session.delete(middle)
    db.session.commit()

    assert any('missing' in problem for problem in verify_chain().problems)


def test_removing_the_newest_entries_is_detected_against_the_head(data, client_for):
    logged_actions(client_for(data.principal), data)
    db.session.delete(ActivityLog.query.order_by(ActivityLog.chain_seq.desc()).first())
    db.session.commit()

    assert any('newest entries were removed' in problem for problem in verify_chain().problems)


def test_deleting_an_account_does_not_look_like_tampering(data, client_for):
    hod = User.query.filter_by(username=data.hod).one()
    hod_id = hod.id
    logged_actions(client_for(data.hod), data, count=2)  # sign-in and changes, all with the HOD as actor
    written = ActivityLog.query.filter_by(actor_user_id=hod_id).count()
    assert written >= 3

    # Deleting the account sets actor_user_id to NULL on its entries (a foreign key cascade).
    post(client_for(data.principal), f'/accounts/{hod_id}/delete')
    db.session.expire_all()
    assert db.session.get(User, hod_id) is None
    assert ActivityLog.query.filter_by(actor_username=data.hod, actor_user_id=None).count() == written
    assert verify_chain().ok


def test_entries_written_outside_requests_are_counted_until_sealed(app, data):
    db.session.add(ActivityLog(actor_username='script', action='x', description='d', created_at=local_now()))
    db.session.commit()
    assert verify_chain().unsealed >= 1

    result = app.test_cli_runner().invoke(args=['verify-audit', '--seal'])
    assert result.exit_code == 0 and 'intact' in result.output and 'Head: entry' in result.output
    assert verify_chain().unsealed == 0


def test_a_missing_head_starts_again_when_nothing_was_sealed(app, data):
    """As after an old `seed-demo --reset`, which deleted the head with everything else."""
    AuditChain.query.delete()
    db.session.add(ActivityLog(actor_username='script', action='x', description='d', created_at=local_now()))
    db.session.commit()

    check = verify_chain()
    assert not check.ok and 'verify-audit --seal' in check.problems[0]  # not "intact" with nothing checked

    result = app.test_cli_runner().invoke(args=['verify-audit', '--seal'])
    assert result.exit_code == 0 and 'intact' in result.output, result.output
    assert verify_chain().entries >= 1 and verify_chain().unsealed == 0


def test_a_missing_head_after_sealing_is_reported_not_replaced(app, data, client_for):
    logged_actions(client_for(data.principal), data)
    AuditChain.query.delete()
    db.session.commit()

    assert seal_pending() == 0 and db.session.get(AuditChain, 1) is None
    result = app.test_cli_runner().invoke(args=['verify-audit'])
    assert result.exit_code == 1 and 'head record is missing' in result.output


def test_verify_audit_fails_on_tampering(app, data, client_for):
    logged_actions(client_for(data.principal), data)
    ActivityLog.query.filter(ActivityLog.chain_seq == 1).update({'action': 'nothing'})
    db.session.commit()

    result = app.test_cli_runner().invoke(args=['verify-audit'])
    assert result.exit_code == 1 and 'was changed after it was sealed' in result.output


def recorded_head():
    head = db.session.get(AuditChain, 1)
    return f'{head.last_seq}:{head.last_hash}'


def cut_off_newest_entry_with_the_head():
    """What someone with database access can do: delete the newest entry and rewind the head to match."""
    newest, previous = ActivityLog.query.order_by(ActivityLog.chain_seq.desc()).limit(2).all()
    head = db.session.get(AuditChain, 1)
    head.last_seq, head.last_hash = previous.chain_seq, previous.entry_hash
    db.session.delete(newest)
    db.session.commit()


def test_verify_audit_prints_the_head_it_takes_back(app, data, client_for):
    logged_actions(client_for(data.principal), data)
    head = recorded_head()

    result = app.test_cli_runner().invoke(args=['verify-audit'])
    assert result.exit_code == 0 and head in result.output

    result = app.test_cli_runner().invoke(args=['verify-audit', '--head', head])
    assert result.exit_code == 0 and 'intact' in result.output and 'Compared with the head' in result.output


def test_cutting_off_the_newest_entries_with_the_head_is_caught_by_a_recorded_head(app, data, client_for):
    logged_actions(client_for(data.principal), data)
    head = recorded_head()
    cut_off_newest_entry_with_the_head()

    assert verify_chain().ok  # undetectable from the database alone
    result = app.test_cli_runner().invoke(args=['verify-audit', '--head', head])
    assert result.exit_code == 1 and 'newest entries were removed since' in result.output


def test_a_chain_rewritten_past_a_recorded_head_is_caught(app, data, client_for):
    """After cutting entries off, new ones reuse their numbers; the recorded entry then differs."""
    client = client_for(data.principal)
    logged_actions(client, data)
    head = recorded_head()
    cut_off_newest_entry_with_the_head()
    post(client, '/semesters', {'name': 'Later', 'department_id': data.mca_id})

    assert verify_chain().ok
    result = app.test_cli_runner().invoke(args=['verify-audit', '--head', head])
    assert result.exit_code == 1 and 'differs from the head recorded earlier' in result.output


def test_verify_audit_refuses_a_head_it_cannot_read(app, data):
    result = app.test_cli_runner().invoke(args=['verify-audit', '--head', '12:not-a-hash'])
    assert result.exit_code != 0 and 'neither SEQ:HASH' in result.output


# ── Semester lock ────────────────────────────────────────────


def lock(client, data, semester_id=None):
    return post(client, f'/semesters/{semester_id or data.sem1_id}/lock', follow_redirects=True)


def test_hod_locks_and_only_the_principal_unlocks_with_a_reason(data, client_for):
    hod, principal = client_for(data.hod), client_for(data.principal)
    assert post(client_for(data.teacher), f'/semesters/{data.sem1_id}/lock').status_code == 403

    assert 'is locked' in page(lock(hod, data))
    semester = db.session.get(Semester, data.sem1_id)
    assert semester.attendance_locked and semester.locked_by.username == data.hod

    assert post(hod, f'/semesters/{data.sem1_id}/unlock', {'note': 'x'}).status_code == 403
    assert 'short reason' in page(post(principal, f'/semesters/{data.sem1_id}/unlock', follow_redirects=True))
    post(principal, f'/semesters/{data.sem1_id}/unlock', {'note': 'Revaluation board correction'})
    db.session.expire_all()
    assert not semester.attendance_locked
    assert 'Revaluation board correction' in ActivityLog.query.filter_by(action='attendance_unlocked').one().description


def test_hod_cannot_lock_another_departments_semester(data, client_for):
    assert post(client_for(data.hod), f'/semesters/{data.other_sem_id}/lock').status_code == 403


def test_nothing_in_a_locked_semester_can_change(data, client_for):
    class_session = add_session(data, present=[data.student_id])
    entry_id = class_session.attendances[0].id
    leave = LeaveRequest(
        student_id=data.student2_id,
        start_date=local_now().date(),
        end_date=local_now().date(),
        kind='medical',
        reason='Fever',
    )
    db.session.add(leave)
    db.session.commit()
    hod = client_for(data.hod)
    lock(hod, data)

    refused = 'is locked'
    assert refused in page(
        post(
            hod,
            '/sessions',
            {
                'department_id': data.mca_id,
                'semester_id': data.sem1_id,
                'subject_id': data.subject_id,
                'teacher_id': data.teacher_id,
                'duration': 10,
            },
            follow_redirects=True,
        )
    )
    assert refused in page(
        post(
            hod,
            f'/sessions/{class_session.id}/attendance',
            {'student_id': data.student2_id, 'note': 'phone died'},
            follow_redirects=True,
        )
    )
    assert refused in page(
        post(
            hod,
            f'/sessions/{class_session.id}/attendance/{entry_id}/remove',
            {'note': 'mistake'},
            follow_redirects=True,
        )
    )
    assert refused in page(post(hod, f'/sessions/{class_session.id}/delete', {'note': 'x'}, follow_redirects=True))
    assert refused in page(post(hod, f'/sessions/{class_session.id}/spot-checks', follow_redirects=True))
    assert refused in page(
        post(client_for(data.principal), f'/leave/{leave.id}/decide', {'decision': 'approve'}, follow_redirects=True)
    )
    scan = client_for(data.student).get(f'/scan/{make_qr_token(class_session.id)}')
    assert scan.status_code == 403 and 'Attendance Locked' in page(scan)

    db.session.expire_all()
    assert len(class_session.attendances) == 1 and SpotCheck.query.count() == 0 and leave.status == 'pending'
    assert db.session.get(Semester, data.sem2_id).attendance_locked is False  # other semesters are untouched


def test_a_lock_after_the_scan_is_shown_before_the_student_confirms(data, client_for):
    class_session = add_session(data)
    student = client_for(data.student)
    scan = student.get(f'/scan/{make_qr_token(class_session.id)}')
    assert scan.status_code == 302 and scan.headers['Location'].endswith('/attend')
    lock(client_for(data.hod), data)

    attend = student.get('/attend')
    assert attend.status_code == 403
    text = page(attend)
    assert 'Attendance Locked' in text and 'Mark My Attendance' not in text
    # The scan grant is spent: confirming afterwards asks for a new scan.
    confirm = post_json(student, '/attend/mark')
    assert confirm.status_code == 410 and 'Scan the QR code' in confirm.get_json()['message']
    db.session.expire_all()
    assert class_session.attendances == []


def test_the_session_view_shows_the_lock_instead_of_corrections(data, client_for):
    class_session = add_session(data, present=[data.student_id])
    hod = client_for(data.hod)
    lock(hod, data)
    text = page(hod.get(f'/sessions?session_id={class_session.id}'))
    assert 'Attendance locked' in text and 'Mark a student present' not in text


# ── Students and leave across a lock ─────────────────────────


def move_to_sem2(data, student_id, name='Priya Sen', roll_no='MCA002', email='priya@example.com'):
    """Move a student to Semester 2 as the Principal does from the edit page (keeps the class history)."""
    post(
        data.principal_client,
        f'/students/{student_id}/edit',
        {
            'name': name,
            'roll_no': roll_no,
            'email': email,
            'department_id': data.mca_id,
            'semester_id': data.sem2_id,
        },
    )


def test_a_student_of_a_locked_semester_cannot_be_deleted(data, client_for):
    hod = client_for(data.hod)
    lock(hod, data)
    text = page(post(hod, f'/students/{data.student2_id}/delete', follow_redirects=True))
    assert 'cannot be deleted' in text and 'is locked' in text
    assert db.session.get(Student, data.student2_id) is not None
    # The student's page says why, and offers no Delete.
    view = page(hod.get(f'/students/{data.student2_id}'))
    assert 'This student cannot be deleted' in view and f'/students/{data.student2_id}/delete' not in view


def test_a_student_moved_out_of_a_locked_semester_cannot_be_deleted(data, client_for):
    data.principal_client = client_for(data.principal)
    move_to_sem2(data, data.student2_id)
    lock(client_for(data.hod), data)  # Semester 1, which the student has left

    text = page(post(client_for(data.hod), f'/students/{data.student2_id}/delete', follow_redirects=True))
    assert 'cannot be deleted' in text
    assert db.session.get(Student, data.student2_id) is not None
    # Once Semester 1 is unlocked again, the student can be deleted.
    post(data.principal_client, f'/semesters/{data.sem1_id}/unlock', {'note': 'Correction'})
    post(client_for(data.hod), f'/students/{data.student2_id}/delete')
    db.session.expire_all()
    assert db.session.get(Student, data.student2_id) is None


def test_leave_in_a_semester_the_student_left_cannot_be_decided_once_it_is_locked(data, client_for):
    data.principal_client = client_for(data.principal)
    today = local_now().date()
    in_old_class = LeaveRequest(
        student_id=data.student2_id,
        start_date=today - timedelta(days=3),
        end_date=today - timedelta(days=2),
        kind='medical',
        reason='Fever',
    )
    after_the_move = LeaveRequest(
        student_id=data.student2_id,
        start_date=today + timedelta(days=2),
        end_date=today + timedelta(days=2),
        kind='personal',
        reason='Wedding',
    )
    approved_before = LeaveRequest(
        student_id=data.student2_id,
        start_date=today - timedelta(days=6),
        end_date=today - timedelta(days=6),
        kind='medical',
        reason='Fever',
        status=LeaveRequest.APPROVED,
    )
    db.session.add_all([in_old_class, after_the_move, approved_before])
    db.session.commit()
    move_to_sem2(data, data.student2_id)
    hod = client_for(data.hod)
    lock(hod, data)  # Semester 1; the student is in Semester 2 now, which is open

    assert 'is locked' in page(
        post(hod, f'/leave/{in_old_class.id}/decide', {'decision': 'approve'}, follow_redirects=True)
    )
    assert 'is locked' in page(
        post(hod, f'/leave/{approved_before.id}/reopen', {'note': 'Approved by mistake'}, follow_redirects=True)
    )
    # Leave that starts after the move only touches the open semester.
    post(hod, f'/leave/{after_the_move.id}/decide', {'decision': 'approve'})
    db.session.expire_all()
    assert (in_old_class.status, approved_before.status, after_the_move.status) == (
        LeaveRequest.PENDING,
        LeaveRequest.APPROVED,
        LeaveRequest.APPROVED,
    )
