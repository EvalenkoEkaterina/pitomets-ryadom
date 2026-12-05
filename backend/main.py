import asyncio
import hashlib
import hmac
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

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
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from supabase import Client, create_client

import database
from database import FurUpdate, ReportCreate, UserAuth
from notifications.router import router as notifications_router
from notifications.scheduler import (
    cancel_jobs,
    delete_jobs,
    pause_jobs,
    process_due_jobs,
    scheduler_loop,
    start_after_publication,
)
from notifications.schema import (
    CREATE_PUSH_ANNOUNCEMENT_JOBS_TABLE,
    CREATE_PUSH_SUBSCRIPTIONS_TABLE,
)

logger = logging.getLogger(__name__)

# --- НАСТРОЙКИ SUPABASE STORAGE ---

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
BUCKET_NAME = "pets"
MAX_PHOTO_SIZE = 5 * 1024 * 1024  # 5 МБ

supabase: Client | None = None
if SUPABASE_URL and SUPABASE_KEY:
    supabase = create_client(SUPABASE_URL, SUPABASE_KEY)
else:
    logger.warning(
        "ВНИМАНИЕ: SUPABASE_URL или SUPABASE_KEY не заданы. Загрузка фото не активна."
    )

# --- НАСТРОЙКИ БЕЗОПАСНОСТИ ---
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
] or ["http://localhost:8000"]


# --- ФУНКЦИИ ПАРОЛЕЙ И УДАЛЕНИЯ ФОТО ---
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
    """Неблокирующее удаление фото из Storage (сетевой вызов в отдельном потоке)."""
    if not photo_url or not supabase:
        return
    try:
        file_name = photo_url.split("/")[-1].split("?")[0]
        await asyncio.to_thread(
            lambda: supabase.storage.from_(BUCKET_NAME).remove([file_name])
        )
    except Exception as e:  # noqa: BLE001 — cleanup: любая ошибка Storage не должна ломать запрос
        logger.error(f"Не удалось удалить фото {photo_url} из Storage: {e}")


def validate_coordinates(latitude: float | None, longitude: float | None) -> None:
    """
    Разрешает отсутствие обеих координат. Запрещает только одну или выход за диапазон.
    Бросает HTTPException 422 — вызывать до сохранения объявления.
    """
    if (latitude is None) != (longitude is None):
        raise HTTPException(
            status_code=422,
            detail="Передайте обе координаты: latitude и longitude (или ни одной)",
        )
    if latitude is not None and not (-90 <= latitude <= 90):
        raise HTTPException(status_code=422, detail="Широта вне диапазона [-90, 90]")
    if longitude is not None and not (-180 <= longitude <= 180):
        raise HTTPException(status_code=422, detail="Долгота вне диапазона [-180, 180]")


# --- ФУНКЦИИ JWT ---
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


async def get_current_user(authorization: str | None = Header(default=None)) -> dict:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Требуется авторизация")
    token = authorization.split(" ", 1)[1]
    try:
        payload = jwt.decode(token, SECRET_KEY, algorithms=[ALGORITHM])
        sub = str(payload.get("sub"))
        if not sub.startswith("user:"):
            raise HTTPException(status_code=401, detail="Неверный тип токена")
        user_id = int(sub.split(":")[1])
        async with database.pool.acquire() as conn:
            user = await conn.fetchrow(
                "SELECT id, email FROM fur_users WHERE id = $1;", user_id
            )
        if not user:
            raise HTTPException(status_code=401, detail="Пользователь не найден")
        return dict(user)
    except HTTPException:
        raise
    except (jwt.PyJWTError, ValueError):
        raise HTTPException(status_code=401, detail="Неверный или истекший токен")


async def get_optional_user(
    authorization: str | None = Header(default=None),
) -> dict | None:
    if not authorization or not authorization.startswith("Bearer "):
        return None
    try:
        return await get_current_user(authorization)
    except HTTPException:
        return None


