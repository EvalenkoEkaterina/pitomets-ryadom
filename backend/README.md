# Серверная часть «Питомца рядом»

Запускайте команды из корня репозитория. Нужны Python 3.12 и PostgreSQL.

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
cp backend/.env.example backend/.env
```

Создайте тестовую PostgreSQL и заполните `DATABASE_URL`, `SECRET_KEY`, `ADMIN_USERNAME`, `ADMIN_PASSWORD`. Для браузерных запросов добавьте адрес фронтенда в `CORS_ORIGINS`. При старте сервер создаёт недостающие таблицы и поля. Существующие объявления без статуса модерации можно проверить в админке.

```bash
python -m uvicorn main:app --app-dir backend --reload
```

Вход в админку доступен через `/login` на HTTPS-стенде. Для фото задайте `SUPABASE_URL` и `SUPABASE_KEY` на сервере и настройте бакет `pets` в Supabase Storage. Объявление с фото ожидает ручного одобрения. Для поэтапного push настройте `PUSH_SCHEDULER_ENABLED=1`, VAPID и `FRONTEND_URL`. [Подробности о планировщике](notifications/STAGES.md).

На Render используйте `python -m pip install -r requirements.txt` для сборки и `uvicorn main:app --app-dir backend --host 0.0.0.0 --port $PORT` для запуска из корня. Значения секретов задаются в настройках сервиса.
