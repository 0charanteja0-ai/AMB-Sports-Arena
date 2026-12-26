-- One-time/controlled PostgreSQL migration.
-- This migration is not run automatically. Review and back up Neon/PostgreSQL
-- data before applying it. Existing overlapping approved bookings will cause
-- constraint creation to fail; resolve those rows manually first.

CREATE EXTENSION IF NOT EXISTS btree_gist;

CREATE TABLE IF NOT EXISTS users (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name TEXT NOT NULL,
    email TEXT NOT NULL,
    phone TEXT NOT NULL,
    password TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    role TEXT NOT NULL DEFAULT 'customer'
);

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'users_email_key'
          AND conrelid = 'public.users'::regclass
    ) THEN
        EXECUTE 'ALTER TABLE public.users ADD CONSTRAINT users_email_key UNIQUE (email)';
    END IF;
END;
$migration$;

CREATE TABLE IF NOT EXISTS bookings (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    sport TEXT NOT NULL,
    booking_date TEXT NOT NULL,
    session TEXT NOT NULL,
    preferred_time TEXT,
    notes TEXT,
    status TEXT NOT NULL DEFAULT 'Pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    booking_type TEXT NOT NULL DEFAULT '',
    group_size INTEGER NOT NULL DEFAULT 1,
    amount INTEGER NOT NULL DEFAULT 0,
    court_number INTEGER,
    court_slot TSRANGE
);

ALTER TABLE public.bookings
    ADD COLUMN IF NOT EXISTS court_slot TSRANGE;

CREATE OR REPLACE FUNCTION set_booking_court_slot()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    booking_day DATE;
    booking_start TIME;
    start_timestamp TIMESTAMP;
BEGIN
    IF NEW.sport = 'Badminton'
       AND NEW.booking_type = 'Hourly Court Booking'
       AND NEW.status = 'Approved'
       AND NEW.court_number IS NOT NULL
    THEN
        IF NEW.booking_date IS NULL
           OR NEW.booking_date !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
        THEN
            RAISE EXCEPTION USING
                ERRCODE = '22023',
                MESSAGE = 'Invalid booking_date for hourly badminton court booking';
        END IF;

        IF NEW.preferred_time IS NULL
           OR NEW.preferred_time !~ '^([01][0-9]|2[0-3]):[0-5][0-9]$'
        THEN
            RAISE EXCEPTION USING
                ERRCODE = '22023',
                MESSAGE = 'Invalid preferred_time for hourly badminton court booking';
        END IF;

        BEGIN
            booking_day := NEW.booking_date::date;
            booking_start := NEW.preferred_time::time;
        EXCEPTION WHEN others THEN
            RAISE EXCEPTION USING
                ERRCODE = '22023',
                MESSAGE = 'Invalid booking_date or preferred_time for hourly badminton court booking';
        END;

        start_timestamp := booking_day + booking_start;
        NEW.court_slot := tsrange(
            start_timestamp,
            start_timestamp + interval '1 hour',
            '[)'
        );
    ELSE
        NEW.court_slot := NULL;
    END IF;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS bookings_set_court_slot ON bookings;
CREATE TRIGGER bookings_set_court_slot
BEFORE INSERT OR UPDATE ON bookings
FOR EACH ROW
EXECUTE FUNCTION set_booking_court_slot();

UPDATE public.bookings
SET court_slot = court_slot;

DO $$
DECLARE
    overlap_count INTEGER;
BEGIN
    SELECT COUNT(*)
    INTO overlap_count
    FROM (
        SELECT a.id
        FROM public.bookings AS a
        JOIN public.bookings AS b
          ON a.id < b.id
         AND a.court_number = b.court_number
         AND a.court_slot && b.court_slot
        WHERE a.status = 'Approved'
          AND b.status = 'Approved'
          AND a.sport = 'Badminton'
          AND b.sport = 'Badminton'
          AND a.booking_type = 'Hourly Court Booking'
          AND b.booking_type = 'Hourly Court Booking'
          AND a.court_number IS NOT NULL
          AND b.court_number IS NOT NULL
          AND a.court_slot IS NOT NULL
          AND b.court_slot IS NOT NULL
    ) AS overlap_pairs;

    IF overlap_count > 0 THEN
        RAISE EXCEPTION
            'Cannot add court overlap constraint: % overlapping approved hourly badminton booking pairs exist',
            overlap_count;
    END IF;
END;
$$;

DO $migration$
BEGIN
    IF NOT EXISTS (
        SELECT 1
        FROM pg_constraint
        WHERE conname = 'no_overlapping_approved_hourly_court_bookings'
          AND conrelid = 'public.bookings'::regclass
    ) THEN
        EXECUTE $sql$
            ALTER TABLE public.bookings
            ADD CONSTRAINT no_overlapping_approved_hourly_court_bookings
            EXCLUDE USING gist (
                court_number WITH =,
                court_slot WITH &&
            )
            WHERE (
                status = 'Approved'
                AND sport = 'Badminton'
                AND booking_type = 'Hourly Court Booking'
                AND court_number IS NOT NULL
                AND court_slot IS NOT NULL
            )
        $sql$;
    END IF;
END;
$migration$;

CREATE TABLE IF NOT EXISTS punch_cards (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    booking_id BIGINT REFERENCES bookings(id),
    activation_date DATE,
    expiry_date DATE,
    total_visits INTEGER NOT NULL DEFAULT 7,
    used_visits INTEGER NOT NULL DEFAULT 0,
    remaining_visits INTEGER NOT NULL DEFAULT 7,
    status TEXT NOT NULL DEFAULT 'pending',
    payment_status TEXT NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT punch_cards_visit_counts CHECK (
        used_visits >= 0 AND remaining_visits >= 0
        AND used_visits + remaining_visits = total_visits
    )
);

CREATE TABLE IF NOT EXISTS punch_card_visits (
    id BIGINT GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    punch_card_id BIGINT NOT NULL REFERENCES punch_cards(id),
    booking_id BIGINT NOT NULL REFERENCES bookings(id),
    visit_date TEXT NOT NULL,
    recorded_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE (booking_id),
    UNIQUE (punch_card_id, booking_id)
);

CREATE OR REPLACE FUNCTION record_punch_card_visit()
RETURNS TRIGGER
LANGUAGE plpgsql
AS $$
DECLARE
    card_status TEXT;
    card_expiry DATE;
    card_remaining INTEGER;
BEGIN
    SELECT status, expiry_date, remaining_visits
    INTO card_status, card_expiry, card_remaining
    FROM punch_cards
    WHERE id = NEW.punch_card_id
    FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'Punch card not found';
    END IF;
    IF card_status <> 'active' THEN
        RAISE EXCEPTION 'Punch card is not active';
    END IF;
    IF card_expiry IS NULL OR card_expiry < CURRENT_DATE THEN
        RAISE EXCEPTION 'Punch card has expired';
    END IF;
    IF card_remaining <= 0 THEN
        RAISE EXCEPTION 'Punch card has no remaining visits';
    END IF;

    UPDATE punch_cards
    SET used_visits = used_visits + 1,
        remaining_visits = remaining_visits - 1,
        status = CASE WHEN remaining_visits - 1 = 0 THEN 'used' ELSE status END
    WHERE id = NEW.punch_card_id;

    RETURN NEW;
END;
$$;

DROP TRIGGER IF EXISTS punch_card_visit_recorded ON punch_card_visits;
CREATE TRIGGER punch_card_visit_recorded
BEFORE INSERT ON punch_card_visits
FOR EACH ROW
EXECUTE FUNCTION record_punch_card_visit();
