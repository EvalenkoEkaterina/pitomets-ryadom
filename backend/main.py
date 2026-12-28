# Copyright (c) 2026 HOLO (GitHub: @Holo-C0de, ORCID: 0009-0008-7071-6166).
# All rights reserved.

import asyncio
import hashlib
import hmac
import logging
import os
import time
from collections import defaultdict, deque

import requests
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Annotated

import asyncpg
import jwt
from fastapi import (
    Cookie,
    Depends,
    FastAPI,
    File,
    Form,
    Header,
    HTTPException,
    Query,
    Request,
    UploadFile,
    status,
)
from fastapi.exceptions import HTTPException as FastAPIHTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.openapi.docs import get_swagger_ui_html
from starlette.middleware.base import BaseHTTPMiddleware
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from pydantic import WithJsonSchema
from supabase import Client, create_client

import database
from database import FurUpdate, ReportCreate, UserAuth, UserLocationsUpdate
from notifications.router import router as notifications_router
from notifications.scheduler import (
    run_due_campaigns,
    run_scheduler,
    start_after_publication,
)

logger = logging.getLogger(__name__)

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
BUCKET_NAME = "pets"
MAX_PHOTO_SIZE = 5 * 1024 * 1024

supabase: Client | None = None
if SUPABASE_URL and SUPABASE_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
else:
    logger.warning(
        "ВНИМАНИЕ: SUPABASE_URL или SUPABASE_KEY не заданы. Загрузка фото не активна."
    )

SECRET_KEY = os.getenv("SECRET_KEY")
USERS = {}

admin_user = os.getenv("ADMIN_USERNAME")
admin_pass = os.getenv("ADMIN_PASSWORD")
if admin_user and admin_pass:
    USERS[admin_user] = admin_pass

for key in os.environ:
    if key.startswith("MANAGER_USERNAME"):
        suffix = key.replace("MANAGER_USERNAME", "")
        password_key = f"MANAGER_PASSWORD{suffix}"
        username = os.getenv(key)
        password = os.getenv(password_key)
        if username and password:
            USERS[username] = password

if not SECRET_KEY or not USERS:
    logger.critical(
        "КРИТИЧЕСКАЯ ОШИБКА: Не заданы SECRET_KEY или список пользователей!"
    )
    raise SystemExit(1)

ALGORITHM = "HS256"
templates = Jinja2Templates(directory="templates")

CORS_ORIGINS = [
    o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()
]

frontend_url = os.getenv("FRONTEND_URL", "").strip().rstrip("/")
if frontend_url and frontend_url not in CORS_ORIGINS:
    CORS_ORIGINS.append(frontend_url)

if not CORS_ORIGINS:
    CORS_ORIGINS = ["http://localhost:8000"]

CORS_ORIGIN_REGEX = os.getenv(
    "CORS_ORIGIN_REGEX", r"https://[a-z0-9-]+\.onrender\.com"
).strip()

security_bearer = HTTPBearer()
security_optional = HTTPBearer(auto_error=False)

UploadImage = Annotated[
    UploadFile,
    WithJsonSchema({"type": "string", "format": "binary"}),
]


def hash_password(password: str) -> str:
    salt = os.urandom(16)
    pwd_hash = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 100_000)
    return f"{salt.hex()}:{pwd_hash.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    try:
        salt_hex, hash_hex = stored_hash.split(":")
        salt = bytes.fromhex(salt_hex)
        pwd_hash = hashlib.pbkdf2_hmac(
            "sha256", password.encode("utf-8"), salt, 100_000
        )
        return hmac.compare_digest(pwd_hash.hex(), hash_hex)
    except (ValueError, TypeError):
        return False


async def delete_photo_from_storage(photo_url: str | None):
    if not photo_url or not supabase:
        return
    try:
        file_name = photo_url.split("/")[-1].split("?")[0]
        await asyncio.to_thread(
            lambda: supabase.storage.from_(BUCKET_NAME).remove([file_name])
        )
    except Exception as e:
        logger.error(f"Не удалось удалить фото {photo_url} из Storage: {e}")


def validate_coordinates(latitude: float | None, longitude: float | None) -> None:
    if (latitude is None) != (longitude is None):
        raise HTTPException(
            status_code=422,
            detail="Передайте обе координаты: latitude и longitude (или ни одной)",
        )
    if latitude is not None and not (-90 <= latitude <= 90):
        raise HTTPException(status_code=422, detail="Широта вне диапазона [-90, 90]")
    if longitude is not None and not (-180 <= longitude <= 180):
        raise HTTPException(status_code=422, detail="Долгота вне диапазона [-180, 180]")


def create_access_token(username: str, hours: int = 2):
    expire = datetime.now(timezone.utc) + timedelta(hours=hours)
    to_encode = {"sub": username, "exp": expire}
    return jwt.encode(to_encode, SECRET_KEY, algorithm=ALGORITHM)


