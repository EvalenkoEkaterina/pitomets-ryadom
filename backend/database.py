import logging
import os

import asyncpg
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

from notifications.schema import CREATE_PUSH_SUBSCRIPTIONS_TABLE
from schema import CREATE_PET_TABLES, IMPORT_PENDING_PUSH_CAMPAIGNS

logger = logging.getLogger(__name__)
load_dotenv()
pool = None
DATABASE_URL = os.getenv("DATABASE_URL")


async def startup():
    """
    Открытие пула -> подготовка к работе с базой.
    Поддержка Render Postgres и Supabase (direct + transaction pooler).
    """
    global pool
    if not DATABASE_URL:
        logger.critical("КРИТИЧЕСКАЯ ОШИБКА: DATABASE_URL не задан!")
        raise SystemExit(1)

    pool_kwargs: dict = {"min_size": 1, "max_size": 5}

    ssl_flag = os.getenv("DATABASE_SSL", "").strip().lower()
    if ssl_flag in ("1", "true", "yes", "require"):
        pool_kwargs["ssl"] = True

    # Supabase transaction pooler (порт 6543) не поддерживает prepared statements.
    pooler_flag = os.getenv("DATABASE_USE_POOLER", "").strip().lower()
    if pooler_flag in ("1", "true", "yes"):
        pool_kwargs["statement_cache_size"] = 0

    try:
        pool = await asyncpg.create_pool(DATABASE_URL, **pool_kwargs)
        async with pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(573267431)")
            await connection.execute(CREATE_PET_TABLES)
            await connection.execute(CREATE_PUSH_SUBSCRIPTIONS_TABLE)
            await connection.execute(IMPORT_PENDING_PUSH_CAMPAIGNS)
    except Exception:
        if pool is not None:
            await pool.close()
            pool = None
        raise


async def shutdown():
    if pool is not None:
        await pool.close()
    else:
        logger.error("ОШИБКА: Пул соединений не был инициализирован при выключении.")


class UserAuth(BaseModel):
    email: str = Field(min_length=4, max_length=100)
    password: str = Field(min_length=4, max_length=100)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: str) -> str:
        return v.strip().lower()


class FurUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    species: str | None = Field(default=None, min_length=2, max_length=50)
    breed: str | None = Field(default=None, max_length=100)
    street: str | None = Field(default=None, min_length=2, max_length=100)
    latitude: float | None = None
    longitude: float | None = None
    comment: str | None = Field(default=None, min_length=1, max_length=2000)
    contact_email: str | None = Field(default=None, min_length=3, max_length=100)
    contact_phone: str | None = Field(default=None, min_length=3, max_length=100)

    @field_validator("species")
    @classmethod
    def normalize_species(cls, v: str | None) -> str | None:
        return v.strip().lower() if v else None


class ReportCreate(BaseModel):
    reason: str = Field(min_length=2, max_length=50)
