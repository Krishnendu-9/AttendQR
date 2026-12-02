"""AttendQR: QR-based attendance management."""
import mimetypes
import os
import re
import secrets
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import click
from flask import Flask, current_app, flash, jsonify, redirect, render_template, request, url_for
from flask_login import current_user, logout_user
from werkzeug.exceptions import BadRequest
from werkzeug.middleware.proxy_fix import ProxyFix

from .access import (
    avatar_initials,
    can_edit_account,
    can_manage_account,
    can_reset_staff_account,
    can_reset_student_access,
    department_scope_label,
    is_hidden_special_subject,
    role_label,
    session_display_name,
    staff_email_html_pattern,
    subject_display_name,
    teacher_short_name,
    user_role,
)
from .config import Config
from .extensions import db, login_manager, migrate
from .models import User
from .security import (
    apply_security_headers,
    configure_secret_key,
    csp_nonce,
    get_csrf_token,
    session_idle_expired,
    validate_csrf_request,
    wants_json_response,
)
from .services import notifications, two_factor
from .services.network import describe_scan_networks, parse_scan_networks
from .services.retention import purge_expired_scan_ips, register_scan_ip_purge
from .services.settings import get_setting, institution_name, term, terms
from .utils import compact_number, format_12h, full_number, to_local, utc_now

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Endpoints a user who must change their password may still reach. The scan link
# only stores a scan grant and redirects to /attend (which is blocked), so a QR
# opened before the password change is not lost: its 30-second token would
# otherwise expire while the student picks a new password.
PASSWORD_CHANGE_ALLOWED = {'auth.account', 'auth.logout', 'static', 'attendance.scan'}
# Endpoints staff who must set up two-step sign-in may still reach.
TWO_STEP_SETUP_ALLOWED = {'auth.two_step_setup', 'auth.account', 'auth.logout', 'static'}

# An entry of ALLOWED_STAFF_DOMAINS, after config.py adds the leading "@".
STAFF_DOMAIN_PATTERN = re.compile(r'^@(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}$')
PUBLIC_EMAIL_DOMAINS = frozenset({
    '@gmail.com', '@googlemail.com', '@outlook.com', '@hotmail.com', '@live.com',
    '@yahoo.com', '@yahoo.co.in', '@icloud.com', '@rediffmail.com', '@proton.me', '@protonmail.com',
})

# Stand-in id used to render API URL templates for JavaScript.
URL_ID_PLACEHOLDER = 987654321

# Windows' registry often lacks these, so the vendored fonts would be served as octet-stream.
mimetypes.add_type('font/woff2', '.woff2')
mimetypes.add_type('font/woff', '.woff')


def create_app(overrides=None):
    app = Flask(
        __name__,
        template_folder=os.path.join(PROJECT_ROOT, 'templates'),
        static_folder=os.path.join(PROJECT_ROOT, 'static'),
        instance_path=os.path.join(PROJECT_ROOT, 'instance'),
    )
    app.config.from_object(Config)
    if overrides:
        app.config.update(overrides)
    os.makedirs(app.instance_path, exist_ok=True)

    configure_secret_key(app)
    _check_settings(app)
    _check_scan_networks(app)
    proxies = app.config['TRUSTED_PROXY_COUNT']
    if proxies:
        app.wsgi_app = ProxyFix(app.wsgi_app, x_for=proxies, x_proto=proxies, x_host=proxies)

    db.init_app(app)
    migrate.init_app(app, db, directory=os.path.join(PROJECT_ROOT, 'migrations'), render_as_batch=True)
    login_manager.init_app(app)
    login_manager.login_view = 'auth.login'
    login_manager.login_message = None

    from .blueprints import ALL_BLUEPRINTS
    for blueprint in ALL_BLUEPRINTS:
        app.register_blueprint(blueprint)

    from . import observability
    from .services import audit, locks
    observability.init_app(app)
    audit.init_app(app)
    locks.init_app(app)
    _register_request_hooks(app)
    _register_error_pages(app)
    register_scan_ip_purge(app)
    _register_template_helpers(app)
    _register_cli(app)

    if app.config['AUTO_MIGRATE']:
        from .schema import prepare_database
        with app.app_context():
            prepare_database()

    return app


