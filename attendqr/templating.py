"""What templates can use: filters, globals, and the values injected into every page."""

import os

from flask import current_app, url_for
from flask_login import current_user

from .access import can_edit_account, can_manage_account, can_reset_staff_account, can_reset_student_access, user_role
from .display import (
    avatar_initials,
    department_scope_label,
    is_hidden_special_subject,
    role_label,
    session_display_name,
    subject_display_name,
    teacher_short_name,
)
from .emails import staff_email_html_pattern
from .security import get_csrf_token
from .services import demo_mode, notifications
from .services.settings import get_setting, institution_name, term, terms
from .utils import compact_number, format_12h, full_number, to_local, utc_now

# Stand-in id used to render API URL templates for JavaScript.
URL_ID_PLACEHOLDER = 987654321


def build_js_config():
    p = URL_ID_PLACEHOLDER
    return {
        'idPlaceholder': str(p),
        'minPasswordLength': current_app.config['MIN_PASSWORD_LENGTH'],
        'urls': {
            'semesters': url_for('api.semesters', department_id=p),
            'subjects': url_for('api.subjects', semester_id=p),
            'groups': url_for('api.groups', semester_id=p),
            'departmentSubjects': url_for('api.department_subjects', department_id=p),
            'teachers': url_for('api.teachers', department_id=p),
            'sessionQr': url_for('api.session_qr', id=p),
            'sessionAttendance': url_for('api.session_attendance', session_id=p),
        },
    }


def static_url(filename):
    """url_for('static') plus the file's modification time, so a rebuilt CSS or JS file is fetched at once."""
    folder = current_app.static_folder
    try:
        version = int(os.path.getmtime(os.path.join(folder, filename))) if folder else None
    except OSError:
        version = None
    if version is None:
        return url_for('static', filename=filename)
    return url_for('static', filename=filename, v=version)


def register_template_helpers(app):
    """Jinja filters, globals and the values every template can use."""
    # Stored timestamps are UTC; `value|local` gives the college's local time for formatting.
    app.jinja_env.filters['local'] = to_local
    # Counts: `n|full_number` is "6,000,000"; `n|compact_number` is "6M" for a small space.
    app.jinja_env.filters['full_number'] = full_number
    app.jinja_env.filters['compact_number'] = compact_number
    # A global, not a context value, so macros imported without context (monogram) can use it.
    app.jinja_env.globals['avatar_initials'] = avatar_initials
    # Subject colours in the routine: subject_color(subject) is a key for the .subject-<key> class.
    from .services.subject_colors import SUBJECT_COLORS, subject_color

    app.jinja_env.globals['subject_color'] = subject_color
    app.jinja_env.globals['subject_color_choices'] = list(SUBJECT_COLORS.items())

    @app.context_processor
    def inject_helpers():
        return {
            'now': utc_now,
            'role_label': role_label,
            'user_role': user_role,
            'department_scope_label': department_scope_label,
            'subject_display_name': subject_display_name,
            'is_hidden_special_subject': is_hidden_special_subject,
            'session_display_name': session_display_name,
            'teacher_short_name': teacher_short_name,
            # The institution's words: term('semester') is "Semester", or "Batch" where set.
            'term': term,
            'terms': terms,
            'format_12h': format_12h,
            'csrf_token': get_csrf_token,
            'can_edit_account': can_edit_account,
            'can_manage_account': can_manage_account,
            'can_toggle_account_status': can_manage_account,
            'can_reset_staff_account': can_reset_staff_account,
            'can_reset_student_access': can_reset_student_access,
            'attendance_target': get_setting('attendance_target'),
            # Empty unless the Principal names the institution; pages then show only "AttendQR".
            'institution_name': institution_name(),
            'min_password_length': app.config['MIN_PASSWORD_LENGTH'],
            'staff_email_pattern': staff_email_html_pattern,
            'staff_domains': app.config['ALLOWED_STAFF_DOMAINS'],
            'js_config': build_js_config,
            'static_url': static_url,
            # Called by the header for students only, so other pages make no query for it.
            'unread_notifications': lambda: notifications.unread_count(current_user),
            # A public demo (DEMO_MODE): the banner on every page and the one-click sign-ins.
            'demo_mode': demo_mode.enabled(),
            'demo_scans_anywhere': demo_mode.enabled() and demo_mode.scans_from_anywhere(),
            'demo_sign_ins': demo_mode.demo_sign_ins if demo_mode.enabled() else list,
            'demo_password': demo_mode.DEFAULT_DEMO_PASSWORD if demo_mode.enabled() else '',
        }
