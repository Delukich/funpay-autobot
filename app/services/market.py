"""Market analysis of a FunPay category and a listing suggestion built from it.

The analysis takes patterns from other sellers' offers — prices, which
parameters and words appear in the titles of the strongest offers, how often
they use auto-delivery and emojis. It never copies their texts: the
suggested listing is assembled from the user's own product and parameters.
"""

import math
import re
import statistics
import time
from collections import Counter
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy.orm import Session

from app.core.errors import ServiceError
from app.db.models import Product
from app.db.models.category import CATEGORY_KIND_LOTS
from app.integrations.funpay.client import FunPayClient
from app.integrations.funpay.market import CategoryPage, MarketOffer, parse_category_page
from app.integrations.funpay.offers import FunPayPageError, OfferForm
from app.services.app_settings import max_offers_per_seller, remember_funpay_currency
from app.services.drafts import TITLE_MAX_LENGTH
from app.services.funpay_categories import get_subcategory_with_game


TOP_OFFERS = 20
# Big shops list many similar offers; keep the strongest list varied.
MAX_PER_SELLER = 2
# Offers whose numeric parameters are within this share of the user's values
# count as comparable for the price.
COMPARABLE_TOLERANCE = Decimal("0.3")
MIN_COMPARABLE = 3
CACHE_SECONDS = 600
CENT = Decimal("0.01")

WORD_RE = re.compile(r"[^\W\d_]{3,}", re.UNICODE)
EMOJI_RE = re.compile("[\U0001F300-\U0001FAFF☀-➿⬀-⯿]")
STOP_WORDS = {
    "для", "без", "все", "всё", "или", "как", "это", "так", "под", "при", "что",
    "the", "and", "for", "with", "you", "your",
}

# Page parameter -> offer form field (verified on Aion: data-server ↔ server_id,
# data-f-level ↔ fields[level]).
SPECIAL_FORM_FIELDS = {"server": "server_id", "side": "side_id"}


class MarketError(ServiceError):
    status_code = 422


USER_URL_RE = re.compile(r"funpay\.com/(?:[a-z]{2}/)?users/(\d+)", re.I)
RENTAL_PREFIXES = ("аренд", "оренд", "rent")

# Reasons an offer is left out of the analysis, in the order they are checked.
EXCLUSION_REASONS = {
    "blocked": "чорний список",
    "rating": "рейтинг",
    "reviews": "кількість відгуків",
    "online": "продавець не онлайн",
    "auto": "без автовидачі",
    "rental": "оренда",
    "price": "ціна поза діапазоном",
}


def parse_seller_blocklist(text: str | None) -> tuple[frozenset[str], frozenset[str]]:
    """Nicknames, IDs or profile links, separated by new lines, commas or ";".

    Lines starting with "#" are comments. Returns (nicknames, ids).
    """

    nicks, ids = set(), set()
    for part in re.split(r"[\n,;]+", text or ""):
        value = part.strip().lstrip("@").strip()
        if not value or value.startswith("#"):
            continue
        match = USER_URL_RE.search(value)
        if match:
            ids.add(match.group(1))
        elif value.isdigit():
            ids.add(value)
        else:
            nicks.add(value.casefold())
    return frozenset(nicks), frozenset(ids)


@dataclass(frozen=True)
class OfferFilter:
    """Which other sellers' offers the analysis uses; None/False = no limit."""

    min_rating: int | None = None
    max_rating: int | None = None
    min_reviews: int | None = None
    max_reviews: int | None = None
    online_only: bool = False
    auto_delivery_only: bool = False
    skip_rentals: bool = False
    min_price: Decimal | None = None
    max_price: Decimal | None = None
    seller_blocklist: str = ""

    def validate(self) -> None:
        for low, high, name in (
            (self.min_rating, self.max_rating, "рейтингу"),
            (self.min_reviews, self.max_reviews, "кількості відгуків"),
            (self.min_price, self.max_price, "ціни"),
        ):
            if low is not None and high is not None and low > high:
                raise MarketError(f"Нижня межа {name} більша за верхню.")

    @property
    def blocked(self) -> tuple[frozenset[str], frozenset[str]]:
        return parse_seller_blocklist(self.seller_blocklist)

    def exclusion_reason(
        self,
        offer: MarketOffer,
        blocked: tuple[frozenset[str], frozenset[str]] | None = None,
    ) -> str | None:
        """Why the offer is left out, or None if it passes."""

        nicks, ids = blocked if blocked is not None else self.blocked
        if (offer.seller_id and offer.seller_id in ids) or offer.seller.casefold() in nicks:
            return "blocked"

        # Sellers without reviews have no stars; they count as rating 0.
        rating = offer.rating or 0
        if (self.min_rating is not None and rating < self.min_rating) or (
            self.max_rating is not None and rating > self.max_rating
        ):
            return "rating"
        if (self.min_reviews is not None and offer.reviews < self.min_reviews) or (
            self.max_reviews is not None and offer.reviews > self.max_reviews
        ):
            return "reviews"
        if self.online_only and not offer.online:
            return "online"
        if self.auto_delivery_only and not offer.auto_delivery:
            return "auto"
        if self.skip_rentals and offer.params.get("type", "").casefold().startswith(RENTAL_PREFIXES):
            return "rental"
        if offer.price is not None and (
            (self.min_price is not None and offer.price < self.min_price)
            or (self.max_price is not None and offer.price > self.max_price)
        ):
            return "price"
        return None

    def matches(self, offer: MarketOffer) -> bool:
        return self.exclusion_reason(offer) is None



