"""Run AttendQR.

Normal use serves the app on the LAN with waitress, a production WSGI server.
Set FLASK_DEBUG=1 for development; the debugger is then bound to this machine
only, because Werkzeug's debugger console can run arbitrary code.

WEB_WORKERS=N (N > 1) serves it with N gunicorn worker processes instead (Linux and
macOS, PostgreSQL only): the database is migrated once here, then gunicorn takes over
this process, and its workers start with AUTO_MIGRATE=0 so they never migrate at once.
"""

import os
import shutil
import sys

from attendqr import create_app
from attendqr.services.network import describe_scan_networks, parse_scan_networks

LOOPBACK_HOSTS = {'127.0.0.1', 'localhost', '::1'}


def worker_count():
    value = os.environ.get('WEB_WORKERS', '1').strip() or '1'
    if not value.isdigit() or int(value) < 1:
        raise SystemExit(f"WEB_WORKERS must be a whole number of at least 1 (got {value!r}).")
    return int(value)


def serve_with_workers(app, host, port, workers, threads):
    """Replace this process with gunicorn running `workers` processes of `threads` threads each."""
    if app.config['SQLALCHEMY_DATABASE_URI'].startswith('sqlite'):
        raise SystemExit(
            "WEB_WORKERS needs PostgreSQL: SQLite allows one writer at a time, so extra processes only "
            "queue on its lock. Set DATABASE_URL, or leave WEB_WORKERS at 1."
        )
    gunicorn = shutil.which('gunicorn')
    if gunicorn is None:
        raise SystemExit("WEB_WORKERS needs gunicorn, which runs on Linux and macOS (it is in the Docker image).")
    os.environ['AUTO_MIGRATE'] = '0'  # migrated above, by create_app()
    print(f"AttendQR is serving on http://{host}:{port} with {workers} workers x {threads} threads")
    sys.stdout.flush()
    os.execv(  # noqa: S606 - gunicorn found on PATH, arguments from settings
        gunicorn,
        [
            gunicorn,
            '--workers',
            str(workers),
            '--threads',
            str(threads),
            '--bind',
            f'{host}:{port}',
            # gunicorn's own access log stays off (its default): the app's (ACCESS_LOG) leaves out tokens and addresses.
            'wsgi:app',
        ],
    )


def main():
    app = create_app()
    port = int(os.environ.get('FLASK_RUN_PORT', '5000'))
    debug = os.environ.get('FLASK_DEBUG', '0').lower() in ('1', 'true', 'yes')
    print(f"QR scans accepted from: {describe_scan_networks(parse_scan_networks(app.config['SCAN_ALLOWED_NETWORKS']))}")

    if debug:
        host = os.environ.get('FLASK_RUN_HOST', '127.0.0.1')
        if host not in LOOPBACK_HOSTS:
            print(
                f"Refusing to expose the debugger on {host}; using 127.0.0.1. Run without FLASK_DEBUG to serve the LAN."
            )
            host = '127.0.0.1'
        app.run(host=host, port=port, debug=True)
        return

    # Phones on the LAN must reach the server, so listen on every interface by default.
    host = os.environ.get('FLASK_RUN_HOST', '0.0.0.0')  # noqa: S104
    threads = int(os.environ.get('WAITRESS_THREADS', '8'))
    workers = worker_count()
    if workers > 1:
        serve_with_workers(app, host, port, workers, threads)
        return

    from waitress import serve

    print(f"AttendQR is serving on http://{host}:{port} (press Ctrl+C to stop)")
    serve(app, host=host, port=port, threads=threads)


if __name__ == '__main__':
    main()
