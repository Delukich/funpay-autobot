"""Parsers of the seller's own account pages: balance, sales, profile.

Verified on the real account (2026-11-04):
* `/account/balance` — `<span class="balances-value">0 €</span>` per currency.
* `/orders/trade` — page "Мої продажі"; empty account shows "Порожньо".
* `/users/ID/` — `.param-item` blocks, dates like "22 жовтня, 18:28".

The sale rows (`a.tc-item` linking to `/orders/ID/`, class `warning` = paid
and waiting, `success` = closed; `.tc-date-time`, `.media-user-name`,
`.order-desc`/`.tc-desc-text`, `.text-muted`, `.tc-price[data-s]`) and the
seller rating block follow the parser of the seller's other FunPay tool,
which ran on real sales. This account has no sales or reviews yet, so they
are not verified here.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
from html.parser import HTMLParser
import re


MONTHS = {
    # Russian
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4, "мая": 5, "июня": 6,
    "июля": 7, "августа": 8, "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
    # Ukrainian
    "січня": 1, "лютого": 2, "березня": 3, "квітня": 4, "травня": 5, "червня": 6,
    "липня": 7, "серпня": 8, "вересня": 9, "жовтня": 10, "листопада": 11, "грудня": 12,
}
DATE_RE = re.compile(r"(\d{1,2})\s+(" + "|".join(MONTHS) + r")(?:\s+(\d{4}))?", re.I)
ORDER_URL_RE = re.compile(r"/orders/([A-Za-z0-9]+)/?")
RATING_RE = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:из|з|of)\s*5", re.I)
REVIEWS_RE = re.compile(r"(\d[\d\s]*)\s+(?:отзыв|відгук|review)", re.I)


def parse_funpay_date(text: str, today: date | None = None) -> date | None:
    """Date from "22 жовтня, 18:28" or "3 ноября 2025"; the year is guessed
    so that the date is not in the future."""

    today = today or date.today()
    match = DATE_RE.search(text or "")
    if not match:
        return None

    day, month = int(match.group(1)), MONTHS[match.group(2).lower()]
    year = int(match.group(3)) if match.group(3) else today.year
    try:
        result = date(year, month, day)
    except ValueError:
        return None
    if not match.group(3) and result > today + timedelta(days=1):
        try:
            result = date(year - 1, month, day)
        except ValueError:
            return None
    return result


def _clean(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


def _decimal(value: str | None) -> Decimal | None:
    raw = (value or "").replace(",", ".").replace(" ", "").replace("\xa0", "")
    try:
        return Decimal(raw) if raw else None
    except InvalidOperation:
        return None


@dataclass(frozen=True)
class Balance:
    amount: Decimal
    currency: str


def parse_balances(html: str) -> list[Balance]:
    result = []
    for text in re.findall(r'<span class="balances-value">([^<]*)</span>', html or ""):
        match = re.match(r"\s*([\d\s\xa0.,]+)\s*(\S+)", text)
        if match:
            amount = _decimal(match.group(1))
            if amount is not None:
                result.append(Balance(amount=amount, currency=match.group(2)))
    return result


@dataclass(frozen=True)
class Sale:
    order_id: str
    status: str  # "paid" (waiting for delivery), "closed" or "other"
    title: str
    category: str
    buyer: str
    price: Decimal | None
    currency: str | None
    date: date | None
    url: str


class _SalesParser(HTMLParser):
    CAPTURE = {
        "tc-date-time": "date",
        "tc-date": "date",
        "order-desc": "title",
        "tc-desc-text": "title",
        "text-muted": "category",
        "media-user-name": "buyer",
        "unit": "currency",
    }

    def __init__(self, today: date):
        super().__init__(convert_charrefs=True)
        self.today = today
        self.sales: list[Sale] = []
        self._row: dict | None = None
        # Open captures (field, text parts, depth); they can be nested,
        # e.g. the category inside the order description.
        self._captures: list[tuple[str, list[str], int]] = []
        self._depth = 0

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()

        if self._row is None:
            if tag == "a" and "tc-item" in classes:
                match = ORDER_URL_RE.search(attrs.get("href") or "")
                if match:
                    status = "paid" if "warning" in classes else "closed" if "success" in classes else "other"
                    href = attrs["href"]
                    self._row = {
                        "order_id": match.group(1),
                        "status": status,
                        "url": href if href.startswith("http") else f"https://funpay.com{href}",
                        "price": None,
                    }
                    self._depth = 0
            return

        if tag in ("div", "span"):
            self._depth += 1
            if "tc-price" in classes and self._row["price"] is None:
                self._row["price"] = _decimal(attrs.get("data-s"))
            open_fields = {capture[0] for capture in self._captures}
            for name, field in self.CAPTURE.items():
                if name in classes and field not in self._row and field not in open_fields:
                    self._captures.append((field, [], self._depth))
                    break

    def handle_data(self, data):
        for capture in self._captures:
            capture[1].append(data)

    def handle_endtag(self, tag):
        if self._row is None:
            return
        if tag in ("div", "span"):
            while self._captures and self._captures[-1][2] == self._depth:
                field, parts, _ = self._captures.pop()
                self._row[field] = _clean(parts)
            self._depth -= 1
        elif tag == "a":
            row = self._row
            self._row = None
            self._captures = []
            # The description block also contains the category line.
            category = row.get("category", "")
            title = row.get("title", "")
            if category and title.endswith(category):
                row["title"] = title[: -len(category)].strip()
            self.sales.append(
                Sale(
                    order_id=row["order_id"],
                    status=row["status"],
                    title=row.get("title", ""),
                    category=row.get("category", "") or "Інше",
                    buyer=row.get("buyer", ""),
                    price=row["price"],
                    currency=row.get("currency") or None,
                    date=parse_funpay_date(row.get("date", ""), self.today),
                    url=row["url"],
                )
            )


def parse_sales(html: str, today: date | None = None) -> list[Sale]:
    """Sales from `/orders/trade`, newest first as FunPay lists them."""

    parser = _SalesParser(today or date.today())
    parser.feed(html or "")
    parser.close()
    return parser.sales


@dataclass(frozen=True)
class SellerProfile:
    rating: Decimal | None
    reviews: int
    registered: date | None


def parse_profile(html: str, today: date | None = None) -> SellerProfile:
    rating, reviews, registered = None, 0, None
    for block in re.findall(r'<div class="param-item">(.*?)</div>\s*</div>', html or "", re.S):
        text = _clean(re.sub(r"<[^>]+>", " ", block))
        lowered = text.lower()
        if "рейтинг" in lowered or "rating" in lowered:
            match = RATING_RE.search(text)
            if match:
                rating = _decimal(match.group(1))
            # Count reviews after "з 5", or "5 1 024 відгуки" would read as 51024.
            rest = text[match.end():] if match else text
            match = REVIEWS_RE.search(rest)
            if match:
                reviews = int(re.sub(r"\s", "", match.group(1)))
        if "реєстрац" in lowered or "регистрац" in lowered or "registration" in lowered:
            registered = parse_funpay_date(text, today)
    return SellerProfile(rating=rating, reviews=reviews, registered=registered)