@dataclass(frozen=True)
class PriceStats:
    count: int
    min: Decimal | None
    p25: Decimal | None
    median: Decimal | None
    p75: Decimal | None
    max: Decimal | None


@dataclass
class ParamUsage:
    id: str
    label: str
    form_field: str | None
    share: float  # share of top offers that specify it
    numeric: bool
    median: str | None
    # Most common values: (value, text, count).
    values: list[tuple[str, str, int]] = field(default_factory=list)
    # Options of the offer form field, for select parameters.
    options: list[tuple[str, str]] = field(default_factory=list)


@dataclass
class MarketAnalysis:
    category_id: int
    node_id: int
    game: str
    category: str
    currency: str | None
    total: int
    # Offers left after the seller filter (before removing promotion).
    matched: int
    filters: OfferFilter
    # Reason -> number of offers left out by the filter.
    excluded: dict[str, int]
    regular: int
    promoted: int
    online_share: float
    auto_share: float
    top_auto_share: float
    top_emoji_share: float
    title_length: int | None
    prices: PriceStats
    top_prices: PriceStats
    recommended_price: Decimal | None
    competitive_price: Decimal | None
    keywords: list[tuple[str, int]]
    params: list[ParamUsage]
    top_offers: list[MarketOffer]
    fetched_at: float
    # All regular offers, for comparable prices; not exposed by the API.
    offers: list[MarketOffer] = field(default_factory=list, repr=False)


# Category id -> (parsed page, offer form, fetch time). Filters are applied
# to the cached page, so changing them does not hit FunPay again.
_cache: dict[int, tuple[CategoryPage, OfferForm, float]] = {}


def _money(value: Decimal | float) -> Decimal:
    return Decimal(str(value)).quantize(CENT, rounding=ROUND_HALF_UP)


def price_stats(prices: list[Decimal]) -> PriceStats:
    if not prices:
        return PriceStats(0, None, None, None, None, None)

    values = sorted(prices)
    if len(values) == 1:
        quartiles = [values[0]] * 3
    else:
        quartiles = statistics.quantiles(values, n=4, method="inclusive")

    return PriceStats(
        count=len(values),
        min=_money(values[0]),
        p25=_money(quartiles[0]),
        median=_money(statistics.median(values)),
        p75=_money(quartiles[2]),
        max=_money(values[-1]),
    )


def offer_score(offer: MarketOffer) -> float:
    """Strength of an offer: seller rating × experience, online, auto-delivery."""

    rating = (offer.rating or 0) / 5
    return rating * math.log1p(offer.reviews) + (0.5 if offer.online else 0) + (0.3 if offer.auto_delivery else 0)


def limit_per_seller(offers: list[MarketOffer], per_seller: int = MAX_PER_SELLER,
                     limit: int | None = None) -> list[MarketOffer]:
    """Keep the order, but at most `per_seller` offers of one seller (0 = no cap)."""
    counts: Counter[str] = Counter()
    result = []
    for offer in offers:
        if per_seller and counts[offer.seller] >= per_seller:
            continue
        counts[offer.seller] += 1
        result.append(offer)
        if limit is not None and len(result) == limit:
            break
    return result


def strongest_offers(offers: list[MarketOffer], limit: int = TOP_OFFERS,
                     per_seller: int = MAX_PER_SELLER) -> list[MarketOffer]:
    """Best offers by score, at most `per_seller` from one seller."""
    return limit_per_seller(sorted(offers, key=offer_score, reverse=True), per_seller, limit)