def verify_admin_token(
    access_token: str | None = Cookie(default=None, alias="access_token"),
):
    if not access_token:
        raise HTTPException(status_code=401, detail="Вы не авторизованы")
    try:
        payload = jwt.decode(access_token, SECRET_KEY, algorithms=[ALGORITHM])
        username: str | None = payload.get("sub")
        if not username or username not in USERS:
            raise HTTPException(status_code=401, detail="Неверный пользователь")
        return username
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Токен истек")
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Неверный токен")


def _decode_user_id(token: str) -> int:
    payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
    sub = str(payload.get("sub"))
    if not sub.startswith("user:"):
        raise HTTPException(status_code=401, detail="Неверный тип токена")
    try:
        return int(sub.split(":", 1)[1])
    except ValueError:
        raise HTTPException(status_code=401, detail="Неверный тип токена")


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security_bearer),
) -> dict:
    try:
        user_id = _decode_user_id(credentials.credentials)
    except jwt.PyJWTError:
        raise HTTPException(status_code=401, detail="Неверный или истекший токен")
    async with database.pool.acquire() as conn:
        user = await conn.fetchrow(
            "SELECT id, email, is_banned FROM fur_users WHERE id = $1;", user_id
        )
    if not user:
        raise HTTPException(status_code=401, detail="Пользователь не найден")
    if user["is_banned"]:
        raise HTTPException(
            status_code=403, detail="Аккаунт заблокирован администратором"
        )
    return {"id": user["id"], "email": user["email"]}


async def get_current_actor(
    access_token: str | None = Cookie(default=None, alias="access_token"),
    credentials: HTTPAuthorizationCredentials | None = Depends(security_optional),
) -> dict:
    is_admin = False
    user: dict | None = None

    if access_token:
        try:
            verify_admin_token(access_token)
            is_admin = True
        except HTTPException:
            pass

    if credentials:
        try:
            user_id = _decode_user_id(credentials.credentials)
            async with database.pool.acquire() as conn:
                db_user = await conn.fetchrow(
                    "SELECT id, email, is_banned FROM fur_users WHERE id = $1;", user_id
                )
            if db_user and not db_user["is_banned"]:
                user = {"id": db_user["id"], "email": db_user["email"]}
        except Exception:
            pass

    if not is_admin and not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")

    return {"is_admin": is_admin, "user": user}


async def cleanup_found_pets():
    while True:
        try:
            async with database.pool.acquire() as conn:
                deleted_rows = await conn.fetch("""
                    WITH deleted AS (
                        DELETE FROM lost_pets
                        WHERE status = 'found'
                          AND found_at < NOW() - INTERVAL '3 days'
                        RETURNING id, user_id, species, moderation_status, found_at, photo_url
                    ), archived AS (
                        INSERT INTO found_pet_archive (id, user_id, species, moderation_status, found_at)
                        SELECT id, user_id, species, moderation_status, found_at FROM deleted
                        ON CONFLICT (id) DO NOTHING
                    )
                    SELECT id, photo_url FROM deleted;
                """)
                if deleted_rows:
                    for row in deleted_rows:
                        await delete_photo_from_storage(row["photo_url"])
                    logger.info(
                        f"Автоочистка БД: удалены старые записи ({len(deleted_rows)})"
                    )
        except asyncpg.PostgresError as e:
            logger.error(f"Ошибка БД при автоудалении животных: {e}")

        await asyncio.sleep(3600)


@asynccontextmanager
async def lifespan(app: FastAPI):
    await database.startup()
    async with database.pool.acquire() as conn:
        await conn.execute(
            "ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS contact_phone TEXT;"
        )
        await conn.execute(
            "ALTER TABLE lost_pets ALTER COLUMN contact_email DROP NOT NULL;"
        )
        await conn.execute(
            "ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS published_at TIMESTAMPTZ;"
        )
        await conn.execute(
            "ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS moderation_status TEXT DEFAULT 'pending';"
        )
        await conn.execute(
            "ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS latitude DOUBLE PRECISION;"
        )
        await conn.execute(
            "ALTER TABLE lost_pets ADD COLUMN IF NOT EXISTS longitude DOUBLE PRECISION;"
        )
        await conn.execute(
            "ALTER TABLE fur_users ADD COLUMN IF NOT EXISTS locations JSONB"
            " NOT NULL DEFAULT '[]';"
        )
        await conn.execute(
            "ALTER TABLE fur_users ADD COLUMN IF NOT EXISTS is_banned"
            " BOOLEAN NOT NULL DEFAULT FALSE;"
        )
        await conn.execute(
            "ALTER TABLE fur_users ADD COLUMN IF NOT EXISTS ban_reason TEXT;"
        )
        await conn.execute(
            """
            CREATE TABLE IF NOT EXISTS found_pet_archive (
                id BIGINT PRIMARY KEY,
                user_id BIGINT,
                species TEXT,
                moderation_status TEXT,
                found_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
            );
            """
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lost_pets_status_moderation"
            " ON lost_pets (status, moderation_status);"
        )
        await conn.execute(
            "CREATE INDEX IF NOT EXISTS idx_lost_pets_found_at"
            " ON lost_pets (found_at) WHERE status = 'found';"
        )

    cleanup_task = asyncio.create_task(cleanup_found_pets())

    scheduler_task: asyncio.Task | None = None
    if os.getenv("PUSH_SCHEDULER_ENABLED", "").strip() == "1":
        scheduler_task = asyncio.create_task(run_scheduler())
        logger.info("Push scheduler (PR #17) запущен")
    else:
        logger.info("Push scheduler выключен (PUSH_SCHEDULER_ENABLED != 1)")

    try:
        yield
    finally:
        cleanup_task.cancel()
        if scheduler_task:
            scheduler_task.cancel()

        try:
            await cleanup_task
        except asyncio.CancelledError:
            pass

        if scheduler_task:
            try:
                await scheduler_task
            except asyncio.CancelledError:
                pass

        await database.shutdown()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None)


