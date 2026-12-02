import logging
import os

import asyncpg
from dotenv import load_dotenv
from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)
load_dotenv()
pool = None
DATABASE_URL = os.getenv("DATABASE_URL")


async def startup():
    """
    Открытие пула -> подготовка к работе с базой
    """
    global pool
    if not DATABASE_URL:
        logger.critical("КРИТИЧЕСКАЯ ОШИБКА: DATABASE_URL не задан!")
        raise SystemExit(1)

    pool = await asyncpg.create_pool(DATABASE_URL, min_size=1, max_size=5)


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