def title_keywords(offers: list[MarketOffer], exclude: set[str], limit: int = 12) -> list[tuple[str, int]]:
    counts: Counter[str] = Counter()
    for offer in offers:
        words = {word.casefold() for word in WORD_RE.findall(offer.title)}
        counts.update(word for word in words if word not in STOP_WORDS and word not in exclude)
    return [(word, count) for word, count in counts.most_common(limit) if count > 1]


def _is_number(value: str) -> bool:
    return bool(re.fullmatch(r"\d+(?:[.,]\d+)?", value or ""))


def _form_field_name(param_id: str) -> str:
    return SPECIAL_FORM_FIELDS.get(param_id, f"fields[{param_id}]")


def param_usage(
    param_id: str,
    top: list[MarketOffer],
    label: str,
    value_labels: dict[str, str],
    form: OfferForm | None,
) -> ParamUsage:
    values = [offer.params[param_id] for offer in top if offer.params.get(param_id)]

    form_name = _form_field_name(param_id)
    form_field = form.get(form_name) if form is not None else None

    options = [option for option in (form_field.options if form_field else []) if option[0]]
    # Select parameters (server, class...) have numeric IDs but are choices.
    numeric = (
        bool(values)
        and not options
        and param_id not in SPECIAL_FORM_FIELDS
        and all(_is_number(value) for value in values)
    )
    option_text = {value.casefold(): text for value, text in options}

    counted = Counter(values).most_common(5)
    return ParamUsage(
        id=param_id,
        label=(form_field.label if form_field and form_field.label else label),
        form_field=form_name if form_field is not None else None,
        share=len(values) / len(top) if top else 0,
        numeric=numeric,
        median=(
            format(statistics.median(Decimal(v.replace(",", ".")) for v in values), "f")
            if numeric
            else None
        ),
        values=[
            (value, value_labels.get(value) or option_text.get(value.casefold()) or value, count)
            for value, count in counted
        ],
        options=options,
    )


def _load_matched_offers(
    db: Session,
    client: FunPayClient,
    category_id: int,
    use_cache: bool,
    filters: OfferFilter | None,
):
    filters = filters or OfferFilter()
    filters.validate()

    item = get_subcategory_with_game(db, category_id)
    if item is None:
        raise MarketError("Підкатегорію не знайдено.", 404)
    if item.subcategory.kind != CATEGORY_KIND_LOTS:
        raise MarketError("Аналіз доступний лише для категорій лотів, не для валюти.")

    node_id = item.subcategory.funpay_id
    cached = _cache.get(category_id)
    if use_cache and cached and time.time() - cached[2] < CACHE_SECONDS:
        page, form, fetched_at = cached
    else:
        page = parse_category_page(client.get_category_page(node_id))
        form = _optional_form(client, node_id)
        fetched_at = time.time()
        _cache[category_id] = (page, form, fetched_at)

    priced = [offer for offer in page.offers if offer.price is not None]
    if not priced:
        raise MarketError("У цій категорії зараз немає лотів інших продавців.", 404)

    blocked = filters.blocked
    offers = []
    excluded: Counter[str] = Counter()
    for offer in priced:
        reason = filters.exclusion_reason(offer, blocked)
        if reason is None:
            offers.append(offer)
        else:
            excluded[reason] += 1

    if not offers:
        details = ", ".join(
            f"{EXCLUSION_REASONS[reason]}: {count}" for reason, count in excluded.most_common()
        )
        raise MarketError(
            f"Жоден із {len(priced)} лотів не підходить під фільтр ({details}). Розшир його.",
            404,
        )

    # Paid promotion is shown first regardless of quality; keep it out.
    regular = [offer for offer in offers if not offer.promoted] or offers
    return item, page, form, fetched_at, priced, offers, excluded, regular


def _optional_form(client: FunPayClient, node_id: int):
    """The new-lot form, or None when FunPay does not offer it (category at its limit)."""
    try:
        return client.get_offer_form(node_id)
    except FunPayPageError:
        return None


def cached_page_and_form(client: FunPayClient, category_id: int, node_id: int, require_form: bool = True):
    """Category page and offer form, reusing the analysis cache (fewer FunPay hits).

    The form is for reading field structure only; publishing loads a fresh one.
    Read-only callers pass require_form=False: they work in a full category too
    (the form is then None). Copying keeps require_form=True, so a category at
    its limit still reports FunPay's own notice.
    """
    cached = _cache.get(category_id)
    if cached and time.time() - cached[2] < CACHE_SECONDS and (cached[1] is not None or not require_form):
        return cached[0], cached[1]
    page = cached[0] if cached and time.time() - cached[2] < CACHE_SECONDS else parse_category_page(
        client.get_category_page(node_id))
    form = client.get_offer_form(node_id) if require_form else _optional_form(client, node_id)
    _cache[category_id] = (page, form, time.time())
    return page, form


