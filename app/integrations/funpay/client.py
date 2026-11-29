from dataclasses import dataclass
import random
import time
from html.parser import HTMLParser
import json
import re
from urllib.parse import urlsplit

import httpx

from app.integrations.funpay.offer_detail import OfferDetail, parse_offer_detail
from app.integrations.funpay.throttle import THROTTLE, is_funpay_host

from app.integrations.funpay.offers import (
    FunPayPageError,
    OfferForm,
    OfferSaveResult,
    OwnOffer,
    parse_offer_form,
    parse_own_offers,
    validate_offer_action,
)


class _AppDataParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.data = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() != "body":
            return

        for name, value in attrs:
            if name.lower() == "data-app-data" and value:
                try:
                    data = json.loads(value)
                except (json.JSONDecodeError, TypeError):
                    return
                if isinstance(data, dict):
                    self.data = data
                return


@dataclass(frozen=True)
class FunPayAccountInfo:
    user_id: int
    locale: str | None

    @property
    def authenticated(self) -> bool:
        return self.user_id > 0


def _wait_turn(request: httpx.Request) -> None:
    if is_funpay_host(request.url.host):
        THROTTLE.acquire()


def _observe(response: httpx.Response) -> None:
    if is_funpay_host(response.request.url.host):
        THROTTLE.observe(response.status_code)


class PhotoQuotaExceeded(FunPayPageError):
    """FunPay refuses more file uploads for now ("maximum number of uploads exceeded")."""


QUOTA_MARKERS = ("максимальное количество загрузок", "максимальна кількість завантажень",
                 "maximum number of uploads", "maximum number of files")


def _response_reason(response: httpx.Response, limit: int = 200) -> str:
    """FunPay's own explanation of a refused request (JSON message or page text)."""
    try:
        data = response.json()
    except ValueError:
        data = None
    if isinstance(data, dict):
        for key in ("msg", "message", "error", "errors", "detail"):
            value = data.get(key)
            if value:
                text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
                return " ".join(text.split())[:limit]
    text = re.sub(r"<[^>]+>", " ", response.text or "")
    return " ".join(text.split())[:limit]


def photo_upload_pause(base: float | None = None) -> float:
    """Random wait before the next photo: from the setting to 1.5 times it."""
    if base is None:
        from app.core.config import settings

        base = getattr(settings, "PHOTO_UPLOAD_PAUSE_SECONDS", 3.0)
    base = max(0.0, float(base))
    return random.uniform(base, base * 1.5) if base else 0.0


UPLOAD_ATTEMPTS = 2
UPLOAD_RETRY_SECONDS = 3.0


