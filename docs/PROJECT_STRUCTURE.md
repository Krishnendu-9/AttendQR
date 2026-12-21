# Project Structure

AttendQR is a Flask application built with an application factory and blueprints.

```text
AttendQR/
  attendqr/
    __init__.py         create_app(): config checks, extensions, blueprints, request guards, error pages
    cli.py              The `flask` commands: init-db, backup-db, seed-demo, verify-audit, rotate-secret-key, purge-scan-ips
    templating.py       Jinja filters, globals and the values every template can use
    config.py           Config class read from environment variables / .env
    extensions.py       db (on a typed DeclarativeBase), login_manager, migrate; SQLite foreign keys, WAL mode and busy timeout
    models.py           SQLAlchemy models, typed (Mapped[...] columns, relationships declared on both sides)
    access.py           Roles, department scope, visible_*_query() helpers, who may manage which account
    display.py          How roles, departments, subjects, sessions and teachers are named on screen; initials
    emails.py           Valid email addresses and the staff domains (ALLOWED_STAFF_DOMAINS)
    security.py         Secret key, CSRF, safe redirects, password policy, temporary passwords, CSP/security headers,
                        idle sign-out, login throttling
    schema.py           prepare_database(): migrations and the first Principal
    observability.py    Request ids, JSON logs, the access log, Prometheus metrics (/metrics)
    utils.py            Time (stored UTC, shown in the institution's time zone), normalisation, natural sorting, date parsing
    services/
      network.py        SCAN_ALLOWED_NETWORKS parsing and the scan address check
      qr.py             Rotating QR tokens, scan URLs, scan grants, device binding
      counting.py       The one rule for how a session counts for a student (joined late, moved, group, leave)
      reports.py        Attendance summaries, report filters, Excel/PDF export
      analytics.py      Weekly trend, per-subject rates and students at risk, from the report matrix
      leave.py          Approved-leave windows used by every percentage, and leave request validation
      demo.py           Sample college for demonstrations (`flask seed-demo`)
      demo_mode.py      A public demo (DEMO_MODE): the banner, one-click sign-ins, and the guard that keeps
                        visitors from changing sign-in details or locking each other out
      spot_checks.py    Random in-class checks of students marked present
      integrity.py      The integrity report: failed checks, buddy pairs, new phones, manual entries
      eligibility.py    Exam eligibility and condonation
      audit.py          The activity log: log_activity(), sealing the hash chain, `flask verify-audit` and recorded heads
      key_rotation.py   `flask rotate-secret-key`: a new SECRET_KEY, the old one kept to read older records
      locks.py          Locked semesters: the checks routes make, and the guard on every database flush that
                        refuses any change to a locked semester's records
      sessions.py       Starting a QR session (from the Generate form or the routine) and who is absent from one
      two_factor.py     Two-step sign-in (TOTP) and recovery codes
      passkeys.py       Passkeys (WebAuthn, PASSKEYS=1): registering one on a student's phone, and confirming
                        attendance by signing the scan grant's id with it
      accounts.py       Staff accounts: adding, editing, deleting, activating, resetting passwords and two-step
      corrections.py    Staff corrections to attendance (mark present, remove, delete a session), each with a reason
      roster.py         Student login accounts and bulk import
      spreadsheet.py    Reading an uploaded .xlsx safely (defusedxml), for the student and routine imports
      enrollment.py     Class membership over time: late joiners, moved students in their old class's reports,
                        students who left the college (and coming back)
      groups.py         Groups within a class (lab batches): membership history, splitting by roll number, who a group's session counts for
      routine.py        The class routine: bell schedules, holidays, versions, entries, clash checks, the week grid
      occurrences.py    Dated classes from the routine (with one-date changes) and the sessions that hold them
      changes.py        Changes for one date: cancel, move, substitute, extra class; who may make them
      planned.py        Planned against held: totals per subject and teacher, and the export
      routine_import.py Filling a draft routine from a spreadsheet, one row per class
      retention.py      Clearing scan IP addresses after SCAN_IP_RETENTION_DAYS, and old notifications
      notifications.py  Notices to students about changes others made to their records (the bell)
      backup.py         Consistent SQLite backups (`flask backup-db`)
      settings.py       Institution settings: the registry, the server defaults, saving and resetting
      subject_colors.py Subject colours in the routine: the palette, automatic colours by the order subjects were added
    blueprints/
      auth.py           /login, /logout, /account
      main.py           Dashboards; /healthz for container health checks
      academics.py      Departments, semesters, subjects, teachers
      groups.py         A class's groups and their members (/semesters/<id>/groups)
      routine/          The class routine, one blueprint in four modules: schedules.py (Calendar: bell schedules,
                        holidays), drafts.py (class routines, the editor, publishing, printing, import),
                        views.py (My routine, a class's week), changes.py (starting a class, one-date changes,
                        extra classes); common.py holds who may see or edit what
      students.py       Student records, import, password and device resets, leaving the college
      attendance/       QR attendance, one blueprint: sessions.py (/sessions, corrections, spot checks) and
                        scan.py (the student's /scan, /attend, /attend/mark)
      reports.py        Reports, detailed view, exports, analytics, integrity, exam eligibility
      leave.py          Leave requests: students apply, the HOD or Principal decides (/leave)
      accounts.py       Staff account management (/accounts)
      settings.py       The Principal's Settings page (/settings)
      api.py            JSON endpoints used by the pages (/api/...)
  migrations/           Alembic environment and versions (Flask-Migrate), 0001_baseline to 0033_passkey
  templates/            Jinja2 templates (see "Frontend" below)
    layouts/            app.html (sidebar, header, content) and auth.html (sign in, errors)
    components/         Shared macros (ui.html, forms.html), navigation (nav.html), shell parts, Lucide icons
    students/           Student view, add/edit form and not-found pages
    dev/components.html Component gallery at /dev/components (debug mode only)
  assets/tailwind.css   Design tokens (Campus Blue, light and dark) and component styles; source of static/css/app.css
  static/
    css/app.css         Built stylesheet (committed; rebuild with scripts/tailwind.py)
    js/theme.js         Applies the Light / Dark / System theme before the page paints
    js/ui.js            Alpine components and shared behaviour (menus, dialogs, toasts, palette, list filters,
                        data-print, data-loads-semesters)
    js/app.js           Shared page helpers (dropdown loading, password meter)
    js/charts.js        Hover and keyboard tooltips for the analytics charts
    js/pages/           One script per page that needs its own behaviour (generate-qr.js, accounts.js, ...)
    vendor/             Alpine.js (CSP build), htmx and the Inter font, served locally
    favicon.svg, favicon.ico, apple-touch-icon.png   The logo as browser and home-screen icons
  tests/                pytest suite (conftest.py builds a fresh migrated database per test; TEST_DATABASE_URL
                        runs it on PostgreSQL)
    browser/            Playwright tests in Chromium against a live server: the QR class flow and an
                        axe-core accessibility check (`pytest -m browser tests/browser`)
  run.py                Local/LAN server (waitress; debug server on localhost with FLASK_DEBUG=1; gunicorn
                        workers with WEB_WORKERS, after migrating once)
  wsgi.py               WSGI entry point; also used by the `flask` CLI
  Dockerfile            Production image: lock-file dependencies, non-root, waitress via run.py
  compose.yaml          Runs the image with a data volume; requires APP_BASE_URL
  deploy/               HTTPS with Caddy over compose.yaml (compose.https.yaml, Caddyfile) and the public
                        demo's settings (demo.env.example)
  scripts/docker_smoke.py  End-to-end QR attendance check that CI runs against the image
  scripts/lock_hashes.py  Adds the published files' hashes to each pin in requirements.lock (--check in CI)
  scripts/load_test.py  A whole class through the attendance flow against the real server, with latency percentiles
  docs/                 DEPLOYMENT.md, GUIDE.md, THREAT_MODEL.md, RBAC.md, media/ (the README GIFs)
  scripts/tailwind.py   Builds static/css/app.css with the pinned Tailwind standalone CLI (no Node.js);
                        `--check` only compares it with a fresh build (CI)
  scripts/lucide_icons.py  Copies the Lucide icons the templates use into templates/components/icons/
                        (attendqr-mark.svg, the logo, is drawn by hand and not written by it)
```