@app.exception_handler(FastAPIHTTPException)
async def custom_http_exception_handler(request: Request, exc: FastAPIHTTPException):
    if exc.status_code == 401 and "text/html" in request.headers.get("accept", ""):
        return RedirectResponse(url="/login", status_code=status.HTTP_303_SEE_OTHER)
    return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})


@app.get("/openapi.json", include_in_schema=False)
async def get_openapi(admin: str = Depends(verify_admin_token)):
    return app.openapi()


@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui_html(admin: str = Depends(verify_admin_token)):
    return get_swagger_ui_html(openapi_url="/openapi.json", title="API Docs")


app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_origin_regex=CORS_ORIGIN_REGEX,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_GENERAL = 240
RATE_LIMIT_AUTH = 10
MAX_BODY_BYTES = 8 * 1024 * 1024
MAX_TRACKED_IPS = 10000
_request_log: dict[str, deque[float]] = defaultdict(deque)


def _client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else "unknown"


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        method = request.method
        if (
            path.startswith(("/login", "/api/auth/register", "/api/auth/login"))
            and method == "POST"
        ):
            limit = RATE_LIMIT_AUTH
        else:
            limit = RATE_LIMIT_GENERAL
        ip = _client_ip(request)
        now = time.monotonic()
        bucket = _request_log[ip]
        while bucket and now - bucket[0] > RATE_LIMIT_WINDOW_SECONDS:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = max(1, int(RATE_LIMIT_WINDOW_SECONDS - (now - bucket[0])) + 1)
            return JSONResponse(
                status_code=429,
                headers={"Retry-After": str(retry_after)},
                content={"detail": "Слишком много запросов, попробуйте позже"},
            )
        bucket.append(now)
        if len(_request_log) > MAX_TRACKED_IPS:
            for stale_ip in [k for k, v in _request_log.items() if not v]:
                _request_log.pop(stale_ip, None)
        return await call_next(request)


class BodySizeLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        content_length = request.headers.get("content-length")
        if (
            content_length
            and content_length.isdigit()
            and int(content_length) > MAX_BODY_BYTES
        ):
            return JSONResponse(
                status_code=413,
                content={"detail": "Слишком большой запрос"},
            )
        return await call_next(request)


app.add_middleware(BodySizeLimitMiddleware)
app.add_middleware(RateLimitMiddleware)

app.include_router(notifications_router)


@app.post("/api/auth/register", status_code=201)
async def register_user(data: UserAuth):
    async with database.pool.acquire() as conn:
        existing = await conn.fetchrow(
            "SELECT id FROM fur_users WHERE email = $1;", data.email
        )
        if existing:
            raise HTTPException(status_code=400, detail="Данный email уже занят")

        pwd_hash = hash_password(data.password)
        try:
            new_user = await conn.fetchrow(
                "INSERT INTO fur_users (email, password_hash) VALUES ($1, $2) RETURNING id, email;",
                data.email,
                pwd_hash,
            )
        except asyncpg.UniqueViolationError:
            raise HTTPException(status_code=400, detail="Данный email уже занят")

    token = create_access_token(f"user:{new_user['id']}", hours=72)
    return {"access_token": token, "token_type": "bearer", "user": dict(new_user)}


@app.post("/api/auth/login")
async def login_user(data: UserAuth):
    async with database.pool.acquire() as conn:
        user = await conn.fetchrow(
            "SELECT id, email, password_hash, is_banned, ban_reason FROM fur_users WHERE email = $1;",
            data.email,
        )
    if not user or not verify_password(data.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Неверный email или пароль")
    if user["is_banned"]:
        raise HTTPException(
            status_code=403,
            detail=f"Аккаунт заблокирован администратором. Причина: {user['ban_reason'] or 'не указана'}",
        )

    token = create_access_token(f"user:{user['id']}", hours=72)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user["id"], "email": user["email"]},
    }


@app.get("/api/auth/me")
async def get_me(current_user: dict = Depends(get_current_user)):
    return current_user


@app.get("/api/auth/locations")
async def get_user_locations(current_user: dict = Depends(get_current_user)):
    async with database.pool.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT locations FROM fur_users WHERE id = $1;",
            current_user["id"],
        )
    return {"locations": (row["locations"] if row else None) or []}


