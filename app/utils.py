import csv
import io
import mimetypes
import os
import re
import secrets
import string
import time as pytime
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from flask import current_app
from sqlalchemy.orm import joinedload
from werkzeug.utils import secure_filename

from app.models import (
    ActivityLog,
    AttendanceRecord,
    Batch,
    Course,
    Holiday,
    InstituteSetting,
    MediaAsset,
    Student,
    db,
)

ALLOWED_PHOTO_EXTENSIONS = {"png", "jpg", "jpeg", "webp", "gif"}
_SETTINGS_CACHE: tuple[float, SimpleNamespace] | None = None


def invalidate_settings_cache():
    global _SETTINGS_CACHE
    _SETTINGS_CACHE = None


def now_local() -> datetime:
    """Return naive local datetime in APP_TIMEZONE (default Asia/Kolkata) so Vercel UTC servers match local class timings."""
    tz_name = os.environ.get("APP_TIMEZONE", "Asia/Kolkata").strip() or "Asia/Kolkata"
    try:
        return datetime.now(ZoneInfo(tz_name)).replace(tzinfo=None)
    except ZoneInfoNotFoundError:
        return datetime.now()


def today_local() -> date:
    return now_local().date()


def get_settings() -> InstituteSetting:
    setting = db.session.query(InstituteSetting).first()
    if not setting:
        setting = InstituteSetting(
            institute_name="WCSC Attendance Manager",
            institute_tagline="World Class Skill Centre · ITI Campus, Jail Road",
            logo_filename="wcsc_logo.jpg",
            low_attendance_threshold=75,
            duplicate_cooldown_seconds=60,
        )
        db.session.add(setting)
        db.session.commit()
    return setting


def get_settings_snapshot() -> SimpleNamespace:
    """Return a cached read-only settings object for templates to avoid extra DB queries per page."""
    global _SETTINGS_CACHE
    now_ts = pytime.monotonic()
    if not current_app.testing and _SETTINGS_CACHE is not None:
        ts, snap = _SETTINGS_CACHE
        if now_ts - ts < 15.0:
            return snap

    setting = get_settings()
    snap = SimpleNamespace(
        id=setting.id,
        institute_name=setting.institute_name,
        institute_tagline=setting.institute_tagline,
        logo_filename=setting.logo_filename,
        low_attendance_threshold=setting.low_attendance_threshold,
        duplicate_cooldown_seconds=setting.duplicate_cooldown_seconds,
    )
    if not current_app.testing:
        _SETTINGS_CACHE = (now_ts, snap)
    return snap


def log_activity(action: str, entity_type: str, entity_id, details: str, actor: str = "Admin"):
    entry = ActivityLog(
        action=action,
        entity_type=entity_type,
        entity_id=entity_id,
        details=details,
        actor=actor,
    )
    db.session.add(entry)


def generate_student_code(prefix: str = "STU") -> str:
    """Generate a unique Code128-compatible alphanumeric student barcode ID."""
    year_part = datetime.now().strftime("%y")
    existing_count = db.session.query(Student).count()
    seq = existing_count + 1
    for _ in range(50):
        candidate = f"{prefix}{year_part}{seq:03d}"
        if not db.session.query(Student.id).filter_by(student_code=candidate).first():
            return candidate
        seq += 1

    # Fallback random alphanumeric code
    alphabet = string.ascii_uppercase + string.digits
    while True:
        suffix = "".join(secrets.choice(alphabet) for _ in range(5))
        candidate = f"{prefix}{year_part}{suffix}"
        if not db.session.query(Student.id).filter_by(student_code=candidate).first():
            return candidate


def generate_roll_number(course_code: str) -> str:
    clean_code = re.sub(r"[^A-Z0-9]", "", (course_code or "GEN").upper())[:6] or "GEN"
    year_part = datetime.now().strftime("%Y")
    seq = db.session.query(Student).count() + 1
    while True:
        candidate = f"{clean_code}-{year_part}-{seq:03d}"
        if not db.session.query(Student.id).filter_by(roll_number=candidate).first():
            return candidate
        seq += 1


