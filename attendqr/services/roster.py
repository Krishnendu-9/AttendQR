"""Student accounts and bulk student import."""

import csv
import io
import itertools

from flask import current_app

from ..access import can_access_department, current_department_id, is_principal, taught_classes, user_role
from ..emails import is_valid_email
from ..extensions import db
from ..models import Department, Semester, Student, User
from ..security import generate_temporary_password, hash_temporary_password
from ..utils import (
    bounded_int,
    normalize_course_name,
    normalize_email,
    normalize_header,
    normalize_roll_no,
    normalize_text,
    utc_now,
)
from .spreadsheet import xlsx_rows


def ensure_student_account(student):
    """Create or update the login account linked to a student profile.

    Returns the one-time password when a new account was created (show it to
    the staff member once; it is not stored), otherwise None. A student who has
    left the college gets no new account: Restore creates it when they come back.
    """
    if not student.email:
        return None
    existing = User.query.filter_by(student_id=student.id).first()
    if existing:
        existing.role = 'student'
        existing.username = student.email
        existing.department_id = student.department_id
        return None
    if student.left_at is not None or User.query.filter_by(username=student.email).first():
        return None
    # Random rather than the roll number: roll numbers and student emails are easy
    # to guess, so anyone could otherwise claim an account before its owner.
    temporary_password = generate_temporary_password()
    db.session.add(
        User(
            username=student.email,
            password=hash_temporary_password(temporary_password),
            role='student',
            department_id=student.department_id,
            student_id=student.id,
            is_active=True,
            must_change_password=True,
        )
    )
    return temporary_password


def department_labels(department):
    labels = {
        department.course_name.lower(),
        department.display_name.lower(),
        str(department.id),
    }
    if department.branch_name:
        labels.add(department.branch_name.lower())
        labels.add(f"{department.branch_name} - {department.course_name}".lower())
    return labels


def import_template_rows():
    headers = ['name', 'roll_no', 'email', 'semester']
    sample = ['Rahul Das', 'MCA2026001', 'mca2026001@college.example', 'Semester 1']
    if is_principal():
        headers.append('department')
        department = Department.query.order_by(Department.branch, Department.name).first()
        # Use a label the importer actually resolves, taken from real data when possible.
        sample.append(department.display_name if department else 'MCA - MCA')
    return headers, sample


def _limited(rows, limit):
    """At most `limit` rows; a ValueError for the user if there are more (read lazily, so a huge file stops early)."""
    result = list(itertools.islice(rows, limit + 1))
    if len(result) > limit:
        raise ValueError(
            f"The file has more than {limit} student rows. Split it into smaller files and upload each one."
        )
    return result


def parse_student_import(file_storage):
    limit = current_app.config['MAX_IMPORT_ROWS']
    filename = (file_storage.filename or '').lower()
    file_storage.stream.seek(0)
    if filename.endswith('.csv'):
        raw_bytes = file_storage.stream.read()
        try:
            content = raw_bytes.decode('utf-8-sig')
        except UnicodeDecodeError:
            content = raw_bytes.decode('latin-1', errors='replace')
        return _limited(csv.DictReader(io.StringIO(content)), limit)

    if filename.endswith('.xlsx'):
        header_row, rows = xlsx_rows(file_storage.stream, limit)
        if header_row is None:
            return []
        headers = [normalize_header(value) for value in header_row]
        return _limited(
            ({headers[index]: value for index, value in enumerate(values) if index < len(headers)} for values in rows),
            limit,
        )

    raise ValueError("Upload a .csv or .xlsx file")


def row_value(row, *keys):
    normalized = {normalize_header(key): value for key, value in row.items() if key is not None}
    for key in keys:
        value = normalized.get(key)
        if value is not None:
            if isinstance(value, float) and value.is_integer():
                value = int(value)
            return str(value).strip()
    return ''