class FunPayClient:
    """HTTP client for the FunPay web interface.

    One instance keeps one HTTP session: the CSRF token of an offer form
    is valid only within the session that loaded the form. Use it as a
    context manager or call close().
    """

    BASE_URL = "https://funpay.com/"
    MAX_OFFER_IMAGE_BYTES = 8 * 1024 * 1024
    MAX_OFFER_IMAGES = 10

    def __init__(
        self,
        golden_key: str,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ):
        if not golden_key or not golden_key.strip():
            raise ValueError("FunPay golden key is not configured.")
        self._golden_key = golden_key.strip()
        self._timeout = timeout
        self._transport = transport
        self._http: httpx.Client | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        self.close()

    def close(self) -> None:
        if self._http is not None:
            self._http.close()
            self._http = None

    @property
    def http(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(
                timeout=self._timeout,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"},
                cookies={"golden_key": self._golden_key},
                transport=self._transport,
                # Every request to funpay.com waits for its turn in one queue
                # shared by the whole process (see throttle.py).
                event_hooks={"request": [_wait_turn], "response": [_observe]},
            )
        return self._http

    def _get_page(self, url: str) -> str:
        response = self.http.get(url)
        response.raise_for_status()
        return response.text

    def get_homepage_html(self) -> str:
        return self._get_page(self.BASE_URL)

    def get_account_info(self) -> FunPayAccountInfo:
        html = self.get_homepage_html()

        parser = _AppDataParser()
        parser.feed(html)

        if parser.data is None:
            raise RuntimeError("Could not parse FunPay account data.")

        try:
            user_id = int(parser.data.get("userId", 0))
        except (TypeError, ValueError) as exc:
            raise RuntimeError("Invalid user ID in FunPay response.") from exc

        return FunPayAccountInfo(
            user_id=user_id,
            locale=parser.data.get("locale"),
        )

    def offer_edit_url(self, node_id: int, offer_id: int | None = None) -> str:
        url = f"{self.BASE_URL}lots/offerEdit?node={node_id}"
        if offer_id is not None:
            url += f"&offer={offer_id}"
        return url

    def get_offer_form(
        self,
        node_id: int,
        offer_id: int | None = None,
    ) -> OfferForm:
        """Load the offer form of a lots subcategory (new or existing offer)."""

        return parse_offer_form(self._get_page(self.offer_edit_url(node_id, offer_id)))

    def save_offer(
        self,
        form: OfferForm,
        values: dict[str, str | bool],
        node_id: int,
    ) -> OfferSaveResult:
        """Submit an offer form loaded by this client with `values` applied."""

        response = self.http.post(
            validate_offer_action(form.action),
            data=form.to_post_data(values),
            headers={
                # The site's own offer editor sends the form via AJAX.
                "X-Requested-With": "XMLHttpRequest",
                "Referer": self.offer_edit_url(node_id),
            },
            follow_redirects=False,
        )
        response.raise_for_status()

        try:
            data = response.json()
        except ValueError as exc:
            raise FunPayPageError(
                "FunPay повернув не JSON у відповідь на збереження лота."
            ) from exc

        return OfferSaveResult.from_json(data)

    def get_own_offers(self, node_id: int) -> list[OwnOffer]:
        """Seller's own offers (active and inactive) in a lots subcategory."""

        return parse_own_offers(self._get_page(f"{self.BASE_URL}lots/{node_id}/trade"))

    def get_category_page(self, node_id: int) -> str:
        """Public page of a lots subcategory with other sellers' offers.

        With the session cookie prices are shown in the account currency.
        """

        return self._get_page(f"{self.BASE_URL}lots/{node_id}/")

    def offer_detail_url(self, offer_id: int) -> str:
        if isinstance(offer_id, bool) or not isinstance(offer_id, int) or offer_id <= 0:
            raise ValueError("Offer ID must be a positive integer.")
        return f"{self.BASE_URL}uk/lots/offer?id={offer_id}"

    def probe_offer(self, offer_id: int) -> tuple[int, str]:
        """HTTP status and body of an offer page, without raising on 4xx/5xx."""
        response = self.http.get(self.offer_detail_url(offer_id))
        return response.status_code, response.text

    def get_offer_detail(self, offer_id: int) -> OfferDetail:
        """Load and parse another seller's offer detail page (read-only)."""
        html = self._get_page(self.offer_detail_url(offer_id))
        return parse_offer_detail(html)

    @staticmethod
    def _offer_image_type(data: bytes) -> tuple[str, str]:
        """Identify supported raster formats from their bytes, not URL metadata."""
        if data.startswith(b"\xff\xd8\xff"):
            return "image/jpeg", ".jpg"
        if data.startswith(b"\x89PNG\r\n\x1a\n"):
            return "image/png", ".png"
        if data.startswith((b"GIF87a", b"GIF89a")):
            return "image/gif", ".gif"
        if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            return "image/webp", ".webp"
        raise FunPayPageError("Формат фото конкурента не підтримується для копіювання.")

    @staticmethod
    def _validate_source_image_url(url: str) -> None:
        try:
            parsed = urlsplit(url)
            host = (parsed.hostname or "").casefold().rstrip(".")
            valid_host = host == "funpay.com" or host.endswith(".funpay.com") \
                or host == "sfunpay.com" or host.endswith(".sfunpay.com")
            valid_port = parsed.port in (None, 443)
        except ValueError:
            valid_host = valid_port = False
            parsed = None
        if parsed is None or parsed.scheme != "https" or not valid_host or not valid_port:
            raise FunPayPageError("Посилання на фото конкурента не є безпечним посиланням FunPay.")

    def _download_offer_image(self, url: str) -> tuple[bytes, str, str]:
        """Download a bounded image without sending the authenticated cookie."""
        self._validate_source_image_url(url)
        # This separate client intentionally has no golden_key cookie.
        with httpx.Client(timeout=self._timeout, follow_redirects=False,
                          headers={"User-Agent": "Mozilla/5.0"}, transport=self._transport) as http:
            with http.stream("GET", url) as response:
                response.raise_for_status()
                chunks = bytearray()
                for chunk in response.iter_bytes():
                    chunks.extend(chunk)
                    if len(chunks) > self.MAX_OFFER_IMAGE_BYTES:
                        raise FunPayPageError("Фото конкурента завелике для безпечного копіювання.")
        data = bytes(chunks)
        content_type, extension = self._offer_image_type(data)
        return data, content_type, extension

    def copy_offer_images(self, image_urls: list[str], node_id: int,
                          pause_seconds: float | None = None) -> str | None:
        """Upload competitor images to our FunPay session and return form IDs."""
        if not image_urls:
            return None
        if len(image_urls) > self.MAX_OFFER_IMAGES:
            raise FunPayPageError("У лоті більше фото, ніж можна безпечно перенести.")
        image_ids = []
        total = len(image_urls)
        for index, url in enumerate(image_urls, start=1):
            if index > 1:
                # Photos are not sent in a burst: FunPay may block file uploads
                # of an account that sends many images within seconds.
                pause = photo_upload_pause(pause_seconds)
                if pause > 0:
                    time.sleep(pause)
            try:
                data, content_type, extension = self._download_offer_image(url)
            except httpx.HTTPStatusError as exc:
                raise FunPayPageError(
                    f"Сервер фото FunPay відповів HTTP {exc.response.status_code} на фото {index} з {total}."
                ) from exc
            except httpx.TransportError as exc:
                raise FunPayPageError(
                    f"Не вдалося завантажити фото {index} з {total}: {type(exc).__name__}."
                ) from exc
            for attempt in range(1, UPLOAD_ATTEMPTS + 1):
                response = self.http.post(
                    f"{self.BASE_URL}file/addOfferImage",
                    data={"file_id": "0"},
                    files={"file": (f"image-{index}{extension}", data, content_type)},
                    headers={
                        "Accept": "*/*",
                        "X-Requested-With": "XMLHttpRequest",
                        "Referer": self.offer_edit_url(node_id),
                    },
                )
                if response.status_code != 429 or attempt == UPLOAD_ATTEMPTS:
                    break
                # Several photos in a row can hit FunPay's request limit: wait
                # a moment (the shared request queue slows down too) and retry.
                time.sleep(UPLOAD_RETRY_SECONDS)
            if response.status_code >= 400:
                reason = _response_reason(response)
                if any(marker in reason.casefold() for marker in QUOTA_MARKERS):
                    raise PhotoQuotaExceeded(
                        f"FunPay відповів HTTP {response.status_code} на завантаження фото {index} з {total}: {reason}"
                    )
                if reason:
                    raise FunPayPageError(
                        f"FunPay відповів HTTP {response.status_code} на завантаження фото {index} з {total}: {reason}"
                    )
                raise FunPayPageError(
                    f"FunPay відповів HTTP {response.status_code} на завантаження фото {index} з {total}."
                )
            try:
                result = response.json()
                image_id = result.get("fileId") if isinstance(result, dict) else None
                image_id = str(image_id)
                if not image_id.isdigit() or int(image_id) <= 0:
                    raise ValueError("invalid image ID")
            except (ValueError, TypeError, AttributeError) as exc:
                raise FunPayPageError("FunPay не повернув коректний ID завантаженого фото.") from exc
            image_ids.append(image_id)
        return ",".join(image_ids)

    def get_balance_page(self) -> str:
        return self._get_page(f"{self.BASE_URL}account/balance")

    def get_sales_page(self) -> str:
        """The seller's sales list ("Мої продажі")."""

        return self._get_page(f"{self.BASE_URL}orders/trade")

    def get_profile_page(self, user_id: int) -> str:
        return self._get_page(f"{self.BASE_URL}users/{user_id}/")
