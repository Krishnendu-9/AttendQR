from flask import Blueprint, abort, current_app, flash, redirect, render_template, request, url_for
from flask_login import current_user, login_required
from werkzeug.security import check_password_hash

from ..access import (
    can_edit_account,
    can_manage_account,
    can_reset_staff_account,
    department_filter,
    is_principal,
    ordered_departments_query,
    role_required,
    visible_activity_logs_query,
)
from ..display import build_account_profile, role_label, subject_display_name
from ..extensions import db
from ..models import STAFF_ROLES, ActivityLog, User
from ..security import (
    client_ip,
    is_login_locked,
    locked_usernames,
    register_login_failure,
)
from ..services import two_factor
from ..services.accounts import (
    AccountError,
    AccountForbidden,
    AccountForm,
    create_account,
    delete_account,
    reset_account_password,
    reset_account_two_step,
    set_account_active,
    update_account,
)
from ..utils import normalize_email
from .auth import LOCKED_LOGIN_MESSAGE

bp = Blueprint('accounts', __name__)


def allowed_roles():
    keys = STAFF_ROLES if is_principal() else ('teacher',)
    return {key: role_label(key) for key in keys}


def _create_account(roles):
    """Add the account the form describes and return the message to show. Raises AccountError."""
    try:
        account, assigned_subject = create_account(AccountForm.from_form(request.form), roles)
    except AccountForbidden:
        abort(403)
    db.session.commit()
    message = f"{role_label(account.role)} account '{account.username}' added successfully."
    if assigned_subject:
        message += f" Subject assigned: {subject_display_name(assigned_subject)}."
    return message + " The user must change the password at first login."


@bp.route('/accounts', methods=['GET', 'POST'])
@login_required
@role_required('principal', 'hod')
def index():
    roles = allowed_roles()
    if request.method == 'POST':
        try:
            flash(_create_account(roles), 'success')
        except AccountError as exc:
            db.session.rollback()
            flash(str(exc), 'danger')
        return redirect(url_for('accounts.index'))

    accounts = User.query.filter(User.role != 'student')
    if not is_principal():
        accounts = accounts.filter(department_filter(User.department_id))
    accounts = accounts.order_by(User.role, User.is_active.desc(), User.username).all()

    return render_template(
        'accounts.html',
        users=accounts,
        locked=locked_usernames([a.username for a in accounts]),
        departments=ordered_departments_query().all(),
        roles=roles,
        recent_logs=visible_activity_logs_query().order_by(ActivityLog.created_at.desc()).limit(12).all(),
    )


@bp.route('/accounts/<int:id>/edit', methods=['POST'])
@login_required
@role_required('principal', 'hod')
def edit(id):
    account = db.get_or_404(User, id)
    if not can_edit_account(account):
        abort(403)

    try:
        update_account(account, AccountForm.from_form(request.form))
    except AccountForbidden:
        abort(403)
    except AccountError as exc:
        db.session.rollback()
        flash(f"Unable to update account: {exc}", "danger")
        return redirect(url_for('accounts.index'))
    db.session.commit()
    flash(f"{role_label(account.role)} account '{account.username}' updated successfully.", "success")
    return redirect(url_for('accounts.index'))


@bp.route('/accounts/<int:id>/delete', methods=['POST'])
@login_required
@role_required('principal', 'hod')
def delete(id):
    account = db.get_or_404(User, id)
    if not can_manage_account(account):
        abort(403)

    try:
        delete_account(account)
    except AccountError as exc:
        flash(str(exc), 'warning')
        return redirect(url_for('accounts.index'))
    db.session.commit()
    return redirect(url_for('accounts.index'))


@bp.route('/accounts/<int:id>/toggle-active', methods=['POST'])
@login_required
@role_required('principal', 'hod')
def toggle_status(id):
    account = db.get_or_404(User, id)
    if not can_manage_account(account):
        abort(403)

    activate = not account.is_active
    try:
        set_account_active(account, activate)
    except AccountError as exc:
        flash(str(exc), 'warning')
        return redirect(url_for('accounts.index'))
    db.session.commit()
    flash(
        f"{role_label(account.role)} account '{account.username}' is now {'active' if activate else 'inactive'}.",
        'success',
    )
    return redirect(url_for('accounts.index'))


def _own_password_error(account):
    """Why a reset of a Principal's sign-in may not go ahead, or None.

    Resetting another Principal's password or two-step sign-in hands over an account with
    every right, so the Principal doing it confirms with their own password: a session left
    open on a shared machine, or a copied cookie, is not enough. Wrong passwords count like
    failed logins.
    """
    if account.role != 'principal':
        return None
    throttle_name, ip = normalize_email(current_user.username), client_ip()
    if is_login_locked(throttle_name, ip):
        return LOCKED_LOGIN_MESSAGE
    if not check_password_hash(current_user.password, request.form.get('current_password', '')):
        register_login_failure(throttle_name, ip)
        return f"Enter your own password to reset another {role_label('principal')}'s sign-in."
    return None


@bp.route('/accounts/<int:id>/reset-password', methods=['POST'])
@login_required
@role_required('principal', 'hod')
def reset_password(id):
    account = db.get_or_404(User, id)
    if not can_reset_staff_account(account):
        abort(403)
    error = _own_password_error(account)
    if error:
        flash(error, 'danger')
        return redirect(url_for('accounts.index'))

    temporary_password = reset_account_password(account)
    db.session.commit()
    current_app.logger.info("Password reset for account %s", account.id)
    # Shown in this response only: a flashed message would carry the password in the session
    # cookie, which is signed but not encrypted.
    return render_template(
        'import_result.html',
        heading='Password reset',
        intro=f"The password for {account.username} was reset, and every device they used is signed out.",
        parent=('Accounts', url_for('accounts.index')),
        done_url=url_for('accounts.index'),
        download_name='staff_login.csv',
        credentials=[
            {
                'roll_no': '',
                'name': build_account_profile(account)['display_name'],
                'email': account.username,
                'password': temporary_password,
            }
        ],
    )


@bp.route('/accounts/<int:id>/reset-two-step', methods=['POST'])
@login_required
@role_required('principal', 'hod')
def reset_two_step(id):
    """For a lost phone: turn two-step sign-in off, so they set it up again at next sign-in."""
    account = db.get_or_404(User, id)
    if not can_reset_staff_account(account):
        abort(403)
    if not two_factor.is_enabled(account):
        flash(f"{account.username} does not use two-step sign-in.", 'warning')
        return redirect(url_for('accounts.index'))
    error = _own_password_error(account)
    if error:
        flash(error, 'danger')
        return redirect(url_for('accounts.index'))
    reset_account_two_step(account)
    db.session.commit()
    flash(
        f"Two-step sign-in reset for {account.username}. They are signed out everywhere"
        + (" and must set it up again at next sign-in." if two_factor.is_required(account) else "."),
        'success',
    )
    return redirect(url_for('accounts.index'))
