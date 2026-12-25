
import os
import re
import sys
import sqlite3
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from functools import wraps

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, abort
)
from werkzeug.security import generate_password_hash, check_password_hash


# --------------------------------------------------
# APPLICATION CONFIGURATION
# --------------------------------------------------

app = Flask(__name__)

app.secret_key = os.environ.get(
    "SECRET_KEY",
    "amb-local-development-key-change-before-deployment"
)

app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
)

DATABASE = os.path.join(app.instance_path, "amb_sports.db")

BADMINTON_COURTS = [1, 2]

VALID_STATUSES = ["Pending", "Approved", "Rejected"]


# --------------------------------------------------
# DATABASE CONNECTION AND HELPERS
# --------------------------------------------------

@contextmanager
def get_db():
    os.makedirs(app.instance_path, exist_ok=True)

    db = sqlite3.connect(DATABASE)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys = ON")
    db.execute("PRAGMA busy_timeout = 5000")

    try:
        yield db
        db.commit()
    except Exception:
        db.rollback()
        raise
    finally:
        db.close()


def add_column_if_missing(db, table, column, definition):
    columns = [
        row["name"]
        for row in db.execute(
            f"PRAGMA table_info({table})"
        ).fetchall()
    ]

    if column not in columns:
        db.execute(
            f"ALTER TABLE {table} ADD COLUMN {column} {definition}"
        )


def init_db():
    with get_db() as db:

        db.execute("""
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL,
                password TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
        """)

        db.execute("""
            CREATE TABLE IF NOT EXISTS bookings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                sport TEXT NOT NULL,
                booking_date TEXT NOT NULL,
                session TEXT NOT NULL,
                preferred_time TEXT,
                notes TEXT,
                status TEXT DEFAULT 'Pending',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id)
            )
        """)

        # Migrate older databases without deleting existing records.
        add_column_if_missing(
            db, "users", "role", "TEXT DEFAULT 'customer'"
        )

        add_column_if_missing(
            db, "bookings", "booking_type", "TEXT DEFAULT ''"
        )

        add_column_if_missing(
            db, "bookings", "group_size", "INTEGER DEFAULT 1"
        )

        add_column_if_missing(
            db, "bookings", "amount", "INTEGER DEFAULT 0"
        )

        add_column_if_missing(
            db, "bookings", "court_number", "INTEGER"
        )


# --------------------------------------------------
# AUTHENTICATION AND ACCESS CONTROL
# --------------------------------------------------

def login_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):
        if "user_id" not in session:
            flash("Please log in to continue.", "error")
            return redirect(url_for("login"))

        return function(*args, **kwargs)

    return wrapper


def admin_required(function):
    @wraps(function)
    def wrapper(*args, **kwargs):

        if "user_id" not in session:
            flash("Please log in first.", "error")
            return redirect(url_for("login"))

        with get_db() as db:
            user = db.execute(
                "SELECT role FROM users WHERE id = ?",
                (session["user_id"],)
            ).fetchone()

        if not user or user["role"] != "admin":
            abort(403)

        return function(*args, **kwargs)

    return wrapper


# --------------------------------------------------
# DATE AND TIME VALIDATION
# --------------------------------------------------

def parse_booking_time(value):
    return datetime.strptime(value, "%H:%M")


def overlaps(start_a, end_a, start_b, end_b):
    return start_a < end_b and end_a > start_b


def validate_badminton_time(value):
    try:
        start = parse_booking_time(value)

    except (ValueError, TypeError):
        return False, "Please select a valid badminton start time."

    end = start + timedelta(hours=1)

    opening = start.replace(hour=5, minute=0)
    closing = start.replace(hour=21, minute=0)

    if start < opening or end > closing:
        return False, (
            "One-hour court bookings must fit between "
            "5 AM and 9 PM."
        )

    coaching_start = start.replace(hour=17, minute=0)
    coaching_end = start.replace(hour=19, minute=0)

    if overlaps(
        start,
        end,
        coaching_start,
        coaching_end
    ):
        return False, "5 PM to 7 PM is reserved for coaching."

    return True, ""


# --------------------------------------------------
# BADMINTON COURT AVAILABILITY
# --------------------------------------------------