@app.put("/api/auth/locations")
async def update_user_locations(
    data: UserLocationsUpdate,
    current_user: dict = Depends(get_current_user),
):
    if len(data.locations) > 6:
        raise HTTPException(status_code=400, detail="Можно сохранить не более 6 точек")

    cleaned = []
    for point in data.locations:
        validate_coordinates(point.latitude, point.longitude)
        cleaned.append({"latitude": point.latitude, "longitude": point.longitude})

    async with database.pool.acquire() as conn:
        await conn.execute(
            "UPDATE fur_users SET locations = $1::jsonb WHERE id = $2;",
            cleaned,
            current_user["id"],
        )
    return {"message": "Места сохранены", "locations": cleaned}


@app.post("/api/auth/logout")
async def logout_user():
    return {"message": "Выход выполнен"}


ALLOWED_PET_STATUS = {"active", "found", "all"}
ALLOWED_MODERATION_STATUS = {"approved", "pending", "rejected", "all"}
ALLOWED_TIME_FILTERS = {"hour", "day", "week", "month", "all"}


@app.get("/api/pets")
async def get_all_pets(
    species: str | None = None,
    report_type: str | None = None,
    pet_status: str = Query(default="active", alias="status"),
    moderation_status: str = "approved",
    time_filter: str | None = Query(default=None, description="hour, day, week, month"),
):
    if pet_status not in ALLOWED_PET_STATUS:
        raise HTTPException(
            status_code=422, detail="Недопустимое значение параметра status"
        )
    if moderation_status not in ALLOWED_MODERATION_STATUS:
        raise HTTPException(
            status_code=422, detail="Недопустимое значение параметра moderation_status"
        )
    if time_filter and time_filter not in ALLOWED_TIME_FILTERS:
        raise HTTPException(
            status_code=422, detail="Недопустимое значение параметра time_filter"
        )

    query = "SELECT * FROM lost_pets WHERE 1=1"
    params = []

    if pet_status != "all":
        params.append(pet_status.strip().lower())
        query += f" AND status = ${len(params)}"
    if moderation_status != "all":
        params.append(moderation_status.strip().lower())
        query += f" AND moderation_status = ${len(params)}"
    if species:
        params.append(species.strip().lower())
        query += f" AND LOWER(species) = ${len(params)}"
    if report_type:
        params.append(report_type.strip().lower())
        query += f" AND report_type = ${len(params)}"

    if time_filter:
        if time_filter == "hour":
            query += " AND COALESCE(published_at, NOW()) >= NOW() - INTERVAL '1 hour'"
        elif time_filter == "day":
            query += " AND COALESCE(published_at, NOW()) >= NOW() - INTERVAL '1 day'"
        elif time_filter == "week":
            query += " AND COALESCE(published_at, NOW()) >= NOW() - INTERVAL '7 days'"
        elif time_filter == "month":
            query += " AND COALESCE(published_at, NOW()) >= NOW() - INTERVAL '1 month'"

    query += " ORDER BY id DESC"

    async with database.pool.acquire() as conn:
        to_get = await conn.fetch(query, *params)
    return [dict(row) for row in to_get]


@app.get("/api/my-pets")
async def get_my_pets(current_user: dict = Depends(get_current_user)):
    async with database.pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM lost_pets WHERE user_id = $1 ORDER BY id DESC;",
            current_user["id"],
        )
        result = [dict(row) for row in rows]
    return result


@app.get("/api/species")
async def get_active_species():
    async with database.pool.acquire() as conn:
        rows = await conn.fetch("""
            SELECT DISTINCT TRIM(LOWER(species)) AS species
            FROM lost_pets
            WHERE status = 'active' 
              AND moderation_status = 'approved' 
              AND species IS NOT NULL 
              AND species != ''
            ORDER BY species;
        """)
    return [row["species"] for row in rows]


@app.get("/api/breeds")
async def get_active_breeds(species: str | None = None):
    query = """
        SELECT DISTINCT TRIM(breed) AS breed 
        FROM lost_pets 
        WHERE status = 'active' 
          AND moderation_status = 'approved' 
          AND breed IS NOT NULL 
          AND TRIM(breed) != ''
    """
    params = []
    if species:
        params.append(species.strip().lower())
        query += f" AND LOWER(TRIM(species)) = ${len(params)}"

    query += " ORDER BY breed;"

    async with database.pool.acquire() as conn:
        rows = await conn.fetch(query, *params)
    return [row["breed"] for row in rows]


@app.get("/api/pets/{fur_id}")
async def get_one_pet(fur_id: int):
    async with database.pool.acquire() as conn:
        pet = await conn.fetchrow("SELECT * FROM lost_pets WHERE id = $1;", fur_id)
    if pet is None:
        raise HTTPException(status_code=404, detail="Питомец не найден")
    return dict(pet)


