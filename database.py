import os
import re
import sqlite3
from contextlib import contextmanager
from pathlib import Path
from urllib.parse import unquote, urlsplit


PROJECT_ROOT = Path(__file__).resolve().parent
SQLITE_DATABASE = PROJECT_ROOT / "instance" / "amb_sports.db"
SUPPORTED_POSTGRES_SCHEMES = {"postgres", "postgresql"}

_INVALID_PERCENT_ESCAPE = re.compile(r"%(?![0-9A-Fa-f]{2})")
_DOLLAR_QUOTE = re.compile(r"\$(?:[A-Za-z_][A-Za-z0-9_]*)?\$")


class DatabaseConfigurationError(RuntimeError):
    pass


class DuplicateEmailError(Exception):
    pass


class CourtBookingConflictError(Exception):
    pass


def _validated_postgres_url(url):
    if url is None:
        raise DatabaseConfigurationError("DATABASE_URL is not set.")
    if not isinstance(url, str):
        raise DatabaseConfigurationError("DATABASE_URL must be a string.")
    if not url or not url.strip():
        raise DatabaseConfigurationError("DATABASE_URL is set but empty.")
    if url != url.strip() or any(ord(character) < 32 for character in url):
        raise DatabaseConfigurationError(
            "DATABASE_URL contains surrounding whitespace or control characters."
        )
    if _INVALID_PERCENT_ESCAPE.search(url):
        raise DatabaseConfigurationError(
            "DATABASE_URL contains invalid percent encoding."
        )

    try:
        parsed = urlsplit(url)
    except (TypeError, ValueError) as exc:
        raise DatabaseConfigurationError("DATABASE_URL is malformed.") from exc

    scheme = parsed.scheme.lower()
    if scheme not in SUPPORTED_POSTGRES_SCHEMES:
        raise DatabaseConfigurationError(
            "DATABASE_URL has unsupported scheme "
            f"{scheme or '<missing>'!r}; expected 'postgresql' or 'postgres'."
        )
    if not parsed.netloc:
        raise DatabaseConfigurationError(
            "DATABASE_URL must include a PostgreSQL host."
        )
    try:
        hostname = parsed.hostname
        port = parsed.port
    except ValueError as exc:
        raise DatabaseConfigurationError(
            "DATABASE_URL contains an invalid host or port."
        ) from exc
    if not hostname:
        raise DatabaseConfigurationError(
            "DATABASE_URL must include a PostgreSQL host."
        )
    if port is not None and not 1 <= port <= 65535:
        raise DatabaseConfigurationError(
            "DATABASE_URL contains an invalid PostgreSQL port."
        )
    if parsed.fragment:
        raise DatabaseConfigurationError(
            "DATABASE_URL must not contain a fragment."
        )

    encoded_database_path = parsed.path.lstrip("/")
    if not encoded_database_path or "/" in encoded_database_path:
        raise DatabaseConfigurationError(
            "DATABASE_URL must include a single PostgreSQL database name "
            "and must not contain an unescaped slash."
        )
    database = unquote(encoded_database_path)
    if not database or "/" in database:
        raise DatabaseConfigurationError(
            "DATABASE_URL must include a valid PostgreSQL database name."
        )
    return url


def database_backend():
    if "DATABASE_URL" not in os.environ:
        return "sqlite"
    _validated_postgres_url(os.environ["DATABASE_URL"])
    return "postgresql"


def postgres_url():
    if "DATABASE_URL" not in os.environ:
        raise DatabaseConfigurationError("DATABASE_URL is not set.")
    return _validated_postgres_url(os.environ["DATABASE_URL"])


