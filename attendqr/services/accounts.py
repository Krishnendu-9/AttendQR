"""Staff accounts (Principal, HOD, Teacher): creating, editing, deleting, activating and resetting them.

The functions check the rules, change the records and log the activity; the caller commits.
They raise AccountError for a problem to show to the user, and AccountForbidden when the
current user may not make the change at all.
"""

from dataclasses import dataclass

from werkzeug.security import generate_password_hash

from ..access import (
    can_access_department,
    can_access_teacher,
    current_department_id,
    has_active_hod,
    is_principal,
    user_role,
)
from ..display import describe_delete_block, role_label
from ..emails import is_allowed_staff_email, staff_email_rule_message
from ..extensions import db
from ..models import ClassSession, Subject, Teacher, User
from ..security import (
    clear_login_failures,
    generate_temporary_password,
    hash_temporary_password,
    password_policy_error,
)
from ..utils import normalize_email, normalize_text, parse_int_value
from . import two_factor
from .audit import log_activity

MAX_TEACHER_NAME = 100
MAX_SHORT_NAME = 10


class AccountError(ValueError):
    """A validation problem to show to the user."""


class AccountForbidden(Exception):
    """The current user may not make this change (a 403, not a message)."""


@dataclass(frozen=True)
class AccountForm:
    """What the Accounts page sends to add or edit a staff account."""

    username: str
    teacher_name: str
    short_name: str | None
    # Whether the form had the short-name field at all: one without it leaves the saved one alone.
    sends_short_name: bool
    department_id: int | None
    subject_id: int | None
    role: str | None = None
    password: str = ''
    confirm_password: str = ''

    @classmethod
    def from_form(cls, form):
        return cls(
            username=normalize_email(form.get('username', '')),
            teacher_name=normalize_text(form.get('teacher_name')),
            short_name=normalize_text(form.get('teacher_short_name')) or None,
            sends_short_name='teacher_short_name' in form,
            department_id=parse_int_value(form.get('department_id')),
            subject_id=parse_int_value(form.get('subject_id')),
            role=form.get('role'),
            password=form.get('password', ''),
            confirm_password=form.get('confirm_password', ''),
        )


def teacher_links(teacher_id):
    """{label: count} of the records that tie a teacher profile to its department."""
    return {
        'assigned subjects': Subject.query.filter_by(teacher_id=teacher_id).count(),
        'sessions': ClassSession.query.filter_by(teacher_id=teacher_id).count(),
    }


def _teacher_move_block(teacher, department_id):
    if department_id == teacher.department_id:
        return
    links = teacher_links(teacher.id)
    if any(links.values()):
        raise AccountError(describe_delete_block(f"moving teacher '{teacher.name}'", links))


def _check_teacher_names(form, *, required):
    if required and not form.teacher_name:
        raise AccountError("Teacher name is required for teacher accounts.")
    if len(form.teacher_name) > MAX_TEACHER_NAME:
        raise AccountError(f"Teacher name must be at most {MAX_TEACHER_NAME} characters.")
    if form.short_name and len(form.short_name) > MAX_SHORT_NAME:
        raise AccountError(f"Keep the short name to {MAX_SHORT_NAME} characters, such as SC or MG.")


def _teacher_profile(form, department_id, current=None):
    """The teacher profile an account teaches with: its current one, one already under this email,
    or a new one. Renamed, moved and given the account's email."""
    existing = Teacher.query.filter(Teacher.email == form.username).first()
    if current is not None and existing is not None and existing.id != current.id:
        raise AccountError(f"Teacher email '{form.username}' already belongs to another teacher profile.")
    teacher = current or existing
    if teacher is None:
        teacher = Teacher(name=form.teacher_name, email=form.username, department_id=department_id)
        db.session.add(teacher)
        db.session.flush()
    else:
        if not can_access_teacher(teacher):
            raise AccountError("You can link teacher profiles only in your department.")
        _teacher_move_block(teacher, department_id)
        teacher.name, teacher.email, teacher.department_id = form.teacher_name, form.username, department_id
    if form.sends_short_name:
        teacher.short_name = form.short_name
    return teacher


def _assign_subject(subject_id, department_id, teacher):
    """Make `teacher` the main teacher of the chosen subject, if one was chosen; return it."""
    if not subject_id:
        return None
    subject = db.session.get(Subject, subject_id)
    if not subject or subject.is_special or subject.department_id != department_id:
        raise AccountError("Please select a valid subject from the same department.")
    subject.teacher_id = teacher.id
    return subject


def _teacher_department(form):
    """The department of a teacher account: the chosen one for the Principal, the HOD's own otherwise."""
    return form.department_id if is_principal() else current_department_id()


def _hod_department(account_id, form, *, active=True):
    if not form.department_id:
        raise AccountError("Valid department is required for HOD accounts.")
    if not can_access_department(form.department_id):
        raise AccountForbidden
    if active and has_active_hod(form.department_id, exclude_user_id=account_id):
        raise AccountError("This department already has an active HOD. Deactivate the current HOD first.")
    return form.department_id


