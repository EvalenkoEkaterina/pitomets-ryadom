import asyncio
import logging
import os

import asyncpg
import httpx
from dotenv import load_dotenv
from private_ml import classify_image

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("holo_worker")

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    logger.critical("Не задан DATABASE_URL в .env!")
    raise SystemExit(1)

PLACEHOLDERS = {
    "",
    "string",
    "none",
    "null",
    "н/д",
    "нет",
    "-",
    "--",
    "unknown",
    "n/a",
    "определяется ии",
    "определяется ии...",
}


def _is_empty(val: str | None) -> bool:
    return not val or val.strip().lower() in PLACEHOLDERS


async def process_pet(pool: asyncpg.Pool, client: httpx.AsyncClient, pet: asyncpg.Record):
    pet_id = pet["id"]
    photo_url = pet["photo_url"]
    user_species = pet["species"]
    user_breed = pet["breed"]

    try:
        resp = await client.get(photo_url, timeout=20.0)
        resp.raise_for_status()

        verdict, status, reason, ai_species, ai_breed = await asyncio.to_thread(
            classify_image, resp.content, user_species, user_breed
        )

        species_to_save = ai_species if _is_empty(user_species) else None
        breed_to_save = ai_breed if (ai_breed and _is_empty(user_breed)) else None

        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE lost_pets
                SET holo_llm_check = $1,
                    moderation_status = $2,
                    moderation_reason = $3,
                    species = COALESCE($4, species),
                    breed = COALESCE($5, breed)
                WHERE id = $6 AND moderation_status = 'pending';
                """,
                verdict,
                status,
                reason,
                species_to_save,
                breed_to_save,
                pet_id,
            )
        logger.info(f"Заявка #{pet_id} -> [{status}]")

    except Exception as e:
        logger.error(f"Ошибка заявки #{pet_id}: {type(e).__name__}")
        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE lost_pets
                SET holo_llm_check = $1
                WHERE id = $2 AND moderation_status = 'pending' AND holo_llm_check IS NULL;
                """,
                f"error: {type(e).__name__}",
                pet_id,
            )


async def main_loop():
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=3)
    logger.info("Воркер запущен. Ожидаю заявки...")

    try:
        async with httpx.AsyncClient() as client:
            while True:
                async with pool.acquire() as conn:
                    rows = await conn.fetch(
                        """
                        SELECT id, photo_url, species, breed
                        FROM lost_pets
                        WHERE moderation_status = 'pending'
                          AND photo_url IS NOT NULL
                          AND holo_llm_check IS NULL
                        ORDER BY id ASC
                        LIMIT 5;
                        """
                    )
                for pet in rows:
                    await process_pet(pool, client, pet)

                await asyncio.sleep(5)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main_loop())
