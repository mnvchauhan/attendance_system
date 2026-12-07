from datetime import date, datetime, time, timedelta
from app.models import (
    ActivityLog,
    AttendanceRecord,
    Batch,
    Course,
    Holiday,
    InstituteSetting,
    Student,
    User,
    db,
)
from app.utils import today_local


def ensure_fresh_defaults():
    """Ensure WCSC Attendance Manager settings and Main Admin login exist without seeding sample data."""
    changed = False
    if not db.session.query(InstituteSetting).first():
        db.session.add(
            InstituteSetting(
                institute_name="WCSC Attendance Manager",
                institute_tagline="World Class Skill Centre · ITI Campus, Jail Road",
                logo_filename="wcsc_logo.jpg",
                low_attendance_threshold=75,
                duplicate_cooldown_seconds=60,
            )
        )
        changed = True

    if not db.session.query(User).filter_by(role="admin").first():
        admin = User(
            username="admin",
            full_name="Main Admin",
            role="admin",
            is_active=True,
        )
        admin.set_password("admin123")
        db.session.add(admin)
        changed = True

    if changed:
        db.session.commit()


def ensure_default_users():
    """Ensure Main Admin and (for test fixtures) sample teacher1 exist."""
    changed = False
    if not db.session.query(User).filter_by(role="admin").first():
        admin = User(
            username="admin",
            full_name="Main Admin",
            role="admin",
            is_active=True,
        )
        admin.set_password("admin123")
        db.session.add(admin)
        changed = True

    if not db.session.query(User).filter_by(username="teacher1").first():
        if db.session.query(User).filter_by(role="teacher").count() == 0:
            morning_batch = (
                db.session.query(Batch)
                .filter(Batch.is_archived == False)
                .order_by(Batch.start_time.asc())
                .first()
            )
            teacher = User(
                username="teacher1",
                full_name="Prof. Rahul Verma",
                role="teacher",
                assigned_course_id=morning_batch.course_id if morning_batch else None,
                assigned_batch_id=morning_batch.id if morning_batch else None,
                is_active=True,
            )
            teacher.set_password("teacher123")
            db.session.add(teacher)
            changed = True

    if changed:
        db.session.commit()


