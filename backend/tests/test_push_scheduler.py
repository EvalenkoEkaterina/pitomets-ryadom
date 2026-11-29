import asyncio
import os
import unittest
from datetime import datetime, timedelta, timezone
from math import degrees
from unittest.mock import patch
from uuid import uuid4

import asyncpg

import database
from notifications import repository
from notifications.geo import EARTH_RADIUS_M
from notifications.scheduler import current_stage, run_due_campaigns, start_after_publication
from notifications.schema import CREATE_PUSH_SUBSCRIPTIONS_TABLE


class StageTimeTests(unittest.TestCase):
    def test_stage_boundaries(self):
        published = datetime(2026, 11, 29, tzinfo=timezone.utc)
        for seconds, stage in [(-1, 0), (0, 1), (1799, 1), (1800, 2),
                               (7199, 2), (7200, 3), (21599, 3), (21600, 4)]:
            self.assertEqual(current_stage(published, published + timedelta(seconds=seconds)), stage)


@unittest.skipUnless(os.getenv('PUSH_TEST_DATABASE_URL'), 'test PostgreSQL not configured')
class CampaignTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.old_pool = database.pool
        self.schema = 'push_test_' + uuid4().hex
        self.url = os.environ['PUSH_TEST_DATABASE_URL']
        connection = await asyncpg.connect(self.url)
        await connection.execute(f'CREATE SCHEMA "{self.schema}"')
        await connection.close()
        database.pool = await asyncpg.create_pool(self.url, server_settings={'search_path': self.schema})
        async with database.pool.acquire() as connection:
            await connection.execute("""CREATE TABLE lost_pets (
                id SERIAL PRIMARY KEY, status TEXT DEFAULT 'active', report_type TEXT DEFAULT 'lost');
                INSERT INTO lost_pets(id) VALUES(1);""")
            await connection.execute(CREATE_PUSH_SUBSCRIPTIONS_TABLE)
        self.published = datetime.now(timezone.utc)
        self.environment = patch.dict(os.environ, {
            'VAPID_CLAIMS_SUB': 'mailto:test@example.com', 'FRONTEND_URL': 'https://pets.example',
        })
        self.environment.start()
        self.key = patch('notifications.service._private_key', return_value='fake-key')
        self.key.start()
        self.network = patch('notifications.service._send')
        self.send = self.network.start()

    async def asyncTearDown(self):
        self.network.stop()
        self.key.stop()
        self.environment.stop()
        await database.pool.close()
        connection = await asyncpg.connect(self.url)
        await connection.execute(f'DROP SCHEMA "{self.schema}" CASCADE')
        await connection.close()
        database.pool = self.old_pool

    async def subscribe(self, name, meters):
        await repository.save_subscription(name, 'key', 'auth', None, 'test',
                                           degrees(meters / EARTH_RADIUS_M), 0)

    async def test_all_stages_without_repeats(self):
        for name, meters in [('near', 500), ('middle', 2000), ('far', 4000), ('outer', 8000), ('outside', 12000)]:
            await self.subscribe(name, meters)
        await repository.save_subscription('no-point', 'key', 'auth', None, 'test')
        self.assertTrue(await start_after_publication(1, 0, 0, self.published))
        for elapsed in [0, 1800, 7200, 21600]:
            reports = await run_due_campaigns(self.published + timedelta(seconds=elapsed))
            self.assertEqual(reports[0]['sent'], 1)
        self.assertEqual(self.send.call_count, 4)
        self.assertEqual(await run_due_campaigns(self.published + timedelta(days=1)), [])
        self.assertFalse(await repository.reserve_delivery(1, 'near', 4))

    async def test_restart_catchup_and_concurrent_workers(self):
        await self.subscribe('near', 500)
        await self.subscribe('middle', 2000)
        await start_after_publication(1, 0, 0, self.published)
        await database.pool.close()
        database.pool = await asyncpg.create_pool(self.url, server_settings={'search_path': self.schema})
        now = self.published + timedelta(hours=2)
        await asyncio.gather(run_due_campaigns(now), run_due_campaigns(now))
        self.assertEqual(self.send.call_count, 2)
        async with database.pool.acquire() as connection:
            self.assertEqual(await connection.fetchval('SELECT last_stage FROM push_campaigns'), 3)

    async def test_found_unsubscribe_and_deleted_stop_delivery(self):
        await self.subscribe('near', 500)
        await start_after_publication(1, 0, 0, self.published)
        await repository.unsubscribe('near')
        await run_due_campaigns(self.published)
        self.assertEqual(self.send.call_count, 0)
        await self.subscribe('near', 500)
        async with database.pool.acquire() as connection:
            await connection.execute("UPDATE lost_pets SET status='found' WHERE id=1")
        await run_due_campaigns(self.published + timedelta(hours=6))
        self.assertEqual(self.send.call_count, 0)
        async with database.pool.acquire() as connection:
            self.assertTrue(await connection.fetchval('SELECT stopped FROM push_campaigns'))
            await connection.execute('DELETE FROM lost_pets WHERE id=1')
            self.assertEqual(await connection.fetchval('SELECT count(*) FROM push_campaigns'), 0)

    async def test_found_between_recipients(self):
        await self.subscribe('first', 100)
        await self.subscribe('second', 200)
        await start_after_publication(1, 0, 0, self.published)
        # Имитируем завершение поиска сразу после первой отправки.
        original_finish = repository.finish_delivery
        async def finish(pet_id, endpoint, stage, status):
            await original_finish(pet_id, endpoint, stage, status)
            async with database.pool.acquire() as connection:
                await connection.execute("UPDATE lost_pets SET status='found' WHERE id=1")
        with patch.object(repository, 'finish_delivery', side_effect=finish):
            await run_due_campaigns(self.published)
        self.assertEqual(self.send.call_count, 1)

    async def test_duplicate_publication_does_not_reset_time(self):
        await start_after_publication(1, 0, 0, self.published)
        self.assertFalse(await start_after_publication(1, 1, 1, self.published + timedelta(hours=5)))
        campaigns = await repository.get_campaigns()
        self.assertEqual(campaigns[0]['published_at'], self.published)
        self.assertEqual(campaigns[0]['latitude'], 0)

    async def test_missing_pet_and_naive_time_rejected(self):
        self.assertFalse(await start_after_publication(999, 0, 0, self.published))
        with self.assertRaises(ValueError):
            await start_after_publication(1, 0, 0, self.published.replace(tzinfo=None))

    async def test_old_deliveries_are_preserved_and_excluded(self):
        await self.subscribe('old-recipient', 500)
        async with database.pool.acquire() as connection:
            await connection.execute("INSERT INTO push_deliveries VALUES (1,'old-recipient',1,'sent',NOW())")
            await connection.execute(CREATE_PUSH_SUBSCRIPTIONS_TABLE)
        self.assertFalse(await repository.reserve_delivery(1, 'old-recipient', 2))
