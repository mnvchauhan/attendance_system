import os
import re
import ssl
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from dotenv import load_dotenv
from flask import Flask, Response, jsonify, request, send_from_directory
from sqlalchemy.exc import IntegrityError

from app.models import MediaAsset, db

load_dotenv()

_INITIALIZED_URIS: set[str] = set()
_DROP_DSN_PARAMS = {"pgbouncer", "connection_limit", "pool_timeout", "schema", "channel_binding"}
_URI_EXTRACT_RE = re.compile(r"(?:postgresql(?:\+\w+)?|postgres|mysql(?:\+\w+)?|sqlite)://[^\s'\"`]+")


def _detect_postgres_driver() -> str:
    """Prefer psycopg2, then psycopg, then pure-Python pg8000 so serverless never fails on missing C libs."""
    for mod, driver in (("psycopg2", "psycopg2"), ("psycopg", "psycopg"), ("pg8000", "pg8000")):
        try:
            __import__(mod)
            return driver
        except ImportError:
            continue
    return "psycopg2"


def _mask_secrets(text: str) -> str:
    return re.sub(r"://([^:/@\s]+):([^/@\s]+)@", r"://\1:***@", str(text or ""))


def _sanitize_postgres_url(url: str, driver: str | None = None) -> tuple[str, bool]:
    """Normalize postgres scheme/driver and strip unsupported Node/Prisma query params.
    Returns (cleaned_url, ssl_required).
    """
    match = _URI_EXTRACT_RE.search(url or "")
    if match:
        url = match.group(0)
    if url.startswith("postgres://"):
        url = "postgresql://" + url[len("postgres://"):]

    ssl_required = True
    if url.startswith("postgresql"):
        parts = urlsplit(url)
        chosen_driver = driver or _detect_postgres_driver()
        scheme = f"postgresql+{chosen_driver}"
        kept = []
        if parts.query:
            for k, v in parse_qsl(parts.query, keep_blank_values=True):
                kl = k.lower()
                if kl in _DROP_DSN_PARAMS:
                    continue
                if kl == "sslmode":
                    if v.lower() == "disable":
                        ssl_required = False
                    if chosen_driver == "pg8000":
                        continue
                kept.append((k, v))
        url = urlunsplit((scheme, parts.netloc, parts.path, urlencode(kept), parts.fragment))
    return url, ssl_required


def _resolve_database_url(instance_path: str) -> tuple[str, bool]:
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
        cleaned, ssl_req = _sanitize_postgres_url(url)
        if "://" in cleaned and not cleaned.startswith("prisma+postgres://"):
            return cleaned, ssl_req

    sqlite_path = os.path.join(instance_path, "attendance.db")
    return f"sqlite:///{sqlite_path}", False


def _ensure_db_initialized(app: Flask) -> bool:
    """Initialize schema & seed fresh admin safely; capture error instead of crashing WSGI import."""
    active_uri = str(app.config.get("SQLALCHEMY_DATABASE_URI", ""))
    is_testing = bool(app.config.get("TESTING", False))
    if not is_testing and active_uri in _INITIALIZED_URIS and not app.config.get("DB_INIT_ERROR"):
        return True

    try:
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

        app.config["DB_INIT_ERROR"] = None
        if not is_testing:
            _INITIALIZED_URIS.add(active_uri)
        return True
    except Exception as exc:
        app.config["DB_INIT_ERROR"] = f"{type(exc).__name__}: {_mask_secrets(str(exc))}"
        return False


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

    database_url, ssl_required = _resolve_database_url(app.instance_path)

    app.config.from_mapping(
        SECRET_KEY=os.environ.get("SECRET_KEY", "dev-attendance-secret-key"),
        SQLALCHEMY_DATABASE_URI=database_url,
        SQLALCHEMY_TRACK_MODIFICATIONS=False,
        SQLALCHEMY_ENGINE_OPTIONS={},
        UPLOAD_FOLDER=upload_folder,
        MAX_CONTENT_LENGTH=5 * 1024 * 1024,  # 5 MB max upload
        SEND_FILE_MAX_AGE_DEFAULT=31536000,
        AUTO_SEED=True,
        IS_VERCEL=is_vercel,
        DB_INIT_ERROR=None,
    )

    if test_config:
        app.config.update(test_config)

    active_uri = str(app.config.get("SQLALCHEMY_DATABASE_URI", ""))
    app.config["IS_EPHEMERAL_VERCEL_DB"] = bool(is_vercel and active_uri.startswith("sqlite"))

    if not app.config.get("SQLALCHEMY_ENGINE_OPTIONS"):
        if active_uri.startswith("postgresql+pg8000"):
            c_args = {"timeout": 8}
            if ssl_required:
                c_args["ssl_context"] = ssl.create_default_context()
            app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
                "pool_pre_ping": True,
                "pool_recycle": 180,
                "pool_size": 2,
                "max_overflow": 2,
                "connect_args": c_args,
            }
        elif active_uri.startswith("postgresql"):
            app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {
                "pool_pre_ping": True,
                "pool_recycle": 180,
                "pool_size": 2,
                "max_overflow": 2,
                "connect_args": {"connect_timeout": 8},
            }
        elif not active_uri.startswith("sqlite"):
            app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"pool_pre_ping": True, "pool_recycle": 300}

    app.config["DB_ENGINE_FATAL"] = False
    try:
        db.init_app(app)
    except Exception as exc:
        app.extensions.pop("sqlalchemy", None)
        app.config["DB_ENGINE_FATAL"] = True
        app.config["DB_INIT_ERROR"] = f"{type(exc).__name__}: {_mask_secrets(str(exc))}"
        fallback_uri = f"sqlite:///{os.path.join(app.instance_path, 'attendance.db')}"
        app.config["SQLALCHEMY_DATABASE_URI"] = fallback_uri
        app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {}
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

    @app.before_request
    def retry_db_init_if_needed():
        if request.path.startswith("/static/") or request.path == "/health":
            return None
        if app.config.get("DB_ENGINE_FATAL") or app.config.get("DB_INIT_ERROR"):
            if app.config.get("DB_ENGINE_FATAL") or not _ensure_db_initialized(app):
                return (
                    f"Database connection error: {app.config['DB_INIT_ERROR']}\n\nCheck Vercel DATABASE_URL & Redeploy.",
                    503,
                    {"Content-Type": "text/plain; charset=utf-8"},
                )
        return None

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
        err = app.config.get("DB_INIT_ERROR")
        if app.config.get("DB_ENGINE_FATAL"):
            backend = "postgres_driver_or_uri_error"
        elif app.config.get("IS_EPHEMERAL_VERCEL_DB"):
            backend = "sqlite_ephemeral"
        elif uri.startswith("sqlite"):
            backend = "sqlite_local"
        else:
            backend = uri.split(":", 1)[0]
        db_env_keys = sorted(
            k
            for k in os.environ
            if any(token in k.upper() for token in ("DATABASE_URL", "POSTGRES", "NEON", "SUPABASE"))
        )
        return jsonify(
            {
                "ok": err is None,
                "storage": backend,
                "persistent": (err is None) and (not app.config.get("IS_EPHEMERAL_VERCEL_DB")),
                "db_env_keys": db_env_keys,
                "error": err,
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

    if not app.config.get("DB_INIT_ERROR"):
        _ensure_db_initialized(app)
    return app
