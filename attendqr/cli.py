"""AttendQR's command-line tools, run as `flask --app wsgi <command>`."""

import click

from .extensions import db
from .services.retention import purge_expired_scan_ips


def register_cli(app):
    """Add AttendQR's `flask` commands: init-db, backup-db, seed-demo, verify-audit, rotate-secret-key, purge-scan-ips."""

    @app.cli.command('init-db')
    def init_db_command():
        """Create or upgrade the database, and create the first Principal if there are no accounts."""
        from .schema import prepare_database

        prepare_database()
        click.echo("Database is up to date.")

    @app.cli.command('backup-db')
    @click.option(
        '--output',
        '-o',
        type=click.Path(dir_okay=False),
        default=None,
        help='File to write. Default: instance/backups/attendance-<date>-<time>.db',
    )
    @click.option(
        '--keep',
        type=click.IntRange(min=0),
        default=0,
        help='After backing up, keep only this many backups in the default folder (0 keeps all).',
    )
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
    @click.option(
        '--weeks', type=click.IntRange(1, 26), default=6, show_default=True, help='Weeks of past classes to create.'
    )
    @click.option(
        '--seed',
        type=int,
        default=2026,
        show_default=True,
        help='Random seed; the same seed gives the same attendance pattern.',
    )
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
    @click.option(
        '--head',
        'recorded',
        metavar='SEQ:HASH|BACKUP',
        help='Also compare with a head recorded earlier: SEQ:HASH as printed, or a SQLite backup file.',
    )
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
            click.echo(
                "The activity log is intact. To detect truncation later, keep this head with your backups: "
                f"{format_head(check.head_seq, check.head_hash)}"
            )
            return
        for problem in check.problems:
            click.echo(f"  {problem}", err=True)
        raise SystemExit(1)

    @app.cli.command('rotate-secret-key')
    @click.option(
        '--reencrypt-only',
        is_flag=True,
        help='Only re-encrypt two-step secrets under the current key (after rotating a SECRET_KEY '
        'set in the environment by hand).',
    )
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
                    "re-encrypted now. Everyone is signed out. Continue?",
                    abort=True,
                )
            try:
                done, unreadable = rotate_secret_key()
            except RotationError as exc:
                raise click.ClickException(str(exc)) from None
            click.echo(
                "The secret key was replaced; the old one is kept in old_secret_keys beside it. "
                "Back up both files, then start the app."
            )
        click.echo(f"Re-encrypted {done} two-step secret(s) under the current key.")
        if unreadable:
            click.echo(
                f"{unreadable} could not be read with any known key; reset those accounts' two-step sign-in.", err=True
            )

    @app.cli.command('purge-scan-ips')
    def purge_scan_ips_command():
        """Clear scan IP addresses older than SCAN_IP_RETENTION_DAYS (the app also does this hourly)."""
        cleared = purge_expired_scan_ips()
        click.echo(f"Cleared {cleared} scan IP address(es).")
