"""Create and immediately publish a safe, adapted copy of a market offer."""

import logging
import re
import time
import unicodedata
from dataclasses import replace
from decimal import Decimal

import httpx
from app.core.config import settings

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import ServiceError
from app.db.models import FunPayCategory, ListingDraft, Publication
from app.db.models.category import CATEGORY_KIND_LOTS
from app.db.session import engine
from app.integrations.funpay.client import FunPayClient, PhotoQuotaExceeded
from app.services.app_settings import (
    copy_target_price, max_photos, photo_upload_pause, price_multiplier, remember_funpay_currency,
)
from app.services.market import SPECIAL_FORM_FIELDS, cached_page_and_form
from app.services.drafts import fit_description, get_readiness_errors
from app.services.funpay_publisher import (
    DESCRIPTION_RETRY_READY_MARKER,
    DESCRIPTION_RETRY_MARKER,
    UNCERTAIN_PUBLISH_MARKER,
    PublishRequest,
    build_offer_values,
    is_english_description_rejection,
    publish_offer,
)
from app.services.ai_text import AITextError, rewrite_listing_bilingual
from app.services.offer_source import load_source_offer
from app.services import publish_pacing

NON_TRANSFERABLE_MARKET_PARAM_IDS = {"type"}


logger = logging.getLogger(__name__)


class AIGenerationError(ServiceError):
    """No AI provider produced the listing text (nothing was sent to FunPay)."""


def _key(value: str) -> str:
    value = unicodedata.normalize("NFKC", value).casefold().strip()
    return " ".join(value.rstrip(":").split())


# A required field that FunPay does not mark as required in the form is learned
# from its refusal ("<label>: Заповніть це поле"). Next offers of that category
# that lack the value are skipped at once, before any AI call or save attempt.
REQUIRED_FIELD_SKIP = "Обов'язкове поле"
_learned_required: dict[int, dict[str, str]] = {}
_EMPTY_FIELD_RE = re.compile(
    r"([^:.;]{2,60}):\s*(?:Заповніть це поле|Заполните это поле|Fill out this field|This field is required)",
    re.IGNORECASE,
)


def learn_required_fields(category_id: int, message: str) -> list[str]:
    """Remember the field labels FunPay says are empty; returns the learned labels."""
    labels = [" ".join(found.split()) for found in _EMPTY_FIELD_RE.findall(message or "")]
    for label in labels:
        _learned_required.setdefault(category_id, {})[_key(label)] = label
    return labels


def reset_learned_fields() -> None:
    _learned_required.clear()


def _check_learned_required(category_id: int, form, extra_fields: dict) -> None:
    learned = _learned_required.get(category_id)
    if not learned:
        return
    names = {_key(field.label): field.name for field in getattr(form, "fields", []) if field.label}
    for key, label in learned.items():
        name = names.get(key)
        # The quantity has its own rule (one item when the original shows none).
        if name and name != "amount" and not str(extra_fields.get(name, "")).strip():
            raise ServiceError(
                f"{REQUIRED_FIELD_SKIP} «{label}» не заповнене в оригіналі: "
                "FunPay відхиляє лоти без нього. Лот пропущено.",
                422,
            )


class OperationTimeout(ServiceError):
    """One copy took too long: stop at this step and retry later."""

    status_code = 504


def _check_deadline(deadline: float, step: str) -> None:
    if time.monotonic() > deadline:
        raise OperationTimeout(
            f"Копіювання зайняло понад {settings.COPY_OPERATION_TIMEOUT_SECONDS} с (крок «{step}»). "
            "Повторю пізніше."
        )


class PhotoQuotaPause(ServiceError):
    """FunPay's upload quota is used up: the copy waits instead of skipping the offer."""

    status_code = 503


# While FunPay refuses uploads (its quota), photos are not even tried.
PHOTO_QUOTA_COOLDOWN_SECONDS = 60 * 60
_photo_quota_until = 0.0


def photo_quota_left() -> float:
    return max(0.0, _photo_quota_until - time.time())


def _remember_photo_quota() -> None:
    global _photo_quota_until
    _photo_quota_until = time.time() + PHOTO_QUOTA_COOLDOWN_SECONDS


