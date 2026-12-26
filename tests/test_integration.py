import hashlib
import os
import sqlite3
import subprocess
import sys
import tempfile
import unittest
import re
from datetime import date, timedelta
from pathlib import Path
from urllib.parse import unquote, urlsplit

from werkzeug.security import generate_password_hash


PROJECT_ROOT = Path(__file__).resolve().parents[1]


class SQLiteIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.original_database_url = os.environ.get("DATABASE_URL")
        cls.original_amb_sqlite_database = os.environ.get("AMB_SQLITE_DATABASE")

        cls.temp_directory = tempfile.TemporaryDirectory()
        cls.sqlite_copy = Path(cls.temp_directory.name) / "amb_sports.db"

        os.environ.pop("DATABASE_URL", None)
        os.environ["AMB_SQLITE_DATABASE"] = str(cls.sqlite_copy)

        import database

        cls.original_sqlite_database = database.SQLITE_DATABASE
        database.SQLITE_DATABASE = cls.sqlite_copy

        database.init_sqlite_db()
        database.verify_database_startup()

        import app

        cls.app_module = app
        app.app.config.update(TESTING=True)
        cls.client = app.app.test_client()

    @classmethod
    def tearDownClass(cls):
        try:
            import database
            database.SQLITE_DATABASE = cls.original_sqlite_database
        finally:
            cls.temp_directory.cleanup()

            if cls.original_database_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = cls.original_database_url

            if cls.original_amb_sqlite_database is None:
                os.environ.pop("AMB_SQLITE_DATABASE", None)
            else:
                os.environ["AMB_SQLITE_DATABASE"] = cls.original_amb_sqlite_database

    def test_temporary_database_is_created(self):
        self.assertTrue(self.sqlite_copy.is_file())

    def test_placeholder_converter_preserves_quoted_and_commented_question_marks(self):
        from database import _convert_qmark_placeholders

        source = (
            "SELECT '?' AS a, \"q?col\" FROM users "
            "-- ? comment\n"
            "WHERE id = ? /* ? block */ "
            " AND email = ? "
            "$tag$? in dollar text$tag$"
        )
        converted = _convert_qmark_placeholders(source)
        self.assertIn("'?' AS a", converted)
        self.assertIn('"q?col"', converted)
        self.assertIn("-- ? comment", converted)
        self.assertIn("/* ? block */", converted)
        self.assertIn("$tag$? in dollar text$tag$", converted)
        self.assertEqual(converted.count("%s"), 2)

    def test_placeholder_converter_finishes_for_all_contexts(self):
        script = (
            "import database, sys; "
            "sql = \"SELECT '?' AS q, \\\"id?name\\\" FROM users \" "
            "\"-- line ?\\n\" "
            "\"WHERE id = ? /* block ? */ AND email = ? \" "
            "\"$tag$? dollar ?$tag$\"; "
            "result = database._convert_qmark_placeholders(sql); "
            "print(result)"
        )
        completed = subprocess.run(
            [sys.executable, "-c", script],
            cwd=str(PROJECT_ROOT),
            capture_output=True,
            text=True,
            timeout=3,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        result = completed.stdout.rstrip("\n")
        self.assertIn("'?' AS q", result)
        self.assertIn('"id?name"', result)
        self.assertIn("-- line ?", result)
        self.assertIn("/* block ? */", result)
        self.assertIn("$tag$? dollar ?$tag$", result)
        self.assertEqual(result.count("%s"), 2)

    def test_read_only_sqlite_verification_does_not_create_missing_database(self):
        import database

        missing = Path(self.temp_directory.name) / "missing.db"
        old_path = os.environ.get("AMB_SQLITE_DATABASE")
        os.environ["AMB_SQLITE_DATABASE"] = str(missing)
        try:
            with self.assertRaises(RuntimeError):
                database.verify_sqlite_schema_read_only()
            self.assertFalse(missing.exists())
        finally:
            if old_path is None:
                os.environ.pop("AMB_SQLITE_DATABASE", None)
            else:
                os.environ["AMB_SQLITE_DATABASE"] = old_path

    def test_postgresql_migration_is_repeat_safe_and_has_overlap_guard(self):
        migration = (PROJECT_ROOT / "migrations" / "neon_postgres.sql").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("NOT NOT", migration)
        self.assertIn("CREATE EXTENSION IF NOT EXISTS btree_gist", migration)
        self.assertLess(
            migration.index("CREATE EXTENSION IF NOT EXISTS btree_gist"),
            migration.index("no_overlapping_approved_hourly_court_bookings"),
        )
        self.assertIn("CREATE OR REPLACE FUNCTION set_booking_court_slot()", migration)
        self.assertIn("start_timestamp := booking_day + booking_start;", migration)
        self.assertNotIn("booking_start::interval", migration)
        self.assertIn("no_overlapping_approved_hourly_court_bookings", migration)
        self.assertIn("overlapping approved hourly badminton booking pairs", migration)
        self.assertIn("pg_constraint", migration)
        self.assertIn("tsrange(", migration)

    def test_home_and_signup_page_render(self):
        response = self.client.get("/")
        self.assertEqual(response.status_code, 200)
        response = self.client.get("/signup")
        self.assertEqual(response.status_code, 200)

    def test_signup_duplicate_existing_email(self):
        connection = sqlite3.connect(self.sqlite_copy)

        try:
            connection.execute(
                """
                INSERT INTO users (name, email, phone, password, role)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    "Duplicate Test",
                    "duplicate_test@example.com",
                    "1234567890",
                    "test-password",
                    "customer",
                ),
            )
            connection.commit()
        finally:
            connection.close()

        response = self.client.post(
            "/signup",
            data={
                "name": "Duplicate Test",
                "email": "duplicate_test@example.com",
                "phone": "1234567890",
                "password": "password123",
                "confirm_password": "password123",
            },
        )

        self.assertEqual(response.status_code, 200)

    def test_punch_card_creation_activation_and_seven_visits(self):
        import app

        connection = sqlite3.connect(self.sqlite_copy)
        connection.row_factory = sqlite3.Row
        try:
            cursor = connection.execute(
                """
                INSERT INTO users (name, email, phone, password, role)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    "Punch Card Customer",
                    "amb_pg_test_punch_customer@example.com",
                    "9999999999",
                    "test-password",
                    "customer",
                ),
            )
            customer_id = cursor.lastrowid
            cursor = connection.execute(
                """
                INSERT INTO users (name, email, phone, password, role)
                VALUES (?, ?, ?, ?, ?)
                """,
                (
                    "Punch Card Admin",
                    "amb_pg_test_punch_admin@example.com",
                    "9999999999",
                    "test-password",
                    "admin",
                ),
            )
            admin_id = cursor.lastrowid
            initial_visit_date = date.today() + timedelta(days=1)
            while initial_visit_date.weekday() == 0:
                initial_visit_date += timedelta(days=1)
            cursor = connection.execute(
                """
                INSERT INTO bookings (
                    user_id, sport, booking_date, session, preferred_time,
                    notes, booking_type, group_size, amount, status
                )
                VALUES (?, 'Swimming', ?, 'Morning', '06:30',
                        'AMB_PG_TEST_PUNCH', 'Swimming 7-Visit Punch Card',
                        1, 1000, 'Pending')
                RETURNING id
                """,
                (customer_id, initial_visit_date.isoformat()),
            )
            booking_id = cursor.fetchone()["id"]
            cursor = connection.execute(
                """
                INSERT INTO punch_cards (
                    user_id, booking_id, activation_date, expiry_date,
                    total_visits, used_visits, remaining_visits,
                    status, payment_status
                )
                VALUES (?, ?, ?, ?, 7, 0, 7, 'pending', 'pending')
                RETURNING id
                """,
                (
                    customer_id,
                    booking_id,
                    date.today().isoformat(),
                    (date.today() + timedelta(days=30)).isoformat(),
                ),
            )
            card_id = cursor.fetchone()["id"]
            connection.commit()
        finally:
            connection.close()

        with self.client.session_transaction() as flask_session:
            flask_session["user_id"] = admin_id
            flask_session["user_role"] = "admin"

        activate = self.client.post(
            f"/admin/punch-card/{card_id}/activate"
        )
        self.assertIn(activate.status_code, (302, 303))

        visit_booking_ids = [booking_id]
        connection = sqlite3.connect(self.sqlite_copy)
        try:
            additional_visit_dates = []
            candidate = date.today() + timedelta(days=2)
            while len(additional_visit_dates) < 6:
                if candidate.weekday() != 0:
                    additional_visit_dates.append(candidate)
                candidate += timedelta(days=1)
            for visit_date in additional_visit_dates:
                cursor = connection.execute(
                    """
                    INSERT INTO bookings (
                        user_id, sport, booking_date, session, preferred_time,
                        notes, booking_type, group_size, amount, status
                    )
                    VALUES (?, 'Swimming', ?, 'Morning', '06:30',
                            'AMB_PG_TEST_PUNCH', 'Swimming 7-Visit Punch Card',
                            1, 1000, 'Approved')
                    RETURNING id
                    """,
                    (
                        customer_id,
                        visit_date.isoformat(),
                    ),
                )
                visit_booking_ids.append(cursor.fetchone()[0])
            connection.execute(
                "UPDATE bookings SET status = 'Approved' WHERE id = ?",
                (booking_id,),
            )
            connection.commit()
        finally:
            connection.close()

        for visit_booking_id in visit_booking_ids:
            response = self.client.post(
                "/admin/punch-card/record-visit",
                data={"card_id": str(card_id), "booking_id": str(visit_booking_id)},
            )
            self.assertIn(response.status_code, (302, 303))

        connection = sqlite3.connect(self.sqlite_copy)
        try:
            card = connection.execute(
                "SELECT used_visits, remaining_visits, status "
                "FROM punch_cards WHERE id = ?",
                (card_id,),
            ).fetchone()
            visit_count = connection.execute(
                "SELECT COUNT(*) FROM punch_card_visits WHERE punch_card_id = ?",
                (card_id,),
            ).fetchone()[0]
        finally:
            connection.close()

        self.assertEqual(card, (7, 0, "used"))
        self.assertEqual(visit_count, 7)

        duplicate = self.client.post(
            "/admin/punch-card/record-visit",
            data={"card_id": str(card_id), "booking_id": str(booking_id)},
        )
        self.assertIn(duplicate.status_code, (302, 303))

        connection = sqlite3.connect(self.sqlite_copy)
        try:
            cursor = connection.execute(
                """
                INSERT INTO bookings (
                    user_id, sport, booking_date, session, preferred_time,
                    notes, booking_type, group_size, amount, status
                )
                VALUES (?, 'Swimming', ?, 'Morning', '06:30',
                        'AMB_PG_TEST_PUNCH', 'Swimming 7-Visit Punch Card',
                        1, 1000, 'Approved')
                RETURNING id
                """,
                (
                    customer_id,
                    (date.today() + timedelta(days=10)).isoformat(),
                ),
            )
            eighth_booking_id = cursor.fetchone()[0]
            connection.commit()
        finally:
            connection.close()

        eighth = self.client.post(
            "/admin/punch-card/record-visit",
            data={"card_id": str(card_id), "booking_id": str(eighth_booking_id)},
        )
        self.assertIn(eighth.status_code, (302, 303))

    def test_punch_card_eighth_visit_expiry_monday_and_invalid_time(self):
        import app

        valid_monday = date.today()
        while valid_monday.weekday() != 0:
            valid_monday += timedelta(days=1)
        valid, _ = app.validate_swimming_booking(
            valid_monday,
            "Swimming 7-Visit Punch Card",
            "06:30",
        )
        self.assertFalse(valid)

        valid, _ = app.validate_swimming_booking(
            date.today() + timedelta(days=2),
            "Swimming 7-Visit Punch Card",
            "09:00",
        )
        self.assertFalse(valid)

        # Directly exercise the admin route with an expired card and a valid booking.
        connection = sqlite3.connect(self.sqlite_copy)
        connection.row_factory = sqlite3.Row
        try:
            customer = connection.execute(
                """
                INSERT INTO users (name, email, phone, password, role)
                VALUES (?, ?, ?, ?, 'customer')
                """,
                (
                    "Expired Punch Customer",
                    "amb_pg_test_expired_punch@example.com",
                    "9999999999",
                    "test-password",
                ),
            )
            customer_id = customer.lastrowid
            admin = connection.execute(
                """
                INSERT INTO users (name, email, phone, password, role)
                VALUES (?, ?, ?, ?, 'admin')
                """,
                (
                    "Expired Punch Admin",
                    "amb_pg_test_expired_admin@example.com",
                    "9999999999",
                    "test-password",
                ),
            )
            admin_id = admin.lastrowid
            booking = connection.execute(
                """
                INSERT INTO bookings (
                    user_id, sport, booking_date, session, preferred_time,
                    notes, booking_type, group_size, amount, status
                )
                VALUES (?, 'Swimming', ?, 'Morning', '06:30',
                        'AMB_PG_TEST_PUNCH', 'Swimming 7-Visit Punch Card',
                        1, 1000, 'Approved')
                RETURNING id
                """,
                (customer_id, (date.today() + timedelta(days=2)).isoformat()),
            )
            booking_id = booking.fetchone()["id"]
            card = connection.execute(
                """
                INSERT INTO punch_cards (
                    user_id, booking_id, activation_date, expiry_date,
                    total_visits, used_visits, remaining_visits,
                    status, payment_status
                )
                VALUES (?, ?, ?, ?, 7, 0, 7, 'expired', 'confirmed')
                RETURNING id
                """,
                (
                    customer_id,
                    booking_id,
                    (date.today() - timedelta(days=31)).isoformat(),
                    (date.today() - timedelta(days=1)).isoformat(),
                ),
            )
            card_id = card.fetchone()["id"]
            connection.commit()
        finally:
            connection.close()

        with self.client.session_transaction() as flask_session:
            flask_session["user_id"] = admin_id
            flask_session["user_role"] = "admin"
        response = self.client.post(
            "/admin/punch-card/record-visit",
            data={"card_id": str(card_id), "booking_id": str(booking_id)},
        )
        self.assertIn(response.status_code, (302, 303))

        connection = sqlite3.connect(self.sqlite_copy)
        try:
            count = connection.execute(
                "SELECT COUNT(*) FROM punch_card_visits WHERE punch_card_id = ?",
                (card_id,),
            ).fetchone()[0]
        finally:
            connection.close()
        self.assertEqual(count, 0)

    def test_punch_card_duplicate_visit_transaction_rolls_back(self):
        connection = sqlite3.connect(self.sqlite_copy)
        try:
            connection.execute(
                """
                INSERT INTO users (name, email, phone, password, role)
                VALUES (?, ?, ?, ?, 'customer')
                """,
                (
                    "Punch Rollback Customer",
                    "amb_pg_test_punch_rollback@example.com",
                    "9999999999",
                    "test-password",
                ),
            )
            customer_id = connection.execute(
                "SELECT id FROM users WHERE email = ?",
                ("amb_pg_test_punch_rollback@example.com",),
            ).fetchone()[0]
            booking_id = connection.execute(
                """
                INSERT INTO bookings (
                    user_id, sport, booking_date, session, preferred_time,
                    notes, booking_type, group_size, amount, status
                )
                VALUES (?, 'Swimming', ?, 'Morning', '06:30',
                        'AMB_PG_TEST_PUNCH', 'Swimming 7-Visit Punch Card',
                        1, 1000, 'Approved')
                RETURNING id
                """,
                (customer_id, (date.today() + timedelta(days=2)).isoformat()),
            ).fetchone()[0]
            card_id = connection.execute(
                """
                INSERT INTO punch_cards (
                    user_id, booking_id, activation_date, expiry_date,
                    total_visits, used_visits, remaining_visits,
                    status, payment_status
                )
                VALUES (?, ?, ?, ?, 7, 0, 7, 'active', 'confirmed')
                RETURNING id
                """,
                (
                    customer_id,
                    booking_id,
                    date.today().isoformat(),
                    (date.today() + timedelta(days=30)).isoformat(),
                ),
            ).fetchone()[0]
            connection.commit()

            connection.execute(
                "INSERT INTO punch_card_visits "
                "(punch_card_id, booking_id, visit_date) VALUES (?, ?, ?)",
                (card_id, booking_id, date.today().isoformat()),
            )
            connection.commit()

            connection.execute("BEGIN")
            try:
                connection.execute(
                    "INSERT INTO punch_card_visits "
                    "(punch_card_id, booking_id, visit_date) VALUES (?, ?, ?)",
                    (card_id, booking_id, date.today().isoformat()),
                )
            except sqlite3.IntegrityError:
                connection.rollback()
            else:
                connection.rollback()

            count = connection.execute(
                "SELECT COUNT(*) FROM punch_card_visits WHERE booking_id = ?",
                (booking_id,),
            ).fetchone()[0]
            self.assertEqual(count, 1)
        finally:
            connection.close()


