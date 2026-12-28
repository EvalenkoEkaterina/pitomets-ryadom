from datetime import datetime

import database


async def save_subscription(
    endpoint: str,
    p256dh: str,
    auth: str,
    expiration_time: datetime | None,
    user_agent: str | None,
    latitude: float | None = None,
    longitude: float | None = None,
) -> None:
    query = """
        INSERT INTO push_subscriptions (
            endpoint, p256dh, auth, expiration_time, user_agent, latitude, longitude
        )
        VALUES ($1, $2, $3, $4, $5, $6, $7)
        ON CONFLICT (endpoint) DO UPDATE SET
            p256dh = EXCLUDED.p256dh,
            auth = EXCLUDED.auth,
            expiration_time = EXCLUDED.expiration_time,
            user_agent = EXCLUDED.user_agent,
            latitude = COALESCE(EXCLUDED.latitude, push_subscriptions.latitude),
            longitude = COALESCE(EXCLUDED.longitude, push_subscriptions.longitude),
            is_active = TRUE,
            updated_at = NOW();
    """
    async with database.pool.acquire() as connection:
        await connection.execute(
            query, endpoint, p256dh, auth, expiration_time, user_agent, latitude, longitude
        )


async def delete_subscription_locations(endpoint: str) -> int:
    async with database.pool.acquire() as connection:
        result = await connection.execute(
            "DELETE FROM push_subscription_locations WHERE endpoint=$1", endpoint
        )
    return int(result.split()[-1]) if result != "DELETE 0" else 0


async def save_subscription_locations(endpoint: str, locations: list[tuple[float, float]]) -> None:
    async with database.pool.acquire() as connection:
        async with connection.transaction():
            await connection.execute(
                "DELETE FROM push_subscription_locations WHERE endpoint=$1", endpoint
            )
            if locations:
                await connection.executemany(
                    """INSERT INTO push_subscription_locations (endpoint, latitude, longitude)
                       VALUES ($1, $2, $3) ON CONFLICT DO NOTHING""",
                    [(endpoint, latitude, longitude) for latitude, longitude in locations],
                )


async def get_active_subscription_locations() -> list[dict]:
    query = """
        SELECT l.endpoint, l.latitude, l.longitude
        FROM push_subscription_locations l
        JOIN push_subscriptions s ON s.endpoint = l.endpoint
        WHERE s.is_active = TRUE;
    """
    async with database.pool.acquire() as connection:
        rows = await connection.fetch(query)
    return [dict(row) for row in rows]


async def unsubscribe(endpoint: str) -> bool:
    async with database.pool.acquire() as connection:
        async with connection.transaction():
            result = await connection.execute(
                """
                UPDATE push_subscriptions
                SET is_active = FALSE, updated_at = NOW()
                WHERE endpoint = $1 AND is_active = TRUE;
                """,
                endpoint,
            )
            await connection.execute(
                "DELETE FROM push_subscription_locations WHERE endpoint=$1", endpoint
            )
    return result != "UPDATE 0"


async def get_active_subscriptions() -> list[dict]:
    query = """
        SELECT endpoint, p256dh, auth, latitude, longitude
        FROM push_subscriptions
        WHERE is_active = TRUE
        ORDER BY id;
    """
    async with database.pool.acquire() as connection:
        rows = await connection.fetch(query)
    return [dict(row) for row in rows]


async def get_active_expo_tokens() -> list[dict]:
    query = """
        SELECT token, latitude, longitude
        FROM expo_push_tokens
        WHERE is_active = TRUE
        ORDER BY id;
    """
    async with database.pool.acquire() as connection:
        rows = await connection.fetch(query)
    return [dict(row) for row in rows]


async def save_expo_token(
    token: str,
    latitude: float | None = None,
    longitude: float | None = None,
    user_agent: str | None = None,
    user_id: int | None = None,
) -> None:
    query = """
        INSERT INTO expo_push_tokens (token, latitude, longitude, user_agent, user_id)
        VALUES ($1, $2, $3, $4, $5)
        ON CONFLICT (token) DO UPDATE SET
            latitude = COALESCE(EXCLUDED.latitude, expo_push_tokens.latitude),
            longitude = COALESCE(EXCLUDED.longitude, expo_push_tokens.longitude),
            user_agent = COALESCE(EXCLUDED.user_agent, expo_push_tokens.user_agent),
            user_id = COALESCE(EXCLUDED.user_id, expo_push_tokens.user_id),
            is_active = TRUE,
            updated_at = NOW();
    """
    async with database.pool.acquire() as connection:
        await connection.execute(query, token, latitude, longitude, user_agent, user_id)


async def unsubscribe_expo_token(token: str) -> bool:
    async with database.pool.acquire() as connection:
        async with connection.transaction():
            result = await connection.execute(
                """
                UPDATE expo_push_tokens
                SET is_active = FALSE, updated_at = NOW()
                WHERE token = $1 AND is_active = TRUE;
                """,
                token,
            )
            await connection.execute(
                "DELETE FROM expo_token_locations WHERE token=$1", token
            )
    return result != "UPDATE 0"


async def save_expo_token_locations(token: str, locations: list[tuple[float, float]]) -> None:
    async with database.pool.acquire() as connection:
        async with connection.transaction():
            await connection.execute(
                "DELETE FROM expo_token_locations WHERE token=$1", token
            )
            if locations:
                await connection.executemany(
                    """INSERT INTO expo_token_locations (token, latitude, longitude)
                       VALUES ($1, $2, $3) ON CONFLICT DO NOTHING""",
                    [(token, latitude, longitude) for latitude, longitude in locations],
                )


