from datetime import date, datetime, timedelta
from flask import Blueprint, current_app, flash, redirect, render_template, request, send_file, url_for
from sqlalchemy.orm import joinedload

from app.auth import admin_required, get_current_user, login_required
from app.models import (
    ActivityLog,
    AttendanceRecord,
    Batch,
    Course,
    Holiday,
    Student,
    User,
    db,
)
from app.utils import (
    build_attendance_matrix,
    export_matrix_to_csv,
    export_matrix_to_excel,
    get_dashboard_trends,
    get_low_attendance_students,
    get_settings,
    invalidate_settings_cache,
    is_holiday_for_course,
    log_activity,
    save_student_photo,
    today_local,
)

main_bp = Blueprint("main", __name__)


def _parse_date(val: str | None, fallback: date) -> date:
    if not val:
        return fallback
    try:
        return datetime.strptime(val.strip(), "%Y-%m-%d").date()
    except ValueError:
        return fallback


def _teacher_scope(user):
    """Return (course_id, batch_id) lock for a teacher, or (None, None) for Main Admin."""
    if not user or not user.is_teacher:
        return None, None
    return user.assigned_course_id, user.assigned_batch_id


@main_bp.route("/")
@login_required
def dashboard():
    today = today_local()
    settings = get_settings()
    user = get_current_user()
    t_course_id, t_batch_id = _teacher_scope(user)
    total_teachers = db.session.query(User).filter_by(role="teacher", is_active=True).count() if user.is_admin else 0

    course_q = db.session.query(Course).filter_by(is_archived=False)
    batch_q = db.session.query(Batch).options(joinedload(Batch.course)).filter_by(is_archived=False)
    stu_q = (
        db.session.query(Student)
        .options(joinedload(Student.course), joinedload(Student.batch))
        .filter_by(is_active=True)
    )
    rec_q = db.session.query(AttendanceRecord).filter_by(date=today)

    if t_batch_id:
        batch_q = batch_q.filter(Batch.id == t_batch_id)
        stu_q = stu_q.filter(Student.batch_id == t_batch_id)
        rec_q = rec_q.filter(AttendanceRecord.batch_id == t_batch_id)
        if t_course_id:
            course_q = course_q.filter(Course.id == t_course_id)
    elif t_course_id:
        course_q = course_q.filter(Course.id == t_course_id)
        batch_q = batch_q.filter(Batch.course_id == t_course_id)
        stu_q = stu_q.filter(Student.course_id == t_course_id)
        rec_q = rec_q.filter(AttendanceRecord.course_id == t_course_id)

    active_courses = course_q.all()
    active_batches = batch_q.order_by(Batch.start_time.asc()).all()
    active_students = stu_q.all()
    total_active_students = len(active_students)

    today_records = rec_q.all()
    present_count = sum(1 for r in today_records if r.status == "Present")
    late_count = sum(1 for r in today_records if r.status == "Late")
    absent_count = sum(1 for r in today_records if r.status == "Absent")
    leave_count = sum(1 for r in today_records if r.status == "Leave")

    attended_today = present_count + late_count
    tracked_today = present_count + late_count + absent_count
    today_present_pct = round((attended_today / tracked_today) * 100, 1) if tracked_today > 0 else 0.0

    # Present & Absent student lists for today (scoped to center for Admin, class for Teacher)
    rec_by_student = {r.student_id: r for r in today_records}
    present_students_today = []
    absent_students_today = []
    for s in sorted(active_students, key=lambda x: x.full_name.lower()):
        rec = rec_by_student.get(s.id)
        if rec and rec.status in ("Present", "Late"):
            present_students_today.append(
                {
                    "student": s,
                    "status": rec.status,
                    "check_in_time": rec.check_in_time.strftime("%I:%M %p") if rec.check_in_time else "Manual",
                }
            )
        elif rec and rec.status == "Leave":
            absent_students_today.append({"student": s, "status": "Leave"})
        elif rec and rec.status == "Absent":
            absent_students_today.append({"student": s, "status": "Absent"})
        else:
            absent_students_today.append({"student": s, "status": "Not Scanned"})

    unmarked_count = sum(1 for item in absent_students_today if item["status"] == "Not Scanned")
    trends = get_dashboard_trends(course_id=t_course_id, batch_id=t_batch_id)

    today_holiday = is_holiday_for_course(today, t_course_id)
    low_attendance_alerts = get_low_attendance_students(
        threshold=settings.low_attendance_threshold,
        days_back=90,
        course_id=t_course_id,
        batch_id=t_batch_id,
    )

    recent_scans = (
        rec_q.options(
            joinedload(AttendanceRecord.student),
            joinedload(AttendanceRecord.batch),
            joinedload(AttendanceRecord.course),
        )
        .order_by(AttendanceRecord.updated_at.desc())
        .limit(8)
        .all()
    )

    # Batch-wise breakdown for today
    today_by_batch = {}
    for r in today_records:
        today_by_batch.setdefault(r.batch_id, []).append(r)

    batch_summaries = []
    for b in active_batches:
        b_students = [s for s in active_students if s.batch_id == b.id]
        b_recs = today_by_batch.get(b.id, [])
        b_present = sum(1 for r in b_recs if r.status == "Present")
        b_late = sum(1 for r in b_recs if r.status == "Late")
        b_absent = sum(1 for r in b_recs if r.status == "Absent")
        b_leave = sum(1 for r in b_recs if r.status == "Leave")
        b_total = len(b_students)
        b_unmarked = max(0, b_total - len(b_recs))
        batch_summaries.append(
            {
                "batch": b,
                "total": b_total,
                "present": b_present,
                "late": b_late,
                "absent": b_absent,
                "leave": b_leave,
                "unmarked": b_unmarked,
            }
        )

    upcoming_holidays = (
        db.session.query(Holiday)
        .filter(Holiday.date >= today)
        .order_by(Holiday.date.asc())
        .limit(4)
        .all()
    )

    return render_template(
        "dashboard.html",
        active_page="dashboard",
        total_active_courses=len(active_courses),
        total_active_batches=len(active_batches),
        total_active_students=total_active_students,
        present_count=present_count,
        late_count=late_count,
        absent_count=absent_count,
        leave_count=leave_count,
        attended_today=attended_today,
        today_present_pct=today_present_pct,
        today_holiday=today_holiday,
        low_attendance_alerts=low_attendance_alerts,
        recent_scans=recent_scans,
        batch_summaries=batch_summaries,
        upcoming_holidays=upcoming_holidays,
        total_teachers=total_teachers,
        present_students_today=present_students_today,
        absent_students_today=absent_students_today,
        unmarked_count=unmarked_count,
        trends=trends,
    )