## Frontend

The interface is server-rendered Jinja templates. There is no separate frontend project and no Node.js.

- **Styling:** Tailwind CSS v4 utilities over the design tokens in `assets/tailwind.css`. Templates use
  tokens only (`bg-card`, `text-muted-foreground`, `text-label-lg`, `shadow-card`); Tailwind's default
  colours, font sizes and shadows are switched off. Green, amber and red are for attendance status and
  errors only, never for buttons or links.
- **Rebuilding the CSS:** after changing classes in templates or `static/js`, or `assets/tailwind.css`, run
  `python scripts/tailwind.py` (or `--watch` while working). The first run downloads the pinned Tailwind
  binary into `tools/` (ignored by git) and checks its SHA-256. Commit the rebuilt `static/css/app.css`;
  CI fails if it does not match a fresh build.
- **Contrast:** text meets 4.5:1 in both themes, and the browser tests check it with axe-core. Grey text
  on a muted or tinted surface uses `text-muted-strong`; blue text (links) uses `text-link`, because the
  button blue (`primary`) is too dark for text in the dark theme.
- **Behaviour:** Alpine.js, the CSP build, because the Content Security Policy forbids `eval`. Components are
  registered in `static/js/ui.js` with `Alpine.data()` and templates name them (`x-data="dropdown"`).
  Inside component methods use `this.$root`, not `this.$el` (that is the element that called the method).
  htmx swaps the list on list pages (search, filters, paging) and keeps the state in the URL.