def allowed_photo_file(filename: str) -> bool:
    return "." in filename and filename.rsplit(".", 1)[1].lower() in ALLOWED_PHOTO_EXTENSIONS


def save_student_photo(file_storage, upload_folder: str) -> str | None:
    if not file_storage or not file_storage.filename:
        return None
    if not allowed_photo_file(file_storage.filename):
        raise ValueError("Unsupported image format. Use PNG, JPG, JPEG, WEBP, or GIF.")

    raw_bytes = file_storage.read()
    if not raw_bytes:
        return None

    ext = secure_filename(file_storage.filename).rsplit(".", 1)[1].lower()
    filename = f"stu_{secrets.token_hex(8)}.{ext}"
    mime_type = file_storage.mimetype or mimetypes.guess_type(filename)[0] or "image/png"

    # Persist in DB so uploaded logos & photos survive Vercel cold starts/stateless lambdas
    db.session.add(MediaAsset(filename=filename, mime_type=mime_type, data=raw_bytes))

    # Also write to local/tmp upload directory as a filesystem cache
    try:
        os.makedirs(upload_folder, exist_ok=True)
        with open(os.path.join(upload_folder, filename), "wb") as fp:
            fp.write(raw_bytes)
    except OSError:
        pass

    return filename


def get_holiday_lookup(start_date: date, end_date: date):
    """
    Return holidays in [start_date, end_date] grouped into:
      global_holidays: dict[date, Holiday]
      course_holidays: dict[tuple[int, date], Holiday]
    """
    holidays = (
        db.session.query(Holiday)
        .filter(Holiday.date >= start_date, Holiday.date <= end_date)
        .all()
    )
    global_holidays = {}
    course_holidays = {}
    for h in holidays:
        if h.course_id is None:
            global_holidays[h.date] = h
        else:
            course_holidays[(h.course_id, h.date)] = h
    return global_holidays, course_holidays


def is_holiday_for_course(target_date: date, course_id: int | None = None) -> Holiday | None:
    q = db.session.query(Holiday).filter(Holiday.date == target_date)
    if course_id is not None:
        h = q.filter((Holiday.course_id == None) | (Holiday.course_id == course_id)).first()
    else:
        h = q.filter(Holiday.course_id == None).first()
    return h


def compute_student_stats(
    records: list[AttendanceRecord],
    course_id: int,
    global_holidays: dict,
    course_holidays: dict,
):
    present = 0
    late = 0
    absent = 0
    leave = 0

    for rec in records:
        if rec.date in global_holidays or (course_id, rec.date) in course_holidays:
            # Holidays do not negatively impact attendance percentages
            continue
        if rec.status == "Present":
            present += 1
        elif rec.status == "Late":
            late += 1
        elif rec.status == "Absent":
            absent += 1
        elif rec.status == "Leave":
            leave += 1

    counted_days = present + late + absent
    attended = present + late
    if counted_days == 0:
        pct = 100.0
    else:
        pct = round((attended / counted_days) * 100, 1)

    return {
        "present": present,
        "late": late,
        "absent": absent,
        "leave": leave,
        "counted_days": counted_days,
        "attended": attended,
        "percentage": pct,
        "has_records": counted_days > 0,
    }