def court_is_free(
    db,
    booking_date,
    start_time,
    court_number,
    exclude_booking_id=None
):
    start = parse_booking_time(start_time)
    end = start + timedelta(hours=1)

    query = """
        SELECT id, preferred_time
        FROM bookings
        WHERE sport = 'Badminton'
          AND booking_type = 'Hourly Court Booking'
          AND booking_date = ?
          AND status = 'Approved'
          AND court_number = ?
          AND preferred_time IS NOT NULL
    """

    parameters = [booking_date, court_number]

    if exclude_booking_id is not None:
        query += " AND id != ?"
        parameters.append(exclude_booking_id)

    approved = db.execute(
        query, parameters
    ).fetchall()

    for row in approved:

        try:
            other_start = parse_booking_time(
                row["preferred_time"]
            )

        except (ValueError, TypeError):
            continue

        other_end = other_start + timedelta(hours=1)

        if overlaps(
            start,
            end,
            other_start,
            other_end
        ):
            return False

    return True


# --------------------------------------------------
# HOME PAGE
# --------------------------------------------------

@app.route("/")
def home():
    return render_template("index.html")


# --------------------------------------------------
# CUSTOMER REGISTRATION
# --------------------------------------------------

@app.route("/signup", methods=["GET", "POST"])
def signup():

    if request.method == "POST":

        name = request.form.get("name", "").strip()
        email = request.form.get("email", "").strip().lower()
        phone = request.form.get("phone", "").strip()

        password = request.form.get("password", "")
        confirm_password = request.form.get(
            "confirm_password", ""
        )

        if not all([
            name,
            email,
            phone,
            password,
            confirm_password
        ]):
            flash("Please fill in all fields.", "error")
            return render_template("signup.html")

        if len(name) > 100:
            flash("Name is too long.", "error")
            return render_template("signup.html")

        if len(email) > 254 or not re.match(
            r"^[^@\s]+@[^@\s]+\.[^@\s]+$",
            email
        ):
            flash("Please enter a valid email address.", "error")
            return render_template("signup.html")

        if len(phone) > 20:
            flash("Please enter a valid phone number.", "error")
            return render_template("signup.html")

        if len(password) < 8:
            flash(
                "Password must contain at least 8 characters.",
                "error"
            )
            return render_template("signup.html")

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return render_template("signup.html")

        with get_db() as db:

            existing = db.execute(
                "SELECT id FROM users WHERE email = ?",
                (email,)
            ).fetchone()

            if existing:
                flash(
                    "An account with this email already exists.",
                    "error"
                )
                return render_template("signup.html")

            db.execute("""
                INSERT INTO users (
                    name, email, phone, password
                )
                VALUES (?, ?, ?, ?)
            """, (
                name,
                email,
                phone,
                generate_password_hash(password)
            ))

        flash(
            "Account created successfully. Please log in.",
            "success"
        )

        return redirect(url_for("login"))

    return render_template("signup.html")


# --------------------------------------------------
# CUSTOMER LOGIN
# --------------------------------------------------

@app.route("/login", methods=["GET", "POST"])
def login():

    if request.method == "POST":

        email = request.form.get(
            "email", ""
        ).strip().lower()

        password = request.form.get("password", "")

        with get_db() as db:
            user = db.execute(
                "SELECT * FROM users WHERE email = ?",
                (email,)
            ).fetchone()

        if user and check_password_hash(
            user["password"], password
        ):

            session.clear()

            session["user_id"] = user["id"]
            session["user_name"] = user["name"]
            session["user_role"] = user["role"] or "customer"

            if session["user_role"] == "admin":
                return redirect(
                    url_for("admin_dashboard")
                )

            return redirect(url_for("dashboard"))

        flash("Invalid email or password.", "error")

    return render_template("login.html")


# --------------------------------------------------
# CUSTOMER DASHBOARD
# --------------------------------------------------

@app.route("/dashboard")
@login_required
def dashboard():

    with get_db() as db:

        bookings = db.execute("""
            SELECT *
            FROM bookings
            WHERE user_id = ?
            ORDER BY id DESC
        """, (session["user_id"],)).fetchall()

    return render_template(
        "dashboard.html",
        name=session.get("user_name", "Customer"),
        bookings=bookings
    )


# --------------------------------------------------
# BOOKING SYSTEM
# --------------------------------------------------