def _convert_qmark_placeholders(sql):
    output = []
    index = 0
    length = len(sql)
    quote = None
    block_comment_depth = 0
    dollar_delimiter = None

    def dollar_delimiter_at(position):
        match = _DOLLAR_QUOTE.match(sql, position)
        return match.group(0) if match else None

    while index < length:
        if dollar_delimiter is not None:
            closing_index = sql.find(dollar_delimiter, index)
            if closing_index == -1:
                output.append(sql[index:])
                break
            output.append(sql[index:closing_index + len(dollar_delimiter)])
            index = closing_index + len(dollar_delimiter)
            dollar_delimiter = None
            continue

        if block_comment_depth:
            if sql.startswith("/*", index):
                block_comment_depth += 1
                output.append("/*")
                index += 2
                continue
            if sql.startswith("*/", index):
                block_comment_depth -= 1
                output.append("*/")
                index += 2
                continue
            output.append(sql[index])
            index += 1
            continue

        if quote is not None:
            output.append(sql[index])
            if sql[index] == quote:
                if index + 1 < length and sql[index + 1] == quote:
                    output.append(sql[index + 1])
                    index += 2
                    continue
                quote = None
            elif sql[index] == "\\" and index + 1 < length:
                output.append(sql[index + 1])
                index += 2
                continue
            index += 1
            continue

        if sql.startswith("--", index):
            line_end = sql.find("\n", index)
            if line_end == -1:
                output.append(sql[index:])
                break
            output.append(sql[index:line_end])
            index = line_end
            continue

        if sql.startswith("/*", index):
            block_comment_depth = 1
            output.append("/*")
            index += 2
            continue

        if sql[index] in ("'", '"'):
            quote = sql[index]
            output.append(sql[index])
            index += 1
            continue

        delimiter = dollar_delimiter_at(index)
        if delimiter is not None:
            dollar_delimiter = delimiter
            output.append(delimiter)
            index += len(delimiter)
            continue

        if sql[index] == "?":
            output.append("%s")
        else:
            output.append(sql[index])
        index += 1

    return "".join(output)


class SQLiteCursor:
    def __init__(self, cursor):
        self._cursor = cursor

    def fetchone(self):
        row = self._cursor.fetchone()
        return dict(row) if row is not None else None

    def fetchall(self):
        return [dict(row) for row in self._cursor.fetchall()]


class SQLiteConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, sql, parameters=None):
        try:
            if parameters is None:
                cursor = self._connection.execute(sql)
            else:
                cursor = self._connection.execute(sql, parameters)
        except sqlite3.IntegrityError as exc:
            message = str(exc).lower()
            if "users.email" in message:
                raise DuplicateEmailError() from exc
            raise
        return SQLiteCursor(cursor)

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()


class PostgreSQLConnection:
    def __init__(self, connection):
        self._connection = connection

    def execute(self, sql, parameters=None):
        postgres_sql = _convert_qmark_placeholders(sql)
        try:
            if parameters is None:
                return self._connection.execute(postgres_sql)
            return self._connection.execute(postgres_sql, parameters)
        except Exception as exc:
            try:
                import psycopg
            except ImportError:
                raise

            if isinstance(exc, psycopg.errors.UniqueViolation):
                constraint_name = getattr(exc.diag, "constraint_name", None)
                if constraint_name == "users_email_key":
                    try:
                        self._connection.rollback()
                    except Exception as rollback_exc:
                        raise RuntimeError(
                            "PostgreSQL transaction rollback failed after "
                            "a users.email unique-constraint violation."
                        ) from rollback_exc
                    raise DuplicateEmailError() from exc
            if isinstance(exc, psycopg.errors.ExclusionViolation):
                constraint_name = getattr(exc.diag, "constraint_name", None)
                if constraint_name == "no_overlapping_approved_hourly_court_bookings":
                    try:
                        self._connection.rollback()
                    except Exception as rollback_exc:
                        raise RuntimeError(
                            "PostgreSQL transaction rollback failed after "
                            "a court-overlap exclusion violation."
                        ) from rollback_exc
                    raise CourtBookingConflictError() from exc
            raise

    def commit(self):
        self._connection.commit()

    def rollback(self):
        self._connection.rollback()

    def close(self):
        self._connection.close()


def _open_sqlite():
    sqlite_path = os.environ.get("AMB_SQLITE_DATABASE")
    path = Path(sqlite_path).expanduser() if sqlite_path else SQLITE_DATABASE
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(str(path), timeout=5.0)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA foreign_keys = ON")
    connection.execute("PRAGMA busy_timeout = 5000")
    return SQLiteConnection(connection)


def _open_postgresql():
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError(
            "Psycopg 3 is required when DATABASE_URL selects PostgreSQL."
        ) from exc

    try:
        connection = psycopg.connect(
            postgres_url(),
            row_factory=dict_row,
            autocommit=False,
        )
    except psycopg.Error as exc:
        raise RuntimeError(
            "Unable to open the PostgreSQL connection configured by DATABASE_URL."
        ) from exc
    return PostgreSQLConnection(connection)


def _open_database():
    backend = database_backend()
    if backend == "sqlite":
        return "sqlite", _open_sqlite()
    return "postgresql", _open_postgresql()


def _safe_rollback(connection):
    try:
        connection.rollback()
    except Exception:
        pass


def _safe_close(connection):
    try:
        connection.close()
    except Exception:
        pass


