from dataclasses import dataclass
from html.parser import HTMLParser
import json

import httpx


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
    BASE_URL = "https://funpay.com/"

    def __init__(self, golden_key: str, timeout: float = 20.0):
        if not golden_key or not golden_key.strip():
            raise ValueError("FunPay golden key is not configured.")
        self._golden_key = golden_key.strip()
        self._timeout = timeout

    def get_account_info(self) -> FunPayAccountInfo:
        with httpx.Client(
            timeout=self._timeout,
            follow_redirects=True,
            headers={"User-Agent": "Mozilla/5.0"},
            cookies={"golden_key": self._golden_key},
        ) as client:
            response = client.get(self.BASE_URL)
            response.raise_for_status()

        parser = _AppDataParser()
        parser.feed(response.text)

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
