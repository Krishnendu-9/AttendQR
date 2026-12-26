"""QR sessions, teacher side: starting one, the session page, corrections and spot checks."""

import secrets

from flask import (
    abort,
    current_app,
    flash,
    redirect,
    render_template,
    request,
    url_for,
)
from flask_login import current_user, login_required
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from ...access import can_access_session, ordered_departments_query, role_required, user_role, visible_sessions_query
from ...display import session_display_name
from ...extensions import db
from ...models import Attendance, ClassSession, SpotCheck, Student, Subject
from ...security import is_safe_redirect_target
from ...services import corrections
from ...services.audit import log_activity
from ...services.corrections import CorrectionError, parse_reason
from ...services.locks import session_lock_error
from ...services.occurrences import unscheduled_ids
from ...services.qr import (
    build_scan_url,
    make_qr_token,
    qr_data_uri,
)
from ...services.reports import attendance_counts
from ...services.sessions import SessionError, SessionForbidden, SessionRequest, absent_students, start_session
from ...services.spot_checks import (
    SPOT_CHECK_SIZE,
    candidates,
    checks_for,
    resolve_spot_check,
    spot_check_open,
    start_spot_check,
)
from ...utils import bounded_int, parse_int_value, utc_now
from . import bp

# Deleting a session that has attendance erases those records, so it is kept from teachers.
SESSION_DELETE_WITH_ATTENDANCE_ROLES = ('principal', 'hod')


def _redirect_after_session_action():
    target = request.form.get('next')
    if is_safe_redirect_target(target):
        return redirect(target)
    return redirect(url_for('attendance.generate_qr'))


def _form_error(message):
    flash(message, 'danger')
    return redirect(url_for('attendance.generate_qr'))


# ── Teacher side ─────────────────────────────────────────────


@bp.route('/sessions', methods=['GET', 'POST'])
@login_required
@role_required('principal', 'hod', 'teacher')
def generate_qr():
    if request.method == 'POST':
        return _create_session()

    view_session_id = request.args.get('session_id', type=bounded_int)
    if view_session_id:
        return _render_session(view_session_id)

    recent_sessions = (
        visible_sessions_query()
        .options(
            joinedload(ClassSession.subject).joinedload(Subject.department),
            joinedload(ClassSession.subject).joinedload(Subject.semester),
            joinedload(ClassSession.teacher),
        )
        .order_by(ClassSession.created_at.desc())
        .limit(10)
        .all()
    )
    return render_template(
        'generate_qr.html',
        view_session=None,
        departments=ordered_departments_query().all(),
        recent_sessions=recent_sessions,
        session_counts=attendance_counts([s.id for s in recent_sessions]),
        unscheduled=unscheduled_ids(recent_sessions),
        current_teacher=current_user.teacher if user_role() == 'teacher' else None,
        create_token=secrets.token_hex(16),
    )