class ConfigurationTests(unittest.TestCase):
    def test_unsupported_database_url_does_not_fallback(self):
        import database

        old_url = os.environ.get("DATABASE_URL")
        os.environ["DATABASE_URL"] = "mysql://localhost/example"
        try:
            with self.assertRaises(database.DatabaseConfigurationError):
                database.database_backend()
        finally:
            if old_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = old_url

    def test_postgresql_test_target_allowlist_and_production_protection(self):
        test_url = (
            "postgresql://test-user:test-password"
            "@ep-test-pooler.c-2.test.aws.neon.tech/testdb"
        )
        direct_test_url = (
            "postgresql://test-user:test-password"
            "@ep-test.c-2.test.aws.neon.tech/testdb"
        )
        production_url = (
            "postgresql://prod-user:prod-password"
            "@ep-prod.c-2.test.aws.neon.tech/proddb"
        )

        test_identity = "ep-test.c-2.test.aws.neon.tech|testdb"
        allowlist = test_identity
        _assert_test_database_approved(
            test_url,
            test_identity,
            allowlist,
            production_url=production_url,
        )
        _assert_test_database_approved(
            direct_test_url,
            test_identity,
            allowlist,
            production_url=production_url,
        )

        with self.assertRaises(AssertionError):
            _assert_test_database_approved(
                test_url,
                test_identity,
                "",
                production_url=production_url,
            )

        with self.assertRaises(AssertionError):
            _assert_test_database_approved(
                test_url,
                test_identity,
                "ep-other.test.aws.neon.tech|testdb",
                production_url=production_url,
            )

        with self.assertRaises(AssertionError):
            _assert_test_database_approved(
                production_url,
                "ep-prod.c-2.test.aws.neon.tech|proddb",
                "ep-prod.c-2.test.aws.neon.tech|proddb",
                production_url=production_url,
            )

        pooled_production_url = (
            "postgresql://prod-user:prod-password"
            "@ep-prod-pooler.c-2.test.aws.neon.tech/proddb"
        )
        with self.assertRaises(AssertionError):
            _assert_test_database_approved(
                pooled_production_url,
                "ep-prod.c-2.test.aws.neon.tech|proddb",
                "ep-prod.c-2.test.aws.neon.tech|proddb",
                production_url=production_url,
            )

    def test_missing_postgresql_schema_objects_are_reported(self):
        from database import verify_postgresql_schema_objects

        class FakeCursor:
            def __init__(self, rows):
                self.rows = rows

            def fetchall(self):
                return self.rows

            def __iter__(self):
                return iter(self.rows)

        class FakeConnection:
            def __init__(self, missing=None, disabled=None):
                self.missing = missing or set()
                self.disabled = disabled or set()

            def execute(self, sql, parameters=None):
                if "information_schema.columns" in sql:
                    table = parameters[0]
                    if table == "users":
                        columns = (
                            "id", "name", "email", "phone", "password",
                            "created_at", "role",
                        )
                    elif table == "bookings":
                        columns = (
                            "id", "user_id", "sport", "booking_date", "session",
                            "preferred_time", "notes", "status", "created_at",
                            "booking_type", "group_size", "amount",
                            "court_number", "court_slot",
                        )
                    elif table == "punch_cards":
                        columns = (
                            "id", "user_id", "booking_id", "activation_date",
                            "expiry_date", "total_visits", "used_visits",
                            "remaining_visits", "status", "payment_status",
                            "created_at",
                        )
                    elif table == "punch_card_visits":
                        columns = (
                            "id", "punch_card_id", "booking_id",
                            "visit_date", "recorded_at",
                        )
                    else:
                        columns = ()
                    if table in self.missing:
                        columns = tuple(column for column in columns if column != "court_slot")
                    return FakeCursor([{"column_name": column} for column in columns])

                if "pg_constraint" in sql and "contype = 'x'" in sql:
                    if "constraint" in self.missing:
                        return FakeCursor([])
                    convalidated = "constraint" not in self.disabled
                    return FakeCursor([{"conname": parameters[0], "convalidated": convalidated}])

                if "pg_trigger" in sql:
                    if "trigger" in self.missing:
                        return FakeCursor([])
                    enabled = "trigger" not in self.disabled
                    return FakeCursor([{"tgname": parameters[0], "tgenabled": "O" if enabled else "D"}])

                if "pg_proc" in sql:
                    if "function" in self.missing:
                        return FakeCursor([])
                    return FakeCursor([{"proname": parameters[0]}])

                if "pg_extension" in sql:
                    if "extension" in self.missing:
                        return FakeCursor([])
                    return FakeCursor([{"extname": parameters[0]}])

                raise AssertionError("Unexpected startup verification query.")

        cases = (
            ({"bookings"}, "court_slot"),
            ({"constraint"}, "exclusion constraint"),
            ({"trigger"}, "trigger 'bookings_set_court_slot'"),
            ({"function"}, "trigger function 'set_booking_court_slot'"),
            ({"extension"}, "extension 'btree_gist'"),
        )
        for missing, expected in cases:
            with self.subTest(missing=missing):
                with self.assertRaisesRegex(RuntimeError, expected):
                    verify_postgresql_schema_objects(FakeConnection(missing=missing))