@app.route("/booking", methods=["GET", "POST"])
@login_required
def booking():

    if request.method == "POST":

        sport = request.form.get("sport", "").strip()

        booking_date = request.form.get(
            "booking_date", ""
        ).strip()

        booking_type = request.form.get(
            "booking_type", ""
        ).strip()

        preferred_time = request.form.get(
            "preferred_time", ""
        ).strip()

        notes = request.form.get("notes", "").strip()

        # Validate date.
        try:
            selected_date = date.fromisoformat(booking_date)

        except (ValueError, TypeError):
            flash("Please select a valid date.", "error")
            return redirect(url_for("booking"))

        if selected_date < date.today():
            flash(
                "You cannot book a date in the past.",
                "error"
            )
            return redirect(url_for("booking"))

        if len(notes) > 500:
            flash(
                "Notes cannot exceed 500 characters.",
                "error"
            )
            return redirect(url_for("booking"))

        # Validate group size.
        try:
            group_size = int(
                request.form.get("group_size", "1")
            )

        except (ValueError, TypeError):
            flash("Please enter a valid group size.", "error")
            return redirect(url_for("booking"))

        # ------------------------------
        # SWIMMING
        # ------------------------------

        if sport == "Swimming":

            if booking_type not in [
                "Swimming Morning",
                "Swimming Evening"
            ]:
                flash(
                    "Please select a swimming session.",
                    "error"
                )
                return redirect(url_for("booking"))

            session_name = (
                "Morning"
                if booking_type == "Swimming Morning"
                else "Evening"
            )

            amount = 0
            group_size = 1
            preferred_time = ""

        # ------------------------------
        # BADMINTON
        # ------------------------------

        elif sport == "Badminton":

            valid_services = [
                "Monthly Membership",
                "Hourly Court Booking",
                "Kids Coaching"
            ]

            if booking_type not in valid_services:
                flash(
                    "Please select a badminton service.",
                    "error"
                )
                return redirect(url_for("booking"))

            if booking_type in [
                "Monthly Membership",
                "Hourly Court Booking"
            ]:

                if not 4 <= group_size <= 6:
                    flash(
                        "This badminton booking requires "
                        "4 to 6 people per court.",
                        "error"
                    )
                    return redirect(url_for("booking"))

            elif not 1 <= group_size <= 20:
                flash(
                    "Please enter a valid number of children.",
                    "error"
                )
                return redirect(url_for("booking"))

            if not preferred_time:
                flash(
                    "Please enter your preferred badminton time.",
                    "error"
                )
                return redirect(url_for("booking"))

            if booking_type == "Hourly Court Booking":

                valid, error = validate_badminton_time(
                    preferred_time
                )

                if not valid:
                    flash(error, "error")
                    return redirect(url_for("booking"))

                amount = 500

            elif booking_type == "Monthly Membership":

                if selected_date.weekday() == 6:
                    flash(
                        "Monthly memberships are available "
                        "Monday to Saturday only.",
                        "error"
                    )
                    return redirect(url_for("booking"))

                amount = 1500

            else:
                amount = 2500

            session_name = booking_type

        else:
            flash("Please select a valid sport.", "error")
            return redirect(url_for("booking"))

        # ------------------------------
        # SAVE BOOKING
        # ------------------------------

        with get_db() as db:

            if (
                sport == "Badminton"
                and booking_type == "Hourly Court Booking"
            ):

                available = any(
                    court_is_free(
                        db,
                        booking_date,
                        preferred_time,
                        court
                    )
                    for court in BADMINTON_COURTS
                )

                if not available:
                    flash(
                        "Both badminton courts are already "
                        "booked at that time. Please choose "
                        "another time.",
                        "error"
                    )
                    return redirect(url_for("booking"))

            db.execute("""
                INSERT INTO bookings (
                    user_id,
                    sport,
                    booking_date,
                    session,
                    preferred_time,
                    notes,
                    booking_type,
                    group_size,
                    amount
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """, (
                session["user_id"],
                sport,
                booking_date,
                session_name,
                preferred_time,
                notes,
                booking_type,
                group_size,
                amount
            ))

        flash(
            "Your booking request has been submitted "
            "and is Pending approval.",
            "success"
        )

        return redirect(url_for("dashboard"))

    return render_template(
        "booking.html",
        today=date.today().isoformat()
    )


# --------------------------------------------------
# ADMIN DASHBOARD
# --------------------------------------------------

