# Copyright (c) 2026 HOLO (GitHub: @Holo-C0de, ORCID: 0009-0008-7071-6166).
# All rights reserved.

import asyncio
import io
import logging
import os
from datetime import datetime, timezone

import httpx
import torch
import torch.nn.functional as F

os.environ["DISABLE_SAFETENSORS_CONVERSION"] = "1"
os.environ["HF_HUB_DISABLE_SYMLINKS_WARNING"] = "1"

from dotenv import load_dotenv
from labels_config import BASE_CLASSES, DETAIL_LABELS, WILD_LABELS
from PIL import Image
from transformers import AutoModel, AutoProcessor

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
)
logger = logging.getLogger("holo_worker")

load_dotenv()
SUPABASE_URL = (os.getenv("SUPABASE_URL") or "").rstrip("/")
SUPABASE_SERVICE_KEY = os.getenv("SUPABASE_SERVICE_KEY") or ""


if not SUPABASE_URL or not SUPABASE_SERVICE_KEY:
    logger.critical("Не заданы SUPABASE_URL или SUPABASE_SERVICE_KEY в .env!")
    raise SystemExit(1)

SUPABASE_HEADERS = {
    "apikey": SUPABASE_SERVICE_KEY,
    "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
    "Content-Type": "application/json",
    "Prefer": "return=minimal",
}


RU_SPECIES = {
    "fox": "лиса",
    "dog": "собака",
    "cat": "кошка",
    "bird": "птица",
    "fish": "аквариумная рыбка",
    "reptile": "рептилия",
    "small_mammal": "мелкий питомец",
}


MODEL_NAME = "google/siglip2-so400m-patch14-384"
device = "cuda" if torch.cuda.is_available() else "cpu"

logger.info(f"Загрузка SigLIP 2 ({MODEL_NAME}) на {device} (float32)...")
clip_processor = AutoProcessor.from_pretrained(MODEL_NAME)
clip_model = AutoModel.from_pretrained(MODEL_NAME, dtype=torch.float32).to(device)
clip_model.eval()
logger.info("SigLIP 2 успешно загружен!")


TEXT_TEMPLATE = "this is a photo of {}."
TEXT_BATCH_SIZE = 16


def _strip_photo_prefix(label: str) -> str:
    """Убирает дублирующий префикс 'a photo of ' из метки, чтобы
    шаблон TEXT_TEMPLATE не давал конструкций вида
    'this is a photo of a photo of ...'."""
    prefix = "a photo of "
    if label.lower().startswith(prefix):
        return label[len(prefix):]
    return label


def _extract_pooled(out) -> torch.Tensor:
    """Достаёт pooler_output из BaseModelOutputWithPooling (или кортежа
    при use_return_dict=False)."""
    pooled = getattr(out, "pooler_output", None)
    if pooled is not None:
        return pooled
    if isinstance(out, (tuple, list)):
        if len(out) > 1 and out[1] is not None:
            return out[1]
    raise TypeError(f"Не удалось извлечь pooler_output из {type(out).__name__}")


def _apply_projection(features: torch.Tensor, kind: str) -> torch.Tensor:
    if kind == "text":
        proj = getattr(clip_model, "text_projection", None)
        if proj is None:
            proj = getattr(
                getattr(clip_model, "text_model", None), "text_projection", None
            )
    else:
        proj = getattr(clip_model, "visual_projection", None)
        if proj is None:
            proj = getattr(
                getattr(clip_model, "vision_model", None), "visual_projection", None
            )
    return proj(features) if proj is not None else features


def _encode_text_batch(texts: list[str]) -> torch.Tensor:
    inputs = clip_processor(
        text=texts,
        padding="max_length",
        max_length=64,
        truncation=True,
        return_tensors="pt",
    ).to(device)
    with torch.no_grad():
        text_outputs = clip_model.text_model(**inputs)
    pooled = _extract_pooled(text_outputs)
    text_features = _apply_projection(pooled, "text")
    return F.normalize(text_features, p=2, dim=-1)


