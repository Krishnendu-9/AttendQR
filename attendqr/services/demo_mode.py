"""Demo mode (DEMO_MODE=1): a public demo that one visitor cannot break for the next.

The demo's data comes from `flask seed-demo` and is put back every night by
`flask seed-demo --reset --yes` from cron (docs/DEPLOYMENT.md, "Public demo"). In between,
visitors may change anything except what would lock the next visitor out:

- Nobody can change an account's sign-in details: email, password, role, active state,
  forced password change and two-step sign-in. The accounts the sign-in page offers cannot
  be deleted either, nor can the demo student's record. A guard on every flush refuses it,
  as the semester lock does (services/locks.py).
- Signing out does not rotate the account's session token, which would sign out every
  other visitor using the same account.
- Failed sign-ins never pause an account for everyone: the account-wide limit is off. The
  per-device and per-address limits still apply (security._throttle_rules).
- "Sign in as a student" picks a student whose phone is not registered yet, so each
  visitor's phone can mark attendance as a student of its own.

DEMO_MODE changes no security setting. The demo's own .env opens the scan network
(SCAN_ALLOWED_NETWORKS=any) and leaves out two-step sign-in, and every page says it is a demo.
"""

from dataclasses import dataclass

from flask import current_app, has_request_context
from sqlalchemy import event, inspect
from sqlalchemy.orm import Session

from ..models import Student, User
from ..utils import normalize_email
from .demo import (
    DEFAULT_DEMO_PASSWORD,
    EXAMPLE_ROLL,
    MCA_HOD,
    MCA_ROLL_PREFIX,
    MCA_TEACHERS,
    STAFF_DOMAIN,
    staff_email,
)
from .network import parse_scan_networks

# The columns that decide who can sign in to an account, and how.
SIGN_IN_COLUMNS = frozenset(
    {
        'username',
        'password',
        'role',
        'is_active',
        'must_change_password',
        'totp_secret',
        'totp_pending_secret',
        'totp_enabled_at',
        'recovery_codes',
    }
)
PROTECTED_MESSAGE = (
    "This is a public demo, so sign-in details cannot be changed and the demo accounts cannot be removed. "
    "Everything else can, and the demo data is put back every night."
)
STUDENT_KEY = 'student'


class DemoAccountProtected(Exception):
    """A change the demo refuses; the message says why."""


@dataclass(frozen=True)
class DemoSignIn:
    key: str
    role: str
    username: str
    hint: str


def enabled():
    return bool(current_app.config.get('DEMO_MODE'))


def scans_from_anywhere():
    return parse_scan_networks(current_app.config['SCAN_ALLOWED_NETWORKS']) is None


def example_student_email():
    return f'{MCA_ROLL_PREFIX}{EXAMPLE_ROLL:03d}'.lower() + f'@{STAFF_DOMAIN}'


def demo_sign_ins():
    """The accounts the demo's sign-in page offers, as `flask seed-demo` creates them."""
    return [
        DemoSignIn(
            'principal',
            'Principal',
            normalize_email(current_app.config['DEFAULT_PRINCIPAL_EMAIL']),
            'Every department, accounts, settings',
        ),
        DemoSignIn('hod', 'HOD', staff_email(MCA_HOD), 'MCA: integrity, eligibility, analytics, leave'),
        DemoSignIn('teacher', 'Teacher', staff_email(MCA_TEACHERS[0]), "Start today's class and show the QR"),
        DemoSignIn(STUDENT_KEY, 'Student', example_student_email(), 'Scan the QR with your phone'),
    ]


def _visitor_student_username():
    """A demo student whose phone is not registered yet (no device lock and no passkey): the example
    student while free, then the rest of the MCA class by roll number. Falls back to the example
    student when all are taken."""
    example = example_student_email()
    free = (
        Student.query.join(User, User.student_id == Student.id)
        .filter(
            Student.email.like(f'{MCA_ROLL_PREFIX.lower()}%@{STAFF_DOMAIN}'),
            Student.device_id.is_(None),
            ~Student.passkeys.any(),
            Student.left_at.is_(None),
            User.is_active.is_(True),
        )
        .order_by(Student.roll_no)
        .all()
    )
    emails = [student.email for student in free]
    if example in emails or not emails:
        return example
    return emails[0]


def sign_in_for(key):
    """(username, password) for a one-click demo sign-in, or None for an unknown key."""
    for sign_in in demo_sign_ins():
        if sign_in.key == key:
            username = _visitor_student_username() if key == STUDENT_KEY else sign_in.username
            return username, DEFAULT_DEMO_PASSWORD
    return None


# ── The guard on every flush ─────────────────────────────────


def _changed(obj):
    state = inspect(obj)
    return {attr.key for attr in state.mapper.column_attrs if state.attrs[attr.key].history.has_changes()}


def protected_change_error(session):
    offered = {sign_in.username for sign_in in demo_sign_ins()}
    for obj in session.dirty:
        if isinstance(obj, User) and _changed(obj) & SIGN_IN_COLUMNS:
            return PROTECTED_MESSAGE
    for obj in session.deleted:
        if isinstance(obj, User) and obj.username in offered:
            return PROTECTED_MESSAGE
        if isinstance(obj, Student) and obj.email in offered:
            return PROTECTED_MESSAGE
    return None


@event.listens_for(Session, 'before_flush')
def refuse_protected_changes(session, flush_context, instances):
    # Only requests: `flask seed-demo --reset` and other commands run outside one.
    if not has_request_context() or not enabled():
        return
    error = protected_change_error(session)
    if error:
        raise DemoAccountProtected(error)


def init_app(app):
    from .locks import refuse_with_message

    app.register_error_handler(DemoAccountProtected, refuse_with_message)
    if app.config.get('DEMO_MODE'):
        app.logger.warning(
            "DEMO_MODE is on: sign-in details cannot be changed and every page says this is a demo. "
            "Never use it with real records."
        )