def reset_photo_quota() -> None:
    global _photo_quota_until
    _photo_quota_until = 0.0


def _without_photos_allowed(db: Session) -> bool:
    from app.db.models import AppSettings

    app = db.get(AppSettings, 1)
    return bool(getattr(app, "copy_without_photos_on_failure", False))


def _readable(exc: Exception) -> str:
    """A short reason without the long technical text httpx puts in its errors."""
    if isinstance(exc, httpx.HTTPStatusError):
        return f"FunPay відповів HTTP {exc.response.status_code}."
    if isinstance(exc, httpx.TransportError):
        return f"немає зв'язку з FunPay ({type(exc).__name__})."
    return str(exc)


def _image_transfer_diagnostic(exc: Exception) -> str:
    """Describe image-transfer failures for logs without recording request data."""
    cause = exc
    while cause is not None:
        if isinstance(cause, PhotoQuotaExceeded):
            return "FunPay image upload quota was reached."
        if isinstance(cause, httpx.HTTPStatusError):
            return f"FunPay returned HTTP {cause.response.status_code} during image transfer."
        if isinstance(cause, httpx.TransportError):
            return f"FunPay image transfer transport error ({type(cause).__name__})."
        cause = cause.__cause__
    return f"Image transfer failed ({type(exc).__name__})."


# Stock of a copy when the original does not show any quantity.
DEFAULT_AMOUNT = 1


def _parse_amount(raw: str | None) -> int:
    """Accept an integer or conventional thousands grouping; reject ambiguity."""
    if not raw:
        raise ServiceError("Не вдалося прочитати кількість товару в лоті конкурента.", 422)
    value = unicodedata.normalize("NFKC", raw).strip()
    if re.fullmatch(r"\d+", value):
        amount = int(value)
    else:
        # Spaces, apostrophes and underscores are unambiguous grouping marks.
        # A single comma/dot can mean either grouping or a decimal fraction,
        # so accept those only when repeated in conventional 3-digit groups.
        grouped = re.fullmatch(r"\d{1,3}(?:[\s'’_\u00a0\u202f]\d{3})+", value)
        repeated_punctuation = re.fullmatch(
            r"(?:\d{1,3}(?:,\d{3}){2,}|\d{1,3}(?:\.\d{3}){2,})",
            value,
        )
        groups = grouped or repeated_punctuation
        if not groups:
            raise ServiceError(
                f"Кількість товару «{raw}» неоднозначна або має невідомий формат.", 422
            )
        amount = int(re.sub(r"[\s,.'’_\u00a0\u202f]", "", value))
    if amount <= 0:
        raise ServiceError("Кількість товару у вихідному лоті має бути більшою за нуль.", 422)
    return amount


AVAILABILITY_LABELS = {"наявність", "наличие", "в наличии", "availability", "in stock"}
_UNIT_RE = re.compile(r"^\s*(.+?)\s*(?:шт\.?|pcs\.?|pc\.?|units?|од\.?)?\s*$", re.IGNORECASE)
def _detail_amount(params: dict[str, str]) -> str | None:
    """Stock from the offer page ("Наявність: 1 шт.") when the category list has none."""
    for label, value in (params or {}).items():
        if _key(label) in AVAILABILITY_LABELS and value:
            match = _UNIT_RE.match(value)
            return match.group(1) if match else value
    return None