@app.route("/admin")
@admin_required
def admin_dashboard():

    with get_db() as db:

        bookings = db.execute("""
            SELECT
                bookings.*,
                users.name AS customer_name,
                users.email AS customer_email,
                users.phone AS customer_phone
            FROM bookings
            JOIN users
                ON bookings.user_id = users.id
            ORDER BY
                CASE bookings.status
                    WHEN 'Pending' THEN 0
                    ELSE 1
                END,
                bookings.id DESC
        """).fetchall()

        total_bookings = db.execute(
            "SELECT COUNT(*) AS total FROM bookings"
        ).fetchone()["total"]

        pending_bookings = db.execute(
            """
            SELECT COUNT(*) AS total
            FROM bookings
            WHERE status = 'Pending'
            """
        ).fetchone()["total"]

        approved_bookings = db.execute(
            """
            SELECT COUNT(*) AS total
            FROM bookings
            WHERE status = 'Approved'
            """
        ).fetchone()["total"]

    return render_template(
        "admin.html",
        bookings=bookings,
        total_bookings=total_bookings,
        pending_bookings=pending_bookings,
        approved_bookings=approved_bookings
    )


# --------------------------------------------------
# ADMIN BOOKING STATUS MANAGEMENT
# --------------------------------------------------

@app.route(
    "/admin/booking/<int:booking_id>/status",
    methods=["POST"]
)
@admin_required
def update_booking_status(booking_id):

    new_status = request.form.get(
        "status", ""
    ).strip()

    if new_status not in VALID_STATUSES:
        flash("Invalid booking status.", "error")
        return redirect(url_for("admin_dashboard"))

    with get_db() as db:

        # Lock the database while checking and assigning courts.
        db.execute("BEGIN IMMEDIATE")

        booking = db.execute(
            "SELECT * FROM bookings WHERE id = ?",
            (booking_id,)
        ).fetchone()

        if not booking:
            flash("Booking not found.", "error")
            return redirect(url_for("admin_dashboard"))

        court_number = booking["court_number"]

        if (
            new_status == "Approved"
            and booking["sport"] == "Badminton"
            and booking["booking_type"] == "Hourly Court Booking"
        ):

            valid, error = validate_badminton_time(
                booking["preferred_time"]
            )

            if not valid:
                flash(error, "error")
                return redirect(url_for("admin_dashboard"))

            court_number = None

            # Exclude this booking itself during re-approval.
            for court in BADMINTON_COURTS:

                if court_is_free(
                    db,
                    booking["booking_date"],
                    booking["preferred_time"],
                    court,
                    exclude_booking_id=booking_id
                ):
                    court_number = court
                    break

            if court_number is None:
                flash(
                    "Cannot approve: both courts are occupied "
                    "during this time.",
                    "error"
                )
                return redirect(url_for("admin_dashboard"))

        if new_status != "Approved":
            court_number = None

        db.execute("""
            UPDATE bookings
            SET status = ?, court_number = ?
            WHERE id = ?
        """, (
            new_status,
            court_number,
            booking_id
        ))

    if (
        new_status == "Approved"
        and booking["sport"] == "Badminton"
        and booking["booking_type"] == "Hourly Court Booking"
    ):
        flash(
            f"Booking #{booking_id} approved. "
            f"Assigned Court {court_number}.",
            "success"
        )
    else:
        flash(
            f"Booking #{booking_id} updated to {new_status}.",
            "success"
        )

    return redirect(url_for("admin_dashboard"))


# --------------------------------------------------
# LOGOUT
# --------------------------------------------------

@app.route("/logout")
def logout():

    session.clear()

    flash(
        "You have been logged out.",
        "success"
    )

    return redirect(url_for("home"))


# --------------------------------------------------
# ADMIN ACCOUNT SETUP COMMAND
# --------------------------------------------------

def make_admin(email):

    email = email.strip().lower()

    with get_db() as db:

        user = db.execute(
            "SELECT id, name FROM users WHERE email = ?",
            (email,)
        ).fetchone()

        if not user:
            print(
                "No account found with that email. "
                "Sign up first."
            )
            return

        db.execute(
            "UPDATE users SET role = 'admin' WHERE id = ?",
            (user["id"],)
        )

    print(
        f"Admin access enabled for "
        f"{user['name']} ({email})."
    )


# --------------------------------------------------
# APPLICATION START
# --------------------------------------------------

if __name__ == "__main__":

    init_db()

    if len(sys.argv) == 3 and sys.argv[1] == "make-admin":
        make_admin(sys.argv[2])

    else:
        app.run(
            host="127.0.0.1",
            port=int(os.environ.get("PORT", 5000)),
            debug=os.environ.get("FLASK_DEBUG") == "1"
        )
