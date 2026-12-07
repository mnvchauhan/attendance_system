from functools import wraps
from flask import flash, g, jsonify, redirect, request, session, url_for

from app.models import User, db


def get_current_user() -> User | None:
    if hasattr(g, "_current_user"):
        return g._current_user
    user_id = session.get("user_id")
    user = None
    if user_id:
        candidate = db.session.get(User, user_id)
        if candidate and candidate.is_active:
            user = candidate
        else:
            session.pop("user_id", None)
    g._current_user = user
    return user


def login_required(view_fn):
    @wraps(view_fn)
    def wrapped(*args, **kwargs):
        user = get_current_user()
        if not user:
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"ok": False, "message": "Authentication required."}), 401
            return redirect(url_for("auth.login", next=request.path))
        return view_fn(*args, **kwargs)

    return wrapped


def admin_required(view_fn):
    @wraps(view_fn)
    def wrapped(*args, **kwargs):
        user = get_current_user()
        if not user:
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"ok": False, "message": "Authentication required."}), 401
            return redirect(url_for("auth.login", next=request.path))
        if not user.is_admin:
            if request.path.startswith("/api/") or request.is_json:
                return jsonify({"ok": False, "message": "Main Admin access required."}), 403
            flash("This section is only available to the Main Admin.", "error")
            return redirect(url_for("main.dashboard"))
        return view_fn(*args, **kwargs)

    return wrapped