def _check_settings(app):
    """Refuse to start with timing settings that would break scanning.

    TIMEZONE and the eligibility percentages are only starting values for the Settings
    page (services/settings.py), which checks what the Principal saves; they are checked here too.
    """
    cfg = app.config
    max_age, refresh, grant = cfg['QR_TOKEN_MAX_AGE'], cfg['QR_REFRESH_SECONDS'], cfg['SCAN_GRANT_SECONDS']
    problems = []
    if max_age < 5:
        problems.append(f"QR_TOKEN_MAX_AGE must be at least 5 seconds (got {max_age}).")
    if refresh < 1:
        problems.append(f"QR_REFRESH_SECONDS must be at least 1 second (got {refresh}).")
    elif refresh >= max_age:
        # Otherwise the code on screen stops working before it is replaced.
        problems.append(
            f"QR_REFRESH_SECONDS ({refresh}) must be less than QR_TOKEN_MAX_AGE ({max_age}), "
            "so the code on screen is replaced before it expires."
        )
    if grant < 30:
        problems.append(f"SCAN_GRANT_SECONDS must be at least 30 seconds, time to log in after scanning (got {grant}).")
    try:
        ZoneInfo(cfg['TIMEZONE'])
    except (ZoneInfoNotFoundError, ValueError):
        problems.append(f"TIMEZONE {cfg['TIMEZONE']!r} is not a known time zone; use a name such as Asia/Kolkata.")
    if not 0 < cfg['CONDONATION_PERCENT'] <= cfg['ELIGIBILITY_PERCENT'] <= 100:
        problems.append(f"Need 0 < CONDONATION_PERCENT ({cfg['CONDONATION_PERCENT']}) <= ELIGIBILITY_PERCENT "
                        f"({cfg['ELIGIBILITY_PERCENT']}) <= 100.")
    idle = cfg['SESSION_IDLE_MINUTES']
    if idle and idle < 5:
        problems.append(f"SESSION_IDLE_MINUTES must be 0 (never sign out) or at least 5 (got {idle}).")
    if cfg['TRUSTED_PROXY_COUNT'] < 0:
        problems.append(f"TRUSTED_PROXY_COUNT cannot be negative (got {cfg['TRUSTED_PROXY_COUNT']}).")
    for domain in cfg['ALLOWED_STAFF_DOMAINS']:
        if not STAFF_DOMAIN_PATTERN.fullmatch(domain):
            problems.append(f"ALLOWED_STAFF_DOMAINS has an invalid entry {domain!r}; use the form @college.edu.")
    if problems:
        raise ValueError(' '.join(problems))

    domains = cfg['ALLOWED_STAFF_DOMAINS']
    if not domains:
        app.logger.warning(
            "ALLOWED_STAFF_DOMAINS is not set, so no HOD or Teacher accounts can be created. "
            "Set it to the institution's email domain, e.g. ALLOWED_STAFF_DOMAINS=@your-college.edu"
        )
    public = sorted(set(domains) & PUBLIC_EMAIL_DOMAINS)
    if public:
        app.logger.warning(
            "ALLOWED_STAFF_DOMAINS includes public email domains (%s): anyone can get such an address. "
            "Remove them outside testing.", ', '.join(public),
        )


def _check_scan_networks(app):
    """Refuse to start with a malformed SCAN_ALLOWED_NETWORKS, and log what it allows."""
    networks = parse_scan_networks(app.config['SCAN_ALLOWED_NETWORKS'])
    if networks is None:
        app.logger.warning(
            "QR scans are accepted from any address (SCAN_ALLOWED_NETWORKS=any). "
            "A forwarded QR works from anywhere until it expires."
        )
    else:
        app.logger.info("QR scans are accepted from: %s", describe_scan_networks(networks))


@login_manager.user_loader
def load_user(user_id):
    user_id, _, token = (user_id or '').partition(':')
    if not user_id.isdigit() or not token:
        return None
    user = db.session.get(User, int(user_id))
    if user is None or not user.session_token or not secrets.compare_digest(user.session_token, token):
        return None
    return user