- **No inline styles or scripts:** the policy is `script-src 'self'` and `style-src 'self'`, so it blocks
  `style="..."`, inline `<script>` blocks and `on...=` handlers; `tests/test_auth.py` checks every template.
  A page's own behaviour goes in `static/js/pages/<page>.js`, loaded from `{% block scripts %}` with `defer`;
  values it needs from the server go in `data-` attributes or a `<script type="application/json">` block.
- **Pages:** extend `layouts/app.html`, set `page_title` and `breadcrumbs` at the top, and build the page from
  the macros in `components/ui.html` and `components/forms.html`. Navigation (sidebar and Ctrl L palette) is
  defined once in `components/nav.html`. Attendance status badges come only from `attendance_badge()`.
- **Lists:** Students pages on the server (htmx swaps the list). Smaller lists (departments, semesters,
  subjects, teachers, accounts) load in full and filter instantly with `clientFilter` (ui.js); add and edit
  open a dialog via `record_opener()` / `record_dialog()` in `components/ui.html`. Students use full pages
  for view, add and edit.
- **Every page** uses `layouts/app.html`, or `layouts/auth.html` for sign in, errors and the student scan page.

## Runtime Data

`instance/` holds runtime data and is ignored by git:

- `attendance.db`: the SQLite database (default `DATABASE_URL`)
- `attendance.db-wal`, `attendance.db-shm`: SQLite's write-ahead log, present while the app runs. Back up with `flask backup-db`, not by copying files.
- `secret_key`: generated on first start when `SECRET_KEY` is not set. Keep it private and back it up: deleting it signs everyone out, and the activity log's hash chain and the encrypted two-step secrets depend on it.
- `old_secret_keys`: the keys `flask rotate-secret-key` replaced, oldest first, kept only to read what they wrote. Back it up with `secret_key`.
- `initial_principal_password`: the first Principal's one-time password; deleted once it has been replaced.
- `backups/`: written by `flask backup-db`.

QR images are generated in memory and are never written to disk.

## Environment Files

- `.env.example`: committed template documenting every setting
- `.env`: local values; ignored by git

## Dependencies

- `requirements.txt`: direct dependencies with compatible version ranges
- `requirements.lock`: every package pinned with its hashes, for reproducible, checked installs and CI
- `requirements-dev.txt`: test and lint tools
- `pyproject.toml`: project metadata and pytest settings; reads its dependencies from `requirements.txt`
