import os
import csv
import io
import secrets
import math
import unicodedata

import pandas as pd

from datetime import datetime, date, time
from functools import wraps
from zoneinfo import ZoneInfo

from flask import (
    Flask, render_template, render_template_string,
    request, redirect, url_for, flash, session,
    abort, send_file
)

from flask_sqlalchemy import SQLAlchemy
from sqlalchemy import inspect, text
from flask_wtf.csrf import CSRFProtect
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename


# =========================================================
# APP CONFIGURATION
# =========================================================

PH_TZ = ZoneInfo("Asia/Manila")

app = Flask(__name__)

app.config["SECRET_KEY"] = (
    os.environ.get("FLASK_SECRET_KEY") or secrets.token_hex(32)
)

app.config["SQLALCHEMY_DATABASE_URI"] = (
    os.environ.get(
        "DATABASE_URL",
        "sqlite:///qc_monitoring_dev.db"
    ).replace("postgres://", "postgresql://")
)

app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
app.config["MAX_CONTENT_LENGTH"] = 5 * 1024 * 1024

db = SQLAlchemy(app)
csrf = CSRFProtect(app)


def now_ph():
    return datetime.now(PH_TZ)

# =========================================================
# USER - MULTIPLE PROJECT ASSIGNMENTS
# =========================================================

user_projects = db.Table(
    "user_projects",
    db.Column(
        "user_id",
        db.Integer,
        db.ForeignKey("user.id", ondelete="CASCADE"),
        primary_key=True
    ),
    db.Column(
        "project_id",
        db.Integer,
        db.ForeignKey("project.id", ondelete="CASCADE"),
        primary_key=True
    )
)

# =========================================================
# DATABASE MODELS
# =========================================================

class User(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    full_name = db.Column(db.String(160), nullable=False)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    role = db.Column(db.String(10), nullable=False, default="QC")

    # Keep this for existing records and backward compatibility
    assigned_project_id = db.Column(
        db.Integer,
        db.ForeignKey("project.id")
    )

    # Allow one QC account to have multiple assigned projects
    assigned_projects = db.relationship(
        "Project",
        secondary=user_projects,
        backref=db.backref("assigned_users", lazy="select")
    )

    active = db.Column(db.Boolean, default=True, nullable=False)


class Project(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), unique=True, nullable=False)


class Roster(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("project.id"),
        nullable=False
    )
    qc_name = db.Column(db.String(160), nullable=False)

    # Stable identity link. Nullable so existing roster/history remains intact
    # until an Admin explicitly links each legacy roster to a QC account.
    qc_user_id = db.Column(
        db.Integer,
        db.ForeignKey("user.id", ondelete="SET NULL"),
        nullable=True
    )

    active = db.Column(db.Boolean, default=True, nullable=False)

    project = db.relationship("Project", backref="rosters")
    qc_user = db.relationship("User", foreign_keys=[qc_user_id])

    __table_args__ = (
        db.UniqueConstraint("project_id", "qc_name"),
    )


