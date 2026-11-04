"""Parser for a FunPay offer detail page."""

from dataclasses import dataclass, field
from html.parser import HTMLParser
import re


@dataclass
class OfferDetail:
    offer_id: int | None = None
    seller_id: str | None = None
    seller: str | None = None
    auto_delivery: bool = False
    params: dict[str, str] = field(default_factory=dict)
    short_description: str = ""
    description: str = ""
    images: list[str] = field(default_factory=list)


@dataclass
class _Node:
    tag: str
    attrs: dict[str, str]
    children: list = field(default_factory=list)

    def text(self) -> str:
        return "".join(
            child.text() if isinstance(child, _Node) else child
            for child in self.children
        )

    def descendants(self):
        for child in self.children:
            if isinstance(child, _Node):
                yield child
                yield from child.descendants()

    def has_class(self, name: str) -> bool:
        return name in (self.attrs.get("class") or "").split()


class _TreeParser(HTMLParser):
    VOID_TAGS = {
        "area", "base", "br", "col", "embed", "hr", "img",
        "input", "link", "meta", "param", "source", "track", "wbr",
    }

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.root = _Node("document", {})
        self.stack = [self.root]

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, dict(attrs))
        self.stack[-1].children.append(node)
        if tag not in self.VOID_TAGS:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        self.stack[-1].children.append(_Node(tag, dict(attrs)))

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                del self.stack[index:]
                break

    def handle_data(self, data):
        self.stack[-1].children.append(data)


def _normalise(value: str) -> str:
    return " ".join(value.split())


def _value_without_heading(node: _Node) -> str:
    parts = []

    def walk(current):
        for child in current.children:
            if isinstance(child, str):
                parts.append(child)
            elif child.tag not in ("h5", "script", "style"):
                walk(child)
                if child.tag == "br":
                    parts.append(" ")

    walk(node)
    return _normalise(" ".join(parts))


def parse_offer_detail(html: str) -> OfferDetail:
    parser = _TreeParser()
    parser.feed(html)
    parser.close()
    root = parser.root

    result = OfferDetail()

    param_list = next(
        (node for node in root.descendants() if node.has_class("param-list")),
        None,
    )

    if param_list:
        rows = [
            node for node in param_list.descendants()
            if node.tag == "div"
            and "row" in (node.attrs.get("class") or "").split()
        ]

        if rows:
            for item in rows[0].descendants():
                if not item.has_class("param-item"):
                    continue

                heading = next(
                    (child for child in item.descendants() if child.tag == "h5"),
                    None,
                )
                if heading:
                    label = _normalise(heading.text()).rstrip(":")
                    value = _value_without_heading(item)
                    if label and value:
                        result.params[label] = value

        for item in param_list.descendants():
            if not item.has_class("param-item"):
                continue

            heading = next(
                (child for child in item.descendants() if child.tag == "h5"),
                None,
            )
            if not heading:
                continue

            label = _normalise(heading.text()).rstrip(":")
            value = _value_without_heading(item)

            if label.startswith("\u041a\u043e\u0440\u043e\u0442\u043a\u0438\u0439 \u043e\u043f\u0438\u0441"):
                result.short_description = value
            elif label.startswith("\u0414\u043e\u043a\u043b\u0430\u0434\u043d\u0438\u0439 \u043e\u043f\u0438\u0441"):
                result.description = value

    for node in root.descendants():
        if node.has_class("product-page-with-chat"):
            chat = next(
                (item for item in node.descendants()
                 if item.attrs.get("data-offer")),
                None,
            )
            if chat:
                match = re.search(r"lot:(\d+)", chat.attrs["data-offer"])
                if match:
                    result.offer_id = int(match.group(1))
                result.seller_id = chat.attrs.get("data-seller")

        if node.has_class("offer-header-auto-dlv-label"):
            result.auto_delivery = True

        if node.has_class("media-user-name") and not result.seller:
            result.seller = _normalise(node.text()) or None

        if node.has_class("attachments-item"):
            for item in node.descendants():
                if item.tag == "a" and item.attrs.get("href"):
                    url = item.attrs["href"].strip()
                    if url.startswith(("https://", "http://")):
                        if url not in result.images:
                            result.images.append(url)
                    break

    return result