async def get_current_actor(
    authorization: str | None = Header(default=None),
    access_token: str | None = Cookie(default=None, alias="access_token"),
) -> dict:
    """
    Пропускает, если валиден хотя бы один из токенов:
    - cookie access_token (админ/менеджер)
    - Authorization: Bearer <user JWT>

    Возвращает {"is_admin": bool, "user": dict | None}.
    Иначе бросает 401.
    """
    is_admin = False
    user: dict | None = None

    if access_token:
        try:
            verify_admin_token(access_token)
            is_admin = True
        except HTTPException:
            pass

    if authorization and authorization.startswith("Bearer "):
        try:
            user = await get_current_user(authorization)
        except HTTPException:
            pass

    if not is_admin and not user:
        raise HTTPException(status_code=401, detail="Требуется авторизация")

    return {"is_admin": is_admin, "user": user}


async def cleanup_found_pets():
    """
    автоудаление животных (3 дня)
    проверка каждый час
    """
    while True:
        try:
            async with database.pool.acquire() as conn:
                deleted_rows = await conn.fetch("""
                    DELETE FROM lost_pets
                    WHERE status = 'found'
                      AND found_at < NOW() - INTERVAL '3 days'
                    RETURNING id, photo_url;
                """)
                if deleted_rows:
                    for row in deleted_rows:
                        await delete_photo_from_storage(row["photo_url"])
                        await delete_jobs(row["id"])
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
        await conn.execute(CREATE_PUSH_SUBSCRIPTIONS_TABLE)
        await conn.execute(CREATE_PUSH_ANNOUNCEMENT_JOBS_TABLE)

    cleanup_task = asyncio.create_task(cleanup_found_pets())

    scheduler_task: asyncio.Task | None = None
    if os.getenv("PUSH_SCHEDULER_ENABLED", "").strip() == "1":
        scheduler_task = asyncio.create_task(scheduler_loop())
        logger.info("Push scheduler запущен")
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


# --- ЗАЩИТА ДОКУМЕНТАЦИИ ---
@app.get("/openapi.json", include_in_schema=False)
async def get_openapi(admin: str = Depends(verify_admin_token)):
    return app.openapi()


@app.get("/docs", include_in_schema=False)
async def custom_swagger_ui_html(admin: str = Depends(verify_admin_token)):
    return get_swagger_ui_html(openapi_url="/openapi.json", title="API Docs")


app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ORIGINS,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(notifications_router)


# --- АВТОРИЗАЦИЯ ПОЛЬЗОВАТЕЛЕЙ ---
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
            "SELECT id, email, password_hash FROM fur_users WHERE email = $1;",
            data.email,
        )
    if not user or not verify_password(data.password, user["password_hash"]):
        raise HTTPException(status_code=401, detail="Неверный email или пароль")

    token = create_access_token(f"user:{user['id']}", hours=72)
    return {
        "access_token": token,
        "token_type": "bearer",
        "user": {"id": user["id"], "email": user["email"]},
    }


@app.get("/api/auth/me")
async def get_me(current_user: dict = Depends(get_current_user)):
    return current_user


@app.post("/api/auth/logout")
async def logout_user():
    return {"message": "Выход выполнен"}


# --- API ЭНДПОИНТЫ ---
@app.get("/api/pets")
async def get_all_pets(
    species: str | None = None,
    report_type: str | None = None,
    pet_status: str = Query(default="active", alias="status"),
    moderation_status: str = "approved",
):
    """
    Выдача только активных и одобренных животных (вид, тип)
    """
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
    query += " ORDER BY id DESC"

    async with database.pool.acquire() as conn:
        to_get = await conn.fetch(query, *params)
    return [dict(row) for row in to_get]


@app.get("/api/my-pets")
async def get_my_pets(current_user: dict = Depends(get_current_user)):
    """
    Выдача всех объявлений текущего пользователя
    """
    async with database.pool.acquire() as conn:
        rows = await conn.fetch(
            "SELECT * FROM lost_pets WHERE user_id = $1 ORDER BY id DESC;",
            current_user["id"],
        )
    return [dict(row) for row in rows]


