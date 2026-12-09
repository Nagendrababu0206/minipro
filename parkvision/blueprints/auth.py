"""Account registration, sign-in and sign-out."""
import math
import uuid

from flask import Blueprint, current_app, flash, redirect, render_template, request, session, url_for
from werkzeug.security import check_password_hash, generate_password_hash

from ..security import safe_next_url
from ..storage import DuplicateUserError
from ..util import now

bp = Blueprint('auth', __name__)

USERNAME_LENGTH = (3, 40)
MIN_PASSWORD_LENGTH = 10
# Checked when the account does not exist, so a wrong user and a wrong password take equally long.
_DUMMY_HASH = generate_password_hash('parkvision-dummy-password')


def _store():
    return current_app.extensions['pv_store']


@bp.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        username = request.form.get('username', '').strip()
        email = request.form.get('email', '').strip().lower()
        password = request.form.get('password', '')
        username_ok = USERNAME_LENGTH[0] <= len(username) <= USERNAME_LENGTH[1]
        admin = current_app.config['ADMIN_USERNAME']
        if admin and username.casefold() == admin.casefold():
            # Otherwise whoever registers first would become administrator. The account is made by the operator.
            flash('That username is reserved. The administrator account is created with: flask --app wsgi create-user', 'error')
        elif not username_ok or '@' in username or '@' not in email or len(password) < MIN_PASSWORD_LENGTH:
            flash('Use a username (3–40 characters, no @), valid email, and password of at least 10 characters.', 'error')
        else:
            try:
                _store().add_user({'id': uuid.uuid4().hex, 'username': username, 'email': email,
                                   'password_hash': generate_password_hash(password), 'created_at': now()})
            except DuplicateUserError:  # also covers two people registering the same name at once
                flash('That username or email is already registered.', 'error')
            else:
                flash('Account created. Sign in to continue.', 'success')
                return redirect(url_for('auth.login'))
    return render_template('auth.html', register=True)


@bp.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        accounts = current_app.extensions['pv_account_throttle']
        addresses = current_app.extensions['pv_address_throttle']
        identity = request.form.get('identity', '').strip()
        address = request.remote_addr or ''
        account_key, address_key = (address, identity.casefold()), address
        # Check the throttle *before* the password so a locked-out client learns nothing about guesses.
        wait = max(accounts.retry_after(account_key), addresses.retry_after(address_key))
        if wait:
            flash(f'Too many failed sign-in attempts. Try again in about {math.ceil(wait / 60)} minute(s).', 'error')
            response = current_app.make_response((render_template('auth.html', register=False), 429))
            response.headers['Retry-After'] = str(wait)
            return response
        lookups = (_store().user_by_email, _store().user_by_name) if '@' in identity else (_store().user_by_name, _store().user_by_email)
        user = lookups[0](identity) or lookups[1](identity)
        password_ok = check_password_hash(user['password_hash'] if user else _DUMMY_HASH, request.form.get('password', ''))
        if not user or not password_ok:
            accounts.record_failure(account_key)
            addresses.record_failure(address_key)
            flash('Sign-in failed. Check your details and try again.', 'error')
        else:
            accounts.reset(account_key)
            session.clear()
            session.permanent = True
            session['user_id'] = user['id']
            session['username'] = user['username']
            return redirect(safe_next_url(request.args.get('next'), url_for('web.dashboard')))
    return render_template('auth.html', register=False)


@bp.post('/logout')
def logout():
    session.clear()
    return redirect(url_for('auth.login'))