def _check_email(form, account_id=None):
    if not form.username:
        raise AccountError("Account email is required.")
    if not is_allowed_staff_email(form.username):
        raise AccountError(staff_email_rule_message())
    others = User.query.filter(User.username == form.username)
    if account_id is not None:
        others = others.filter(User.id != account_id)
    if others.first():
        raise AccountError(f"Account email '{form.username}' already exists.")


def create_account(form, roles):
    """Add a staff account with a password the user must change at first login.

    `roles` are the roles the current user may create. Returns (account, the subject assigned or None).
    """
    role = form.role or ('teacher' if user_role() == 'hod' else 'principal')
    if not form.username or not form.password:
        raise AccountError("Account email and password are required.")
    if role not in roles:
        raise AccountError("Invalid role selected.")
    _check_email(form)
    policy_error = password_policy_error(form.password, [form.username])
    if policy_error:
        raise AccountError(policy_error)
    if form.password != form.confirm_password:
        raise AccountError("Passwords do not match.")

    department_id = teacher = assigned_subject = None
    if role == 'hod':
        _check_teacher_names(form, required=False)
        department_id = _hod_department(None, form)
        if form.teacher_name:  # the HOD also teaches: Today's classes, My routine, subjects of their own
            teacher = _teacher_profile(form, department_id)
    elif role == 'teacher':
        _check_teacher_names(form, required=True)
        department_id = _teacher_department(form)
        if not department_id or not can_access_department(department_id):
            raise AccountError("Valid department is required for teacher accounts.")
        teacher = _teacher_profile(form, department_id)
        assigned_subject = _assign_subject(form.subject_id, department_id, teacher)

    account = User(
        username=form.username,
        password=generate_password_hash(form.password),
        role=role,
        department_id=department_id,
        teacher_id=teacher.id if teacher else None,
        is_active=True,
        must_change_password=True,
    )
    db.session.add(account)
    db.session.flush()
    log_activity(
        'account_created', f"Created {role_label(role)} account '{form.username}'.", 'user', account.id, department_id
    )
    return account, assigned_subject


def update_account(account, form):
    """Change a staff account's email and, for an HOD or Teacher, its department and teacher profile."""
    _check_email(form, account.id)

    if account.role == 'hod':
        if not is_principal():
            raise AccountForbidden
        _check_teacher_names(form, required=False)
        department_id = _hod_department(account.id, form, active=account.is_active)
        if form.teacher_name:  # the HOD also teaches
            account.teacher_id = _teacher_profile(form, department_id, account.teacher).id
        elif account.teacher_id:
            # No longer teaches: the profile stays (with its subjects and sessions), unlinked.
            account.teacher_id = None
        account.department_id = department_id
    elif account.role == 'teacher':
        _check_teacher_names(form, required=True)
        department_id = _teacher_department(form)
        if not department_id:
            raise AccountError("Valid department is required for teacher accounts.")
        if not can_access_department(department_id):
            raise AccountForbidden
        teacher = _teacher_profile(form, department_id, account.teacher)
        account.teacher_id = teacher.id
        account.department_id = department_id
        _assign_subject(form.subject_id, department_id, teacher)

    account.username = form.username
    log_activity(
        'account_updated',
        f"Updated {role_label(account.role)} account '{account.username}'.",
        'user',
        account.id,
        account.department_id,
    )


def delete_account(account):
    """Delete a staff account. Refused while its teacher profile has subjects or sessions."""
    if account.teacher_id:
        links = teacher_links(account.teacher_id)
        if any(links.values()):
            raise AccountError(describe_delete_block(f"account '{account.username}'", links))
    log_activity(
        'account_deleted',
        f"Deleted {role_label(account.role)} account '{account.username}'.",
        'user',
        account.id,
        account.department_id,
    )
    clear_login_failures(account.username)
    db.session.delete(account)


def set_account_active(account, active):
    """Activate or deactivate an account; deactivating signs it out everywhere."""
    if (
        active
        and account.role == 'hod'
        and account.department_id
        and has_active_hod(account.department_id, exclude_user_id=account.id)
    ):
        raise AccountError("This department already has an active HOD. Deactivate that HOD first.")
    account.is_active = active
    if not active:
        account.rotate_session_token()
    log_activity(
        'account_status_changed',
        f"{'Activated' if active else 'Deactivated'} {role_label(account.role)} account '{account.username}'.",
        'user',
        account.id,
        account.department_id,
    )


def reset_account_password(account):
    """Give the account a one-time password (returned), sign it out everywhere and clear its failed logins."""
    temporary_password = generate_temporary_password()
    account.password = hash_temporary_password(temporary_password)
    account.must_change_password = True
    account.rotate_session_token()
    clear_login_failures(account.username)
    log_activity(
        'account_password_reset',
        f"Reset password for {role_label(account.role)} account '{account.username}'.",
        'user',
        account.id,
        account.department_id,
    )
    return temporary_password


def reset_account_two_step(account):
    """Turn two-step sign-in off (a lost phone) and sign the account out everywhere."""
    two_factor.disable(account)
    account.rotate_session_token()
    log_activity(
        'two_factor_reset',
        f"Reset two-step sign-in for {role_label(account.role)} account '{account.username}'.",
        'user',
        account.id,
        account.department_id,
    )