def encode_texts(labels: list[str]) -> torch.Tensor:
    """Батчами по TEXT_BATCH_SIZE прогоняет метки с шаблоном TEXT_TEMPLATE
    и возвращает L2-нормализованные текстовые эмбеддинги формы (N, D)
    на device модели."""
    texts = [TEXT_TEMPLATE.format(_strip_photo_prefix(lbl)).lower() for lbl in labels]
    chunks: list[torch.Tensor] = []
    for i in range(0, len(texts), TEXT_BATCH_SIZE):
        chunks.append(_encode_text_batch(texts[i:i + TEXT_BATCH_SIZE]))
    return torch.cat(chunks, dim=0)


logger.info("Предвычисление текстовых эмбеддингов SigLIP 2...")
BASE_LABELS_LIST = list(BASE_CLASSES.keys())
BASE_TEXT_FEATURES = encode_texts(BASE_LABELS_LIST)

DETAIL_TEXT_FEATURES: dict[str, tuple[list[str], torch.Tensor]] = {}
for _category, _labels_dict in DETAIL_LABELS.items():
    _labels_list = list(_labels_dict.keys())
    DETAIL_TEXT_FEATURES[_category] = (
        _labels_list,
        encode_texts(_labels_list),
    )

logger.info(
    "Текстовые эмбеддинги готовы: "
    f"base={len(BASE_LABELS_LIST)}, "
    f"detail={ {k: len(v[0]) for k, v in DETAIL_TEXT_FEATURES.items()} }"
)


SPECIES_SYNONYMS = {
    "попугай": {"bird", "птица"},
    "корелла": {"bird", "птица"},
    "волнистый попугай": {"bird", "птица"},
    "канарейка": {"bird", "птица"},
    "амадина": {"bird", "птица"},
    "птица": {"bird", "птица"},
    "пёс": {"dog", "собака"},
    "пес": {"dog", "собака"},
    "щенок": {"dog", "собака"},
    "собака": {"dog", "собака"},
    "кот": {"cat", "кошка"},
    "кошка": {"cat", "кошка"},
    "котёнок": {"cat", "кошка"},
    "кролик": {"small_mammal", "мелкий питомец"},
    "хомяк": {"small_mammal", "мелкий питомец"},
    "крыса": {"small_mammal", "мелкий питомец"},
    "морская свинка": {"small_mammal", "мелкий питомец"},
    "хорёк": {"small_mammal", "мелкий питомец"},
    "шиншилла": {"small_mammal", "мелкий питомец"},
    "рыбка": {"fish", "аквариумная рыбка"},
    "рыба": {"fish", "аквариумная рыбка"},
    "змея": {"reptile", "рептилия"},
    "ящерица": {"reptile", "рептилия"},
    "черепаха": {"reptile", "рептилия"},
    "лиса": {"fox", "лиса"},
}

BASE_MIN_SCORE = 0.003
DETAIL_MIN_SCORE = 0.01
TOP3_MIN_SCORE = 0.01
BREED_MISMATCH_CONFIDENCE = 0.15

BREED_PLACEHOLDERS = {
    "string",
    "none",
    "null",
    "н/д",
    "нет",
    "-",
    "--",
    "unknown",
    "n/a",
}

MAX_DOWNLOAD_BYTES = 10 * 1024 * 1024
MAX_IMAGE_SIZE = (1024, 1024)


def _norm(value: str | None) -> str:
    """Нормализация ввода: нижний регистр, без лишних пробелов/пунктуации, ё -> е."""
    if not value:
        return ""
    value = value.strip().lower().replace("ё", "е")
    return "".join(ch if ch.isalnum() or ch.isspace() else " " for ch in value).strip()


def _species_key(value: str | None) -> str | None:
    """Приводит значение вида (из БД или от ИИ) к английскому ключу категории."""
    v = _norm(value)
    if not v:
        return None

    if v in RU_SPECIES:
        return v

    for key, ru in RU_SPECIES.items():
        if v == _norm(ru):
            return key

    for name, allowed in SPECIES_SYNONYMS.items():
        n = _norm(name)
        if n and (n == v or n in v.split()):
            for a in allowed:
                if a in RU_SPECIES:
                    return a
    return None


def _is_placeholder_breed(value: str | None) -> bool:
    """True, если поле породы пустое (None/'') или содержит заглушку."""
    n = _norm(value)
    return not n or n in BREED_PLACEHOLDERS


