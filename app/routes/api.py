import json
import os
from datetime import date, datetime
from flask import Blueprint, current_app, jsonify, request, send_file
from sqlalchemy.orm import joinedload

from app.auth import admin_required, get_current_user, login_required
from app.models import (
    ActivityLog,
    AttendanceRecord,
    Batch,
    Course,
    Holiday,
    Student,
    db,
)
from app.utils import get_settings, is_holiday_for_course, log_activity, now_local, today_local

api_bp = Blueprint("api", __name__)


@api_bp.route("/scan", methods=["POST"])
@login_required
def scan_barcode():
    data = request.get_json(silent=True) or {}
    raw_code = (data.get("barcode") or "").strip().upper()
    selected_batch_id = data.get("batch_id")
    if selected_batch_id not in (None, "", 0, "0"):
        try:
            selected_batch_id = int(selected_batch_id)
        except (TypeError, ValueError):
            selected_batch_id = None
    else:
        selected_batch_id = None

    source = (data.get("source") or "barcode_usb").strip()
    strict_timing = bool(data.get("strict_timing", False))

    scan_ts = data.get("scan_timestamp")
    if scan_ts:
        try:
            now_dt = datetime.fromisoformat(scan_ts)
        except ValueError:
            now_dt = now_local()
    else:
        now_dt = now_local()

    if not raw_code:
        return jsonify({"ok": False, "outcome": "error", "code": "EMPTY", "message": "Empty barcode value."}), 400

    student = (
        db.session.query(Student)
        .options(joinedload(Student.course), joinedload(Student.batch))
        .filter((Student.student_code == raw_code) | (Student.roll_number == raw_code))
        .first()
    )
    if not student:
        return (
            jsonify(
                {
                    "ok": False,
                    "outcome": "error",
                    "code": "INVALID_BARCODE",
                    "message": f"Invalid barcode '{raw_code}': No matching student found.",
                }
            ),
            404,
        )

    if strict_timing and not student.is_active:
        return (
            jsonify(
                {
                    "ok": False,
                    "outcome": "error",
                    "code": "INACTIVE_STUDENT",
                    "message": f"Student {student.full_name} ({student.student_code}) is inactive/archived.",
                    "student": student.to_dict(),
                }
            ),
            403,
        )

    if strict_timing and (student.course.is_archived or student.batch.is_archived):
        return (
            jsonify(
                {
                    "ok": False,
                    "outcome": "error",
                    "code": "ARCHIVED_BATCH",
                    "message": f"Course or batch for {student.full_name} is archived.",
                    "student": student.to_dict(),
                }
            ),
            400,
        )

    current_user = get_current_user()
    if current_user and not current_user.can_access_student(student):
        return (
            jsonify(
                {
                    "ok": False,
                    "outcome": "error",
                    "code": "WRONG_CLASS",
                    "message": (
                        f"Access denied: {student.full_name} belongs to "
                        f"{student.course.name} · {student.batch.name}, not your assigned class."
                    ),
                    "student": student.to_dict(),
                }
            ),
            403,
        )

    if strict_timing and selected_batch_id and student.batch_id != selected_batch_id:
        selected_batch = db.session.get(Batch, selected_batch_id)
        sel_name = selected_batch.name if selected_batch else f"Batch #{selected_batch_id}"
        return (
            jsonify(
                {
                    "ok": False,
                    "outcome": "error",
                    "code": "WRONG_BATCH",
                    "message": (
                        f"Wrong batch: {student.full_name} is enrolled in "
                        f"{student.batch.name}, not {sel_name}."
                    ),
                    "student": student.to_dict(),
                }
            ),
            409,
        )

    scan_date = now_dt.date()

    # Check existing record today
    existing = (
        db.session.query(AttendanceRecord)
        .filter_by(student_id=student.id, date=scan_date)
        .first()
    )
    if existing:
        if strict_timing and existing.check_in_time:
            settings = get_settings()
            elapsed = abs((now_dt - existing.check_in_time).total_seconds())
            if elapsed < settings.duplicate_cooldown_seconds:
                remaining = int(settings.duplicate_cooldown_seconds - elapsed)
                return (
                    jsonify(
                        {
                            "ok": False,
                            "outcome": "error",
                            "code": "DUPLICATE_COOLDOWN",
                            "message": (
                                f"Duplicate scan blocked for {student.full_name}. "
                                f"Already marked {existing.status} ({remaining}s cooldown remaining)."
                            ),
                            "student": student.to_dict(),
                            "record": existing.to_dict(),
                        }
                    ),
                    429,
                )

        if existing.status in ("Present", "Late"):
            time_str = existing.check_in_time.strftime("%I:%M %p") if existing.check_in_time else "earlier"
            if strict_timing:
                return (
                    jsonify(
                        {
                            "ok": False,
                            "outcome": "error",
                            "code": "ALREADY_MARKED",
                            "message": f"{student.full_name} is already marked {existing.status} today at {time_str}.",
                            "student": student.to_dict(),
                            "record": existing.to_dict(),
                        }
                    ),
                    409,
                )
            return jsonify(
                {
                    "ok": True,
                    "outcome": "late" if existing.status == "Late" else "present",
                    "already_scanned": True,
                    "status": existing.status,
                    "message": f"{student.full_name} already scanned at {time_str}",
                    "student": student.to_dict(),
                    "record": existing.to_dict(),
                }
            )
        if existing.status == "Leave" and strict_timing:
            return (
                jsonify(
                    {
                        "ok": False,
                        "outcome": "error",
                        "code": "ON_LEAVE",
                        "message": f"{student.full_name} is marked on Approved Leave today.",
                        "student": student.to_dict(),
                        "record": existing.to_dict(),
                    }
                ),
                409,
            )

    if strict_timing:
        holiday = is_holiday_for_course(scan_date, student.course_id)
        if holiday:
            return (
                jsonify(
                    {
                        "ok": False,
                        "outcome": "error",
                        "code": "HOLIDAY",
                        "message": f"Holiday today ({holiday.title}) — regular scanning is paused.",
                        "student": student.to_dict(),
                    }
                ),
                400,
            )

        ok, status_or_err, detail_msg = student.batch.evaluate_scan_datetime(
            now_dt, strict_timing=True
        )
        if not ok:
            return (
                jsonify(
                    {
                        "ok": False,
                        "outcome": "error",
                        "code": status_or_err,
                        "message": detail_msg,
                        "student": student.to_dict(),
                    }
                ),
                400,
            )
    else:
        # Live scanner accepts any active student barcode and records exact scan time
        status_or_err = "Present"
        detail_msg = f"Scanned at {now_dt.strftime('%I:%M:%S %p')}"

    if existing and existing.status in ("Absent", "Leave"):
        existing.status = status_or_err
        existing.check_in_time = now_dt
        existing.source = source
        existing.notes = detail_msg
        record = existing
    else:
        record = AttendanceRecord(
            student_id=student.id,
            course_id=student.course_id,
            batch_id=student.batch_id,
            date=scan_date,
            status=status_or_err,
            check_in_time=now_dt,
            source=source,
            notes=detail_msg,
        )
        db.session.add(record)

    db.session.commit()

    outcome = "late" if status_or_err == "Late" else "present"
    return jsonify(
        {
            "ok": True,
            "outcome": outcome,
            "status": status_or_err,
            "message": f"{student.full_name} marked {status_or_err} ({detail_msg})",
            "student": student.to_dict(),
            "record": record.to_dict(),
        }
    )