async def delete_expo_token_locations(token: str) -> int:
    async with database.pool.acquire() as connection:
        result = await connection.execute(
            "DELETE FROM expo_token_locations WHERE token=$1", token
        )
    return int(result.split()[-1]) if result != "DELETE 0" else 0


async def get_active_expo_token_locations() -> list[dict]:
    query = """
        SELECT l.token, l.latitude, l.longitude
        FROM expo_token_locations l
        JOIN expo_push_tokens t ON t.token = l.token
        WHERE t.is_active = TRUE;
    """
    async with database.pool.acquire() as connection:
        rows = await connection.fetch(query)
    return [dict(row) for row in rows]


async def subscription_state(endpoint: str) -> dict:
    async with database.pool.acquire() as connection:
        row = await connection.fetchrow(
            "SELECT is_active, latitude, longitude FROM push_subscriptions WHERE endpoint=$1",
            endpoint,
        )
    return dict(row) if row else {"is_active": False, "latitude": None, "longitude": None}


async def expo_token_state(token: str) -> dict:
    async with database.pool.acquire() as connection:
        row = await connection.fetchrow(
            "SELECT is_active, latitude, longitude FROM expo_push_tokens WHERE token=$1",
            token,
        )
    return dict(row) if row else {"is_active": False, "latitude": None, "longitude": None}


async def update_location(endpoint: str, latitude: float, longitude: float) -> bool:
    async with database.pool.acquire() as connection:
        result = await connection.execute(
            """UPDATE push_subscriptions SET latitude=$2, longitude=$3, updated_at=NOW()
               WHERE endpoint=$1 AND is_active=TRUE""", endpoint, latitude, longitude
        )
    return result != "UPDATE 0"


async def reserve_delivery(pet_id: int, endpoint: str, stage: int) -> bool:
    async with database.pool.acquire() as connection:
        async with connection.transaction():
            result = await connection.fetchval(
                """INSERT INTO push_deliveries (pet_id, endpoint, stage)
                   VALUES ($1,$2,$3) ON CONFLICT DO NOTHING RETURNING pet_id""",
                pet_id, endpoint, stage,
            )
            if result is None:
                return False
            await connection.execute(
                """INSERT INTO push_recipients (pet_id, endpoint)
                   VALUES ($1, $2) ON CONFLICT DO NOTHING""",
                pet_id, endpoint,
            )
    return True


async def finish_delivery(pet_id: int, endpoint: str, stage: int, status: str):
    async with database.pool.acquire() as connection:
        await connection.execute(
            "UPDATE push_deliveries SET status=$4 WHERE pet_id=$1 AND endpoint=$2 AND stage=$3",
            pet_id, endpoint, stage, status,
        )


async def pet_can_notify(pet_id: int) -> bool:
    async with database.pool.acquire() as connection:
        return await connection.fetchval(
            """SELECT EXISTS(SELECT 1 FROM lost_pets
               WHERE id=$1 AND status='active' AND moderation_status='approved')""", pet_id
        )


async def get_pet_push_info(pet_id: int) -> dict | None:
    async with database.pool.acquire() as connection:
        row = await connection.fetchrow(
            """SELECT id, name, species, breed, street, photo_url
               FROM lost_pets WHERE id=$1""",
            pet_id,
        )
    return dict(row) if row else None


async def add_campaign(pet_id, latitude, longitude, published_at, connection=None):
    if connection is None:
        async with database.pool.acquire() as connection:
            return await add_campaign(pet_id, latitude, longitude, published_at, connection)
    return await connection.fetchval(
        """INSERT INTO push_campaigns (pet_id, latitude, longitude, published_at)
           SELECT id, $2, $3, $4 FROM lost_pets
           WHERE id=$1 AND status='active' AND moderation_status='approved'
           ON CONFLICT DO NOTHING RETURNING pet_id""",
        pet_id, latitude, longitude, published_at,
    ) is not None


async def get_campaigns():
    async with database.pool.acquire() as connection:
        await connection.execute("""
            UPDATE push_campaigns c SET stopped=TRUE
            WHERE NOT EXISTS(SELECT 1 FROM lost_pets p WHERE p.id=c.pet_id AND p.status='active')
        """)
        return await connection.fetch("""
            SELECT c.*, p.report_type FROM push_campaigns c
            JOIN lost_pets p ON p.id=c.pet_id
            WHERE NOT c.stopped AND p.status='active'
              AND p.moderation_status='approved'
            ORDER BY c.published_at, c.pet_id
        """)


async def finish_stage(pet_id, stage):
    async with database.pool.acquire() as connection:
        await connection.execute(
            """UPDATE push_campaigns c SET last_stage=GREATEST(last_stage,$2)
               WHERE pet_id=$1 AND NOT stopped AND EXISTS(
                 SELECT 1 FROM lost_pets p WHERE p.id=c.pet_id
                   AND p.status='active' AND p.moderation_status='approved')""",
            pet_id, stage,
        )


async def release_unsent_delivery(pet_id, endpoint, stage):
    async with database.pool.acquire() as connection:
        await connection.execute(
            """DELETE FROM push_deliveries
               WHERE pet_id=$1 AND endpoint=$2 AND stage=$3 AND status='pending'""",
            pet_id, endpoint, stage,
        )