def _user_species_matches(
    user_species: str, ai_species: str | None, ai_breed: str | None
) -> bool:
    """Сверка вида (см. исходную логику — поведение сохранено)."""
    u_key = _species_key(user_species)
    u = _norm(user_species)
    if not u:
        return True

    ai_key = _species_key(ai_species)

    if u_key and ai_key:
        return u_key == ai_key

    ai_texts = _norm(ai_species) + " " + _norm(ai_breed)
    if u in ai_texts:
        return True

    for name, allowed in SPECIES_SYNONYMS.items():
        k = _norm(name)
        if k and (k == u or k in u.split()):
            ai_norm = _norm(ai_species)
            for a in allowed:
                a_norm = _norm(a)
                if a_norm and (a_norm in ai_norm or ai_norm in a_norm):
                    return True
    return False


def _breed_matches(user_breed: str, ai_breed: str | None) -> bool:
    """Нечёткая сверка породы: вхождение подстроки в обе стороны (по словам)."""
    u = _norm(user_breed)
    a = _norm(ai_breed)
    if not u or not a:
        return True
    if u in a or a in u:
        return True
    return bool(set(u.split()) & set(a.split()))


def _image_features_from_pil(image: Image.Image) -> torch.Tensor:
    """Единственный прогон картинки через модель. Возвращает нормализованный
    эмбеддинг формы (1, D)."""
    inputs = clip_processor(images=image, return_tensors="pt").to(device)
    with torch.no_grad():
        vision_outputs = clip_model.vision_model(pixel_values=inputs["pixel_values"])
    pooled = _extract_pooled(vision_outputs)
    image_features = _apply_projection(pooled, "image")
    return F.normalize(image_features, p=2, dim=-1)


def _probs_for(
    image_features: torch.Tensor, text_features: torch.Tensor
) -> torch.Tensor:
    with torch.no_grad():
        logits = image_features @ text_features.T
        logits = logits * clip_model.logit_scale.exp() + clip_model.logit_bias
        probs = torch.sigmoid(logits)[0]
    return probs.cpu()


def _ranked_results(labels_list: list[str], probs: torch.Tensor) -> list[dict]:
    """Приводит к формату [{label, score}], отсортированному по убыванию score.
    score — сырое значение [0.0, 1.0], без округления."""
    values = probs.tolist()
    pairs = sorted(zip(labels_list, values), key=lambda p: p[1], reverse=True)
    return [{"label": lbl, "score": sc} for lbl, sc in pairs]


