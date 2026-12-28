import asyncio
import json
import os
from pathlib import Path

import requests
from pywebpush import WebPushException, webpush

from notifications import repository
from notifications.geo import select_nearby

BACKEND_DIR = Path(__file__).resolve().parent.parent
EXPO_PUSH_URL = "https://exp.host/--/api/v2/push/send"


def _private_key() -> str:
    value = os.getenv("VAPID_PRIVATE_KEY")
    if not value:
        raise RuntimeError("VAPID_PRIVATE_KEY is not set")

    if "BEGIN PRIVATE KEY" in value or "BEGIN EC PRIVATE KEY" in value:
        return value

    path = Path(value)
    if not path.is_absolute():
        path = BACKEND_DIR / path
    return str(path) if path.is_file() else value


def _send(subscription: dict, payload: str, claims_sub: str) -> None:
    webpush(
        subscription_info={
            "endpoint": subscription["endpoint"],
            "keys": {
                "p256dh": subscription["p256dh"],
                "auth": subscription["auth"],
            },
        },
        data=payload,
        vapid_private_key=_private_key(),
        vapid_claims={"sub": claims_sub},
        ttl=60,
        timeout=10,
    )


def _send_expo(token: str, message: dict) -> str:
    response = requests.post(
        EXPO_PUSH_URL,
        json=[{**message, "to": token}],
        headers={"Content-Type": "application/json"},
        timeout=10,
    )
    response.raise_for_status()
    receipt = response.json()["data"][0]
    if receipt.get("status") == "ok":
        return "ok"
    error = receipt.get("details", {}).get("error") or receipt.get("message") or "unknown"
    if error == "DeviceNotRegistered":
        return "unregistered"
    raise ValueError(f"Expo push error: {error}")


async def send_test_notification() -> dict:
    claims_sub = os.getenv("VAPID_CLAIMS_SUB")
    if not claims_sub:
        raise RuntimeError("VAPID_CLAIMS_SUB is not set")

    subscriptions = await repository.get_active_subscriptions()
    payload = json.dumps(
        {
            "title": "Питомец рядом",
            "body": "Тестовое Web Push уведомление",
            "url": "/web-push/?from=notification",
        }
    )
    report = {"total": len(subscriptions), "sent": 0, "removed": 0, "errors": []}

    for subscription in subscriptions:
        try:
            await asyncio.to_thread(_send, subscription, payload, claims_sub)
            report["sent"] += 1
        except WebPushException as error:
            status_code = (
                error.response.status_code if error.response is not None else None
            )
            if status_code in (404, 410):
                await repository.unsubscribe(subscription["endpoint"])
                report["removed"] += 1
            else:
                report["errors"].append(f"Push service error: {status_code or 'network'}")

    expo_tokens = await repository.get_active_expo_tokens()
    report["total"] += len(expo_tokens)
    for row in expo_tokens:
        try:
            status = await asyncio.to_thread(
                _send_expo,
                row["token"],
                {
                    "title": "Питомец рядом",
                    "body": "Тестовое уведомление",
                    "sound": "default",
                    "data": {"url": "/"},
                },
            )
            if status == "unregistered":
                await repository.unsubscribe_expo_token(row["token"])
                report["removed"] += 1
            else:
                report["sent"] += 1
        except (OSError, ValueError, KeyError):
            report["errors"].append("Expo push service error")

    return report


def _pet_summary(pet: dict | None) -> str:
    if not pet:
        return ""
    parts: list[str] = []
    species = (pet.get("species") or "").strip()
    name = (pet.get("name") or "").strip()
    if species or name:
        who = " ".join(p for p in (species, name) if p)
        parts.append(who)
    breed = (pet.get("breed") or "").strip()
    if breed:
        parts.append(f"порода: {breed}")
    street = (pet.get("street") or "").strip()
    if street:
        parts.append(street)
    return ", ".join(parts)


def _pet_image(pet: dict | None) -> str | None:
    if not pet:
        return None
    photo = (pet.get("photo_url") or "").strip()
    return photo if photo.startswith(("http://", "https://")) else None


