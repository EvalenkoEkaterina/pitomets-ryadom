CREATE_PUSH_SUBSCRIPTIONS_TABLE = """
CREATE TABLE IF NOT EXISTS push_subscriptions (
    id BIGSERIAL PRIMARY KEY,
    endpoint TEXT NOT NULL UNIQUE,
    p256dh TEXT NOT NULL,
    auth TEXT NOT NULL,
    expiration_time TIMESTAMPTZ,
    user_agent TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
ALTER TABLE push_subscriptions ADD COLUMN IF NOT EXISTS latitude DOUBLE PRECISION;
ALTER TABLE push_subscriptions ADD COLUMN IF NOT EXISTS longitude DOUBLE PRECISION;

CREATE TABLE IF NOT EXISTS push_deliveries (
    pet_id BIGINT NOT NULL,
    endpoint TEXT NOT NULL REFERENCES push_subscriptions(endpoint) ON DELETE CASCADE,
    stage INTEGER NOT NULL DEFAULT 1,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    PRIMARY KEY (pet_id, endpoint, stage)
);

-- Один получатель получает объявление только один раз, независимо от этапа.
-- Отдельная таблица сохраняет старую историю этапов без удаления записей.
CREATE TABLE IF NOT EXISTS push_recipients (
    pet_id BIGINT NOT NULL,
    endpoint TEXT NOT NULL REFERENCES push_subscriptions(endpoint) ON DELETE CASCADE,
    PRIMARY KEY (pet_id, endpoint)
);
INSERT INTO push_recipients (pet_id, endpoint)
SELECT DISTINCT pet_id, endpoint FROM push_deliveries
ON CONFLICT DO NOTHING;

CREATE TABLE IF NOT EXISTS expo_push_tokens (
    id BIGSERIAL PRIMARY KEY,
    token TEXT NOT NULL UNIQUE,
    latitude DOUBLE PRECISION,
    longitude DOUBLE PRECISION,
    user_agent TEXT,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
-- Привязка токена к аккаунту (для адресных уведомлений о совпадениях).
ALTER TABLE expo_push_tokens ADD COLUMN IF NOT EXISTS user_id BIGINT;

CREATE TABLE IF NOT EXISTS push_campaigns (
    pet_id INTEGER PRIMARY KEY REFERENCES lost_pets(id) ON DELETE CASCADE,
    latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    published_at TIMESTAMPTZ NOT NULL,
    last_stage INTEGER NOT NULL DEFAULT 0,
    stopped BOOLEAN NOT NULL DEFAULT FALSE
);
-- Поле из PR #12. Без результата модерации рассылка запрещена.
-- Существующие объявления не одобряем автоматически.
ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS moderation_status TEXT;

-- Радар по нескольким точкам: одна подписка браузера следит за всеми частыми местами.
CREATE TABLE IF NOT EXISTS push_subscription_locations (
    id BIGSERIAL PRIMARY KEY,
    endpoint TEXT NOT NULL REFERENCES push_subscriptions(endpoint) ON DELETE CASCADE,
    latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (endpoint, latitude, longitude)
);

-- Мульти-точки радара для мобильных устройств (Expo): до 6 точек на токен.
CREATE TABLE IF NOT EXISTS expo_token_locations (
    id BIGSERIAL PRIMARY KEY,
    token TEXT NOT NULL REFERENCES expo_push_tokens(token) ON DELETE CASCADE,
    latitude DOUBLE PRECISION NOT NULL CHECK (latitude BETWEEN -90 AND 90),
    longitude DOUBLE PRECISION NOT NULL CHECK (longitude BETWEEN -180 AND 180),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (token, latitude, longitude)
);
"""

