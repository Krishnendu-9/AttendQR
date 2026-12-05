"""Role-based access control: roles, department scope, scoped queries and account rules."""

from functools import wraps

from flask import abort, g
from flask_login import current_user
from sqlalchemy import and_, false, or_, select

from .config import Config
from .extensions import db, login_manager
from .models import (
    STAFF_ROLES,
    ActivityLog,
    ClassSession,
    Department,
    Semester,
    Student,
    Subject,
    SubjectTeacher,
    Teacher,
    User,
)

# The usual names; the Principal may rename them on the Settings page (role_label() gives the current one).
ROLE_LABELS = Config.ROLE_NAMES


def user_role():
    """The current user's role, or None. Unknown or empty roles never gain access."""
    if not current_user.is_authenticated:
        return None
    role = getattr(current_user, 'role', None)
    return role if role in ROLE_LABELS else None


def is_principal():
    return user_role() == 'principal'


def role_required(*roles):
    def decorator(fn):
        @wraps(fn)
        def wrapper(*args, **kwargs):
            if not current_user.is_authenticated:
                return login_manager.unauthorized()
            if user_role() not in roles:
                abort(403)
            return fn(*args, **kwargs)

        return wrapper

    return decorator


# ── Scope ────────────────────────────────────────────────────


def current_department_id():
    if not current_user.is_authenticated:
        return None
    role = user_role()
    if role == 'teacher':
        # A teacher account without a teacher profile has no scope at all.
        return current_user.teacher.department_id if current_user.teacher else None
    if role == 'student' and current_user.student:
        return current_user.student.department_id
    return current_user.department_id


def current_teacher_id():
    if current_user.is_authenticated and user_role() == 'teacher':
        return current_user.teacher_id
    return None


def own_teacher_profile():
    """The current user's teacher profile when they teach: a teacher, or an HOD who also teaches.

    Only for their own classes (Today's classes, My routine). Scoping stays by role:
    current_teacher_id() is for the teacher role alone, and an HOD keeps department-wide rights.
    """
    if current_user.is_authenticated and user_role() in ('teacher', 'hod'):
        return current_user.teacher
    return None


def own_teacher_filter(column):
    """SQL condition: `column` is the current teacher. Never true without a teacher profile,
    because `column == None` would become `IS NULL` and match every unassigned row."""
    teacher_id = current_teacher_id()
    return column == teacher_id if teacher_id else false()


def is_own_teacher(teacher_id):
    """Whether `teacher_id` is the current teacher's profile (never true without one)."""
    own = current_teacher_id()
    return own is not None and teacher_id == own


def can_access_department(department_id):
    if department_id is None:
        return False
    if is_principal():
        return True
    dept_id = current_department_id()
    return dept_id is not None and int(department_id) == int(dept_id)


def can_access_student(student):
    if is_principal():
        return True
    if user_role() == 'student':
        return current_user.student_id == student.id
    return can_access_department(student.department_id)


def taught_subject_clause(subject_id_column):
    """SQL condition: `subject_id_column` is a subject the current teacher teaches, as its main
    teacher or a co-teacher. Never true without a teacher profile."""
    teacher_id = current_teacher_id()
    if not teacher_id:
        return false()
    return or_(
        subject_id_column.in_(select(Subject.id).where(Subject.teacher_id == teacher_id)),
        subject_id_column.in_(select(SubjectTeacher.subject_id).where(SubjectTeacher.teacher_id == teacher_id)),
    )


def taught_subject_ids():
    """For teachers: the ids of the subjects they teach (main or co-teacher), once per request."""
    if 'taught_subject_ids' not in g:
        g.taught_subject_ids = (
            {subject_id for (subject_id,) in db.session.query(Subject.id).filter(taught_subject_clause(Subject.id))}
            if current_teacher_id()
            else set()
        )
    return g.taught_subject_ids


def teacher_session_clause():
    """SQL condition for a teacher's sessions: ones they ran, and every session of a subject they teach
    (so co-teachers can run and correct their shared classes)."""
    return or_(own_teacher_filter(ClassSession.teacher_id), taught_subject_clause(ClassSession.subject_id))


def taught_classes():
    """For teachers: the classes, as (department_id, semester_id), they teach a subject in (main or co-teacher).

    Worked out once per request, since a student list asks for every row.
    """
    if 'taught_classes' not in g:
        ids = taught_subject_ids()
        g.taught_classes = (
            {
                (department_id, semester_id)
                for department_id, semester_id in db.session.query(Subject.department_id, Subject.semester_id)
                .filter(Subject.id.in_(ids))
                .distinct()
            }
            if ids
            else set()
        )
    return g.taught_classes


