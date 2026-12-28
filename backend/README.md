# Серверная часть «Питомец рядом»

FastAPI-сервер обслуживает каталог объявлений, учётные записи, жалобы, браузерные и мобильные push-подписки, геопространственный поиск совпадений, статистику, радар-уведомления и административную панель модерации. Для продакшена используется **Supabase** (PostgreSQL + Storage + REST API). Для локальной разработки можно поднять локальный PostgreSQL, но Supabase нужен в любом случае — без него не работает хранилище фото и воркер модерации `Holo_worker`.

Все команды ниже выполняются из папки `backend/`.

## Таблицы базы данных

| Таблица | Назначение и ключевые поля |
|---|---|
| `fur_users` | Учётные записи: `id`, `email` (уникальный), `password_hash`, `locations` (JSONB, до 6 точек радара), `is_banned`, `ban_reason` |
| `lost_pets` | Объявления: `id`, `user_id` → `fur_users`, `name`, `species`, `breed`, `street`, `latitude`/`longitude`, `report_type` (lost/found), `comment`, `contact_email`, `contact_phone`, `photo_url`, `status` (active/found), `moderation_status` (pending/approved/rejected), `moderation_reason`, `holo_llm_check`, `published_at`, `found_at` |
| `found_pet_archive` | Архив найденных питомцев: `id`, `user_id`, `species`, `moderation_status`, `found_at`. Автоочистка записей `status=found` через 3 дня после `found_at` фоновым таском |
| `pet_reports` | Жалобы на объявления: `pet_id` → `lost_pets`, `reason`, `reporter_ip` (защита от дублей по IP, авто-скрытие после 3 жалоб от разных IP) |
| `push_subscriptions` + `push_subscription_locations` | Web Push подписки браузера (endpoint, ключи p256dh/auth VAPID) и точки радара |
| `expo_push_tokens` + `expo_token_locations` | Expo push токены Android и точки радара, привязка к `user_id` |
| `push_campaigns`, `push_deliveries`, `push_recipients` | Кампании рассылки по объявлениям, история доставок по этапам, уникальные получатели (один раз на объявление независимо от этапа) |

**Связи между таблицами:** один пользователь (`fur_users`) может создать несколько объявлений (`lost_pets.user_id`); на каждое объявление может быть подано несколько жалоб (`pet_reports.pet_id`); при закрытии поиска запись переносится из `lost_pets` в `found_pet_archive` с сохранением ключевых полей.

При старте приложение **дополняет схему**: добавляет недостающие колонки в `lost_pets`/`fur_users` и создаёт таблицы `found_pet_archive` и `push_*` через `CREATE TABLE IF NOT EXISTS`. Базовые таблицы `lost_pets`, `fur_users` и `pet_reports` нужно создать заранее (например, через Supabase SQL editor).

## Ключевые возможности API

