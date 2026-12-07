from datetime import datetime, date, time, timedelta
from flask_sqlalchemy import SQLAlchemy
from werkzeug.security import check_password_hash, generate_password_hash

db = SQLAlchemy()

WEEKDAY_NAMES = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


class User(db.Model):
    __tablename__ = "users"

    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(64), nullable=False, unique=True, index=True)
    full_name = db.Column(db.String(150), nullable=False)
    role = db.Column(db.String(20), nullable=False, default="teacher")  # 'admin' | 'teacher'
    password_hash = db.Column(db.String(255), nullable=False)
    assigned_course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=True)
    assigned_batch_id = db.Column(db.Integer, db.ForeignKey("batches.id"), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    assigned_course = db.relationship("Course")
    assigned_batch = db.relationship("Batch")

    def set_password(self, raw_password: str):
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password: str) -> bool:
        return check_password_hash(self.password_hash, raw_password)

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    @property
    def is_teacher(self) -> bool:
        return self.role == "teacher"

    def can_access_batch(self, batch_id: int | None, course_id: int | None = None) -> bool:
        if self.is_admin:
            return True
        if self.assigned_batch_id is not None:
            return batch_id == self.assigned_batch_id
        if self.assigned_course_id is not None:
            return course_id == self.assigned_course_id
        return True

    def can_access_student(self, student) -> bool:
        if self.is_admin:
            return True
        return self.can_access_batch(student.batch_id, student.course_id)

    @property
    def assigned_class_label(self) -> str:
        if self.is_admin:
            return "All Classes"
        if self.assigned_batch:
            c_name = self.assigned_batch.course.name if self.assigned_batch.course else ""
            return f"{c_name} · {self.assigned_batch.name}".strip(" ·")
        if self.assigned_course:
            return self.assigned_course.name
        return "All Classes"

    def to_dict(self):
        return {
            "id": self.id,
            "username": self.username,
            "full_name": self.full_name,
            "role": self.role,
            "assigned_course_id": self.assigned_course_id,
            "assigned_batch_id": self.assigned_batch_id,
            "assigned_course_name": self.assigned_course.name if self.assigned_course else "All Courses",
            "assigned_batch_name": self.assigned_batch.name if self.assigned_batch else "All Batches",
            "assigned_class_label": self.assigned_class_label,
            "is_active": self.is_active,
            "created_at": self.created_at.strftime("%Y-%m-%d"),
        }


class InstituteSetting(db.Model):
    __tablename__ = "institute_settings"

    id = db.Column(db.Integer, primary_key=True)
    institute_name = db.Column(db.String(150), nullable=False, default="WCSC Attendance Manager")
    institute_tagline = db.Column(
        db.String(200), nullable=False, default="World Class Skill Centre · ITI Campus, Jail Road"
    )
    logo_filename = db.Column(db.String(255), nullable=True, default="wcsc_logo.jpg")
    low_attendance_threshold = db.Column(db.Integer, nullable=False, default=75)
    duplicate_cooldown_seconds = db.Column(db.Integer, nullable=False, default=60)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=datetime.now, onupdate=datetime.now
    )


class Course(db.Model):
    __tablename__ = "courses"

    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False)
    code = db.Column(db.String(32), nullable=False, unique=True, index=True)
    description = db.Column(db.Text, nullable=True, default="")
    duration_weeks = db.Column(db.Integer, nullable=False, default=12)
    is_archived = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    batches = db.relationship(
        "Batch", back_populates="course", cascade="all, delete-orphan", order_by="Batch.start_time"
    )
    students = db.relationship("Student", back_populates="course")

    def to_dict(self):
        return {
            "id": self.id,
            "name": self.name,
            "code": self.code,
            "description": self.description or "",
            "duration_weeks": self.duration_weeks,
            "is_archived": self.is_archived,
            "active_batches_count": sum(1 for b in self.batches if not b.is_archived),
            "active_students_count": sum(1 for s in self.students if s.is_active),
        }