@app.get("/api/stats")
async def get_stats():
    async with database.pool.acquire() as conn:
        found_count = await conn.fetchval(
            "SELECT "
            "(SELECT COUNT(*) FROM lost_pets WHERE status = 'found' AND moderation_status = 'approved') + "
            "(SELECT COUNT(*) FROM found_pet_archive WHERE moderation_status = 'approved');"
        )
        active_count = await conn.fetchval(
            "SELECT COUNT(*) FROM lost_pets "
            "WHERE status = 'active' AND moderation_status = 'approved';"
        )
        web_radars = await conn.fetchval(
            "SELECT COUNT(*) FROM push_subscriptions WHERE is_active = TRUE;"
        )
        mobile_radars = await conn.fetchval(
            "SELECT COUNT(*) FROM expo_push_tokens WHERE is_active = TRUE;"
        )
    return {
        "found_count": int(found_count or 0),
        "active_count": int(active_count or 0),
        "active_radars": int(web_radars or 0) + int(mobile_radars or 0),
    }


HAVERSINE_KM = (
    "6371 * ACOS(LEAST(1, GREATEST(-1, "
    "COS(RADIANS($1)) * COS(RADIANS(latitude)) * COS(RADIANS(longitude) - RADIANS($2)) "
    "+ SIN(RADIANS($1)) * SIN(RADIANS(latitude)) "
    ")))"
)


@app.get("/api/pets/{fur_id}/matches")
async def get_pet_matches(fur_id: int):
    async with database.pool.acquire() as conn:
        pet = await conn.fetchrow(
            "SELECT latitude, longitude, report_type, species "
            "FROM lost_pets WHERE id = $1;",
            fur_id,
        )
        if pet is None:
            raise HTTPException(status_code=404, detail="Питомец не найден")
        if pet["latitude"] is None or pet["longitude"] is None:
            return []

        rows = await conn.fetch(
            f"""
            SELECT id, name, species, breed, street, comment, photo_url,
                   report_type, published_at, distance_km
            FROM (
                SELECT id, name, species, breed, street, comment, photo_url,
                       report_type, published_at,
                       ROUND(({HAVERSINE_KM})::numeric, 1) AS distance_km
                FROM lost_pets
                WHERE id <> $3
                  AND status = 'active'
                  AND moderation_status = 'approved'
                  AND report_type <> $4
                  AND latitude IS NOT NULL
                  AND longitude IS NOT NULL
                  AND ($5::text IS NULL OR LOWER(TRIM(species)) = LOWER(TRIM($5)))
            ) AS candidates
            WHERE distance_km <= 10
            ORDER BY distance_km
            LIMIT 5;
            """,
            pet["latitude"],
            pet["longitude"],
            fur_id,
            pet["report_type"],
            pet["species"],
        )

        return [dict(row) for row in rows]


def _upload_photo(file_name: str, file_bytes: bytes, content_type: str | None) -> str:
    bucket = supabase.storage.from_(BUCKET_NAME)
    bucket.upload(
        path=file_name,
        file=file_bytes,
        file_options={"content-type": content_type, "upsert": "true"},
    )
    return bucket.get_public_url(file_name)


async def reverse_geocode_street(latitude: float, longitude: float) -> str:
    def _fetch():
        try:
            response = requests.get(
                "https://nominatim.openstreetmap.org/reverse",
                params={
                    "format": "jsonv2",
                    "lat": latitude,
                    "lon": longitude,
                    "zoom": 18,
                    "accept-language": "ru",
                },
                headers={"User-Agent": "foxtrail/1.0 (pet finder)"},
                timeout=5,
            )
            if response.status_code != 200:
                return None
            address = response.json().get("address") or {}
            road = (
                address.get("road")
                or address.get("pedestrian")
                or address.get("residential")
                or address.get("neighbourhood")
                or address.get("suburb")
                or address.get("hamlet")
                or address.get("city")
                or address.get("town")
                or address.get("village")
            )
            house = address.get("house_number")
            if road and house:
                return f"{road}, {house}"
            return road
        except Exception:
            return None

    result = await asyncio.to_thread(_fetch)
    return (result or "")[:100]


