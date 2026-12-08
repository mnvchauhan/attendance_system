from datetime import datetime
from flask import Blueprint, flash, redirect, render_template, request, url_for
from sqlalchemy.orm import selectinload

from app.auth import admin_required
from app.models import Batch, Course, Student, db
from app.utils import log_activity

courses_bp = Blueprint("courses", __name__)


def _parse_time(val: str):
    return datetime.strptime(val.strip(), "%H:%M").time()


@courses_bp.route("/courses")
@admin_required
def courses_page():
    show_archived = request.args.get("show_archived") == "1"
    course_q = db.session.query(Course).options(selectinload(Course.batches))
    if not show_archived:
        course_q = course_q.filter_by(is_archived=False)
    courses = course_q.order_by(Course.is_archived.asc(), Course.name.asc()).all()

    all_active_courses = db.session.query(Course).filter_by(is_archived=False).order_by(Course.name).all()
    batch_student_counts = dict(
        db.session.query(Student.batch_id, db.func.count(Student.id))
        .filter(Student.is_active == True)
        .group_by(Student.batch_id)
        .all()
    )
    return render_template(
        "courses.html",
        active_page="courses",
        courses=courses,
        all_active_courses=all_active_courses,
        batch_student_counts=batch_student_counts,
        show_archived=show_archived,
    )


@courses_bp.route("/courses/create", methods=["POST"])
@admin_required
def create_course():
    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    description = request.form.get("description", "").strip()
    duration_weeks = request.form.get("duration_weeks", type=int) or 12

    if not name or not code:
        flash("Course name and code are required.", "error")
        return redirect(url_for("courses.courses_page"))

    if db.session.query(Course).filter_by(code=code).first():
        flash(f"Course code '{code}' already exists.", "error")
        return redirect(url_for("courses.courses_page"))

    course = Course(
        name=name,
        code=code,
        description=description,
        duration_weeks=max(1, duration_weeks),
    )
    db.session.add(course)
    db.session.flush()
    log_activity("COURSE_CREATED", "Course", course.id, f"Created course {course.name} ({course.code})")
    db.session.commit()
    flash(f"Course '{course.name}' created.", "success")
    return redirect(url_for("courses.courses_page"))


@courses_bp.route("/courses/<int:course_id>/edit", methods=["POST"])
@admin_required
def edit_course(course_id):
    course = db.session.get(Course, course_id)
    if not course:
        flash("Course not found.", "error")
        return redirect(url_for("courses.courses_page"))

    name = request.form.get("name", "").strip()
    code = request.form.get("code", "").strip().upper()
    description = request.form.get("description", "").strip()
    duration_weeks = request.form.get("duration_weeks", type=int) or course.duration_weeks

    if not name or not code:
        flash("Course name and code cannot be empty.", "error")
        return redirect(url_for("courses.courses_page"))

    existing = db.session.query(Course).filter(Course.code == code, Course.id != course.id).first()
    if existing:
        flash(f"Course code '{code}' is already used by another course.", "error")
        return redirect(url_for("courses.courses_page"))

    course.name = name
    course.code = code
    course.description = description
    course.duration_weeks = max(1, duration_weeks)
    log_activity("COURSE_UPDATED", "Course", course.id, f"Updated course {course.name} ({course.code})")
    db.session.commit()
    flash(f"Course '{course.name}' updated.", "success")
    return redirect(url_for("courses.courses_page"))


@courses_bp.route("/courses/<int:course_id>/toggle-archive", methods=["POST"])
@admin_required
def toggle_archive_course(course_id):
    course = db.session.get(Course, course_id)
    if not course:
        flash("Course not found.", "error")
        return redirect(url_for("courses.courses_page"))

    course.is_archived = not course.is_archived
    action = "COURSE_ARCHIVED" if course.is_archived else "COURSE_RESTORED"
    log_activity(
        action,
        "Course",
        course.id,
        f"{'Archived' if course.is_archived else 'Restored'} course {course.name} (historical attendance preserved)",
    )
    db.session.commit()
    flash(
        f"Course '{course.name}' {'archived' if course.is_archived else 'restored'}. Historical records remain intact.",
        "success",
    )
    return redirect(url_for("courses.courses_page", show_archived="1" if course.is_archived else "0"))


