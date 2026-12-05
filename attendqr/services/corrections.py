"""Staff corrections to a session's attendance: marking a student present by hand, removing an entry,
and deleting a session that has attendance.

Every correction needs a reason. It is logged with the reason, and the student hears about it
(services/notifications.py): a quiet correction is never quiet to the person it affects.
The functions change the records; the caller commits.
"""

from ..display import session_display_name
from ..extensions import db
from ..models import Attendance
from ..utils import normalize_text, utc_now
from . import notifications
from .audit import log_activity
from .enrollment import was_in_class
from .groups import may_attend

MAX_REASON_LENGTH = 200


class CorrectionError(ValueError):
    """Why a correction cannot be made, to show to the user."""


def parse_reason(text):
    """The required reason for a correction. Raises CorrectionError."""
    reason = normalize_text(text)
    if not reason:
        raise CorrectionError("Give a short reason for the change, for example \"phone battery died\".")
    if len(reason) > MAX_REASON_LENGTH:
        raise CorrectionError(f"Keep the reason under {MAX_REASON_LENGTH} characters.")
    return reason


def mark_present(class_session, student, reason, user):
    """Add a manual attendance entry, e.g. when the student's phone could not scan. Returns it."""
    subject = class_session.subject
    if not student or not was_in_class(student, subject.department_id, subject.semester_id, class_session.created_at):
        raise CorrectionError("Choose a student from this session's class.")
    if not may_attend(student, class_session):
        raise CorrectionError(f"Choose a student from this session's group ({class_session.group.name}).")
    if Attendance.query.filter_by(student_id=student.id, session_id=class_session.id).first():
        raise CorrectionError(f"{student.name} is already marked present for this session.")
    entry = Attendance(
        student=student,
        session_id=class_session.id,
        timestamp=utc_now(),
        source=Attendance.SOURCE_MANUAL,
        marked_by_user_id=user.id,
        note=reason,
    )
    db.session.add(entry)
    log_activity(
        'attendance_marked_manually',
        f"Marked {student.name} ({student.roll_no}) present in '{session_display_name(class_session)}' "
        f"manually. Reason: {reason}",
        'class_session',
        class_session.id,
        subject.department_id,
    )
    notifications.attendance_added(student, class_session, reason)
    return entry


def log_removal(entry, class_session, reason):
    """Log an attendance entry's removal with the reason."""
    student = entry.student
    log_activity(
        'attendance_removed',
        f"Removed {student.name} ({student.roll_no}) from '{session_display_name(class_session)}' "
        f"({entry.source} entry). Reason: {reason}",
        'class_session',
        class_session.id,
        class_session.subject.department_id,
    )


def remove_attendance(entry, class_session, reason):
    """Delete an attendance entry, e.g. one marked by mistake."""
    log_removal(entry, class_session, reason)
    notifications.attendance_removed(entry.student, class_session, reason)
    db.session.delete(entry)


def delete_session(class_session, reason=None):
    """Delete a session and, through the database's cascade, its attendance.

    A session with attendance needs a reason, and every student in it is told.
    """
    entries = Attendance.query.filter_by(session_id=class_session.id).all()
    description = f"Deleted QR session for '{session_display_name(class_session)}'"
    if entries:
        if reason is None:
            raise CorrectionError("Give a reason for deleting a session that has attendance.")
        description += f" with {len(entries)} attendance record(s). Reason: {reason}"
        for entry in entries:
            notifications.session_deleted(entry.student, class_session, reason)
    log_activity(
        'qr_session_deleted',
        description + ('' if entries else '.'),
        'class_session',
        class_session.id,
        class_session.subject.department_id,
    )
    db.session.delete(class_session)