@app.post("/api/pets", status_code=201)
async def create_fur(
    name: str | None = Form(default=None, max_length=100),
    species: str = Form(..., min_length=2, max_length=50),
    breed: str | None = Form(default=None, max_length=100),
    street: str | None = Form(default=None, max_length=100),
    latitude: float | None = Form(default=None),
    longitude: float | None = Form(default=None),
    report_type: str = Form(default="lost", pattern="^(lost|found)$"),
    comment: str = Form(default="", max_length=2000),
    contact_email: str | None = Form(default=None, max_length=100),
    contact_phone: str | None = Form(default=None, max_length=100),
    photo: UploadImage = File(default=None),
    current_user: dict = Depends(get_current_user),
):
    validate_coordinates(latitude, longitude)

    clean_email = (
        contact_email.strip() if contact_email and contact_email.strip() else None
    )
    clean_phone = (
        contact_phone.strip() if contact_phone and contact_phone.strip() else None
    )

    if not clean_email and not clean_phone:
        raise HTTPException(
            status_code=422,
            detail="Укажите хотя бы один способ связи: contact_email или contact_phone (телефон / Telegram)",
        )

    clean_species = species.strip().lower()
    name_val = name.strip() if name and name.strip() else None
    breed_val = breed.strip() if breed and breed.strip() else None
    clean_street = street.strip() if street and street.strip() else None
    if clean_street is None and latitude is not None and longitude is not None:
        clean_street = await reverse_geocode_street(latitude, longitude)
    street_val = clean_street or ""
    user_id = current_user["id"]
    has_photo = bool(photo and photo.filename)

    if has_photo:
        if not photo.content_type or not photo.content_type.startswith("image/"):
            raise HTTPException(
                status_code=400, detail="Можно загружать только изображения"
            )
        if not supabase:
            raise HTTPException(
                status_code=500, detail="Хранилище фото не настроено на сервере"
            )

    file_bytes: bytes | None = None
    if has_photo:
        file_bytes = await photo.read()
        if len(file_bytes) > MAX_PHOTO_SIZE:
            raise HTTPException(status_code=413, detail="Фото не должно превышать 5 МБ")

    initial_mod_status = "pending" if has_photo else "approved"

    published_at_val = (
        datetime.now(timezone.utc) if initial_mod_status == "approved" else None
    )

    async with database.pool.acquire() as conn, conn.transaction():
        new_pet = await conn.fetchrow(
            """
            INSERT INTO lost_pets (
                user_id, name, species, breed, street, latitude, longitude,
                report_type, comment, contact_email, contact_phone,
                moderation_status, published_at
            )
            VALUES (
                $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13
            )
            RETURNING *;
            """,
            user_id,
            name_val,
            clean_species,
            breed_val,
            street_val,
            latitude,
            longitude,
            report_type,
            comment.strip(),
            clean_email,
            clean_phone,
            initial_mod_status,
            published_at_val,
        )
        pet_id = new_pet["id"]

        if (
            initial_mod_status == "approved"
            and latitude is not None
            and longitude is not None
        ):
            await start_after_publication(
                pet_id, latitude, longitude, new_pet["published_at"], connection=conn
            )

    if has_photo:
        file_ext = (
            photo.filename.rsplit(".", 1)[-1].lower()
            if "." in photo.filename
            else "jpg"
        )
        file_name = f"pet_{pet_id}.{file_ext}"
        try:
            public_url = await asyncio.to_thread(
                _upload_photo, file_name, file_bytes, photo.content_type
            )
            async with database.pool.acquire() as conn:
                new_pet = await conn.fetchrow(
                    "UPDATE lost_pets SET photo_url = $1 WHERE id = $2 RETURNING *;",
                    public_url,
                    pet_id,
                )
        except Exception:
            logger.exception(f"Не удалось загрузить фото для pet_id={pet_id}")
            try:
                async with database.pool.acquire() as conn:
                    await conn.execute("DELETE FROM lost_pets WHERE id = $1;", pet_id)
            except asyncpg.PostgresError as db_err:
                logger.error(f"Не удалось откатить запись pet_id={pet_id}: {db_err}")
            raise HTTPException(
                status_code=500, detail="Не удалось сохранить фото, попробуйте позже"
            )

    return {"message": "Заявка добавлена", "data": dict(new_pet)}


@app.patch("/api/pets/{fur_id}")
async def update_fur(
    fur_id: int, data: FurUpdate, actor: dict = Depends(get_current_actor)
):
    async with database.pool.acquire() as conn:
        pet = await conn.fetchrow("SELECT * FROM lost_pets WHERE id = $1;", fur_id)
        if not pet:
            raise HTTPException(status_code=404, detail="Питомец не найден")

        if not actor["is_admin"]:
            if not actor["user"] or pet["user_id"] != actor["user"]["id"]:
                raise HTTPException(
                    status_code=403,
                    detail="Вы можете редактировать только свои объявления",
                )

        new_latitude = data.latitude if data.latitude is not None else pet["latitude"]
        new_longitude = (
            data.longitude if data.longitude is not None else pet["longitude"]
        )
        validate_coordinates(new_latitude, new_longitude)

        async with conn.transaction():
            updated_pet = await conn.fetchrow(
                """
                UPDATE lost_pets SET
                    name = COALESCE($1, name),
                    species = COALESCE($2, species),
                    breed = COALESCE($3, breed),
                    street = COALESCE($4, street),
                    latitude = COALESCE($5, latitude),
                    longitude = COALESCE($6, longitude),
                    comment = COALESCE($7, comment),
                    contact_email = COALESCE($8, contact_email),
                    contact_phone = COALESCE($9, contact_phone)
                WHERE id = $10
                RETURNING *;
                """,
                data.name,
                data.species,
                data.breed,
                data.street,
                data.latitude,
                data.longitude,
                data.comment,
                data.contact_email,
                data.contact_phone,
                fur_id,
            )

            if (
                updated_pet["status"] == "active"
                and updated_pet["moderation_status"] == "approved"
                and updated_pet["published_at"] is not None
                and updated_pet["latitude"] is not None
                and updated_pet["longitude"] is not None
            ):
                await start_after_publication(
                    updated_pet["id"],
                    updated_pet["latitude"],
                    updated_pet["longitude"],
                    updated_pet["published_at"],
                    connection=conn,
                )

    return {"message": "Объявление обновлено", "data": dict(updated_pet)}