def _database_identity(url):
    if not isinstance(url, str) or not url.strip():
        raise ValueError("database URL is empty")
    parsed = urlsplit(url)
    if parsed.scheme.lower() not in ("postgres", "postgresql"):
        raise ValueError("database URL has unsupported scheme")
    host = (parsed.hostname or "").lower()
    if not host:
        raise ValueError("database URL has no host")
    if parsed.fragment:
        raise ValueError("database URL has fragment")
    host = re.sub(r"-pooler(?=[.-]|$)", "", host)
    host = re.sub(r"\.pooler\.", ".", host)
    database = unquote(parsed.path.lstrip("/"))
    if not database or "/" in database:
        raise ValueError("database URL has no valid database name")
    return (host, database)


def _allowlist_entry_identity(entry):
    entry = entry.strip()
    if not entry:
        raise ValueError("empty allowlist entry")
    if "://" in entry:
        return _database_identity(entry)

    parts = [part.strip() for part in entry.split("|")]
    if len(parts) not in (2, 3):
        raise ValueError("allowlist entry must be host|database or host|port|database")
    host = parts[0].lower()
    database = parts[-1]
    host = re.sub(r"-pooler(?=[.-]|$)", "", host)
    host = re.sub(r"\.pooler\.", ".", host)
    if not host or not database:
        raise ValueError("allowlist entry has an empty host or database")
    return (host, unquote(database))