COPY_SORTS = ("strongest", "cheapest", "reviews")


def rank_candidates(regular: list[MarketOffer], sort: str = "strongest",
                    per_seller: int = MAX_PER_SELLER) -> list[MarketOffer]:
    """Order for copying (strongest, cheapest or most reviewed), at most
    `per_seller` offers of one seller in any order (0 = no cap)."""
    if sort == "cheapest":
        ordered = sorted(regular, key=lambda offer: (offer.price is None, offer.price or 0, -offer_score(offer)))
    elif sort == "reviews":
        ordered = sorted(regular, key=lambda offer: (-offer.reviews, -offer_score(offer)))
    else:
        ordered = sorted(regular, key=offer_score, reverse=True)
    return limit_per_seller(ordered, per_seller)


@dataclass
class CandidateOverview:
    total: int  # other sellers' priced offers in the category
    matched: int  # passing the filter
    excluded: dict[str, int]
    ranked: list[MarketOffer]


def candidate_overview(
    db: Session,
    client: FunPayClient,
    category_id: int,
    filters: OfferFilter | None = None,
    sort: str = "strongest",
    use_cache: bool = True,
    per_seller: int = MAX_PER_SELLER,
) -> CandidateOverview:
    _, _, _, _, priced, offers, excluded, regular = _load_matched_offers(
        db, client, category_id, use_cache, filters
    )
    return CandidateOverview(
        total=len(priced), matched=len(offers), excluded=dict(excluded),
        ranked=rank_candidates(regular, sort, per_seller),
    )


def copy_candidates(
    db: Session,
    client: FunPayClient,
    category_id: int,
    filters: OfferFilter | None = None,
    use_cache: bool = True,
    sort: str = "strongest",
    per_seller: int | None = None,
) -> list[MarketOffer]:
    """All offers that pass the filter, in copying order (for auto-copying)."""
    *_, regular = _load_matched_offers(db, client, category_id, use_cache, filters)
    if per_seller is None:
        per_seller = max_offers_per_seller(db)
    return rank_candidates(regular, sort, per_seller)


def analyze_category(
    db: Session,
    client: FunPayClient,
    category_id: int,
    use_cache: bool = True,
    filters: OfferFilter | None = None,
) -> MarketAnalysis:
    filters = filters or OfferFilter()
    item, page, form, fetched_at, priced, offers, excluded, regular = _load_matched_offers(
        db, client, category_id, use_cache, filters
    )
    node_id = item.subcategory.funpay_id
    remember_funpay_currency(
        db, next((offer.currency for offer in offers if offer.currency), None) or (form.currency if form else None)
    )
    top = strongest_offers(regular, per_seller=max_offers_per_seller(db))

    exclude = {word.casefold() for word in WORD_RE.findall(f"{item.game.name} {item.subcategory.name}")}
    param_ids = sorted({key for offer in top for key in offer.params})
    params = [
        param_usage(
            param_id,
            top,
            page.labels.get(param_id, param_id),
            page.value_labels.get(param_id, {}),
            form,
        )
        for param_id in param_ids
    ]
    params.sort(key=lambda usage: usage.share, reverse=True)

    all_prices = price_stats([offer.price for offer in regular])
    top_prices = price_stats([offer.price for offer in top])

    analysis = MarketAnalysis(
        category_id=category_id,
        node_id=node_id,
        game=item.game.name + (f" ({item.game.region})" if item.game.region else ""),
        category=item.subcategory.name,
        currency=next((offer.currency for offer in offers if offer.currency), None) or (form.currency if form else None),
        total=len(priced),
        matched=len(offers),
        filters=filters,
        excluded=dict(excluded),
        regular=len(regular),
        promoted=sum(offer.promoted for offer in offers),
        online_share=sum(offer.online for offer in regular) / len(regular),
        auto_share=sum(offer.auto_delivery for offer in regular) / len(regular),
        top_auto_share=sum(offer.auto_delivery for offer in top) / len(top),
        top_emoji_share=sum(bool(EMOJI_RE.search(offer.title)) for offer in top) / len(top),
        title_length=int(statistics.median(len(offer.title) for offer in top)),
        prices=all_prices,
        top_prices=top_prices,
        recommended_price=all_prices.median,
        competitive_price=all_prices.p25,
        keywords=title_keywords(top, exclude),
        params=params,
        top_offers=top,
        fetched_at=fetched_at,
        offers=regular,
    )
    return analysis


@dataclass
class ListingSuggestion:
    title: str
    description: str
    price: Decimal | None
    extra_fields: dict[str, str]
    notes: list[str]
    comparable: PriceStats | None = None


