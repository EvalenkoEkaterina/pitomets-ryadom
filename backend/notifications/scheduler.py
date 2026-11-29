import asyncio
import logging
from datetime import datetime, timezone

from notifications import repository
from notifications.service import send_announcement

logger = logging.getLogger(__name__)

# Секунды от одобренной публикации, метры.
STAGES = [(0, 1000), (30 * 60, 3000), (2 * 60 * 60, 5000), (6 * 60 * 60, 10000)]


def current_stage(published_at, now):
    elapsed = (now - published_at).total_seconds()
    result = 0
    for number, (delay, _) in enumerate(STAGES, start=1):
        if elapsed >= delay:
            result = number
    return result


async def start_after_publication(pet_id, latitude, longitude, published_at, connection=None):
    """Бэкендер вызывает после сохранения одобренного объявления, не до модерации."""
    if published_at.tzinfo is None or published_at.utcoffset() is None:
        raise ValueError("published_at должен содержать часовой пояс")
    if latitude is None and longitude is None:
        return False
    if latitude is None or longitude is None:
        raise ValueError("Нужны обе координаты объявления")
    if not -90 <= latitude <= 90 or not -180 <= longitude <= 180:
        raise ValueError("Неверные координаты объявления")
    # Повторный вызов не сбрасывает время и уже выполненные этапы.
    return await repository.add_campaign(pet_id, latitude, longitude, published_at, connection)


async def run_due_campaigns(now=None):
    now = now or datetime.now(timezone.utc)
    reports = []
    for campaign in await repository.get_campaigns():
        stage = current_stage(campaign['published_at'], now)
        if stage <= campaign['last_stage']:
            continue
        # После простоя берём актуальный радиус, а не отправляем четыре волны подряд.
        try:
            report = await send_announcement(
                campaign['pet_id'], campaign['latitude'], campaign['longitude'],
                'Найден питомец рядом' if campaign['report_type'] == 'found' else 'Пропал питомец рядом',
                'Посмотрите объявление — возможно, вы можете помочь.',
                radius_m=STAGES[stage - 1][1], stage=stage,
            )
            if not report.get('paused'):
                await repository.finish_stage(campaign['pet_id'], stage)
            reports.append({"pet_id": campaign['pet_id'], "stage": stage, **report})
        except Exception:
            # Не выводим исключение с потенциальным endpoint/ключом в журнал.
            logger.error("Не удалось обработать этап push для объявления %s", campaign['pet_id'])
    return reports


async def run_scheduler():
    while True:
        try:
            await run_due_campaigns()
        except Exception:
            logger.error("Проверка очереди push не выполнена")
        await asyncio.sleep(30)