@app.get("/api/species")
async def get_active_species():
    """
    Выдача списка видов активных животных в данный момент
    """
    async with database.pool.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT DISTINCT LOWER(species) AS species
            FROM lost_pets
            WHERE status = 'active' AND moderation_status = 'approved'
            ORDER BY species;
            """
        )
    return [row["species"] for row in rows]


@app.get("/api/pets/{fur_id}")
async def get_one_pet(fur_id: int):
    async with database.pool.acquire() as conn:
        pet = await conn.fetchrow("SELECT * FROM lost_pets WHERE id = $1;", fur_id)
    if pet is None:
        raise HTTPException(status_code=404, detail="Питомец не найден")
    return dict(pet)


@app.post("/api/pets", status_code=201)
async def create_fur(
    name: str | None = Form(default=None, max_length=100),
    species: str = Form(..., min_length=2, max_length=50),
    breed: str | None = Form(default=None, max_length=100),
    street: str = Form(..., min_length=2, max_length=100),
    latitude: float | None = Form(default=None),
    longitude: float | None = Form(default=None),
    report_type: str = Form(default="lost", pattern="^(lost|found)$"),
    comment: str = Form(..., min_length=1, max_length=2000),
    contact_email: str | None = Form(default=None, max_length=100),
    contact_phone: str | None = Form(default=None, max_length=100),
    photo: UploadFile | None = File(default=None),
    current_user: dict = Depends(get_current_user),  # <-- было get_optional_user
):
    # 1. Валидация: обе координаты или ни одной, диапазон.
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
    user_id = current_user["id"]  # <-- всегда есть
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

    # С фото → ждёт модерации. Без фото → сразу approved.
    initial_mod_status = "pending" if has_photo else "approved"

    # 2. Сохранение объявления и (если approved) постановка в очередь — одной транзакцией.
    async with database.pool.acquire() as conn, conn.transaction():
        new_pet = await conn.fetchrow(
            """
                INSERT INTO lost_pets (
                    user_id, name, species, breed, street, latitude, longitude,
                    report_type, comment, contact_email, contact_phone,
                    moderation_status, published_at
                )
                VALUES (
                    $1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12,
                    CASE WHEN $12 = 'approved' THEN NOW() ELSE NULL END
                )
                RETURNING *;
                """,
            user_id,
            name_val,
            clean_species,
            breed_val,
            street.strip(),
            latitude,
            longitude,
            report_type,
            comment.strip(),
            clean_email,
            clean_phone,
            initial_mod_status,
        )
        pet_id = new_pet["id"]

        if (
            initial_mod_status == "approved"
            and latitude is not None
            and longitude is not None
        ):
            await start_after_publication(
                pet_id,
                latitude,
                longitude,
                new_pet["published_at"],
                connection=conn,
            )

    # 3. Загрузка фото (вне транзакции). При ошибке — откат объявления.
    if has_photo:
        file_ext = (
            photo.filename.rsplit(".", 1)[-1].lower()
            if "." in photo.filename
            else "jpg"
        )
        file_name = f"pet_{pet_id}.{file_ext}"
        try:
            await asyncio.to_thread(
                lambda: supabase.storage.from_(BUCKET_NAME).upload(
                    path=file_name,
                    file=file_bytes,
                    file_options={"content-type": photo.content_type, "upsert": "true"},
                )
            )
            public_url = supabase.storage.from_(BUCKET_NAME).get_public_url(file_name)
            async with database.pool.acquire() as conn:
                new_pet = await conn.fetchrow(
                    "UPDATE lost_pets SET photo_url = $1 WHERE id = $2 RETURNING *;",
                    public_url,
                    pet_id,
                )
        except Exception as e:  # noqa: BLE001 — при любой ошибке Storage откатываем объявление
            logger.error(f"Не удалось загрузить фото для pet_id={pet_id}: {e}")
            try:
                async with database.pool.acquire() as conn:
                    await conn.execute("DELETE FROM lost_pets WHERE id = $1;", pet_id)
                await delete_jobs(pet_id)
            except asyncpg.PostgresError as db_err:
                logger.error(f"Не удалось откатить запись pet_id={pet_id}: {db_err}")
            raise HTTPException(
                status_code=500, detail="Не удалось сохранить фото, попробуйте позже"
            )

    return {"message": "Заявка добавлена", "data": dict(new_pet)}


@app.patch("/api/pets/{fur_id}")
async def update_fur(
    fur_id: int,
    data: FurUpdate,
    actor: dict = Depends(get_current_actor),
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

        # Итоговые координаты после COALESCE.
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
                updated_pet["moderation_status"] == "approved"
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
                    status_code=403,
                    detail="Вы можете удалять только свои объявления",
                )

        await conn.execute("DELETE FROM lost_pets WHERE id = $1;", fur_id)

    await delete_photo_from_storage(pet["photo_url"])
    await delete_jobs(fur_id)
    return {"message": f"Животное с id={fur_id} и его фото удалены"}


@app.patch("/api/pets/{fur_id}/found")
async def mark_as_found(
    fur_id: int,
    actor: dict = Depends(get_current_actor),
):
    """
    Обновление статуса животного на 'found' и фиксация времени находки
    (автор объявления или администратор).
    """
    async with database.pool.acquire() as conn:
        pet = await conn.fetchrow("SELECT * FROM lost_pets WHERE id = $1;", fur_id)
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

        updated_pet = await conn.fetchrow(
            "UPDATE lost_pets SET status = 'found', found_at = NOW() WHERE id = $1 AND status = 'active' RETURNING *;",
            fur_id,
        )

    if updated_pet is None:
        raise HTTPException(
            status_code=409, detail="Животное уже помечено как найденное"
        )

    await cancel_jobs(fur_id)
    return {"message": "Статус животного обновлён на found", "data": dict(updated_pet)}


@app.post("/api/pets/{fur_id}/report")
async def report_pet(fur_id: int, report: ReportCreate, request: Request):
    forwarded_for = request.headers.get("x-forwarded-for")
    if forwarded_for:
        client_ip = forwarded_for.split(",")[0].strip()
    elif request.client:
        client_ip = request.client.host
    else:
        client_ip = "unknown"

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
            await conn.execute(
                """
                UPDATE push_announcement_jobs
                SET status = 'paused',
                    last_error = 'Скрыто по жалобам пользователей',
                    updated_at = NOW()
                WHERE pet_id = $1 AND status IN ('pending', 'processing');
                """,
                fur_id,
            )

    return {"message": "Жалоба принята", "reports_count": count}


# --- ЭНДПОИНТЫ АВТОРИЗАЦИИ ---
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


# --- АДМИНКА ---
@app.get("/admin")
async def admin_panel(request: Request, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        inf = await conn.fetch("SELECT * FROM lost_pets ORDER BY id DESC;")
    return templates.TemplateResponse(
        request=request, name="admin.html", context={"pets": [dict(row) for row in inf]}
    )


@app.post("/admin/delete/{fur_id}")
async def admin_delete_pet(fur_id: int, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        deleted_pet = await conn.fetchrow(
            "DELETE FROM lost_pets WHERE id = $1 RETURNING photo_url;", fur_id
        )
    if deleted_pet:
        await delete_photo_from_storage(deleted_pet["photo_url"])
    await delete_jobs(fur_id)
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/found/{fur_id}")
async def admin_found_pet(fur_id: int, admin: str = Depends(verify_admin_token)):
    async with database.pool.acquire() as conn:
        await conn.execute(
            "UPDATE lost_pets SET status = 'found', found_at = NOW() WHERE id = $1 AND status = 'active';",
            fur_id,
        )
    await cancel_jobs(fur_id)
    return RedirectResponse(url="/admin", status_code=303)


@app.post("/admin/approve/{fur_id}")
async def admin_approve_pet(fur_id: int, admin: str = Depends(verify_admin_token)):
    """
    Одобрение и постановка в очередь push — в одной транзакции.
    published_at фиксируется один раз и не сбрасывается при повторном одобрении.
    """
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
    await pause_jobs(fur_id, reason="Отклонено администратором")
    return RedirectResponse(url="/admin", status_code=303)


# --- РУЧНОЙ ТРИГГЕР ПЛАНИРОВЩИКА (для админа) ---
@app.post("/api/admin/process-push-jobs")
async def admin_process_push_jobs(admin: str = Depends(verify_admin_token)):
    """
    Прогнать очередь вручную (например, после аварийного рестарта).
    Обычно не нужно: фоновый scheduler_loop крутится сам.
    """
    await process_due_jobs()
    return {"message": "Очередь push обработана"}
