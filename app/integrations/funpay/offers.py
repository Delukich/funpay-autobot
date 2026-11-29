"""Parsers for FunPay offer ("lot") pages.

Verified on real pages (2026-10-31):

* `GET /lots/offerEdit?node=N[&offer=ID]` contains
  `<form action=".../lots/offerSave" class="form-offer-editor">` with hidden
  fields (csrf_token, form_created_at, offer_id, node_id, location, deleted),
  multilingual `fields[summary|desc|payment_msg][ru|en]`, category-specific
  inputs/selects (e.g. `server_id`, `fields[level]`), `price`, `amount`
  and the checkboxes `active` and `auto_delivery`.
* `POST /lots/offerSave` answers with JSON
  `{"done": bool, "error": str|false, "errors": [[field, message], ...]}`.
  The response has no offer ID.
* `GET /lots/N/trade` lists the seller's own offers as
  `<a class="tc-item [warning]" data-offer="ID">` (warning = inactive).
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
from urllib.parse import urlsplit, urlunsplit


class FunPayPageError(Exception):
    """The page does not contain the expected FunPay markup."""


def validate_offer_action(action: str) -> str:
    """Return a canonical trusted FunPay offer-save URL or reject it."""

    if (
        not action
        or action != action.strip()
        or "\\" in action
        or "#" in action
        or "?" in action
    ):
        raise FunPayPageError("Недійсна адреса форми лота FunPay.")
    if any(ord(char) < 0x20 or ord(char) == 0x7F for char in action):
        raise FunPayPageError("Недійсна адреса форми лота FunPay.")

    try:
        parsed = urlsplit(action)
        port = parsed.port
    except ValueError as exc:
        raise FunPayPageError("Недійсна адреса форми лота FunPay.") from exc

    if (
        parsed.scheme != "https"
        or parsed.hostname is None
        or parsed.hostname.casefold() != "funpay.com"
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
        or parsed.netloc.casefold() not in {"funpay.com", "funpay.com:443"}
        or parsed.path
        not in {
            "/lots/offerSave",
            "/en/lots/offerSave",
            "/ru/lots/offerSave",
            "/uk/lots/offerSave",
        }
    ):
        raise FunPayPageError("Недійсна адреса форми лота FunPay.")

    return urlunsplit(("https", "funpay.com", parsed.path, parsed.query, ""))


class FunPayTransientPageError(FunPayPageError):
    """FunPay temporarily returned an interstitial instead of the requested page."""

    def __init__(self, message: str, *, log_detail: str | None = None):
        super().__init__(message)
        self.log_detail = log_detail


# Fields FunPay shows on every offer form; the rest is category-specific.
STANDARD_FIELD_NAMES = {
    "fields[summary][ru]",
    "fields[summary][en]",
    "fields[desc][ru]",
    "fields[desc][en]",
    "fields[payment_msg][ru]",
    "fields[payment_msg][en]",
    "fields[images]",
    "secrets",
    "price",
    "amount",
    "active",
    "auto_delivery",
}


@dataclass
class OfferFormField:
    name: str
    kind: str  # "text", "number", "textarea", "select" or "checkbox"
    label: str | None = None
    value: str = ""
    checked: bool = False
    options: list[tuple[str, str]] = field(default_factory=list)
    required: bool = False


@dataclass
class OfferForm:
    action: str
    hidden: dict[str, str]
    fields: list[OfferFormField]
    currency: str | None = None

    def get(self, name: str) -> OfferFormField | None:
        return next((item for item in self.fields if item.name == name), None)

    @property
    def extra_fields(self) -> list[OfferFormField]:
        return [
            item
            for item in self.fields
            if item.name not in STANDARD_FIELD_NAMES
        ]

    def to_post_data(self, values: dict[str, str | bool]) -> dict[str, str]:
        """Form data as a browser would submit it, with `values` applied."""

        data = dict(self.hidden)

        for item in self.fields:
            value = values.get(item.name)

            if item.kind == "checkbox":
                checked = item.checked if value is None else bool(value)
                if checked:
                    data[item.name] = "on"
                continue

            data[item.name] = item.value if value is None else str(value)

        # Hidden fields can be overridden too, e.g. "deleted" for removal.
        for name in self.hidden:
            if values.get(name) is not None:
                data[name] = str(values[name])

        return data


@dataclass(frozen=True)
class OwnOffer:
    offer_id: int
    summary: str
    amount: str | None
    price: Decimal | None
    is_active: bool


@dataclass(frozen=True)
class OfferSaveResult:
    done: bool
    error: str | None
    errors: list[tuple[str, str]]

    @classmethod
    def from_json(cls, data) -> "OfferSaveResult":
        if not isinstance(data, dict) or "done" not in data:
            raise FunPayPageError("Неочікувана відповідь FunPay на збереження лота.")

        errors = []
        for item in data.get("errors") or []:
            if isinstance(item, (list, tuple)) and len(item) == 2:
                errors.append((str(item[0]), str(item[1])))

        return cls(
            done=bool(data["done"]),
            error=data.get("error") or None,
            errors=errors,
        )


def _classes(attrs: dict) -> list[str]:
    return (attrs.get("class") or "").split()


def _clean(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _OfferFormParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.action: str | None = None
        self.hidden: dict[str, str] = {}
        self.fields: list[OfferFormField] = []
        self.currency: str | None = None

        self._in_form = False
        self._done = False
        self._label: list[str] | None = None
        self._last_label: str | None = None
        self._textarea: OfferFormField | None = None
        self._select: OfferFormField | None = None
        self._option: dict | None = None
        self._feedback: list[str] | None = None
        self._after_price = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)

        if tag == "form" and not self._done:
            action = attrs.get("action") or ""
            try:
                self.action = validate_offer_action(action)
            except FunPayPageError:
                return
            self._in_form = True
            return

        if not self._in_form:
            return

        if tag == "label" and "control-label" in _classes(attrs):
            self._label = []
        elif tag == "input":
            self._handle_input(attrs)
        elif tag == "textarea" and attrs.get("name"):
            self._textarea = OfferFormField(
                name=attrs["name"],
                kind="textarea",
                label=self._last_label,
                required="required" in attrs,
            )
            self.fields.append(self._textarea)
        elif tag == "select" and attrs.get("name"):
            self._select = OfferFormField(
                name=attrs["name"],
                kind="select",
                label=self._last_label,
                required="required" in attrs,
            )
            self.fields.append(self._select)
        elif tag == "option" and self._select is not None:
            self._option = {
                "value": attrs.get("value", ""),
                "selected": "selected" in attrs,
                "text": [],
            }
        elif tag == "span" and "form-control-feedback" in _classes(attrs):
            self._feedback = []

    def _handle_input(self, attrs):
        name = attrs.get("name")
        if not name:
            return

        input_type = (attrs.get("type") or "text").lower()

        if input_type == "hidden" and name != "fields[images]":
            self.hidden[name] = attrs.get("value", "")
            return

        kind = "checkbox" if input_type == "checkbox" else (
            "number" if input_type == "number" else "text"
        )
        self.fields.append(
            OfferFormField(
                name=name,
                kind=kind,
                label=None if kind == "checkbox" else self._last_label,
                value=attrs.get("value", ""),
                checked="checked" in attrs,
                required="required" in attrs,
            )
        )
        self._after_price = name == "price"

    def handle_data(self, data):
        for buffer in (self._label, self._feedback):
            if buffer is not None:
                buffer.append(data)
        if self._option is not None:
            self._option["text"].append(data)
        if self._textarea is not None:
            self._textarea.value += data

    def handle_endtag(self, tag):
        if not self._in_form:
            return

        if tag == "form":
            self._in_form = False
            self._done = True
        elif tag == "label" and self._label is not None:
            self._last_label = _clean(self._label) or None
            self._label = None
        elif tag == "textarea":
            self._textarea = None
        elif tag == "option" and self._option is not None:
            option = self._option
            self._select.options.append((option["value"], _clean(option["text"])))
            if option["selected"]:
                self._select.value = option["value"]
            self._option = None
        elif tag == "select":
            self._select = None
        elif tag == "span" and self._feedback is not None:
            if self._after_price and self.currency is None:
                self.currency = _clean(self._feedback) or None
            self._feedback = None


# Words in FunPay's own notices about why a page has no form.
_NOTICE_MARKERS = (
    "заблок", "блокир", "огранич", "обмеж", "не можете", "не можна", "нельзя",
    "забороне", "запрещ", "ban", "restrict", "blocked", "правил", "rules",
    "підтверд", "подтверд", "верифік", "верифиц", "верификац",
    "ліміт", "лимит", "limit", "максимальн", "maximum", "досягн", "достигн",
)


def page_notice(html: str, limit: int = 240) -> str:
    """The sentence of a FunPay page that explains a refusal (or the page title)."""
    import re

    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", html or "")
    title = re.search(r"(?is)<title[^>]*>(.*?)</title>", text)
    text = re.sub(r"(?s)<[^>]+>", "\n", text)
    lines = [" ".join(line.split()) for line in text.split("\n")]
    for line in lines:
        folded = line.casefold()
        if "cookie" in folded or "куки" in folded:  # the site's cookie banner, not a reason
            continue
        if 12 <= len(line) <= limit and any(word in folded for word in _NOTICE_MARKERS):
            return line
    if title:
        return " ".join(title.group(1).split())[:limit]
    return ""


def parse_offer_form(html: str) -> OfferForm:
    parser = _OfferFormParser()
    parser.feed(html)
    parser.close()

    if parser.action is None:
        normalized_html = (html or "").casefold()
        if any(marker in normalized_html for marker in (
            "тип файлов cookie необходим",
            "тип файлів cookie необхід",
            "cookies are required for the site to work",
            "necessary cookies are required",
        )):
            raise FunPayTransientPageError(
                "FunPay замість форми показав сторінку згоди на cookie. "
                "Перевір сесію у браузері; спробу буде відкладено.",
                log_detail="FunPay returned a cookie consent page instead of the offer form.",
            )
        if "Доступ заборонено" in html or "Доступ запрещен" in html:
            raise FunPayPageError(
                "FunPay заборонив доступ до форми лота. "
                "Перевір, що правила продавця прийнято."
            )
        notice = page_notice(html)
        if notice:
            raise FunPayPageError(f"На сторінці FunPay немає форми лота. FunPay пише: «{notice}»")
        raise FunPayPageError("На сторінці FunPay немає форми лота.")

    if "csrf_token" not in parser.hidden:
        raise FunPayPageError("У формі лота FunPay немає csrf_token.")

    return OfferForm(
        action=parser.action,
        hidden=parser.hidden,
        fields=parser.fields,
        currency=parser.currency,
    )


class _OwnOffersParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.offers: list[OwnOffer] = []
        self._offer: dict | None = None
        self._depth = 0
        self._capture: str | None = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = _classes(attrs)

        if self._offer is None:
            if tag == "a" and "tc-item" in classes and attrs.get("data-offer", "").isdigit():
                self._offer = {
                    "id": int(attrs["data-offer"]),
                    "active": "warning" not in classes,
                    "summary": [],
                    "amount": [],
                    "price": None,
                }
            return

        if tag == "div":
            self._depth += 1
            if "tc-desc-text" in classes:
                self._capture = "summary"
            elif "tc-amount" in classes:
                self._capture = "amount"
            elif "tc-price" in classes:
                self._offer["price"] = attrs.get("data-s")

    def handle_data(self, data):
        if self._offer is not None and self._capture:
            self._offer[self._capture].append(data)

    def handle_endtag(self, tag):
        if self._offer is None:
            return

        if tag == "div":
            self._depth -= 1
            self._capture = None
        elif tag == "a":
            offer = self._offer
            self._offer = None
            self._depth = 0

            try:
                price = Decimal(offer["price"]) if offer["price"] else None
            except InvalidOperation:
                price = None

            self.offers.append(
                OwnOffer(
                    offer_id=offer["id"],
                    summary=_clean(offer["summary"]),
                    amount=_clean(offer["amount"]) or None,
                    price=price,
                    is_active=offer["active"],
                )
            )


def parse_own_offers(html: str) -> list[OwnOffer]:
    """Seller's own offers from `/lots/N/trade`."""

    parser = _OwnOffersParser()
    parser.feed(html)
    parser.close()
    return parser.offers