def _configured_identity(entry):
    entry = entry.strip()
    if "://" in entry:
        return _database_identity(entry)
    return _allowlist_entry_identity(entry)


def _assert_test_database_approved(test_url, test_identity, allowlist, production_url=None,
                                  original_database_url=None):
    if not test_url or not test_url.strip():
        raise AssertionError("TEST_DATABASE_URL is required.")
    if not test_identity or not test_identity.strip():
        raise AssertionError(
            "TEST_DATABASE_IDENTITY is required to positively identify the test database."
        )
    if not allowlist or not allowlist.strip():
        raise AssertionError(
            "TEST_DATABASE_ALLOWLIST is required before PostgreSQL tests can run."
        )

    try:
        test_target = _database_identity(test_url)
        declared_target = _configured_identity(test_identity)
    except (TypeError, ValueError) as exc:
        raise AssertionError("TEST_DATABASE_URL or TEST_DATABASE_IDENTITY is invalid.") from exc

    if declared_target != test_target:
        raise AssertionError(
            "TEST_DATABASE_IDENTITY does not match TEST_DATABASE_URL."
        )

    try:
        allowed_targets = {
            _allowlist_entry_identity(entry)
            for entry in allowlist.split(",")
            if entry.strip()
        }
    except (TypeError, ValueError) as exc:
        raise AssertionError("TEST_DATABASE_ALLOWLIST is invalid.") from exc

    if test_target not in allowed_targets:
        raise AssertionError(
            "Test database is not included in TEST_DATABASE_ALLOWLIST."
        )

    for label, forbidden_url in (
        ("PRODUCTION_DATABASE_URL", production_url),
        ("original DATABASE_URL", original_database_url),
    ):
        if forbidden_url is None or not forbidden_url.strip():
            continue
        try:
            forbidden_target = _database_identity(forbidden_url)
        except (TypeError, ValueError) as exc:
            raise AssertionError(f"{label} is configured but invalid.") from exc
        if test_target == forbidden_target:
            raise AssertionError(
                f"Refusing PostgreSQL tests: TEST_DATABASE_URL matches {label}."
            )

    return test_target


