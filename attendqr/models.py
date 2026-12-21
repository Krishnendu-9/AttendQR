"""The database tables, as typed SQLAlchemy models. Migrations (migrations/versions) build the same schema."""

from __future__ import annotations

import re
import secrets
from datetime import date, datetime, time
from typing import ClassVar

import sqlalchemy as sa
from flask_login import UserMixin
from sqlalchemy import (
    Boolean,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    String,
    Text,
    Time,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .extensions import Model
from .utils import utc_now


def new_session_token():
    return secrets.token_hex(16)


def one_of(column, values, name):
    """A CHECK constraint that `column` holds one of `values`. The app validates first; this guards the data."""
    allowed = ', '.join(f"'{value}'" for value in values)
    return CheckConstraint(f"{column} IN ({allowed})", name=name)


# Every role, and those that are staff. The one list: access.py labels these, and the database checks them.
STAFF_ROLES = ('principal', 'hod', 'teacher')
ROLES = (*STAFF_ROLES, 'student')


class User(UserMixin, Model):
    """Every login: Principal, HOD, Teacher and Student accounts (see `role`)."""

    # Not "user": that is a reserved word in PostgreSQL.
    __tablename__ = 'user_account'
    __table_args__ = (one_of('role', ROLES, 'ck_user_account_role'),)

    id: Mapped[int] = mapped_column(primary_key=True)
    # Always stored lower case (normalize_email), so lookups compare it directly and use the unique index.
    username: Mapped[str] = mapped_column(String(80), unique=True)
    password: Mapped[str] = mapped_column(String(200))
    role: Mapped[str] = mapped_column(String(20))  # one of ROLES
    department_id: Mapped[int | None] = mapped_column(ForeignKey('department.id', ondelete='SET NULL'))
    teacher_id: Mapped[int | None] = mapped_column(ForeignKey('teacher.id', ondelete='SET NULL'))
    student_id: Mapped[int | None] = mapped_column(ForeignKey('student.id', ondelete='SET NULL'))
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)  # pyright: ignore[reportIncompatibleVariableOverride]
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    # Part of the login session identifier; rotating it signs out every existing session.
    session_token: Mapped[str] = mapped_column(String(64), default=new_session_token)
    # Two-step sign-in (services/two_factor.py). The secret is set once the user has proved
    # their authenticator works; until then it waits in totp_pending_secret. Both are stored
    # encrypted (Fernet, keyed from SECRET_KEY), so a copy of the database cannot make codes.
    totp_secret: Mapped[str | None] = mapped_column(String(255))
    totp_pending_secret: Mapped[str | None] = mapped_column(String(255))
    totp_enabled_at: Mapped[datetime | None] = mapped_column(DateTime)
    # The last 30-second step a code was accepted for: each code works once.
    totp_last_step: Mapped[int | None] = mapped_column(Integer)
    # JSON list of SHA-256 hashes of the unused recovery codes.
    recovery_codes: Mapped[str | None] = mapped_column(Text)

    department: Mapped[Department | None] = relationship(foreign_keys=[department_id])
    teacher: Mapped[Teacher | None] = relationship(foreign_keys=[teacher_id])
    student: Mapped[Student | None] = relationship(foreign_keys=[student_id])

    def get_id(self):
        return f"{self.id}:{self.session_token}"

    def rotate_session_token(self):
        self.session_token = new_session_token()


class LoginThrottle(Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(255), unique=True)
    username: Mapped[str] = mapped_column(String(120), index=True)
    failures: Mapped[int] = mapped_column(Integer, default=0)
    window_started_at: Mapped[datetime | None] = mapped_column(DateTime)
    locked_until: Mapped[datetime | None] = mapped_column(DateTime)


class Department(Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100), unique=True)
    branch: Mapped[str | None] = mapped_column(String(20))

    semesters: Mapped[list[Semester]] = relationship(back_populates='department')
    subjects: Mapped[list[Subject]] = relationship(back_populates='department')
    teachers: Mapped[list[Teacher]] = relationship(back_populates='department')
    students: Mapped[list[Student]] = relationship(back_populates='department', foreign_keys='Student.department_id')

    @property
    def course_name(self):
        return self.name

    @property
    def branch_name(self):
        return (self.branch or '').strip().upper()

    @property
    def display_name(self):
        """ "MCA" for "Master of Computer Application (MCA)", with the branch in front when set: "BTECH - CSE"."""
        match = re.search(r'\((.*?)\)', self.course_name)
        if match:
            short_form = match.group(1).strip()
            if self.branch_name:
                return f"{self.branch_name} - {short_form}"
            return short_form

        if self.branch_name:
            return f"{self.branch_name} - {self.course_name}"
        return self.course_name


