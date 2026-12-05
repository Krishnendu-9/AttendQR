"""Notices to students about changes someone else made to their records, shown under the bell.

A student sees their percentage whenever they look, but not why it moved: a teacher marking
them present by hand, an entry removed (by a correction, a failed spot check or a deleted
session), a leave request decided or reopened, a condonation granted or withdrawn. Each of these
tells them. It also makes a quiet change to someone's attendance visible to the one person it
affects.

A notice is added to the database session of the change it reports, so it is saved with that
change or not at all: a change refused (a locked semester, a failed commit) leaves no notice.
"""

from datetime import timedelta

from flask import url_for
from sqlalchemy import delete

from ..display import session_display_name
from ..extensions import db
from ..models import Notification, User
from ..utils import to_local, utc_now

# Notices older than this are deleted (with the hourly scan address purge, services/retention.py).
KEEP_DAYS = 180
# The newest notices the page lists.
SHOWN = 50
MAX_MESSAGE = 300


def notify_student(student, kind, message, link=None):
    """Add a notice for `student`'s login, if they have an active one. Returns it, or None."""
    account = User.query.filter_by(student_id=student.id, role='student', is_active=True).first()
    if account is None:
        return None
    if len(message) > MAX_MESSAGE:
        message = message[: MAX_MESSAGE - 1] + '…'
    notice = Notification(user_id=account.id, kind=kind, message=message, link=link, created_at=utc_now())
    db.session.add(notice)
    return notice


def unread_count(user):
    return Notification.query.filter_by(user_id=user.id, read_at=None).count()


def recent(user, limit=SHOWN):
    return (
        Notification.query.filter_by(user_id=user.id)
        .order_by(Notification.created_at.desc(), Notification.id.desc())
        .limit(limit)
        .all()
    )


def mark_all_read(user):
    """Mark every unread notice of `user` read. Does not commit."""
    Notification.query.filter_by(user_id=user.id, read_at=None).update(
        {Notification.read_at: utc_now()}, synchronize_session=False
    )


def purge_old():
    """Delete notices older than KEEP_DAYS. Returns how many.

    Its own connection, like the scan address purge, so it never commits what the request's session holds.
    """
    cutoff = utc_now() - timedelta(days=KEEP_DAYS)
    with db.engine.begin() as connection:
        return connection.execute(delete(Notification).where(Notification.created_at < cutoff)).rowcount


# ── The changes students hear about ──────────────────────────


def _session_label(class_session):
    return f"'{session_display_name(class_session)}' on {to_local(class_session.created_at):%d %b %Y}"


def attendance_added(student, class_session, reason):
    notify_student(
        student,
        'attendance_added',
        f"You were marked present by hand in {_session_label(class_session)}. Reason: {reason}",
        url_for('main.student_attendance'),
    )


def attendance_removed(student, class_session, reason):
    notify_student(
        student,
        'attendance_removed',
        f"Your attendance in {_session_label(class_session)} was removed. Reason: {reason}",
        url_for('main.student_attendance'),
    )


def spot_check_failed(student, class_session):
    notify_student(
        student,
        'spot_check_failed',
        f"You were not in the room when your teacher checked during {_session_label(class_session)}, "
        "so your attendance for it was removed.",
        url_for('main.student_attendance'),
    )


def session_deleted(student, class_session, reason):
    notify_student(
        student,
        'session_deleted',
        f"The class {_session_label(class_session)} was deleted with its attendance, including yours. Reason: {reason}",
        url_for('main.student_attendance'),
    )


def leave_decided(leave, days):
    """`days` is the request's dates as the leave pages describe them."""
    verb = 'approved' if leave.status == leave.APPROVED else 'rejected'
    note = f" Note: {leave.decision_note}" if leave.decision_note else ''
    notify_student(
        leave.student,
        f'leave_{verb}',
        f"Your {leave.kind_label.lower()} leave for {days} was {verb}.{note}",
        url_for('leave.index'),
    )


def leave_reopened(leave, days, reason):
    notify_student(
        leave.student,
        'leave_reopened',
        f"Your {leave.kind_label.lower()} leave for {days} is waiting for a decision again. Reason: {reason}",
        url_for('leave.index'),
    )


def condonation_granted(student, semester):
    notify_student(
        student,
        'condonation_granted',
        f"Your attendance shortage for {semester.name} was condoned: you may sit the exams.",
        url_for('main.student_attendance'),
    )


def condonation_revoked(student, semester):
    notify_student(
        student,
        'condonation_revoked',
        f"The condonation of your attendance shortage for {semester.name} was withdrawn. "
        "Ask your HOD if this is unexpected.",
        url_for('main.student_attendance'),
    )