@contextmanager
def get_db():
    _backend, connection = _open_database()
    try:
        yield connection
    except BaseException:
        _safe_rollback(connection)
        raise
    else:
        try:
            connection.commit()
        except BaseException:
            _safe_rollback(connection)
            raise
    finally:
        _safe_close(connection)


def add_sqlite_column_if_missing(db, table, column, definition):
    columns = [
        row["name"]
        for row in db.execute(f"PRAGMA table_info({table})").fetchall()
    ]
    if column not in columns:
        db.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")


def init_sqlite_db():
    if database_backend() != "sqlite":
        raise RuntimeError(
            "init_sqlite_db() cannot initialize PostgreSQL. "
            "Apply the PostgreSQL schema migration separately."
        )

    with get_db() as db:
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS users (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL,
                email TEXT NOT NULL UNIQUE,
                phone TEXT NOT NULL,
                password TEXT NOT NULL,
                created_at TEXT DEFAULT CURRENT_TIMESTAMP
            )
            """
        )
        db.execute(
            """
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
            """
        )
        add_sqlite_column_if_missing(
            db, "users", "role", "TEXT DEFAULT 'customer'"
        )
        add_sqlite_column_if_missing(
            db, "bookings", "booking_type", "TEXT DEFAULT ''"
        )
        add_sqlite_column_if_missing(
            db, "bookings", "group_size", "INTEGER DEFAULT 1"
        )
        add_sqlite_column_if_missing(
            db, "bookings", "amount", "INTEGER DEFAULT 0"
        )
        add_sqlite_column_if_missing(
            db, "bookings", "court_number", "INTEGER"
        )

        db.execute(
            """
            CREATE TABLE IF NOT EXISTS punch_cards (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                user_id INTEGER NOT NULL,
                booking_id INTEGER,
                activation_date TEXT,
                expiry_date TEXT,
                total_visits INTEGER NOT NULL DEFAULT 7,
                used_visits INTEGER NOT NULL DEFAULT 0,
                remaining_visits INTEGER NOT NULL DEFAULT 7,
                status TEXT NOT NULL DEFAULT 'pending',
                payment_status TEXT NOT NULL DEFAULT 'pending',
                created_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (user_id) REFERENCES users(id),
                FOREIGN KEY (booking_id) REFERENCES bookings(id)
            )
            """
        )
        db.execute(
            """
            CREATE TABLE IF NOT EXISTS punch_card_visits (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                punch_card_id INTEGER NOT NULL,
                booking_id INTEGER NOT NULL UNIQUE,
                visit_date TEXT NOT NULL,
                recorded_at TEXT DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (punch_card_id) REFERENCES punch_cards(id),
                FOREIGN KEY (booking_id) REFERENCES bookings(id),
                UNIQUE (punch_card_id, booking_id)
            )
            """
        )


def verify_sqlite_schema_read_only():
    backend = database_backend()
    if backend != "sqlite":
        return

    sqlite_path = os.environ.get("AMB_SQLITE_DATABASE")
    path = Path(sqlite_path).expanduser() if sqlite_path else SQLITE_DATABASE
    if not path.is_file():
        raise RuntimeError(
            f"SQLite database does not exist at {path}. "
            "Run 'python app.py init-db' in SQLite mode."
        )

    try:
        connection = sqlite3.connect(
            path.resolve().as_uri() + "?mode=ro",
            uri=True,
        )
    except sqlite3.Error as exc:
        raise RuntimeError(
            f"Unable to open SQLite database read-only at {path}."
        ) from exc
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
            )
        }
        if not {"users", "bookings", "punch_cards", "punch_card_visits"}.issubset(tables):
            raise RuntimeError(
                "SQLite schema is not initialized (including punch-card tables). "
                "Run 'python app.py init-db'."
            )

        required = {
            "users": {
                "id", "name", "email", "phone", "password", "created_at", "role"
            },
            "bookings": {
                "id", "user_id", "sport", "booking_date", "session",
                "preferred_time", "notes", "status", "created_at",
                "booking_type", "group_size", "amount", "court_number",
            },
            "punch_cards": {
                "id", "user_id", "booking_id", "activation_date", "expiry_date",
                "total_visits", "used_visits", "remaining_visits", "status",
                "payment_status", "created_at",
            },
            "punch_card_visits": {
                "id", "punch_card_id", "booking_id", "visit_date", "recorded_at",
            },
        }
        for table, columns in required.items():
            actual = {
                row[1]
                for row in connection.execute(f'PRAGMA table_info("{table}")')
            }
            missing = columns - actual
            if missing:
                raise RuntimeError(
                    f"SQLite table {table} is missing columns: "
                    f"{', '.join(sorted(missing))}. "
                    "Run 'python app.py init-db'."
                )
    finally:
        connection.close()


def verify_postgresql_schema_read_only():
    if database_backend() != "postgresql":
        return

    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as exc:
        raise RuntimeError("Psycopg 3 is required for PostgreSQL.") from exc

    with psycopg.connect(postgres_url(), row_factory=dict_row) as connection:
        verify_postgresql_schema_objects(connection)


def _postgresql_rows(connection, sql, parameters=None):
    cursor = connection.execute(sql) if parameters is None else connection.execute(sql, parameters)
    if hasattr(cursor, "fetchall"):
        return cursor.fetchall()
    return list(cursor)


def verify_postgresql_schema_objects(connection):
    required = {
        "users": {
            "id", "name", "email", "phone", "password", "created_at", "role"
        },
        "bookings": {
            "id", "user_id", "sport", "booking_date", "session",
            "preferred_time", "notes", "status", "created_at",
            "booking_type", "group_size", "amount", "court_number",
            "court_slot",
        },
        "punch_cards": {
            "id", "user_id", "booking_id", "activation_date", "expiry_date",
            "total_visits", "used_visits", "remaining_visits", "status",
            "payment_status", "created_at",
        },
        "punch_card_visits": {
            "id", "punch_card_id", "booking_id", "visit_date", "recorded_at",
        },
    }
    for table, columns in required.items():
        rows = _postgresql_rows(
            connection,
            """
            SELECT column_name
            FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = %s
            """,
            (table,),
        )
        actual = {
            row["column_name"] if isinstance(row, dict) else row[0]
            for row in rows
        }
        missing = columns - actual
        if missing:
            raise RuntimeError(
                f"PostgreSQL table {table} is missing columns: "
                f"{', '.join(sorted(missing))}. "
                "Apply migrations/neon_postgres.sql."
            )

    constraint_rows = _postgresql_rows(
        connection,
        """
        SELECT conname, convalidated
        FROM pg_constraint
        WHERE conrelid = 'public.bookings'::regclass
          AND contype = 'x'
          AND conname = %s
        """,
        ("no_overlapping_approved_hourly_court_bookings",),
    )
    if not constraint_rows:
        raise RuntimeError(
            "PostgreSQL court-overlap exclusion constraint "
            "'no_overlapping_approved_hourly_court_bookings' is missing."
        )
    if not any(
        (row["convalidated"] if isinstance(row, dict) else row[1])
        for row in constraint_rows
    ):
        raise RuntimeError(
            "PostgreSQL court-overlap exclusion constraint "
            "'no_overlapping_approved_hourly_court_bookings' is not enabled."
        )

    trigger_rows = _postgresql_rows(
        connection,
        """
        SELECT tg.tgname, tg.tgenabled
        FROM pg_trigger tg
        JOIN pg_class c ON c.oid = tg.tgrelid
        JOIN pg_namespace n ON n.oid = c.relnamespace
        WHERE n.nspname = 'public'
          AND c.relname = 'bookings'
          AND tg.tgname = %s
          AND NOT tg.tgisinternal
        """,
        ("bookings_set_court_slot",),
    )
    if not trigger_rows:
        raise RuntimeError(
            "PostgreSQL trigger 'bookings_set_court_slot' is missing."
        )
    if not any(
        (row["tgenabled"] if isinstance(row, dict) else row[1]) != "D"
        for row in trigger_rows
    ):
        raise RuntimeError(
            "PostgreSQL trigger 'bookings_set_court_slot' is disabled."
        )

    function_rows = _postgresql_rows(
        connection,
        """
        SELECT p.proname
        FROM pg_proc p
        JOIN pg_namespace n ON n.oid = p.pronamespace
        WHERE n.nspname = 'public'
          AND p.proname = %s
        """,
        ("set_booking_court_slot",),
    )
    if not function_rows:
        raise RuntimeError(
            "PostgreSQL trigger function 'set_booking_court_slot' is missing."
        )

    extension_rows = _postgresql_rows(
        connection,
        "SELECT extname FROM pg_extension WHERE extname = %s",
        ("btree_gist",),
    )
    if not extension_rows:
        raise RuntimeError(
            "PostgreSQL extension 'btree_gist' is not installed."
        )


def verify_database_startup():
    if database_backend() == "sqlite":
        verify_sqlite_schema_read_only()
    else:
        verify_postgresql_schema_read_only()