class Semester(Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(50))
    department_id: Mapped[int] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    # Set once the semester's attendance is final (after exams): nothing in it can change until unlocked.
    attendance_locked_at: Mapped[datetime | None] = mapped_column(DateTime)
    attendance_locked_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_semester_locked_by_user'),
    )
    # The exam eligibility percentages in force when it was locked, so changing the settings
    # afterwards does not change a final semester's eligibility. Cleared on unlock.
    locked_eligibility_percent: Mapped[int | None] = mapped_column(Integer)
    locked_condonation_percent: Mapped[int | None] = mapped_column(Integer)

    department: Mapped[Department] = relationship(back_populates='semesters')
    locked_by: Mapped[User | None] = relationship(foreign_keys=[attendance_locked_by_user_id])
    subjects: Mapped[list[Subject]] = relationship(back_populates='semester')
    students: Mapped[list[Student]] = relationship(back_populates='semester', foreign_keys='Student.semester_id')

    @property
    def attendance_locked(self):
        return self.attendance_locked_at is not None


class Subject(Model):
    __table_args__ = (Index('ix_subject_department_semester', 'department_id', 'semester_id'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    paper_code: Mapped[str | None] = mapped_column(String(50))
    department_id: Mapped[int] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    semester_id: Mapped[int] = mapped_column(ForeignKey('semester.id', ondelete='CASCADE'))
    teacher_id: Mapped[int | None] = mapped_column(ForeignKey('teacher.id', ondelete='SET NULL'))
    # Off for something taught but never counted, such as a non-credit course: its sessions are
    # listed in reports but, like special classes, count in nobody's percentage.
    counts_towards_attendance: Mapped[bool] = mapped_column(Boolean, default=True, server_default=sa.true())
    # The group the subject is for (an elective, or a lab one batch takes); new sessions default to it.
    group_id: Mapped[int | None] = mapped_column(
        ForeignKey('class_group.id', ondelete='SET NULL', name='fk_subject_group')
    )
    # Its colour in the routine (a key of services/subject_colors.SUBJECT_COLORS). NULL: chosen
    # automatically, so a class's subjects differ without anyone setting them.
    color: Mapped[str | None] = mapped_column(String(12))
    # The hidden subject a class's special classes (workshops, talks) belong to: shown, never counted,
    # and left out of subject lists (services/sessions.get_or_create_special_subject).
    is_special: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())

    department: Mapped[Department] = relationship(back_populates='subjects')
    semester: Mapped[Semester] = relationship(back_populates='subjects')
    teacher: Mapped[Teacher | None] = relationship(back_populates='assigned_subjects', foreign_keys=[teacher_id])
    group: Mapped[ClassGroup | None] = relationship(foreign_keys=[group_id])
    # Teachers besides the main one (subject.teacher) who run and correct its sessions.
    co_teachers: Mapped[list[Teacher]] = relationship(
        secondary='subject_teacher', order_by='Teacher.name', back_populates='co_taught_subjects'
    )
    sessions: Mapped[list[ClassSession]] = relationship(back_populates='subject')


class SubjectTeacher(Model):
    """A co-teacher of a subject, such as the second teacher of a lab (MG + SC)."""

    __table_args__ = (
        Index('uq_subject_teacher', 'subject_id', 'teacher_id', unique=True),
        Index('ix_subject_teacher_teacher_id', 'teacher_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey('subject.id', ondelete='CASCADE'))
    teacher_id: Mapped[int] = mapped_column(ForeignKey('teacher.id', ondelete='CASCADE'))


class Teacher(Model):
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    email: Mapped[str] = mapped_column(String(120), unique=True)  # lower case, like User.username
    department_id: Mapped[int] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    # Initials shown in the routine grid ("SC", "MG"); display.teacher_short_name() fills a missing one.
    short_name: Mapped[str | None] = mapped_column(String(10))

    department: Mapped[Department] = relationship(back_populates='teachers')
    assigned_subjects: Mapped[list[Subject]] = relationship(back_populates='teacher', foreign_keys='Subject.teacher_id')
    co_taught_subjects: Mapped[list[Subject]] = relationship(secondary='subject_teacher', back_populates='co_teachers')
    sessions: Mapped[list[ClassSession]] = relationship(back_populates='teacher')


class Student(Model):
    __table_args__ = (
        UniqueConstraint('roll_no', 'department_id', 'semester_id', name='unique_roll_dept_sem'),
        # A registered device belongs to exactly one student (NULLs are allowed many times).
        Index('uq_student_device_id', 'device_id', unique=True),
        # Every report and the session view list the students of one class.
        Index('ix_student_department_semester', 'department_id', 'semester_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(100))
    roll_no: Mapped[str] = mapped_column(String(20))  # upper case (normalize_roll_no)
    email: Mapped[str] = mapped_column(String(120), unique=True)  # lower case (normalize_email)
    department_id: Mapped[int] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    semester_id: Mapped[int] = mapped_column(ForeignKey('semester.id', ondelete='CASCADE'))
    device_id: Mapped[str | None] = mapped_column(String(100))
    # When the student was added to, or moved into, their current class. Sessions held before
    # then are not theirs unless they have an attendance entry for one (services/counting.py).
    # NULL: in the class from the start (every student from before migration 0024).
    class_joined_at: Mapped[datetime | None] = mapped_column(DateTime)
    # When the student left the college (graduated, dropped out, transferred), with why. Their time in
    # their class ends then, as if they had moved out (services/enrollment.py); their records stay.
    # NULL: still a student here.
    left_at: Mapped[datetime | None] = mapped_column(DateTime)
    left_reason: Mapped[str | None] = mapped_column(String(200))

    department: Mapped[Department] = relationship(back_populates='students', foreign_keys=[department_id])
    semester: Mapped[Semester] = relationship(back_populates='students', foreign_keys=[semester_id])
    group_memberships: Mapped[list[ClassGroupMember]] = relationship(
        back_populates='student', cascade='all, delete-orphan', passive_deletes=True
    )
    attendances: Mapped[list[Attendance]] = relationship(back_populates='student', cascade='all, delete-orphan')
    leave_requests: Mapped[list[LeaveRequest]] = relationship(back_populates='student', cascade='all, delete-orphan')
    spot_checks: Mapped[list[SpotCheck]] = relationship(back_populates='student', cascade='all, delete-orphan')
    passkeys: Mapped[list[Passkey]] = relationship(
        back_populates='student', cascade='all, delete-orphan', passive_deletes=True
    )
    condonations: Mapped[list[Condonation]] = relationship(back_populates='student', cascade='all, delete-orphan')


class StudentClassHistory(Model):
    """A class (department and semester) a student was moved out of, and when.

    Reports select students by their current class, so without this a promoted
    student would vanish from their old semester's reports and shortage list.
    """

    __table_args__ = (Index('ix_student_class_history_class', 'department_id', 'semester_id'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey('student.id', ondelete='CASCADE'), index=True)
    department_id: Mapped[int] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    semester_id: Mapped[int] = mapped_column(ForeignKey('semester.id', ondelete='CASCADE'))
    # When they had joined that class (NULL: from the start). Sessions before it were not theirs either.
    joined_at: Mapped[datetime | None] = mapped_column(DateTime)
    # Sessions created from this moment on are not the student's.
    left_at: Mapped[datetime] = mapped_column(DateTime)


class ClassGroup(Model):
    """A named part of one class (department and semester): a lab batch, an elective, a tutorial set.

    A session can be for one group; it then counts only for the students who were members
    when it was held (services/groups.py). A student may be in several groups.
    """

    __table_args__ = (Index('ix_class_group_semester_id', 'semester_id'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    department_id: Mapped[int] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    semester_id: Mapped[int] = mapped_column(ForeignKey('semester.id', ondelete='CASCADE'))
    name: Mapped[str] = mapped_column(String(60))  # unique within the semester, ignoring case (see below)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    department: Mapped[Department] = relationship()
    semester: Mapped[Semester] = relationship()
    memberships: Mapped[list[ClassGroupMember]] = relationship(
        back_populates='group', cascade='all, delete-orphan', passive_deletes=True
    )


# A group name is unique within its semester, ignoring case ("Gr-1" and "GR-1" are one group).
Index('uq_class_group_semester_name', ClassGroup.semester_id, sa.func.lower(ClassGroup.name), unique=True)


class ClassGroupMember(Model):
    """A student's time in a group. Leaving sets left_at; the row stays, so old sessions keep counting."""

    __table_args__ = (
        Index('ix_class_group_member_group_student', 'group_id', 'student_id'),
        Index('ix_class_group_member_student_id', 'student_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey('class_group.id', ondelete='CASCADE'))
    student_id: Mapped[int] = mapped_column(ForeignKey('student.id', ondelete='CASCADE'))
    joined_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    left_at: Mapped[datetime | None] = mapped_column(DateTime)

    group: Mapped[ClassGroup] = relationship(back_populates='memberships')
    student: Mapped[Student] = relationship(back_populates='group_memberships')


class ClassSession(Model):
    __table_args__ = (
        Index('ix_class_session_subject_id', 'subject_id'),
        Index('ix_class_session_teacher_id', 'teacher_id'),
        Index('ix_class_session_created_at', 'created_at'),
        Index('ix_class_session_group_id', 'group_id'),
        # One session per class occurrence in the routine (NULLs allowed many times).
        Index('uq_class_session_occurrence', 'timetable_entry_id', 'occurrence_date', unique=True),
        # One session per submitted Generate form, so a double click or a resent form opens the first.
        Index('uq_class_session_create_token', 'create_token', unique=True),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    subject_id: Mapped[int] = mapped_column(ForeignKey('subject.id', ondelete='CASCADE'))
    teacher_id: Mapped[int | None] = mapped_column(ForeignKey('teacher.id', ondelete='SET NULL'))
    special_title: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    expires_at: Mapped[datetime] = mapped_column(DateTime)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    # The group the session is for; NULL means the whole class. A group with sessions cannot be
    # deleted (the app refuses; the key is NO ACTION so a department's cascade still works).
    group_id: Mapped[int | None] = mapped_column(ForeignKey('class_group.id', name='fk_class_session_group'))
    # The routine class this session holds, and on which date (services/routine.py). NULL: started
    # outside the routine ("Unscheduled" where the class has a published routine).
    timetable_entry_id: Mapped[int | None] = mapped_column(
        ForeignKey('timetable_entry.id', ondelete='SET NULL', name='fk_class_session_timetable_entry'),
    )
    occurrence_date: Mapped[date | None] = mapped_column(Date)
    # The one-time token of the Generate form that created it (services/sessions.py); NULL otherwise.
    create_token: Mapped[str | None] = mapped_column(String(32))

    subject: Mapped[Subject] = relationship(back_populates='sessions')
    teacher: Mapped[Teacher | None] = relationship(back_populates='sessions')
    group: Mapped[ClassGroup | None] = relationship()
    timetable_entry: Mapped[TimetableEntry | None] = relationship()
    attendances: Mapped[list[Attendance]] = relationship(back_populates='session', cascade='all, delete-orphan')
    spot_checks: Mapped[list[SpotCheck]] = relationship(back_populates='session', cascade='all, delete-orphan')

    def is_live(self, now=None):
        return bool(self.is_active and (now or utc_now()) <= self.expires_at)


class Attendance(Model):
    SOURCE_SCAN = 'scan'
    SOURCE_MANUAL = 'manual'

    __table_args__ = (
        one_of('source', (SOURCE_SCAN, SOURCE_MANUAL), 'ck_attendance_source'),
        Index('uq_attendance_student_session', 'student_id', 'session_id', unique=True),
        # One QR scan grant produces at most one attendance (NULLs allowed many times).
        Index('uq_attendance_scan_grant', 'scan_grant', unique=True),
        # The unique index above starts with student_id, so lookups by session need their own.
        Index('ix_attendance_session_id', 'session_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey('student.id', ondelete='CASCADE'))
    session_id: Mapped[int] = mapped_column(ForeignKey('class_session.id', ondelete='CASCADE'))
    timestamp: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    # 'scan' when the student scanned the QR, 'manual' when staff entered it.
    source: Mapped[str] = mapped_column(String(10), default=SOURCE_SCAN, server_default=SOURCE_SCAN)
    marked_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_attendance_marked_by_user'),
    )
    note: Mapped[str | None] = mapped_column(String(200))
    # Address the scan link was opened from. Cleared after SCAN_IP_RETENTION_DAYS; never set for manual entries.
    scan_ip: Mapped[str | None] = mapped_column(String(45))
    # Id of the scan grant this entry was marked with; never set for manual entries.
    scan_grant: Mapped[str | None] = mapped_column(String(32))
    # True when this scan registered the student's phone (their first scan, or the first after a device
    # reset). The device lock is a browser cookie, so many of these at once deserve a look.
    new_device: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())

    student: Mapped[Student] = relationship(back_populates='attendances')
    session: Mapped[ClassSession] = relationship(back_populates='attendances')
    marked_by: Mapped[User | None] = relationship(foreign_keys=[marked_by_user_id])

    @property
    def is_manual(self):
        return self.source == self.SOURCE_MANUAL


class ActivityLog(Model):
    __table_args__ = (
        Index('ix_activity_log_created_at', 'created_at'),
        Index('ix_activity_log_actor_user_id', 'actor_user_id'),
        Index('uq_activity_log_chain_seq', 'chain_seq', unique=True),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    actor_user_id: Mapped[int | None] = mapped_column(ForeignKey('user_account.id', ondelete='SET NULL'))
    actor_username: Mapped[str] = mapped_column(String(120))
    department_id: Mapped[int | None] = mapped_column(ForeignKey('department.id', ondelete='SET NULL'))
    action: Mapped[str] = mapped_column(String(80))
    target_type: Mapped[str | None] = mapped_column(String(40))
    target_id: Mapped[int | None] = mapped_column(Integer)
    # Text, not a short string: the reason for a correction comes last and must not be cut off.
    description: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    # Tamper evidence (services/audit.py): position in the chain and a keyed hash over this
    # entry and the previous one. Empty until the entry is sealed, right after its request.
    chain_seq: Mapped[int | None] = mapped_column(Integer)
    entry_hash: Mapped[str | None] = mapped_column(String(64))

    actor: Mapped[User | None] = relationship(foreign_keys=[actor_user_id])
    department: Mapped[Department | None] = relationship(foreign_keys=[department_id])


class AuditChain(Model):
    """The one row that records the end of the activity log's hash chain.

    Sealing locks this row first, so concurrent requests extend the chain one at a time.
    """

    id: Mapped[int] = mapped_column(primary_key=True)
    last_seq: Mapped[int] = mapped_column(Integer, default=0, server_default='0')
    last_hash: Mapped[str] = mapped_column(String(64), default='', server_default='')


class LeaveRequest(Model):
    """A student's request to be excused from classes on some days (medical, personal, college duty).

    Once approved, classes held on those days do not count for the student either way:
    they are left out of both classes held and classes attended.
    """

    PENDING = 'pending'
    APPROVED = 'approved'
    REJECTED = 'rejected'
    KINDS: ClassVar[dict[str, str]] = {'medical': 'Medical', 'personal': 'Personal', 'duty': 'College duty'}

    __table_args__ = (
        one_of('status', (PENDING, APPROVED, REJECTED), 'ck_leave_request_status'),
        CheckConstraint('end_date >= start_date', name='ck_leave_request_dates'),
        Index('ix_leave_request_student_status', 'student_id', 'status'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey('student.id', ondelete='CASCADE'))
    # Calendar days in the college's time zone, both included.
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    kind: Mapped[str] = mapped_column(String(20))
    reason: Mapped[str] = mapped_column(String(300))
    status: Mapped[str] = mapped_column(String(10), default=PENDING, server_default=PENDING)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    decided_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_leave_request_decided_by_user'),
    )
    decided_at: Mapped[datetime | None] = mapped_column(DateTime)
    decision_note: Mapped[str | None] = mapped_column(String(200))
    # The leave as stored (UTC) times, [starts_at, ends_at): fixed from the dates when it is approved,
    # in the college's time zone then, so a later time zone change does not move the classes it
    # excuses. NULL unless approved (services/leave.py).
    starts_at: Mapped[datetime | None] = mapped_column(DateTime)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime)

    student: Mapped[Student] = relationship(back_populates='leave_requests')
    decided_by: Mapped[User | None] = relationship(foreign_keys=[decided_by_user_id])

    @property
    def kind_label(self) -> str:
        return self.KINDS.get(self.kind) or str(self.kind).title()

    @property
    def days(self):
        return (self.end_date - self.start_date).days + 1


class SpotCheck(Model):
    """A teacher checking that a randomly chosen student marked present is really in the room."""

    PENDING = 'pending'
    PRESENT = 'present'
    ABSENT = 'absent'

    __table_args__ = (
        one_of('result', (PENDING, PRESENT, ABSENT), 'ck_spot_check_result'),
        Index('uq_spot_check_session_student', 'session_id', 'student_id', unique=True),
        Index('ix_spot_check_student_id', 'student_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    session_id: Mapped[int] = mapped_column(ForeignKey('class_session.id', ondelete='CASCADE'))
    student_id: Mapped[int] = mapped_column(ForeignKey('student.id', ondelete='CASCADE'))
    result: Mapped[str] = mapped_column(String(10), default=PENDING, server_default=PENDING)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    checked_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_spot_check_checked_by_user'),
    )
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime)

    session: Mapped[ClassSession] = relationship(back_populates='spot_checks')
    student: Mapped[Student] = relationship(back_populates='spot_checks')
    checked_by: Mapped[User | None] = relationship(foreign_keys=[checked_by_user_id])


class BellSchedule(Model):
    """The periods of a day ("Weekday", "Saturday half-day"). department_id NULL: the institution's;
    set: that department's own version, used before the institution's on the days it is assigned."""

    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(60))
    department_id: Mapped[int | None] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    department: Mapped[Department | None] = relationship()
    periods: Mapped[list[BellPeriod]] = relationship(
        order_by='BellPeriod.position', cascade='all, delete-orphan', passive_deletes=True, back_populates='schedule'
    )
    days: Mapped[list[BellScheduleDay]] = relationship(
        cascade='all, delete-orphan', passive_deletes=True, back_populates='schedule'
    )


class BellPeriod(Model):
    __table_args__ = (
        CheckConstraint('end_time > start_time', name='ck_bell_period_times'),
        Index('ix_bell_period_schedule_id', 'schedule_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    schedule_id: Mapped[int] = mapped_column(ForeignKey('bell_schedule.id', ondelete='CASCADE'))
    position: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(20))  # "1", "2", "Break"
    start_time: Mapped[time] = mapped_column(Time)  # local wall-clock time
    end_time: Mapped[time] = mapped_column(Time)
    is_break: Mapped[bool] = mapped_column(Boolean, default=False, server_default=sa.false())

    schedule: Mapped[BellSchedule] = relationship(back_populates='periods')


class BellScheduleDay(Model):
    """A weekday (0 = Monday ... 6 = Sunday) that uses the schedule. One per weekday within a scope (checked in code)."""

    __table_args__ = (
        CheckConstraint('weekday BETWEEN 0 AND 6', name='ck_bell_schedule_day_weekday'),
        Index('ix_bell_schedule_day_schedule_id', 'schedule_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    schedule_id: Mapped[int] = mapped_column(ForeignKey('bell_schedule.id', ondelete='CASCADE'))
    weekday: Mapped[int] = mapped_column(Integer)

    schedule: Mapped[BellSchedule] = relationship(back_populates='days')


class Holiday(Model):
    """Days without classes. department_id NULL: for everyone; set: that department only."""

    __table_args__ = (CheckConstraint('end_date >= start_date', name='ck_holiday_dates'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    start_date: Mapped[date] = mapped_column(Date)
    end_date: Mapped[date] = mapped_column(Date)
    title: Mapped[str] = mapped_column(String(100))
    department_id: Mapped[int | None] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)

    department: Mapped[Department | None] = relationship()


class Timetable(Model):
    """One version of one class's routine. A draft is edited freely; a published version never changes.

    Publishing a draft from date D ends the version before it on D - 1, so versions never overlap
    and every past week keeps the routine it really had.
    """

    DRAFT = 'draft'
    PUBLISHED = 'published'

    __table_args__ = (
        one_of('status', (DRAFT, PUBLISHED), 'ck_timetable_status'),
        Index('ix_timetable_semester_id', 'semester_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    department_id: Mapped[int] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    semester_id: Mapped[int] = mapped_column(ForeignKey('semester.id', ondelete='CASCADE'))
    status: Mapped[str] = mapped_column(String(10), default=DRAFT, server_default=DRAFT)
    effective_from: Mapped[date | None] = mapped_column(Date)  # set on publishing
    effective_to: Mapped[date | None] = mapped_column(Date)  # set when a newer version is published
    note: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_timetable_created_by_user'),
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime)
    published_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_timetable_published_by_user'),
    )

    department: Mapped[Department] = relationship()
    semester: Mapped[Semester] = relationship()
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_user_id])
    published_by: Mapped[User | None] = relationship(foreign_keys=[published_by_user_id])
    entries: Mapped[list[TimetableEntry]] = relationship(
        cascade='all, delete-orphan',
        passive_deletes=True,
        back_populates='timetable',
        order_by='[TimetableEntry.weekday, TimetableEntry.start_time]',
    )

    @property
    def is_draft(self):
        return self.status == self.DRAFT


class TimetableEntry(Model):
    """One class in the week: a weekday, local start and end times, a subject (or a title), a group, teachers, a room."""

    EVERY = 'every'
    ODD = 'odd'
    EVEN = 'even'

    __table_args__ = (
        CheckConstraint('weekday BETWEEN 0 AND 6', name='ck_timetable_entry_weekday'),
        CheckConstraint('end_time > start_time', name='ck_timetable_entry_times'),
        one_of('week_pattern', (EVERY, ODD, EVEN), 'ck_timetable_entry_week_pattern'),
        Index('ix_timetable_entry_timetable_id', 'timetable_id'),
        Index('ix_timetable_entry_subject_id', 'subject_id'),
        Index('ix_timetable_entry_group_id', 'group_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    timetable_id: Mapped[int] = mapped_column(ForeignKey('timetable.id', ondelete='CASCADE'))
    weekday: Mapped[int] = mapped_column(Integer)  # 0 = Monday ... 6 = Sunday
    start_time: Mapped[time] = mapped_column(Time)
    end_time: Mapped[time] = mapped_column(Time)
    # A subject, or a title for something that is not one ("Special Tutorial Class"). Neither: an
    # unassigned entry, left by copying another class's routine; a draft cannot be published with one.
    # The app refuses to delete a subject or group a routine uses, so these keys are NO ACTION.
    subject_id: Mapped[int | None] = mapped_column(ForeignKey('subject.id', name='fk_timetable_entry_subject'))
    title: Mapped[str | None] = mapped_column(String(100))
    group_id: Mapped[int | None] = mapped_column(ForeignKey('class_group.id', name='fk_timetable_entry_group'))
    room: Mapped[str | None] = mapped_column(String(40))
    week_pattern: Mapped[str] = mapped_column(String(5), default=EVERY, server_default=EVERY)
    valid_from: Mapped[date | None] = mapped_column(Date)  # optional limits within the version's dates
    valid_to: Mapped[date | None] = mapped_column(Date)
    note: Mapped[str | None] = mapped_column(String(200))

    timetable: Mapped[Timetable] = relationship(back_populates='entries')
    subject: Mapped[Subject | None] = relationship()
    group: Mapped[ClassGroup | None] = relationship()
    teachers: Mapped[list[Teacher]] = relationship(secondary='timetable_entry_teacher', order_by='Teacher.name')

    @property
    def is_unassigned(self):
        return self.subject_id is None and not self.title


class TimetableEntryTeacher(Model):
    __table_args__ = (
        Index('uq_timetable_entry_teacher', 'entry_id', 'teacher_id', unique=True),
        Index('ix_timetable_entry_teacher_teacher_id', 'teacher_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    entry_id: Mapped[int] = mapped_column(ForeignKey('timetable_entry.id', ondelete='CASCADE'))
    teacher_id: Mapped[int] = mapped_column(ForeignKey('teacher.id', ondelete='CASCADE'))


class RoutineChange(Model):
    """A change to the routine for one date only: a class cancelled, moved or taken by a substitute,
    or an extra class. The routine itself stays as published."""

    CANCEL = 'cancel'
    MOVE = 'move'
    SUBSTITUTE = 'substitute'
    EXTRA = 'extra'
    KINDS: ClassVar[dict[str, str]] = {
        CANCEL: 'Cancelled',
        MOVE: 'Moved',
        SUBSTITUTE: 'Substitute',
        EXTRA: 'Extra class',
    }

    __table_args__ = (
        one_of('kind', (CANCEL, MOVE, SUBSTITUTE, EXTRA), 'ck_routine_change_kind'),
        Index('ix_routine_change_entry_date', 'timetable_entry_id', 'date'),
        Index('ix_routine_change_semester_date', 'semester_id', 'date'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(12))
    # The routine class it changes, and that class's date in the routine (not set for an extra class).
    timetable_entry_id: Mapped[int | None] = mapped_column(ForeignKey('timetable_entry.id', ondelete='CASCADE'))
    date: Mapped[date] = mapped_column(Date)
    # Move: the new date and times. Extra class: its times (on `date`).
    new_date: Mapped[date | None] = mapped_column(Date)
    new_start_time: Mapped[time | None] = mapped_column(Time)
    new_end_time: Mapped[time | None] = mapped_column(Time)
    # Substitute: who takes the class. Extra class: who teaches it.
    substitute_teacher_id: Mapped[int | None] = mapped_column(ForeignKey('teacher.id', ondelete='SET NULL'))
    # The class: copied from the entry, or chosen for an extra class.
    department_id: Mapped[int] = mapped_column(ForeignKey('department.id', ondelete='CASCADE'))
    semester_id: Mapped[int] = mapped_column(ForeignKey('semester.id', ondelete='CASCADE'))
    subject_id: Mapped[int | None] = mapped_column(ForeignKey('subject.id', ondelete='CASCADE'))
    title: Mapped[str | None] = mapped_column(String(100))
    group_id: Mapped[int | None] = mapped_column(ForeignKey('class_group.id', ondelete='CASCADE'))
    room: Mapped[str | None] = mapped_column(String(40))
    reason: Mapped[str] = mapped_column(String(200))
    # The session that held an extra class (a routine class finds its session by entry and date).
    session_id: Mapped[int | None] = mapped_column(ForeignKey('class_session.id', ondelete='SET NULL'))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    created_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_routine_change_created_by_user'),
    )

    entry: Mapped[TimetableEntry | None] = relationship()
    substitute: Mapped[Teacher | None] = relationship()
    semester: Mapped[Semester] = relationship()
    subject: Mapped[Subject | None] = relationship()
    group: Mapped[ClassGroup | None] = relationship()
    session: Mapped[ClassSession | None] = relationship()
    created_by: Mapped[User | None] = relationship(foreign_keys=[created_by_user_id])

    @property
    def kind_label(self):
        return self.KINDS.get(self.kind, self.kind)


class InstitutionSetting(Model):
    """An institution-wide option the Principal changed in the app (services/settings.py).

    One row per changed option; no row means the server's default, from the environment or
    config.py. Key/value rather than one wide row, so new options need no migration.
    """

    key: Mapped[str] = mapped_column(String(80), primary_key=True)
    value: Mapped[str] = mapped_column(Text)  # JSON
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    updated_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_institution_setting_updated_by_user'),
    )

    updated_by: Mapped[User | None] = relationship(foreign_keys=[updated_by_user_id])


class Condonation(Model):
    """An HOD or the Principal allowing a student in the condonation band to sit the exams anyway."""

    __table_args__ = (Index('uq_condonation_student_semester', 'student_id', 'semester_id', unique=True),)
    id: Mapped[int] = mapped_column(primary_key=True)
    student_id: Mapped[int] = mapped_column(ForeignKey('student.id', ondelete='CASCADE'))
    semester_id: Mapped[int] = mapped_column(ForeignKey('semester.id', ondelete='CASCADE'))
    reason: Mapped[str] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    granted_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey('user_account.id', ondelete='SET NULL', name='fk_condonation_granted_by_user'),
    )

    student: Mapped[Student] = relationship(back_populates='condonations')
    granted_by: Mapped[User | None] = relationship(foreign_keys=[granted_by_user_id])


class Notification(Model):
    """Something a person should hear about without going to look: a change someone else made to
    their leave, attendance or exam eligibility (services/notifications.py). Shown under the bell."""

    __table_args__ = (Index('ix_notification_user_read', 'user_id', 'read_at'),)
    id: Mapped[int] = mapped_column(primary_key=True)
    # Goes with the account: deleting a login deletes its notices (the database cascades).
    user_id: Mapped[int] = mapped_column(ForeignKey('user_account.id', ondelete='CASCADE', name='fk_notification_user'))
    kind: Mapped[str] = mapped_column(String(30))
    message: Mapped[str] = mapped_column(String(300))
    # Where to see more (a path in the app), if anywhere.
    link: Mapped[str | None] = mapped_column(String(200))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    read_at: Mapped[datetime | None] = mapped_column(DateTime)


class Passkey(Model):
    """A passkey (WebAuthn credential) on a student's phone, which confirms their attendance
    (services/passkeys.py, PASSKEYS=1). The private key never leaves the phone; this is the public half."""

    __table_args__ = (
        UniqueConstraint('credential_id', name='uq_passkey_credential_id'),
        Index('ix_passkey_student', 'student_id'),
    )
    id: Mapped[int] = mapped_column(primary_key=True)
    # Goes with the student: deleting one deletes their passkeys (the database cascades).
    student_id: Mapped[int] = mapped_column(ForeignKey('student.id', ondelete='CASCADE', name='fk_passkey_student'))
    # As the browser sends it (base64url). At most 1,023 bytes, so 1,364 characters.
    credential_id: Mapped[str] = mapped_column(String(1400))
    # COSE-encoded public key, as verify_registration_response returns it.
    public_key: Mapped[bytes] = mapped_column(LargeBinary)
    # The authenticator's signature counter: a cloned key shows up as a counter that goes back.
    sign_count: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utc_now)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime)

    student: Mapped[Student] = relationship(back_populates='passkeys')
