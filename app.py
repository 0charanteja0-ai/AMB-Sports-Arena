
import os
import re
import sys
from datetime import date, datetime, timedelta
from functools import wraps
import hashlib

from flask import (
    Flask, render_template, request, redirect,
    url_for, session, flash, abort
)
from werkzeug.security import generate_password_hash, check_password_hash

from database import (
    CourtBookingConflictError,
    DuplicateEmailError,
    database_backend,
    get_db,
    init_sqlite_db,
    verify_database_startup,
)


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

BADMINTON_COURTS = [1, 2]

VALID_STATUSES = ["Pending", "Approved", "Rejected"]

SWIMMING_PACKAGE_PRICES = {
    "Swimming Monthly With Training": 3500,
    "Swimming Monthly Without Training": 3000,
    "Swimming 15-Day With Training": 2000,
    "Swimming 15-Day Without Training": 1500,
    "Swimming 7-Visit Punch Card": 1000,
}

BADMINTON_PACKAGE_PRICES = {
    "Monthly Membership": 1500,
    "Hourly Court Booking": 500,
    "Kids Coaching": 2500,
}


def init_db():
    if database_backend() == "sqlite":
        init_sqlite_db()
    else:
        verify_database_startup()


# Gunicorn startup performs read-only verification only. Local Python startup
# and the explicit bootstrap command initialize/verify below in __main__.
_executable_name = os.path.basename(sys.argv[0]).lower()
if "gunicorn" in _executable_name:
    verify_database_startup()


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


