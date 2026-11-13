"""Find the competitor offer a bot copy was made from, by the copy's title.

When a buyer pays for one of your lots, FunPay shows the lot's title (with
emojis, sometimes with category parameters appended: "<title>, Акции, ...").
Paste it here to get the original competitor offer the bot copied.
"""

import re
import unicodedata
from dataclasses import dataclass
from difflib import SequenceMatcher

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.models import ListingDraft, Publication

# Emoji, pictographs, keycaps, variation selectors, zero-width joiners.
_DROP_CATEGORIES = {"So", "Sk", "Cf", "Mn", "Me", "Cs", "Co"}
_WORD_RE = re.compile(r"\w+", re.UNICODE)
SIMILAR_THRESHOLD = 0.6
MAX_RESULTS = 5


def normalize(text: str | None) -> list[str]:
    """Words of a title without emojis, case and punctuation."""
    text = unicodedata.normalize("NFKC", text or "").casefold()
    text = "".join(" " if unicodedata.category(ch) in _DROP_CATEGORIES else ch for ch in text)
    return [word for word in _WORD_RE.findall(text) if word != "_"]


@dataclass
class OriginalMatch:
    match: str  # exact | with_params | similar
    score: float
    draft: ListingDraft
    publication: Publication | None


def _score(query: list[str], title: list[str]) -> tuple[str, float] | None:
    if not query or not title:
        return None
    if query == title:
        return "exact", 1.0
    # FunPay appends category parameters after a comma: the words still start
    # with the full title. A pasted title may also be cut off at the end.
    if query[: len(title)] == title or (len(query) >= 3 and title[: len(query)] == query):
        return "with_params", 0.95
    ratio = SequenceMatcher(None, " ".join(query), " ".join(title)).ratio()
    if ratio >= SIMILAR_THRESHOLD:
        return "similar", round(ratio, 3)
    return None


def find_originals(db: Session, title: str) -> list[OriginalMatch]:
    """Bot copies whose title matches `title`, best first."""
    query = normalize(title)
    if not query:
        return []
    drafts = db.scalars(
        select(ListingDraft).where(
            ListingDraft.source_offer_id.is_not(None),
            ListingDraft.source_kind.is_distinct_from("own"),
        )
    ).all()

    found: list[OriginalMatch] = []
    for draft in drafts:
        best = None
        for candidate in (draft.title, draft.title_en):
            result = _score(query, normalize(candidate))
            if result and (best is None or result[1] > best[1]):
                best = result
        if best is None:
            continue
        publication = db.scalar(
            select(Publication)
            .where(Publication.draft_id == draft.id)
            .order_by(
                (Publication.status == "published").desc(),
                Publication.id.desc(),
            )
        )
        found.append(OriginalMatch(best[0], best[1], draft, publication))

    found.sort(key=lambda item: (item.score, item.publication is not None), reverse=True)
    if found and found[0].match != "similar":
        # A sure match hides weaker guesses.
        found = [item for item in found if item.match != "similar"]
    return found[:MAX_RESULTS]