@main_bp.route("/scanner")
@login_required
def scanner():
    today = today_local()
    user = get_current_user()
    t_course_id, t_batch_id = _teacher_scope(user)

    batch_q = db.session.query(Batch).join(Course).filter(Batch.is_archived == False, Course.is_archived == False)
    rec_q = db.session.query(AttendanceRecord).filter(AttendanceRecord.date == today)
    if t_batch_id:
        batch_q = batch_q.filter(Batch.id == t_batch_id)
        rec_q = rec_q.filter(AttendanceRecord.batch_id == t_batch_id)
    elif t_course_id:
        batch_q = batch_q.filter(Batch.course_id == t_course_id)
        rec_q = rec_q.filter(AttendanceRecord.course_id == t_course_id)

    active_batches = batch_q.options(joinedload(Batch.course)).order_by(Batch.start_time.asc()).all()
    recent_records = (
        rec_q.options(
            joinedload(AttendanceRecord.student),
            joinedload(AttendanceRecord.batch),
            joinedload(AttendanceRecord.course),
        )
        .order_by(AttendanceRecord.updated_at.desc())
        .limit(15)
        .all()
    )
    today_holiday = is_holiday_for_course(today, t_course_id)
    return render_template(
        "scanner.html",
        active_page="scanner",
        batches=active_batches,
        recent_records=recent_records,
        today_holiday=today_holiday,
    )