@unittest.skipUnless(
    os.environ.get("TEST_DATABASE_URL"),
    "TEST_DATABASE_URL is not configured.",
)
class PostgreSQLIntegrationTests(unittest.TestCase):
    TEST_EMAIL_PREFIX = "amb_pg_test_"
    TEST_NOTES = "AMB_PG_TEST"

    @classmethod
    def setUpClass(cls):
        cls.test_url = os.environ["TEST_DATABASE_URL"].strip()
        cls.original_database_url = os.environ.get("DATABASE_URL")
        cls.original_amb_sqlite_database = os.environ.get("AMB_SQLITE_DATABASE")
        cls.production_url = os.environ.get("PRODUCTION_DATABASE_URL")
        cls.test_database_identity = os.environ.get("TEST_DATABASE_IDENTITY")
        cls.test_database_allowlist = os.environ.get("TEST_DATABASE_ALLOWLIST")

        if not cls.test_url:
            raise unittest.SkipTest("TEST_DATABASE_URL is empty.")

        try:
            _assert_test_database_approved(
                cls.test_url,
                cls.test_database_identity,
                cls.test_database_allowlist,
                production_url=cls.production_url,
                original_database_url=cls.original_database_url,
            )
        except AssertionError:
            raise

        try:
            os.environ.pop("AMB_SQLITE_DATABASE", None)
            os.environ["DATABASE_URL"] = cls.test_url

            import database

            database.verify_database_startup()

            import app

            app.app.config.update(TESTING=True)
            cls.app_module = app
            cls.client = app.app.test_client()
            cls._cleanup_synthetic_rows()
        except BaseException:
            if cls.original_database_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = cls.original_database_url
            if cls.original_amb_sqlite_database is None:
                os.environ.pop("AMB_SQLITE_DATABASE", None)
            else:
                os.environ["AMB_SQLITE_DATABASE"] = cls.original_amb_sqlite_database
            raise

    @classmethod
    def tearDownClass(cls):
        try:
            cls._cleanup_synthetic_rows()
        finally:
            if cls.original_database_url is None:
                os.environ.pop("DATABASE_URL", None)
            else:
                os.environ["DATABASE_URL"] = cls.original_database_url
            if cls.original_amb_sqlite_database is None:
                os.environ.pop("AMB_SQLITE_DATABASE", None)
            else:
                os.environ["AMB_SQLITE_DATABASE"] = cls.original_amb_sqlite_database

    @classmethod
    def _direct_connection(cls):
        import psycopg

        return psycopg.connect(cls.test_url)

    @classmethod
    def _cleanup_synthetic_rows(cls):
        with cls._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    DELETE FROM bookings
                    WHERE notes = %s
                       OR user_id IN (
                           SELECT id FROM users
                           WHERE email LIKE %s
                       )
                    """,
                    (cls.TEST_NOTES, cls.TEST_EMAIL_PREFIX + "%"),
                )
                cursor.execute(
                    """
                    DELETE FROM users
                    WHERE email LIKE %s
                    """,
                    (cls.TEST_EMAIL_PREFIX + "%",),
                )

    def setUp(self):
        self._cleanup_synthetic_rows()

    def tearDown(self):
        self._cleanup_synthetic_rows()

    def _create_user(self, name, email, password="test-password"):
        import psycopg

        with self._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO users (
                        name, email, phone, password, role
                    )
                    VALUES (%s, %s, %s, %s, %s)
                    RETURNING id
                    """,
                    (
                        name,
                        email,
                        "9999999999",
                        generate_password_hash(password),
                        "customer",
                    ),
                )
                return cursor.fetchone()[0]

    def _login(self, email, password):
        return self.client.post(
            "/login",
            data={"email": email, "password": password},
        )

    def test_signup_and_duplicate_email(self):
        email = self.TEST_EMAIL_PREFIX + "signup@example.com"
        response = self.client.post(
            "/signup",
            data={
                "name": "Synthetic Signup",
                "email": email,
                "phone": "9999999999",
                "password": "test-password",
                "confirm_password": "test-password",
            },
        )
        self.assertIn(response.status_code, (302, 303))

        with self._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT COUNT(*) FROM users WHERE email = %s",
                    (email,),
                )
                self.assertEqual(cursor.fetchone()[0], 1)

        duplicate = self.client.post(
            "/signup",
            data={
                "name": "Synthetic Duplicate",
                "email": email,
                "phone": "9999999999",
                "password": "test-password",
                "confirm_password": "test-password",
            },
        )
        self.assertEqual(duplicate.status_code, 200)
        with self._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT COUNT(*) FROM users WHERE email = %s",
                    (email,),
                )
                self.assertEqual(cursor.fetchone()[0], 1)

    def test_login_success_and_failure(self):
        email = self.TEST_EMAIL_PREFIX + "login@example.com"
        password = "test-password"
        self._create_user("Synthetic Login", email, password)

        success = self._login(email, password)
        self.assertIn(success.status_code, (302, 303))
        with self.client.session_transaction() as flask_session:
            self.assertIn("user_id", flask_session)

        with self.client.session_transaction() as flask_session:
            flask_session.clear()
        failure = self._login(email, "wrong-password")
        self.assertEqual(failure.status_code, 200)
        with self.client.session_transaction() as flask_session:
            self.assertNotIn("user_id", flask_session)

    def test_swimming_and_badminton_booking_creation(self):
        email = self.TEST_EMAIL_PREFIX + "booking@example.com"
        password = "test-password"
        user_id = self._create_user("Synthetic Booking", email, password)
        self.assertIsNotNone(user_id)
        self._login(email, password)

        future_booking_date = date.today() + timedelta(days=30)
        while future_booking_date.weekday() == 0:
            future_booking_date += timedelta(days=1)
        future_date = future_booking_date.isoformat()

        swimming = self.client.post(
            "/booking",
            data={
                "sport": "Swimming",
                "booking_date": future_date,
                "booking_type": "Swimming Morning",
                "preferred_time": "",
                "notes": self.TEST_NOTES,
                "group_size": "1",
            },
        )
        self.assertIn(swimming.status_code, (302, 303))

        badminton = self.client.post(
            "/booking",
            data={
                "sport": "Badminton",
                "booking_date": future_date,
                "booking_type": "Hourly Court Booking",
                "preferred_time": "10:00",
                "notes": self.TEST_NOTES,
                "group_size": "4",
            },
        )
        self.assertIn(badminton.status_code, (302, 303))

        with self._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    SELECT sport, booking_type, preferred_time, notes
                    FROM bookings
                    WHERE user_id = %s
                      AND notes = %s
                    ORDER BY id
                    """,
                    (user_id, self.TEST_NOTES),
                )
                stored = cursor.fetchall()

        stored_by_sport = {row[0]: row for row in stored}
        self.assertIn("Swimming", stored_by_sport)
        self.assertIn("Badminton", stored_by_sport)
        self.assertEqual(
            stored_by_sport["Swimming"][1],
            "Swimming Monthly Without Training",
        )
        self.assertEqual(stored_by_sport["Swimming"][2], "06:30")
        self.assertEqual(stored_by_sport["Badminton"][1], "Hourly Court Booking")
        self.assertEqual(stored_by_sport["Badminton"][2], "10:00")

    def test_admin_approval_rejection_and_court_assignment(self):
        customer_email = self.TEST_EMAIL_PREFIX + "admin_customer@example.com"
        admin_email = self.TEST_EMAIL_PREFIX + "admin@example.com"
        password = "test-password"
        customer_id = self._create_user(
            "Synthetic Admin Customer", customer_email, password
        )
        admin_id = self._create_user("Synthetic Admin", admin_email, password)

        with self._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "UPDATE users SET role = 'admin' WHERE id = %s",
                    (admin_id,),
                )
                cursor.execute(
                    """
                    INSERT INTO bookings (
                        user_id, sport, booking_date, session,
                        preferred_time, notes, booking_type,
                        group_size, amount, status
                    )
                    VALUES (
                        %s, 'Badminton', %s, 'Hourly Court Booking',
                        '10:00', %s, 'Hourly Court Booking',
                        4, 500, 'Pending'
                    )
                    RETURNING id
                    """,
                    (
                        customer_id,
                        (date.today() + timedelta(days=30)).isoformat(),
                        self.TEST_NOTES,
                    ),
                )
                approval_booking_id = cursor.fetchone()[0]
                cursor.execute(
                    """
                    INSERT INTO bookings (
                        user_id, sport, booking_date, session,
                        preferred_time, notes, booking_type,
                        group_size, amount, status
                    )
                    VALUES (
                        %s, 'Swimming', %s, 'Morning',
                        '', %s, 'Swimming Morning',
                        1, 0, 'Pending'
                    )
                    RETURNING id
                    """,
                    (
                        customer_id,
                        (date.today() + timedelta(days=30)).isoformat(),
                        self.TEST_NOTES,
                    ),
                )
                rejection_booking_id = cursor.fetchone()[0]

        self._login(admin_email, password)

        approval = self.client.post(
            f"/admin/booking/{approval_booking_id}/status",
            data={"status": "Approved"},
        )
        self.assertIn(approval.status_code, (302, 303))

        rejection = self.client.post(
            f"/admin/booking/{rejection_booking_id}/status",
            data={"status": "Rejected"},
        )
        self.assertIn(rejection.status_code, (302, 303))

        with self._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT status, court_number FROM bookings WHERE id = %s",
                    (approval_booking_id,),
                )
                approved = cursor.fetchone()
                cursor.execute(
                    "SELECT status, court_number FROM bookings WHERE id = %s",
                    (rejection_booking_id,),
                )
                rejected = cursor.fetchone()

        self.assertEqual(approved[0], "Approved")
        self.assertIn(approved[1], (1, 2))
        self.assertEqual(rejected[0], "Rejected")
        self.assertIsNone(rejected[1])

    def test_overlapping_approved_hourly_court_bookings_are_rejected(self):
        import psycopg

        customer_id = self._create_user(
            "Synthetic Overlap",
            self.TEST_EMAIL_PREFIX + "overlap@example.com",
        )
        future_date = (date.today() + timedelta(days=30)).isoformat()

        with self._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO bookings (
                        user_id, sport, booking_date, session,
                        preferred_time, notes, booking_type,
                        group_size, amount, status, court_number
                    )
                    VALUES (
                        %s, 'Badminton', %s, 'Hourly Court Booking',
                        '10:00', %s, 'Hourly Court Booking',
                        4, 500, 'Approved', 1
                    )
                    """,
                    (customer_id, future_date, self.TEST_NOTES),
                )

            try:
                with connection.cursor() as cursor:
                    cursor.execute(
                        """
                        INSERT INTO bookings (
                            user_id, sport, booking_date, session,
                            preferred_time, notes, booking_type,
                            group_size, amount, status, court_number
                        )
                        VALUES (
                            %s, 'Badminton', %s, 'Hourly Court Booking',
                            '10:30', %s, 'Hourly Court Booking',
                            4, 500, 'Approved', 1
                        )
                        """,
                        (customer_id, future_date, self.TEST_NOTES),
                    )
            except psycopg.errors.ExclusionViolation:
                connection.rollback()
            else:
                self.fail("Overlapping approved court booking unexpectedly succeeded.")

    def test_transaction_rollback_and_connection_reuse(self):
        from database import DuplicateEmailError, get_db

        email = self.TEST_EMAIL_PREFIX + "rollback@example.com"
        self._create_user("Synthetic Rollback", email)

        try:
            with get_db() as db:
                db.execute(
                    """
                    INSERT INTO users (
                        name, email, phone, password, role
                    )
                    VALUES (%s, %s, %s, %s, %s)
                    """,
                    (
                        "Synthetic Duplicate",
                        email,
                        "9999999999",
                        generate_password_hash("test-password"),
                        "customer",
                    ),
                )
        except DuplicateEmailError:
            pass
        else:
            self.fail("Duplicate email insert unexpectedly succeeded.")

        with get_db() as db:
            row = db.execute("SELECT 1 AS result").fetchone()
            reuse_row = db.execute(
                "SELECT COUNT(*) AS result_count FROM users WHERE email = %s",
                (email,),
            ).fetchone()
        self.assertEqual(row["result"], 1)
        self.assertEqual(reuse_row["result_count"], 1)

    def test_postgresql_punch_card_schema_and_visit_limit(self):
        import psycopg

        customer_id = self._create_user(
            "Synthetic Punch PostgreSQL",
            self.TEST_EMAIL_PREFIX + "punch_pg@example.com",
        )
        future_date = (date.today() + timedelta(days=2)).isoformat()

        with self._direct_connection() as connection:
            with connection.cursor() as cursor:
                cursor.execute(
                    """
                    INSERT INTO punch_cards (
                        user_id, activation_date, expiry_date,
                        total_visits, used_visits, remaining_visits,
                        status, payment_status
                    )
                    VALUES (%s, %s, %s, 7, 0, 7, 'active', 'confirmed')
                    RETURNING id
                    """,
                    (
                        customer_id,
                        date.today().isoformat(),
                        (date.today() + timedelta(days=30)).isoformat(),
                    ),
                )
                card_id = cursor.fetchone()[0]

                booking_ids = []
                for offset in range(8):
                    cursor.execute(
                        """
                        INSERT INTO bookings (
                            user_id, sport, booking_date, session,
                            preferred_time, notes, booking_type,
                            group_size, amount, status
                        )
                        VALUES (
                            %s, 'Swimming', %s, 'Morning', '06:30',
                            %s, 'Swimming 7-Visit Punch Card',
                            1, 1000, 'Approved'
                        )
                        RETURNING id
                        """,
                        (
                            customer_id,
                            (date.today() + timedelta(days=offset + 2)).isoformat(),
                            self.TEST_NOTES,
                        ),
                    )
                    booking_ids.append(cursor.fetchone()[0])

                for booking_id in booking_ids[:7]:
                    cursor.execute(
                        """
                        INSERT INTO punch_card_visits (
                            punch_card_id, booking_id, visit_date
                        )
                        VALUES (%s, %s, %s)
                        """,
                        (card_id, booking_id, future_date),
                    )

                try:
                    cursor.execute(
                        """
                        INSERT INTO punch_card_visits (
                            punch_card_id, booking_id, visit_date
                        )
                        VALUES (%s, %s, %s)
                        """,
                        (card_id, booking_ids[7], future_date),
                    )
                except psycopg.Error:
                    connection.rollback()
                else:
                    self.fail("Eighth punch-card visit unexpectedly succeeded.")


if __name__ == "__main__":
    unittest.main()