@courses_bp.route("/batches/create", methods=["POST"])
@admin_required
def create_batch():
    course_id = request.form.get("course_id", type=int)
    name = request.form.get("name", "").strip()
    start_str = request.form.get("start_time", "").strip()
    end_str = request.form.get("end_time", "").strip()
    class_days_list = request.form.getlist("class_days")
    class_days = ",".join(class_days_list) if class_days_list else "Mon,Tue,Wed,Thu,Fri"
    grace_minutes = request.form.get("grace_minutes", type=int)
    early_window_minutes = request.form.get("early_window_minutes", type=int)

    if not course_id or not name or not start_str or not end_str:
        flash("Course, batch name, start time, and end time are required.", "error")
        return redirect(url_for("courses.courses_page"))

    try:
        start_t = _parse_time(start_str)
        end_t = _parse_time(end_str)
    except ValueError:
        flash("Invalid time format.", "error")
        return redirect(url_for("courses.courses_page"))

    if end_t <= start_t:
        flash("Batch end time must be after start time.", "error")
        return redirect(url_for("courses.courses_page"))

    batch = Batch(
        course_id=course_id,
        name=name,
        start_time=start_t,
        end_time=end_t,
        class_days=class_days,
        grace_minutes=15 if grace_minutes is None else max(0, grace_minutes),
        early_window_minutes=45 if early_window_minutes is None else max(0, early_window_minutes),
    )
    db.session.add(batch)
    db.session.flush()
    log_activity("BATCH_CREATED", "Batch", batch.id, f"Created batch {batch.name} ({batch.formatted_timing()})")
    db.session.commit()
    flash(f"Batch '{batch.name}' added.", "success")
    return redirect(url_for("courses.courses_page"))


@courses_bp.route("/batches/<int:batch_id>/edit", methods=["POST"])
@admin_required
def edit_batch(batch_id):
    batch = db.session.get(Batch, batch_id)
    if not batch:
        flash("Batch not found.", "error")
        return redirect(url_for("courses.courses_page"))

    course_id = request.form.get("course_id", type=int) or batch.course_id
    name = request.form.get("name", "").strip()
    start_str = request.form.get("start_time", "").strip()
    end_str = request.form.get("end_time", "").strip()
    class_days_list = request.form.getlist("class_days")
    grace_minutes = request.form.get("grace_minutes", type=int)
    early_window_minutes = request.form.get("early_window_minutes", type=int)

    if not name or not start_str or not end_str:
        flash("Batch name and timings are required.", "error")
        return redirect(url_for("courses.courses_page"))

    try:
        start_t = _parse_time(start_str)
        end_t = _parse_time(end_str)
    except ValueError:
        flash("Invalid time format.", "error")
        return redirect(url_for("courses.courses_page"))

    if end_t <= start_t:
        flash("Batch end time must be after start time.", "error")
        return redirect(url_for("courses.courses_page"))

    batch.course_id = course_id
    batch.name = name
    batch.start_time = start_t
    batch.end_time = end_t
    if class_days_list:
        batch.class_days = ",".join(class_days_list)
    if grace_minutes is not None:
        batch.grace_minutes = max(0, grace_minutes)
    if early_window_minutes is not None:
        batch.early_window_minutes = max(0, early_window_minutes)

    log_activity("BATCH_UPDATED", "Batch", batch.id, f"Updated batch {batch.name} ({batch.formatted_timing()})")
    db.session.commit()
    flash(f"Batch '{batch.name}' updated.", "success")
    return redirect(url_for("courses.courses_page"))


@courses_bp.route("/batches/<int:batch_id>/toggle-archive", methods=["POST"])
@admin_required
def toggle_archive_batch(batch_id):
    batch = db.session.get(Batch, batch_id)
    if not batch:
        flash("Batch not found.", "error")
        return redirect(url_for("courses.courses_page"))

    batch.is_archived = not batch.is_archived
    action = "BATCH_ARCHIVED" if batch.is_archived else "BATCH_RESTORED"
    log_activity(
        action,
        "Batch",
        batch.id,
        f"{'Archived' if batch.is_archived else 'Restored'} batch {batch.name}",
    )
    db.session.commit()
    flash(f"Batch '{batch.name}' {'archived' if batch.is_archived else 'restored'}.", "success")
    return redirect(url_for("courses.courses_page"))
