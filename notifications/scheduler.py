"""Очередь push-рассылки: публикация объявления не блокируется доставкой."""

import asyncio
import logging
import math
import os
from datetime import datetime

import asyncpg

import database
from notifications.service import send_announcement

logger = logging.getLogger(__name__)

STUCK_TIMEOUT = "10 minutes"
RETRY_DELAY = "5 minutes"


def _validate_point(
    latitude: float | None, longitude: float | None
) -> tuple[bool, str | None]:
    """
    Возвращает (has_point, error).
    has_point=False, error=None — координат нет совсем, это допустимо для сохранения,
    но рассылки не будет.
    has_point=False, error=... — данные некорректны (одна координата, NaN, диапазон).
    """
    if latitude is None and longitude is None:
        return False, None
    if latitude is None or longitude is None:
        return False, "latitude и longitude должны быть переданы вместе"
    if not (math.isfinite(latitude) and math.isfinite(longitude)):
        return False, "Координаты должны быть конечными числами"
    if not (-90 <= latitude <= 90) or not (-180 <= longitude <= 180):
        return False, "Координаты вне допустимого диапазона"
    return True, None


async def start_after_publication(
    pet_id: int,
    latitude: float | None,
    longitude: float | None,
    published_at: datetime,
    connection: asyncpg.Connection | None = None,
) -> bool:
    """
    Ставит объявление в очередь push-рассылки. Не делает commit.

    Если передан connection — работает в его транзакции, чтобы сохранение approved
    и постановка в очередь были атомарны.

    Возвращает True, если задача поставлена/активирована.
    False — нет координат, планировщик выключен или задача уже была успешно выполнена
    (повторный вызов с тем же pet_id безопасен).
    """
    if published_at is None or published_at.tzinfo is None:
        raise ValueError("published_at должен быть timezone-aware")

    has_point, error = _validate_point(latitude, longitude)
    if error is not None:
        raise ValueError(error)
    if not has_point:
        return False

    if os.getenv("PUSH_SCHEDULER_ENABLED", "").strip() != "1":
        return False

    query = """
        INSERT INTO push_announcement_jobs (
            pet_id, latitude, longitude, published_at, status, next_run_at
        )
        VALUES ($1, $2, $3, $4, 'pending', NOW())
        ON CONFLICT (pet_id) DO UPDATE SET
            latitude = COALESCE(EXCLUDED.latitude, push_announcement_jobs.latitude),
            longitude = COALESCE(EXCLUDED.longitude, push_announcement_jobs.longitude),
            status = CASE
                WHEN push_announcement_jobs.status = 'done' THEN 'done'
                ELSE 'pending'
            END,
            next_run_at = CASE
                WHEN push_announcement_jobs.status = 'done'
                    THEN push_announcement_jobs.next_run_at
                ELSE NOW()
            END,
            updated_at = NOW()
        WHERE push_announcement_jobs.status <> 'done'
        RETURNING pet_id;
    """

    if connection is not None:
        row = await connection.fetchrow(
            query, pet_id, latitude, longitude, published_at
        )
    else:
        async with database.pool.acquire() as conn:
            row = await conn.fetchrow(query, pet_id, latitude, longitude, published_at)

    return row is not None