@app.delete("/api/pets/{fur_id}")
async def dell_fur(fur_id: int, actor: dict = Depends(get_current_actor)):
    is_admin = actor["is_admin"]
    owner_id = actor["user"]["id"] if actor["user"] else None

    async with database.pool.acquire() as conn:
        pet = await conn.fetchrow(
            "SELECT id, user_id, photo_url FROM lost_pets WHERE id = $1;", fur_id
        )
        if pet is None:
            raise HTTPException(status_code=404, detail="Питомец с таким ID не найден")

        if not is_admin:
            if not actor["user"] or pet["user_id"] != owner_id:
                raise HTTPException(
                    status_code=403, detail="Вы можете удалять только свои объявления"
                )
        await conn.execute("DELETE FROM lost_pets WHERE id = $1;", fur_id)

    await delete_photo_from_storage(pet["photo_url"])
    return {"message": f"Животное с id={fur_id} и его фото удалены"}


@app.patch("/api/pets/{fur_id}/found")
async def mark_as_found(fur_id: int, actor: dict = Depends(get_current_actor)):
    async with database.pool.acquire() as conn, conn.transaction():
        pet = await conn.fetchrow(
            "SELECT * FROM lost_pets WHERE id = $1 FOR UPDATE;", fur_id
        )
        if not pet:
            raise HTTPException(
                status_code=404, detail="Животное с таким ID не найдено"
            )

        if not actor["is_admin"]:
            if not actor["user"] or pet["user_id"] != actor["user"]["id"]:
                raise HTTPException(
                    status_code=403,
                    detail="Закрыть поиск может только автор или администратор",
                )

        if pet["status"] != "active":
            raise HTTPException(
                status_code=409, detail="Животное уже помечено как найденное"
            )

        found_at = datetime.now(timezone.utc)
        await conn.execute(
            """
            INSERT INTO found_pet_archive (id, user_id, species, moderation_status, found_at)
            VALUES ($1, $2, $3, $4, $5)
            ON CONFLICT (id) DO NOTHING;
            """,
            pet["id"],
            pet["user_id"],
            pet["species"],
            pet["moderation_status"],
            found_at,
        )
        await conn.execute("DELETE FROM lost_pets WHERE id = $1;", fur_id)

    await delete_photo_from_storage(pet["photo_url"])
    return {
        "message": "Поиск закрыт, объявление удалено",
        "data": {**dict(pet), "status": "found", "found_at": found_at},
    }


@app.post("/api/pets/{fur_id}/report")
async def report_pet(fur_id: int, report: ReportCreate, request: Request):
    forwarded_for = request.headers.get("x-forwarded-for")
    client_ip = (
        forwarded_for.split(",")[0].strip()
        if forwarded_for
        else (request.client.host if request.client else "unknown")
    )

    count = 0
    async with database.pool.acquire() as conn, conn.transaction():
        pet = await conn.fetchrow("SELECT id FROM lost_pets WHERE id = $1;", fur_id)
        if not pet:
            raise HTTPException(status_code=404, detail="Объявление не найдено")

        already_reported = await conn.fetchval(
            "SELECT 1 FROM pet_reports WHERE pet_id = $1 AND reporter_ip = $2;",
            fur_id,
            client_ip,
        )
        if already_reported:
            raise HTTPException(
                status_code=409, detail="Вы уже отправляли жалобу на это объявление"
            )

        await conn.execute(
            "INSERT INTO pet_reports (pet_id, reason, reporter_ip) VALUES ($1, $2, $3);",
            fur_id,
            report.reason.strip(),
            client_ip,
        )
        count = await conn.fetchval(
            "SELECT COUNT(DISTINCT reporter_ip) FROM pet_reports WHERE pet_id = $1;",
            fur_id,
        )

        if count >= 3:
            await conn.execute(
                """
                UPDATE lost_pets
                SET moderation_status = 'pending',
                    moderation_reason = 'Скрыто по жалобам пользователей'
                WHERE id = $1;
                """,
                fur_id,
            )

    return {"message": "Жалоба принята", "reports_count": count}


@app.get("/login")
async def login_page(request: Request):
    return templates.TemplateResponse(request=request, name="login.html", context={})