def analyze_image_cascade(
    image_bytes: bytes, user_breed: str = ""
) -> tuple[str, str, str | None, str | None, str | None, str]:
    """Возвращает (verdict, status, reason, ai_species_ru, ai_breed_ru, category)."""
    image = Image.open(io.BytesIO(image_bytes))
    image.thumbnail(MAX_IMAGE_SIZE)
    image = image.convert("RGB")

    image_features = _image_features_from_pil(image)

    def _log_top(results, stage: str, labels_map: dict):
        top3 = ", ".join(
            f"{labels_map.get(r['label'], r['label'])}={round(r['score'] * 100)}%"
            for r in results[:3]
        )
        logger.info(f"{stage}: топ-3 -> {top3}")

    base_probs = _probs_for(image_features, BASE_TEXT_FEATURES)
    base_results = _ranked_results(BASE_LABELS_LIST, base_probs)
    _log_top(base_results, "Этап 1 (роутер)", BASE_CLASSES)

    top_base = base_results[0]
    category = BASE_CLASSES[top_base["label"]]
    top_base_score_raw = top_base["score"]
    base_score = round(top_base_score_raw * 100)

    if category == "other" or top_base_score_raw < BASE_MIN_SCORE:
        return (
            f"other (не животное, {base_score}%)",
            "rejected",
            "На фото не обнаружено животное",
            None,
            None,
            category,
        )

    ru_species = RU_SPECIES.get(category, category)

    if category == "cat":
        labels_dict = DETAIL_LABELS.get(category, {})
        ai_breed_ru = None
        if labels_dict and category in DETAIL_TEXT_FEATURES:
            labels_list, text_features = DETAIL_TEXT_FEATURES[category]
            probs = _probs_for(image_features, text_features)
            detail_results = _ranked_results(labels_list, probs)
            _log_top(detail_results, "Этап 2 (кошки)", labels_dict)
            top_detail = detail_results[0]
            ai_breed_ru = labels_dict[top_detail["label"]]
            if top_detail["score"] < DETAIL_MIN_SCORE:
                ai_breed_ru = None
        if ai_breed_ru and ai_breed_ru in WILD_LABELS:
            return (
                f"cat: {ai_breed_ru}",
                "pending",
                "Возможно, на фото дикое животное",
                ru_species,
                ai_breed_ru,
                category,
            )
        return (
            f"cat ({base_score}%)",
            "approved",
            None,
            ru_species,
            ai_breed_ru,
            category,
        )

    if category not in DETAIL_TEXT_FEATURES:
        return (
            f"{category} ({base_score}%)",
            "approved",
            None,
            ru_species,
            None,
            category,
        )

    labels_list, text_features = DETAIL_TEXT_FEATURES[category]
    labels_dict = DETAIL_LABELS[category]
    probs = _probs_for(image_features, text_features)
    detail_results = _ranked_results(labels_list, probs)

    _log_top(detail_results, f"Этап 2 ({category})", labels_dict)
    top_detail = detail_results[0]
    ru_name = labels_dict[top_detail["label"]]
    top_detail_score_raw = top_detail["score"]
    detail_score = round(top_detail_score_raw * 100)

    if top_detail_score_raw < DETAIL_MIN_SCORE:
        return (
            f"{category}: возможно {ru_name} ({detail_score}%)",
            "pending",
            "Низкая уверенность ИИ, требуется проверка",
            ru_species,
            None,
            category,
        )

    if ru_name in WILD_LABELS:
        return (
            f"{category}: {ru_name} ({detail_score}%)",
            "pending",
            "Возможно, на фото дикое животное",
            ru_species,
            ru_name,
            category,
        )

    if not _is_placeholder_breed(user_breed):
        top3_breeds = [
            labels_dict[r["label"]]
            for r in detail_results[:3]
            if r["score"] >= TOP3_MIN_SCORE
        ]
        if any(_breed_matches(user_breed, b) for b in top3_breeds):
            pass
        elif top_detail_score_raw > BREED_MISMATCH_CONFIDENCE:
            return (
                f"{category}: {ru_name} ({detail_score}%)",
                "pending",
                (
                    f"Несоответствие указанной породы и фото: указано "
                    f"'{user_breed}', ИИ определил '{ru_name}'"
                ),
                ru_species,
                ru_name,
                category,
            )

    return (
        f"{category}: {ru_name} ({detail_score}%)",
        "approved",
        None,
        ru_species,
        ru_name,
        category,
    )


async def download_photo(client: httpx.AsyncClient, pet: dict) -> bytes:
    photo_url = pet["photo_url"]
    logger.info(f"Заявка #{pet['id']}: скачиваю фото {photo_url}")
    img_resp = await client.get(photo_url, timeout=20.0)
    img_resp.raise_for_status()
    content_length = img_resp.headers.get("Content-Length")
    if content_length and int(content_length) > MAX_DOWNLOAD_BYTES:
        raise ValueError(f"Фото превышает лимит {MAX_DOWNLOAD_BYTES} байт")
    if len(img_resp.content) > MAX_DOWNLOAD_BYTES:
        raise ValueError(f"Фото превышает лимит {MAX_DOWNLOAD_BYTES} байт")
    return img_resp.content


async def handle_pet_error(client: httpx.AsyncClient, pet_id: int, error: Exception):
    logger.error(f"Ошибка при проверке заявки #{pet_id}: {error}")
    try:
        await client.patch(
            f"{SUPABASE_URL}/rest/v1/lost_pets",
            headers=SUPABASE_HEADERS,
            params={
                "id": f"eq.{pet_id}",
                "moderation_status": "eq.pending",
                "holo_llm_check": "is.null",
            },
            json={"holo_llm_check": f"error: {type(error).__name__}: {error}"[:1000]},
            timeout=15.0,
        )
    except Exception as db_err:
        logger.error(f"Не удалось записать ошибку для заявки #{pet_id}: {db_err}")


