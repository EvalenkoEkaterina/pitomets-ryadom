CREATE_PET_TABLES = """
CREATE TABLE IF NOT EXISTS fur_users (
    id SERIAL PRIMARY KEY,
    email VARCHAR(100) NOT NULL UNIQUE,
    password_hash TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS lost_pets (
    id SERIAL PRIMARY KEY,
    name VARCHAR(100),
    species VARCHAR(50) NOT NULL,
    street VARCHAR(100) NOT NULL,
    report_type VARCHAR(20) DEFAULT 'lost',
    photo_url VARCHAR(255),
    comment TEXT NOT NULL,
    contact_email VARCHAR(100),
    status VARCHAR(20) DEFAULT 'active',
    found_at TIMESTAMPTZ
);

ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES fur_users(id);
ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS breed VARCHAR(100);
ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS contact_phone VARCHAR(100);
ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS latitude DOUBLE PRECISION;
ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS longitude DOUBLE PRECISION;
ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS moderation_status TEXT;
ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS moderation_reason TEXT;
ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ;
ALTER TABLE lost_pets ALTER COLUMN contact_email DROP NOT NULL;

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_schema = current_schema()
          AND table_name = 'lost_pets'
          AND column_name = 'comment'
          AND character_maximum_length < 2000
    ) THEN
        ALTER TABLE lost_pets ALTER COLUMN comment TYPE TEXT;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS pet_reports (
    id SERIAL PRIMARY KEY,
    pet_id INTEGER NOT NULL REFERENCES lost_pets(id) ON DELETE CASCADE,
    reason VARCHAR(50) NOT NULL,
    reporter_ip TEXT NOT NULL
);
"""

IMPORT_PENDING_PUSH_CAMPAIGNS = """
DO $$
BEGIN
    IF to_regclass('push_announcement_jobs') IS NOT NULL THEN
        INSERT INTO push_campaigns (pet_id, latitude, longitude, published_at)
        SELECT p.id, p.latitude, p.longitude, COALESCE(p.published_at, j.published_at)
        FROM push_announcement_jobs j
        JOIN lost_pets p ON p.id = j.pet_id
        WHERE j.status IN ('pending', 'processing', 'paused')
          AND p.status = 'active'
          AND p.latitude BETWEEN -90 AND 90
          AND p.longitude BETWEEN -180 AND 180
        ON CONFLICT (pet_id) DO NOTHING;
    END IF;
END $$;
"""