@api_bp.route("/attendance/manual", methods=["POST"])
@login_required
def manual_attendance():
    data = request.get_json(silent=True) or request.form
    student_id = data.get("student_id")
    status = (data.get("status") or "").strip()
    date_str = (data.get("date") or today_local().isoformat()).strip()
    notes = (data.get("notes") or "").strip()

    if status not in ("Present", "Late", "Absent", "Leave"):
        return jsonify({"ok": False, "message": "Invalid status. Use Present, Late, Absent, or Leave."}), 400

    try:
        student_id = int(student_id)
        target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return jsonify({"ok": False, "message": "Invalid student_id or date."}), 400

    student = db.session.get(Student, student_id)
    if not student:
        return jsonify({"ok": False, "message": "Student not found."}), 404

    current_user = get_current_user()
    if current_user and not current_user.can_access_student(student):
        return jsonify({"ok": False, "message": "You can only mark attendance for your own assigned class."}), 403

    record = (
        db.session.query(AttendanceRecord)
        .filter_by(student_id=student.id, date=target_date)
        .first()
    )
    prev_status = record.status if record else "Unmarked"
    now_dt = now_local()

    if record:
        record.status = status
        record.source = "manual"
        if status in ("Present", "Late") and not record.check_in_time:
            record.check_in_time = now_dt
        elif status in ("Absent", "Leave"):
            record.check_in_time = None
        if notes:
            record.notes = notes
    else:
        record = AttendanceRecord(
            student_id=student.id,
            course_id=student.course_id,
            batch_id=student.batch_id,
            date=target_date,
            status=status,
            check_in_time=now_dt if status in ("Present", "Late") else None,
            source="manual",
            notes=notes,
        )
        db.session.add(record)

    log_activity(
        "MANUAL_OVERRIDE",
        "AttendanceRecord",
        student.id,
        f"Manual attendance override for {student.full_name} on {target_date.isoformat()}: {prev_status} -> {status}",
        actor=current_user.username if current_user else "Admin",
    )
    db.session.commit()

    return jsonify(
        {
            "ok": True,
            "message": f"{student.full_name} marked {status} for {target_date.isoformat()}.",
            "record": record.to_dict(),
        }
    )


