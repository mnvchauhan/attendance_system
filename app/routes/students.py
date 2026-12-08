import csv
import io
from datetime import date, timedelta
from flask import Blueprint, current_app, flash, redirect, render_template, request, send_file, url_for
from sqlalchemy.orm import joinedload

from app.auth import admin_required, get_current_user, login_required
from app.models import AttendanceRecord, Batch, Course, Student, db
from app.utils import (
    compute_student_stats,
    generate_roll_number,
    generate_student_code,
    get_holiday_lookup,
    log_activity,
    save_student_photo,
    today_local,
)

students_bp = Blueprint("students", __name__)


@students_bp.route("/students")
@login_required
def students_page():
    user = get_current_user()
    search_q = request.args.get("q", "").strip()
    course_id = request.args.get("course_id", type=int)
    batch_id = request.args.get("batch_id", type=int)
    show_inactive = request.args.get("show_inactive") == "1"

    query = db.session.query(Student).options(joinedload(Student.course), joinedload(Student.batch))
    if user and user.is_teacher:
        if user.assigned_batch_id:
            batch_id = user.assigned_batch_id
            course_id = user.assigned_course_id or course_id
            query = query.filter(Student.batch_id == user.assigned_batch_id)
        elif user.assigned_course_id:
            course_id = user.assigned_course_id
            query = query.filter(Student.course_id == user.assigned_course_id)

    if not show_inactive:
        query = query.filter_by(is_active=True)
    if course_id:
        query = query.filter_by(course_id=course_id)
    if batch_id:
        query = query.filter_by(batch_id=batch_id)
    if search_q:
        pat = f"%{search_q}%"
        query = query.filter(
            (Student.full_name.ilike(pat))
            | (Student.student_code.ilike(pat))
            | (Student.roll_number.ilike(pat))
            | (Student.email.ilike(pat))
        )

    students = query.order_by(Student.is_active.desc(), Student.full_name.asc()).all()

    # Compute 90-day attendance % for display (scoped only to listed students)
    student_rows = []
    if students:
        end_d = today_local()
        start_d = end_d - timedelta(days=90)
        global_holidays, course_holidays = get_holiday_lookup(start_d, end_d)
        student_ids = [s.id for s in students]
        recs = (
            db.session.query(AttendanceRecord)
            .filter(
                AttendanceRecord.student_id.in_(student_ids),
                AttendanceRecord.date >= start_d,
                AttendanceRecord.date <= end_d,
            )
            .all()
        )
        by_student = {}
        for r in recs:
            by_student.setdefault(r.student_id, []).append(r)

        for s in students:
            stats = compute_student_stats(
                by_student.get(s.id, []), s.course_id, global_holidays, course_holidays
            )
            student_rows.append({"student": s, "stats": stats})

    course_q = db.session.query(Course).filter_by(is_archived=False)
    batch_q = db.session.query(Batch).options(joinedload(Batch.course)).filter_by(is_archived=False)
    if user and user.is_teacher:
        if user.assigned_batch_id:
            batch_q = batch_q.filter(Batch.id == user.assigned_batch_id)
            if user.assigned_course_id:
                course_q = course_q.filter(Course.id == user.assigned_course_id)
        elif user.assigned_course_id:
            course_q = course_q.filter(Course.id == user.assigned_course_id)
            batch_q = batch_q.filter(Batch.course_id == user.assigned_course_id)

    courses = course_q.order_by(Course.name).all()
    batches = batch_q.order_by(Batch.start_time).all()

    return render_template(
        "students.html",
        active_page="students",
        student_rows=student_rows,
        courses=courses,
        batches=batches,
        selected_course_id=course_id,
        selected_batch_id=batch_id,
        search_q=search_q,
        show_inactive=show_inactive,
    )