def get_low_attendance_students(
    threshold: int = 75,
    days_back: int = 90,
    course_id: int | None = None,
    batch_id: int | None = None,
    preloaded_students=None,
    preloaded_holidays: tuple[dict, dict] | None = None,
    preloaded_records=None,
):
    if preloaded_students is not None:
        students = preloaded_students
    else:
        student_q = (
            db.session.query(Student)
            .options(joinedload(Student.course), joinedload(Student.batch))
            .filter(Student.is_active == True)
        )
        if course_id is not None:
            student_q = student_q.filter(Student.course_id == course_id)
        if batch_id is not None:
            student_q = student_q.filter(Student.batch_id == batch_id)
        students = student_q.order_by(Student.full_name.asc()).all()
    if not students:
        return []

    end_d = today_local()
    start_d = end_d - timedelta(days=days_back)
    if preloaded_holidays is not None:
        global_holidays, course_holidays = preloaded_holidays
    else:
        global_holidays, course_holidays = get_holiday_lookup(start_d, end_d)

    if preloaded_records is not None:
        records = [r for r in preloaded_records if start_d <= r.date <= end_d]
    else:
        student_ids = [s.id for s in students]
        records = (
            db.session.query(AttendanceRecord)
            .filter(
                AttendanceRecord.student_id.in_(student_ids),
                AttendanceRecord.date >= start_d,
                AttendanceRecord.date <= end_d,
            )
            .all()
        )
    by_student = {}
    for r in records:
        by_student.setdefault(r.student_id, []).append(r)

    alerts = []
    for s in students:
        stats = compute_student_stats(
            by_student.get(s.id, []), s.course_id, global_holidays, course_holidays
        )
        if stats["has_records"] and stats["percentage"] < threshold:
            alerts.append(
                {
                    "student": s,
                    "stats": stats,
                }
            )
    alerts.sort(key=lambda item: item["stats"]["percentage"])
    return alerts


def build_attendance_matrix(
    course_id: int | None = None,
    batch_id: int | None = None,
    start_date: date | None = None,
    end_date: date | None = None,
):
    if end_date is None:
        end_date = today_local()
    if start_date is None:
        start_date = end_date.replace(day=1)
    if start_date > end_date:
        start_date, end_date = end_date, start_date

    # Cap huge accidental ranges cleanly at 62 days for UI matrix performance
    if (end_date - start_date).days > 62:
        start_date = end_date - timedelta(days=62)

    dates = []
    cur = start_date
    while cur <= end_date:
        dates.append(cur)
        cur += timedelta(days=1)

    student_q = (
        db.session.query(Student)
        .options(joinedload(Student.course), joinedload(Student.batch))
        .filter(Student.is_active == True)
    )
    if course_id:
        student_q = student_q.filter(Student.course_id == course_id)
    if batch_id:
        student_q = student_q.filter(Student.batch_id == batch_id)
    students = student_q.order_by(Student.full_name.asc()).all()

    student_ids = [s.id for s in students]
    records = []
    if student_ids:
        records = (
            db.session.query(AttendanceRecord)
            .filter(
                AttendanceRecord.student_id.in_(student_ids),
                AttendanceRecord.date >= start_date,
                AttendanceRecord.date <= end_date,
            )
            .all()
        )

    rec_map = {(r.student_id, r.date): r for r in records}
    records_by_student = {}
    for r in records:
        records_by_student.setdefault(r.student_id, []).append(r)

    global_holidays, course_holidays = get_holiday_lookup(start_date, end_date)

    status_code_map = {
        "Present": "P",
        "Absent": "A",
        "Late": "L",
        "Leave": "LV",
    }

    rows = []
    for s in students:
        cells = []
        for d in dates:
            hol = global_holidays.get(d) or course_holidays.get((s.course_id, d))
            rec = rec_map.get((s.id, d))
            if hol:
                cells.append({"code": "H", "title": f"Holiday: {hol.title}", "status": "Holiday"})
            elif rec:
                code = status_code_map.get(rec.status, "-")
                time_str = rec.check_in_time.strftime("%I:%M %p") if rec.check_in_time else ""
                title = f"{rec.status}" + (f" ({time_str})" if time_str else "")
                cells.append({"code": code, "title": title, "status": rec.status})
            else:
                cells.append({"code": "-", "title": "No record", "status": "None"})

        stats = compute_student_stats(
            records_by_student.get(s.id, []), s.course_id, global_holidays, course_holidays
        )
        rows.append(
            {
                "student": s,
                "cells": cells,
                "stats": stats,
            }
        )

    return {
        "start_date": start_date,
        "end_date": end_date,
        "dates": dates,
        "rows": rows,
        "global_holidays": global_holidays,
        "course_holidays": course_holidays,
    }