def _number(value: str) -> Decimal | None:
    try:
        return Decimal(value.replace(",", "."))
    except (ArithmeticError, ValueError):
        return None


def comparable_offers(
    analysis: MarketAnalysis,
    values: dict[str, str],
) -> list[MarketOffer]:
    """Offers with parameters close to the user's ones."""

    usages = {usage.id: usage for usage in analysis.params}
    result = []

    for offer in analysis.offers:
        matches = True
        for key, value in values.items():
            usage = usages.get(key)
            other = offer.params.get(key)
            if usage is None or not other:
                continue
            if usage.numeric:
                mine, theirs = _number(value), _number(other)
                if mine is None or theirs is None:
                    continue
                if abs(theirs - mine) > abs(mine) * COMPARABLE_TOLERANCE:
                    matches = False
                    break
            elif other.casefold() != value.casefold():
                matches = False
                break
        if matches:
            result.append(offer)

    return result


def _param_text(usage: ParamUsage, value: str) -> str:
    text = next((label for option, label in usage.options if option == value), None)
    if text is None:
        text = next((label for option, label, _ in usage.values if option == value), value)
    return text


def suggest_listing(
    analysis: MarketAnalysis,
    product: Product,
    param_values: dict[str, str],
    price_strategy: str = "recommended",
    auto_delivery: bool = False,
) -> ListingSuggestion:
    """A new listing from the user's product, shaped like the strongest offers."""

    usages = {usage.id: usage for usage in analysis.params}
    values = {key: str(value).strip() for key, value in param_values.items() if str(value).strip()}

    # Title: product name + parameters most top sellers show in their titles.
    parts = [product.name.strip()]
    for usage in analysis.params:
        value = values.get(usage.id)
        if value and usage.share >= 0.5:
            text = _param_text(usage, value)
            parts.append(f"{text} {usage.label.lower()}" if usage.numeric else text)
    title = " | ".join(part for part in parts if part)[:TITLE_MAX_LENGTH]

    lines = []
    if product.description:
        lines += [product.description.strip(), ""]
    shown = [(usages[key], value) for key, value in values.items() if key in usages]
    if shown:
        lines.append("Параметри:")
        lines += [f"• {usage.label}: {_param_text(usage, value)}" for usage, value in shown]
        lines.append("")
    lines.append(
        "Видача: автоматично одразу після оплати."
        if auto_delivery
        else "Видача: вручну після оплати, щойно я буду онлайн."
    )

    # Prices depend on parameters (an account with 50k cups is not a starter
    # account), so compare with similar offers when there are enough of them.
    comparable = None
    notes = []
    if values:
        similar = comparable_offers(analysis, values)
        if len(similar) >= MIN_COMPARABLE:
            comparable = price_stats([offer.price for offer in similar])
        else:
            notes.append(
                f"Схожих лотів замало ({len(similar)}), ціна порахована по всій категорії."
            )

    base = comparable or analysis.prices
    price = {
        "recommended": base.median,
        "competitive": base.p25,
        "product": product.sale_price,
    }.get(price_strategy, base.median)

    extra_fields = {}
    for key, value in values.items():
        usage = usages.get(key)
        if usage is None or usage.form_field is None:
            continue
        if usage.options:
            # Page values are lowercased; the form expects its own spelling.
            match = next((option for option, _ in usage.options if option.casefold() == value.casefold()), None)
            if match is None:
                continue
            value = match
        extra_fields[usage.form_field] = value

    if analysis.top_auto_share >= 0.5 and not auto_delivery:
        notes.append(
            f"{round(analysis.top_auto_share * 100)}% найсильніших лотів мають автовидачу — "
            "додай товари для автовидачі, якщо можеш."
        )
    if analysis.title_length and len(title) < analysis.title_length * 0.5:
        notes.append(
            f"Типова назва в кращих лотах — близько {analysis.title_length} символів; "
            "додай у назву ключові деталі твого товару."
        )
    if analysis.keywords:
        notes.append(
            "Слова, які часто є в назвах кращих лотів: "
            + ", ".join(word for word, _ in analysis.keywords[:8])
            + ". Використовуй ті, що правдиво описують твій товар."
        )
    missing = [usage.label for usage in analysis.params if usage.share >= 0.5 and usage.id not in values]
    if missing:
        notes.append("Кращі продавці вказують: " + ", ".join(missing) + ".")

    return ListingSuggestion(
        title=title,
        description="\n".join(lines).strip(),
        price=price,
        extra_fields=extra_fields,
        notes=notes,
        comparable=comparable,
    )