async def pause_jobs(pet_id: int, reason: str | None = None) -> None:
    """Приостановить рассылку (скрытие по жалобам, отклонение модератором)."""
    async with database.pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE push_announcement_jobs
            SET status = 'paused',
                last_error = COALESCE($2, last_error),
                updated_at = NOW()
            WHERE pet_id = $1 AND status IN ('pending', 'processing');
            """,
            pet_id,
            reason,
        )


async def cancel_jobs(pet_id: int) -> None:
    """Отменить рассылку (питомец найден, объявление удалено)."""
    async with database.pool.acquire() as conn:
        await conn.execute(
            """
            UPDATE push_announcement_jobs
            SET status = 'cancelled', updated_at = NOW()
            WHERE pet_id = $1 AND status IN ('pending', 'processing');
            """,
            pet_id,
        )


async def delete_jobs(pet_id: int) -> None:
    """Полное удаление задачи (объявление удалено)."""
    async with database.pool.acquire() as conn:
        await conn.execute(
            "DELETE FROM push_announcement_jobs WHERE pet_id = $1;",
            pet_id,
        )


async def recover_stuck_jobs() -> None:
    """'processing' дольше STUCK_TIMEOUT — считаем процесс упал, возвращаем в очередь."""
    async with database.pool.acquire() as conn:
        await conn.execute(
            f"""
            UPDATE push_announcement_jobs
            SET status = 'pending', updated_at = NOW()
            WHERE status = 'processing'
              AND updated_at < NOW() - INTERVAL '{STUCK_TIMEOUT}';
            """
        )


async def process_due_jobs() -> None:
    claimed: list[dict] = []

    async with database.pool.acquire() as conn, conn.transaction():
        rows = await conn.fetch(
            """
                SELECT
                    j.pet_id,
                    j.latitude  AS job_latitude,
                    j.longitude AS job_longitude,
                    j.next_stage,
                    j.published_at,
                    p.name, p.species, p.street, p.comment,
                    p.status             AS pet_status,
                    p.moderation_status,
                    p.latitude           AS pet_latitude,
                    p.longitude          AS pet_longitude
                FROM push_announcement_jobs j
                LEFT JOIN lost_pets p ON p.id = j.pet_id
                WHERE j.status = 'pending'
                  AND j.next_run_at <= NOW()
                ORDER BY j.next_run_at
                LIMIT 20
                FOR UPDATE OF j SKIP LOCKED;
                """
        )

        for row in rows:
            pet_id = row["pet_id"]

            if row["pet_status"] is None:
                await conn.execute(
                    "UPDATE push_announcement_jobs "
                    "SET status = 'cancelled', updated_at = NOW() "
                    "WHERE pet_id = $1;",
                    pet_id,
                )
                continue

            if row["pet_status"] != "active":
                await conn.execute(
                    "UPDATE push_announcement_jobs "
                    "SET status = 'cancelled', updated_at = NOW() "
                    "WHERE pet_id = $1;",
                    pet_id,
                )
                continue

            if row["moderation_status"] != "approved":
                await conn.execute(
                    "UPDATE push_announcement_jobs "
                    "SET status = 'paused', updated_at = NOW() "
                    "WHERE pet_id = $1;",
                    pet_id,
                )
                continue

            latitude = (
                row["pet_latitude"]
                if row["pet_latitude"] is not None
                else row["job_latitude"]
            )
            longitude = (
                row["pet_longitude"]
                if row["pet_longitude"] is not None
                else row["job_longitude"]
            )

            has_point, error = _validate_point(latitude, longitude)
            if error is not None:
                await conn.execute(
                    "UPDATE push_announcement_jobs "
                    "SET status = 'paused', last_error = $2, updated_at = NOW() "
                    "WHERE pet_id = $1;",
                    pet_id,
                    error,
                )
                continue
            if not has_point:
                await conn.execute(
                    "UPDATE push_announcement_jobs "
                    "SET status = 'paused', last_error = 'Нет координат', "
                    "updated_at = NOW() "
                    "WHERE pet_id = $1;",
                    pet_id,
                )
                continue

            await conn.execute(
                "UPDATE push_announcement_jobs "
                "SET status = 'processing', updated_at = NOW() "
                "WHERE pet_id = $1;",
                pet_id,
            )
            claimed.append(
                {
                    "pet_id": pet_id,
                    "latitude": latitude,
                    "longitude": longitude,
                    "next_stage": row["next_stage"],
                    "species": row["species"],
                    "street": row["street"],
                    "comment": row["comment"],
                }
            )

    # Отправка вне транзакции, чтобы не держать блокировку строки во время сети.
    for job in claimed:
        try:
            title = f"Питомец рядом: {job['species']}"
            body = f"{job['street']} — {(job['comment'] or '')[:100]}"

            await send_announcement(
                pet_id=job["pet_id"],
                latitude=job["latitude"],
                longitude=job["longitude"],
                title=title,
                body=body,
                stage=job["next_stage"],
            )

            async with database.pool.acquire() as conn:
                await conn.execute(
                    "UPDATE push_announcement_jobs "
                    "SET status = 'done', last_error = NULL, updated_at = NOW() "
                    "WHERE pet_id = $1 AND status = 'processing';",
                    job["pet_id"],
                )
        except Exception as e:
            logger.exception("Push job failed for pet_id=%s", job["pet_id"])
            async with database.pool.acquire() as conn:
                await conn.execute(
                    f"""
                    UPDATE push_announcement_jobs
                    SET status = 'pending',
                        next_run_at = NOW() + INTERVAL '{RETRY_DELAY}',
                        last_error = $2,
                        updated_at = NOW()
                    WHERE pet_id = $1 AND status = 'processing';
                    """,
                    job["pet_id"],
                    str(e)[:500],
                )


async def scheduler_loop() -> None:
    interval = max(5, int(os.getenv("PUSH_SCHEDULER_INTERVAL_SECONDS", "30")))

    try:
        await recover_stuck_jobs()
    except Exception:
        logger.exception("Push scheduler: не удалось восстановить stuck jobs на старте")

    while True:
        try:
            await process_due_jobs()
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.exception("Push scheduler loop failed")

        await asyncio.sleep(interval)