def _map_source_params(source, page, form) -> dict[str, str | bool]:
    fields = form.extra_fields
    values: dict[str, str | bool] = {}
    source_params = [
        (param_id, page.labels.get(param_id, param_id), raw, True)
        for param_id, raw in source.market.params.items()
        if param_id not in NON_TRANSFERABLE_MARKET_PARAM_IDS
    ]
    for label, raw in source.detail.params.items():
        normalized = _key(label)
        if normalized.startswith(("короткий опис", "докладний опис", "short description", "detailed description")):
            continue
        if not any(_key(existing_label) == _key(label) and existing_raw == raw
                   for _, existing_label, existing_raw, _ in source_params):
            source_params.append((label, label, raw, False))

    for param_id, source_label, raw, has_category_id in source_params:
        label_matches = [item for item in fields if item.label and _key(item.label) == _key(source_label)]
        if has_category_id:
            special_name = SPECIAL_FORM_FIELDS.get(param_id)
            special_matches = [item for item in fields if item.name == special_name] if special_name else []
            if special_matches:
                if len(special_matches) != 1 or special_matches[0].kind != "select":
                    raise ServiceError(
                        f"Не вдалося однозначно зіставити параметр «{source_label}» з полем форми FunPay.",
                        422,
                    )
                # FunPay category cards expose server/side under stable data
                # attributes, while the corresponding form fields can carry a
                # different localized label (e.g. "Сервер" -> "Платформа").
                # The explicit field alias is accepted only for a select; the
                # source value must still match one of its actual options below.
                candidates = special_matches
            else:
                # A category ID is trusted only when the form uses the explicit
                # fields[ID] structure and its label independently agrees.
                structured = [
                    item for item in fields
                    if item.name in (f"fields[{param_id}]", f"fields[{param_id}][value]")
                ]
                if param_id not in page.labels:
                    # Button-box filters have no name on the category page. Then
                    # the ID is confirmed by the value instead: it must be one of
                    # the structured select's own options.
                    value_key = _key(raw)
                    if (
                        len(structured) == 1
                        and structured[0].kind == "select"
                        and any(_key(v) == value_key or _key(t) == value_key
                                for v, t in structured[0].options if v)
                    ):
                        candidates = structured
                        source_label = structured[0].label or param_id
                    else:
                        # Unconfirmable: the detail page usually carries the same
                        # value under a readable label, mapped below.
                        continue
                elif structured and (
                    len(structured) != 1 or structured[0] not in label_matches
                ):
                    raise ServiceError(
                        f"ID параметра «{source_label}» не підтверджується міткою поля форми FunPay.", 422
                    )
                else:
                    candidates = structured or label_matches
        else:
            candidates = label_matches
        matches = {item.name: item for item in candidates}
        if not matches and not has_category_id:
            # Detail-page lines such as stock ("Наявність") or fields FunPay
            # has since removed from the form cannot be posted; they are still
            # passed to the AI rewrite as facts. Required fields are checked below.
            continue
        if len(matches) != 1:
            raise ServiceError(
                f"Не вдалося однозначно зіставити параметр «{source_label}» з полем форми FunPay.", 422
            )
        field = next(iter(matches.values()))
        value = raw.strip()
        if not value:
            raise ServiceError(f"У параметра «{source_label}» немає читабельного значення для перенесення.", 422)
        if field.kind == "checkbox":
            if value.casefold() in {"1", "true", "yes", "да", "так", "on"}:
                mapped: str | bool = True
            elif value.casefold() in {"0", "false", "no", "нет", "ні", "off"}:
                mapped = False
            else:
                raise ServiceError(f"Невідоме значення checkbox-параметра «{source_label}».", 422)
        elif field.kind == "select":
            # Market data-f-* values are lowercased by FunPay, so compare
            # values and visible labels case-insensitively.
            known = page.value_labels.get(param_id, {})
            display = next(
                (text for raw_value, text in known.items() if _key(raw_value) == _key(value)),
                value,
            )
            option_matches = [
                option_value for option_value, label in field.options
                if option_value and (
                    _key(option_value) == _key(value) or _key(label) == _key(display)
                )
            ]
            option_matches = list(dict.fromkeys(option_matches))
            if len(option_matches) != 1:
                raise ServiceError(
                    f"Значення «{display}» параметра «{source_label}» відсутнє або неоднозначне у списку FunPay.",
                    422,
                )
            mapped = option_matches[0]
        elif field.kind == "number":
            if not re.fullmatch(r"-?\d+(?:\.\d+)?", value):
                raise ServiceError(f"Числове значення параметра «{source_label}» має невідомий формат.", 422)
            mapped = value
        else:
            mapped = value
        if field.name in values and values[field.name] != mapped:
            raise ServiceError(
                f"Параметри конкурента неоднозначно відповідають полю «{field.label or field.name}».", 422
            )
        values[field.name] = mapped

    missing = [
        field.label or field.name
        for field in fields
        if field.required
        and not (field.value or "").strip()
        and not field.checked
        and field.name not in values
    ]
    if missing:
        raise ServiceError(
            "Не вдалося достовірно заповнити обов'язкові поля FunPay: "
            + ", ".join(missing),
            422,
        )
    return values


