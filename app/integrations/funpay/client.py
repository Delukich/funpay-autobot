from dataclasses import dataclass
from html.parser import HTMLParser
import json

import httpx

from app.integrations.funpay.offer_detail import OfferDetail, parse_offer_detail

from app.integrations.funpay.offers import (
    FunPayPageError,
    OfferForm,
    OfferSaveResult,
    OwnOffer,
    parse_offer_form,
    parse_own_offers,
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


class FunPayClient:
    """HTTP client for the FunPay web interface.

    One instance keeps one HTTP session: the CSRF token of an offer form
    is valid only within the session that loaded the form. Use it as a
    context manager or call close().
    """

    BASE_URL = "https://funpay.com/"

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
            form.action,
            data=form.to_post_data(values),
            headers={
                # The site's own offer editor sends the form via AJAX.
                "X-Requested-With": "XMLHttpRequest",
                "Referer": self.offer_edit_url(node_id),
            },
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

    def get_offer_detail(self, offer_id: int) -> OfferDetail:
        """Load and parse another seller's offer detail page (read-only)."""
        html = self._get_page(self.offer_detail_url(offer_id))
        return parse_offer_detail(html)

    def get_balance_page(self) -> str:
        return self._get_page(f"{self.BASE_URL}account/balance")

    def get_sales_page(self) -> str:
        """The seller's sales list ("Мої продажі")."""

        return self._get_page(f"{self.BASE_URL}orders/trade")

    def get_profile_page(self, user_id: int) -> str:
        return self._get_page(f"{self.BASE_URL}users/{user_id}/")
