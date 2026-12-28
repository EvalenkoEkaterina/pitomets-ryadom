# Copyright (c) 2026 HOLO (GitHub: @Holo-C0de, ORCID: 0009-0008-7071-6166).
# All rights reserved.

import json
import logging
import os

import asyncpg
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

from notifications.schema import CREATE_PUSH_SUBSCRIPTIONS_TABLE

logger = logging.getLogger(__name__)
load_dotenv()
pool = None
DATABASE_URL = os.getenv("DATABASE_URL")


async def init_connection(conn: asyncpg.Connection) -> None:
    await conn.set_type_codec(
        "jsonb",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )
    await conn.set_type_codec(
        "json",
        encoder=json.dumps,
        decoder=json.loads,
        schema="pg_catalog",
    )


async def startup():
    global pool
    if not DATABASE_URL:
        logger.critical("КРИТИЧЕСКАЯ ОШИБКА: DATABASE_URL не задан!")
        raise SystemExit(1)

    pool_kwargs: dict = {"min_size": 1, "max_size": 5}

    ssl_flag = os.getenv("DATABASE_SSL", "").strip().lower()
    if ssl_flag in ("1", "true", "yes", "require"):
        pool_kwargs["ssl"] = True

    pooler_flag = os.getenv("DATABASE_USE_POOLER", "").strip().lower()
    if pooler_flag in ("1", "true", "yes"):
        pool_kwargs["statement_cache_size"] = 0

    try:
        pool = await asyncpg.create_pool(DATABASE_URL, init=init_connection, **pool_kwargs)
        logger.info("Пул соединений с БД открыт")

        async with pool.acquire() as conn:
            await conn.execute(CREATE_PUSH_SUBSCRIPTIONS_TABLE)

    except Exception as e:
        logger.critical(f"Не удалось открыть пул соединений: {e}")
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


class UserLocationPoint(BaseModel):
    latitude: float
    longitude: float


class UserLocationsUpdate(BaseModel):
    locations: list[UserLocationPoint] = Field(default_factory=list, max_length=6)


class FurUpdate(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    species: str | None = Field(default=None, min_length=2, max_length=50)
    breed: str | None = Field(default=None, max_length=100)
    street: str | None = Field(default=None, max_length=100)
    latitude: float | None = None
    longitude: float | None = None
    comment: str | None = Field(default=None, max_length=2000)
    contact_email: str | None = Field(default=None, max_length=100)
    contact_phone: str | None = Field(default=None, max_length=100)

    @field_validator("species")
    @classmethod
    def normalize_species(cls, v: str | None) -> str | None:
        return v.strip().lower() if v else None


class ReportCreate(BaseModel):
    reason: str = Field(min_length=2, max_length=50)