def _checked_texts(texts: dict) -> dict[str, dict[str, str]]:
    """Texts the user reviewed in the UI: both languages, non-empty, sane length."""
    result = {}
    for language in ("ru", "en"):
        part = texts.get(language) if isinstance(texts, dict) else None
        title = (part or {}).get("title", "") if isinstance(part, dict) else ""
        description = (part or {}).get("description", "") if isinstance(part, dict) else ""
        if not isinstance(title, str) or not title.strip() or not isinstance(description, str)                 or not description.strip():
            raise ServiceError("Заповни назву й опис обома мовами.", 422)
        if len(title.strip()) > 200:
            raise ServiceError("Назва довша за 200 символів.", 422)
        result[language] = {"title": title.strip(), "description": description.strip()}
    return result


def copy_and_publish_source_offer(
    db: Session,
    client: FunPayClient,
    category_id: int,
    offer_id: int,
    texts: dict | None = None,
) -> dict:
    """Run one source-copy operation while holding a session-level PG lock."""
    lock_connection = engine.connect()
    locked = False
    try:
        # Mark before waiting: if the connection drops after PostgreSQL acquires
        # the lock but before the result reaches us, cleanup must discard it.
        locked = True
        lock_connection.execute(select(func.pg_advisory_lock(category_id, offer_id)))
        with publish_pacing.exclusive_publish():
            return _copy_and_publish_source_offer_locked(db, client, category_id, offer_id, texts)
    finally:
        if locked:
            try:
                released = lock_connection.execute(
                    select(func.pg_advisory_unlock(category_id, offer_id))
                ).scalar_one()
                if not released:
                    lock_connection.invalidate()
            except Exception:
                # Discarding the DB connection makes PostgreSQL release any lock
                # that could not be explicitly unlocked.
                lock_connection.invalidate()
        lock_connection.close()