@students_bp.route("/students/create", methods=["POST"])
@login_required
def create_student():
    current_user = get_current_user()
    full_name = request.form.get("full_name", "").strip()
    job_role = request.form.get("job_role", "").strip()
    roll_number = request.form.get("roll_number", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    course_id = request.form.get("course_id", type=int)
    batch_id = request.form.get("batch_id", type=int)
    custom_code = request.form.get("student_code", "").strip().upper()

    # Enforce teacher's assigned class/batch strictly
    if current_user and current_user.is_teacher:
        if current_user.assigned_batch_id:
            if batch_id and batch_id != current_user.assigned_batch_id:
                flash("You can only add students in your own assigned class.", "error")
                return redirect(url_for("students.students_page"))
            batch_id = current_user.assigned_batch_id
            assigned_b = db.session.get(Batch, batch_id)
            course_id = assigned_b.course_id if assigned_b else current_user.assigned_course_id
        elif current_user.assigned_course_id:
            if course_id and course_id != current_user.assigned_course_id:
                flash("You can only add students in your own assigned course.", "error")
                return redirect(url_for("students.students_page"))
            course_id = current_user.assigned_course_id

    if not full_name or not course_id or not batch_id:
        flash("Student name, course, and batch are required.", "error")
        return redirect(url_for("students.students_page"))

    batch = db.session.get(Batch, batch_id)
    course = db.session.get(Course, course_id)
    if not batch or not course or batch.course_id != course.id:
        flash("Selected batch does not belong to the selected course.", "error")
        return redirect(url_for("students.students_page"))

    if current_user and not current_user.can_access_batch(batch.id, course.id):
        flash("You can only add students in your own assigned class.", "error")
        return redirect(url_for("students.students_page"))

    student_code = custom_code or generate_student_code()
    if db.session.query(Student).filter_by(student_code=student_code).first():
        flash(f"Barcode ID '{student_code}' already exists.", "error")
        return redirect(url_for("students.students_page"))

    if not roll_number:
        roll_number = generate_roll_number(course.code)
    elif db.session.query(Student).filter_by(roll_number=roll_number).first():
        flash(f"Roll number '{roll_number}' already exists.", "error")
        return redirect(url_for("students.students_page"))

    photo_filename = None
    photo_file = request.files.get("photo")
    if photo_file and photo_file.filename:
        try:
            photo_filename = save_student_photo(photo_file, current_app.config["UPLOAD_FOLDER"])
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("students.students_page"))

    current_user = get_current_user()
    student = Student(
        student_code=student_code,
        roll_number=roll_number,
        full_name=full_name,
        job_role=job_role,
        email=email,
        phone=phone,
        photo_filename=photo_filename,
        course_id=course_id,
        batch_id=batch_id,
        created_by_id=current_user.id if current_user else None,
        is_active=True,
    )
    db.session.add(student)
    db.session.flush()
    log_activity(
        "STUDENT_CREATED",
        "Student",
        student.id,
        f"Registered student {student.full_name} ({student.student_code})",
        actor=current_user.username if current_user else "Admin",
    )
    db.session.commit()
    flash(f"Student '{student.full_name}' registered with Barcode ID {student.student_code}.", "success")
    return redirect(url_for("students.students_page"))


@students_bp.route("/students/<int:student_id>/edit", methods=["POST"])
@login_required
def edit_student(student_id):
    current_user = get_current_user()
    student = db.session.get(Student, student_id)
    if not student:
        flash("Student not found.", "error")
        return redirect(url_for("students.students_page"))
    if current_user and not current_user.can_access_student(student):
        flash("You can only edit students in your own assigned class.", "error")
        return redirect(url_for("students.students_page"))

    full_name = request.form.get("full_name", "").strip()
    job_role = request.form.get("job_role", "").strip()
    roll_number = request.form.get("roll_number", "").strip()
    email = request.form.get("email", "").strip()
    phone = request.form.get("phone", "").strip()
    course_id = request.form.get("course_id", type=int) or student.course_id
    batch_id = request.form.get("batch_id", type=int) or student.batch_id

    if current_user and not current_user.can_access_batch(batch_id, course_id):
        flash("You cannot move a student outside your assigned class.", "error")
        return redirect(url_for("students.students_page"))

    if not full_name or not roll_number:
        flash("Student name and roll number are required.", "error")
        return redirect(url_for("students.students_page"))

    batch = db.session.get(Batch, batch_id)
    if not batch or batch.course_id != course_id:
        flash("Selected batch does not belong to the selected course.", "error")
        return redirect(url_for("students.students_page"))

    dup_roll = (
        db.session.query(Student)
        .filter(Student.roll_number == roll_number, Student.id != student.id)
        .first()
    )
    if dup_roll:
        flash(f"Roll number '{roll_number}' is already assigned to another student.", "error")
        return redirect(url_for("students.students_page"))

    photo_file = request.files.get("photo")
    if photo_file and photo_file.filename:
        try:
            student.photo_filename = save_student_photo(
                photo_file, current_app.config["UPLOAD_FOLDER"]
            )
        except ValueError as exc:
            flash(str(exc), "error")
            return redirect(url_for("students.students_page"))

    student.full_name = full_name
    student.job_role = job_role
    student.roll_number = roll_number
    student.email = email
    student.phone = phone
    student.course_id = course_id
    student.batch_id = batch_id

    log_activity(
        "STUDENT_UPDATED",
        "Student",
        student.id,
        f"Updated student profile for {student.full_name} ({student.student_code})",
        actor=current_user.username if current_user else "Admin",
    )
    db.session.commit()
    flash(f"Updated '{student.full_name}'.", "success")
    return redirect(url_for("students.students_page"))