def validate_swimming_booking(selected_date, booking_type, preferred_time):
    if booking_type not in SWIMMING_PACKAGE_PRICES:
        return False, "Please select a valid swimming package."

    if selected_date.weekday() == 0:
        return False, "The swimming pool is closed for maintenance on Mondays."

    if "With Training" in booking_type and selected_date.weekday() > 5:
        return False, "Swimming training is available Tuesday to Saturday only."

    try:
        start = parse_booking_time(preferred_time)
    except (ValueError, TypeError):
        return False, "Please select a valid swimming start time."

    if booking_type == "Swimming 7-Visit Punch Card":
        valid_morning = (
            start >= start.replace(hour=6, minute=0)
            and start < start.replace(hour=8, minute=0)
        )
        valid_evening = (
            start >= start.replace(hour=16, minute=0)
            and start < start.replace(hour=20, minute=0)
        )
        if not (valid_morning or valid_evening):
            return False, "Punch-card swimming times are 6 AM–8 AM or 4 PM–8 PM."
    else:
        valid_morning = (
            start >= start.replace(hour=6, minute=0)
            and start < start.replace(hour=8, minute=0)
        )
        valid_evening = (
            start >= start.replace(hour=17, minute=0)
            and start < start.replace(hour=20, minute=0)
        )
        if not (valid_morning or valid_evening):
            return False, "Membership swimming times are 6 AM–8 AM or 5 PM–8 PM."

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

        try:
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
        except DuplicateEmailError:
            flash(
                "An account with this email already exists.",
                "error"
            )
            return render_template("signup.html")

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

        punch_cards = db.execute("""
            SELECT *
            FROM punch_cards
            WHERE user_id = ?
            ORDER BY id DESC
        """, (session["user_id"],)).fetchall()

        today_iso = date.today().isoformat()
        for card in punch_cards:
            if (
                card["status"] == "active"
                and card["expiry_date"]
                and card["expiry_date"] < today_iso
            ):
                db.execute(
                    "UPDATE punch_cards SET status = 'expired' WHERE id = ?",
                    (card["id"],),
                )
                card["status"] = "expired"

    return render_template(
        "dashboard.html",
        name=session.get("user_name", "Customer"),
        bookings=bookings,
        punch_cards=punch_cards,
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
            legacy_swimming_packages = {
                "Swimming Morning": "Swimming Monthly Without Training",
                "Swimming Evening": "Swimming Monthly Without Training",
            }
            if booking_type in legacy_swimming_packages:
                if not preferred_time:
                    preferred_time = (
                        "06:30"
                        if booking_type == "Swimming Morning"
                        else "17:30"
                    )
                if not request.form.get("swimming_session", "").strip():
                    session_name = (
                        "Morning"
                        if booking_type == "Swimming Morning"
                        else "Evening"
                    )
                    # Stored in request.form is immutable; retain the value locally
                    # for the session consistency check below.
                    legacy_session_name = session_name
                else:
                    legacy_session_name = request.form.get(
                        "swimming_session", ""
                    ).strip()
                booking_type = legacy_swimming_packages[booking_type]

            if booking_type not in SWIMMING_PACKAGE_PRICES:
                flash("Please select a valid swimming package.", "error")
                return redirect(url_for("booking"))

            valid, error = validate_swimming_booking(
                selected_date,
                booking_type,
                preferred_time,
            )
            if not valid:
                flash(error, "error")
                return redirect(url_for("booking"))

            session_name = (
                legacy_session_name
                if "legacy_session_name" in locals()
                else request.form.get("swimming_session", "").strip()
            )
            if session_name not in ["Morning", "Evening"]:
                flash("Please select a swimming session.", "error")
                return redirect(url_for("booking"))

            start = parse_booking_time(preferred_time)
            if booking_type == "Swimming 7-Visit Punch Card":
                session_valid = (
                    session_name == "Morning"
                    and start >= start.replace(hour=6, minute=0)
                    and start < start.replace(hour=8, minute=0)
                ) or (
                    session_name == "Evening"
                    and start >= start.replace(hour=16, minute=0)
                    and start < start.replace(hour=20, minute=0)
                )
            else:
                session_valid = (
                    session_name == "Morning"
                    and start >= start.replace(hour=6, minute=0)
                    and start < start.replace(hour=8, minute=0)
                ) or (
                    session_name == "Evening"
                    and start >= start.replace(hour=17, minute=0)
                    and start < start.replace(hour=20, minute=0)
                )
            if not session_valid:
                flash(
                    "The selected swimming time does not match the chosen session.",
                    "error",
                )
                return redirect(url_for("booking"))

            amount = SWIMMING_PACKAGE_PRICES[booking_type]
            group_size = 1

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

                valid, error = validate_badminton_time(preferred_time)
                if not valid:
                    flash(error, "error")
                    return redirect(url_for("booking"))

                amount = 1500

            else:
                try:
                    coaching_start = parse_booking_time(preferred_time)
                except (ValueError, TypeError):
                    flash("Please select a valid kids coaching time.", "error")
                    return redirect(url_for("booking"))

                coaching_end = coaching_start + timedelta(hours=1)
                reserved_start = coaching_start.replace(hour=17, minute=0)
                reserved_end = coaching_start.replace(hour=19, minute=0)
                if coaching_start < reserved_start or coaching_end > reserved_end:
                    flash(
                        "Kids coaching must fit within the reserved "
                        "5 PM to 7 PM coaching window.",
                        "error",
                    )
                    return redirect(url_for("booking"))

                amount = 2500

            amount = BADMINTON_PACKAGE_PRICES[booking_type]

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

            booking_cursor = db.execute("""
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
                RETURNING id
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
            booking_row = booking_cursor.fetchone()
            booking_id = booking_row["id"]

            if (
                sport == "Swimming"
                and booking_type == "Swimming 7-Visit Punch Card"
            ):
                activation_date = date.today()
                expiry_date = activation_date + timedelta(days=30)
                db.execute("""
                    INSERT INTO punch_cards (
                        user_id,
                        booking_id,
                        activation_date,
                        expiry_date,
                        total_visits,
                        used_visits,
                        remaining_visits,
                        status,
                        payment_status
                    )
                    VALUES (?, ?, ?, ?, 7, 0, 7, 'pending', 'pending')
                """, (
                    session["user_id"],
                    booking_id,
                    activation_date.isoformat(),
                    expiry_date.isoformat(),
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

        punch_cards = db.execute("""
            SELECT punch_cards.*,
                   users.name AS customer_name,
                   users.email AS customer_email
            FROM punch_cards
            JOIN users ON punch_cards.user_id = users.id
            ORDER BY punch_cards.id DESC
        """).fetchall()

    return render_template(
        "admin.html",
        bookings=bookings,
        total_bookings=total_bookings,
        pending_bookings=pending_bookings,
        approved_bookings=approved_bookings,
        punch_cards=punch_cards,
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

    try:
        with get_db() as db:

            if database_backend() == "sqlite":
                db.execute("BEGIN IMMEDIATE")
                booking = db.execute(
                    "SELECT * FROM bookings WHERE id = ?",
                    (booking_id,)
                ).fetchone()
            else:
                booking = db.execute(
                    "SELECT * FROM bookings WHERE id = ? FOR UPDATE",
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

                if database_backend() == "postgresql":
                    for court in BADMINTON_COURTS:
                        lock_identity = (
                            f"{court}:{booking['booking_date']}"
                        )
                        lock_key = int(
                            hashlib.sha256(
                                lock_identity.encode("utf-8")
                            ).hexdigest()[:15],
                            16,
                        )
                        db.execute(
                            "SELECT pg_advisory_xact_lock(?)",
                            (lock_key,)
                        )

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
    except CourtBookingConflictError:
        flash(
            "Cannot approve: both courts are occupied "
            "during this time.",
            "error"
        )
        return redirect(url_for("admin_dashboard"))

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
# PUNCH-CARD ADMINISTRATION
# --------------------------------------------------

@app.route("/admin/punch-card/<int:card_id>/activate", methods=["POST"])
@admin_required
def activate_punch_card(card_id):
    today = date.today()

    try:
        with get_db() as db:
            if database_backend() == "sqlite":
                db.execute("BEGIN IMMEDIATE")
                card = db.execute(
                    "SELECT * FROM punch_cards WHERE id = ?",
                    (card_id,),
                ).fetchone()
            else:
                card = db.execute(
                    "SELECT * FROM punch_cards WHERE id = ? FOR UPDATE",
                    (card_id,),
                ).fetchone()

            if not card:
                flash("Punch card not found.", "error")
                return redirect(url_for("admin_dashboard"))

            if card["status"] not in ["pending", "cancelled"]:
                flash("This punch card has already been activated.", "error")
                return redirect(url_for("admin_dashboard"))

            db.execute("""
                UPDATE punch_cards
                SET activation_date = ?,
                    expiry_date = ?,
                    status = 'active',
                    payment_status = 'confirmed'
                WHERE id = ?
            """, (
                today.isoformat(),
                (today + timedelta(days=30)).isoformat(),
                card_id,
            ))
    except Exception:
        flash("Unable to activate punch card.", "error")
        return redirect(url_for("admin_dashboard"))

    flash("Punch card payment confirmed and activated.", "success")
    return redirect(url_for("admin_dashboard"))


@app.route("/admin/punch-card/record-visit", methods=["POST"])
@admin_required
def record_punch_card_visit():
    card_id = request.form.get("card_id", "").strip()
    booking_id = request.form.get("booking_id", "").strip()

    try:
        card_id = int(card_id)
        booking_id = int(booking_id)
    except (TypeError, ValueError):
        flash("A valid punch card and booking are required.", "error")
        return redirect(url_for("admin_dashboard"))

    today = date.today()

    try:
        with get_db() as db:
            if database_backend() == "sqlite":
                db.execute("BEGIN IMMEDIATE")
                card = db.execute(
                    "SELECT * FROM punch_cards WHERE id = ?",
                    (card_id,),
                ).fetchone()
            else:
                card = db.execute(
                    "SELECT * FROM punch_cards WHERE id = ? FOR UPDATE",
                    (card_id,),
                ).fetchone()

            if not card:
                flash("Punch card not found.", "error")
                return redirect(url_for("admin_dashboard"))

            booking = db.execute(
                "SELECT * FROM bookings WHERE id = ?",
                (booking_id,),
            ).fetchone()

            if not booking:
                flash("Booking not found.", "error")
                return redirect(url_for("admin_dashboard"))

            if (
                booking["user_id"] != card["user_id"]
                or booking["sport"] != "Swimming"
                or booking["booking_type"] != "Swimming 7-Visit Punch Card"
                or booking["status"] != "Approved"
            ):
                flash(
                    "The booking could not be verified for this customer and punch card.",
                    "error",
                )
                return redirect(url_for("admin_dashboard"))

            try:
                booking_date = date.fromisoformat(booking["booking_date"])
            except (TypeError, ValueError):
                flash("The booking has an invalid date.", "error")
                return redirect(url_for("admin_dashboard"))

            valid, error = validate_swimming_booking(
                booking_date,
                "Swimming 7-Visit Punch Card",
                booking["preferred_time"],
            )
            if not valid:
                flash(error, "error")
                return redirect(url_for("admin_dashboard"))

            expiry_date = card["expiry_date"]
            if expiry_date and date.fromisoformat(expiry_date) < today:
                db.execute(
                    "UPDATE punch_cards SET status = 'expired' WHERE id = ?",
                    (card_id,),
                )
                flash("This punch card has expired.", "error")
                return redirect(url_for("admin_dashboard"))

            if card["status"] != "active":
                flash("The punch card must be activated before visits.", "error")
                return redirect(url_for("admin_dashboard"))

            if card["remaining_visits"] <= 0:
                db.execute(
                    "UPDATE punch_cards SET status = 'used' WHERE id = ?",
                    (card_id,),
                )
                flash("This punch card has no remaining visits.", "error")
                return redirect(url_for("admin_dashboard"))

            existing_visit = db.execute(
                "SELECT id FROM punch_card_visits "
                "WHERE punch_card_id = ? AND booking_id = ?",
                (card_id, booking_id),
            ).fetchone()
            if existing_visit:
                flash("This booking visit was already recorded.", "error")
                return redirect(url_for("admin_dashboard"))

            db.execute("""
                INSERT INTO punch_card_visits (
                    punch_card_id, booking_id, visit_date
                )
                VALUES (?, ?, ?)
            """, (
                card_id,
                booking_id,
                booking["booking_date"],
            ))

            remaining = card["remaining_visits"] - 1
            used = card["used_visits"] + 1
            status = "used" if remaining == 0 else "active"
            db.execute("""
                UPDATE punch_cards
                SET used_visits = ?,
                    remaining_visits = ?,
                    status = ?
                WHERE id = ?
            """, (
                used,
                remaining,
                status,
                card_id,
            ))
    except Exception:
        flash("Unable to record punch-card visit.", "error")
        return redirect(url_for("admin_dashboard"))

    flash("Punch-card visit recorded.", "success")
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

    if len(sys.argv) >= 2 and sys.argv[1] == "init-db":
        if database_backend() == "sqlite":
            init_db()
        else:
            verify_database_startup()
    elif len(sys.argv) == 3 and sys.argv[1] == "make-admin":
        init_db()
        make_admin(sys.argv[2])
    else:
        init_db()
        app.run(
            host="127.0.0.1",
            port=int(os.environ.get("PORT", 5000)),
            debug=os.environ.get("FLASK_DEBUG") == "1"
        )
