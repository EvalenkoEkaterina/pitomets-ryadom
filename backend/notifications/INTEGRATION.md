# Подписка на уведомления

На странице `/#/notifications` посетитель выбирает точку без регистрации. Браузер запрашивает разрешение после нажатия кнопки. Выбор новой точки вступает в силу после сохранения.

## Интерфейс

`frontend/src/api/notifications.ts` экспортирует:

- `getNotificationState()` — проверка браузерной подписки и её состояния в базе;
- `enableNotifications({latitude, longitude})` — разрешение → подписка → сохранение;
- `saveNotificationPoint({latitude, longitude})` — изменение сохранённой точки;
- `disableNotifications()` — отключение в базе и браузере;
- `pushSupported()` — доступность Web Push в безопасном контексте.

Локальный API задаётся через `VITE_API_URL=http://127.0.0.1:8000`. Запрос `GET /api/push/vapid-public-key` возвращает открытый ключ в поле `publicKey`. Закрытый ключ хранится на сервере.

## Запросы и ответы

Все тела — JSON. Секретные endpoint и ключи реальных подписок не сохранять в Git.

POST `/api/push/subscriptions` (201, повторный endpoint обновляется):

```json
{
  "endpoint":"https://fcm.googleapis.com/<browser-generated-endpoint>",
  "expirationTime":null,
  "keys":{"p256dh":"<from PushSubscription>","auth":"<from PushSubscription>"},
  "latitude":55.75,
  "longitude":37.62
}
```

Ответ: `{"message":"Subscription saved"}`. Координаты — обе или ни одной.
Широта [-90, 90], долгота [-180, 180], конечные числа в градусах WGS84.
Старые подписки без точки сохраняются, но не получают географическую рассылку.
POST без координат не стирает ранее выбранную точку.

POST `/api/push/subscriptions/state`:

```json
{"endpoint":"<browser endpoint>"}
```

Ответ: `{"is_active":true,"latitude":55.75,"longitude":37.62}`.
Для отсутствующей записи: `false`, `null`, `null`.
Endpoint служит идентификатором анонимной подписки; он передаётся в теле, не в URL.

PATCH `/api/push/subscriptions/location`:

```json
{"endpoint":"<browser endpoint>","latitude":55.76,"longitude":37.63}
```

Ответ: `{"message":"Location saved"}`; 404, если активной подписки нет.

DELETE `/api/push/subscriptions` с `{"endpoint":"<browser endpoint>"}`:
`{"message":"Subscription disabled","disabled":true}`.
Повторная отписка безопасна (`disabled:false`). Повторный POST снова активирует подписку.

## Переход к объявлению

[Service Worker](../../frontend/public/sw.js) работает на домене интерфейса. По нажатию на уведомление он открывает карточку по адресу `FRONTEND_URL/#/pets/123`, где 123 обозначает идентификатор объявления. Диагностическая страница `/web-push/` на сервере использует отдельную область регистрации.

[Настройка сервера](../WEB_PUSH.md) · [Порядок отправки](STAGES.md)
