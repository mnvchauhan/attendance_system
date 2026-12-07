import os
from dotenv import load_dotenv
from flask import Flask, Response, send_from_directory
from sqlalchemy.exc import IntegrityError

from app.models import MediaAsset, db

load_dotenv()


def create_app(test_config=None):
    is_vercel = bool(os.environ.get("VERCEL"))
    instance_dir = "/tmp/instance" if is_vercel else None

    app = Flask(
        __name__,
        instance_path=instance_dir,
        instance_relative_config=not is_vercel,
    )

    os.makedirs(app.instance_path, exist_ok=True)
    upload_folder = "/tmp/uploads" if is_vercel else os.path.join(app.root_path, "static", "uploads")
    os.makedirs(upload_folder, exist_ok=True)

    database_url = (
        os.environ.get("DATABASE_URL")
        or os.environ.get("POSTGRES_URL")
        or os.environ.get("POSTGRES_PRISMA_URL")
        or ""
    ).strip()
    if database_url.startswith("postgres://"):
        database_url = database_url.replace("postgres://", "postgresql://", 1)
    if not database_url:
        sqlite_path = os.path.join(app.instance_path, "attendance.db")
        database_url = f"sqlite:///{sqlite_path}"

    engine_options = {}
    if not database_url.startswith("sqlite"):
        engine_options = {"pool_pre_ping": True, "pool_recycle": 300}

    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-attendance-secret-key"),
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS=engine_options,
        UPLOAD_FOLDER=upload_folder,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,  # 5 MB max upload
        AUTO_SEED=True,
    )

    if test_config:
        app.config.update(test_config)

    db.init_app(app)

    from app.routes.auth import auth_bp
    from app.routes.main import main_bp
    from app.routes.courses import courses_bp
    from app.routes.students import students_bp
    from app.routes.api import api_bp

    app.register_blueprint(auth_bp)
    app.register_blueprint(main_bp)
    app.register_blueprint(courses_bp)
    app.register_blueprint(students_bp)
    app.register_blueprint(api_bp, url_prefix="/api")

    @app.route("/static/uploads/<path:filename>")
    def serve_uploaded_file(filename):
        local_uploads = os.path.join(app.root_path, "static", "uploads")
        if os.path.exists(os.path.join(local_uploads, filename)):
            return send_from_directory(local_uploads, filename)
        tmp_path = os.path.join(app.config["UPLOAD_FOLDER"], filename)
        if os.path.exists(tmp_path):
            return send_from_directory(app.config["UPLOAD_FOLDER"], filename)
        asset = db.session.query(MediaAsset).filter_by(filename=filename).first()
        if asset:
            return Response(
                asset.data,
                mimetype=asset.mime_type,
                headers={"Cache-Control": "public, max-age=86400"},
            )
        return ("Not found", 404)

    @app.context_processor
    def inject_globals():
        from app.auth import get_current_user
        from app.utils import get_settings, today_local

        settings = get_settings()
        return {
            "institute_settings": settings,
            "today_iso": today_local().isoformat(),
            "current_user": get_current_user(),
        }

    with app.app_context():
        db.create_all()
        inspector = db.inspect(db.engine)
        if "students" in inspector.get_table_names():
            cols = {c["name"] for c in inspector.get_columns("students")}
            if "created_by_id" not in cols:
                db.session.execute(db.text("ALTER TABLE students ADD COLUMN created_by_id INTEGER"))
                db.session.commit()
            if "job_role" not in cols:
                db.session.execute(db.text("ALTER TABLE students ADD COLUMN job_role VARCHAR(120) DEFAULT ''"))
                db.session.commit()

        if app.config["SQLALCHEMY_DATABASE_URI"].startswith("sqlite"):
            db.session.execute(db.text("PRAGMA journal_mode=WAL"))
            db.session.execute(db.text("PRAGMA busy_timeout=5000"))
            db.session.commit()

        if "users" in inspector.get_table_names():
            u_cols = {c["name"] for c in inspector.get_columns("users")}
            if "assigned_batch_id" not in u_cols:
                db.session.execute(db.text("ALTER TABLE users ADD COLUMN assigned_batch_id INTEGER"))
                db.session.commit()
        if "institute_settings" in inspector.get_table_names():
            s_cols = {c["name"] for c in inspector.get_columns("institute_settings")}
            if "logo_filename" not in s_cols:
                db.session.execute(db.text("ALTER TABLE institute_settings ADD COLUMN logo_filename VARCHAR(255)"))
                db.session.commit()

        if app.config.get("AUTO_SEED", True):
            from app.seed import ensure_default_users, seed_database

            try:
                seed_database()
                ensure_default_users()
            except IntegrityError:
                db.session.rollback()

    return app