@students_bp.route("/students/<int:student_id>/regenerate-code", methods=["POST"])
@login_required
def regenerate_student_code(student_id):
    current_user = get_current_user()
    student = db.session.get(Student, student_id)
    if not student:
        flash("Student not found.", "error")
        return redirect(url_for("students.students_page"))
    if current_user and not current_user.can_access_student(student):
        flash("You can only generate codes for students in your own assigned class.", "error")
        return redirect(url_for("students.students_page"))

    old_code = student.student_code
    new_code = generate_student_code()
    student.student_code = new_code
    log_activity(
        "BARCODE_GENERATED",
        "Student",
        student.id,
        f"Generated new student barcode {new_code} (was {old_code}) for {student.full_name}",
        actor=current_user.username if current_user else "Admin",
    )
    db.session.commit()
    flash(f"New code {new_code} generated for {student.full_name}.", "success")
    return redirect(url_for("students.students_page"))


@students_bp.route("/students/<int:student_id>/delete", methods=["POST"])
@admin_required
def delete_student(student_id):
    current_user = get_current_user()
    student = db.session.get(Student, student_id)
    if not student:
        flash("Student not found.", "error")
        return redirect(url_for("students.students_page"))
    if current_user and not current_user.can_access_student(student):
        flash("You can only delete students in your own assigned class.", "error")
        return redirect(url_for("students.students_page"))

    name = student.full_name
    code = student.student_code
    db.session.delete(student)
    log_activity(
        "STUDENT_DELETED",
        "Student",
        student_id,
        f"Deleted student {name} ({code})",
        actor=current_user.username if current_user else "Admin",
    )
    db.session.commit()
    flash(f"Student '{name}' deleted.", "success")
    return redirect(url_for("students.students_page"))


@students_bp.route("/students/<int:student_id>/toggle-active", methods=["POST"])
@login_required
def toggle_active_student(student_id):
    current_user = get_current_user()
    student = db.session.get(Student, student_id)
    if not student:
        flash("Student not found.", "error")
        return redirect(url_for("students.students_page"))
    if current_user and not current_user.can_access_student(student):
        flash("You can only manage students in your own assigned class.", "error")
        return redirect(url_for("students.students_page"))

    student.is_active = not student.is_active
    log_activity(
        "STUDENT_DEACTIVATED" if not student.is_active else "STUDENT_ACTIVATED",
        "Student",
        student.id,
        f"{'Deactivated' if not student.is_active else 'Reactivated'} student {student.full_name}",
    )
    db.session.commit()
    flash(
        f"Student '{student.full_name}' {'deactivated' if not student.is_active else 'reactivated'}.",
        "success",
    )
    return redirect(url_for("students.students_page"))