def _copy_and_publish_source_offer_locked(
    db: Session,
    client: FunPayClient,
    category_id: int,
    offer_id: int,
    texts: dict | None = None,
) -> dict:
    """Generate RU/EN text (or use reviewed `texts`), create a ready draft, publish it."""
    reviewed = _checked_texts(texts) if texts is not None else None
    deadline = time.monotonic() + settings.COPY_OPERATION_TIMEOUT_SECONDS
    category = db.get(FunPayCategory, category_id)
    if category is None or category.kind != CATEGORY_KIND_LOTS:
        raise ServiceError("Автопублікація доступна лише для категорій лотів.", 422)

    existing = db.scalar(
        select(Publication)
        .join(ListingDraft, ListingDraft.id == Publication.draft_id)
        .where(
            ListingDraft.funpay_subcategory_id == category_id,
            ListingDraft.source_offer_id == offer_id,
            ListingDraft.source_kind.is_distinct_from("own"),
        )
        .order_by(Publication.id.desc())
    )
    if existing is not None:
        if existing.status == "published":
            return {"publication_id": existing.id, "offer_id": existing.funpay_offer_id,
                    "url": existing.external_url, "status": existing.status, "reused": True}
        if existing.status != "failed":
            raise ServiceError("Для цього вихідного лота вже виконується публікація.", 409)
        if (existing.error_message or "").startswith(DESCRIPTION_RETRY_READY_MARKER):
            # AI has already repaired the text. Resume that exact draft only
            # when the normal pacing guard permits another save.
            publish_pacing.ensure_allowed(db)
            stored = db.get(ListingDraft, existing.draft_id)
            if stored is None:
                raise ServiceError("Чернетку виправленого оголошення не знайдено.", 404)
            stored.description = fit_description(stored.description)
            stored.description_en = fit_description(stored.description_en)
            previous_error = existing.error_message
            existing.status = "processing"
            existing.error_message = f"{DESCRIPTION_RETRY_MARKER} {previous_error}"[:4000]
            existing.attempts = max(existing.attempts, 2)
            db.commit()
            from app.jobs.publication_worker import _process_one

            def persist_resumed_snapshot(offers):
                tracked = db.get(Publication, existing.id)
                tracked.source_offer_snapshot = [offer.offer_id for offer in offers]
                db.commit()

            _process_one(
                db, existing.id,
                lambda item: publish_offer(client, item, before_save=persist_resumed_snapshot),
                1, 0,
            )
            db.refresh(existing)
            if existing.status != "published":
                if not (existing.error_message or "").startswith(UNCERTAIN_PUBLISH_MARKER):
                    existing.error_message = f"{DESCRIPTION_RETRY_MARKER} {existing.error_message or previous_error}"[:4000]
                    db.commit()
                raise ServiceError(existing.error_message or "FunPay не зміг опублікувати виправлений текст.", 502)
            return {"publication_id": existing.id, "offer_id": existing.funpay_offer_id,
                    "url": existing.external_url, "status": existing.status, "reused": True}
        if existing.error_message and (
            existing.error_message.startswith(DESCRIPTION_RETRY_MARKER)
            or is_english_description_rejection(existing.error_message)
        ):
            if not existing.error_message.startswith(DESCRIPTION_RETRY_MARKER):
                existing.error_message = f"{DESCRIPTION_RETRY_MARKER} {existing.error_message}"[:4000]
                db.commit()
            raise ServiceError(
                "FunPay відхилив англійський детальний опис. Той самий текст повторно не надсилався; "
                "перевір і відредагуй англійський опис перед новою публікацією.",
                422,
            )
        if not (existing.error_message or "").startswith(UNCERTAIN_PUBLISH_MARKER):
            # This retry may create a new offer; an uncertain one only reconciles.
            publish_pacing.ensure_allowed(db)
        # A failed request may have timed out after FunPay accepted the offer.
        # The existing publisher checks own offers by title before creating one.
        stored = db.get(ListingDraft, existing.draft_id)
        if stored is not None:
            # Drafts saved before the line limit was known may be too long.
            stored.description = fit_description(stored.description)
            stored.description_en = fit_description(stored.description_en)
        existing.status = "processing"
        existing.attempts += 1
        if not (existing.error_message or "").startswith(UNCERTAIN_PUBLISH_MARKER):
            existing.error_message = None
        db.commit()
        from app.jobs.publication_worker import _process_one

        def persist_retry_snapshot(offers):
            tracked = db.get(Publication, existing.id)
            tracked.source_offer_snapshot = [offer.offer_id for offer in offers]
            db.commit()

        _process_one(
            db,
            existing.id,
            lambda item: publish_offer(client, item, before_save=persist_retry_snapshot),
            1,
            0,
        )
        db.refresh(existing)
        if existing.status != "published":
            raise ServiceError(existing.error_message or "FunPay не зміг опублікувати лот.", 502)
        return {"publication_id": existing.id, "offer_id": existing.funpay_offer_id,
                "url": existing.external_url, "status": existing.status, "reused": True}

    # Check before generating text so a refused attempt costs no AI quota.
    publish_pacing.ensure_allowed(db)
    # The category page/form are usually cached from choosing candidates.
    page, form = cached_page_and_form(client, category_id, category.funpay_id)
    source = load_source_offer(db, client, category_id, offer_id, page=page)
    remember_funpay_currency(db, getattr(source.market, "currency", None) or getattr(form, "currency", None))
    if source.market.price is None or source.market.price <= 0:
        raise ServiceError("У вихідного лота немає коректної ціни більше нуля.", 422)
    description = "\n\n".join(
        part.strip() for part in (source.detail.short_description, source.detail.description)
        if part and part.strip()
    )
    if not source.market.title.strip() or not description:
        raise ServiceError("У вихідному оголошенні недостатньо тексту для безпечної переробки.", 422)

    # Everything that can reject this offer is checked BEFORE the AI call, so
    # unsuitable offers cost neither AI quota nor extra FunPay requests.
    extra_fields = _map_source_params(source, page, form)
    _check_learned_required(category_id, form, extra_fields)
    # Packages/services (boosts, fixed diamond packs) have no quantity field.
    # Account categories show no stock in the list: take it from the offer page.
    raw_amount = source.market.amount or _detail_amount(source.detail.params)
    if form.get("amount") is None:
        amount = None
    elif raw_amount and raw_amount.strip():
        amount = _parse_amount(raw_amount)
    else:
        # No quantity is shown anywhere (typical for single accounts): it is
        # one item for sale. A quantity that IS shown but unreadable still stops.
        amount = DEFAULT_AMOUNT
    # One rule everywhere: the price seen in the original lot x the multiplier
    # goes into the "price per piece" field as it is; FunPay adds its own fee
    # on top of it.
    price = copy_target_price(source.market.price, price_multiplier(db))

    factual_data = {"category": source.category, "game": source.game,
                    **source.detail.params, **source.market.params}
    _check_deadline(deadline, "текст")
    if reviewed is not None:
        ru, en = reviewed["ru"], reviewed["en"]
    else:
        try:
            generated = rewrite_listing_bilingual(
                source.market.title, description, factual_data,
                deadline=time.monotonic() + settings.AI_TOTAL_TIMEOUT_SECONDS,
            )
            ru, en = generated["ru"], generated["en"]
        except AITextError as exc:
            raise AIGenerationError(str(exc), 502) from exc

    draft = ListingDraft(
        source_offer_id=offer_id, source_kind="competitor",
        title=ru["title"][:200], description=fit_description(ru["description"]),
        title_en=en["title"][:200], description_en=fit_description(en["description"]),
        price=price, amount=amount, extra_fields=extra_fields,
        # Auto-delivery goods are never copied; images are uploaded below.
        images=None, auto_delivery_items=None, auto_delivery_enabled=False,
        funpay_subcategory_id=category_id, status="ready",
    )
    errors = get_readiness_errors(db, draft)
    if errors:
        raise ServiceError(" ".join(errors), 422)

    request = PublishRequest(
        node_id=source.node_id, title=draft.title, title_en=draft.title_en,
        description=draft.description, description_en=draft.description_en,
        price=Decimal(draft.price), amount=amount, extra_fields=extra_fields,
        make_active=True, source_offer_id=offer_id,
    )
    # Validate all values against the real category form before recording work.
    post_values = build_offer_values(form, request)
    required_unfilled = []
    for field in form.fields:
        value = post_values.get(field.name)
        if not field.required:
            continue
        if field.kind == "checkbox":
            filled = bool(value)
        else:
            filled = bool(value is not None and str(value).strip())
        if not filled:
            required_unfilled.append(field.label or field.name)
    if required_unfilled:
        raise ServiceError(
            "Форма FunPay вимагає дані, яких немає у вихідному лоті або профілі: "
            + ", ".join(required_unfilled),
            422,
        )

    _check_deadline(deadline, "фото")
    # Only the first photos are moved: FunPay limits file uploads per account.
    source_images = list(getattr(source.detail, "images", None) or [])[:max_photos(db)]
    copied_images = None
    if source_images:
        problem = None
        log_problem = None
        if photo_quota_left() > 0:
            problem = "FunPay тимчасово не приймає нові фото (ліміт завантажень акаунта)."
            log_problem = "FunPay is temporarily refusing new image uploads (account upload quota)."
        else:
            try:
                copied_images = client.copy_offer_images(
                    source_images, source.node_id, pause_seconds=photo_upload_pause(db))
            except PhotoQuotaExceeded as exc:
                _remember_photo_quota()
                detail = _readable(exc)
                problem = f"Не вдалося перенести фото конкурента: {detail}"
                log_problem = f"Competitor image transfer failed: {_image_transfer_diagnostic(exc)}"
            except Exception as exc:
                detail = _readable(exc)
                problem = f"Не вдалося перенести фото конкурента: {detail}"
                log_problem = f"Competitor image transfer failed: {_image_transfer_diagnostic(exc)}"
        if problem is None and not copied_images:
            problem = "FunPay не повернув ID перенесених фото; публікацію зупинено."
            log_problem = "FunPay returned no IDs for copied images; publication was stopped."
        if problem is not None and photo_quota_left() > 0 and not _without_photos_allowed(db):
            # Not this offer's fault: wait for the quota instead of skipping it.
            raise PhotoQuotaPause(problem)
        if problem is not None:
            # By default a copy is never published with missing photos (no
            # offer-save request has been sent yet). With the option on, it is
            # published without them - except on 429, which only means "wait".
            if "429" in problem or not _without_photos_allowed(db):
                raise ServiceError(problem, 502)
            logger.warning(
                "Offer %s is copied without photos: %s",
                offer_id,
                log_problem or "image transfer failed",
            )
            copied_images = None
    if copied_images:
        draft.images = copied_images
        # PublishRequest is frozen: build a copy with the uploaded photo IDs.
        request = replace(request, images=copied_images)
        # Confirm the hidden images field is part of the actual form payload.
        post_values = build_offer_values(form, request)

    _check_deadline(deadline, "збереження")
    own_offers_before = client.get_own_offers(source.node_id)

    db.add(draft)
    db.flush()
    publication = Publication(
        draft_id=draft.id, status="processing", mode="auto", make_active=True, attempts=1,
        source_offer_snapshot=[offer.offer_id for offer in own_offers_before],
    )
    db.add(publication)
    db.commit()
    db.refresh(publication)

    # Use the same publication state machine as the background worker, but run it
    # synchronously for this one-click flow; global worker settings are untouched.
    from app.jobs.publication_worker import _process_one

    def persist_pre_save_snapshot(offers):
        tracked = db.get(Publication, publication.id)
        tracked.source_offer_snapshot = [offer.offer_id for offer in offers]
        db.commit()

    def run_publish_attempt():
        _process_one(
            db,
            publication.id,
            lambda item: publish_offer(client, item, before_save=persist_pre_save_snapshot),
            1,
            0,
        )

    run_publish_attempt()
    db.refresh(publication)
    if (
        publication.status != "published"
        and publication.attempts == 1
        and reviewed is None
        and is_english_description_rejection(publication.error_message)
    ):
        refusal_reason = publication.error_message or "FunPay відхилив англійський детальний опис."
        # Persist the one-repair budget before asking AI; a crash cannot cause
        # the same rejected content to be submitted indefinitely.
        publication.attempts = 2
        publication.error_message = f"{DESCRIPTION_RETRY_MARKER} {refusal_reason}"[:4000]
        db.commit()
        try:
            repaired = rewrite_listing_bilingual(
                source.market.title,
                description,
                factual_data,
                deadline=time.monotonic() + settings.AI_TOTAL_TIMEOUT_SECONDS,
                refusal_reason=refusal_reason,
            )
        except AITextError as exc:
            publication = db.get(Publication, publication.id)
            publication.error_message = (
                f"{DESCRIPTION_RETRY_MARKER} {refusal_reason} Повторна генерація не вдалася: {exc}"
            )[:4000]
            db.commit()
            raise AIGenerationError(str(exc), 502) from exc

        draft.title = repaired["ru"]["title"]
        draft.description = fit_description(repaired["ru"]["description"])
        draft.title_en = repaired["en"]["title"]
        draft.description_en = fit_description(repaired["en"]["description"])
        repair_errors = get_readiness_errors(db, draft)
        if repair_errors:
            publication = db.get(Publication, publication.id)
            publication.error_message = (
                f"{DESCRIPTION_RETRY_MARKER} {refusal_reason} Виправлений AI-текст не пройшов перевірку: "
                + " ".join(repair_errors)
            )[:4000]
            db.commit()
            raise ServiceError(publication.error_message, 422)

        publication = db.get(Publication, publication.id)
        publication.status = "failed"
        publication.error_message = f"{DESCRIPTION_RETRY_READY_MARKER} {refusal_reason}"[:4000]
        db.commit()
        # A repair is not permission to bypass the regular anti-spam pause.
        publish_pacing.ensure_allowed(db)
        publication.error_message = f"{DESCRIPTION_RETRY_MARKER} {refusal_reason}"[:4000]
        publication.status = "processing"
        db.commit()
        run_publish_attempt()
        db.refresh(publication)
        if publication.status != "published":
            final_error = publication.error_message or "FunPay повторно відхилив опис."
            if not final_error.startswith(UNCERTAIN_PUBLISH_MARKER):
                publication.error_message = f"{DESCRIPTION_RETRY_MARKER} {final_error}"[:4000]
                db.commit()

    if publication.status != "published":
        raise ServiceError(publication.error_message or "FunPay не зміг опублікувати лот.", 502)
    return {"publication_id": publication.id, "offer_id": publication.funpay_offer_id,
            "url": publication.external_url, "status": publication.status, "reused": False}