class Batch(db.Model):
    __tablename__ = "batches"

    id = db.Column(db.Integer, primary_key=True)
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=False, index=True)
    name = db.Column(db.String(120), nullable=False)
    start_time = db.Column(db.Time, nullable=False)
    end_time = db.Column(db.Time, nullable=False)
    class_days = db.Column(db.String(64), nullable=False, default="Mon,Tue,Wed,Thu,Fri")
    grace_minutes = db.Column(db.Integer, nullable=False, default=15)
    early_window_minutes = db.Column(db.Integer, nullable=False, default=45)
    is_archived = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    course = db.relationship("Course", back_populates="batches")
    students = db.relationship("Student", back_populates="batch")
    attendance_records = db.relationship("AttendanceRecord", back_populates="batch")

    def class_days_list(self):
        return [d.strip() for d in (self.class_days or "").split(",") if d.strip()]

    def is_class_day(self, target_date: date) -> bool:
        day_abbr = WEEKDAY_NAMES[target_date.weekday()]
        return day_abbr in self.class_days_list()

    def formatted_timing(self) -> str:
        return f"{self.start_time.strftime('%I:%M %p')} - {self.end_time.strftime('%I:%M %p')}"

    def evaluate_scan_datetime(self, scan_dt: datetime, strict_timing: bool = True):
        """
        Evaluate whether scan_dt is valid for this batch and whether it is Present or Late.
        Returns (ok: bool, status_or_error: str, message: str).
        """
        if not strict_timing:
            # In flexible/demo mode, check late cutoff relative to start_time only if before end_time,
            # otherwise mark Present when testing outside class hours.
            cutoff_dt = datetime.combine(scan_dt.date(), self.start_time) + timedelta(
                minutes=self.grace_minutes
            )
            start_dt = datetime.combine(scan_dt.date(), self.start_time)
            end_dt = datetime.combine(scan_dt.date(), self.end_time)
            if start_dt <= scan_dt <= end_dt and scan_dt > cutoff_dt:
                return True, "Late", f"Checked in after {self.grace_minutes} min grace period"
            return True, "Present", "Flexible schedule mode check-in"

        if not self.is_class_day(scan_dt.date()):
            return (
                False,
                "WRONG_TIMING",
                f"No scheduled class today for {self.name} (Runs: {self.class_days})",
            )

        start_dt = datetime.combine(scan_dt.date(), self.start_time)
        end_dt = datetime.combine(scan_dt.date(), self.end_time)
        earliest_dt = start_dt - timedelta(minutes=self.early_window_minutes)
        late_cutoff_dt = start_dt + timedelta(minutes=self.grace_minutes)

        if scan_dt < earliest_dt or scan_dt > end_dt:
            return (
                False,
                "WRONG_TIMING",
                f"Wrong batch timing: {self.name} runs {self.formatted_timing()} "
                f"(Scan window opens {self.early_window_minutes}m early)",
            )

        if scan_dt <= late_cutoff_dt:
            return True, "Present", "On time"
        return True, "Late", f"Arrived after {self.grace_minutes}-minute grace period"

    def to_dict(self):
        return {
            "id": self.id,
            "course_id": self.course_id,
            "course_name": self.course.name if self.course else "",
            "course_code": self.course.code if self.course else "",
            "name": self.name,
            "start_time": self.start_time.strftime("%H:%M"),
            "end_time": self.end_time.strftime("%H:%M"),
            "formatted_timing": self.formatted_timing(),
            "class_days": self.class_days,
            "grace_minutes": self.grace_minutes,
            "early_window_minutes": self.early_window_minutes,
            "is_archived": self.is_archived,
            "active_students_count": sum(1 for s in self.students if s.is_active),
        }


class Student(db.Model):
    __tablename__ = "students"

    id = db.Column(db.Integer, primary_key=True)
    student_code = db.Column(db.String(32), nullable=False, unique=True, index=True)
    roll_number = db.Column(db.String(40), nullable=False, unique=True, index=True)
    full_name = db.Column(db.String(150), nullable=False)
    job_role = db.Column(db.String(120), nullable=True, default="")
    email = db.Column(db.String(150), nullable=True, default="")
    phone = db.Column(db.String(40), nullable=True, default="")
    photo_filename = db.Column(db.String(255), nullable=True)
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=False, index=True)
    batch_id = db.Column(db.Integer, db.ForeignKey("batches.id"), nullable=False, index=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("users.id"), nullable=True)
    is_active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    enrolled_at = db.Column(db.Date, nullable=False, default=date.today)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    course = db.relationship("Course", back_populates="students")
    batch = db.relationship("Batch", back_populates="students")
    created_by = db.relationship("User", foreign_keys=[created_by_id])
    attendance_records = db.relationship(
        "AttendanceRecord",
        back_populates="student",
        cascade="all, delete-orphan",
        order_by="AttendanceRecord.date.desc()",
    )

    @property
    def initials(self) -> str:
        parts = [p for p in (self.full_name or "").strip().split() if p]
        if not parts:
            return "ST"
        if len(parts) == 1:
            return parts[0][:2].upper()
        return (parts[0][0] + parts[-1][0]).upper()

    def to_dict(self):
        return {
            "id": self.id,
            "student_code": self.student_code,
            "roll_number": self.roll_number,
            "full_name": self.full_name,
            "job_role": (self.job_role or "").strip() or (self.course.name if self.course else ""),
            "raw_job_role": self.job_role or "",
            "initials": self.initials,
            "email": self.email or "",
            "phone": self.phone or "",
            "photo_filename": self.photo_filename,
            "course_id": self.course_id,
            "course_name": self.course.name if self.course else "",
            "course_code": self.course.code if self.course else "",
            "batch_id": self.batch_id,
            "batch_name": self.batch.name if self.batch else "",
            "batch_timing": self.batch.formatted_timing() if self.batch else "",
            "is_active": self.is_active,
            "enrolled_at": self.enrolled_at.isoformat() if self.enrolled_at else "",
        }


