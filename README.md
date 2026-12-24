# AttendQR

[![CI](https://github.com/Krishnendu-9/AttendQR/actions/workflows/ci.yml/badge.svg)](https://github.com/Krishnendu-9/AttendQR/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

College attendance by QR code, built so that marking attendance for an absent friend is hard. The teacher's screen shows a code that changes every 10 seconds. A student scans it with their own phone, on the campus network, and confirms with their own account. Departments, roles, leave, reports, shortage lists and analytics are built around it, and every record can be audited: random spot checks in class, an integrity report that flags proxy patterns, and a tamper-evident activity log.

Flask · SQLAlchemy · PostgreSQL or SQLite · server-rendered pages with htmx and Alpine.js · Docker · 700 tests (93% coverage) in CI on two databases, plus browser tests

![A class session: the HOD, who also teaches, starts today's RDBMS class from the routine, the QR code changes, a student signs in and confirms on their phone, the name appears on the teacher's screen, a forwarded code has expired, and a spot check removes a student who was not in the room](docs/media/attendance-flow.gif)

## Start here (a 15-minute review)

1. **What it defends against:** [What stops proxy attendance](#what-stops-proxy-attendance) below, then the [threat model](docs/THREAT_MODEL.md), which also lists what it does not stop.
2. **The attendance path in code:** [`blueprints/attendance/scan.py`](attendqr/blueprints/attendance/scan.py) from `scan()` to `mark_attendance()`, with the token, scan grant and device lock in [`services/qr.py`](attendqr/services/qr.py) and passkeys in [`services/passkeys.py`](attendqr/services/passkeys.py).
3. **The rule every percentage uses:** [`services/counting.py`](attendqr/services/counting.py).
4. **Tests that check the claims:** two phones confirming at the same moment ([`test_scan_races.py`](tests/test_scan_races.py), on SQLite and PostgreSQL), generated classes where the dashboard, the report and the shortage list must agree ([`test_properties.py`](tests/test_properties.py)), and passkeys against copied cookies and replayed signatures ([`test_passkeys.py`](tests/test_passkeys.py)).
5. **What it can handle:** [Measured performance](#measured-performance), including what did not help.

```mermaid
flowchart LR
    subgraph Clients
        TS[Teacher's screen<br>QR every 10 s]
        PH[Student's phone<br>device cookie, passkey]
        ST[Staff browsers]
    end
    subgraph App[Flask app: waitress, or gunicorn workers]
        BP[Blueprints<br>routes, access checks]
        SV[Services<br>QR, counting, reports, leave,<br>spot checks, integrity, routine]
        GD[On every write<br>semester lock, hash-chained log]
    end
    DB[(PostgreSQL<br>or SQLite)]
    TS --> BP
    PH --> BP
    ST --> BP
    BP --> SV --> DB
    SV -.-> GD -.-> DB
```

Pages are rendered on the server with htmx and Alpine.js; there is no separate frontend. Blueprints check who is asking and call services, which hold every rule; SQLAlchemy events refuse changes to a locked semester and chain every activity log entry to the one before.

## Try it in two minutes

```powershell
python -m venv venv
.\venv\Scripts\python.exe -m pip install -r requirements.lock
$env:DATABASE_URL = "sqlite:///demo.db"          # a separate database: instance/demo.db
.\venv\Scripts\flask.exe --app wsgi seed-demo    # a sample college with 6 weeks of attendance
.\venv\Scripts\python.exe run.py                 # http://localhost:5000
```

The Principal and HOD must set up two-step sign-in the first time: scan the QR code shown with any authenticator app (Google, Microsoft, Zoho...). To skip that in a quick demo, run `$env:TOTP_REQUIRED_ROLES = "none"` before `run.py`.

Every demo account uses the password `AttendQR@demo1`:

| Role | Sign in as | Try |
| --- | --- | --- |
| Principal | `principal@example.com` | Everything: all departments, accounts, reports |
| HOD | `manas.ghosh@college.example` | The MCA department: integrity report, exam eligibility, analytics, approving leave. Also teaches RDBMS, so this account has Today's classes and its own routine |
| Teacher | `ananya.mukherjee@college.example` | Start a QR session and scan it from a phone on the same Wi-Fi |
| Student | `mca2024003@college.example` | Chocolate, the demo student: their own attendance, applying for leave |

`seed-demo` refuses to touch a database that already has records. Docker, PostgreSQL, production settings and backups are in [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md).

## What stops proxy attendance

```mermaid
sequenceDiagram
    autonumber
    participant T as Teacher's screen
    participant P as Student's phone
    participant S as AttendQR
    T->>S: Every 10 s: a new QR (signed token, valid 30 s)
    P->>S: Open the scan link
    S->>S: On the campus network? Token signed and fresh? Session live?
    S-->>P: A one-time scan grant, tied to this phone's device cookie
    P->>S: Sign in, then confirm
    S->>S: Same phone? Still on campus? Right class? Phone registered to this student?
    S->>S: Store once (unique per student and session, and per scan grant)
    S-->>T: The list updates live
```

| Trick | Why it fails |
| --- | --- |
| Photograph the QR and send it to a friend | The code is replaced every 10 s and expires 30 s after it is shown. At home, the friend is not on the campus network the server accepts scans from. |
| Copy the scan cookie to another browser | The scan grant is bound to the phone that scanned, the network is checked again, and each grant can mark attendance only once. |
| Mark two students from one phone | Each phone is registered to one student, and each student to one phone. |
| Copy the phone's cookies to another phone | With passkeys on (HTTPS deployments), every confirmation is signed by a key that never leaves the student's phone, unlocked with its fingerprint or screen lock. Required passkeys (`PASSKEYS_REQUIRED=1`) mean nobody keeps the copyable cookie by never registering one. |
| Get a friend to scan for you in time | **Spot checks**: the teacher looks for 3 students picked at random from those marked present. Anyone not in the room loses the attendance, and the **integrity report** flags them, along with pairs who keep scanning seconds apart from one address. |
| Let a teacher fix it quietly | Manual entries need a reason, show as `P*` in every report and export, and are in the activity log. |
| Change records afterwards | Every change made in the app is in the activity log, which is hash-chained, so `flask verify-audit` finds any edited or deleted log entry. A **locked** semester cannot be changed through the app at all. The attendance rows themselves are not chained: someone with direct database access could change them, as the threat model says. |

Each rule has tests. What is *not* covered, such as registering a friend's phone before they do, is listed in the [threat model](docs/THREAT_MODEL.md) with the reason.

## Features

- **Four roles, scoped by department.** Principal, HOD, Teacher and Student. Every query and page is limited to what the role may see ([docs/RBAC.md](docs/RBAC.md)). An HOD who also teaches gets a teacher profile, Today's classes and their own routine, and keeps the department-wide rights.
- **QR sessions.** Rotating codes, a live attendance list, manual corrections with reasons, and special classes (workshops) that are shown but not counted.
- **Subjects as they are taught.** Co-teachers who share a subject's sessions, a subject for one group (an elective), and subjects that never count (a non-credit course).
- **Class routine.** Built in the app: bell schedules, holidays, lab batches side by side, odd and even weeks, clash checks for teachers, rooms and groups, versions with dates, and a printable sheet. Each subject has its own colour in the routine, picked automatically and changeable by the HOD. Teachers start sessions from Today's classes; classes can be cancelled, moved or given to a substitute for one date; a report compares planned with held. A class nobody recorded never counts against a student.
- **Groups.** Lab batches and electives within a class. A batch's session counts only for its members, so the other batch is never marked absent; membership keeps its history.
- **Notifications.** A student hears about every change someone else made to their records: marked present by hand, an entry removed (with the reason), a failed spot check, leave decided, a condonation. A quiet correction is never quiet to the person it affects.
- **Leave.** Students apply; the HOD or Principal approves or rejects with a note, and can reopen a decision made by mistake. Classes during approved leave count neither way.
- **Reports.** A per-session list, a student-by-session matrix, Excel and PDF exports, and a shortage list showing the classes each student needs to reach the target (80% by default).
- **Analytics.** The weekly class rate against the target, each subject's rate, and the students slipping in the last two weeks. Server-rendered SVG charts with tooltips and a table view.
- **Integrity.** Spot checks during class, and a report that explains each flag: failed spot checks, buddy pairs, repeated new phones, frequent manual entries.
- **Exam eligibility.** Eligible, needs condonation or detained against configurable limits (75% and 65% by default), condonation with a reason, and an Excel export.
- **Final records.** A semester's attendance can be locked after exams, and a guard on every write the app makes refuses any change to a locked semester's records. The activity log is tamper-evident.
- **Students who change classes.** A student moved out, or marked as having left the college, stays in their old class's reports for the sessions they were part of, and a student added or moved in late is not marked absent for the classes held before they joined. One counting rule serves the dashboard, every report and the shortage list.
- **Settings in the app.** The Principal sets the institution's name, the attendance target, the eligibility percentages, the time zone, the working days, the first day of the week, and the words the app uses ("Course", "Batch", "Director"). The server's values are the defaults, and security settings never move to the page.
- **Passkeys.** On an HTTPS deployment, a student's first scan registers a passkey on their phone, and every later confirmation is signed with it, unlocked with the phone's fingerprint or screen lock. Students stay signed in on that phone, so there is no password before each class. A college can require passkeys; otherwise the integrity report lists students who never registered one.
- **Accounts.** Two-step sign-in with any authenticator app (required for Principal and HOD), random one-time passwords, forced password changes, brute-force throttling per address and account (failures from elsewhere never lock an account out of a browser that has signed in to it before), and every session signed out on a password change.

![The HOD's pages: the dashboard, analytics, the integrity report, exam eligibility, the shortage list and leave requests](docs/media/reports-tour.gif)

![The class routine: a row per day with the times across the top, in subject colours, with rooms, teachers and two lab batches sharing a slot; a class cancelled for one date with its reason; a substitute taking another class; and planned against held](docs/media/routine-tour.gif)

## Measured performance

`scripts/load_test.py` runs the real server and sends a whole class through the flow at once, each simulated phone with its own cookies: open the scan link, sign in with real scrypt password hashes, open the confirmation page, confirm. With `--returning` the students are already signed in on their registered phone, as on any day after their first class: since students stay signed in there for 14 idle days (`STUDENT_SESSION_DAYS`), that is the usual case, and the sign-in steps drop out. The server and the phones share one machine, so the phones' work competes with the server's. Each scenario was run twice with different arrival times on 19 December 2026; the tables give the range of the two runs, per student, for the whole flow.

**Windows 11 PC, 12 logical CPUs, SQLite, one process (waitress, 8 threads):**

| Students arriving within 10 s | Signing in: median | 95th percentile | Already signed in: median | 95th percentile |
| --- | --- | --- | --- | --- |
| 120 (a class) | 0.22 - 1.18 s | 0.27 - 1.71 s | 0.04 - 0.07 s | 0.08 - 0.27 s |
| 240 (several classes at once) | 0.52 - 4.51 s | 1.68 - 5.14 s | 0.09 - 0.20 s | 0.18 - 0.60 s |

**Linux (the Docker image) with 4 CPUs, PostgreSQL 16, 240 students within 10 s:**

| Server | Signing in: median | 95th percentile | Already signed in: median | 95th percentile |
| --- | --- | --- | --- | --- |
| One process (waitress, 8 threads) | 0.85 - 4.17 s | 1.68 - 6.08 s | 0.08 - 0.11 s | 0.27 - 0.56 s |
| 4 worker processes (`WEB_WORKERS=4`, gunicorn) | 2.28 - 7.34 s | 4.11 - 10.95 s | 0.05 s | 0.09 - 0.12 s |

**What this shows:**

- **Correctness holds under load.** All 24 runs recorded every attendance exactly once.
- **The sign-in is the peak's cost.** Its scrypt password check is deliberately slow, and a burst of them queues: with 240 students signing in at once, some wait several seconds. Students who are already signed in skip it, and 240 of them within 10 seconds get a median under a quarter of a second. Keeping students signed in on their own phone did more than any server change.
- **More processes did not help here.** On 4 CPUs that also run the database and 240 simulated phones, 4 workers made sign-in bursts slower: more password checks ran at once on the same cores. Workers help only with cores to spare, so on a real server, measure before adding them (`scripts/load_test.py --workers`).
- **Sign-in bursts vary a lot from run to run** (up to 8 times between the two runs), with how closely the arrivals bunch up. That is why each figure is a range.

## Engineering

- **Tests.** pytest, with each test on its own copy of a database built once by the real migrations. CI runs them on Python 3.11 to 3.14 and on PostgreSQL, and runs browser tests (Playwright) of the QR class flow with an axe-core accessibility check in both themes. It also runs a migration-versus-model check on both databases, pyright, ruff lint (including bandit's security rules) and formatting, a coverage floor, `pip-audit` on the pinned, hash-checked dependencies, and a Docker smoke test that walks the attendance flow against the built image.
- **Migrations.** Alembic, with tests that upgrade and downgrade with data in place.
- **Time.** Stored in UTC and shown in the college's time zone (set on the Settings page, starting from `TIMEZONE`).
- **Security.** Two-step sign-in (TOTP, each code usable once, secrets encrypted at rest), CSRF on every form, a CSP with no inline scripts or styles, signed QR tokens, network allowlisting that fails closed, an HMAC-chained activity log, secret key rotation that keeps the log verifiable, and a 30-day retention for scan IP addresses. See the [threat model](docs/THREAT_MODEL.md).
- **Operations.** Request ids in every log line, optional JSON logs, an access log without IPs or tokens, Prometheus metrics behind a token, a health check, safe online backups, and a non-root Docker image.

```text
attendqr/
  blueprints/     routes: auth, attendance (QR), reports and analytics, leave, students, academics, accounts,
                  groups, routine, settings, api
  services/       QR tokens, the counting rule, reports, analytics, leave, spot checks, integrity, eligibility,
                  audit chain, two-step sign-in, semester locks, enrollment history, groups, the class routine
                  and its one-date changes, settings, imports, backups, passkeys, demo data and the
                  public demo mode
  access.py       roles and department scope        security.py   CSRF, CSP, passwords, throttling
  models.py       SQLAlchemy models                  observability.py   request ids, logs, metrics
migrations/       Alembic migrations                 templates/, static/   pages, Tailwind CSS, vendored JS
tests/            pytest suite                       scripts/      load test, Docker smoke test, CSS build
```

More: [docs/PROJECT_STRUCTURE.md](docs/PROJECT_STRUCTURE.md).

## Documentation

| Document | For |
| --- | --- |
| [docs/DEPLOYMENT.md](docs/DEPLOYMENT.md) | Installing, configuring, Docker, PostgreSQL, network settings, backups, logs and metrics |
| [docs/GUIDE.md](docs/GUIDE.md) | How the app behaves: accounts and two-step sign-in, the QR flow, corrections, spot checks, leave, locks, eligibility, reports |
| [docs/THREAT_MODEL.md](docs/THREAT_MODEL.md) | Attacks, defences and the gaps that remain |
| [docs/RBAC.md](docs/RBAC.md) | What each role can do |
| [SECURITY.md](SECURITY.md) | Reporting vulnerabilities, dependency auditing |

## Running the tests

```powershell
.\venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\venv\Scripts\python.exe -m pytest
.\venv\Scripts\python.exe -m ruff check .
.\venv\Scripts\pyright.exe
$env:TEST_DATABASE_URL = "postgresql+psycopg://postgres:test@localhost:5432/attendqr_test"   # optional: the suite on PostgreSQL
.\venv\Scripts\python.exe -m playwright install chromium     # once, for the browser tests
.\venv\Scripts\python.exe -m pytest -m browser tests/browser  # the QR flow and accessibility in Chromium
```

## Known limits and next steps

- **Whoever registers a phone first owns it.** Passkeys (`PASSKEYS=1`) make a student's phone impossible to copy and ask for its fingerprint or screen lock at every confirmation, but they cannot tell who made the first registration, and a student can share a passkey or an unlocked phone on purpose. Spot checks answer those, not more cryptography. Passkeys are off by default because browsers allow them only over HTTPS, so a campus server on plain `http://<LAN-IP>` binds phones with the copyable cookie alone.
- **Spot checks go by name, and a classmate's laptop on campus can relay a friend's scan from home.** The teacher has to look at the student, and neither trick is stopped by the app; the [threat model](docs/THREAT_MODEL.md) says what catches them.
- **The newest end of the audit chain** can be cut off together with its head record by someone with database access. Every backup holds the head of its moment, and `flask verify-audit --head <backup>` shows such a cut, so keep backups where the server cannot change them.
- **One process by default.** See *Measured performance* for when to add workers on PostgreSQL.

## License

[MIT](LICENSE)