def _register_request_hooks(app):
    @app.before_request
    def guard_request():
        csrf_error = validate_csrf_request()
        if csrf_error:
            return csrf_error

        if not current_user.is_authenticated:
            return None

        # Static files are not activity, and refreshing the session on them would only add cookies.
        if request.endpoint != 'static' and session_idle_expired():
            logout_user()
            message = 'You were signed out after a period of inactivity. Please log in again.'
            if wants_json_response():
                return jsonify({'success': False, 'message': message}), 401
            flash(message, "warning")
            next_url = request.full_path.rstrip('?') if request.method == 'GET' else None
            return redirect(url_for('auth.login', next=next_url))

        if not current_user.is_active:
            logout_user()
            flash("That account is inactive. Please contact the Principal or HOD.", "warning")
            return redirect(url_for('auth.login'))

        if current_user.must_change_password and request.endpoint not in PASSWORD_CHANGE_ALLOWED:
            if wants_json_response():
                return jsonify({'success': False, 'message': 'Change your password before continuing.'}), 403
            next_url = request.full_path.rstrip('?') if request.method == 'GET' else None
            flash("Please set a new private password before continuing.", "warning")
            return redirect(url_for('auth.account', next=next_url))

        if (
            two_factor.is_required(current_user)
            and not two_factor.is_enabled(current_user)
            and request.endpoint not in TWO_STEP_SETUP_ALLOWED
        ):
            if wants_json_response():
                return jsonify({'success': False, 'message': 'Set up two-step sign-in before continuing.'}), 403
            flash("Your role needs two-step sign-in. Set it up with an authenticator app to continue.", "warning")
            return redirect(url_for('auth.two_step_setup'))
        return None

    app.after_request(apply_security_headers)


# (title, message, icon) shown for each error status.
ERROR_PAGES = {
    400: ('Request Not Accepted', 'The request could not be processed. Go back, refresh the page, and try again.',
          'circle-alert'),
    403: ('Access Denied', 'Your account does not have access to this page or action.', 'lock'),
    404: ('Page Not Found', 'This page or record does not exist. It may have been deleted.', 'search-x'),
    405: ('Not Allowed', 'This page cannot be used that way. Go back and use the buttons on the page.',
          'circle-x'),
    413: ('File Too Large', 'The upload is larger than the {limit} MB limit. Split the file and try again.',
          'file-text'),
    500: ('Something Went Wrong', 'An unexpected error occurred and has been logged. Please try again.',
          'triangle-alert'),
}


def _register_error_pages(app):
    def render_error(code, description=None):
        title, message, icon = ERROR_PAGES[code]
        message = message.format(limit=(app.config.get('MAX_CONTENT_LENGTH') or 0) // (1024 * 1024))
        if description:
            message = description
        if wants_json_response() or request.accept_mimetypes.best == 'application/json':
            return jsonify({'success': False, 'message': message}), code
        return render_template('error.html', code=code, title=title, message=message, error_icon=icon), code

    def http_error(error):
        # Only our own abort(400, description=...) texts (such as the CSRF message) are shown;
        # Werkzeug's default descriptions are technical.
        custom = error.description if error.code == 400 and error.description != BadRequest.description else None
        return render_error(error.code, custom)

    for code in (400, 403, 404, 405, 413):
        app.register_error_handler(code, http_error)

    @app.errorhandler(500)
    def server_error(error):
        # The request's transaction may be half done; never let the next query reuse it.
        db.session.rollback()
        return render_error(500)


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
    try:
        version = int(os.path.getmtime(os.path.join(current_app.static_folder, filename)))
    except OSError:
        return url_for('static', filename=filename)
    return url_for('static', filename=filename, v=version)


def _register_template_helpers(app):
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
            'csp_nonce': csp_nonce,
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
        }