@main_bp.route("/attendance")
@login_required
def attendance_logs():
    today = today_local()
    user = get_current_user()
    t_course_id, t_batch_id = _teacher_scope(user)

    target_date = _parse_date(request.args.get("date"), today)
    course_id = t_course_id or request.args.get("course_id", type=int)
    batch_id = t_batch_id or request.args.get("batch_id", type=int)
    status_filter = request.args.get("status", "").strip()
    search_q = request.args.get("q", "").strip()

    query = db.session.query(AttendanceRecord).join(Student).filter(
        AttendanceRecord.date == target_date
    )
    if course_id:
        query = query.filter(AttendanceRecord.course_id == course_id)
    if batch_id:
        query = query.filter(AttendanceRecord.batch_id == batch_id)
    if status_filter:
        query = query.filter(AttendanceRecord.status == status_filter)
    if search_q:
        like_pat = f"%{search_q}%"
        query = query.filter(
            (Student.full_name.ilike(like_pat))
            | (Student.student_code.ilike(like_pat))
            | (Student.roll_number.ilike(like_pat))
        )

    records = (
        query.options(
            joinedload(AttendanceRecord.student),
            joinedload(AttendanceRecord.batch),
            joinedload(AttendanceRecord.course),
        )
        .order_by(AttendanceRecord.updated_at.desc())
        .all()
    )

    course_q = db.session.query(Course).filter_by(is_archived=False)
    batch_q = db.session.query(Batch).filter_by(is_archived=False)
    stu_q = db.session.query(Student).filter_by(is_active=True)
    if t_batch_id:
        batch_q = batch_q.filter(Batch.id == t_batch_id)
        stu_q = stu_q.filter(Student.batch_id == t_batch_id)
        if t_course_id:
            course_q = course_q.filter(Course.id == t_course_id)
    elif t_course_id:
        course_q = course_q.filter(Course.id == t_course_id)
        batch_q = batch_q.filter(Batch.course_id == t_course_id)
        stu_q = stu_q.filter(Student.course_id == t_course_id)

    courses = course_q.order_by(Course.name).all()
    batches = batch_q.order_by(Batch.start_time).all()
    holidays = db.session.query(Holiday).order_by(Holiday.date.desc()).all()
    students = stu_q.order_by(Student.full_name.asc()).all()

    return render_template(
        "attendance.html",
        active_page="attendance",
        records=records,
        target_date=target_date.isoformat(),
        selected_course_id=course_id,
        selected_batch_id=batch_id,
        selected_status=status_filter,
        search_q=search_q,
        courses=courses,
        batches=batches,
        holidays=holidays,
        students=students,
    )


@main_bp.route("/reports")
@login_required
def reports_settings():
    today = today_local()
    user = get_current_user()
    t_course_id, t_batch_id = _teacher_scope(user)

    month_param = request.args.get("month", "").strip()
    start_param = request.args.get("start_date", "").strip()
    end_param = request.args.get("end_date", "").strip()
    course_id = t_course_id or request.args.get("course_id", type=int)
    batch_id = t_batch_id or request.args.get("batch_id", type=int)

    if month_param and not (start_param or end_param):
        try:
            m_start = datetime.strptime(month_param + "-01", "%Y-%m-%d").date()
            if m_start.month == 12:
                m_end = m_start.replace(year=m_start.year + 1, month=1, day=1) - timedelta(days=1)
            else:
                m_end = m_start.replace(month=m_start.month + 1, day=1) - timedelta(days=1)
            start_d, end_d = m_start, min(m_end, today) if m_start.month == today.month and m_start.year == today.year else m_end
        except ValueError:
            start_d = today - timedelta(days=13)
            end_d = today
    else:
        default_start = max(today.replace(day=1), today - timedelta(days=13))
        start_d = _parse_date(start_param, default_start)
        end_d = _parse_date(end_param, today)

    matrix = build_attendance_matrix(
        course_id=course_id, batch_id=batch_id, start_date=start_d, end_date=end_d
    )

    course_q = db.session.query(Course)
    batch_q = db.session.query(Batch)
    if t_batch_id:
        batch_q = batch_q.filter(Batch.id == t_batch_id)
        if t_course_id:
            course_q = course_q.filter(Course.id == t_course_id)
    elif t_course_id:
        course_q = course_q.filter(Course.id == t_course_id)
        batch_q = batch_q.filter(Batch.course_id == t_course_id)
    courses = course_q.order_by(Course.name.asc()).all()
    batches = batch_q.order_by(Batch.start_time.asc()).all()
    logs = (
        db.session.query(ActivityLog)
        .order_by(ActivityLog.created_at.desc())
        .limit(40)
        .all()
    ) if user.is_admin else []

    return render_template(
        "reports.html",
        active_page="reports",
        matrix=matrix,
        courses=courses,
        batches=batches,
        selected_course_id=course_id,
        selected_batch_id=batch_id,
        selected_month=month_param or today.strftime("%Y-%m"),
        start_date=matrix["start_date"].isoformat(),
        end_date=matrix["end_date"].isoformat(),
        activity_logs=logs,
    )


