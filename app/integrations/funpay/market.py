"""Parser of a public FunPay category page (`/lots/N/`): other sellers' offers.

Verified on real pages (2026-11-03). Each offer is
`<a href=".../lots/offer?id=ID" class="tc-item [offer-promoted]" data-online="1"
data-auto="1" data-server="195" data-side="12" data-f-level="41" ...>` with
`.tc-desc-text` (title), `.media-user-name` (seller), `.rating-stars rating-N`,
`.rating-mini-count` (reviews), `.tc-price[data-s]` and `.unit` (currency);
the seller ID is in `data-href=".../users/ID/"` of the avatar or name.
`offer-promoted` marks paid promotion. Filter labels come from
`div.form-group.lot-field[data-id] > label.control-label`.
"""

from dataclasses import dataclass, field
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import re


OFFER_URL_RE = re.compile(r"/lots/offer\?id=(\d+)")
USER_URL_RE = re.compile(r"/users/(\d+)/?")
RATING_RE = re.compile(r"\brating-(\d)\b")


@dataclass
class MarketOffer:
    offer_id: int
    url: str
    title: str = ""
    price: Decimal | None = None
    amount: str | None = None
    currency: str | None = None
    seller: str = ""
    seller_id: str | None = None
    rating: int | None = None
    reviews: int = 0
    online: bool = False
    auto_delivery: bool = False
    promoted: bool = False
    # Category parameters as in the page, e.g. {"level": "41", "server": "195"}.
    params: dict[str, str] = field(default_factory=dict)


@dataclass
class CategoryPage:
    offers: list[MarketOffer]
    # Parameter id -> label, e.g. {"cup": "Кубков", "server": "Сервер"}.
    labels: dict[str, str]
    # Parameter id -> {value -> text}, e.g. {"server": {"195": "(FR) Ragnarok"}}.
    value_labels: dict[str, dict[str, str]]


def _classes(attrs: dict) -> list[str]:
    return (attrs.get("class") or "").split()


def _clean(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _CategoryPageParser(HTMLParser):
    CAPTURE_CLASSES = {
        "tc-desc-text": "title",
        "media-user-name": "seller",
        "rating-mini-count": "reviews",
        "tc-amount": "amount",
        "unit": "currency",
        "tc-server": "server",
        "tc-side": "side",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.offers: list[MarketOffer] = []
        self.labels: dict[str, str] = {}
        self.value_labels: dict[str, dict[str, str]] = {}

        self._offer: MarketOffer | None = None
        self._capture: tuple[str, list[str], int] | None = None
        self._depth = 0
        self._filter_id: str | None = None
        self._filter_depth = 0
        self._label: list[str] | None = None
        # (tag, value, text parts) of a filter <option>/<button> being read.
        self._choice: tuple[str, str, list[str]] | None = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = _classes(attrs)

        if self._offer is None:
            if tag == "a" and "tc-item" in classes:
                match = OFFER_URL_RE.search(attrs.get("href") or "")
                if match:
                    self._start_offer(int(match.group(1)), attrs, classes)
                return

            if tag == "div" and "lot-field" in classes and attrs.get("data-id"):
                self._filter_id = attrs["data-id"]
                self._filter_depth = 1
            elif self._filter_id is None:
                pass
            elif tag == "div":
                self._filter_depth += 1
            elif tag == "label" and "control-label" in classes:
                self._label = []
            elif tag in ("option", "button") and "value" in attrs:
                # Select filters name themselves with an empty placeholder
                # option; options and radio buttons map values to visible text.
                self._choice = (tag, attrs.get("value") or "", [])
            return

        if self._offer.seller_id is None:
            match = USER_URL_RE.search(attrs.get("data-href") or "")
            if match:
                self._offer.seller_id = match.group(1)

        if tag in ("div", "span"):
            self._depth += 1
            if "rating-stars" in classes:
                match = RATING_RE.search(attrs.get("class", ""))
                if match:
                    self._offer.rating = int(match.group(1))
            if "tc-price" in classes:
                try:
                    self._offer.price = Decimal(attrs.get("data-s", ""))
                except InvalidOperation:
                    pass
            for name, target in self.CAPTURE_CLASSES.items():
                if name in classes and self._capture is None:
                    self._capture = (target, [], self._depth)

    def _start_offer(self, offer_id, attrs, classes):
        params = {}
        for name, value in attrs.items():
            if name.startswith("data-f-"):
                params[name[len("data-f-"):]] = value or ""
            elif name in ("data-server", "data-side"):
                params[name[len("data-"):]] = value or ""

        self._offer = MarketOffer(
            offer_id=offer_id,
            url=f"https://funpay.com/lots/offer?id={offer_id}",
            online=attrs.get("data-online") == "1",
            auto_delivery=attrs.get("data-auto") == "1",
            promoted="offer-promoted" in classes,
            params=params,
        )
        self._depth = 0

    def handle_data(self, data):
        if self._capture is not None:
            self._capture[1].append(data)
        elif self._label is not None:
            self._label.append(data)
        elif self._choice is not None:
            self._choice[2].append(data)

    def handle_endtag(self, tag):
        if self._offer is None:
            if tag == "label" and self._label is not None:
                text = _clean(self._label)
                if text:
                    # An explicit label beats a select placeholder.
                    self.labels[self._filter_id] = text
                self._label = None
            elif self._choice is not None and tag == self._choice[0]:
                _, value, parts = self._choice
                self._choice = None
                text = _clean(parts)
                if text and value:
                    self.value_labels.setdefault(self._filter_id, {}).setdefault(value, text)
                elif text and tag == "option":
                    self.labels.setdefault(self._filter_id, text)
            elif tag == "div" and self._filter_id is not None:
                self._filter_depth -= 1
                if self._filter_depth == 0:
                    self._filter_id = None
            return

        if tag in ("div", "span"):
            if self._capture is not None and self._capture[2] == self._depth:
                target, parts, _ = self._capture
                self._capture = None
                self._store(target, _clean(parts))
            self._depth -= 1
        elif tag == "a":
            self.offers.append(self._offer)
            self._offer = None
            self._capture = None

    def _store(self, target, text):
        offer = self._offer
        if target == "reviews":
            offer.reviews = int(text) if text.isdigit() else 0
        elif target == "amount":
            offer.amount = text or None
        elif target in ("server", "side"):
            value = offer.params.get(target)
            if value and text:
                self.value_labels.setdefault(target, {}).setdefault(value, text)
        elif target == "currency":
            offer.currency = offer.currency or text or None
        else:
            setattr(offer, target, text)


def parse_category_page(html: str) -> CategoryPage:
    parser = _CategoryPageParser()
    parser.feed(html)
    parser.close()

    labels = dict(parser.labels)
    # Server/side columns have headers instead of filter labels.
    labels.setdefault("server", "Сервер")
    labels.setdefault("side", "Сторона")

    return CategoryPage(
        offers=parser.offers,
        labels=labels,
        value_labels=parser.value_labels,
    )
