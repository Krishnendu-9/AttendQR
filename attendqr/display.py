"""How things are named on screen: roles, departments, subjects, sessions, teachers and people's initials."""

import re

from flask import has_app_context

from .access import ROLE_LABELS
from .services.settings import get_setting
from .utils import normalize_paper_code


def role_label(role):
    """What a role is called here: the Settings page's word ("Director"), else the usual one."""
    if role in ROLE_LABELS and has_app_context():
        return get_setting(f'role_{role}')
    return ROLE_LABELS.get(role, role.replace('_', ' ').title() if role else 'User')


def department_scope_label(department):
    """The department an account works in, as the rest of the app names it."""
    return department.display_name if department else 'Not assigned'


def is_hidden_special_subject(subject):
    return bool(subject and subject.is_special)


def subject_display_name(subject):
    if not subject:
        return ''
    if is_hidden_special_subject(subject):
        return 'Special Class'
    paper_code = normalize_paper_code(getattr(subject, 'paper_code', None))
    if paper_code:
        return f"{paper_code} - {subject.name}"
    return subject.name


# Titles left out of automatic initials: "Dr. Sutapa Chatterjee" is SC.
_NAME_TITLES = frozenset({'dr', 'prof', 'mr', 'mrs', 'ms', 'smt', 'sri', 'shri', 'miss'})


# Role words that start some usernames ("hod.partha.sarkar"): not part of the person's name.
_ROLE_WORDS = frozenset({'principal', 'hod', 'teacher', 'student'})


def avatar_initials(name, from_email=False):
    """Up to two letters for an avatar: "Dr. Manas Ghosh" is "MG", "Chocolate" is "C".

    Titles (Dr, Prof, ...) are skipped. from_email: the name is the part of an email address
    before the @, where a leading role word is skipped too ("hod.partha.sarkar" is "PS").
    """
    words = re.findall(r"[^\W\d_]+", name or '')
    named = [word for word in words if word.lower() not in _NAME_TITLES]
    if from_email and len(named) > 1 and named[0].lower() in _ROLE_WORDS:
        named = named[1:]
    letters = ''.join(word[0] for word in named[:2]).upper()
    return letters or (words[0][0].upper() if words else '?')


def teacher_short_name(teacher):
    """The teacher's short name for the routine grid: the one saved, else their initials."""
    if teacher is None:
        return ''
    if teacher.short_name:
        return teacher.short_name
    words = [word for word in re.findall(r"[A-Za-z]+", teacher.name or '') if word.lower() not in _NAME_TITLES]
    return ''.join(word[0] for word in words).upper()[:4] or (teacher.name or '')[:4]


def session_display_name(class_session):
    """The session's title, with its group for a group's session: "C291 - Networks Lab · Gr-1"."""
    if getattr(class_session, 'special_title', None):
        name = class_session.special_title
    else:
        name = subject_display_name(class_session.subject) if class_session.subject else 'Special Class'
    group = getattr(class_session, 'group', None)
    return f"{name} · {group.name}" if group else name


def build_account_profile(account):
    role = account.role
    profile = {
        'display_name': account.username,
        'username': account.username,
        'role_label': role_label(role),
        'email': account.username if '@' in (account.username or '') else None,
        'scope_label': 'System Access',
        'scope_value': 'All departments' if role == 'principal' else 'Not assigned',
        'details': [],
    }

    if role == 'student' and account.student:
        profile.update(
            {
                'display_name': account.student.name,
                'email': account.student.email,
                'scope_label': 'Department',
                'scope_value': account.student.department.display_name,
            }
        )
        profile['details'] = [
            ('Roll Number', account.student.roll_no),
            ('Semester', account.student.semester.name),
        ]
    elif role == 'teacher' and account.teacher:
        profile.update(
            {
                'display_name': account.teacher.name,
                'email': account.teacher.email,
                'scope_label': 'Department',
                'scope_value': account.teacher.department.display_name,
            }
        )
        profile['details'] = [('Teacher Profile', account.teacher.name)]
    elif role == 'hod':
        profile.update(
            {
                'scope_label': 'Department',
                'scope_value': account.department.display_name if account.department else 'Not assigned',
            }
        )
    return profile


def describe_delete_block(entity_name, counts):
    used_counts = [f"{label}: {value}" for label, value in counts.items() if value]
    if not used_counts:
        return f"{entity_name} still has linked records."
    return f"Cannot delete {entity_name} because it still has linked records ({', '.join(used_counts)})."