class AttendanceRecord(db.Model):
    __tablename__ = "attendance_records"
    __table_args__ = (
        db.UniqueConstraint("student_id", "date", name="uq_attendance_student_date"),
    )

    id = db.Column(db.Integer, primary_key=True)
    student_id = db.Column(db.Integer, db.ForeignKey("students.id"), nullable=False, index=True)
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=False, index=True)
    batch_id = db.Column(db.Integer, db.ForeignKey("batches.id"), nullable=False, index=True)
    date = db.Column(db.Date, nullable=False, index=True)
    status = db.Column(db.String(20), nullable=False)  # Present, Late, Absent, Leave
    check_in_time = db.Column(db.DateTime, nullable=True)
    source = db.Column(db.String(32), nullable=False, default="manual")
    notes = db.Column(db.String(255), nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
    updated_at = db.Column(
        db.DateTime, nullable=False, default=datetime.now, onupdate=datetime.now
    )

    student = db.relationship("Student", back_populates="attendance_records")
    batch = db.relationship("Batch", back_populates="attendance_records")
    course = db.relationship("Course")

    def to_dict(self):
        return {
            "id": self.id,
            "student_id": self.student_id,
            "student_name": self.student.full_name if self.student else "",
            "job_role": ((self.student.job_role or "").strip() if self.student else "") or (self.course.name if self.course else ""),
            "student_code": self.student.student_code if self.student else "",
            "roll_number": self.student.roll_number if self.student else "",
            "photo_filename": self.student.photo_filename if self.student else None,
            "initials": self.student.initials if self.student else "ST",
            "course_id": self.course_id,
            "course_name": self.course.name if self.course else "",
            "batch_id": self.batch_id,
            "batch_name": self.batch.name if self.batch else "",
            "date": self.date.isoformat(),
            "status": self.status,
            "check_in_time": (
                self.check_in_time.strftime("%I:%M:%S %p") if self.check_in_time else None
            ),
            "source": self.source,
            "notes": self.notes or "",
        }


class Holiday(db.Model):
    __tablename__ = "holidays"

    id = db.Column(db.Integer, primary_key=True)
    date = db.Column(db.Date, nullable=False, index=True)
    title = db.Column(db.String(150), nullable=False)
    holiday_type = db.Column(db.String(64), nullable=False, default="Institute Holiday")
    course_id = db.Column(db.Integer, db.ForeignKey("courses.id"), nullable=True, index=True)
    description = db.Column(db.String(255), nullable=True, default="")
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)

    course = db.relationship("Course")

    def to_dict(self):
        return {
            "id": self.id,
            "date": self.date.isoformat(),
            "title": self.title,
            "holiday_type": self.holiday_type,
            "course_id": self.course_id,
            "course_name": self.course.name if self.course else "All Courses",
            "description": self.description or "",
        }


class ActivityLog(db.Model):
    __tablename__ = "activity_logs"

    id = db.Column(db.Integer, primary_key=True)
    action = db.Column(db.String(64), nullable=False, index=True)
    entity_type = db.Column(db.String(64), nullable=False)
    entity_id = db.Column(db.Integer, nullable=True)
    details = db.Column(db.Text, nullable=False)
    actor = db.Column(db.String(64), nullable=False, default="Admin")
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now, index=True)

    def to_dict(self):
        return {
            "id": self.id,
            "action": self.action,
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "details": self.details,
            "actor": self.actor,
            "created_at": self.created_at.strftime("%Y-%m-%d %H:%M:%S"),
        }


class MediaAsset(db.Model):
    __tablename__ = "media_assets"

    id = db.Column(db.Integer, primary_key=True)
    filename = db.Column(db.String(255), nullable=False, unique=True, index=True)
    mime_type = db.Column(db.String(100), nullable=False, default="image/png")
    data = db.Column(db.LargeBinary, nullable=False)
    created_at = db.Column(db.DateTime, nullable=False, default=datetime.now)