@students_bp.route("/students/bulk-upload", methods=["POST"])
@login_required
def bulk_upload_csv():
    csv_file = request.files.get("csv_file")
    if not csv_file or not csv_file.filename:
        flash("Please choose a CSV file to upload.", "error")
        return redirect(url_for("students.students_page"))

    try:
        raw_bytes = csv_file.read()
        text = raw_bytes.decode("utf-8-sig")
    except UnicodeDecodeError:
        flash("CSV file must be UTF-8 encoded.", "error")
        return redirect(url_for("students.students_page"))

    reader = csv.DictReader(io.StringIO(text))
    if not reader.fieldnames:
        flash("Uploaded CSV appears empty.", "error")
        return redirect(url_for("students.students_page"))

    # Normalize headers (case-insensitive)
    courses_by_code = {c.code.upper(): c for c in db.session.query(Course).all()}
    courses_by_name = {c.name.lower(): c for c in db.session.query(Course).all()}
    all_batches = db.session.query(Batch).all()

    created_count = 0
    errors = []

    for row_num, raw_row in enumerate(reader, start=2):
        row = {(k or "").strip().lower(): (v or "").strip() for k, v in raw_row.items()}
        name = row.get("name") or row.get("full_name") or ""
        job_role = row.get("job_role") or row.get("role") or ""
        roll = row.get("roll_number") or row.get("roll") or ""
        phone = row.get("phone") or ""
        email = row.get("email") or ""
        course_key = row.get("course") or row.get("course_code") or ""
        batch_key = row.get("batch") or row.get("batch_name") or ""
        photo = row.get("photo") or row.get("photo_filename") or ""

        if not name:
            errors.append(f"Row {row_num}: Missing student name.")
            continue

        course = courses_by_code.get(course_key.upper()) or courses_by_name.get(course_key.lower())
        if not course:
            errors.append(f"Row {row_num}: Unknown course '{course_key}'.")
            continue

        batch = next(
            (
                b
                for b in all_batches
                if b.course_id == course.id and b.name.lower() == batch_key.lower()
            ),
            None,
        )
        if not batch:
            errors.append(f"Row {row_num}: Unknown batch '{batch_key}' for course '{course.code}'.")
            continue

        current_user = get_current_user()
        if current_user and not current_user.can_access_batch(batch.id, course.id):
            errors.append(f"Row {row_num}: You can only import students into your own assigned class.")
            continue

        if not roll:
            roll = generate_roll_number(course.code)
        elif db.session.query(Student.id).filter_by(roll_number=roll).first():
            errors.append(f"Row {row_num}: Roll number '{roll}' already exists.")
            continue

        code = generate_student_code()
        current_user = get_current_user()
        student = Student(
            student_code=code,
            roll_number=roll,
            full_name=name,
            job_role=job_role,
            phone=phone,
            email=email,
            photo_filename=photo if photo else None,
            course_id=course.id,
            batch_id=batch.id,
            created_by_id=current_user.id if current_user else None,
            is_active=True,
        )
        db.session.add(student)
        db.session.flush()
        created_count += 1

    if created_count:
        log_activity("CSV_IMPORT", "Student", None, f"Bulk imported {created_count} students from CSV.")
    db.session.commit()

    if created_count:
        flash(f"Successfully imported {created_count} student(s).", "success")
    if errors:
        preview = "; ".join(errors[:3])
        more = f" (+{len(errors) - 3} more)" if len(errors) > 3 else ""
        flash(f"Skipped {len(errors)} row(s): {preview}{more}", "error")

    return redirect(url_for("students.students_page"))


@students_bp.route("/students/csv-template")
@login_required
def download_csv_template():
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["Name", "Roll_Number", "Phone", "Email", "Course", "Batch"])
    writer.writerow(
        ["Elena Rostova", "WEB-2026-099", "+1-555-0199", "elena@example.edu", "WEB101", "Morning 10:00 AM"]
    )
    out = io.BytesIO(buf.getvalue().encode("utf-8-sig"))
    out.seek(0)
    return send_file(
        out,
        as_attachment=True,
        download_name="student_bulk_upload_template.csv",
        mimetype="text/csv; charset=utf-8",
    )


@students_bp.route("/students/id-cards")
@login_required
def id_cards_page():
    user = get_current_user()
    course_id = request.args.get("course_id", type=int)
    batch_id = request.args.get("batch_id", type=int)
    ids_param = request.args.get("ids", "").strip()

    query = (
        db.session.query(Student)
        .options(joinedload(Student.course), joinedload(Student.batch))
        .filter_by(is_active=True)
    )
    if user and user.is_teacher:
        if user.assigned_batch_id:
            batch_id = user.assigned_batch_id
            course_id = user.assigned_course_id or course_id
            query = query.filter(Student.batch_id == user.assigned_batch_id)
        elif user.assigned_course_id:
            course_id = user.assigned_course_id
            query = query.filter(Student.course_id == user.assigned_course_id)

    if ids_param:
        id_list = [int(x) for x in ids_param.split(",") if x.strip().isdigit()]
        if id_list:
            query = query.filter(Student.id.in_(id_list))
    else:
        if course_id:
            query = query.filter_by(course_id=course_id)
        if batch_id:
            query = query.filter_by(batch_id=batch_id)

    students = query.order_by(Student.full_name.asc()).all()
    course_q = db.session.query(Course).filter_by(is_archived=False)
    batch_q = db.session.query(Batch).filter_by(is_archived=False)
    if user and user.is_teacher:
        if user.assigned_batch_id:
            batch_q = batch_q.filter(Batch.id == user.assigned_batch_id)
            if user.assigned_course_id:
                course_q = course_q.filter(Course.id == user.assigned_course_id)
        elif user.assigned_course_id:
            course_q = course_q.filter(Course.id == user.assigned_course_id)
            batch_q = batch_q.filter(Batch.course_id == user.assigned_course_id)
    courses = course_q.order_by(Course.name).all()
    batches = batch_q.order_by(Batch.start_time).all()

    return render_template(
        "id_cards.html",
        active_page="students",
        students=students,
        courses=courses,
        batches=batches,
        selected_course_id=course_id,
        selected_batch_id=batch_id,
    )
