import io
import os
from datetime import date, datetime, time, timedelta

import openpyxl
import pytest

from app import create_app
from app.models import AttendanceRecord, Batch, Course, Holiday, Student, User, db
from app.seed import seed_database
from app.utils import get_low_attendance_students


@pytest.fixture
def app_instance(tmp_path):
    db_file = tmp_path / "test_attendance.db"
    upload_dir = tmp_path / "uploads"
    app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            "UPLOAD_FOLDER": str(upload_dir),
            "AUTO_SEED": False,
        }
    )
    with app.app_context():
        db.create_all()
        seed_database(force=True)
    return app


def login_as(client, username, password):
    return client.post(
        "/login",
        data={"username": username, "password": password},
        follow_redirects=True,
    )


@pytest.fixture
def client(app_instance):
    with app_instance.test_client() as test_client:
        login_as(test_client, "admin", "admin123")
        yield test_client


def test_auth_required_and_role_permissions(app_instance):
    anon = app_instance.test_client()
    assert anon.get("/").status_code == 302
    assert anon.get("/students").status_code == 302
    assert anon.post("/api/scan", json={"barcode": "STU26001"}).status_code == 401

    # Teacher login
    t_client = app_instance.test_client()
    resp = login_as(t_client, "teacher1", "teacher123")
    assert resp.status_code == 200
    assert b"Teacher" in resp.data

    # Teacher can access scanner, students, attendance, reports
    for path in ["/", "/scanner", "/students", "/students/id-cards", "/attendance", "/reports"]:
        assert t_client.get(path).status_code == 200

    # Teacher cannot access Main Admin pages/actions
    assert t_client.get("/teachers").status_code == 302
    assert t_client.get("/courses").status_code == 302
    assert t_client.get("/api/backup?format=json").status_code == 403

    # Teacher CAN create student IDs and regenerate codes in their OWN assigned class (Morning),
    # CANNOT create in another class, and CANNOT permanently delete students
    with app_instance.app_context():
        morning_batch = db.session.query(Batch).filter_by(name="Morning").first()
        evening_batch = db.session.query(Batch).filter_by(name="Evening").first()
        m_cid, m_bid = morning_batch.course_id, morning_batch.id
        e_cid, e_bid = evening_batch.course_id, evening_batch.id
        morning_stu = db.session.query(Student).filter_by(batch_id=morning_batch.id).first()
        morning_stu_id = morning_stu.id
        morning_stu_roll = morning_stu.roll_number
        evening_stu = db.session.query(Student).filter_by(batch_id=evening_batch.id).first()
        evening_stu_id = evening_stu.id
        evening_stu_roll = evening_stu.roll_number
        evening_stu_code = evening_stu.student_code

    r_trainer_create = t_client.post(
        "/students/create",
        data={"full_name": "Trainer Created Kid", "job_role": "Tailor", "course_id": str(m_cid), "batch_id": str(m_bid)},
        follow_redirects=True,
    )
    assert r_trainer_create.status_code == 200
    assert b"Trainer Created Kid" in r_trainer_create.data

    r_trainer_other = t_client.post(
        "/students/create",
        data={"full_name": "Wrong Class Kid", "course_id": str(e_cid), "batch_id": str(e_bid)},
        follow_redirects=True,
    )
    assert b"own assigned class" in r_trainer_other.data

    r_regen = t_client.post(f"/students/{morning_stu_id}/regenerate-code", follow_redirects=True)
    assert r_regen.status_code == 200
    assert b"New code" in r_regen.data
    assert t_client.post(f"/students/{morning_stu_id}/delete").status_code == 302

    # Teacher CAN edit a student in their OWN assigned class (Morning)
    r_own_edit = t_client.post(
        f"/students/{morning_stu_id}/edit",
        data={
            "full_name": "Aarav Sharma Updated",
            "roll_number": morning_stu_roll,
            "phone": "+1-555-7777",
            "course_id": str(m_cid),
            "batch_id": str(m_bid),
        },
        follow_redirects=True,
    )
    assert r_own_edit.status_code == 200
    assert b"Aarav Sharma Updated" in r_own_edit.data

    # Teacher CANNOT edit or scan a student in ANOTHER class (Evening)
    r_cross_edit = t_client.post(
        f"/students/{evening_stu_id}/edit",
        data={"full_name": "Hack", "roll_number": evening_stu_roll},
        follow_redirects=True,
    )
    assert b"own assigned class" in r_cross_edit.data

    r_cross_scan = t_client.post("/api/scan", json={"barcode": evening_stu_code, "strict_timing": False})
    assert r_cross_scan.status_code == 403
    assert r_cross_scan.get_json()["code"] == "WRONG_CLASS"


