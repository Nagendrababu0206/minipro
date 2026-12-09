"""Authentication helpers: sign-in and administrator checks for views."""
from functools import wraps

from flask import abort, current_app, redirect, request, session, url_for


def is_admin():
    """True when the signed-in user is the configured administrator (case-insensitive)."""
    admin = current_app.config.get('ADMIN_USERNAME', '')
    return bool(admin) and session.get('username', '').casefold() == admin.casefold()


def login_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        if 'user_id' not in session:
            return redirect(url_for('auth.login', next=request.full_path.rstrip('?')))
        return view(*args, **kwargs)
    return wrapped


def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not is_admin():
            abort(403)
        return view(*args, **kwargs)
    return wrapped
