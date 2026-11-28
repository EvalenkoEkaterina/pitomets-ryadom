import asyncio
import io
import logging
import os

import asyncpg
import httpx
import torch
from dotenv import load_dotenv
from config import LABELS_GROUP_A, LABELS_GROUP_B
from PIL import Image
from transformers import pipeline

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("holo_generative")

load_dotenv()
DATABASE_URL = os.getenv("DATABASE_URL")

if not DATABASE_URL:
    raise SystemExit(1)

device = 0 if torch.cuda.is_available() else -1
classifier = pipeline(
    "holo_generative_task",
    model="holo_generative",
    device=device,
)

BASE_CLASSES = {
    "prompt_class_a": "class_a",
    "prompt_class_b": "class_b",
    "prompt_class_c": "class_c",
    "prompt_other": "other",
}


def analyze_image_cascade(image_bytes: bytes) -> tuple[str, str, str | None]:
    image = Image.open(io.BytesIO(image_bytes)).convert("RGB")

    # Этап 1: Базовая классификация
    base_results = classifier(image, candidate_labels=list(BASE_CLASSES.keys()))
    top_base = base_results[0]
    category = BASE_CLASSES[top_base["label"]]
    base_score = round(top_base["score"] * 100)

    if category == "other" or base_score < 45:
        return (
            f"other ({base_score}%)",
            "rejected",
            "Rejection reason",
        )

    if category == "class_c":
        return f"class_c ({base_score}%)", "approved", None

    # Этап 2: Детальная классификация
    labels_dict = LABELS_GROUP_A if category == "class_a" else LABELS_GROUP_B
    detail_results = classifier(image, candidate_labels=list(labels_dict.keys()))
    top_detail = detail_results[0]
    label_name = labels_dict[top_detail["label"]]
    detail_score = round(top_detail["score"] * 100)

    if detail_score < 35:
        detail_str = f"possible {label_name} ({detail_score}%)"
    else:
        detail_str = f"{label_name} ({detail_score}%)"

    return f"{category}: {detail_str}", "approved", None


async def process_item(pool: asyncpg.Pool, client: httpx.AsyncClient, item: asyncpg.Record):
    item_id = item["id"]
    image_url = item["image_url"]

    try:
        img_resp = await client.get(image_url, timeout=20.0)
        img_resp.raise_for_status()

        verdict, new_status, reject_reason = await asyncio.to_thread(
            analyze_image_cascade, img_resp.content
        )

        async with pool.acquire() as conn:
            await conn.execute(
                """
                UPDATE items_table
                SET holo_generative_check = $1,
                    status = $2,
                    reject_reason = $3
                WHERE id = $4;
                """,
                verdict,
                new_status,
                reject_reason,
                item_id,
            )
    except Exception as e:
        logger.error(f"Error processing item #{item_id}: {e}")


async def main_loop():
    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=3)

    try:
        async with httpx.AsyncClient() as client:
            while True:
                async with pool.acquire() as conn:
                    pending_items = await conn.fetch(
                        """
                        SELECT id, image_url
                        FROM items_table
                        WHERE status = 'pending'
                          AND image_url IS NOT NULL
                          AND holo_generative_check IS NULL
                        ORDER BY id ASC
                        LIMIT 5;
                        """
                    )

                for item in pending_items:
                    await process_item(pool, client, item)

                await asyncio.sleep(5)
    finally:
        await pool.close()


if __name__ == "__main__":
    asyncio.run(main_loop())
