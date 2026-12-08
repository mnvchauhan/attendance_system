from flask import Blueprint, flash, redirect, render_template, request, session, url_for
from sqlalchemy.orm import joinedload

from app.auth import admin_required, get_current_user
from app.models import Batch, Course, Student, User, db
from app.utils import log_activity

auth_bp = Blueprint("auth", __name__)


@auth_bp.route("/login", methods=["GET", "POST"])
def login():
    if get_current_user():
        return redirect(url_for("main.dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip().lower()
        password = request.form.get("password", "")

        if not username or not password:
            flash("Please enter both User ID and password.", "error")
            return render_template("login.html", entered_username=username)

        user = db.session.query(User).filter(db.func.lower(User.username) == username).first()
        if not user or not user.check_password(password):
            flash("Invalid User ID or password.", "error")
            return render_template("login.html", entered_username=username)

        if not user.is_active:
            flash("This account has been deactivated by the Main Admin.", "error")
            return render_template("login.html", entered_username=username)

        session.clear()
        session["user_id"] = user.id
        log_activity("USER_LOGIN", "User", user.id, f"{user.full_name} ({user.role}) signed in", actor=user.username)
        db.session.commit()

        next_url = request.args.get("next") or ""
        if next_url.startswith("/") and not next_url.startswith("//"):
            return redirect(next_url)
        return redirect(url_for("main.dashboard"))

    return render_template("login.html", entered_username="")


@auth_bp.route("/logout", methods=["GET", "POST"])
def logout():
    user = get_current_user()
    if user:
        log_activity("USER_LOGOUT", "User", user.id, f"{user.full_name} signed out", actor=user.username)
        db.session.commit()
    session.clear()
    flash("Signed out successfully.", "success")
    return redirect(url_for("auth.login"))


@auth_bp.route("/teachers")
@admin_required
def teachers_page():
    teachers = (
        db.session.query(User)
        .options(
            joinedload(User.assigned_course),
            joinedload(User.assigned_batch).joinedload(Batch.course),
        )
        .filter_by(role="teacher")
        .order_by(User.created_at.desc())
        .all()
    )
    courses = db.session.query(Course).filter_by(is_archived=False).order_by(Course.name.asc()).all()
    batches = (
        db.session.query(Batch)
        .options(joinedload(Batch.course))
        .join(Course)
        .filter(Batch.is_archived == False, Course.is_archived == False)
        .order_by(Batch.start_time.asc(), Course.name.asc())
        .all()
    )

    student_counts = dict(
        db.session.query(Student.created_by_id, db.func.count(Student.id))
        .filter(Student.created_by_id != None)
        .group_by(Student.created_by_id)
        .all()
    )

    return render_template(
        "teachers.html",
        active_page="teachers",
        teachers=teachers,
        courses=courses,
        batches=batches,
        student_counts=student_counts,
    )


@auth_bp.route("/teachers/create", methods=["POST"])
@admin_required
def create_teacher():
    admin_user = get_current_user()
    full_name = request.form.get("full_name", "").strip()
    username = request.form.get("username", "").strip().lower()
    password = request.form.get("password", "").strip()
    assigned_batch_id = request.form.get("assigned_batch_id", type=int)
    assigned_course_id = request.form.get("assigned_course_id", type=int)

    if not full_name or not username or not password:
        flash("Trainer name, Trainer ID, and password are required.", "error")
        return redirect(url_for("auth.teachers_page"))

    if len(password) < 4:
        flash("Password must be at least 4 characters.", "error")
        return redirect(url_for("auth.teachers_page"))

    if db.session.query(User).filter(db.func.lower(User.username) == username).first():
        flash(f"Trainer ID '{username}' already exists.", "error")
        return redirect(url_for("auth.teachers_page"))

    if assigned_batch_id:
        batch = db.session.get(Batch, assigned_batch_id)
        if not batch:
            flash("Selected batch does not exist.", "error")
            return redirect(url_for("auth.teachers_page"))
        assigned_course_id = batch.course_id

    teacher = User(
        username=username,
        full_name=full_name,
        role="teacher",
        assigned_course_id=assigned_course_id or None,
        assigned_batch_id=assigned_batch_id or None,
        is_active=True,
    )
    teacher.set_password(password)
    db.session.add(teacher)
    db.session.flush()
    log_activity(
        "TEACHER_CREATED",
        "User",
        teacher.id,
        f"Created trainer ID '{teacher.username}' ({teacher.full_name}) for {teacher.assigned_class_label}",
        actor=admin_user.username,
    )
    db.session.commit()
    flash(f"Trainer ID '{teacher.username}' created for {teacher.assigned_class_label}.", "success")
    return redirect(url_for("auth.teachers_page"))


@auth_bp.route("/teachers/<int:user_id>/delete", methods=["POST"])
@admin_required
def delete_teacher(user_id):
    admin_user = get_current_user()
    teacher = db.session.get(User, user_id)
    if not teacher or teacher.role != "teacher":
        flash("Teacher account not found.", "error")
        return redirect(url_for("auth.teachers_page"))

    # Preserve all students and attendance records created by this teacher
    db.session.query(Student).filter_by(created_by_id=teacher.id).update({"created_by_id": None})
    uname = teacher.username
    fname = teacher.full_name
    db.session.delete(teacher)
    log_activity(
        "TEACHER_DELETED",
        "User",
        user_id,
        f"Deleted teacher ID '{uname}' ({fname})",
        actor=admin_user.username,
    )
    db.session.commit()
    flash(f"Teacher ID '{uname}' deleted.", "success")
    return redirect(url_for("auth.teachers_page"))


@auth_bp.route("/teachers/<int:user_id>/reset-password", methods=["POST"])
@admin_required
def reset_teacher_password(user_id):
    admin_user = get_current_user()
    teacher = db.session.get(User, user_id)
    if not teacher or teacher.role != "teacher":
        flash("Teacher account not found.", "error")
        return redirect(url_for("auth.teachers_page"))

    new_password = request.form.get("new_password", "").strip()
    if len(new_password) < 4:
        flash("New password must be at least 4 characters.", "error")
        return redirect(url_for("auth.teachers_page"))

    teacher.set_password(new_password)
    log_activity(
        "TEACHER_PASSWORD_RESET",
        "User",
        teacher.id,
        f"Reset password for teacher '{teacher.username}'",
        actor=admin_user.username,
    )
    db.session.commit()
    flash(f"Password updated for '{teacher.username}'.", "success")
    return redirect(url_for("auth.teachers_page"))


@auth_bp.route("/teachers/<int:user_id>/toggle-active", methods=["POST"])
@admin_required
def toggle_teacher_active(user_id):
    admin_user = get_current_user()
    teacher = db.session.get(User, user_id)
    if not teacher or teacher.role != "teacher":
        flash("Teacher account not found.", "error")
        return redirect(url_for("auth.teachers_page"))

    teacher.is_active = not teacher.is_active
    log_activity(
        "TEACHER_STATUS",
        "User",
        teacher.id,
        f"{'Activated' if teacher.is_active else 'Deactivated'} teacher '{teacher.username}'",
        actor=admin_user.username,
    )
    db.session.commit()
    flash(f"Teacher '{teacher.username}' {'activated' if teacher.is_active else 'deactivated'}.", "success")
    return redirect(url_for("auth.teachers_page"))
