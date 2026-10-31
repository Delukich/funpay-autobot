"""Parser of the FunPay homepage game catalog.

Each `div.promo-game-item` block on https://funpay.com/ groups one or more
games (regional variants of the same title share a block):

    <div class="promo-game-item">
      <div class="game-title" data-id="6"><a href="/chips/6/">Aion</a></div>
      <div class="game-title hidden" data-id="24"><a href="/chips/26/">Aion</a></div>
      <div class="btn-group">
        <button data-id="6">RU</button> <button data-id="24">EU, NA</button>
      </div>
      <ul class="list-inline" data-id="6">
        <li><a href="/chips/6/">Золото</a></li> <li><a href="/lots/24/">Аккаунты</a></li>
      </ul>
      <ul class="list-inline hidden" data-id="24">...</ul>
    </div>

`data-id` is the FunPay game ID. The game title link only points to one of
its subcategories, so subcategory names are taken from `ul.list-inline` only.
"""

from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
import re


FUNPAY_BASE_URL = "https://funpay.com/"
CATEGORY_URL_RE = re.compile(r"/(?:[a-z]{2}/)?(lots|chips)/(\d+)/?")


@dataclass(frozen=True)
class FunPayGameItem:
    funpay_id: int
    name: str
    region: str | None
    url: str | None


@dataclass(frozen=True)
class FunPaySubcategoryItem:
    funpay_id: int
    kind: str
    name: str
    url: str
    game_id: int


@dataclass(frozen=True)
class FunPayCatalog:
    games: list[FunPayGameItem]
    subcategories: list[FunPaySubcategoryItem]


def _classes(attrs: dict) -> list[str]:
    return (attrs.get("class") or "").split()


def _int_or_none(value: str | None) -> int | None:
    if value is None or not value.strip().isdigit():
        return None
    return int(value)


def _clean_text(parts: list[str]) -> str:
    return " ".join("".join(parts).split())


class _CatalogHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.games: list[FunPayGameItem] = []
        self.subcategories: list[FunPaySubcategoryItem] = []

        # Stack of open div/ul tags with their role inside a promo block.
        self._stack: list[tuple[str, str | None]] = []
        self._promo_depth = 0

        self._title_game_id: int | None = None
        self._list_game_id: int | None = None
        self._capture: dict | None = None

        self._block_titles: dict[int, tuple[str, str | None]] = {}
        self._block_regions: dict[int, str] = {}

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)
        classes = _classes(attrs_dict)

        if tag in ("div", "ul"):
            role = None

            if tag == "div" and "promo-game-item" in classes:
                role = "promo"
                self._promo_depth += 1
                self._block_titles = {}
                self._block_regions = {}
            elif self._promo_depth and tag == "div" and "game-title" in classes:
                game_id = _int_or_none(attrs_dict.get("data-id"))
                if game_id is not None:
                    role = "title"
                    self._title_game_id = game_id
            elif self._promo_depth and tag == "ul" and "list-inline" in classes:
                game_id = _int_or_none(attrs_dict.get("data-id"))
                if game_id is not None:
                    role = "list"
                    self._list_game_id = game_id

            self._stack.append((tag, role))
            return

        if not self._promo_depth:
            return

        if tag == "button":
            game_id = _int_or_none(attrs_dict.get("data-id"))
            if game_id is not None:
                self._capture = {"type": "region", "game_id": game_id, "text": []}
        elif tag == "a" and self._capture is None:
            href = attrs_dict.get("href")
            if self._title_game_id is not None:
                self._capture = {
                    "type": "title",
                    "game_id": self._title_game_id,
                    "href": href,
                    "text": [],
                }
            elif self._list_game_id is not None and href:
                self._capture = {
                    "type": "subcategory",
                    "game_id": self._list_game_id,
                    "href": href,
                    "text": [],
                }

    def handle_data(self, data):
        if self._capture is not None:
            self._capture["text"].append(data)

    def handle_endtag(self, tag):
        if tag in ("a", "button") and self._capture is not None:
            self._finish_capture(tag)
            return

        if tag not in ("div", "ul") or not self._stack:
            return

        # Tolerate unbalanced markup: pop up to the matching tag.
        while self._stack:
            open_tag, role = self._stack.pop()

            if role == "title":
                self._title_game_id = None
            elif role == "list":
                self._list_game_id = None
            elif role == "promo":
                self._promo_depth -= 1
                self._finish_block()

            if open_tag == tag:
                break

    def _finish_capture(self, tag):
        capture = self._capture
        expected_tag = "button" if capture["type"] == "region" else "a"
        if tag != expected_tag:
            return

        self._capture = None
        text = _clean_text(capture["text"])
        game_id = capture["game_id"]

        if capture["type"] == "region":
            if text:
                self._block_regions[game_id] = text
            return

        if capture["type"] == "title":
            if text:
                href = capture["href"]
                url = urljoin(FUNPAY_BASE_URL, href) if href else None
                self._block_titles.setdefault(game_id, (text, url))
            return

        match = CATEGORY_URL_RE.fullmatch(urlparse(capture["href"]).path)
        if not match or not text:
            return

        kind, funpay_id = match.groups()
        self.subcategories.append(
            FunPaySubcategoryItem(
                funpay_id=int(funpay_id),
                kind=kind,
                name=text,
                url=urljoin(FUNPAY_BASE_URL, capture["href"]),
                game_id=game_id,
            )
        )

    def _finish_block(self):
        # A region label only makes sense when a block has several games.
        has_variants = len(self._block_titles) > 1

        for game_id, (name, url) in self._block_titles.items():
            self.games.append(
                FunPayGameItem(
                    funpay_id=game_id,
                    name=name,
                    region=(
                        self._block_regions.get(game_id)
                        if has_variants
                        else None
                    ),
                    url=url,
                )
            )

        self._block_titles = {}
        self._block_regions = {}


def parse_catalog(html: str) -> FunPayCatalog:
    """Extract games and their subcategories from the FunPay homepage."""

    parser = _CatalogHTMLParser()
    parser.feed(html)
    parser.close()

    games: dict[int, FunPayGameItem] = {}
    for game in parser.games:
        games.setdefault(game.funpay_id, game)

    # lots and chips use separate ID sequences, so the key is (kind, id).
    subcategories: dict[tuple[str, int], FunPaySubcategoryItem] = {}
    for item in parser.subcategories:
        if item.game_id in games:
            subcategories.setdefault((item.kind, item.funpay_id), item)

    return FunPayCatalog(
        games=list(games.values()),
        subcategories=list(subcategories.values()),
    )
