import os
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, request, send_from_directory
from sqlalchemy.exc import IntegrityError

from app.models import MediaAsset, db

load_dotenv()

_INITIALIZED_URIS: set[str] = set()
_DROP_DSN_PARAMS = {"pgbouncer", "connection_limit", "pool_timeout", "schema", "channel_binding"}


def _sanitize_postgres_url(url: str) -> str:
    """Normalize postgres scheme and strip Node/Prisma-only query args unsupported by psycopg2."""
    if url.startswith("postgres://"):
        url = url.replace("postgres://", "postgresql://", 1)
    if url.startswith("postgresql"):
        parts = urlsplit(url)
        if parts.query:
            kept = [
                (k, v)
                for k, v in parse_qsl(parts.query, keep_blank_values=True)
                if k.lower() not in _DROP_DSN_PARAMS
            ]
            url = urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))
    return url


def _resolve_database_url(instance_path: str) -> str:
    """Resolve persistent DB URI from Vercel/Postgres/custom env vars, falling back to local SQLite."""
    candidates = [
        os.environ.get("DATABASE_URL"),
        os.environ.get("POSTGRES_URL"),
        os.environ.get("POSTGRES_PRISMA_URL"),
        os.environ.get("POSTGRES_URL_NON_POOLING"),
        os.environ.get("DATABASE_URL_UNPOOLED"),
        os.environ.get("NEON_DATABASE_URL"),
        os.environ.get("SUPABASE_DB_URL"),
        os.environ.get("DIRECT_URL"),
        os.environ.get("DB_URL"),
    ]
    for key, val in sorted(os.environ.items()):
        upper = key.upper()
        if upper.endswith(
            (
                "_DATABASE_URL",
                "_POSTGRES_URL",
                "_POSTGRES_PRISMA_URL",
                "_POSTGRES_URL_NON_POOLING",
                "_DIRECT_URL",
            )
        ):
            candidates.append(val)

    for raw in candidates:
        url = (raw or "").strip().strip("'\"")
        if not url or url.startswith("prisma+postgres://"):
            continue
        return _sanitize_postgres_url(url)

    sqlite_path = os.path.join(instance_path, "attendance.db")
    return f"sqlite:///{sqlite_path}"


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

    database_url = _resolve_database_url(app.instance_path)

    engine_options = {}
    if database_url.startswith("postgresql"):
        engine_options = {
            "pool_pre_ping": True,
            "pool_recycle": 180,
            "pool_size": 2,
            "max_overflow": 2,
            "connect_args": {"connect_timeout": 8},
        }
    elif not database_url.startswith("sqlite"):
        engine_options = {"pool_pre_ping": True, "pool_recycle": 300}

    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-attendance-secret-key"),
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS=engine_options,
        UPLOAD_FOLDER=upload_folder,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,  # 5 MB max upload
        SEND_FILE_MAX_AGE_DEFAULT=31536000,
        AUTO_SEED=True,
        IS_VERCEL=is_vercel,
        IS_EPHEMERAL_VERCEL_DB=bool(is_vercel and database_url.startswith("sqlite")),
    )

    if test_config:
        app.config.update(test_config)
        app.config["IS_EPHEMERAL_VERCEL_DB"] = bool(
            is_vercel and str(app.config.get("SQLALCHEMY_DATABASE_URI", "")).startswith("sqlite")
        )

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

    @app.after_request
    def add_cache_headers(response):
        path = request.path
        if response.status_code < 400:
            if path.startswith(("/static/vendor/", "/static/css/", "/static/js/")) or path == "/static/uploads/wcsc_logo.jpg":
                response.headers["Cache-Control"] = "public, max-age=31536000, immutable"
            elif path.startswith("/static/uploads/"):
                response.headers.setdefault("Cache-Control", "public, max-age=86400")
        return response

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

    @app.route("/health")
    def health_check():
        uri = str(app.config.get("SQLALCHEMY_DATABASE_URI", ""))
        backend = "sqlite_ephemeral" if app.config.get("IS_EPHEMERAL_VERCEL_DB") else (
            "sqlite_local" if uri.startswith("sqlite") else uri.split(":", 1)[0]
        )
        db_env_keys = sorted(
            k
            for k in os.environ
            if any(token in k.upper() for token in ("DATABASE_URL", "POSTGRES", "NEON", "SUPABASE"))
        )
        return jsonify(
            {
                "ok": True,
                "storage": backend,
                "persistent": not app.config.get("IS_EPHEMERAL_VERCEL_DB"),
                "db_env_keys": db_env_keys,
            }
        )

    @app.context_processor
    def inject_globals():
        from app.auth import get_current_user
        from app.utils import get_settings_snapshot, today_local

        return {
            "institute_settings": get_settings_snapshot(),
            "today_iso": today_local().isoformat(),
            "current_user": get_current_user(),
            "is_ephemeral_vercel_db": bool(app.config.get("IS_EPHEMERAL_VERCEL_DB")),
        }

    active_uri = app.config["SQLALCHEMY_DATABASE_URI"]
    should_init = app.config.get("TESTING", False) or active_uri not in _INITIALIZED_URIS
    if should_init:
        with app.app_context():
            inspector = db.inspect(db.engine)
            existing_tables = set(inspector.get_table_names())
            fresh_schema = "courses" not in existing_tables
            db.create_all()

            if active_uri.startswith("sqlite"):
                db.session.execute(db.text("PRAGMA journal_mode=WAL"))
                db.session.execute(db.text("PRAGMA busy_timeout=5000"))
                db.session.commit()

            if not fresh_schema:
                if "students" in existing_tables:
                    cols = {c["name"] for c in inspector.get_columns("students")}
                    if "created_by_id" not in cols:
                        db.session.execute(db.text("ALTER TABLE students ADD COLUMN created_by_id INTEGER"))
                        db.session.commit()
                    if "job_role" not in cols:
                        db.session.execute(db.text("ALTER TABLE students ADD COLUMN job_role VARCHAR(120) DEFAULT ''"))
                        db.session.commit()
                if "users" in existing_tables:
                    u_cols = {c["name"] for c in inspector.get_columns("users")}
                    if "assigned_batch_id" not in u_cols:
                        db.session.execute(db.text("ALTER TABLE users ADD COLUMN assigned_batch_id INTEGER"))
                        db.session.commit()
                if "institute_settings" in existing_tables:
                    s_cols = {c["name"] for c in inspector.get_columns("institute_settings")}
                    if "logo_filename" not in s_cols:
                        db.session.execute(db.text("ALTER TABLE institute_settings ADD COLUMN logo_filename VARCHAR(255)"))
                        db.session.commit()

            if app.config.get("AUTO_SEED", True):
                from app.seed import ensure_fresh_defaults

                try:
                    ensure_fresh_defaults()
                except IntegrityError:
                    db.session.rollback()

        if not app.config.get("TESTING", False):
            _INITIALIZED_URIS.add(active_uri)

    return app