class _DepartmentResolver:
    def __init__(self):
        self.departments = Department.query.all() if is_principal() else []
        self.own = db.session.get(Department, current_department_id()) if not is_principal() else None

    def resolve(self, row):
        """Return (department, error)."""
        if not is_principal():
            return self.own, None

        dept_id = row_value(row, 'department_id', 'dept_id')
        if dept_id:
            match = next((d for d in self.departments if str(d.id) == dept_id), None)
            return match, None if match else f"department_id {dept_id} not found"

        dept_name = row_value(row, 'department', 'dept')
        if not dept_name:
            return None, "department or department_id is required"
        wanted = normalize_course_name(dept_name).lower()
        matches = [d for d in self.departments if wanted in department_labels(d)]
        if len(matches) == 1:
            return matches[0], None
        if len(matches) > 1:
            return None, f"department '{dept_name}' matches more than one department; use department_id"
        return None, f"department '{dept_name}' not found"


def resolve_import_semester(row, department_id):
    sem_id = row_value(row, 'semester_id', 'sem_id')
    if sem_id:
        try:
            semester = db.session.get(Semester, bounded_int(sem_id))
        except ValueError:
            semester = None
        if semester and semester.department_id == department_id:
            return semester

    sem_name = row_value(row, 'semester', 'sem')
    if sem_name:
        return Semester.query.filter(
            Semester.department_id == department_id,
            db.func.lower(Semester.name) == sem_name.lower(),
        ).first()
    return None


def import_students_from_rows(rows):
    """Add valid rows to the session, uncommitted. Returns (created, errors): created is a list of
    (student, one-time password or None)."""
    created = []
    errors = []
    seen_rolls = set()
    seen_emails = set()
    resolver = _DepartmentResolver()

    for index, row in enumerate(rows, start=2):
        name = normalize_text(row_value(row, 'name', 'student_name'))
        roll_no = normalize_roll_no(row_value(row, 'roll_no', 'roll', 'roll_number'))
        email = normalize_email(row_value(row, 'email', 'student_email'))

        if not name or not roll_no or not email:
            errors.append(f"Row {index}: name, roll_no, and email are required")
            continue
        if not is_valid_email(email):
            errors.append(f"Row {index}: valid student email is required")
            continue
        department, department_error = resolver.resolve(row)
        if not department or not can_access_department(department.id):
            errors.append(f"Row {index}: {department_error or 'valid department is required'}")
            continue

        semester = resolve_import_semester(row, department.id)
        if not semester:
            errors.append(f"Row {index}: valid semester is required for {department.display_name}")
            continue
        if user_role() == 'teacher' and (department.id, semester.id) not in taught_classes():
            errors.append(f"Row {index}: {semester.name} is not a class you teach")
            continue
        if semester.attendance_locked:
            errors.append(f"Row {index}: {semester.name} is locked, so students cannot be added to it")
            continue

        roll_key = (roll_no, department.id, semester.id)
        if roll_key in seen_rolls:
            errors.append(f"Row {index}: duplicate roll number {roll_no} in uploaded file")
            continue
        if email in seen_emails:
            errors.append(f"Row {index}: duplicate email {email} in uploaded file")
            continue
        if Student.query.filter(
            Student.roll_no == roll_no,
            Student.department_id == department.id,
            Student.semester_id == semester.id,
        ).first():
            errors.append(f"Row {index}: roll number {roll_no} already exists")
            continue
        if Student.query.filter(Student.email == email).first():
            errors.append(f"Row {index}: email {email} already exists")
            continue
        if User.query.filter(User.username == email).first():
            errors.append(f"Row {index}: login account email {email} already exists")
            continue

        # Sessions the class held before the import are not the student's (services/counting.py).
        student = Student(
            name=name,
            roll_no=roll_no,
            email=email,
            department_id=department.id,
            semester_id=semester.id,
            class_joined_at=utc_now(),
        )
        db.session.add(student)
        db.session.flush()
        created.append((student, ensure_student_account(student)))
        seen_rolls.add(roll_key)
        seen_emails.add(email)

    # Not committed here: the caller commits once, with its activity log entry, so the students
    # and the record of their import are saved together or not at all.
    return created, errors