def _register_cli(app):
    @app.cli.command('init-db')
    def init_db_command():
        """Create or upgrade the database (also bridges databases created before migrations)."""
        from .schema import prepare_database
        prepare_database()
        click.echo("Database is up to date.")

    @app.cli.command('backup-db')
    @click.option('--output', '-o', type=click.Path(dir_okay=False), default=None,
                  help='File to write. Default: instance/backups/attendance-<date>-<time>.db')
    @click.option('--keep', type=click.IntRange(min=0), default=0,
                  help='After backing up, keep only this many backups in the default folder (0 keeps all).')
    def backup_db_command(output, keep):
        """Copy the SQLite database safely while the app is running."""
        from .services.audit import HeadError, backup_head, format_head
        from .services.backup import BackupError, backup_database, prune_backups
        try:
            path = backup_database(output)
        except BackupError as exc:
            raise click.ClickException(str(exc)) from None
        click.echo(f"Backed up the database to {path}")
        try:
            seq, head_hash = backup_head(path)
        except HeadError as exc:
            click.echo(str(exc), err=True)
        else:
            # Someone with database access can cut off the newest log entries together with the head;
            # this backup (or the value below, kept elsewhere) shows it later.
            click.echo(f"Activity log head in this backup: {format_head(seq, head_hash)}")
            click.echo(f"Check the live log against it later with: flask verify-audit --head \"{path}\"")
        for removed in prune_backups(keep):
            click.echo(f"Removed old backup {removed}")

    @app.cli.command('seed-demo')
    @click.option('--reset', is_flag=True, help='Delete ALL existing data first (asks for confirmation).')
    @click.option('--yes', is_flag=True, help='With --reset, do not ask for confirmation.')
    @click.option('--password', default=None, help='Password for every demo account (default: AttendQR@demo1).')
    @click.option('--weeks', type=click.IntRange(1, 26), default=6, show_default=True,
                  help='Weeks of past classes to create.')
    @click.option('--seed', type=int, default=2026, show_default=True,
                  help='Random seed; the same seed gives the same attendance pattern.')
    def seed_demo_command(reset, yes, password, weeks, seed):
        """Load a sample college with weeks of attendance history, for demonstrations."""
        from .services.demo import DEFAULT_DEMO_PASSWORD, DemoSeedError, seed_demo
        if reset and not yes:
            click.confirm(
                f"This deletes every record in {db.engine.url.render_as_string(hide_password=True)}. Continue?",
                abort=True,
            )
        try:
            summary = seed_demo(password or DEFAULT_DEMO_PASSWORD, weeks=weeks, seed=seed, reset=reset)
        except DemoSeedError as exc:
            raise click.ClickException(str(exc)) from None
        click.echo("Loaded demo data: " + ", ".join(f"{n} {label}" for label, n in summary.counts.items()) + ".")
        click.echo(f"\nEvery account below uses the password: {summary.password}\n")
        width = max(len(username) for _, username, _ in summary.logins)
        for role, username, hint in summary.logins:
            click.echo(f"  {role:<10} {username:<{width}}  {hint}")

    @app.cli.command('verify-audit')
    @click.option('--seal', is_flag=True, help='Seal entries written outside a request first (e.g. by scripts).')
    @click.option('--head', 'recorded', metavar='SEQ:HASH|BACKUP',
                  help='Also compare with a head recorded earlier: SEQ:HASH as printed, or a SQLite backup file.')
    def verify_audit_command(seal, recorded):
        """Check the activity log's hash chain; exits with status 1 if it was tampered with."""
        from .services.audit import HeadError, format_head, read_head, seal_pending, verify_chain
        try:
            recorded_head = read_head(recorded) if recorded else None
        except HeadError as exc:
            raise click.ClickException(str(exc)) from None
        if seal:
            click.echo(f"Sealed {seal_pending()} pending entr(ies).")
        check = verify_chain(recorded_head=recorded_head)
        click.echo(f"Checked {check.entries} sealed entries; {check.unsealed} not sealed yet.")
        click.echo(f"Head: entry {check.head_seq}, hash {check.head_hash or '-'}")
        if recorded_head:
            click.echo(f"Compared with the head recorded earlier: entry {recorded_head[0]}.")
        if check.ok:
            click.echo("The activity log is intact. To detect truncation later, keep this head with your backups: "
                       f"{format_head(check.head_seq, check.head_hash)}")
            return
        for problem in check.problems:
            click.echo(f"  {problem}", err=True)
        raise SystemExit(1)

    @app.cli.command('rotate-secret-key')
    @click.option('--reencrypt-only', is_flag=True,
                  help='Only re-encrypt two-step secrets under the current key (after rotating a SECRET_KEY '
                       'set in the environment by hand).')
    @click.option('--yes', is_flag=True, help='Do not ask for confirmation.')
    def rotate_secret_key_command(reencrypt_only, yes):
        """Replace the secret key; the old one is kept only to read older records."""
        from .services.key_rotation import RotationError, reencrypt_two_step_secrets, rotate_secret_key
        if reencrypt_only:
            done, unreadable = reencrypt_two_step_secrets()
        else:
            if not yes:
                click.confirm(
                    "Stop the app first: until it restarts it keeps the old key and cannot read two-step secrets "
                    "re-encrypted now. Everyone is signed out. Continue?", abort=True,
                )
            try:
                done, unreadable = rotate_secret_key()
            except RotationError as exc:
                raise click.ClickException(str(exc)) from None
            click.echo("The secret key was replaced; the old one is kept in old_secret_keys beside it. "
                       "Back up both files, then start the app.")
        click.echo(f"Re-encrypted {done} two-step secret(s) under the current key.")
        if unreadable:
            click.echo(f"{unreadable} could not be read with any known key; reset those accounts' two-step sign-in.",
                       err=True)

    @app.cli.command('purge-scan-ips')
    def purge_scan_ips_command():
        """Clear scan IP addresses older than SCAN_IP_RETENTION_DAYS (the app also does this hourly)."""
        cleared = purge_expired_scan_ips()
        click.echo(f"Cleared {cleared} scan IP address(es).")