async def send_announcement(pet_id: int, latitude: float, longitude: float,
                            title: str, body: str, radius_m: int = 1000,
                            stage: int = 1) -> dict:
    frontend_url = os.getenv("FRONTEND_URL", "").rstrip("/")
    if not await repository.pet_can_notify(pet_id):
        return {"selected": 0, "sent": 0, "skipped": 0, "failed": 0, "paused": True}

    url = f"{frontend_url}/#/pets/{pet_id}" if frontend_url else "/"
    pet = await repository.get_pet_push_info(pet_id)
    image = _pet_image(pet)
    summary = _pet_summary(pet)
    if summary:
        body = f"{body} {summary}"
    report = {"selected": 0, "sent": 0, "skipped": 0, "failed": 0}

    web_ready = (
        bool(frontend_url)
        and bool(os.getenv("VAPID_CLAIMS_SUB"))
        and bool(os.getenv("VAPID_PRIVATE_KEY"))
    )
    if web_ready:
        _private_key()
        base_subscriptions = await repository.get_active_subscriptions()
        credentials = {row["endpoint"]: row for row in base_subscriptions}
        candidates = list(base_subscriptions)
        for row in await repository.get_active_subscription_locations():
            base = credentials.get(row["endpoint"])
            if base is None:
                continue
            candidates.append({**base, "latitude": row["latitude"], "longitude": row["longitude"]})
        nearby = select_nearby(candidates, latitude, longitude, radius_m)
        unique: dict[str, dict] = {}
        for subscription in nearby:
            unique.setdefault(subscription["endpoint"], subscription)
        subscriptions = list(unique.values())
        report["selected"] += len(subscriptions)
        web_report = await send_to_recipients(pet_id, subscriptions, title, body, url, stage, image)
        for key in ("sent", "skipped", "failed"):
            report[key] += web_report.get(key, 0)
        if web_report.get("paused"):
            report["paused"] = True

    base_tokens = await repository.get_active_expo_tokens()
    token_credentials = {row["token"]: row for row in base_tokens}
    token_candidates = list(base_tokens)
    for row in await repository.get_active_expo_token_locations():
        base = token_credentials.get(row["token"])
        if base is None:
            continue
        token_candidates.append({**base, "latitude": row["latitude"], "longitude": row["longitude"]})
    token_nearby = select_nearby(token_candidates, latitude, longitude, radius_m)
    unique_tokens: dict[str, dict] = {}
    for row in token_nearby:
        unique_tokens.setdefault(row["token"], row)
    expo_recipients = list(unique_tokens.values())
    report["selected"] += len(expo_recipients)
    expo_report = await send_to_expo_recipients(pet_id, expo_recipients, title, body, url, stage, image)
    for key in ("sent", "skipped", "failed"):
        report[key] += expo_report.get(key, 0)
    if expo_report.get("paused"):
        report["paused"] = True

    return report


async def send_to_expo_recipients(pet_id: int, recipients: list[dict], title: str,
                                  body: str, url: str, stage: int = 1,
                                  image: str | None = None) -> dict:
    report = {"selected": len(recipients), "sent": 0, "skipped": 0, "failed": 0}
    message = {
        "title": title,
        "body": body,
        "sound": "default",
        "data": {"url": url, "petId": pet_id},
    }
    if image:
        message["richContent"] = {"image": image}
    for row in recipients:
        if not await repository.pet_can_notify(pet_id):
            report["paused"] = True
            break
        token = row["token"]
        if not await repository.reserve_delivery(pet_id, token, stage):
            report["skipped"] += 1
            continue
        try:
            state = await repository.expo_token_state(token)
            if not state["is_active"]:
                await repository.finish_delivery(pet_id, token, stage, "cancelled")
                report["skipped"] += 1
                continue
            if not await repository.pet_can_notify(pet_id):
                await repository.release_unsent_delivery(pet_id, token, stage)
                report["paused"] = True
                break
            status = await asyncio.to_thread(_send_expo, token, message)
            if status == "unregistered":
                await repository.unsubscribe_expo_token(token)
                await repository.finish_delivery(pet_id, token, stage, "failed")
                report["failed"] += 1
            else:
                await repository.finish_delivery(pet_id, token, stage, "sent")
                report["sent"] += 1
        except (OSError, ValueError, KeyError):
            await repository.finish_delivery(pet_id, token, stage, "failed")
            report["failed"] += 1
    return report


async def send_to_recipients(pet_id: int, recipients: list[dict], title: str,
                             body: str, url: str, stage: int = 1,
                             image: str | None = None) -> dict:
    report = {"selected": len(recipients), "sent": 0, "skipped": 0, "failed": 0}
    web_payload: dict = {"title": title, "body": body, "url": url, "petId": pet_id}
    if image:
        web_payload["image"] = image
    payload = json.dumps(web_payload)
    claims_sub = os.getenv("VAPID_CLAIMS_SUB")
    if not claims_sub:
        raise RuntimeError("VAPID_CLAIMS_SUB is not set")
    _private_key()
    for subscription in recipients:
        if not await repository.pet_can_notify(pet_id):
            report['paused'] = True
            break
        endpoint = subscription["endpoint"]
        if not await repository.reserve_delivery(pet_id, endpoint, stage):
            report["skipped"] += 1
            continue
        try:
            if not (await repository.subscription_state(endpoint))["is_active"]:
                await repository.finish_delivery(pet_id, endpoint, stage, "cancelled")
                report["skipped"] += 1
                continue
            if not await repository.pet_can_notify(pet_id):
                await repository.release_unsent_delivery(pet_id, endpoint, stage)
                report['paused'] = True
                break
            await asyncio.to_thread(_send, subscription, payload, claims_sub)
            await repository.finish_delivery(pet_id, endpoint, stage, "sent")
            report["sent"] += 1
        except WebPushException as error:
            if error.response is not None and error.response.status_code in (404, 410):
                await repository.unsubscribe(endpoint)
            await repository.finish_delivery(pet_id, endpoint, stage, "failed")
            report["failed"] += 1
        except (OSError, ValueError):
            await repository.finish_delivery(pet_id, endpoint, stage, "failed")
            report["failed"] += 1
    return report