async def start_push_campaign(client: httpx.AsyncClient, pet: dict, published_at: str):
    latitude = pet.get("latitude")
    longitude = pet.get("longitude")
    if latitude is None or longitude is None:
        return
    try:
        resp = await client.post(
            f"{SUPABASE_URL}/rest/v1/push_campaigns",
            headers={**SUPABASE_HEADERS, "Prefer": "return=minimal,resolution=ignore-duplicates"},
            json={
                "pet_id": pet["id"],
                "latitude": latitude,
                "longitude": longitude,
                "published_at": published_at,
            },
            timeout=15.0,
        )
        resp.raise_for_status()
        logger.info(f"Заявка #{pet['id']}: push-кампания создана")
    except Exception as e:
        logger.error(f"Заявка #{pet['id']}: не удалось создать push-кампанию: {e}")


async def process_pet(client: httpx.AsyncClient, pet: dict, image_bytes: bytes):
    pet_id = pet["id"]
    user_species = (pet.get("species") or "").strip()
    user_breed = (pet.get("breed") or "").strip()
    logger.info(f"Обработка заявки #{pet_id}")

    try:
        (
            verdict,
            new_status,
            reject_reason,
            ai_species,
            ai_breed,
            category,
        ) = await asyncio.to_thread(analyze_image_cascade, image_bytes, user_breed)

        conflict_reason = None
        if new_status == "approved":
            if not _user_species_matches(user_species, ai_species, ai_breed):
                conflict_reason = (
                    f"Несоответствие указанного вида и фото: указано "
                    f"'{user_species}', ИИ определил '{ai_species}'"
                    + (f" / {ai_breed}" if ai_breed else "")
                )

        if conflict_reason:
            new_status = "pending"
            reject_reason = conflict_reason
            logger.warning(
                f"Заявка #{pet_id}: конфликт ввода и фото -> ручная модерация. {conflict_reason}"
            )

        payload: dict = {
            "holo_llm_check": verdict,
            "moderation_status": new_status,
            "moderation_reason": reject_reason,
        }
        published_at = None
        if new_status == "approved":
            published_at = datetime.now(timezone.utc).isoformat()
            payload["published_at"] = published_at
        if _is_placeholder_breed(user_species) and ai_species:
            payload["species"] = ai_species
        if _is_placeholder_breed(user_breed) and ai_breed:
            payload["breed"] = ai_breed

        resp = await client.patch(
            f"{SUPABASE_URL}/rest/v1/lost_pets",
            headers={**SUPABASE_HEADERS, "Prefer": "return=representation"},
            params={"id": f"eq.{pet_id}", "moderation_status": "eq.pending"},
            json=payload,
            timeout=15.0,
        )
        resp.raise_for_status()
        if not resp.json():
            logger.info(f"Заявка #{pet_id} уже обработана вручную, обновление пропущено")
            return
        logger.info(f"Заявка #{pet_id} завершена -> [{new_status}] {verdict}")
        if published_at:
            await start_push_campaign(client, pet, published_at)

    except Exception as e:
        await handle_pet_error(client, pet_id, e)


async def main_loop():
    logger.info("Подключение к Supabase (REST API) готово. Ожидаю новые фото...")

    async with httpx.AsyncClient() as client:
        while True:
            try:
                resp = await client.get(
                    f"{SUPABASE_URL}/rest/v1/lost_pets",
                    headers=SUPABASE_HEADERS,
                    params={
                        "select": "id,photo_url,species,breed,latitude,longitude",
                        "moderation_status": "eq.pending",
                        "photo_url": "not.is.null",
                        "holo_llm_check": "is.null",
                        "order": "id.asc",
                        "limit": "5",
                    },
                    timeout=15.0,
                )
                resp.raise_for_status()
                pending_pets = resp.json()

                results = await asyncio.gather(
                    *(download_photo(client, pet) for pet in pending_pets),
                    return_exceptions=True,
                )
                for pet, result in zip(pending_pets, results):
                    if isinstance(result, Exception):
                        await handle_pet_error(client, pet["id"], result)
                    else:
                        await process_pet(client, pet, result)

            except Exception as loop_err:
                logger.error(
                    f"Временный сбой связи с Supabase: {loop_err}. Повтор через 5 сек..."
                )

            await asyncio.sleep(5)


if __name__ == "__main__":
    asyncio.run(main_loop())