@main_bp.route("/reports/export.xlsx")
@login_required
def export_excel():
    today = today_local()
    t_course_id, t_batch_id = _teacher_scope(get_current_user())
    start_d = _parse_date(request.args.get("start_date"), today.replace(day=1))
    end_d = _parse_date(request.args.get("end_date"), today)
    course_id = t_course_id or request.args.get("course_id", type=int)
    batch_id = t_batch_id or request.args.get("batch_id", type=int)

    matrix = build_attendance_matrix(
        course_id=course_id, batch_id=batch_id, start_date=start_d, end_date=end_d
    )
    settings = get_settings()

    scope_parts = []
    if course_id:
        c = db.session.get(Course, course_id)
        if c:
            scope_parts.append(c.name)
    if batch_id:
        b = db.session.get(Batch, batch_id)
        if b:
            scope_parts.append(b.name)
    filter_label = " / ".join(scope_parts) if scope_parts else "All Courses & Batches"

    xlsx_io = export_matrix_to_excel(matrix, settings.institute_name, filter_label=filter_label)
    filename = f"attendance_{matrix['start_date'].isoformat()}_to_{matrix['end_date'].isoformat()}.xlsx"
    log_activity("EXPORT_EXCEL", "Report", None, f"Exported Excel matrix ({filter_label})")
    db.session.commit()

    return send_file(
        xlsx_io,
        as_attachment=True,
        download_name=filename,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )


@main_bp.route("/reports/export.csv")
@login_required
def export_csv():
    today = today_local()
    t_course_id, t_batch_id = _teacher_scope(get_current_user())
    start_d = _parse_date(request.args.get("start_date"), today.replace(day=1))
    end_d = _parse_date(request.args.get("end_date"), today)
    course_id = t_course_id or request.args.get("course_id", type=int)
    batch_id = t_batch_id or request.args.get("batch_id", type=int)

    matrix = build_attendance_matrix(
        course_id=course_id, batch_id=batch_id, start_date=start_d, end_date=end_d
    )
    csv_io = export_matrix_to_csv(matrix)
    filename = f"attendance_{matrix['start_date'].isoformat()}_to_{matrix['end_date'].isoformat()}.csv"
    log_activity("EXPORT_CSV", "Report", None, f"Exported CSV attendance matrix")
    db.session.commit()

    return send_file(
        csv_io,
        as_attachment=True,
        download_name=filename,
        mimetype="text/csv; charset=utf-8",
    )


@main_bp.route("/settings", methods=["POST"])
@admin_required
def update_settings():
    settings = get_settings()
    name = request.form.get("institute_name", "").strip()
    tagline = request.form.get("institute_tagline", "").strip()
    threshold = request.form.get("low_attendance_threshold", type=int)
    cooldown = request.form.get("duplicate_cooldown_seconds", type=int)

    if name:
        settings.institute_name = name
    if tagline:
        settings.institute_tagline = tagline
    if threshold is not None and 10 <= threshold <= 100:
        settings.low_attendance_threshold = threshold
    if cooldown is not None and 5 <= cooldown <= 600:
        settings.duplicate_cooldown_seconds = cooldown

    if request.form.get("remove_logo") == "1":
        settings.logo_filename = None

    logo_file = request.files.get("logo")
    if logo_file and logo_file.filename:
        try:
            settings.logo_filename = save_student_photo(
                logo_file, current_app.config["UPLOAD_FOLDER"]
            )
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(request.referrer or url_for("main.reports_settings"))

    log_activity("SETTINGS_UPDATED", "Settings", settings.id, f"Updated institute settings ({settings.institute_name})")
    db.session.commit()
    invalidate_settings_cache()
    flash("Settings & company logo updated.", "success")
    next_target = request.form.get("next") or ""
    if next_target.startswith("/") and not next_target.startswith("//"):
        return redirect(next_target)
    return redirect(url_for("main.reports_settings") + "#settings-panel")