@api_bp.route("/attendance/mark-remaining-absent", methods=["POST"])
@login_required
def mark_remaining_absent():
    data = request.get_json(silent=True) or request.form
    batch_id = data.get("batch_id")
    date_str = (data.get("date") or today_local().isoformat()).strip()

    try:
        target_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"ok": False, "message": "Invalid date format."}), 400

    current_user = get_current_user()
    student_q = db.session.query(Student).filter_by(is_active=True)
    batch_label = "All Active Batches"
    if current_user and current_user.is_teacher:
        if current_user.assigned_batch_id:
            if batch_id not in (None, "", 0, "0"):
                try:
                    if int(batch_id) != current_user.assigned_batch_id:
                        return jsonify({"ok": False, "message": "You can only update your own assigned class."}), 403
                except (TypeError, ValueError):
                    return jsonify({"ok": False, "message": "Invalid batch ID."}), 400
            batch_id = current_user.assigned_batch_id
        elif current_user.assigned_course_id:
            student_q = student_q.filter_by(course_id=current_user.assigned_course_id)

    if batch_id not in (None, "", 0, "0"):
        try:
            b_id = int(batch_id)
        except (TypeError, ValueError):
            return jsonify({"ok": False, "message": "Invalid batch ID."}), 400
        batch = db.session.get(Batch, b_id)
        if not batch:
            return jsonify({"ok": False, "message": "Batch not found."}), 404
        if current_user and not current_user.can_access_batch(batch.id, batch.course_id):
            return jsonify({"ok": False, "message": "You can only update your own assigned class."}), 403
        student_q = student_q.filter_by(batch_id=batch.id)
        batch_label = batch.name

    students = student_q.all()
    existing_ids = {
        r.student_id
        for r in db.session.query(AttendanceRecord.student_id)
        .filter(AttendanceRecord.date == target_date)
        .all()
    }

    marked_count = 0
    for s in students:
        if s.id in existing_ids:
            continue
        if is_holiday_for_course(target_date, s.course_id):
            continue
        db.session.add(
            AttendanceRecord(
                student_id=s.id,
                course_id=s.course_id,
                batch_id=s.batch_id,
                date=target_date,
                status="Absent",
                check_in_time=None,
                source="bulk_absent",
                notes="End-of-session auto absent",
            )
        )
        marked_count += 1

    log_activity(
        "MARK_REMAINING_ABSENT",
        "Batch",
        int(batch_id) if batch_id not in (None, "", 0, "0") else None,
        f"Marked {marked_count} unscanned student(s) Absent in {batch_label} for {target_date.isoformat()}",
        actor=current_user.username if current_user else "Admin",
    )
    db.session.commit()

    return jsonify(
        {
            "ok": True,
            "marked_count": marked_count,
            "message": f"Marked {marked_count} unscanned student(s) as Absent in {batch_label}.",
        }
    )