def _render_session(class_session_id):
    class_session = db.get_or_404(ClassSession, class_session_id)
    if not can_access_session(class_session):
        abort(403)

    live = class_session.is_live()
    scan_url = qr_image = None
    if live:
        scan_url = build_scan_url(make_qr_token(class_session.id))
        qr_image = qr_data_uri(scan_url)

    attendance_records = (
        Attendance.query.options(joinedload(Attendance.student), joinedload(Attendance.marked_by))
        .filter_by(session_id=class_session.id)
        .order_by(Attendance.timestamp.desc())
        .all()
    )
    return render_template(
        'generate_qr.html',
        view_session=class_session,
        live=live,
        qr_image=qr_image,
        scan_url=scan_url,
        duration=int((class_session.expires_at - class_session.created_at).total_seconds() // 60),
        attendance_records=attendance_records,
        absent_students=absent_students(class_session),
        refresh_seconds=current_app.config['QR_REFRESH_SECONDS'],
        spot_checks=checks_for(class_session),
        spot_check_open=spot_check_open(class_session),
        spot_check_candidates=len(candidates(class_session)),
        spot_check_size=SPOT_CHECK_SIZE,
        lock_error=session_lock_error(class_session),
        unscheduled=unscheduled_ids([class_session]),
    )


def _create_session():
    try:
        class_session = start_session(SessionRequest.from_form(request.form))
    except SessionForbidden:
        abort(403)
    except SessionError as exc:
        return _form_error(str(exc))
    return redirect(url_for('attendance.generate_qr', session_id=class_session.id))


def _session_for_action(id):
    class_session = db.get_or_404(ClassSession, id)
    if not can_access_session(class_session):
        abort(403)
    return class_session


def _locked(class_session, back):
    """A redirect explaining the lock when the session's semester is locked, else None."""
    error = session_lock_error(class_session)
    if error:
        flash(error, 'warning')
        return back()
    return None


@bp.route('/sessions/<int:id>/deactivate', methods=['POST'])
@login_required
@role_required('principal', 'hod', 'teacher')
def deactivate_session(id):
    class_session = _session_for_action(id)
    if refusal := _locked(class_session, _redirect_after_session_action):
        return refusal
    if class_session.is_live():
        class_session.is_active = False
        log_activity(
            'qr_session_deactivated',
            f"Deactivated QR session for '{session_display_name(class_session)}'.",
            'class_session',
            class_session.id,
            class_session.subject.department_id,
        )
        db.session.commit()
        flash("Session deactivated successfully.", "success")
    return _redirect_after_session_action()


@bp.route('/sessions/<int:id>/reactivate', methods=['POST'])
@login_required
@role_required('principal', 'hod', 'teacher')
def reactivate_session(id):
    class_session = _session_for_action(id)
    if refusal := _locked(class_session, _redirect_after_session_action):
        return refusal
    if not class_session.is_active and class_session.expires_at > utc_now():
        class_session.is_active = True
        log_activity(
            'qr_session_reactivated',
            f"Reactivated QR session for '{session_display_name(class_session)}'.",
            'class_session',
            class_session.id,
            class_session.subject.department_id,
        )
        db.session.commit()
        flash("Session reactivated successfully.", "success")
    return _redirect_after_session_action()


@bp.route('/sessions/<int:id>/delete', methods=['POST'])
@login_required
@role_required('principal', 'hod', 'teacher')
def delete_session(id):
    """Delete a session. One that has attendance takes its records with it, so only
    the HOD or Principal may do that, with a reason; a teacher can deactivate it or
    remove single entries instead."""
    class_session = _session_for_action(id)
    if refusal := _locked(class_session, _redirect_after_session_action):
        return refusal
    present = Attendance.query.filter_by(session_id=class_session.id).count()
    if present and user_role() not in SESSION_DELETE_WITH_ATTENDANCE_ROLES:
        flash(
            f"This session has {present} attendance record(s), so only the HOD or Principal can delete it. "
            "Deactivate it, or remove single entries from the session view, instead.",
            'warning',
        )
        return _redirect_after_session_action()
    try:
        corrections.delete_session(class_session, parse_reason(request.form.get('note')) if present else None)
    except CorrectionError as exc:
        flash(str(exc), 'danger')
        return _redirect_after_session_action()
    db.session.commit()
    flash("Session deleted.", "success")
    return redirect(url_for('attendance.generate_qr'))


# ── Manual corrections ───────────────────────────────────────


def _back_to_session_attendance(class_session):
    return redirect(url_for('attendance.generate_qr', session_id=class_session.id) + '#qr-attendance')


@bp.route('/sessions/<int:id>/attendance', methods=['POST'])
@login_required
@role_required('principal', 'hod', 'teacher')
def mark_present(id):
    """Staff mark a student present by hand, e.g. when their phone could not scan."""
    class_session = _session_for_action(id)
    if refusal := _locked(class_session, lambda: _back_to_session_attendance(class_session)):
        return refusal
    student = db.session.get(Student, parse_int_value(request.form.get('student_id')) or 0)
    try:
        entry = corrections.mark_present(class_session, student, parse_reason(request.form.get('note')), current_user)
        name = entry.student.name
        db.session.commit()
    except CorrectionError as exc:
        flash(str(exc), 'danger')
    except IntegrityError:  # marked at the same moment by a scan or another teacher
        db.session.rollback()
        flash("That student is already marked present for this session.", 'warning')
    else:
        flash(f"{name} marked present.", 'success')
    return _back_to_session_attendance(class_session)


@bp.route('/sessions/<int:id>/attendance/<int:attendance_id>/remove', methods=['POST'])
@login_required
@role_required('principal', 'hod', 'teacher')
def remove_attendance(id, attendance_id):
    """Staff remove an attendance entry, e.g. one marked by mistake."""
    class_session = _session_for_action(id)
    if refusal := _locked(class_session, lambda: _back_to_session_attendance(class_session)):
        return refusal
    entry = db.get_or_404(Attendance, attendance_id)
    if entry.session_id != class_session.id:
        abort(404)
    try:
        corrections.remove_attendance(entry, class_session, parse_reason(request.form.get('note')))
    except CorrectionError as exc:
        flash(str(exc), 'danger')
        return _back_to_session_attendance(class_session)
    db.session.commit()
    flash(f"Removed {entry.student.name}'s attendance for this session.", 'success')
    return _back_to_session_attendance(class_session)


# ── Spot checks ──────────────────────────────────────────────


def _back_to_spot_checks(class_session):
    return redirect(url_for('attendance.generate_qr', session_id=class_session.id) + '#spot-checks')


@bp.route('/sessions/<int:id>/spot-checks', methods=['POST'])
@login_required
@role_required('principal', 'hod', 'teacher')
def start_spot_checks(id):
    """Pick students marked present at random, for the teacher to look for in the room."""
    class_session = _session_for_action(id)
    if refusal := _locked(class_session, lambda: _back_to_spot_checks(class_session)):
        return refusal
    if not spot_check_open(class_session):
        flash("Spot checks are only possible during the session and up to 2 hours after it.", 'warning')
        return _back_to_spot_checks(class_session)
    checks = start_spot_check(class_session)
    if not checks:
        flash("Nobody marked present by QR scan is left to check.", 'warning')
        return _back_to_spot_checks(class_session)
    db.session.commit()
    return _back_to_spot_checks(class_session)


@bp.route('/sessions/<int:id>/spot-checks/<int:check_id>', methods=['POST'])
@login_required
@role_required('principal', 'hod', 'teacher')
def resolve_spot_checks(id, check_id):
    class_session = _session_for_action(id)
    if refusal := _locked(class_session, lambda: _back_to_spot_checks(class_session)):
        return refusal
    check = db.get_or_404(SpotCheck, check_id)
    if check.session_id != class_session.id:
        abort(404)
    result = request.form.get('result')
    if result not in ('present', 'absent'):
        abort(400)
    if check.result != SpotCheck.PENDING:
        flash("That check has already been answered.", 'warning')
        return _back_to_spot_checks(class_session)
    if not spot_check_open(class_session):
        flash("Spot checks are only possible during the session and up to 2 hours after it.", 'warning')
        return _back_to_spot_checks(class_session)

    student = check.student
    if result == 'present':
        resolve_spot_check(check, True, current_user)
        flash(f"{student.name} confirmed in the room.", 'success')
    else:
        resolve_spot_check(check, False, current_user)
        flash(f"{student.name} was not in the room; their attendance for this session was removed.", 'warning')
    db.session.commit()
    return _back_to_spot_checks(class_session)
