"""QR attendance, student side: the scan link in the QR, the confirmation page, and marking."""

import json
from dataclasses import dataclass

from flask import (
    current_app,
    jsonify,
    make_response,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from flask_login import current_user, login_required
from itsdangerous import BadSignature, SignatureExpired
from sqlalchemy.exc import IntegrityError

from ...access import user_role
from ...display import session_display_name
from ...extensions import db
from ...models import Attendance, ClassSession, Student
from ...observability import count_scan
from ...services import passkeys
from ...services.audit import log_activity
from ...services.groups import describe_group, may_attend
from ...services.locks import session_lock_error
from ...services.network import client_ip, scan_network_error
from ...services.qr import (
    DEVICE_TAKEN_MESSAGE,
    clear_scan_grant,
    current_scan_grant,
    device_binding_error,
    ensure_device_cookie,
    grant_scan,
    new_device_id,
    read_device_cookie,
    read_qr_token,
    scan_grant_ip,
    set_device_cookie,
)
from ...services.retention import scan_ip_recording_enabled
from ...utils import format_12h, utc_now
from . import bp

# ── Student side ─────────────────────────────────────────────


def _session_info(class_session):
    return {
        'subject': session_display_name(class_session),
        'department': class_session.subject.department.display_name,
        'semester': class_session.subject.semester.name,
        'created_at': format_12h(class_session.created_at),
        'expires_at': format_12h(class_session.expires_at),
    }


def _status_page(title, message, status=200, session_info=None, student=None):
    response = make_response(
        render_template(
            'scan_qr.html',
            status_title=title,
            status_message=message,
            session_info=session_info,
            can_mark_attendance=False,
            student=student,
        ),
        status,
    )
    return ensure_device_cookie(response)


def _ended_status(class_session):
    if utc_now() > class_session.expires_at:
        return 'QR Expired', 'This QR session has ended. Please ask your teacher for a new QR code.'
    return 'QR Deactivated', 'This QR session has been deactivated by the teacher.'


NETWORK_REQUIRED_TITLE = 'Campus Network Required'
NETWORK_REQUIRED_MESSAGE = (
    'Attendance can only be marked from the campus network. Connect to the campus Wi-Fi and scan the code again.'
)
OTHER_BROWSER_TITLE = 'Scan Again on This Phone'
OTHER_BROWSER_MESSAGE = (
    'This scan was opened in a different browser. Scan the QR code again with the phone you are marking attendance on.'
)
ALREADY_MARKED_MESSAGE = 'Your attendance has already been marked for this QR session.'
GRANT_USED_TITLE = 'Scan Already Used'
GRANT_USED_MESSAGE = 'This scan has already been used to mark attendance. Scan the QR code shown in class again.'
# Their login is turned off when they leave; this holds even if one is somehow signed in.
LEFT_COLLEGE_TITLE = 'Not a Current Student'
LEFT_COLLEGE_MESSAGE = 'This account belongs to a student who has left the college, so it cannot mark attendance.'


def _network_refusal(stage):
    """None if this request comes from an allowed network, else (title, message, status) after logging it."""
    network_error = scan_network_error()
    if not network_error:
        return None
    current_app.logger.warning("Refused QR %s: %s", stage, network_error)
    return NETWORK_REQUIRED_TITLE, NETWORK_REQUIRED_MESSAGE, 403


def _grant_refusal(grant):
    """Why this scan grant cannot be used from this request, or None.

    The grant lives in a cookie, so it could have been copied to another browser
    off campus; check the network again, the phone it was issued to, and that it
    has not already produced an attendance entry.
    """
    refusal = _network_refusal('attendance confirmation')
    if refusal:
        return Refusal(*refusal, metric='grant_refused')
    if read_device_cookie() != grant['device']:
        return Refusal(OTHER_BROWSER_TITLE, OTHER_BROWSER_MESSAGE, 403, metric='grant_refused')
    if db.session.query(Attendance.query.filter_by(scan_grant=grant['id']).exists()).scalar():
        return Refusal(GRANT_USED_TITLE, GRANT_USED_MESSAGE, 409, metric='grant_refused')
    return None


@dataclass(frozen=True)
class Refusal:
    """Why a student cannot mark attendance with this scan, for the confirmation page and the JSON reply."""

    title: str
    message: str
    status: int
    # The scan outcome counted in the metrics, if any.
    metric: str | None = None
    # True when the scan grant can never succeed (the session ended, attendance is already marked...).
    # Otherwise it is kept: signing in as the right student may still use it.
    clear_grant: bool = False


SESSION_GONE = Refusal('Invalid QR', 'This QR session no longer exists.', 404, clear_grant=True)


def _marking_refusal(student, class_session, grant):
    """Why `student` cannot mark attendance in `class_session` (which exists) with `grant`, or None.

    The one list of checks, used by the confirmation page and again when the student confirms.
    """
    if not class_session.is_live():
        return Refusal(*_ended_status(class_session), 410, clear_grant=True)
    lock_error = session_lock_error(class_session)
    if lock_error:
        return Refusal('Attendance Locked', lock_error, 403, clear_grant=True)
    if student.left_at is not None:
        return Refusal(LEFT_COLLEGE_TITLE, LEFT_COLLEGE_MESSAGE, 403, metric='student_left', clear_grant=True)
    subject = class_session.subject
    if student.department_id != subject.department_id or student.semester_id != subject.semester_id:
        return Refusal(
            'Wrong Class',
            f'This QR code is only for {subject.department.display_name} - {subject.semester.name}.',
            403,
            metric='wrong_class',
        )
    if not may_attend(student, class_session):
        return Refusal(
            'Wrong Group', f'This QR code is only for {describe_group(class_session)}.', 403, metric='wrong_group'
        )
    device_error = device_binding_error(student, read_device_cookie())
    if device_error:
        return Refusal('Device Verification Failed', device_error, 403, metric='device_rejected')
    if Attendance.query.filter_by(student_id=student.id, session_id=class_session.id).first():
        return Refusal('Attendance Already Marked', ALREADY_MARKED_MESSAGE, 409, clear_grant=True)
    # Last: also guarantees the device cookie is present, since it must match the grant's.
    return _grant_refusal(grant)


def _refusal_page(refusal, session_info=None, student=None):
    if refusal.clear_grant:
        clear_scan_grant()
    return _status_page(refusal.title, refusal.message, refusal.status, session_info, student=student)


def _current_student():
    """The signed-in student, or None for any other account."""
    return current_user.student if user_role() == 'student' else None


@bp.route('/scan/<token>')
def scan(token):
    """Entry point encoded in the QR. Validates the rotating token once, then hands over to /attend."""
    # Checked before the token, so off-network clients learn nothing about it.
    refusal = _network_refusal('scan')
    if refusal:
        count_scan('network_refused')
        return _status_page(*refusal)

    try:
        class_session_id = read_qr_token(token)
    except SignatureExpired:
        count_scan('token_expired')
        return _status_page('QR Expired', 'This QR code has expired. Scan the code currently shown on the screen.', 410)
    except BadSignature:
        count_scan('token_invalid')
        return _status_page('Invalid QR', 'This QR code is not valid. Scan the code shown by your teacher.', 404)

    class_session = db.session.get(ClassSession, class_session_id)
    if not class_session or not class_session.subject:
        return _status_page('Invalid QR', 'This QR session no longer exists.', 404)
    lock_error = session_lock_error(class_session)
    if lock_error:
        count_scan('session_locked')
        return _status_page('Attendance Locked', lock_error, 403, _session_info(class_session))
    if not class_session.is_live():
        count_scan('session_ended')
        title, message = _ended_status(class_session)
        return _status_page(title, message, 410, _session_info(class_session))

    existing_device = read_device_cookie()
    device_id = existing_device or new_device_id()
    grant_scan(class_session.id, device_id, client_ip() if scan_ip_recording_enabled() else None)
    count_scan('granted')
    response = redirect(url_for('attendance.attend'))
    if device_id != existing_device:
        set_device_cookie(response, device_id)
    return response


@bp.route('/attend')
@login_required
def attend():
    grant = current_scan_grant()
    if not grant:
        return _status_page('Scan Required', 'Scan the QR code shown in class to mark your attendance.')

    class_session = db.session.get(ClassSession, grant['session_id'])
    if class_session is None or class_session.subject is None:
        return _refusal_page(SESSION_GONE)
    info = _session_info(class_session)
    student = _current_student()
    if student is None:
        return _status_page(
            'Student Login Required', 'Attendance marking is only available for student accounts.', 403, info
        )

    refusal = _marking_refusal(student, class_session, grant)
    if refusal:
        return _refusal_page(refusal, info, student)

    response = make_response(
        render_template(
            'scan_qr.html',
            status_title='Mark Attendance',
            status_message='Confirm your student account to register attendance for this session.',
            session_info=info,
            student=student,
            can_mark_attendance=True,
            passkeys_enabled=passkeys.enabled(),
        )
    )
    return ensure_device_cookie(response)


def _json_error(message, status=400):
    return jsonify({'success': False, 'message': message}), status


def _refusal_json(refusal):
    if refusal.clear_grant:
        clear_scan_grant()
    if refusal.metric:
        count_scan(refusal.metric)
    return _json_error(refusal.message, refusal.status)


@bp.route('/attend/mark', methods=['POST'])
def mark_attendance():
    if not current_user.is_authenticated:
        return _json_error('Please log in with your student account before marking attendance.', 401)
    student = _current_student()
    if student is None:
        return _json_error('Attendance marking is only available for student accounts.', 403)

    grant = current_scan_grant()
    if not grant:
        return _json_error('Your scan has expired. Scan the QR code shown in class again.', 410)

    class_session = db.session.get(ClassSession, grant['session_id'])
    if class_session is None or class_session.subject is None:
        return _refusal_json(SESSION_GONE)
    refusal = _marking_refusal(student, class_session, grant)
    if refusal:
        return _refusal_json(refusal)

    payload = request.get_json(silent=True)
    passkey = payload.get('passkey') if isinstance(payload, dict) else None
    passkey_error = passkeys.confirmation_error(student, grant, passkey)
    if passkey_error:
        count_scan('passkey_refused')
        return _json_error(passkey_error, 403)

    device_id = read_device_cookie()
    registers_device = not student.device_id
    if registers_device:
        student.device_id = device_id

    db.session.add(
        Attendance(
            student_id=student.id,
            session_id=class_session.id,
            timestamp=utc_now(),
            scan_ip=scan_grant_ip(grant) if scan_ip_recording_enabled() else None,
            scan_grant=grant['id'],
            new_device=registers_device,
        )
    )
    try:
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        if Attendance.query.filter_by(student_id=student.id, session_id=class_session.id).first():
            clear_scan_grant()
            return _json_error(ALREADY_MARKED_MESSAGE, 409)
        if Attendance.query.filter_by(scan_grant=grant['id']).first():
            # The same grant, copied to another browser, was used at the same moment.
            count_scan('grant_refused')
            return _json_error(GRANT_USED_MESSAGE, 409)
        # Another student registered this device at the same moment.
        return _json_error(DEVICE_TAKEN_MESSAGE, 403)

    clear_scan_grant()
    passkeys.forget_registration()
    count_scan('marked')
    return jsonify({'success': True, 'message': f'Attendance marked for {student.name}'})


# ── Passkeys (PASSKEYS=1) ────────────────────────────────────


@dataclass(frozen=True)
class PasskeyScan:
    """A signed-in student who may mark attendance with this scan now, and its grant."""

    student: Student
    grant: dict


def _passkey_scan():
    """A PasskeyScan, or the JSON error reply saying why there is none."""
    if not passkeys.enabled():
        return _json_error('Passkeys are not in use here.', 404)
    if not current_user.is_authenticated:
        return _json_error('Please log in with your student account first.', 401)
    student = _current_student()
    if student is None:
        return _json_error('Attendance marking is only available for student accounts.', 403)
    grant = current_scan_grant()
    if not grant:
        return _json_error('Your scan has expired. Scan the QR code shown in class again.', 410)
    class_session = db.session.get(ClassSession, grant['session_id'])
    if class_session is None or class_session.subject is None:
        return _refusal_json(SESSION_GONE)
    refusal = _marking_refusal(student, class_session, grant)
    if refusal:
        return _refusal_json(refusal)
    return PasskeyScan(student, grant)


@bp.route('/attend/passkey')
def passkey_options():
    """What this phone must do before confirming: register a passkey, sign the scan with one, or nothing."""
    scan_now = _passkey_scan()
    if not isinstance(scan_now, PasskeyScan):
        return scan_now
    student, grant = scan_now.student, scan_now.grant
    if session.get(passkeys.REGISTERED_FOR_GRANT_KEY) == grant['id']:
        return jsonify({'mode': 'none'})
    if passkeys.has_passkey(student):
        return jsonify({'mode': 'confirm', 'options': json.loads(passkeys.authentication_options(student, grant))})
    return jsonify({'mode': 'register', 'options': json.loads(passkeys.registration_options(student, grant))})


@bp.route('/attend/passkey', methods=['POST'])
def register_passkey():
    """Store the passkey this phone just made. Only during a valid scan, and only a student's first one:
    a new phone needs staff to reset the device lock first."""
    scan_now = _passkey_scan()
    if not isinstance(scan_now, PasskeyScan):
        return scan_now
    student, grant = scan_now.student, scan_now.grant
    if passkeys.has_passkey(student):
        return _json_error(passkeys.ALREADY_REGISTERED_MESSAGE, 409)
    payload = request.get_json(silent=True)
    credential = payload.get('credential') if isinstance(payload, dict) else None
    problem = passkeys.register(student, grant, credential)
    if problem:
        count_scan('passkey_refused')
        return _json_error(problem, 400)
    log_activity(
        'passkey_registered',
        f"Passkey registered for student '{student.name}' ({student.roll_no}) while scanning in class.",
        'student',
        student.id,
        student.department_id,
    )
    db.session.commit()
    return jsonify({'success': True})