def export_matrix_to_excel(matrix_data: dict, institute_name: str, filter_label: str = "All"):
    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
    from openpyxl.utils import get_column_letter

    wb = Workbook()
    ws = wb.active
    ws.title = "Attendance Matrix"

    dates = matrix_data["dates"]
    rows = matrix_data["rows"]
    total_cols = 4 + len(dates) + 5  # ID, Name, Course/Batch, Roll + dates + P, L, A, LV, %

    # Styles
    header_fill = PatternFill(start_color="1E293B", end_color="1E293B", fill_type="solid")
    sub_fill = PatternFill(start_color="F1F5F9", end_color="F1F5F9", fill_type="solid")
    header_font = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    title_font = Font(name="Calibri", size=15, bold=True, color="0F172A")
    meta_font = Font(name="Calibri", size=10, color="475569")
    bold_font = Font(name="Calibri", size=10, bold=True, color="0F172A")
    thin_border = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )

    status_styles = {
        "P": (
            PatternFill(start_color="DCFCE7", end_color="DCFCE7", fill_type="solid"),
            Font(name="Calibri", size=10, bold=True, color="166534"),
        ),
        "L": (
            PatternFill(start_color="FEF9C3", end_color="FEF9C3", fill_type="solid"),
            Font(name="Calibri", size=10, bold=True, color="854D0E"),
        ),
        "A": (
            PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid"),
            Font(name="Calibri", size=10, bold=True, color="991B1B"),
        ),
        "LV": (
            PatternFill(start_color="DBEAFE", end_color="DBEAFE", fill_type="solid"),
            Font(name="Calibri", size=10, bold=True, color="1E40AF"),
        ),
        "H": (
            PatternFill(start_color="F3E8FF", end_color="F3E8FF", fill_type="solid"),
            Font(name="Calibri", size=10, bold=True, color="6B21A8"),
        ),
    }

    # Title rows
    ws.merge_cells(start_row=1, start_column=1, end_row=1, end_column=max(total_cols, 8))
    ws.cell(row=1, column=1, value=f"{institute_name} — Attendance Report").font = title_font
    ws.row_dimensions[1].height = 26

    ws.merge_cells(start_row=2, start_column=1, end_row=2, end_column=max(total_cols, 8))
    ws.cell(
        row=2,
        column=1,
        value=(
            f"Scope: {filter_label} | Period: {matrix_data['start_date'].isoformat()} to "
            f"{matrix_data['end_date'].isoformat()} | Legend: P=Present, L=Late, A=Absent, LV=Leave, H=Holiday"
        ),
    ).font = meta_font
    ws.row_dimensions[2].height = 18

    # Header row
    headers = ["Barcode ID", "Roll No", "Student Name", "Course / Batch"]
    headers += [d.strftime("%d %b") for d in dates]
    headers += ["Present", "Late", "Absent", "Leave", "Attendance %"]

    header_row = 4
    ws.row_dimensions[header_row].height = 24
    for col_idx, text in enumerate(headers, start=1):
        cell = ws.cell(row=header_row, column=col_idx, value=text)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal="center" if col_idx > 4 else "left", vertical="center")
        cell.border = thin_border

    # Data rows
    for r_idx, row in enumerate(rows, start=header_row + 1):
        s = row["student"]
        stats = row["stats"]
        ws.row_dimensions[r_idx].height = 20

        base_vals = [
            s.student_code,
            s.roll_number,
            s.full_name,
            f"{s.course.code if s.course else ''} / {s.batch.name if s.batch else ''}",
        ]
        for col_idx, val in enumerate(base_vals, start=1):
            c = ws.cell(row=r_idx, column=col_idx, value=val)
            c.border = thin_border
            c.alignment = Alignment(horizontal="left", vertical="center")
            if r_idx % 2 == 1:
                c.fill = sub_fill

        col_cursor = 5
        for cell_data in row["cells"]:
            code = cell_data["code"]
            c = ws.cell(row=r_idx, column=col_cursor, value=code)
            c.border = thin_border
            c.alignment = Alignment(horizontal="center", vertical="center")
            if code in status_styles:
                c.fill, c.font = status_styles[code]
            col_cursor += 1

        summary_vals = [
            stats["present"],
            stats["late"],
            stats["absent"],
            stats["leave"],
            stats["percentage"] / 100.0,
        ]
        for offset, val in enumerate(summary_vals):
            c = ws.cell(row=r_idx, column=col_cursor + offset, value=val)
            c.border = thin_border
            c.alignment = Alignment(horizontal="center", vertical="center")
            if offset == 4:
                c.number_format = "0.0%"
                c.font = bold_font
                if stats["has_records"] and stats["percentage"] < 75:
                    c.fill = PatternFill(start_color="FEE2E2", end_color="FEE2E2", fill_type="solid")
                    c.font = Font(name="Calibri", size=10, bold=True, color="991B1B")

    # Auto column widths
    ws.column_dimensions["A"].width = 14
    ws.column_dimensions["B"].width = 16
    ws.column_dimensions["C"].width = 24
    ws.column_dimensions["D"].width = 26
    for i in range(len(dates)):
        ws.column_dimensions[get_column_letter(5 + i)].width = 7.5
    for offset in range(5):
        ws.column_dimensions[get_column_letter(5 + len(dates) + offset)].width = 11

    ws.freeze_panes = "E5"

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    return output