def can_reset_student_access(student):
    """Whether the current user may reset a student's password or registered phone.

    Either reset hands over the account: a password reset shows the staff member a
    working one-time password, and a device reset lets the next phone the student scans
    from become theirs. So a teacher may do them only for classes they teach; the HOD
    and the Principal for every student they can see.
    """
    role = user_role()
    if role == 'teacher':
        return can_access_student(student) and (student.department_id, student.semester_id) in taught_classes()
    return role in ('principal', 'hod') and can_access_student(student)


def can_access_teacher(teacher):
    if is_principal():
        return True
    if user_role() == 'teacher':
        return is_own_teacher(teacher.id)
    return can_access_department(teacher.department_id)


def can_access_subject(subject):
    if not subject:
        return False
    if user_role() == 'teacher':
        return subject.id in taught_subject_ids()
    return can_access_department(subject.department_id)


def can_access_session(class_session):
    if not class_session or not class_session.subject:
        return False
    if user_role() == 'teacher':
        return can_access_department(class_session.subject.department_id) and (
            is_own_teacher(class_session.teacher_id) or class_session.subject_id in taught_subject_ids()
        )
    return user_role() in ('principal', 'hod') and can_access_subject(class_session.subject)


def department_filter(column):
    """SQL condition: `column` is the current user's department. Never true without one
    (`column == None` would become `IS NULL`)."""
    dept_id = current_department_id()
    return column == dept_id if dept_id else false()


def is_teacher_in_own_department(account):
    """For HODs: whether `account` is a teacher account in the HOD's department."""
    dept_id = current_department_id()
    return account.role == 'teacher' and dept_id is not None and account.department_id == dept_id


def visible_departments_query():
    query = Department.query
    if not is_principal():
        query = query.filter(department_filter(Department.id))
    return query


def ordered_departments_query():
    return visible_departments_query().order_by(Department.branch, Department.name)


def visible_semesters_query():
    query = Semester.query
    if not is_principal():
        query = query.filter(department_filter(Semester.department_id))
    return query


def visible_subjects_query():
    query = Subject.query.filter(Subject.is_special.is_(False))
    if user_role() == 'teacher':
        query = query.filter(taught_subject_clause(Subject.id))
    elif not is_principal():
        query = query.filter(department_filter(Subject.department_id))
    return query


def visible_teachers_query():
    query = Teacher.query
    if user_role() == 'teacher':
        query = query.filter(own_teacher_filter(Teacher.id))
    elif not is_principal():
        query = query.filter(department_filter(Teacher.department_id))
    return query


def visible_students_query():
    query = Student.query
    if user_role() == 'student':
        query = query.filter(Student.id == current_user.student_id)
    elif not is_principal():
        query = query.filter(department_filter(Student.department_id))
    return query


def visible_sessions_query():
    query = ClassSession.query.join(Subject)
    if user_role() == 'teacher':
        query = query.filter(teacher_session_clause())
    elif not is_principal():
        query = query.filter(department_filter(Subject.department_id))
    return query


def visible_activity_logs_query():
    query = ActivityLog.query.outerjoin(User, ActivityLog.actor_user_id == User.id)
    if is_principal():
        return query
    if user_role() == 'hod':
        return query.filter(
            or_(
                ActivityLog.actor_user_id == current_user.id,
                and_(department_filter(ActivityLog.department_id), User.role == 'teacher'),
            )
        )
    return query.filter(ActivityLog.actor_user_id == current_user.id)


def own_security_activity_logs_query():
    return ActivityLog.query.filter(
        ActivityLog.action.in_(OWN_SECURITY_ACTIONS),
        or_(
            ActivityLog.actor_user_id == current_user.id,
            and_(ActivityLog.target_type == 'user', ActivityLog.target_id == current_user.id),
        ),
    )


# ── Account management rules ─────────────────────────────────


def has_active_hod(department_id, exclude_user_id=None):
    query = User.query.filter_by(role='hod', department_id=department_id, is_active=True)
    if exclude_user_id:
        query = query.filter(User.id != exclude_user_id)
    return db.session.query(query.exists()).scalar()


def can_manage_account(account):
    if user_role() == 'hod':
        return is_teacher_in_own_department(account)
    if not is_principal():
        return False
    if account.role == 'student' or account.id == current_user.id:
        return False
    if (
        account.role == 'principal'
        and account.is_active
        and User.query.filter_by(role='principal', is_active=True).count() <= 1
    ):
        return False
    return True


def can_edit_account(account):
    if account.role == 'student':
        return False
    if user_role() == 'hod':
        return is_teacher_in_own_department(account)
    return is_principal()


def can_reset_staff_account(account):
    if user_role() == 'hod':
        return is_teacher_in_own_department(account)
    if not is_principal():
        return False
    return account.role in STAFF_ROLES and account.id != current_user.id


# Actions shown to users in their own "Recent Security Activity".
OWN_SECURITY_ACTIONS = (
    'password_changed',
    'account_password_reset',
    'account_status_changed',
    'login_failed',
    'login_locked',
)
