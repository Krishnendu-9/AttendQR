# Role-Based Access Control

The system supports four roles:

| Role | Access |
| --- | --- |
| Principal | Full system access |
| HOD | Own department only |
| Teacher | Own department students, assigned subjects only, own QR sessions, and attendance reports |
| Student | Own attendance dashboard |

## Principal

- Manages all academic data.
- Creates Principal, HOD, and Teacher accounts from the Accounts page, including teacher profile setup.
- Corrects teacher profiles (name, short name, email, department) and deletes them on the Teachers page. Deleting a profile deletes its teacher login too; one with assigned subjects or sessions cannot be deleted.
- Keeps one active HOD per department.
- Can activate, deactivate, reset, or delete non-student accounts from the Accounts page.
- Creates or bulk-imports student profiles from the Students page; student login accounts are auto-created.
- Deletes students; one with attendance only with a reason, and none of a locked semester.
- Marks students as having left the college (with a reason), and restores them.
- Views all reports, exports and analytics.
- Approves or rejects leave requests from any department, and can reopen a decision made by mistake (with a reason).
- Sees the integrity report and exam eligibility for every class, and condones students in the condonation band.
- Locks and unlocks semesters (unlocking needs a reason).
- Manages the groups of every class (lab batches, electives): creates, renames, deletes, splits by roll number and sets members.
- Manages the institution's bell schedules and holidays, and every class's routine: drafts, publishes, and changes for one date (cancel, move, substitute, extra class).
- Changes the institution's settings on the **Settings** page: its name, the attendance target, the exam eligibility and condonation percentages, the time zone, the working days, the first day of the week, whether teachers may change their own classes, and the words the app uses (including the role names). Only the Principal sees the page; every change is in the activity log.
- Resets two-step sign-in for HOD and Teacher accounts (lost phone). Resetting another Principal's password or two-step sign-in asks for the Principal's own password first.
- Must use two-step sign-in (by default).

## HOD

- Manages teachers, students, subjects, and semesters for the assigned department.
- Creates Teacher accounts for the assigned department from the Accounts page, including teacher profile setup.
- Corrects and deletes the department's teacher profiles on the Teachers page, but cannot move them to another department. The email of a profile that belongs to an HOD account, and deleting one, are left to the Principal.
- Can activate, deactivate, reset, or delete Teacher accounts in the assigned department.
- Creates or bulk-imports student profiles from the Students page; student login accounts are auto-created.
- Can reset student passwords and device locks in the assigned department.
- Deletes the department's students; one with attendance only with a reason, and none of a locked semester.
- Marks the department's students as having left the college (with a reason), and restores them.
- Can correct attendance on any session in the assigned department and view the department shortage list.
- Can delete a session that has attendance in the assigned department, with a reason (this erases its records).
- Approves or rejects leave requests from the department's students (a rejection needs a note), and can reopen a decision made by mistake (with a reason).
- Views analytics, the integrity report and exam eligibility for the department's classes, and condones students in the condonation band.
- Locks the department's semesters; cannot unlock them.
- Runs spot checks in any of the department's sessions, and resets two-step sign-in for the department's teachers.
- Must use two-step sign-in (by default).
- Cannot create Principal or HOD accounts.
- Cannot access other departments.
- Manages the groups (lab batches, electives) of the department's classes; every change is logged.
- Builds and publishes the routines of the department's classes, manages its own bell schedules and holidays, and makes changes for one date (cancel, move, substitute, extra class).
- Sets each subject's colour in the routine.
- An HOD who also teaches (a teacher profile linked through **Teacher name** on the HOD's account) also gets Today's classes and My routine for the subjects they teach, and is recorded as the teacher of the sessions they start. Their rights stay department-wide; the profile adds no other right.

## Teacher

- Generates QR sessions only for assigned subjects.
- Can manually mark students present in, or remove entries from, their own sessions (with a reason).
- Can delete their own sessions only while nobody has marked attendance in them; after that, deactivate instead or ask the HOD.
- Sees the shortage list and analytics for their own sessions.
- Runs spot checks in their own sessions.
- May turn on two-step sign-in (optional by default).
- Cannot decide leave requests; classes during approved leave show as `L` in their reports.
- Views attendance only for own sessions.
- Creates or bulk-imports student profiles only for classes where they teach a subject.
- Can reset student passwords and device locks only for students in classes where they teach a subject (either reset hands over the account).
- Cannot manage users or academic master data.
- Sees the groups of the classes they teach (read only), and can start a session for one group.
- Has the same rights for subjects they co-teach as for their own: starts their sessions, opens and corrects any session of them, and sees them in reports.
- Sees the routines of classes they teach and their own week (My routine), starts sessions from Today's classes, and can cancel or move their own classes for one date, until the class ends, when the setting allows it.

## Student

- Views only personal attendance.
- Sees subject-wise percentage, overall percentage, and classes needed for the 80% target.
- Logs in with the student email and the temporary password given by staff, and must set a private password at first login.
- Marks attendance only from their own registered phone; each phone can be registered to one student.
- Applies for leave and can withdraw a request until it is decided; sees the decision and any note.
- Gets notifications of changes staff made to their attendance, leave or exam eligibility, and sees only their own.
- Sees their own routine (only their groups) and today's classes, with cancellations and moves.

## Account Verification

Sensitive staff accounts are created by Principal or scoped HOD users from the Accounts page. Student accounts are created automatically from student profiles or bulk student imports.

HOD and Teacher usernames must use an email domain listed in `ALLOWED_STAFF_DOMAINS`, for example `@college.example`. There is no default: until it is set, no staff accounts can be created. Public domains such as `@gmail.com` belong there only for testing.

Teacher login usernames must match the linked teacher profile email.

Student login usernames are the student email. The initial password is a random temporary password, shown once to the staff member who added or imported the student (bulk imports show a one-time list to download or print).

Newly created or reset accounts must change their password before they can use the app. Passwords need at least 8 characters with letters and numbers, must not contain the user's email name or roll number, and must not be a common password.

## Additional Governance

- Subject access for teachers is now based on subject assignment, not department-wide access.
- The Accounts page keeps an activity log for sensitive account actions.
- Staff sign-ins, failed sign-in attempts on real accounts, and the pauses they trigger are recorded in the activity log. Each user sees failed attempts and pauses on their own account under Recent Security Activity.
- Student password reset sets a new random temporary password, shown once to the staff member. Teachers can reset only students in classes where they teach a subject.
- Repeated failed logins pause that account from that address for 10 minutes; other addresses, and browsers that have signed in to the account before, are unaffected. Resetting the password clears it.
- Changing or resetting a password, or deactivating an account, signs out all of its existing sessions.
- Accounts with an unknown role get no access. A teacher account without a teacher profile, or an HOD without a department, gets no department or session access.
- Logging out signs out every session of that account.
- Department, semester, subject, and teacher deletes are blocked when linked records would make the action unsafe.

Bulk student import is available from the Students page. Principal uploads include department information; HOD imports are automatically limited to their assigned department, and Teacher imports to the classes where they teach a subject.