def export_matrix_to_csv(matrix_data: dict) -> io.BytesIO:
    string_io = io.StringIO()
    writer = csv.writer(string_io)

    dates = matrix_data["dates"]
    headers = ["Barcode ID", "Roll No", "Student Name", "Course", "Batch"]
    headers += [d.isoformat() for d in dates]
    headers += ["Present", "Late", "Absent", "Leave", "Attendance %"]
    writer.writerow(headers)

    for row in matrix_data["rows"]:
        s = row["student"]
        stats = row["stats"]
        line = [
            s.student_code,
            s.roll_number,
            s.full_name,
            s.course.name if s.course else "",
            s.batch.name if s.batch else "",
        ]
        line += [cell["code"] for cell in row["cells"]]
        line += [
            stats["present"],
            stats["late"],
            stats["absent"],
            stats["leave"],
            f"{stats['percentage']}%",
        ]
        writer.writerow(line)

    out = io.BytesIO(string_io.getvalue().encode("utf-8-sig"))
    out.seek(0)
    return out


def get_dashboard_trends(course_id: int | None = None, batch_id: int | None = None) -> dict:
    """Compute 12-month bar trend and 7/14/30-day spline trend for attended (Present+Late) students."""
    today = today_local()

    # Build last 12 months (oldest -> current)
    months = []
    y, m = today.year, today.month
    for _ in range(12):
        months.append((y, m))
        m -= 1
        if m == 0:
            m = 12
            y -= 1
    months.reverse()

    first_y, first_m = months[0]
    start_12m = date(first_y, first_m, 1)

    rec_q = db.session.query(AttendanceRecord.date, AttendanceRecord.status).filter(
        AttendanceRecord.date >= start_12m,
        AttendanceRecord.date <= today,
        AttendanceRecord.status.in_(["Present", "Late"]),
    )
    if batch_id is not None:
        rec_q = rec_q.filter(AttendanceRecord.batch_id == batch_id)
    elif course_id is not None:
        rec_q = rec_q.filter(AttendanceRecord.course_id == course_id)

    rows = rec_q.all()

    monthly_counts = {(yr, mo): 0 for yr, mo in months}
    daily_counts = {}
    for rec_date, _status in rows:
        key_m = (rec_date.year, rec_date.month)
        if key_m in monthly_counts:
            monthly_counts[key_m] += 1
        daily_counts[rec_date] = daily_counts.get(rec_date, 0) + 1

    monthly_labels = [date(yr, mo, 1).strftime("%b %Y") for yr, mo in months]
    monthly_values = [monthly_counts[(yr, mo)] for yr, mo in months]

    daily_sets = {}
    for span in (7, 14, 30):
        d_labels = []
        d_values = []
        for offset in range(span - 1, -1, -1):
            d = today - timedelta(days=offset)
            d_labels.append(f"{d.day} {d.strftime('%b')}")
            d_values.append(daily_counts.get(d, 0))
        daily_sets[str(span)] = {"labels": d_labels, "values": d_values}

    return {
        "monthly": {"labels": monthly_labels, "values": monthly_values},
        "daily": daily_sets,
    }
