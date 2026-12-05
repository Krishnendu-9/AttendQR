"""Email address rules: a valid address, and the domains staff accounts may use (ALLOWED_STAFF_DOMAINS)."""

import re

from flask import current_app

from .utils import normalize_email

EMAIL_PATTERN = re.compile(r"^[A-Za-z0-9.!#$%&'*+/=?^_`{|}~-]+@(?:[A-Za-z0-9-]+\.)+[A-Za-z]{2,}$")


def allowed_staff_domains():
    return tuple(current_app.config.get('ALLOWED_STAFF_DOMAINS') or ())


def is_valid_email(value):
    email = normalize_email(value)
    if not email or len(email) > 120:
        return False
    return bool(EMAIL_PATTERN.fullmatch(email))


def is_allowed_staff_email(value):
    email = normalize_email(value)
    return is_valid_email(email) and any(email.endswith(domain) for domain in allowed_staff_domains())


def email_format_rule_message():
    return "Use a valid email address."


def staff_email_rule_message():
    if not allowed_staff_domains():
        return (
            "Staff accounts cannot be created yet: the server administrator must set ALLOWED_STAFF_DOMAINS "
            "(for example @your-college.edu)."
        )
    return f"Use a valid email ending with {' or '.join(allowed_staff_domains())}."


def staff_email_html_pattern():
    """HTML pattern attribute matching the configured staff domains."""
    domains = '|'.join(domain.lstrip('@').replace('.', r'\.') for domain in allowed_staff_domains())
    return rf"^[^@\s]+@({domains})$" if domains else r"^[^@\s]+@[^@\s]+$"
