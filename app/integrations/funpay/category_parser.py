from dataclasses import dataclass
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse
import re


@dataclass(frozen=True)
class FunPayCategoryItem:
    id: int
    name: str
    url: str
    kind: str


class _CategoryHTMLParser(HTMLParser):
    CATEGORY_URL_RE = re.compile(r"^/(?:[a-z]{2}/)?(lots|chips)/(\d+)/?$")

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.categories: list[FunPayCategoryItem] = []
        self._promo_div_stack: list[bool] = []
        self._promo_depth = 0
        self._current_link = None

    def handle_starttag(self, tag, attrs):
        attrs_dict = dict(attrs)

        if tag == "div":
            is_promo = "promo-game-item" in (
                attrs_dict.get("class") or ""
            ).split()
            self._promo_div_stack.append(is_promo)

            if is_promo:
                self._promo_depth += 1

        if tag == "a" and self._promo_depth > 0:
            href = attrs_dict.get("href")

            if href:
                self._current_link = {
                    "href": href,
                    "text": [],
                }

    def handle_data(self, data):
        if self._current_link is not None:
            self._current_link["text"].append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._current_link is not None:
            href = self._current_link["href"]
            name = " ".join(
                "".join(self._current_link["text"]).split()
            )
            self._current_link = None

            parsed = urlparse(href)
            match = self.CATEGORY_URL_RE.fullmatch(parsed.path)

            if not match or not name:
                return

            kind, category_id = match.groups()

            self.categories.append(
                FunPayCategoryItem(
                    id=int(category_id),
                    name=name,
                    url=urljoin("https://funpay.com/", href),
                    kind=kind,
                )
            )

        if tag == "div" and self._promo_div_stack:
            was_promo = self._promo_div_stack.pop()

            if was_promo:
                self._promo_depth -= 1


def parse_categories(html: str) -> list[FunPayCategoryItem]:
    parser = _CategoryHTMLParser()
    parser.feed(html)
    parser.close()

    unique: dict[int, FunPayCategoryItem] = {}

    for category in parser.categories:
        unique.setdefault(category.id, category)

    return list(unique.values())