class Performance(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    project_id = db.Column(
        db.Integer,
        db.ForeignKey("project.id"),
        nullable=False
    )

    qc_name = db.Column(db.String(160), nullable=False)
    work_date = db.Column(db.Date, nullable=False)
    manhours = db.Column(db.Float)
    workload = db.Column(db.Float, nullable=False, default=0)

    qc_assigned = db.Column(db.String(255))
    remarks = db.Column(db.Text)

    # No unique constraint on QC NAME + DATE.
    # Multiple performance rows are allowed.



class Attendance(db.Model):
    id = db.Column(db.Integer, primary_key=True)

    roster_id = db.Column(
        db.Integer,
        db.ForeignKey("roster.id"),
        nullable=False
    )

    project_id = db.Column(
        db.Integer,
        db.ForeignKey("project.id"),
        nullable=False
    )

    work_date = db.Column(db.Date, nullable=False)

    status = db.Column(
        db.String(12),
        nullable=False,
        default="PRESENT"
    )

    leave_type = db.Column(db.String(20))
    leave_reason = db.Column(db.String(255))

    # Stores UNDERTIME time, LATE IN time, or legacy HALF DAY range.
    time_left = db.Column(db.String(40))

    updated_by = db.Column(
        db.Integer,
        db.ForeignKey("user.id")
    )

    updated_at = db.Column(
        db.DateTime(timezone=True),
        default=now_ph,
        onupdate=now_ph
    )

    __table_args__ = (
        db.UniqueConstraint("roster_id", "work_date"),
    )


class CutTime(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    attendance_id = db.Column(
        db.Integer,
        db.ForeignKey("attendance.id"),
        nullable=False
    )
    time_out = db.Column(db.String(5), nullable=False)
    time_in = db.Column(db.String(5), nullable=False)
    duration_minutes = db.Column(db.Integer, nullable=False)
    created_by = db.Column(db.Integer, db.ForeignKey("user.id"))


# =========================================================
# OT RECORD MODEL
# =========================================================

class OTRecord(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    project_id = db.Column(
        db.Integer,
        db.ForeignKey("project.id"),
        nullable=False
    )
    qc_name = db.Column(db.String(160), nullable=False)
    ot_date = db.Column(db.Date, nullable=False)
    ot_hours = db.Column(db.Float, nullable=False)
    reason = db.Column(db.Text, nullable=False)
    submitted_by = db.Column(
        db.Integer,
        db.ForeignKey("user.id"),
        nullable=True
    )
    created_at = db.Column(
        db.DateTime(timezone=True),
        default=now_ph,
        nullable=False
    )
    updated_at = db.Column(
        db.DateTime(timezone=True),
        default=now_ph,
        onupdate=now_ph
    )

    project = db.relationship("Project")
    submitter = db.relationship(
        "User",
        foreign_keys=[submitted_by]
    )


class Audit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    actor_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    action = db.Column(db.String(80), nullable=False)
    details = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime(timezone=True), default=now_ph)

# =========================================================
# SAFE DATABASE INITIALIZATION FOR RENDER / GUNICORN
# =========================================================
def migrate_roster_identity_column():
    """Add Roster.qc_user_id without modifying historical records."""
    inspector = db.inspect(db.engine)
    if "roster" not in inspector.get_table_names():
        return

    existing_columns = {
        column["name"]
        for column in inspector.get_columns("roster")
    }

    if "qc_user_id" not in existing_columns:
        # Works with the SQLite development DB and PostgreSQL/Supabase.
        with db.engine.begin() as connection:
            connection.exec_driver_sql(
                'ALTER TABLE roster ADD COLUMN qc_user_id '
                'INTEGER REFERENCES "user"(id) ON DELETE SET NULL'
            )
        app.logger.info("Added roster.qc_user_id identity column.")

    with db.engine.begin() as connection:
        connection.exec_driver_sql(
            "CREATE INDEX IF NOT EXISTS ix_roster_qc_user_id "
            "ON roster (qc_user_id)"
        )


with app.app_context():
    try:
        db.create_all()
        migrate_roster_identity_column()
        app.logger.info("Database tables checked/created and migrations applied.")
    except Exception:
        db.session.rollback()
        app.logger.exception("Database initialization/migration failed.")
        raise


# =========================================================
# HELPER FUNCTIONS
# =========================================================

def audit(action, details):
    db.session.add(
        Audit(
            actor_id=session.get("user_id"),
            action=action,
            details=details
        )
    )


def current_user():
    uid = session.get("user_id")
    return db.session.get(User, uid) if uid else None


def login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        u = current_user()

        if not u or not u.active:
            session.clear()
            return redirect(url_for("login"))

        return fn(*args, **kwargs)

    return wrapper


def admin_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        u = current_user()

        if not u or not u.active:
            session.clear()
            return redirect(url_for("login"))

        if u.role != "ADMIN":
            abort(403)

        return fn(*args, **kwargs)

    return wrapper


# ---------------------------------------------------------
# TEXT NORMALIZATION
# ---------------------------------------------------------

def normalize_text(value):
    """Normalize text to avoid whitespace and case mismatches."""
    value = unicodedata.normalize("NFKC", str(value or ""))
    return " ".join(value.split()).casefold()


def canonical_qc_name(value):
    """
    Convert both name formats into FIRST NAME LAST NAME.

    Example:
    DE VEYRA, VALEN -> VALEN DE VEYRA
    VALEN DE VEYRA  -> VALEN DE VEYRA
    """
    if not value:
        return ""

    value = normalize_text(value)

    if "," in value:
        surname, given_names = value.split(",", 1)
        value = f"{given_names} {surname}"

    return " ".join(value.split())


def qc_names_match(name1, name2):
    """Match FIRST NAME LAST NAME and LAST NAME, FIRST NAME."""
    normalized1 = canonical_qc_name(name1)
    normalized2 = canonical_qc_name(name2)

    return bool(
        normalized1
        and normalized2
        and normalized1 == normalized2
    )


# ---------------------------------------------------------
# PROJECT ACCESS
# ---------------------------------------------------------

def allowed_project_ids():
    u = current_user()

    if not u:
        return []

    if u.role == "ADMIN":
        return [
            p.id
            for p in Project.query.all()
        ]

    # Current multi-project assignments.
    ids = {
        p.id
        for p in u.assigned_projects
    }

    # Backward compatibility for legacy assignments.
    if u.assigned_project_id:
        ids.add(u.assigned_project_id)

    return sorted(ids)


# ---------------------------------------------------------
# SHARED QC ROSTERS
# ---------------------------------------------------------

def get_qc_shared_rosters(qc_user):
    """Return active roster rows from the projects assigned to a QC account.

    QC access is project-based. Roster names are display labels; no manual
    account-to-roster linking is required.
    """
    if not qc_user or qc_user.role != "QC":
        return []

    assigned_ids = set(allowed_project_ids_for_user(qc_user))
    if not assigned_ids:
        return []

    return Roster.query.filter(
        Roster.project_id.in_(assigned_ids),
        Roster.active.is_(True)
    ).order_by(Roster.project_id, Roster.qc_name).all()


def allowed_project_ids_for_user(user):
    """Project IDs assigned to a user, including the legacy assignment."""
    if not user:
        return set()
    ids = {project.id for project in user.assigned_projects}
    if user.assigned_project_id:
        ids.add(user.assigned_project_id)
    return ids



def get_shared_rosters_for_actor(roster):
    """
    Share Attendance and Cut-Time across projects assigned
    to the same QC account.

    The current actor must have access to the source roster.
    Sharing scope is based on the QC account's own assignments,
    not the current actor's project permissions.

    Unlinked legacy roster records remain separate.
    """

    actor = current_user()

    if not actor or not roster:
        return []

    # -----------------------------------------------------
    # VALIDATE CURRENT ACTOR ACCESS
    # -----------------------------------------------------

    actor_allowed_ids = set(
        allowed_project_ids()
    )

    if roster.project_id not in actor_allowed_ids:
        return []

    # -----------------------------------------------------
    # LEGACY UNLINKED ROSTER
    # -----------------------------------------------------

    if not roster.qc_user_id:

        normalized_name = " ".join(
            (roster.qc_name or "").split()
        ).casefold()

        matching_rosters = (
            Roster.query.filter(
                Roster.project_id == roster.project_id,
                Roster.qc_user_id.is_(None)
            ).order_by(
                Roster.id
            ).all()
        )

        return [
            item
            for item in matching_rosters
            if " ".join(
                (item.qc_name or "").split()
            ).casefold() == normalized_name
        ]
        
    # -----------------------------------------------------
    # GET THE QC ACCOUNT
    # -----------------------------------------------------

    qc_user = db.session.get(
        User,
        roster.qc_user_id
    )

    if not qc_user:
        return []

    # -----------------------------------------------------
    # GET THAT QC ACCOUNT'S ASSIGNED PROJECTS
    # -----------------------------------------------------

    qc_project_ids = {
        project.id
        for project in qc_user.assigned_projects
    }

    # Backward compatibility with legacy assignment.
    if qc_user.assigned_project_id:
        qc_project_ids.add(
            qc_user.assigned_project_id
        )

    # The source roster must belong to the QC's
    # actual assigned projects.
    if roster.project_id not in qc_project_ids:
        return []

    if not qc_project_ids:
        return []

    # -----------------------------------------------------
    # LOAD ROSTERS FOR THIS QC ACCOUNT ONLY
    # -----------------------------------------------------

    shared_rosters = (
        Roster.query.filter(
            Roster.project_id.in_(qc_project_ids),
            Roster.qc_user_id == qc_user.id
        ).order_by(
            Roster.project_id,
            Roster.id
        ).all()
    )

    return shared_rosters
    
# ---------------------------------------------------------
# PROJECT VALIDATION
# ---------------------------------------------------------

def project_or_404(project_id):

    if project_id not in allowed_project_ids():
        abort(403)

    project = db.session.get(Project, project_id)

    if not project:
        abort(404)

    return project


# ---------------------------------------------------------
# DATE PARSING
# ---------------------------------------------------------

def parse_work_date(value):
    """Accept common CSV dates and ODS date/datetime values."""

    if value is None or (
        isinstance(value, float) and math.isnan(value)
    ):
        raise ValueError("DATE is required.")

    if isinstance(value, (datetime, date)):
        return (
            value.date()
            if isinstance(value, datetime)
            else value
        )

    text_value = str(value).strip()

    if not text_value:
        raise ValueError("DATE is required.")

    # Handles values such as 2026-11-05 00:00:00.
    try:
        return datetime.fromisoformat(text_value).date()
    except ValueError:
        pass

    for fmt in (
        "%m/%d/%y",
        "%m/%d/%Y",
        "%d/%m/%Y",
        "%d-%m-%Y",
        "%m-%d-%Y",
    ):
        try:
            return datetime.strptime(
                text_value,
                fmt
            ).date()
        except ValueError:
            continue

    try:
        return date.fromisoformat(text_value[:10])
    except ValueError:
        raise ValueError(
            f"Invalid DATE value: {text_value}"
        )



# =========================================================
# TEMPORARY OT DATABASE SETUP
# =========================================================

@app.route("/admin/setup-ot-table")
@login_required
def setup_ot_table():
    u = current_user()

    if u.role != "ADMIN":
        abort(403)

    try:
        db.create_all()
        db.session.commit()
        flash("OT database table created successfully!", "success")

    except Exception:
        db.session.rollback()
        app.logger.exception("OT table creation failed")
        flash("Unable to create OT table. Check application logs.", "error")

    return redirect(url_for("ot_records"))


# =========================================================
# REQUEST AND TEMPLATE CONFIGURATION
# =========================================================

# Widen the existing attendance.time_left column without changing any records.
_attendance_time_left_schema_checked = False


@app.before_request
def ensure_attendance_time_left_capacity():
    global _attendance_time_left_schema_checked
    if _attendance_time_left_schema_checked:
        return

    try:
        if db.engine.dialect.name == "postgresql":
            columns = inspect(db.engine).get_columns("attendance")
            time_left_column = next(
                (column for column in columns if column["name"] == "time_left"),
                None
            )
            current_length = (
                getattr(time_left_column.get("type"), "length", None)
                if time_left_column else None
            )
            if time_left_column and current_length is not None and current_length < 40:
                with db.engine.begin() as connection:
                    connection.execute(text(
                        "ALTER TABLE attendance ALTER COLUMN time_left TYPE VARCHAR(40)"
                    ))
        _attendance_time_left_schema_checked = True
    except Exception:
        app.logger.exception("Could not widen attendance.time_left column")
        raise


@app.before_request
def office_ip_gate():
    allowed = {
        x.strip()
        for x in os.environ.get(
            "OFFICE_IP_ALLOWLIST", ""
        ).split(",")
        if x.strip()
    }

    if not allowed or request.endpoint in ("static", "health"):
        return

    remote = request.remote_addr or ""

    if remote not in allowed:
        abort(403)


@app.context_processor
def inject_user():
    return {
        "current_user": current_user(),
        "ph_now": now_ph()
    }


# =========================================================
# HEALTH CHECK
# =========================================================

@app.get("/health")
def health():
    return {"status": "ok"}


# =========================================================
# TEMPORARY FIRST ADMIN SETUP
# Remove this route after confirming Admin setup is complete.
# =========================================================

@app.route("/initial-admin", methods=["GET", "POST"])
def initial_admin():
    setup_key = os.environ.get("ADMIN_SETUP_KEY", "")

    if not setup_key:
        abort(404)

    db.create_all()

    if User.query.filter_by(role="ADMIN").first():
        return "An Admin account already exists. Setup is closed.", 410

    if request.method == "POST":
        submitted_key = request.form.get("setup_key", "")

        if not secrets.compare_digest(submitted_key, setup_key):
            abort(403)

        name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm_password", "")

        if not name or not username:
            return "Name and username are required.", 400

        if len(password) < 12:
            return "Password must be at least 12 characters.", 400

        if password != confirm:
            return "Passwords do not match.", 400

        if User.query.filter_by(username=username).first():
            return "Username already exists.", 400

        admin = User(
            full_name=name,
            username=username,
            password_hash=generate_password_hash(password),
            role="ADMIN"
        )

        db.session.add(admin)
        db.session.commit()

        return "Admin account created successfully! You can now log in."

    return render_template_string("""
        <!DOCTYPE html>
        <html>
        <head>
            <title>Initial Admin Setup</title>
            <meta name="viewport" content="width=device-width, initial-scale=1">
            <style>
                body {
                    font-family: Arial, sans-serif;
                    background: #f3f4f6;
                    padding: 30px 15px;
                }
                .container {
                    max-width: 420px;
                    margin: 30px auto;
                    background: white;
                    padding: 25px;
                    border-radius: 10px;
                }
                input {
                    width: 100%;
                    padding: 11px;
                    margin: 7px 0 16px;
                    box-sizing: border-box;
                }
                button {
                    width: 100%;
                    padding: 12px;
                    background: #2563eb;
                    color: white;
                    border: 0;
                    border-radius: 5px;
                    cursor: pointer;
                }
            </style>
        </head>
        <body>
            <div class="container">
                <h2>Create First Admin Account</h2>
                <form method="POST">
                    <input type="hidden" name="csrf_token" value="{{ csrf_token() }}">
                    <label>Setup Key</label>
                    <input type="password" name="setup_key" required>

                    <label>Full Name</label>
                    <input type="text" name="full_name" required>

                    <label>Username</label>
                    <input type="text" name="username" required>

                    <label>Password (at least 12 characters)</label>
                    <input type="password" name="password" minlength="12" required>

                    <label>Confirm Password</label>
                    <input type="password" name="confirm_password" minlength="12" required>

                    <button type="submit">Create Admin</button>
                </form>
            </div>
        </body>
        </html>
    """)


# =========================================================
# LOGIN AND LOGOUT
# =========================================================

@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")

        u = User.query.filter_by(
            username=username,
            active=True
        ).first()

        if u and check_password_hash(u.password_hash, password):
            session.clear()
            session["user_id"] = u.id
            return redirect(url_for("dashboard"))

        flash("Invalid username or password.", "error")

    return render_template("login.html")


@app.post("/logout")
@login_required
def logout():
    session.clear()
    return redirect(url_for("login"))


# =========================================================
# DASHBOARD
# =========================================================

@app.get("/")
@login_required
def dashboard():
    u = current_user()

    # -----------------------------------------------------
    # PROJECT ACCESS
    # -----------------------------------------------------

    if u.role == "ADMIN":
        projects = Project.query.order_by(
            Project.name
        ).all()

        allowed_ids = [
            p.id for p in projects
        ]

    else:
        allowed_ids = allowed_project_ids()

        projects = (
            Project.query.filter(
                Project.id.in_(allowed_ids)
            ).order_by(
                Project.name
            ).all()
            if allowed_ids
            else []
        )

    if u.role != "ADMIN" and not allowed_ids:
        abort(
            403,
            description="No assigned projects."
        )

    # -----------------------------------------------------
    # PROJECT FILTER
    # -----------------------------------------------------

    requested_ids = [
        pid.strip()
        for pid in request.args.getlist("project_ids")
        if pid.strip()
    ]

    if not requested_ids:
        old_selected = request.args.get(
            "project_id",
            ""
        ).strip()

        if old_selected == "all":
            requested_ids = [
                str(pid) for pid in allowed_ids
            ]

        elif old_selected:
            requested_ids = [old_selected]

        else:
            requested_ids = [
                str(pid) for pid in allowed_ids
            ]

    try:
        requested_ids = list(
            dict.fromkeys(
                int(pid)
                for pid in requested_ids
            )
        )

    except (ValueError, TypeError):
        abort(400)

    # Validate every requested project.
    if any(
        pid not in allowed_ids
        for pid in requested_ids
    ):
        abort(403)

    if u.role != "ADMIN" and not requested_ids:
        abort(
            400,
            description="No projects selected."
        )

    selected_project_ids = requested_ids

    # -----------------------------------------------------
    # WORK DATE
    # -----------------------------------------------------

    work_date = request.args.get(
        "date",
        now_ph().date().isoformat()
    )

    try:
        day = date.fromisoformat(work_date)

    except (ValueError, TypeError):
        day = now_ph().date()

    project_names = {
        p.id: p.name
        for p in projects
    }

    # -----------------------------------------------------
    # PERFORMANCE
    # -----------------------------------------------------

    if selected_project_ids:

        perf = Performance.query.filter(
            Performance.project_id.in_(
                selected_project_ids
            ),
            Performance.work_date == day
        ).order_by(
            Performance.project_id,
            Performance.qc_name,
            Performance.qc_assigned,
            Performance.id
        ).all()

    else:
        perf = []

    # -----------------------------------------------------
    # PERFORMANCE SUMMARY
    # -----------------------------------------------------

    workload = sum(
        record.workload or 0
        for record in perf
    )

    total_manhours = sum(
        record.manhours or 0
        for record in perf
    )

    avg_speed = (
        workload / total_manhours
        if total_manhours > 0
        else None
    )

    # -----------------------------------------------------
    # RENDER DASHBOARD
    # -----------------------------------------------------

    return render_template(
        "dashboard.html",

        projects=projects,
        project_names=project_names,

        selected=selected_project_ids,
        selected_project_ids=selected_project_ids,

        day=day,

        # Performance data.
        perf=perf,

        # Performance summary.
        workload=workload,
        avg_speed=avg_speed
    )


# =========================================================
# QC ATTENDANCE
# =========================================================

@app.get("/qc-attendance")
@login_required
def qc_attendance():
    u = current_user()

    # -----------------------------------------------------
    # PROJECT ACCESS
    # -----------------------------------------------------

    if u.role == "ADMIN":
        projects = Project.query.order_by(
            Project.name
        ).all()

        allowed_ids = [
            p.id for p in projects
        ]

    else:
        allowed_ids = allowed_project_ids()

        projects = (
            Project.query.filter(
                Project.id.in_(allowed_ids)
            ).order_by(
                Project.name
            ).all()
            if allowed_ids
            else []
        )

    if u.role != "ADMIN" and not allowed_ids:
        abort(
            403,
            description="No assigned projects."
        )

    # -----------------------------------------------------
    # PROJECT FILTER
    # -----------------------------------------------------

    requested_ids = [
        pid.strip()
        for pid in request.args.getlist("project_ids")
        if pid.strip()
    ]

    if not requested_ids:
        old_selected = request.args.get(
            "project_id",
            ""
        ).strip()

        if old_selected == "all":
            requested_ids = [
                str(pid) for pid in allowed_ids
            ]

        elif old_selected:
            requested_ids = [old_selected]

        else:
            requested_ids = [
                str(pid) for pid in allowed_ids
            ]

    try:
        requested_ids = list(
            dict.fromkeys(
                int(pid)
                for pid in requested_ids
            )
        )

    except (ValueError, TypeError):
        abort(400)

    if any(
        pid not in allowed_ids
        for pid in requested_ids
    ):
        abort(403)

    if u.role != "ADMIN" and not requested_ids:
        abort(
            400,
            description="No projects selected."
        )

    selected_project_ids = requested_ids

    # -----------------------------------------------------
    # WORK DATE
    # -----------------------------------------------------

    work_date = request.args.get(
        "date",
        now_ph().date().isoformat()
    )

    try:
        day = date.fromisoformat(work_date)

    except (ValueError, TypeError):
        day = now_ph().date()

    project_names = {
        p.id: p.name
        for p in projects
    }

   
    # -----------------------------------------------------
    # LOAD SELECTED ACTIVE ROSTERS
    # -----------------------------------------------------

    selected_rosters = (
        Roster.query.filter(
            Roster.project_id.in_(
                selected_project_ids
            ),
            Roster.active.is_(True)
        ).order_by(
            Roster.project_id,
            Roster.qc_name
        ).all()
        if selected_project_ids
        else []
    )

    # -----------------------------------------------------
    # GROUP ATTENDANCE BY QC ACCOUNT ID
    # -----------------------------------------------------

    grouped_rosters = {}

    for person in selected_rosters:

        if person.qc_user_id:
            # Linked QC accounts are grouped by account ID.
            group_key = f"user:{person.qc_user_id}"

        else:
            # Group unlinked legacy roster records
            # with the same normalized name in the same project.
            normalized_name = " ".join(
                (person.qc_name or "").split()
            ).casefold()

            group_key = (
                f"legacy:{person.project_id}:{normalized_name}"
            )

        shared_rosters = get_shared_rosters_for_actor(
            person
        )

        # Do not bypass QC assignment validation.
        if not shared_rosters:
            continue

        if group_key not in grouped_rosters:
            grouped_rosters[group_key] = {
                "qc_name": person.qc_name,
                "roster": person,
                "roster_id": person.id,
                "shared_rosters": {},
                "project_names": set()
            }

        group = grouped_rosters[group_key]

        # Combine all roster records without duplicates.
        for shared_roster in shared_rosters:
            group["shared_rosters"][
                shared_roster.id
            ] = shared_roster

            group["project_names"].add(
                project_names.get(
                    shared_roster.project_id,
                    "Unknown Project"
                )
            )

        # Prefer the selected roster for display.
        if person.project_id in selected_project_ids:
            group["roster"] = person
            group["roster_id"] = person.id
            group["qc_name"] = person.qc_name


    # -----------------------------------------------------
    # LOAD SHARED ATTENDANCE AND CUT-TIME HISTORY
    # -----------------------------------------------------

    roster_groups = []

    for group in grouped_rosters.values():

        shared_roster_ids = list(
            group["shared_rosters"].keys()
        )

        attendance_records = (
            Attendance.query.filter(
                Attendance.roster_id.in_(
                    shared_roster_ids
                ),
                Attendance.work_date == day
            ).order_by(
                Attendance.id.desc()
            ).all()
            if shared_roster_ids
            else []
        )

        # Select most recently updated Attendance record.
        attendance = None

        if attendance_records:
            attendance = max(
                attendance_records,
                key=lambda record: (
                    record.updated_at.isoformat()
                    if record.updated_at
                    else "",
                    record.id
                )
            )

        # -------------------------------------------------
        # CUT-TIME HISTORY
        # -------------------------------------------------

        attendance_ids = [
            record.id
            for record in attendance_records
        ]

        displayed_cut_times = (
            CutTime.query.filter(
                CutTime.attendance_id.in_(
                    attendance_ids
                )
            ).order_by(
                CutTime.id
            ).all()
            if attendance_ids
            else []
        )

        total_cut_time = sum(
            item.duration_minutes or 0
            for item in displayed_cut_times
        )

        roster_groups.append({
            "qc_name": group["qc_name"],
            "roster": group["roster"],
            "roster_id": group["roster_id"],
            "attendance": attendance,
            "cut_times": displayed_cut_times,
            "total_cut_time": total_cut_time,
            "project_label": ", ".join(
                sorted(group["project_names"])
            )
        })

    # -----------------------------------------------------
    # SORT QC ATTENDANCE
    # -----------------------------------------------------

    roster_groups.sort(
        key=lambda item: item["qc_name"].casefold()
    )

    # -----------------------------------------------------
    # ATTENDANCE SUMMARY
    # -----------------------------------------------------

    present = sum(
        1
        for group in roster_groups
        if (
            group["attendance"]
            and group["attendance"].status in ("PRESENT", "LATE IN", "HALF DAY")
        )
    )

    absent = sum(
        1
        for group in roster_groups
        if (
            group["attendance"]
            and group["attendance"].status in (
                "ABSENT",
                "LEAVE"
            )
        )
    )

    total = present + absent

    # -----------------------------------------------------
    # RENDER QC ATTENDANCE
    # -----------------------------------------------------

    return render_template(
        "qc_attendance.html",

        projects=projects,
        project_names=project_names,

        selected=selected_project_ids,
        selected_project_ids=selected_project_ids,

        day=day,

        roster=selected_rosters,
        roster_groups=roster_groups,

        present=present,
        absent=absent,

        present_pct=(
            round(present / total * 100)
            if total
            else 0
        ),

        absent_pct=(
            round(absent / total * 100)
            if total
            else 0
        )
    )


# =========================================================
# ATTENDANCE
# =========================================================

@app.post("/attendance/<int:roster_id>")
@login_required
def update_attendance(roster_id):
    roster = db.session.get(Roster, roster_id)

    allowed_ids = set(allowed_project_ids())

    # -----------------------------------------------------
    # VALIDATE ROSTER AND PROJECT ACCESS
    # -----------------------------------------------------

    if not roster:
        app.logger.error(
            "ATTENDANCE 403: Roster not found | Roster ID: %s",
            roster_id
        )
        abort(403)

    if roster.project_id not in allowed_ids:
        app.logger.error(
            "ATTENDANCE 403: Unauthorized roster project | "
            "Roster ID: %s | Project ID: %s | Allowed: %s",
            roster.id,
            roster.project_id,
            sorted(allowed_ids)
        )
        abort(403)

    # -----------------------------------------------------
    # GET SELECTED PROJECTS
    # -----------------------------------------------------

    selected_ids = request.form.getlist("project_ids")

    if not selected_ids:
        selected_ids = [str(roster.project_id)]

    try:
        selected_ids = list(dict.fromkeys(
            int(pid) for pid in selected_ids
        ))
    except (ValueError, TypeError):
        app.logger.error(
            "ATTENDANCE 400: Invalid project IDs | Submitted: %s",
            request.form.getlist("project_ids")
        )
        abort(400)

    if any(pid not in allowed_ids for pid in selected_ids):
        app.logger.error(
            "ATTENDANCE 403: Selected unauthorized projects | "
            "Selected: %s | Allowed: %s",
            selected_ids,
            sorted(allowed_ids)
        )
        abort(403)

    if roster.project_id not in selected_ids:
        selected_ids.append(roster.project_id)

    def dashboard_redirect(work_date=None):
        redirect_args = {
            "project_ids": selected_ids
        }

        if work_date:
            redirect_args["date"] = work_date.isoformat()

        return redirect(
            url_for("qc_attendance", **redirect_args)
        )

    # -----------------------------------------------------
    # VALIDATE ATTENDANCE DATE
    # -----------------------------------------------------

    try:
        work_date = date.fromisoformat(
            request.form.get("work_date", "")
        )
    except (ValueError, TypeError):
        flash("Invalid attendance date.", "error")
        return dashboard_redirect()

    # -----------------------------------------------------
    # VALIDATE ATTENDANCE STATUS
    # -----------------------------------------------------

    status = request.form.get(
        "status", ""
    ).strip().upper()

    allowed_statuses = (
        "PRESENT",
        "ABSENT",
        "UNDERTIME",
        "LATE IN",
        "HALF DAY",  # Keep existing HALF DAY records readable/edit-safe.
        "LEAVE"
    )

    if status not in allowed_statuses:
        abort(400)

    # -----------------------------------------------------
    # VALIDATE LEAVE TYPE AND REASON
    # -----------------------------------------------------

    leave_type = None
    leave_reason = None

    if status == "LEAVE":
        leave_type = request.form.get(
            "leave_type", ""
        ).strip().upper()

        if leave_type not in (
            "VACATION",
            "SICK",
            "MATERNITY",
            "OTHERS"
        ):
            flash(
                "Please select a valid Leave Type.",
                "error"
            )
            return dashboard_redirect(work_date)

        if leave_type == "OTHERS":
            leave_reason = request.form.get(
                "leave_reason", ""
            ).strip()

            if not leave_reason:
                flash(
                    "Please provide a reason for Other Leave.",
                    "error"
                )
                return dashboard_redirect(work_date)

            if len(leave_reason) > 255:
                flash(
                    "Leave reason must not exceed 255 characters.",
                    "error"
                )
                return dashboard_redirect(work_date)

    # -----------------------------------------------------
    # VALIDATE UNDERTIME / LATE IN TIME
    # -----------------------------------------------------

    time_left = None

    if status == "UNDERTIME":
        time_left = request.form.get(
            "time_left", ""
        ).strip() or None

        if not time_left:
            flash(
                "Time is required for UNDERTIME.",
                "error"
            )
            return dashboard_redirect(work_date)

    elif status == "LATE IN":
        late_in_time = request.form.get(
            "late_in_time", ""
        ).strip()

        if not late_in_time:
            flash(
                "Time is required for LATE IN.",
                "error"
            )
            return dashboard_redirect(work_date)

        try:
            parsed_late_in_time = datetime.strptime(late_in_time, "%H:%M")
        except ValueError:
            flash(
                "Please enter a valid LATE IN time.",
                "error"
            )
            return dashboard_redirect(work_date)

        time_left = parsed_late_in_time.strftime("%I:%M %p")

    elif status == "HALF DAY":
        # Preserve existing legacy records without requiring the removed
        # start/end input fields again.
        time_left = request.form.get(
            "legacy_half_day_time_left", ""
        ).strip()

        if not time_left:
            flash(
                "This is an existing HALF DAY record. Select a new attendance status to update it.",
                "error"
            )
            return dashboard_redirect(work_date)

    # -----------------------------------------------------
    # GET SHARED QC ROSTERS
    # -----------------------------------------------------

    shared_rosters = get_shared_rosters_for_actor(
        roster
    )

    if not shared_rosters:
        app.logger.error(
            "ATTENDANCE 403: No shared rosters found | "
            "QC Name: %s | Roster ID: %s | Project ID: %s | "
            "User: %s | Allowed Projects: %s",
            roster.qc_name,
            roster.id,
            roster.project_id,
            current_user().username,
            sorted(allowed_ids)
        )
        abort(403)

    shared_roster_ids = {
        item.id for item in shared_rosters
    }

    if roster.id not in shared_roster_ids:
        app.logger.error(
            "ATTENDANCE 403: Source roster missing from "
            "shared rosters | QC Name: %s | Roster ID: %s | "
            "Shared Roster IDs: %s",
            roster.qc_name,
            roster.id,
            sorted(shared_roster_ids)
        )
        abort(403)

    # -----------------------------------------------------
    # UPDATE OR CREATE ATTENDANCE ACROSS ASSIGNED PROJECTS
    # -----------------------------------------------------

    updated_count = 0

    for shared_roster in shared_rosters:

        attendance = Attendance.query.filter_by(
            roster_id=shared_roster.id,
            work_date=work_date
        ).first()

        # Do not create new attendance for inactive rosters.
        # Existing historical attendance may still be updated.
        if not shared_roster.active and not attendance:
            continue

        if not attendance:
            attendance = Attendance(
                roster_id=shared_roster.id,
                project_id=shared_roster.project_id,
                work_date=work_date
            )
            db.session.add(attendance)

        attendance.status = status
        attendance.leave_type = leave_type
        attendance.leave_reason = leave_reason
        attendance.time_left = time_left
        attendance.updated_by = current_user().id

        updated_count += 1

    # -----------------------------------------------------
    # AUDIT LOG
    # -----------------------------------------------------

    audit(
        "ATTENDANCE_UPDATE",
        f"{roster.qc_name} | {work_date} | "
        f"{status} | Leave Type: {leave_type or 'N/A'} | "
        f"Leave Reason: {leave_reason or 'N/A'} | "
        f"Updated roster records: {updated_count}"
    )

    # -----------------------------------------------------
    # SAVE
    # -----------------------------------------------------

    db.session.commit()

    flash(
        "Attendance saved across assigned projects.",
        "success"
    )

    return dashboard_redirect(work_date)


# =========================================================
# CUT-TIME
# =========================================================

@app.post("/cut-time/<int:roster_id>")
@login_required
def add_cut_time(roster_id):
    roster = db.session.get(Roster, roster_id)

    allowed_ids = set(allowed_project_ids())

    if not roster or roster.project_id not in allowed_ids:
        abort(403)

    # Do not allow adding cut-time from an inactive roster.
    if not roster.active:
        abort(403)

    selected_ids = request.form.getlist("project_ids")

    if not selected_ids:
        selected_ids = [str(roster.project_id)]

    try:
        selected_ids = list(dict.fromkeys(
            int(pid) for pid in selected_ids
        ))
    except (ValueError, TypeError):
        abort(400)

    if any(pid not in allowed_ids for pid in selected_ids):
        abort(403)

    if roster.project_id not in selected_ids:
        selected_ids.append(roster.project_id)

    def dashboard_redirect(work_date=None):
        redirect_args = {"project_ids": selected_ids}

        if work_date:
            redirect_args["date"] = work_date.isoformat()

        return redirect(
            url_for("qc_attendance", **redirect_args)
        )

    try:
        work_date = date.fromisoformat(
            request.form.get("work_date", "")
        )
    except (ValueError, TypeError):
        flash("Invalid cut-time date.", "error")
        return dashboard_redirect()

    # Resolve shared QC rosters.
    shared_rosters = get_shared_rosters_for_actor(roster)

    if not shared_rosters:
        app.logger.error(
            "CUT-TIME 403: No shared rosters found | "
            "QC Name: %s | Roster ID: %s | Project ID: %s | "
            "Actor: %s | Allowed Projects: %s",
            roster.qc_name,
            roster.id,
            roster.project_id,
            current_user().username,
            sorted(allowed_ids)
        )
        abort(403)

    shared_roster_ids = {
        item.id for item in shared_rosters
    }

    if roster.id not in shared_roster_ids:
        app.logger.error(
            "CUT-TIME 403: Source roster missing | "
            "QC Name: %s | Roster ID: %s | Shared IDs: %s",
            roster.qc_name,
            roster.id,
            sorted(shared_roster_ids)
        )
        abort(403)

    # Only active roster entries receive new cut-time records.
    active_shared_rosters = [
        item for item in shared_rosters
        if item.active
    ]

    if not active_shared_rosters:
        flash(
            "No active roster entries found for this QC.",
            "error"
        )
        return dashboard_redirect(work_date)

    out_s = request.form.get("time_out", "").strip()
    in_s = request.form.get("time_in", "").strip()

    try:
        t1 = time.fromisoformat(out_s)
        t2 = time.fromisoformat(in_s)

        mins = int((
            datetime.combine(date.today(), t2)
            - datetime.combine(date.today(), t1)
        ).total_seconds() / 60) % 1440

        if mins == 0:
            raise ValueError()

    except (ValueError, TypeError):
        flash(
            "Enter valid different Time Out and Time In values.",
            "error"
        )
        return dashboard_redirect(work_date)

    out_s = t1.strftime("%H:%M")
    in_s = t2.strftime("%H:%M")

    try:
        # Keep attendance synchronized by the attendance route, but store
        # each cut-time session only once to avoid duplicate sessions.
        source_attendance = Attendance.query.filter_by(
            roster_id=roster.id,
            work_date=work_date
        ).first()

        if not source_attendance:
            source_attendance = Attendance(
                roster_id=roster.id,
                project_id=roster.project_id,
                work_date=work_date,
                status="PRESENT",
                updated_by=current_user().id
            )
            db.session.add(source_attendance)
            db.session.flush()

        db.session.add(
            CutTime(
                attendance_id=source_attendance.id,
                time_out=out_s,
                time_in=in_s,
                duration_minutes=mins,
                created_by=current_user().id
            )
        )

        audit(
            "CUT_TIME_ADD",
            f"{roster.qc_name} | {work_date} | "
            f"{out_s}-{in_s} | {mins} minutes | "
            f"Single shared QC session"
        )

        db.session.commit()

    except Exception:
        db.session.rollback()

        app.logger.exception(
            "Failed to save shared cut-time."
        )

        flash(
            "Unable to save cut-time. No project records were changed.",
            "error"
        )

        return dashboard_redirect(work_date)

    flash(
        "Cut-time session added successfully.",
        "success"
    )

    return dashboard_redirect(work_date)



# =========================================================
# CSV / ODS PERFORMANCE UPLOAD
# =========================================================

@app.post("/upload")
@login_required
def upload_csv():
    u = current_user()

    # -----------------------------------------------------
    # GET SELECTED PROJECTS
    # -----------------------------------------------------

    submitted_ids = request.form.getlist("project_ids")

    # Backward compatibility with the existing single-project form.
    if not submitted_ids:
        single_id = request.form.get("project_id", type=int)

        if single_id:
            submitted_ids = [str(single_id)]

    try:
        selected_ids = list(dict.fromkeys(
            int(pid) for pid in submitted_ids
        ))
    except (ValueError, TypeError):
        abort(400)

    if not selected_ids:
        flash(
            "Please select at least one project.",
            "error"
        )
        return redirect(url_for("dashboard"))

    # -----------------------------------------------------
    # VALIDATE PROJECT ACCESS
    # -----------------------------------------------------

    allowed_ids = allowed_project_ids()

    if any(pid not in allowed_ids for pid in selected_ids):
        abort(403)

    selected_projects = (
        Project.query
        .filter(Project.id.in_(selected_ids))
        .all()
    )

    if len(selected_projects) != len(selected_ids):
        abort(404)

    # -----------------------------------------------------
    # GET UPLOADED FILE
    # -----------------------------------------------------

    f = request.files.get("file")

    if not f or not f.filename:
        flash(
            "Please select a CSV or ODS file.",
            "error"
        )
        return redirect(url_for(
            "dashboard",
            project_ids=selected_ids
        ))

    filename = secure_filename(f.filename)
    extension = os.path.splitext(filename)[1].lower()

    if extension not in (".csv", ".ods"):
        flash(
            "Only CSV and ODS files are accepted.",
            "error"
        )
        return redirect(url_for(
            "dashboard",
            project_ids=selected_ids
        ))

    try:
        # -------------------------------------------------
        # READ CSV / ODS
        # -------------------------------------------------

        raw_data = f.read()

        if not raw_data:
            raise ValueError(
                "The uploaded file is empty."
            )

        if extension == ".csv":
            decoded = None

            for encoding in (
                "utf-8-sig",
                "cp1252",
                "latin-1"
            ):
                try:
                    decoded = raw_data.decode(encoding)
                    break
                except UnicodeDecodeError:
                    continue

            if decoded is None:
                raise ValueError(
                    "Unable to read CSV encoding."
                )

            dataframe = pd.read_csv(
                io.StringIO(decoded),
                dtype=str
            )

        else:
            dataframe = pd.read_excel(
                io.BytesIO(raw_data),
                engine="odf"
            )

        # -------------------------------------------------
        # NORMALIZE COLUMN HEADERS
        # -------------------------------------------------

        dataframe.columns = [
            " ".join(
                unicodedata.normalize(
                    "NFKC",
                    str(column)
                ).strip().upper().split()
            )
            for column in dataframe.columns
        ]

        # Support PRESENT OR ABSENT as STATUS.
        if (
            "PRESENT OR ABSENT" in dataframe.columns
            and "STATUS" not in dataframe.columns
        ):
            dataframe.rename(
                columns={
                    "PRESENT OR ABSENT": "STATUS"
                },
                inplace=True
            )

        # -------------------------------------------------
        # VALIDATE REQUIRED COLUMNS
        # -------------------------------------------------

        required = {
            "QC NAME",
            "MANHOURS",
            "WORKLOAD",
            "DATE"
        }

        missing = required - set(dataframe.columns)

        if missing:
            raise ValueError(
                "Missing required column(s): "
                + ", ".join(sorted(missing))
                + ". Required columns: "
                "QC NAME, MANHOURS, WORKLOAD, DATE."
            )

        # Multiple projects require PROJECT column.
        if (
            len(selected_ids) > 1
            and "PROJECT" not in dataframe.columns
        ):
            raise ValueError(
                "The PROJECT column is required when uploading "
                "to multiple projects. Please include the exact "
                "project name for every row."
            )

        # -------------------------------------------------
        # PROJECT LOOKUP
        # -------------------------------------------------

        selected_project_map = {
            normalize_text(project.name): project
            for project in selected_projects
        }

        count = 0
        skipped_rows = 0
        imported_by_project = {}

        # Cache existing Performance records.
        performance_cache = {}

        # Track repeated QC ASSIGNED occurrences.
        performance_occurrences = {}

        has_assigned_column = (
            "QC ASSIGNED" in dataframe.columns
        )

        # -------------------------------------------------
        # PROCESS UPLOAD ROWS
        # -------------------------------------------------

        for row_number, (_, record) in enumerate(
            dataframe.iterrows(),
            start=2
        ):
            # ---------------------------------------------
            # QC NAME
            # ---------------------------------------------

            qc_value = record.get("QC NAME")

            qc_name = (
                str(qc_value).strip()
                if pd.notna(qc_value)
                else ""
            )

            if not qc_name:
                skipped_rows += 1
                continue

            # ---------------------------------------------
            # DESTINATION PROJECT
            # ---------------------------------------------

            if "PROJECT" in dataframe.columns:
                project_value = record.get("PROJECT")

                csv_project = (
                    str(project_value).strip()
                    if pd.notna(project_value)
                    else ""
                )

                if len(selected_ids) > 1:

                    if not csv_project:
                        raise ValueError(
                            f"PROJECT is blank on row {row_number} "
                            f"for {qc_name}."
                        )

                    destination_project = (
                        selected_project_map.get(
                            normalize_text(csv_project)
                        )
                    )

                    if not destination_project:
                        raise ValueError(
                            f"Unknown or unselected project on row "
                            f"{row_number} for {qc_name}: "
                            f"'{csv_project}'."
                        )

                else:
                    destination_project = selected_projects[0]

                    if (
                        csv_project
                        and normalize_text(csv_project)
                        != normalize_text(
                            destination_project.name
                        )
                    ):
                        raise ValueError(
                            f"Project mismatch on row {row_number} "
                            f"for {qc_name}. File project: "
                            f"'{csv_project}' | Selected project: "
                            f"'{destination_project.name}'."
                        )

            else:
                destination_project = selected_projects[0]

            # ---------------------------------------------
            # VALIDATE STATUS
            # ---------------------------------------------

            if "STATUS" in dataframe.columns:
                status_value = record.get("STATUS")

                status = (
                    str(status_value).strip().upper()
                    if pd.notna(status_value)
                    else ""
                )

                if status and status not in (
                    "PRESENT",
                    "ABSENT"
                ):
                    raise ValueError(
                        f"Invalid STATUS on row {row_number} "
                        f"for {qc_name}. "
                        "Allowed values are PRESENT or ABSENT."
                    )

            # ---------------------------------------------
            # VALIDATE DATE
            # ---------------------------------------------

            try:
                d = parse_work_date(
                    record.get("DATE")
                )
            except ValueError as exc:
                raise ValueError(
                    f"Row {row_number}, {qc_name}: {exc}"
                )

            # ---------------------------------------------
            # VALIDATE MANHOURS
            # ---------------------------------------------

            manhours_value = record.get("MANHOURS")

            try:
                mh_text = (
                    str(manhours_value).strip()
                    if pd.notna(manhours_value)
                    else ""
                )

                mh = (
                    float(mh_text)
                    if mh_text
                    else None
                )

            except (ValueError, TypeError):
                raise ValueError(
                    f"Invalid MANHOURS value on row "
                    f"{row_number} for {qc_name}."
                )

            # ---------------------------------------------
            # VALIDATE WORKLOAD
            # ---------------------------------------------

            workload_value = record.get("WORKLOAD")

            try:
                wl_text = (
                    str(workload_value).strip()
                    if pd.notna(workload_value)
                    else ""
                )

                wl = (
                    float(wl_text)
                    if wl_text
                    else 0.0
                )

            except (ValueError, TypeError):
                raise ValueError(
                    f"Invalid WORKLOAD value on row "
                    f"{row_number} for {qc_name}."
                )

            if (
                (
                    mh is not None
                    and (
                        not math.isfinite(mh)
                        or mh < 0
                    )
                )
                or not math.isfinite(wl)
                or wl < 0
            ):
                raise ValueError(
                    f"Negative or invalid MANHOURS/WORKLOAD "
                    f"on row {row_number} for {qc_name}."
                )

            # ---------------------------------------------
            # QC ASSIGNED
            # ---------------------------------------------

            assigned_value = record.get("QC ASSIGNED")

            qc_assigned = (
                str(assigned_value).strip()
                if pd.notna(assigned_value)
                else ""
            )

            # ---------------------------------------------
            # REMARKS
            # ---------------------------------------------

            remarks_value = record.get("REMARKS")

            remarks = (
                str(remarks_value).strip()
                if pd.notna(remarks_value)
                else ""
            )

            # ---------------------------------------------
            # FIND OR CREATE PERFORMANCE RECORD
            # ---------------------------------------------

            base_key = (
                destination_project.id,
                normalize_text(qc_name),
                d
            )

            if base_key not in performance_cache:
                performance_cache[base_key] = (
                    Performance.query
                    .filter_by(
                        project_id=destination_project.id,
                        work_date=d
                    )
                    .order_by(Performance.id)
                    .all()
                )

            matching_records = [
                existing
                for existing in performance_cache[base_key]
                if normalize_text(existing.qc_name)
                == normalize_text(qc_name)
            ]

            if has_assigned_column:

                assignment_key = normalize_text(
                    qc_assigned or ""
                )

                matching_records = [
                    existing
                    for existing in matching_records
                    if normalize_text(
                        existing.qc_assigned or ""
                    ) == assignment_key
                ]

                occurrence_key = (
                    base_key + (assignment_key,)
                )

                occurrence_index = (
                    performance_occurrences.get(
                        occurrence_key,
                        0
                    )
                )

                performance_occurrences[occurrence_key] = (
                    occurrence_index + 1
                )

                if occurrence_index < len(matching_records):

                    item = matching_records[
                        occurrence_index
                    ]

                else:
                    item = Performance(
                        project_id=destination_project.id,
                        qc_name=qc_name,
                        work_date=d
                    )

                    db.session.add(item)
                    performance_cache[base_key].append(item)

            else:

                if matching_records:
                    item = matching_records[0]

                else:
                    item = Performance(
                        project_id=destination_project.id,
                        qc_name=qc_name,
                        work_date=d
                    )

                    db.session.add(item)
                    performance_cache[base_key].append(item)

            # ---------------------------------------------
            # UPDATE PERFORMANCE ONLY
            # ---------------------------------------------

            item.manhours = mh
            item.workload = wl

            if has_assigned_column:
                item.qc_assigned = qc_assigned or None

            if "REMARKS" in dataframe.columns:
                item.remarks = remarks or None

            count += 1

            imported_by_project[
                destination_project.name
            ] = (
                imported_by_project.get(
                    destination_project.name,
                    0
                ) + 1
            )

        # -------------------------------------------------
        # AUDIT LOG
        # -------------------------------------------------

        project_summary = "; ".join(
            f"{name}: {rows} rows"
            for name, rows in sorted(
                imported_by_project.items()
            )
        )

        audit(
            "PERFORMANCE_IMPORT",
            f"{filename} | {project_summary} | "
            f"{count} performance rows (upsert by QC, date, "
            f"and QC assigned) | "
            f"{skipped_rows} blank QC rows skipped"
        )

        # -------------------------------------------------
        # SAVE
        # -------------------------------------------------

        db.session.commit()

        # -------------------------------------------------
        # SUCCESS MESSAGE
        # -------------------------------------------------

        flash(
            f"Successfully imported/updated {count} performance rows. "
            f"Projects: {project_summary}. "
            f"Blank QC rows skipped: {skipped_rows}. "
            "Roster and Attendance were not changed.",
            "success"
        )

    except Exception as e:
        db.session.rollback()

        app.logger.exception(
            "Performance file import failed"
        )

        flash(
            f"Performance upload failed: {e}",
            "error"
        )

    return redirect(url_for(
        "dashboard",
        project_ids=selected_ids
    ))




# =========================================================
# ADMIN - EDIT QC PERFORMANCE
# =========================================================

@app.route(
    "/admin/performance/<int:performance_id>/edit",
    methods=["GET", "POST"]
)
@login_required
@admin_required
def edit_performance(performance_id):
    record = db.session.get(Performance, performance_id)

    if not record:
        abort(404)

    project = db.session.get(Project, record.project_id)

    if not project:
        abort(404)

    def return_to_dashboard():
        raw_ids = request.values.getlist("project_ids")

        try:
            project_ids = list(dict.fromkeys(
                int(pid) for pid in raw_ids
            ))
        except (ValueError, TypeError):
            project_ids = []

        # Keep only existing project IDs.
        allowed_ids = set(allowed_project_ids())
        project_ids = [
            pid for pid in project_ids
            if pid in allowed_ids
        ]

        if not project_ids:
            project_ids = [record.project_id]

        return_date = request.values.get(
            "date",
            record.work_date.isoformat()
        )

        try:
            date.fromisoformat(return_date)
        except (ValueError, TypeError):
            return_date = record.work_date.isoformat()

        return redirect(url_for(
            "dashboard",
            project_ids=project_ids,
            date=return_date
        ))

    if request.method == "POST":
        qc_name = request.form.get(
            "qc_name", ""
        ).strip()

        qc_assigned = request.form.get(
            "qc_assigned", ""
        ).strip()

        remarks = request.form.get(
            "remarks", ""
        ).strip()

        try:
            work_date = date.fromisoformat(
                request.form.get("work_date", "")
            )

            manhours_value = request.form.get(
                "manhours", ""
            ).strip()

            manhours = (
                float(manhours_value)
                if manhours_value else None
            )

            workload = float(
                request.form.get("workload", "")
            )

        except (ValueError, TypeError):
            flash(
                "Please enter a valid date, manhours, and workload.",
                "error"
            )
            return return_to_dashboard_edit(
                performance_id,
                request
            )

        if not qc_name:
            flash("QC Name is required.", "error")
            return return_to_dashboard_edit(
                performance_id,
                request
            )

        if (
            manhours is not None
            and (
                not math.isfinite(manhours)
                or manhours < 0
            )
        ):
            flash(
                "Manhours must be zero or greater.",
                "error"
            )
            return return_to_dashboard_edit(
                performance_id,
                request
            )

        if not math.isfinite(workload) or workload < 0:
            flash(
                "Workload must be zero or greater.",
                "error"
            )
            return return_to_dashboard_edit(
                performance_id,
                request
            )
        # Prevent duplicate records with the same
        # project + QC name + date + QC assigned.

        duplicates = Performance.query.filter(
            Performance.project_id == record.project_id,
            Performance.work_date == work_date,
            Performance.id != record.id
        ).all()

        duplicate = next(
            (
                existing for existing in duplicates
                if normalize_text(existing.qc_name)
                == normalize_text(qc_name)
                and normalize_text(existing.qc_assigned or "")
                == normalize_text(qc_assigned or "")
            ),
            None
        )

        if duplicate:
            flash(
                "A performance record already exists for this "
                "QC, project, date, and QC assigned value.",
                "error"
            )
            return return_to_dashboard_edit(
                performance_id,
                request
            )

        
        old_details = (
            f"QC: {record.qc_name} | "
            f"Date: {record.work_date} | "
            f"Manhours: {record.manhours} | "
            f"Workload: {record.workload} | "
            f"QC Assigned: {record.qc_assigned or 'N/A'} | "
            f"Remarks: {record.remarks or 'N/A'}"
        )

        record.qc_name = qc_name
        record.work_date = work_date
        record.manhours = manhours
        record.workload = workload
        record.qc_assigned = qc_assigned or None
        record.remarks = remarks or None

        new_details = (
            f"QC: {record.qc_name} | "
            f"Date: {record.work_date} | "
            f"Manhours: {record.manhours} | "
            f"Workload: {record.workload} | "
            f"QC Assigned: {record.qc_assigned or 'N/A'} | "
            f"Remarks: {record.remarks or 'N/A'}"
        )

        audit(
            "PERFORMANCE_UPDATE",
            f"Performance ID: {record.id} | "
            f"Project: {project.name} | "
            f"Old: {old_details} | "
            f"New: {new_details}"
        )

        try:
            db.session.commit()

        except Exception:
            db.session.rollback()

            app.logger.exception(
                "Failed to update QC Performance record."
            )

            flash(
                "Unable to update performance record. "
                "No changes were saved.",
                "error"
            )

            return return_to_dashboard_edit(
                performance_id,
                request
            )

        flash(
            "QC Performance record updated successfully.",
            "success"
        )

        return return_to_dashboard()

    return render_template(
        "performance_edit.html",
        record=record,
        project=project
    )


# Helper for returning to the edit page after validation errors.
def return_to_dashboard_edit(performance_id, req):
    raw_ids = req.values.getlist("project_ids")

    try:
        project_ids = list(dict.fromkeys(
            int(pid) for pid in raw_ids
        ))
    except (ValueError, TypeError):
        project_ids = []

    return_date = req.values.get("date", "")

    return redirect(url_for(
        "edit_performance",
        performance_id=performance_id,
        project_ids=project_ids,
        date=return_date
    ))


# =========================================================
# ADMIN - DELETE QC PERFORMANCE
# =========================================================

@app.post(
    "/admin/performance/<int:performance_id>/delete"
)
@login_required
@admin_required
def delete_performance(performance_id):
    record = db.session.get(Performance, performance_id)

    if not record:
        abort(404)

    project = db.session.get(Project, record.project_id)

    if not project:
        abort(404)

    details = (
        f"Performance ID: {record.id} | "
        f"Project: {project.name} | "
        f"QC: {record.qc_name} | "
        f"Date: {record.work_date} | "
        f"Manhours: {record.manhours} | "
        f"Workload: {record.workload} | "
        f"QC Assigned: {record.qc_assigned or 'N/A'} | "
        f"Remarks: {record.remarks or 'N/A'}"
    )

    audit(
        "PERFORMANCE_DELETE",
        details
    )

    raw_ids = request.form.getlist("project_ids")

    try:
        project_ids = list(dict.fromkeys(
            int(pid) for pid in raw_ids
        ))
    except (ValueError, TypeError):
        project_ids = []

    allowed_ids = set(allowed_project_ids())

    project_ids = [
        pid for pid in project_ids
        if pid in allowed_ids
    ]

    if not project_ids:
        project_ids = [record.project_id]

    return_date = request.form.get(
        "date",
        record.work_date.isoformat()
    )

    try:
        date.fromisoformat(return_date)
    except (ValueError, TypeError):
        return_date = record.work_date.isoformat()

    db.session.delete(record)

    try:
        db.session.commit()

    except Exception:
        db.session.rollback()

        app.logger.exception(
            "Failed to delete QC Performance record."
        )

        flash(
            "Unable to delete performance record.",
            "error"
        )

    else:
        flash(
            "QC Performance record deleted successfully.",
            "success"
        )

    return redirect(url_for(
        "dashboard",
        project_ids=project_ids,
        date=return_date
    ))




# =========================================================
# EXPORT DATA TO ODS
# =========================================================

def make_ods_response(dataframe, filename):
    output = io.BytesIO()

    # Work on a copy so the original DataFrame is unchanged.
    export_df = dataframe.copy()

    # Ensure all date columns are exported as readable text.
    date_columns = [
        "DATE",
        "OT DATE",
        "DATE SUBMITTED"
    ]

    for column in date_columns:
        if column in export_df.columns:
            export_df[column] = (
                export_df[column]
                .fillna("")
                .astype(str)
            )

    export_df.to_excel(
        output,
        index=False,
        engine="odf",
        sheet_name="Export"
    )

    output.seek(0)

    return send_file(
        output,
        as_attachment=True,
        download_name=filename,
        mimetype=(
            "application/vnd.oasis.opendocument.spreadsheet"
        )
    )


# =========================================================
# GET AUTHORIZED EXPORT PROJECT IDS
# =========================================================

def get_export_project_ids():
    submitted_ids = request.args.getlist("project_ids")

    allowed_ids = set(
        allowed_project_ids()
    )

    # Backward compatibility with single project_id.
    if not submitted_ids:
        project_value = request.args.get(
            "project_id",
            ""
        ).strip()

        if project_value == "all" or not project_value:
            submitted_ids = [
                str(pid) for pid in sorted(allowed_ids)
            ]
        else:
            submitted_ids = [project_value]

    # Validate IDs.
    try:
        project_ids = list(
            dict.fromkeys(
                int(pid)
                for pid in submitted_ids
            )
        )

    except (ValueError, TypeError):
        abort(400)

    if not project_ids:
        abort(
            400,
            description="No projects selected."
        )

    # Prevent unauthorized project exports.
    if any(
        pid not in allowed_ids
        for pid in project_ids
    ):
        abort(403)

    # Verify that all requested projects exist.
    existing_ids = {
        p.id
        for p in Project.query.filter(
            Project.id.in_(project_ids)
        ).all()
    }

    if existing_ids != set(project_ids):
        abort(404)

    return project_ids


# =========================================================
# EXPORT PROJECT LABEL
# =========================================================

def export_project_label(project_ids):
    if not project_ids:
        return "No_Projects"

    projects = (
        Project.query.filter(
            Project.id.in_(project_ids)
        )
        .order_by(Project.name)
        .all()
    )

    if len(projects) == 1:
        name = projects[0].name

        return secure_filename(
            name.replace(" ", "_")
        )

    return "All_Projects"


# =========================================================
# PARSE EXPORT DATE
# =========================================================

def parse_export_date(value):
    if not value:
        return None

    try:
        return date.fromisoformat(value)

    except (ValueError, TypeError):
        abort(
            400,
            description="Invalid export date."
        )


# ---------------------------------------------------------
# EXPORT QC PERFORMANCE - DATE FILTER
# ---------------------------------------------------------

@app.get("/export/performance")
@login_required
def export_performance():
    project_ids = get_export_project_ids()

    date_from = parse_export_date(request.args.get("date_from"))
    date_to = parse_export_date(request.args.get("date_to"))

    if date_from and date_to and date_from > date_to:
        abort(400, description="From Date cannot be later than To Date.")

    records_query = (
        db.session.query(Performance, Project.name)
        .join(Project, Performance.project_id == Project.id)
        .filter(Performance.project_id.in_(project_ids))
    )

    if date_from:
        records_query = records_query.filter(
            Performance.work_date >= date_from
        )

    if date_to:
        records_query = records_query.filter(
            Performance.work_date <= date_to
        )

    records = records_query.order_by(
        Project.name,
        Performance.work_date,
        Performance.qc_name,
        Performance.qc_assigned,
        Performance.id
    ).all()

    rows = []

    for r, project_name in records:
        speed = (
            r.workload / r.manhours
            if r.manhours is not None and r.manhours > 0
            else None
        )

        rows.append({
            "PROJECT": project_name,
            "QC NAME": r.qc_name,
            "QC ASSIGNED": r.qc_assigned or "",
            "MANHOURS": r.manhours,
            "WORKLOAD": r.workload,
            "SPEED": round(speed, 2) if speed is not None else "",
            "REMARKS": r.remarks or "",
            "DATE": (
            r.work_date.strftime("%Y-%m-%d")
            if r.work_date else ""
            )
        })

    columns = [
        "PROJECT",
        "QC NAME",
        "QC ASSIGNED",
        "MANHOURS",
        "WORKLOAD",
        "SPEED",
        "REMARKS",
        "DATE"
    ]

    dataframe = pd.DataFrame(rows, columns=columns)
    project_label = export_project_label(project_ids)

    return make_ods_response(
        dataframe,
        f"QC_Performance_{project_label}.ods"
    )




# ---------------------------------------------------------
# EXPORT ATTENDANCE - DATE FILTER
# ---------------------------------------------------------

@app.get("/export/attendance")
@login_required
def export_attendance():
    project_ids = get_export_project_ids()

    # -----------------------------------------------------
    # VALIDATE PROJECT ACCESS
    # -----------------------------------------------------

    if not project_ids:
        abort(403, description="No authorized projects to export.")

    allowed_ids = set(allowed_project_ids())

    if any(pid not in allowed_ids for pid in project_ids):
        abort(403)

    date_from = parse_export_date(
        request.args.get("date_from")
    )

    date_to = parse_export_date(
        request.args.get("date_to")
    )

    if date_from and date_to and date_from > date_to:
        abort(
            400,
            description="From Date cannot be later than To Date."
        )

    # -----------------------------------------------------
    # GET ATTENDANCE RECORDS
    # -----------------------------------------------------

    attendance_query = (
        db.session.query(
            Attendance,
            Roster,
            Project.name
        )
        .join(
            Roster,
            Attendance.roster_id == Roster.id
        )
        .join(
            Project,
            Attendance.project_id == Project.id
        )
        .filter(
            Attendance.project_id.in_(project_ids)
        )
    )

    if date_from:
        attendance_query = attendance_query.filter(
            Attendance.work_date >= date_from
        )

    if date_to:
        attendance_query = attendance_query.filter(
            Attendance.work_date <= date_to
        )

    attendance_records = attendance_query.order_by(
        Project.name,
        Attendance.work_date,
        Roster.qc_name
    ).all()

    # -----------------------------------------------------
    # GET ALL CUT-TIME HISTORY
    # -----------------------------------------------------

    attendance_ids = [
        attendance.id
        for attendance, roster, project_name
        in attendance_records
    ]

    cut_time_by_attendance = {}

    if attendance_ids:
        cut_times = (
            db.session.query(
                CutTime,
                Attendance.id
            )
            .join(
                Attendance,
                CutTime.attendance_id == Attendance.id
            )
            .filter(
                Attendance.id.in_(attendance_ids)
            )
            .order_by(
                CutTime.id
            )
            .all()
        )

        for cut_time, attendance_id in cut_times:

            detail = (
                f"OUT: {cut_time.time_out} | "
                f"IN: {cut_time.time_in} | "
                f"DURATION: {cut_time.duration_minutes} minutes"
            )

            cut_time_by_attendance.setdefault(
                attendance_id,
                []
            ).append(detail)

    # -----------------------------------------------------
    # BUILD EXPORT ROWS
    # -----------------------------------------------------

    rows = []

    for attendance, roster, project_name in attendance_records:

        rows.append({
            "PROJECT": project_name,
            "QC NAME": roster.qc_name,
            "DATE": (
                attendance.work_date.strftime("%Y-%m-%d")
                if attendance.work_date
                else ""
            ),
            "STATUS": attendance.status,
            "LEAVE TYPE": attendance.leave_type or "",
            "TIME LEFT": attendance.time_left or "",
            "CUT-TIME DETAILS": "; ".join(
                cut_time_by_attendance.get(
                    attendance.id,
                    []
                )
            )
        })

    columns = [
        "PROJECT",
        "QC NAME",
        "DATE",
        "STATUS",
        "LEAVE TYPE",
        "TIME LEFT",
        "CUT-TIME DETAILS"
    ]

    dataframe = pd.DataFrame(
        rows,
        columns=columns
    )

    project_label = export_project_label(
        project_ids
    )

    return make_ods_response(
        dataframe,
        f"Attendance_{project_label}.ods"
    )




# ---------------------------------------------------------
# EXPORT OVERTIME - DATE FILTER
# ---------------------------------------------------------

@app.get("/export/overtime")
@login_required
def export_overtime():
    project_ids = get_export_project_ids()

    selected_qc = request.args.get("qc_name", "").strip()

    date_from = parse_export_date(
        request.args.get("date_from")
    )

    date_to = parse_export_date(
        request.args.get("date_to")
    )

    if date_from and date_to and date_from > date_to:
        abort(400, description="From Date cannot be later than To Date.")

    query = (
        db.session.query(OTRecord, Project.name, User.full_name)
        .join(Project, OTRecord.project_id == Project.id)
        .outerjoin(User, OTRecord.submitted_by == User.id)
        .filter(OTRecord.project_id.in_(project_ids))
    )

    if selected_qc:
        query = query.filter(OTRecord.qc_name == selected_qc)

    if date_from:
        query = query.filter(
            OTRecord.ot_date >= date_from
        )

    if date_to:
        query = query.filter(
            OTRecord.ot_date <= date_to
        )

    records = query.order_by(
        Project.name,
        OTRecord.ot_date.desc(),
        OTRecord.created_at.desc()
    ).all()

    rows = []

    for record, project_name, submitter_name in records:
        created_at = record.created_at

        if created_at and created_at.tzinfo is None:
            created_at = created_at.replace(tzinfo=PH_TZ)

        rows.append({
            "PROJECT": project_name,
            "QC NAME": record.qc_name,
            "OT DATE": (
                record.ot_date.strftime("%Y-%m-%d")
                if record.ot_date else ""
            ),
            "OT HOURS": record.ot_hours,
            "REASON": record.reason,
            "SUBMITTED BY": submitter_name or "Deleted User",
            "DATE SUBMITTED": (
                created_at.astimezone(PH_TZ).strftime(
                    "%Y-%m-%d %I:%M %p"
                )
                if created_at else ""
            )
        })

    columns = [
        "PROJECT",
        "QC NAME",
        "OT DATE",
        "OT HOURS",
        "REASON",
        "SUBMITTED BY",
        "DATE SUBMITTED"
    ]

    dataframe = pd.DataFrame(rows, columns=columns)
    project_label = export_project_label(project_ids)

    return make_ods_response(
        dataframe,
        f"Overtime_{project_label}.ods"
    )


# =========================================================
# ADMIN - PROJECT MANAGEMENT
# =========================================================

@app.route("/admin/projects", methods=["GET", "POST"])
@login_required
@admin_required
def projects_admin():
    if request.method == "POST":
        name = request.form.get("name", "").strip()

        if not name:
            flash("Please enter a project name.", "error")

        elif Project.query.filter(
            db.func.lower(Project.name) == name.lower()
        ).first():
            flash("This project already exists.", "error")

        else:
            project = Project(name=name)
            db.session.add(project)
            audit("PROJECT_CREATE", f"Created project: {name}")
            db.session.commit()
            flash(f"Project {name} created successfully.", "success")

        return redirect(url_for("projects_admin"))

    projects = Project.query.order_by(Project.name).all()

    return render_template("projects.html", projects=projects)

# =========================================================
# ADMIN - EDIT PROJECT
# =========================================================

@app.route(
    "/admin/projects/<int:project_id>/edit",
    methods=["GET", "POST"]
)
@login_required
@admin_required
def edit_project(project_id):
    project = db.session.get(Project, project_id)

    if not project:
        abort(404)

    if request.method == "POST":
        name = request.form.get("name", "").strip()

        if not name:
            flash("Project name is required.", "error")

        elif Project.query.filter(
            db.func.lower(Project.name) == name.lower(),
            Project.id != project.id
        ).first():
            flash("This project name already exists.", "error")

        else:
            old_name = project.name

            project.name = name

            audit(
                "PROJECT_UPDATE",
                f"Updated project ID {project.id} | "
                f"Old name: {old_name} | New name: {name}"
            )

            db.session.commit()

            flash("Project updated successfully.", "success")
            return redirect(url_for("projects_admin"))

    return render_template(
        "project_edit.html",
        project=project
    )



# =========================================================
# ADMIN - DELETE PROJECT
# =========================================================

@app.post("/admin/projects/<int:project_id>/delete")
@login_required
@admin_required
def delete_project(project_id):
    project = db.session.get(Project, project_id)

    if not project:
        abort(404)

    try:
        # Check legacy project assignments.
        has_users = User.query.filter_by(
            assigned_project_id=project.id
        ).first()

        # Check new multiple-project assignments.
        has_assigned_users = User.query.filter(
            User.assigned_projects.any(Project.id == project.id)
        ).first()

        has_roster = Roster.query.filter_by(
            project_id=project.id
        ).first()

        has_performance = Performance.query.filter_by(
            project_id=project.id
        ).first()

        has_attendance = Attendance.query.filter_by(
            project_id=project.id
        ).first()

        has_overtime = OTRecord.query.filter_by(
            project_id=project.id
        ).first()

        if any((
            has_users,
            has_assigned_users,
            has_roster,
            has_performance,
            has_attendance,
            has_overtime
        )):
            flash(
                f"Project {project.name} cannot be deleted because "
                "it has assigned users or existing records. "
                "Historical data has been preserved.",
                "error"
            )
            return redirect(url_for("projects_admin"))

        project_name = project.name

        audit(
            "PROJECT_DELETE",
            f"Permanently deleted project: {project_name} "
            f"| Project ID: {project.id}"
        )

        db.session.delete(project)
        db.session.commit()

        flash(
            f"Project {project_name} deleted successfully.",
            "success"
        )

    except Exception:
        db.session.rollback()
        app.logger.exception("Project deletion failed")

        flash(
            "Unable to delete project. No records were changed.",
            "error"
        )

    return redirect(url_for("projects_admin"))


# =========================================================
# ADMIN - USER MANAGEMENT
# =========================================================

@app.route("/admin/users", methods=["GET", "POST"])
@login_required
@admin_required
def users():
    projects = Project.query.order_by(Project.name).all()

    if request.method == "POST":
        name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "QC").strip().upper()

        # Get multiple selected project IDs
        raw_project_ids = request.form.getlist("project_ids")
        selected_project_ids = []

        invalid_project_id = False

        if role == "QC":
            try:
                selected_project_ids = list(dict.fromkeys(
                    int(pid) for pid in raw_project_ids
                ))
            except (ValueError, TypeError):
                invalid_project_id = True

        if not name or not username:
            flash("Name and username are required.", "error")

        elif len(password) < 6:
            flash("Password must be at least 6 characters.", "error")

        elif role not in ("ADMIN", "QC"):
            flash("Invalid user role.", "error")

        elif User.query.filter_by(username=username).first():
            flash("Username already exists.", "error")

        elif role == "QC" and (
            invalid_project_id or not selected_project_ids
        ):
            flash("QC user must have at least one valid assigned project.", "error")

        else:
            selected_projects = []

            if role == "QC":
                selected_projects = Project.query.filter(
                    Project.id.in_(selected_project_ids)
                ).all()

                if len(selected_projects) != len(selected_project_ids):
                    flash("One or more selected projects are invalid.", "error")
                    return redirect(url_for("users"))

            new_user = User(
                full_name=name,
                username=username,
                password_hash=generate_password_hash(password),
                role=role,

                # Keep the first project in the legacy column
                assigned_project_id=(
                    selected_projects[0].id
                    if role == "QC" and selected_projects
                    else None
                ),

                # Save all assigned projects
                assigned_projects=selected_projects
            )

            db.session.add(new_user)

            project_names = (
                ", ".join(p.name for p in selected_projects)
                if selected_projects
                else "None"
            )

            audit(
                "USER_CREATE",
                f"Created user: {username} | {role} | "
                f"Projects: {project_names}"
            )

            try:
                db.session.commit()
                flash("User created successfully.", "success")
            except Exception:
                db.session.rollback()
                app.logger.exception("Failed to create user.")
                flash("Unable to create user. Please try again.", "error")

        return redirect(url_for("users"))

    return render_template(
        "users.html",
        users=User.query.order_by(User.full_name).all(),
        projects=projects
    )



# =========================================================
# ADMIN - ABSENT LIST
# =========================================================


@app.route("/admin/absent-list")
@login_required
@admin_required
def absent_list():
    today = now_ph().date()
    first_day = today.replace(day=1)
    from_value = request.args.get("from_date", "")
    to_value = request.args.get("to_date", "")

    try:
        start_date = date.fromisoformat(from_value) if from_value else first_day
        end_date = date.fromisoformat(to_value) if to_value else today
        if start_date > end_date:
            raise ValueError()
    except ValueError:
        flash("Invalid date range. Please select valid dates.", "error")
        start_date, end_date = first_day, today

    attendance_rows = (
        db.session.query(Attendance, Roster.qc_name, Project.name.label("project_name"))
        .join(Roster, Attendance.roster_id == Roster.id)
        .join(Project, Attendance.project_id == Project.id)
        .filter(Attendance.work_date >= start_date, Attendance.work_date <= end_date)
        .order_by(Project.name, Roster.qc_name, Attendance.work_date)
        .all()
    )

    summary = {}
    for attendance, qc_name, project_name in attendance_rows:
        status = (attendance.status or "").strip().upper()
        key = (normalize_text(qc_name), normalize_text(project_name))
        summary.setdefault(key, {"total_days": 0, "absent_days": 0})
        if status in ("PRESENT", "ABSENT", "LEAVE"):
            summary[key]["total_days"] += 1
        if status in ("ABSENT", "LEAVE"):
            summary[key]["absent_days"] += 1

    records = []
    for attendance, qc_name, project_name in attendance_rows:
        status = (attendance.status or "").strip().upper()
        if status not in ("ABSENT", "LEAVE"):
            continue
        totals = summary[(normalize_text(qc_name), normalize_text(project_name))]
        absent_rate = totals["absent_days"] / totals["total_days"] * 100 if totals["total_days"] else 0
        records.append({
            "id": attendance.id,
            "name": qc_name,
            "project": project_name,
            "date": attendance.work_date,
            "status": status,
            "leave_type": attendance.leave_type,
            "absent_rate": round(absent_rate, 2)
        })

    records.sort(key=lambda item: (-item["absent_rate"], item["name"].casefold(), item["date"]))
    return render_template("absent_list.html", records=records, start_date=start_date, end_date=end_date)


@app.route("/admin/absent-list/<int:attendance_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def edit_absent_record(attendance_id):
    record = db.session.get(Attendance, attendance_id)
    if not record:
        abort(404)
    roster = db.session.get(Roster, record.roster_id)
    project = db.session.get(Project, record.project_id)
    if not roster or not project:
        abort(404)

    return_from = request.values.get("return_from", "")
    return_to = request.values.get("return_to", "")

    def edit_page_redirect():
        return redirect(url_for("edit_absent_record", attendance_id=record.id,
                                return_from=return_from, return_to=return_to))

    if request.method == "POST":
        status = request.form.get("status", "").strip().upper()
        leave_type = request.form.get("leave_type", "").strip().upper()
        leave_reason = request.form.get("leave_reason", "").strip()

        if status not in ("ABSENT", "LEAVE"):
            flash("Select a valid absence status.", "error")
            return edit_page_redirect()
        if status == "LEAVE":
            if leave_type not in ("VACATION", "SICK", "MATERNITY", "OTHERS"):
                flash("Select a valid leave type.", "error")
                return edit_page_redirect()
            if len(leave_reason) > 255:
                flash("Leave reason must not exceed 255 characters.", "error")
                return edit_page_redirect()
        else:
            leave_type = None
            leave_reason = None

        old_status, old_leave_type = record.status, record.leave_type
        record.status = status
        record.leave_type = leave_type
        record.leave_reason = leave_reason
        record.updated_by = current_user().id
        audit("ABSENT_RECORD_UPDATE",
              f"Attendance #{record.id} | {roster.qc_name} | {project.name} | {record.work_date} | "
              f"Old: {old_status}/{old_leave_type or '-'} | New: {status}/{leave_type or '-'}")
        try:
            db.session.commit()
            flash("Absence record updated successfully.", "success")
            return redirect(url_for("absent_list", from_date=return_from, to_date=return_to))
        except Exception:
            db.session.rollback()
            app.logger.exception("Failed to update absence record.")
            flash("Unable to update absence record. No changes were saved.", "error")

    return render_template("absent_edit.html", record=record, roster=roster, project=project,
                           return_from=return_from, return_to=return_to)


@app.post("/admin/absent-list/<int:attendance_id>/delete")
@login_required
@admin_required
def delete_absent_record(attendance_id):
    record = db.session.get(Attendance, attendance_id)
    if not record:
        abort(404)
    return_from = request.form.get("return_from", "")
    return_to = request.form.get("return_to", "")

    if CutTime.query.filter_by(attendance_id=record.id).count():
        flash("This record has linked Cut-Time history and cannot be deleted. Edit its status instead to preserve the historical record.", "error")
        return redirect(url_for("absent_list", from_date=return_from, to_date=return_to))

    roster = db.session.get(Roster, record.roster_id)
    project = db.session.get(Project, record.project_id)
    audit("ABSENT_RECORD_DELETE",
          f"Attendance #{record.id} | {roster.qc_name if roster else 'Unknown QC'} | "
          f"{project.name if project else 'Unknown project'} | {record.work_date} | {record.status}")
    db.session.delete(record)
    try:
        db.session.commit()
        flash("Absence record deleted successfully.", "success")
    except Exception:
        db.session.rollback()
        app.logger.exception("Failed to delete absence record.")
        flash("Unable to delete absence record. No records were changed.", "error")
    return redirect(url_for("absent_list", from_date=return_from, to_date=return_to))


# =========================================================
# ADMIN - EDIT USER
# =========================================================

@app.route("/admin/users/<int:user_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def edit_user(user_id):
    user = db.session.get(User, user_id)

    if not user:
        abort(404)

    projects = Project.query.order_by(Project.name).all()

    if request.method == "POST":
        name = request.form.get("full_name", "").strip()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        role = request.form.get("role", "").strip().upper()
        active = request.form.get("active") == "1"

        # Get multiple selected project IDs
        raw_project_ids = request.form.getlist("project_ids")
        selected_project_ids = []
        invalid_project_id = False

        if role == "QC":
            try:
                selected_project_ids = list(dict.fromkeys(
                    int(pid) for pid in raw_project_ids
                ))
            except (ValueError, TypeError):
                invalid_project_id = True

        if not name or not username:
            flash("Name and username are required.", "error")

        elif role not in ("ADMIN", "QC"):
            flash("Invalid user role.", "error")

        elif password and len(password) < 6:
            flash("New password must be at least 6 characters.", "error")

        else:
            duplicate = User.query.filter(
                db.func.lower(User.username) == username.lower(),
                User.id != user.id
            ).first()

            if duplicate:
                flash("Username already exists.", "error")

            elif role == "QC" and (
                invalid_project_id or not selected_project_ids
            ):
                flash(
                    "QC user must have at least one valid assigned project.",
                    "error"
                )

            elif user.id == current_user().id and not active:
                flash("You cannot deactivate your own account.", "error")

            elif (
                user.role == "ADMIN"
                and user.active
                and (role != "ADMIN" or not active)
                and User.query.filter_by(
                    role="ADMIN",
                    active=True
                ).count() <= 1
            ):
                flash(
                    "You cannot deactivate or demote the last active Admin.",
                    "error"
                )

            else:
                selected_projects = []

                if role == "QC":
                    selected_projects = Project.query.filter(
                        Project.id.in_(selected_project_ids)
                    ).all()

                    if len(selected_projects) != len(selected_project_ids):
                        flash(
                            "One or more selected projects are invalid.",
                            "error"
                        )
                        return redirect(
                            url_for("edit_user", user_id=user.id)
                        )

                # Capture old project assignments.
                # Include the legacy single-project column.
                old_assigned_ids = {
                    p.id for p in user.assigned_projects
                }

                if user.assigned_project_id:
                    old_assigned_ids.add(user.assigned_project_id)

                old_project_names = ", ".join(
                    p.name
                    for p in projects
                    if p.id in old_assigned_ids
                ) or "None"

                old_details = (
                    f"{user.full_name} | {user.username} | {user.role} | "
                    f"Projects: {old_project_names} | Active: {user.active}"
                )

                user.full_name = name
                user.username = username
                user.role = role

                # Save all assigned projects.
                user.assigned_projects = selected_projects

                # Preserve legacy single-project column.
                user.assigned_project_id = (
                    selected_projects[0].id
                    if role == "QC" and selected_projects
                    else None
                )

                user.active = active

                if password:
                    user.password_hash = generate_password_hash(password)

                new_project_names = ", ".join(
                    p.name for p in selected_projects
                ) or "None"

                new_details = (
                    f"{user.full_name} | {user.username} | {user.role} | "
                    f"Projects: {new_project_names} | Active: {user.active}"
                )

                audit(
                    "USER_UPDATE",
                    f"Updated user ID {user.id} | "
                    f"Old: {old_details} | "
                    f"New: {new_details} | "
                    f"Password changed: {'Yes' if password else 'No'}"
                )

                try:
                    db.session.commit()
                    flash("User updated successfully.", "success")
                    return redirect(url_for("users"))

                except Exception:
                    db.session.rollback()
                    app.logger.exception("Failed to update user.")
                    flash(
                        "Unable to update user. Please try again.",
                        "error"
                    )

    return render_template(
        "user_edit.html",
        user=user,
        projects=projects
    )


# =========================================================
# ADMIN - DELETE USER (PERMANENT DELETE)
# =========================================================

@app.post("/admin/users/<int:user_id>/delete")
@login_required
@admin_required
def delete_user(user_id):
    user = db.session.get(User, user_id)

    if not user:
        abort(404)

    if user.id == current_user().id:
        flash("You cannot delete your own account.", "error")
        return redirect(url_for("users"))

    if user.role == "ADMIN" and user.active:
        active_admins = User.query.filter_by(
            role="ADMIN",
            active=True
        ).count()

        if active_admins <= 1:
            flash(
                "You cannot delete the last active Admin.",
                "error"
            )
            return redirect(url_for("users"))

    username = user.username
    full_name = user.full_name
    user_role = user.role

    try:
        # Preserve historical Attendance records.
        Attendance.query.filter_by(
            updated_by=user.id
        ).update(
            {"updated_by": None},
            synchronize_session=False
        )

        # Preserve historical Cut-Time records.
        CutTime.query.filter_by(
            created_by=user.id
        ).update(
            {"created_by": None},
            synchronize_session=False
        )

        # Preserve historical OT records.
        OTRecord.query.filter_by(
            submitted_by=user.id
        ).update(
            {"submitted_by": None},
            synchronize_session=False
        )

        # Preserve Audit history and original actor information.
        user_audit_logs = Audit.query.filter_by(
            actor_id=user.id
        ).all()

        for log in user_audit_logs:
            log.details = (
                f"{log.details} | Original account: "
                f"{full_name} ({username})"
            )
            log.actor_id = None

        # Record who performed the deletion.
        audit(
            "USER_DELETE",
            f"Permanently deleted account: {username} | "
            f"{full_name} | Role: {user_role}"
        )

        # Detach roster identity before deleting the account. Roster rows and
        # historical Attendance/Cut-Time records remain intact and become
        # explicitly unlinked for a future Admin mapping if needed.
        Roster.query.filter_by(qc_user_id=user.id).update(
            {"qc_user_id": None},
            synchronize_session=False
        )

        # Remove project assignments from the association table.
        user.assigned_projects.clear()

        # Permanently delete the account.
        db.session.delete(user)

        db.session.commit()

        flash(
            f"Account {username} has been permanently deleted. "
            "Historical records were retained.",
            "success"
        )

    except Exception:
        db.session.rollback()
        app.logger.exception("Permanent user deletion failed")

        flash(
            "Unable to delete this account. "
            "No records were changed.",
            "error"
        )

    return redirect(url_for("users"))



# =========================================================
# ADMIN - QC ROSTER
# =========================================================

@app.route("/admin/roster", methods=["GET", "POST"])
@login_required
@admin_required
def roster_admin():
    if request.method == "POST":
        project_id = request.form.get("project_id", type=int)
        name = " ".join(request.form.get("qc_name", "").split())
        project = db.session.get(Project, project_id) if project_id else None

        if not project or not name:
            flash("Please select a project and enter a QC name.", "error")
            return redirect(url_for("roster_admin"))

        existing = Roster.query.filter_by(project_id=project_id).all()
        existing = next(
            (item for item in existing
             if normalize_text(item.qc_name) == normalize_text(name)),
            None
        )

        if existing:
            existing.active = True
            flash(f"{existing.qc_name} is already in {project.name}; roster entry reactivated.", "success")
            audit("ROSTER_REACTIVATE", f"{existing.qc_name} | Project: {project.name}")
        else:
            db.session.add(Roster(
                project_id=project_id,
                qc_name=name,
                active=True
            ))
            flash(f"{name} added to {project.name}.", "success")
            audit("ROSTER_ADD", f"{name} | Project: {project.name}")

        db.session.commit()
        return redirect(url_for("roster_admin"))

    all_rosters = (
        Roster.query.filter(Roster.active.is_(True))
        .join(Project)
        .order_by(Roster.qc_name, Project.name)
        .all()
    )

    grouped = {}
    for item in all_rosters:
        key = normalize_text(item.qc_name) or f"roster:{item.id}"
        if key not in grouped:
            grouped[key] = {
                "qc_name": item.qc_name,
                "projects": [],
                "project_ids": [],
                "roster_ids": []
            }
        if item.project and item.project.id not in grouped[key]["project_ids"]:
            grouped[key]["projects"].append(item.project.name)
            grouped[key]["project_ids"].append(item.project.id)
        grouped[key]["roster_ids"].append(item.id)

    roster = sorted(grouped.values(), key=lambda item: item["qc_name"].casefold())

    return render_template(
        "roster.html",
        projects=Project.query.order_by(Project.name).all(),
        roster=roster
    )


@app.route("/admin/roster/edit", methods=["GET", "POST"])
@login_required
@admin_required
def edit_roster_qc():
    old_qc_name = " ".join(request.values.get("qc_name", "").split())
    if not old_qc_name:
        abort(400)

    matching_rosters = [
        item for item in Roster.query.filter(Roster.active.is_(True)).all()
        if normalize_text(item.qc_name) == normalize_text(old_qc_name)
    ]
    if not matching_rosters:
        flash("Active QC roster entry not found.", "error")
        return redirect(url_for("roster_admin"))

    if request.method == "POST":
        new_qc_name = " ".join(request.form.get("new_qc_name", "").split())
        if not new_qc_name:
            flash("QC Name is required.", "error")
            return redirect(url_for("edit_roster_qc", qc_name=old_qc_name))

        if normalize_text(new_qc_name) != normalize_text(old_qc_name):
            project_ids = {item.project_id for item in matching_rosters}
            other_rows = Roster.query.filter(Roster.project_id.in_(project_ids)).all()
            duplicates = [
                item.project.name if item.project else str(item.project_id)
                for item in other_rows
                if normalize_text(item.qc_name) == normalize_text(new_qc_name)
                and item not in matching_rosters
            ]
            if duplicates:
                flash("A QC with that name already exists in: " + ", ".join(sorted(set(duplicates))), "error")
                return redirect(url_for("edit_roster_qc", qc_name=old_qc_name))

        projects_label = ", ".join(sorted({item.project.name if item.project else str(item.project_id) for item in matching_rosters}))
        for item in matching_rosters:
            item.qc_name = new_qc_name

        audit("ROSTER_UPDATE", f"QC roster name updated | Old: {old_qc_name} | New: {new_qc_name} | Projects: {projects_label} | Roster records updated: {len(matching_rosters)} | Historical Attendance and Cut-Time records retained.")
        try:
            db.session.commit()
            flash(f"QC name updated to {new_qc_name}. Historical Attendance and Cut-Time records were retained.", "success")
            return redirect(url_for("roster_admin"))
        except Exception:
            db.session.rollback()
            app.logger.exception("Failed to update QC roster name.")
            flash("Unable to update QC name. No changes were saved.", "error")
            return redirect(url_for("edit_roster_qc", qc_name=old_qc_name))

    project_names = sorted({item.project.name if item.project else str(item.project_id) for item in matching_rosters})
    return render_template("roster_edit.html", old_qc_name=old_qc_name, project_names=project_names)

@app.post("/admin/roster/delete")
@login_required
@admin_required
def delete_roster_qc():
    qc_name = " ".join(request.form.get("qc_name", "").split())

    if not qc_name:
        abort(400)

    matching_rosters = [
        item for item in Roster.query.filter(
            Roster.active.is_(True)
        ).all()
        if normalize_text(item.qc_name) == normalize_text(qc_name)
    ]

    if not matching_rosters:
        flash("Active QC roster entry not found.", "error")
        return redirect(url_for("roster_admin"))

    for item in matching_rosters:
        item.active = False

    audit(
        "ROSTER_DELETE",
        f"Removed QC from active roster: {qc_name} | "
        f"Project assignments: {len(matching_rosters)} | "
        "Historical Attendance and Cut-Time records retained."
    )

    db.session.commit()

    flash(
        f"{qc_name} has been removed from the active QC roster. "
        "Historical records were retained.",
        "success"
    )

    return redirect(url_for("roster_admin", restore_position=1))



# =========================================================
# OT HRS - VIEW AND ADD RECORDS
# =========================================================

@app.route("/ot", methods=["GET", "POST"])
@login_required
def ot_records():
    u = current_user()
    allowed_ids = allowed_project_ids()

    if not allowed_ids:
        abort(403)

    # Projects available to this account
    projects = Project.query.filter(
        Project.id.in_(allowed_ids)
    ).order_by(Project.name).all()

    if request.method == "POST":
        qc_name = request.form.get("qc_name", "").strip()
        ot_date_value = request.form.get("ot_date", "").strip()
        reason = request.form.get("reason", "").strip()
        project_id = request.form.get("project_id", type=int)

        # Validate selected project
        if not project_id or project_id not in allowed_ids:
            abort(403)

        project = db.session.get(Project, project_id)

        if not project:
            abort(403)

        try:
            ot_date = date.fromisoformat(ot_date_value)
            ot_hours = float(request.form.get("ot_hours", ""))
        except (ValueError, TypeError):
            flash("Enter a valid OT date and OT hours.", "error")
            return redirect(url_for(
                "ot_records",
                project_id=project_id
            ))

        if not math.isfinite(ot_hours) or not (0 < ot_hours <= 24):
            flash(
                "OT hours must be greater than 0 and not more than 24.",
                "error"
            )
            return redirect(url_for(
                "ot_records",
                project_id=project_id
            ))

        if not qc_name or not reason:
            flash("QC Name and Reason for OT are required.", "error")
            return redirect(url_for(
                "ot_records",
                project_id=project_id
            ))

        # Validate QC roster under the selected project
        roster_query = Roster.query.filter_by(
            project_id=project_id,
            qc_name=qc_name
        )

        if u.role == "QC":
            roster_query = roster_query.filter_by(active=True)

        if not roster_query.first():
            abort(403)

        record = OTRecord(
            project_id=project_id,
            qc_name=qc_name,
            ot_date=ot_date,
            ot_hours=ot_hours,
            reason=reason,
            submitted_by=u.id
        )

        db.session.add(record)

        audit(
            "OT_CREATE",
            f"{qc_name} | {ot_date} | {ot_hours} hours | {project.name}"
        )

        db.session.commit()

        flash("OT record submitted successfully.", "success")

        return redirect(url_for(
            "ot_records",
            project_id=project_id
        ))

    # =====================================================
    # GET - DISPLAY OT RECORDS
    # =====================================================

    query = OTRecord.query

    selected_project = request.args.get("project_id", type=int)

    if u.role == "QC":

        # Default to the first assigned project
        if selected_project is None:
            selected_project = allowed_ids[0]

        # QC cannot open an unassigned project
        if selected_project not in allowed_ids:
            abort(403)

        project = db.session.get(Project, selected_project)

        if not project:
            abort(403)

        query = query.filter_by(
            project_id=selected_project
        )

        roster = Roster.query.filter_by(
            project_id=selected_project,
            active=True
        ).order_by(Roster.qc_name).all()

        # Restrict roster data to assigned projects
        all_rosters = Roster.query.filter(
            Roster.project_id.in_(allowed_ids),
            Roster.active.is_(True)
        ).order_by(Roster.qc_name).all()

    else:
        # Admin can access all projects
        projects = Project.query.order_by(Project.name).all()

        roster_query = Roster.query

        if selected_project:
            project = db.session.get(Project, selected_project)

            if not project:
                abort(404)

            query = query.filter_by(
                project_id=selected_project
            )

            roster_query = roster_query.filter_by(
                project_id=selected_project
            )

        roster = roster_query.order_by(
            Roster.qc_name
        ).all()

        all_rosters = Roster.query.order_by(
            Roster.qc_name
        ).all()

    # =====================================================
    # FILTERS
    # =====================================================

    selected_qc = request.args.get("qc_name", "").strip()
    selected_date = request.args.get("ot_date", "").strip()

    if selected_qc:
        query = query.filter_by(qc_name=selected_qc)

    if selected_date:
        try:
            filter_date = date.fromisoformat(selected_date)
            query = query.filter_by(ot_date=filter_date)

        except ValueError:
            flash("Invalid date filter.", "error")
            selected_date = ""

    # =====================================================
    # RESULTS
    # =====================================================

    records = query.order_by(
        OTRecord.ot_date.desc(),
        OTRecord.created_at.desc()
    ).all()

    total_hours = sum(record.ot_hours for record in records)
    qc_count = len({record.qc_name for record in records})

    return render_template(
        "ot.html",
        records=records,
        projects=projects,
        roster=roster,
        all_rosters=all_rosters,
        selected_project=selected_project,
        selected_qc=selected_qc,
        selected_date=selected_date,
        total_hours=total_hours,
        qc_count=qc_count
    )



# =========================================================
# EDIT OT RECORD
# =========================================================

@app.route("/admin/ot/<int:ot_id>/edit", methods=["GET", "POST"])
@login_required
@admin_required
def edit_ot(ot_id):
    record = db.session.get(OTRecord, ot_id)

    if not record:
        abort(404)

    project = db.session.get(Project, record.project_id)

    if not project:
        abort(404)

    # Preserve OT HRS filters
    return_params = {
        "return_project_id": request.values.get(
            "return_project_id", ""
        ),
        "return_qc_name": request.values.get(
            "return_qc_name", ""
        ),
        "return_ot_date": request.values.get(
            "return_ot_date", ""
        )
    }

    return_url = url_for(
        "ot_records",
        project_id=return_params["return_project_id"],
        qc_name=return_params["return_qc_name"],
        ot_date=return_params["return_ot_date"]
    )

    def edit_redirect():
        return redirect(
            url_for(
                "edit_ot",
                ot_id=record.id,
                **return_params
            )
        )

    if request.method == "POST":
        qc_name = request.form.get(
            "qc_name", ""
        ).strip()

        reason = request.form.get(
            "reason", ""
        ).strip()

        try:
            ot_date = date.fromisoformat(
                request.form.get("ot_date", "")
            )

            ot_hours = float(
                request.form.get("ot_hours", "")
            )

        except (ValueError, TypeError):
            flash(
                "Enter a valid OT date and OT hours.",
                "error"
            )
            return edit_redirect()

        if not math.isfinite(ot_hours) or not (0 < ot_hours <= 24):
            flash(
                "OT hours must be greater than 0 and not more than 24.",
                "error"
            )
            return edit_redirect()

        if not qc_name or not reason:
            flash(
                "QC Name and Reason are required.",
                "error"
            )
            return edit_redirect()

        if not Roster.query.filter_by(
            project_id=record.project_id,
            qc_name=qc_name
        ).first():
            abort(403)

        old_details = (
            f"{record.qc_name} | {record.ot_date} | "
            f"{record.ot_hours} hours"
        )

        record.qc_name = qc_name
        record.ot_date = ot_date
        record.ot_hours = ot_hours
        record.reason = reason

        audit(
            "OT_UPDATE",
            f"OT #{record.id} | Project: {project.name} | "
            f"Old: {old_details} | "
            f"New: {qc_name} | {ot_date} | "
            f"{ot_hours} hours"
        )

        try:
            db.session.commit()

        except Exception:
            db.session.rollback()

            app.logger.exception(
                "Failed to update OT record."
            )

            flash(
                "Unable to update OT record.",
                "error"
            )

            return edit_redirect()

        flash(
            "OT record updated successfully.",
            "success"
        )

        return redirect(return_url)

    roster = Roster.query.filter_by(
        project_id=record.project_id
    ).order_by(
        Roster.qc_name
    ).all()

    return render_template(
        "ot_edit.html",
        record=record,
        project=project,
        roster=roster,
        return_url=return_url
    )


# =========================================================
# ADMIN - DELETE OT RECORD
# =========================================================

@app.post("/admin/ot/<int:ot_id>/delete")
@login_required
@admin_required
def delete_ot(ot_id):
    record = db.session.get(OTRecord, ot_id)

    if not record:
        abort(404)

    return_project_id = request.form.get(
        "return_project_id", ""
    )

    return_qc_name = request.form.get(
        "return_qc_name", ""
    )

    return_ot_date = request.form.get(
        "return_ot_date", ""
    )

    details = (
        f"OT #{record.id} | {record.qc_name} | "
        f"{record.ot_date} | {record.ot_hours} hours"
    )

    audit(
        "OT_DELETE",
        details
    )

    db.session.delete(record)

    try:
        db.session.commit()

    except Exception:
        db.session.rollback()

        app.logger.exception(
            "Failed to delete OT record."
        )

        flash(
            "Unable to delete OT record.",
            "error"
        )

    else:
        flash(
            "OT record deleted successfully.",
            "success"
        )

    return redirect(
        url_for(
            "ot_records",
            project_id=return_project_id,
            qc_name=return_qc_name,
            ot_date=return_ot_date
        )
    )



# =========================================================
# ADMIN - AUDIT LOG
# =========================================================

@app.get("/admin/audit")
@login_required
@admin_required
def audit_log():
    return render_template(
        "audit.html",
        logs=Audit.query.order_by(Audit.created_at.desc()).limit(500).all()
    )


# =========================================================
# DATABASE COMMANDS
# =========================================================

@app.cli.command("init-db")
def init_db():
    db.create_all()
    print("Database tables created.")


@app.cli.command("create-admin")
def create_admin():
    db.create_all()

    username = input("Admin username: ").strip()
    name = input("Admin full name: ").strip()

    import getpass

    password = getpass.getpass("Admin password (12+ chars): ")

    if len(password) < 12:
        raise SystemExit("Password must be at least 12 characters.")

    if User.query.filter_by(username=username).first():
        raise SystemExit("Username already exists.")

    db.session.add(
        User(
            username=username,
            full_name=name,
            password_hash=generate_password_hash(password),
            role="ADMIN"
        )
    )
    db.session.commit()

    print("Admin account created.")


# =========================================================
# RUN APP
# =========================================================

if __name__ == "__main__":
    app.run(debug=os.environ.get("FLASK_DEBUG") == "1")
