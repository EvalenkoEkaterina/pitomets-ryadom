import asyncio
import logging
from datetime import datetime, timezone

from notifications import repository
from notifications.service import send_announcement

logger = logging.getLogger(__name__)

EXPANSION_STAGES = [
    (30, 2000),
    (15 * 60, 4000),
    (30 * 60, 7000),
    (45 * 60, 10000),
    (60 * 60, 15000),
]
MAX_EXPANSION_STAGE = len(EXPANSION_STAGES)
MAX_STAGE_RADIUS_M = EXPANSION_STAGES[-1][1]
WEEKLY_REMINDER_SECONDS = 7 * 24 * 60 * 60


def stage_radius(stage: int) -> int:
    if stage <= MAX_EXPANSION_STAGE:
        return EXPANSION_STAGES[stage - 1][1]
    return MAX_STAGE_RADIUS_M


def stage_delay(stage: int) -> float:
    if stage <= MAX_EXPANSION_STAGE:
        return EXPANSION_STAGES[stage - 1][0]
    weeks = stage - MAX_EXPANSION_STAGE
    return EXPANSION_STAGES[-1][0] + weeks * WEEKLY_REMINDER_SECONDS


def current_stage(published_at, now):
    elapsed = (now - published_at).total_seconds()
    stage = 0
    while elapsed >= stage_delay(stage + 1):
        stage += 1
    return stage


def _message(campaign) -> tuple[str, str]:
    if campaign["report_type"] == "found":
        title = "Питомец рядом: найден питомец"
        body = "Посмотрите объявление — возможно, вы можете помочь."
    elif campaign["stage_number"] > MAX_EXPANSION_STAGE:
        title = "Питомец всё ещё ищется"
        body = "Напоминаем о пропавшем питомце поблизости. Загляните в объявление."
    else:
        title = "Питомец рядом: пропал питомец"
        body = "Посмотрите объявление — возможно, вы можете помочь."
    return title, body


async def start_after_publication(pet_id, latitude, longitude, published_at, connection=None):
    if published_at.tzinfo is None or published_at.utcoffset() is None:
        raise ValueError("published_at должен содержать часовой пояс")
    if latitude is None and longitude is None:
        return False
    if latitude is None or longitude is None:
        raise ValueError("Нужны обе координаты объявления")
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("Неверные координаты объявления")
    return await repository.add_campaign(pet_id, latitude, longitude, published_at, connection)


async def run_due_campaigns(now=None):
    now = now or datetime.now(timezone.utc)
    reports = []
    for campaign in await repository.get_campaigns():
        stage = current_stage(campaign["published_at"], now)
        if stage <= campaign["last_stage"]:
            continue
        title, body = _message({**campaign, "stage_number": stage})
        try:
            report = await send_announcement(
                campaign["pet_id"], campaign["latitude"], campaign["longitude"],
                title, body,
                radius_m=stage_radius(stage), stage=stage,
            )
            if not report.get("paused"):
                await repository.finish_stage(campaign["pet_id"], stage)
            reports.append({"pet_id": campaign["pet_id"], "stage": stage, **report})
        except Exception:
            logger.error("Не удалось обработать этап push для объявления %s", campaign["pet_id"])
    return reports


async def run_scheduler():
    while True:
        try:
            await run_due_campaigns()
        except Exception:
            logger.error("Проверка очереди push не выполнена")
        await asyncio.sleep(30)