@app.post("/login")
async def login(request: Request, username: str = Form(...), password: str = Form(...)):
    stored_password = USERS.get(username)
    if stored_password and hmac.compare_digest(stored_password, password):
        token = create_access_token(username, hours=2)
        response = RedirectResponse(url="/admin", status_code=303)
        response.set_cookie(
            key="access_token",
            value=token,
            httponly=True,
            secure=True,
            samesite="lax",
            max_age=7200,
        )
        return response
    else:
        return templates.TemplateResponse(
            request=request,
            name="login.html",
            context={"error": "Неверный логин или пароль"},
            status_code=401,
        )


@app.get("/logout")
async def logout():
    response = RedirectResponse(url="/login", status_code=303)
    response.delete_cookie("access_token")
    return response


@app.get("/admin")
async def admin_panel(request: Request, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        inf = await conn.fetch("SELECT * FROM lost_pets ORDER BY id DESC;")
    pets = [dict(row) for row in inf]
    stats = {
        "total": len(pets),
        "pending": sum(1 for p in pets if p["moderation_status"] == "pending"),
        "approved": sum(1 for p in pets if p["moderation_status"] == "approved"),
        "rejected": sum(1 for p in pets if p["moderation_status"] == "rejected"),
        "searching": sum(1 for p in pets if p["status"] == "active"),
    }
    return templates.TemplateResponse(
        request=request, name="admin.html", context={"pets": pets, "stats": stats}
    )


@app.post("/admin/delete/{fur_id}")
async def admin_delete_pet(fur_id: int, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        deleted_pet = await conn.fetchrow(
            "DELETE FROM lost_pets WHERE id = $1 RETURNING photo_url;", fur_id
        )
    if deleted_pet:
        await delete_photo_from_storage(deleted_pet["photo_url"])
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/found/{fur_id}")
async def admin_found_pet(fur_id: int, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        await conn.execute(
            "UPDATE lost_pets SET status = 'found', found_at = NOW() WHERE id = $1 AND status = 'active';",
            fur_id,
        )
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/activate/{fur_id}")
async def admin_activate_pet(fur_id: int, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn, conn.transaction():
        pet = await conn.fetchrow(
            "UPDATE lost_pets SET status = 'active', found_at = NULL, published_at = NOW() WHERE id = $1 RETURNING *;",
            fur_id,
        )

        if pet:
            await conn.execute("DELETE FROM push_campaigns WHERE pet_id = $1;", fur_id)
            await conn.execute("DELETE FROM push_recipients WHERE pet_id = $1;", fur_id)
            await conn.execute("DELETE FROM push_deliveries WHERE pet_id = $1;", fur_id)

            if (
                pet["moderation_status"] == "approved"
                and pet["latitude"] is not None
                and pet["longitude"] is not None
            ):
                await start_after_publication(
                    pet_id=pet["id"],
                    latitude=pet["latitude"],
                    longitude=pet["longitude"],
                    published_at=pet["published_at"],
                    connection=conn,
                )

    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/approve/{fur_id}")
async def admin_approve_pet(fur_id: int, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn, conn.transaction():
        pet = await conn.fetchrow(
            """
            UPDATE lost_pets
            SET moderation_status = 'approved',
                moderation_reason = NULL,
                published_at = COALESCE(published_at, NOW())
            WHERE id = $1
            RETURNING *;
            """,
            fur_id,
        )

        if pet and pet["latitude"] is not None and pet["longitude"] is not None:
            await start_after_publication(
                pet["id"],
                pet["latitude"],
                pet["longitude"],
                pet["published_at"],
                connection=conn,
            )

    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/reject/{fur_id}")
async def admin_reject_pet(fur_id: int, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        await conn.execute(
            "UPDATE lost_pets SET moderation_status = 'rejected', moderation_reason = 'Отклонено администратором' WHERE id = $1;",
            fur_id,
        )
    return RedirectResponse(url="/admin", status_code=303)


@app.get("/admin/bans")
async def admin_bans_page(request: Request, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT id, email, is_banned, ban_reason FROM fur_users ORDER BY id DESC;"
        )
    return templates.TemplateResponse(
        request=request,
        name="bans.html",
        context={"users": [dict(row) for row in rows]},
    )


@app.post("/admin/ban/{user_id}")
async def admin_ban_user(
    user_id: int,
    reason: str = Form(default="Нарушение правил сервиса"),
    admin: str = Depends(verify_admin_token),
):
    clean_reason = reason.strip()[:200] or "Нарушение правил сервиса"
    async with database.pool.acquire() as conn:
        await conn.execute(
            "UPDATE fur_users SET is_banned = TRUE, ban_reason = $2 WHERE id = $1;",
            user_id,
            clean_reason,
        )
    return RedirectResponse(url="/admin/bans", status_code=303)


@app.post("/admin/unban/{user_id}")
async def admin_unban_user(user_id: int, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        await conn.execute(
            "UPDATE fur_users SET is_banned = FALSE, ban_reason = NULL WHERE id = $1;",
            user_id,
        )
    return RedirectResponse(url="/admin/bans", status_code=303)


@app.post("/api/admin/process-push-jobs")
async def admin_process_push_jobs(admin: str = Depends(verify_admin_token)):
    await run_due_campaigns()
    return {"message": "Очередь push обработана"}