### Авторизация
- `POST /api/auth/register / POST /api/auth/login — регистрация и вход по email+password. Пароль хранится как password_hash (PBKDF2-HMAC-SHA256, 100 000 итераций, random salt); успешный вход выдаёт JWT (HS256, срок 72 ч) в формате Bearer.
- `GET /api/auth/me` — текущий пользователь
- `GET/PUT /api/auth/locations` — управление до 6 точками радара пользователя (JSONB); координаты валидируются: широта [-90, 90], долгота [-180, 180], нужно передавать обе или ни одной
- Админ-панель использует отдельные JWT в cookie (срок 2 ч) через `/login` → `/admin`

### Каталог и фильтры
- `GET /api/pets` — каталог с фильтрами: `species`, `report_type` (lost/found), `status` (active/found, по умолчанию active), `moderation_status` (по умолчанию approved), `time_filter` (hour/day/week/month)
- `GET /api/my-pets` — собственные объявления авторизованного пользователя
- `GET /api/species`, `GET /api/breeds?species=` — динамические справочники, собираются из одобренных активных объявлений
- `GET /api/stats` — статистика: найденные (found + архив), активные, активные радары (web + mobile)
- `GET /api/pets/{id}` — одно объявление

### Геопространственный поиск
- `GET /api/pets/{id}/matches` — поиск похожих объявлений в радиусе **10 км** по формуле **Haversine** (вычисляется прямо в SQL, радиус Земли 6371 км). Фильтры: противоположный `report_type` (lost ↔ found), тот же `species`, только одобренные активные записи с координатами. Сортировка по расстоянию, лимит 5 результатов
- Автоподстановка улицы по координатам через **Nominatim / OpenStreetMap** (reverse geocoding, `accept-language=ru`) при создании объявления, если улица не указана; на бэкенде это fallback к выбору на карте на фронтенде

### Управление объявлениями
- `POST /api/pets` — создание (multipart: фото + поля). Обязательны `species` и хотя бы один контакт (`contact_email` или `contact_phone`); координаты валидируются как при сохранении локаций
- `PATCH /api/pets/{id}` — обновление (владелец или admin)
- `DELETE /api/pets/{id}` — удаление с удалением фото из Storage (владелец или admin)
- `PATCH /api/pets/{id}/found` — закрытие поиска (владелец или admin): в транзакции запись архивируется в `found_pet_archive`, удаляется из `lost_pets`, фото удаляется из Storage
- `POST /api/pets/{id}/report` — жалоба: защита от дублей по `reporter_ip` (повторная жалоба с того же IP → 409); при ≥3 жалобах от разных IP объявление автоматически скрывается (`moderation_status=pending`, причина «Скрыто по жалобам пользователей»)

### Push-уведомления (радар)
- Этапы расширения радиуса после публикации одобренного объявления:
  - **1 км** (1000 м) — сразу после публикации (этап 1)
  - **3 км** (3000 м) — через 30 минут (этап 2)
  - **5 км** (5000 м) — через 2 часа (этап 3)
  - **10 км** (10000 м) — через 6 часов (этап 4, максимум)
- Режим работы планировщика: при `PUSH_SCHEDULER_ENABLED=1` обработчик запускается вместе с FastAPI и делает паузу 30 секунд между проверками очереди. Одну и ту же подписку повторно на следующих этапах не оповещают (`push_recipients`). Подробнее — в `WEB_PUSH.md`.
- Каналы: **Web Push** (VAPID, браузеры) и **Expo Push** (Android)
- Эндпоинты подписок:
  - `GET /api/push/vapid-public-key` — публичный VAPID ключ
  - `POST /api/push/subscriptions` — подписка браузера
  - `POST /api/push/expo-tokens` / `POST /api/push/expo-tokens/remove` — регистрация/удаление Expo токена
  - `PATCH /api/push/subscriptions/location`, `DELETE /api/push/subscriptions/locations` — управление точками радара
  - `POST /api/push/send-test`, `POST /api/push/send-announcement` — тестовые отправки (по `PUSH_TEST_TOKEN`)
- Геопространственная фильтрация получателей на Python (Haversine, `select_nearby`)

### Администрирование (`/admin`, JWT-cookie)
- `POST /admin/approve/{id}` — одобрение: `moderation_status=approved`, очистка причины, `published_at` заполняется, если ещё не был; при наличии координат автоматически запускается push-кампания
- `POST /admin/reject/{id}` — отклонение: `moderation_status=rejected` с причиной «Отклонено администратором»
- `POST /admin/activate/{id}` — реактивация: `status=active`, сброс `found_at`, обновление `published_at`, удаление push-кампаний/получателей/доставок и перезапуск радара (если объявление одобрено и есть координаты)
- `POST /admin/found/{id}` — отметка найденным: `status=found`, `found_at=NOW()`
- `POST /admin/delete/{id}` — удаление с фото
- `POST /api/admin/process-push-jobs` — ручной триггер обработки очереди push-задач

#### Баны пользователей
- `GET /admin/bans` — страница со списком всех пользователей: id, email, статус бана, причина
- `POST /admin/ban/{user_id}` — блокировка аккаунта: устанавливает `is_banned=TRUE` и `ban_reason` (форм-поле `reason`, по умолчанию «Нарушение правил сервиса», максимум 200 символов)
- `POST /admin/unban/{user_id}` — разблокировка: `is_banned=FALSE`, `ban_reason=NULL`

Эффект бана:
- При входе (`POST /api/auth/login`) заблокированный пользователь получает **403** с причиной бана
- При любом авторизованном запросе проверка `is_banned` выполняется заново по БД, поэтому блокировка действует сразу, даже для уже выданных JWT (ответ **403 «Аккаунт заблокирован администратором»**)

## Первый запуск (локальная разработка)

```bash
python3.12 -m venv .venv
source .venv/bin/activate
cd backend
python -m pip install -r requirements.txt
cp .env.example .env
```

Ключевые переменные в `backend/.env`:

| Параметр | Значение для разработки |
|---|---|
| `DATABASE_URL` | `postgresql://USER:PASSWORD@127.0.0.1:5432/pet_finder` (или Supabase connection string) |
| `SECRET_KEY` | `python -c "import secrets; print(secrets.token_urlsafe(48))"` |
| `ADMIN_USERNAME`, `ADMIN_PASSWORD` | Логин и пароль локального администратора |
| `CORS_ORIGINS` | `http://localhost:5173` (адрес Vite без слеша) |
| `FRONTEND_URL` | Адрес сайта для уведомлений, например `http://localhost:5173` |
| `SUPABASE_URL`, `SUPABASE_KEY` | Нужны для загрузки фото в Storage |
| `PUSH_TEST_TOKEN` | Токен для тестовых push-отправок |