@api_bp.route("/students/search")
@login_required
def search_students():
    q = request.args.get("q", "").strip()
    batch_id = request.args.get("batch_id", type=int)
    current_user = get_current_user()

    query = db.session.query(Student).filter_by(is_active=True)
    if current_user and current_user.is_teacher:
        if current_user.assigned_batch_id:
            query = query.filter_by(batch_id=current_user.assigned_batch_id)
        elif current_user.assigned_course_id:
            query = query.filter_by(course_id=current_user.assigned_course_id)
    if batch_id:
        query = query.filter_by(batch_id=batch_id)
    if q:
        pat = f"%{q}%"
        query = query.filter(
            (Student.full_name.ilike(pat))
            | (Student.student_code.ilike(pat))
            | (Student.roll_number.ilike(pat))
        )

    students = query.order_by(Student.full_name.asc()).limit(12).all()
    return jsonify({"ok": True, "students": [s.to_dict() for s in students]})


@api_bp.route("/holidays", methods=["POST"])
@admin_required
def create_holiday():
    data = request.get_json(silent=True) or request.form
    date_str = (data.get("date") or "").strip()
    title = (data.get("title") or "").strip()
    holiday_type = (data.get("holiday_type") or "Institute Holiday").strip()
    course_id = data.get("course_id")
    description = (data.get("description") or "").strip()

    if not date_str or not title:
        return jsonify({"ok": False, "message": "Date and holiday title are required."}), 400

    try:
        h_date = datetime.strptime(date_str, "%Y-%m-%d").date()
    except ValueError:
        return jsonify({"ok": False, "message": "Invalid date format."}), 400

    c_id = int(course_id) if course_id not in (None, "", "0", 0) else None
    holiday = Holiday(
        date=h_date,
        title=title,
        holiday_type=holiday_type,
        course_id=c_id,
        description=description,
    )
    db.session.add(holiday)
    db.session.flush()
    log_activity("HOLIDAY_ADDED", "Holiday", holiday.id, f"Marked holiday '{title}' on {h_date.isoformat()}")
    db.session.commit()
    return jsonify({"ok": True, "message": f"Holiday '{title}' saved.", "holiday": holiday.to_dict()})


@api_bp.route("/holidays/<int:holiday_id>", methods=["DELETE"])
@admin_required
def delete_holiday(holiday_id):
    holiday = db.session.get(Holiday, holiday_id)
    if not holiday:
        return jsonify({"ok": False, "message": "Holiday not found."}), 404

    title = holiday.title
    h_date = holiday.date.isoformat()
    db.session.delete(holiday)
    log_activity("HOLIDAY_DELETED", "Holiday", holiday_id, f"Removed holiday '{title}' ({h_date})")
    db.session.commit()
    return jsonify({"ok": True, "message": f"Holiday '{title}' removed."})


@api_bp.route("/backup")
@admin_required
def backup_database():
    fmt = request.args.get("format", "sqlite").lower()
    db_uri = current_app.config["SQLALCHEMY_DATABASE_URI"]

    if fmt == "sqlite" and db_uri.startswith("sqlite:///"):
        db_path = db_uri.replace("sqlite:///", "", 1)
        if not os.path.isabs(db_path):
            db_path = os.path.join(current_app.instance_path, db_path)
        if os.path.exists(db_path):
            log_activity("DB_BACKUP", "System", None, "Downloaded SQLite database backup")
            db.session.commit()
            return send_file(
                db_path,
                as_attachment=True,
                download_name=f"attendance_backup_{date.today().isoformat()}.db",
                mimetype="application/x-sqlite3",
            )

    # Universal JSON backup (works for SQLite, MySQL, PostgreSQL)
    payload = {
        "exported_at": datetime.now().isoformat(),
        "courses": [c.to_dict() for c in db.session.query(Course).all()],
        "batches": [b.to_dict() for b in db.session.query(Batch).all()],
        "students": [s.to_dict() for s in db.session.query(Student).all()],
        "holidays": [h.to_dict() for h in db.session.query(Holiday).all()],
        "attendance_records": [r.to_dict() for r in db.session.query(AttendanceRecord).all()],
        "activity_logs": [a.to_dict() for a in db.session.query(ActivityLog).order_by(ActivityLog.created_at.desc()).limit(500).all()],
    }
    log_activity("DB_BACKUP", "System", None, "Downloaded JSON database backup")
    db.session.commit()

    import io

    buf = io.BytesIO(json.dumps(payload, indent=2).encode("utf-8"))
    buf.seek(0)
    return send_file(
        buf,
        as_attachment=True,
        download_name=f"attendance_backup_{date.today().isoformat()}.json",
        mimetype="application/json",
    )