def test_main_admin_create_and_delete_teacher_id_and_company_logo(app_instance):
    admin_client = app_instance.test_client()
    login_as(admin_client, "admin", "admin123")

    # Main admin uploads a company logo and verifies it appears on the Home Login page
    fake_png = io.BytesIO(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR")
    r_logo = admin_client.post(
        "/settings",
        data={"institute_name": "Manav Tech", "logo": (fake_png, "logo.png"), "next": "/"},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert r_logo.status_code == 200
    assert b"Manav Tech" in r_logo.data

    anon = app_instance.test_client()
    login_html = anon.get("/login").data
    assert b"Manav Tech" in login_html
    assert b"/static/uploads/stu_" in login_html

    # Simulate Vercel cold-start where /tmp/uploads disk cache is wiped:
    # logo must still serve from DB MediaAsset!
    with app_instance.app_context():
        from app.utils import get_settings
        logo_name = get_settings().logo_filename
        disk_path = os.path.join(app_instance.config["UPLOAD_FOLDER"], logo_name)
        if os.path.exists(disk_path):
            os.remove(disk_path)
    img_resp = anon.get(f"/static/uploads/{logo_name}")
    assert img_resp.status_code == 200
    assert img_resp.data.startswith(b"\x89PNG")

    with app_instance.app_context():
        evening_batch = db.session.query(Batch).filter_by(name="Evening").first()
        e_bid = evening_batch.id
        e_cid = evening_batch.course_id
        evening_stu = db.session.query(Student).filter_by(batch_id=e_bid).first()
        evening_stu_code = evening_stu.student_code

    # Main admin creates a trainer ID assigned to Evening class
    r_create = admin_client.post(
        "/teachers/create",
        data={
            "full_name": "Anjali Sharma",
            "username": "t_anjali",
            "password": "pass1234",
            "assigned_batch_id": str(e_bid),
        },
        follow_redirects=True,
    )
    assert r_create.status_code == 200
    assert b"Anjali Sharma" in r_create.data

    # New trainer logs in and scans their Evening student cleanly
    t_client = app_instance.test_client()
    r_login = login_as(t_client, "t_anjali", "pass1234")
    assert r_login.status_code == 200
    assert b"Teacher Dashboard" in r_login.data

    r_scan = t_client.post("/api/scan", json={"barcode": evening_stu_code, "strict_timing": False})
    assert r_scan.status_code == 200
    assert r_scan.get_json()["ok"] is True

    with app_instance.app_context():
        anjali = db.session.query(User).filter_by(username="t_anjali").first()
        anjali_id = anjali.id

    # Main admin deletes trainer ID
    r_del = admin_client.post(f"/teachers/{anjali_id}/delete", follow_redirects=True)
    assert r_del.status_code == 200
    with app_instance.app_context():
        assert db.session.get(User, anjali_id) is None


def test_seeded_counts_and_pages_render(client):
    with client.application.app_context():
        assert db.session.query(Course).count() == 2
        assert db.session.query(Batch).count() == 2
        assert {b.name for b in db.session.query(Batch).all()} == {"Morning", "Evening"}
        assert db.session.query(Student).count() == 15
        assert db.session.query(User).filter_by(role="admin").count() == 1

    for path in [
        "/",
        "/scanner",
        "/students",
        "/students/id-cards",
        "/teachers",
        "/courses",
        "/attendance",
        "/reports",
    ]:
        resp = client.get(path)
        assert resp.status_code == 200, f"GET {path} returned {resp.status_code}"


def test_course_and_batch_crud_and_safe_archive(client):
    resp = client.post(
        "/courses/create",
        data={"name": "Cloud DevOps", "code": "CLD401", "duration_weeks": "10", "description": "Docker & K8s"},
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Cloud DevOps" in resp.data

    with client.application.app_context():
        course = db.session.query(Course).filter_by(code="CLD401").first()
        assert course is not None
        course_id = course.id

    resp = client.post(
        "/batches/create",
        data={
            "course_id": str(course_id),
            "name": "Weekend 11:00 AM",
            "start_time": "11:00",
            "end_time": "13:00",
            "grace_minutes": "15",
            "early_window_minutes": "30",
            "class_days": ["Sat", "Sun"],
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Weekend 11:00 AM" in resp.data

    with client.application.app_context():
        before_count = db.session.query(AttendanceRecord).count()
        web_course = db.session.query(Course).filter_by(code="WEB101").first()
        web_id = web_course.id

    resp = client.post(f"/courses/{web_id}/toggle-archive", follow_redirects=True)
    assert resp.status_code == 200
    with client.application.app_context():
        assert db.session.get(Course, web_id).is_archived is True
        assert db.session.query(AttendanceRecord).count() == before_count


def test_student_registration_and_bulk_csv(client):
    with client.application.app_context():
        course = db.session.query(Course).filter_by(code="PY201").first()
        batch = db.session.query(Batch).filter_by(course_id=course.id).first()
        c_id, b_id = course.id, batch.id

    resp = client.post(
        "/students/create",
        data={
            "full_name": "Kiran Mehta",
            "email": "kiran@example.edu",
            "phone": "+1-555-9999",
            "course_id": str(c_id),
            "batch_id": str(b_id),
        },
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Kiran Mehta" in resp.data

    csv_content = (
        "Name,Roll_Number,Phone,Email,Course,Batch\n"
        "Elena Rostova,PY-2026-091,+1-555-0191,elena@example.edu,PY201,Evening\n"
        "Marcus Vance,PY-2026-092,+1-555-0192,marcus@example.edu,PY201,Evening\n"
    ).encode("utf-8")

    resp = client.post(
        "/students/bulk-upload",
        data={"csv_file": (io.BytesIO(csv_content), "students.csv")},
        content_type="multipart/form-data",
        follow_redirects=True,
    )
    assert resp.status_code == 200
    assert b"Elena Rostova" in resp.data
    assert b"Marcus Vance" in resp.data

    with client.application.app_context():
        elena = db.session.query(Student).filter_by(roll_number="PY-2026-091").first()
        assert elena is not None
        assert elena.student_code.startswith("STU")


def test_scanner_edge_cases_present_late_duplicate_wrong_timing_invalid(client):
    with client.application.app_context():
        student = db.session.query(Student).filter_by(student_code="STU26011").first()
        assert student is not None
        d = date.today() + timedelta(days=1)
        while d.weekday() != 0 or db.session.query(Holiday).filter_by(date=d).first():
            d += timedelta(days=1)
        target_monday = d

    r_invalid = client.post("/api/scan", json={"barcode": "DOESNOTEXIST"})
    assert r_invalid.status_code == 404
    assert r_invalid.get_json()["code"] == "INVALID_BARCODE"

    r_early = client.post(
        "/api/scan",
        json={
            "barcode": "STU26011",
            "scan_timestamp": datetime.combine(target_monday, time(9, 0)).isoformat(),
            "strict_timing": True,
        },
    )
    assert r_early.status_code == 400
    assert r_early.get_json()["code"] == "WRONG_TIMING"

    with client.application.app_context():
        morning_batch = db.session.query(Batch).filter_by(name="Morning").first()
        morning_id = morning_batch.id
    r_wrong_batch = client.post(
        "/api/scan",
        json={
            "barcode": "STU26011",
            "batch_id": morning_id,
            "scan_timestamp": datetime.combine(target_monday, time(16, 5)).isoformat(),
            "strict_timing": True,
        },
    )
    assert r_wrong_batch.status_code == 409
    assert r_wrong_batch.get_json()["code"] == "WRONG_BATCH"

    r_present = client.post(
        "/api/scan",
        json={
            "barcode": "STU26011",
            "scan_timestamp": datetime.combine(target_monday, time(16, 5)).isoformat(),
            "strict_timing": True,
        },
    )
    assert r_present.status_code == 200
    p_json = r_present.get_json()
    assert p_json["ok"] is True
    assert p_json["outcome"] == "present"
    assert p_json["status"] == "Present"

    r_dup = client.post(
        "/api/scan",
        json={
            "barcode": "STU26011",
            "scan_timestamp": datetime.combine(target_monday, time(16, 5, 10)).isoformat(),
            "strict_timing": True,
        },
    )
    assert r_dup.status_code == 429
    assert r_dup.get_json()["code"] == "DUPLICATE_COOLDOWN"

    # Default live scanner mode (strict_timing omitted/False) NEVER rejects on timing/batch/duplicate
    d_open = target_monday + timedelta(days=2)
    while db.session.query(Holiday).filter_by(date=d_open).first():
        d_open += timedelta(days=1)
    r_open = client.post(
        "/api/scan",
        json={
            "barcode": "STU26011",
            "batch_id": morning_id,
            "scan_timestamp": datetime.combine(d_open, time(21, 15, 30)).isoformat(),
        },
    )
    assert r_open.status_code == 200
    open_json = r_open.get_json()
    assert open_json["ok"] is True
    assert open_json["status"] == "Present"
    assert open_json["record"]["check_in_time"] == "09:15:30 PM"

    r_rescan = client.post(
        "/api/scan",
        json={
            "barcode": "STU26011",
            "scan_timestamp": datetime.combine(d_open, time(21, 15, 45)).isoformat(),
        },
    )
    assert r_rescan.status_code == 200
    assert r_rescan.get_json()["ok"] is True
    assert r_rescan.get_json()["already_scanned"] is True

    r_late = client.post(
        "/api/scan",
        json={
            "barcode": "STU26012",
            "scan_timestamp": datetime.combine(target_monday, time(16, 25)).isoformat(),
            "strict_timing": True,
        },
    )
    assert r_late.status_code == 200
    l_json = r_late.get_json()
    assert l_json["ok"] is True
    assert l_json["outcome"] == "late"
    assert l_json["status"] == "Late"

    with client.application.app_context():
        evening_batch = db.session.query(Batch).filter_by(name="Evening").first()
        evening_id = evening_batch.id

    r_bulk = client.post(
        "/api/attendance/mark-remaining-absent",
        json={"batch_id": evening_id, "date": target_monday.isoformat()},
    )
    assert r_bulk.status_code == 200
    assert r_bulk.get_json()["marked_count"] == 5


def test_holidays_do_not_penalize_and_low_attendance_alerts(client):
    with client.application.app_context():
        alerts = get_low_attendance_students(threshold=75)
        alert_codes = {a["student"].student_code for a in alerts}
        assert {"STU26003", "STU26009", "STU26014"}.issubset(alert_codes)

    r_hol = client.post(
        "/api/holidays",
        json={"date": (date.today() + timedelta(days=20)).isoformat(), "title": "Test Holiday", "holiday_type": "Public Holiday"},
    )
    assert r_hol.status_code == 200
    hol_id = r_hol.get_json()["holiday"]["id"]

    r_del = client.delete(f"/api/holidays/{hol_id}")
    assert r_del.status_code == 200


def test_excel_csv_and_backup_exports(client):
    r_xlsx = client.get("/reports/export.xlsx")
    assert r_xlsx.status_code == 200
    wb = openpyxl.load_workbook(io.BytesIO(r_xlsx.data))
    ws = wb["Attendance Matrix"]
    assert "Attendance Report" in str(ws["A1"].value)
    assert ws["A4"].value == "Barcode ID"

    r_csv = client.get("/reports/export.csv")
    assert r_csv.status_code == 200
    assert b"Barcode ID" in r_csv.data

    r_db = client.get("/api/backup?format=sqlite")
    assert r_db.status_code == 200
    assert len(r_db.data) > 1024

    r_json = client.get("/api/backup?format=json")
    assert r_json.status_code == 200
    assert b"attendance_records" in r_json.data


def test_500_consecutive_rapid_scans(client):
    """Verify 500 back-to-back barcode scans succeed without DB locks or errors and return job_role/photo."""
    with client.application.app_context():
        morning_batch = db.session.query(Batch).filter_by(name="Morning").first()
        c_id, b_id = morning_batch.course_id, morning_batch.id
        codes = []
        for i in range(1, 501):
            code = f"BULK{i:04d}"
            db.session.add(
                Student(
                    student_code=code,
                    roll_number=f"R-BULK-{i:04d}",
                    full_name=f"Student {i}",
                    job_role="Software Trainee",
                    course_id=c_id,
                    batch_id=b_id,
                    is_active=True,
                )
            )
            codes.append(code)
        db.session.commit()

        d = date.today() + timedelta(days=1)
        while d.weekday() != 0 or db.session.query(Holiday).filter_by(date=d).first():
            d += timedelta(days=1)
        scan_ts = datetime.combine(d, time(10, 5)).isoformat()

    for code in codes:
        resp = client.post(
            "/api/scan",
            json={"barcode": code, "scan_timestamp": scan_ts, "strict_timing": True},
        )
        assert resp.status_code == 200
        payload = resp.get_json()
        assert payload["ok"] is True
        assert payload["student"]["job_role"] == "Software Trainee"
        assert "photo_filename" in payload["student"]


def test_home_dashboard_charts_and_present_absent_lists(app_instance):
    # Admin sees full center (Morning + Evening students)
    admin_c = app_instance.test_client()
    login_as(admin_c, "admin", "admin123")
    admin_html = admin_c.get("/").data.decode()
    assert "Center Overview" in admin_html
    assert "Attendance: Monthly Trend" in admin_html
    assert "Attendance: Daily Trend" in admin_html
    assert "Present Students Today" in admin_html
    assert "Absent / Not Scanned Today" in admin_html
    assert "Aarav Sharma" in admin_html   # Morning
    assert "Oliver Grant" in admin_html   # Evening

    # Teacher1 sees ONLY their assigned Morning class on Home dashboard
    t_c = app_instance.test_client()
    login_as(t_c, "teacher1", "teacher123")
    t_html = t_c.get("/").data.decode()
    assert "Class Overview" in t_html
    assert "Attendance: Monthly Trend" in t_html
    assert "Present Students Today" in t_html
    assert "Aarav Sharma" in t_html       # Morning
    assert "Oliver Grant" not in t_html   # Evening hidden from Morning teacher


def test_fresh_empty_startup_defaults(tmp_path):
    """Verify clean startup has no sample data, uses WCSC Attendance Manager, and serves wcsc_logo.jpg."""
    from app.models import Holiday, InstituteSetting

    db_file = tmp_path / "fresh_attendance.db"
    upload_dir = tmp_path / "fresh_uploads"
    fresh_app = create_app(
        {
            "TESTING": True,
            "SQLALCHEMY_DATABASE_URI": f"sqlite:///{db_file}",
            "UPLOAD_FOLDER": str(upload_dir),
            "AUTO_SEED": True,
        }
    )

    with fresh_app.app_context():
        assert db.session.query(Course).count() == 0
        assert db.session.query(Batch).count() == 0
        assert db.session.query(Student).count() == 0
        assert db.session.query(AttendanceRecord).count() == 0
        assert db.session.query(Holiday).count() == 0
        assert db.session.query(User).count() == 1
        admin = db.session.query(User).filter_by(username="admin").first()
        assert admin is not None and admin.role == "admin"

        setting = db.session.query(InstituteSetting).first()
        assert setting is not None
        assert setting.institute_name == "WCSC Attendance Manager"
        assert setting.logo_filename == "wcsc_logo.jpg"

    client = fresh_app.test_client()
    login_html = client.get("/login").data.decode()
    assert "WCSC Attendance Manager" in login_html
    assert "/static/uploads/wcsc_logo.jpg" in login_html
    assert "teacher1" not in login_html

    logo_resp = client.get("/static/uploads/wcsc_logo.jpg")
    assert logo_resp.status_code == 200
    assert len(logo_resp.data) > 10000

    login_as(client, "admin", "admin123")
    for path in ["/", "/scanner", "/students", "/teachers", "/courses", "/attendance", "/reports"]:
        r = client.get(path)
        assert r.status_code == 200, f"Fresh GET {path} failed with {r.status_code}"
        assert "WCSC Attendance Manager" in r.data.decode() or path == "/scanner"

    health = client.get("/health").get_json()
    assert health["ok"] is True
    assert health["storage"] == "sqlite_local"

    from app import _sanitize_postgres_url, _mask_secrets
    cleaned, ssl_req = _sanitize_postgres_url(
        "psql 'postgres://u:p@ep-cool.neon.tech/neondb?sslmode=require&pgbouncer=true&channel_binding=require'",
        driver="psycopg2",
    )
    assert cleaned == "postgresql+psycopg2://u:p@ep-cool.neon.tech/neondb?sslmode=require"
    assert ssl_req is True
    assert "***" in _mask_secrets("postgresql://user:supersecret@host:5432/db")