При прямом подключении к локальной базе без TLS: `DATABASE_SSL=0`, `DATABASE_USE_POOLER=0`. Для первого запуска `PUSH_SCHEDULER_ENABLED=0`.

```bash
python -m uvicorn main:app --reload
```

Откройте http://127.0.0.1:8000/api/pets — пустой массив означает, что API доступен.

## Фотографии и модерация

- Бакет `pets` в Supabase Storage, ограничение **5 МБ** на фото (превышение → 413), принимаются только `image/*`
- Фото сохраняется под именем `pet_{id}.{ext}` и получает публичный URL; при ошибке загрузки запись объявления откатывается (удаляется из БД)
- Объявление **без фото** сразу получает `moderation_status=approved` и `published_at=NOW()`
- Объявление **с фото** получает `pending` — появляется в каталоге после одобрения модератором (`/admin`) или воркером `Holo_worker`
- Панель администратора: `/login` → `/admin` (требует HTTPS для session cookie)

## Модули модерации (GigaChat и Holo_worker)

- **GigaChat** (`moderation/`, `image_moderation/`): модули проверки текста и изображений запускаются отдельно, не встроены в основной цикл веб-сервера
- **Holo_worker** (`Holo_worker/`): автономный фоновый сервис на базе локальной модели **SigLIP 2** для автоматической классификации вида/породы по фото (подробности ниже)

## Деплой на Render

- **Root Directory:** `backend`
- Сборка: `python -m pip install -r requirements.txt`
- Запуск: `uvicorn main:app --host 0.0.0.0 --port $PORT`
- Секреты — через переменные окружения сервиса. В `CORS_ORIGINS` и `FRONTEND_URL` укажите опубликованный адрес интерфейса

---

# Holo_worker — автономный воркер модерации изображений (SigLIP 2)

Локальный фоновый сервис для автоматической проверки фотографий в объявлениях о пропавших питомцах. Работает автономно через Supabase REST API, независимо от веб-сервера на Render.

## Как это работает

1. **Опрос очереди:** каждые 5 секунд воркер запрашивает из таблицы `lost_pets` в Supabase заявки со статусом `moderation_status=pending`, у которых есть `photo_url` и `holo_llm_check IS NULL` (лимит 5 за итерацию)
2. **Двухэтапный каскад** (`google/siglip2-so400m-patch14-384`, float32, CUDA/CPU):
   - **Этап 1 (роутер):** определяет базовую категорию (fox, dog, cat, bird, fish, reptile, small_mammal, other) либо отклоняет фото без животных (`other` → `rejected`)
   - **Этап 2 (детализация):** уточняет породу/вид по словарю `labels_config.py` (собаки ~80 пород, кошки ~30, птицы, рыбы, рептилии, мелкие млекопитающие, лисы), фильтрует диких животных (`WILD_LABELS`) и сверяет результат с данными, указанными пользователем (нечёткое совпадение по топ-3 породам)
3. **Решение:**
   - `approved` — животное подтверждено; если пользователь не указал породу/вид, воркер заполняет их автоматически
   - `pending` — низкая уверенность (<1%), дикое животное или конфликт фото с текстом пользователя → заявка остаётся модератору с `moderation_reason`
   - `rejected` — на фото нет животного

Результат записывается в Supabase: `moderation_status`, `moderation_reason`, `holo_llm_check` (вердикт с процентами), а также `species`/`breed`, если они не были заполнены. При ошибке воркер записывает `holo_llm_check = "error: ..."` для последующей диагностики.

## Локальный запуск

Воркер использует PyTorch и локальные веса SigLIP 2 (CUDA при наличии GPU, иначе CPU). Зависимости вынесены в отдельный файл, чтобы не утяжелять сборку FastAPI-сервера на Render.

```bash
pip install -r Holo_worker/requirements.txt
```

В `.env` укажите ключи Supabase (service role):

```env
SUPABASE_URL=https://your-project.supabase.co
SUPABASE_SERVICE_KEY=your_service_role_key
```

Запуск (из папки `backend/`):

```bash
python Holo_worker/worker.py
```