def seed_database(force: bool = False):
    """Initialize fresh empty system by default; seed sample test fixtures only when force=True."""
    if not force:
        ensure_fresh_defaults()
        return False

    if not db.session.query(InstituteSetting).first():
        db.session.add(
            InstituteSetting(
                institute_name="WCSC Attendance Manager",
                institute_tagline="World Class Skill Centre · ITI Campus, Jail Road",
                logo_filename="wcsc_logo.jpg",
                low_attendance_threshold=75,
                duplicate_cooldown_seconds=60,
            )
        )

    web_course = Course(
        name="Full-Stack Web Development",
        code="WEB101",
        description="Modern HTML5, Tailwind CSS, JavaScript, REST APIs, and SQL databases.",
        duration_weeks=16,
        is_archived=False,
    )
    py_course = Course(
        name="Python & Data Engineering",
        code="PY201",
        description="Core Python, Flask/Django backends, Pandas analytics, and ETL pipelines.",
        duration_weeks=12,
        is_archived=False,
    )
    db.session.add_all([web_course, py_course])
    db.session.flush()

    # Only 2 timings: Morning & Evening
    batch_morning = Batch(
        course_id=web_course.id,
        name="Morning",
        start_time=time(10, 0),
        end_time=time(12, 0),
        class_days="Mon,Tue,Wed,Thu,Fri",
        grace_minutes=15,
        early_window_minutes=45,
    )
    batch_evening = Batch(
        course_id=py_course.id,
        name="Evening",
        start_time=time(16, 0),
        end_time=time(18, 0),
        class_days="Mon,Tue,Wed,Thu,Fri",
        grace_minutes=15,
        early_window_minutes=45,
    )
    db.session.add_all([batch_morning, batch_evening])
    db.session.flush()

    sample_students = [
        # Morning Batch (8 students)
        ("STU26001", "WEB-2026-001", "Aarav Sharma", "aarav.sharma@example.edu", "+1-555-0101", web_course.id, batch_morning.id),
        ("STU26002", "WEB-2026-002", "Maya Lin", "maya.lin@example.edu", "+1-555-0102", web_course.id, batch_morning.id),
        ("STU26003", "WEB-2026-003", "Liam O'Connor", "liam.oconnor@example.edu", "+1-555-0103", web_course.id, batch_morning.id),
        ("STU26004", "WEB-2026-004", "Priya Nair", "priya.nair@example.edu", "+1-555-0104", web_course.id, batch_morning.id),
        ("STU26005", "WEB-2026-005", "Noah Martinez", "noah.martinez@example.edu", "+1-555-0105", web_course.id, batch_morning.id),
        ("STU26006", "WEB-2026-006", "Sofia Rossi", "sofia.rossi@example.edu", "+1-555-0106", web_course.id, batch_morning.id),
        ("STU26007", "WEB-2026-007", "Ethan Kim", "ethan.kim@example.edu", "+1-555-0107", web_course.id, batch_morning.id),
        ("STU26008", "WEB-2026-008", "Zara Al-Mansoor", "zara.mansoor@example.edu", "+1-555-0108", web_course.id, batch_morning.id),
        # Evening Batch (7 students)
        ("STU26009", "PY-2026-001", "Lucas Bernard", "lucas.bernard@example.edu", "+1-555-0109", py_course.id, batch_evening.id),
        ("STU26010", "PY-2026-002", "Ananya Verma", "ananya.verma@example.edu", "+1-555-0110", py_course.id, batch_evening.id),
        ("STU26011", "PY-2026-003", "Oliver Grant", "oliver.grant@example.edu", "+1-555-0111", py_course.id, batch_evening.id),
        ("STU26012", "PY-2026-004", "Chloe Dubois", "chloe.dubois@example.edu", "+1-555-0112", py_course.id, batch_evening.id),
        ("STU26013", "PY-2026-005", "Rohan Kulkarni", "rohan.kulkarni@example.edu", "+1-555-0113", py_course.id, batch_evening.id),
        ("STU26014", "PY-2026-006", "Hannah Abbott", "hannah.abbott@example.edu", "+1-555-0114", py_course.id, batch_evening.id),
        ("STU26015", "PY-2026-007", "Daniel Park", "daniel.park@example.edu", "+1-555-0115", py_course.id, batch_evening.id),
    ]

    today = today_local()
    enrolled_start = today - timedelta(days=25)

    students = []
    for code, roll, name, email, phone, c_id, b_id in sample_students:
        s = Student(
            student_code=code,
            roll_number=roll,
            full_name=name,
            email=email,
            phone=phone,
            course_id=c_id,
            batch_id=b_id,
            is_active=True,
            enrolled_at=enrolled_start,
        )
        db.session.add(s)
        students.append(s)
    db.session.flush()

    past_holiday_date = today - timedelta(days=7)
    upcoming_holiday_date = today + timedelta(days=10)
    db.session.add_all(
        [
            Holiday(
                date=past_holiday_date,
                title="Annual Tech Symposium",
                holiday_type="Institute Holiday",
                course_id=None,
                description="Campus-wide engineering summit — classes suspended.",
            ),
            Holiday(
                date=upcoming_holiday_date,
                title="Winter Academic Break",
                holiday_type="Public Holiday",
                course_id=None,
                description="Scheduled institute holiday.",
            ),
        ]
    )

    low_attendance_codes = {"STU26003", "STU26009", "STU26014"}
    batches_by_id = {
        batch_morning.id: batch_morning,
        batch_evening.id: batch_evening,
    }

    for offset in range(12, 0, -1):
        d = today - timedelta(days=offset)
        if d == past_holiday_date:
            continue
        for idx, s in enumerate(students):
            batch = batches_by_id[s.batch_id]
            if not batch.is_class_day(d):
                continue

            if s.student_code in low_attendance_codes:
                if (offset + idx) % 2 == 0:
                    status = "Absent"
                    checkin = None
                elif offset % 5 == 0:
                    status = "Late"
                    checkin = datetime.combine(d, batch.start_time) + timedelta(minutes=22)
                else:
                    status = "Present"
                    checkin = datetime.combine(d, batch.start_time) + timedelta(minutes=3)
            else:
                if (offset + idx) % 11 == 0:
                    status = "Leave"
                    checkin = None
                elif (offset + idx) % 7 == 0:
                    status = "Late"
                    checkin = datetime.combine(d, batch.start_time) + timedelta(minutes=20)
                elif (offset + idx) % 13 == 0:
                    status = "Absent"
                    checkin = None
                else:
                    status = "Present"
                    checkin = datetime.combine(d, batch.start_time) + timedelta(minutes=(idx % 8))

            db.session.add(
                AttendanceRecord(
                    student_id=s.id,
                    course_id=s.course_id,
                    batch_id=s.batch_id,
                    date=d,
                    status=status,
                    check_in_time=checkin,
                    source="barcode_usb" if checkin else "manual",
                    notes="Approved medical leave" if status == "Leave" else "",
                )
            )

    if batch_morning.is_class_day(today) and today != past_holiday_date:
        morning_students = [s for s in students if s.batch_id == batch_morning.id]
        for idx, s in enumerate(morning_students[:5]):
            if idx < 3:
                status = "Present"
                checkin = datetime.combine(today, batch_morning.start_time) + timedelta(minutes=4 + idx)
            elif idx == 3:
                status = "Late"
                checkin = datetime.combine(today, batch_morning.start_time) + timedelta(minutes=21)
            else:
                status = "Absent"
                checkin = None
            db.session.add(
                AttendanceRecord(
                    student_id=s.id,
                    course_id=s.course_id,
                    batch_id=s.batch_id,
                    date=today,
                    status=status,
                    check_in_time=checkin,
                    source="barcode_usb" if checkin else "bulk_absent",
                )
            )

    ensure_default_users()

    db.session.add(
        ActivityLog(
            action="SYSTEM_SEEDED",
            entity_type="System",
            entity_id=None,
            details="Initialized sample dataset with 2 courses, 2 batches (Morning & Evening), and 15 students.",
            actor="System",
        )
    )
    db.session.commit()
    return True
