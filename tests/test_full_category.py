import pytest

from app.integrations.funpay.offers import FunPayPageError
from app.services import market
from tests.test_market import FakeClient, aion_category  # noqa: F401  (fixtures)


class FullCategoryClient(FakeClient):
    """FunPay offers no new-lot form: the category is at its limit."""

    def get_offer_form(self, node_id):
        raise FunPayPageError("На сторінці FunPay немає форми лота. FunPay пише: «Досягнуто ліміт лотів»")


@pytest.fixture(autouse=True)
def clean_cache():
    market._cache.clear()
    yield
    market._cache.clear()


def test_the_market_can_be_read_in_a_full_category(api_session_factory, aion_category):
    # Preview of candidates and the copy order need only the category page.
    with api_session_factory() as db:
        ranked = market.copy_candidates(db, FullCategoryClient(), aion_category)
        overview = market.candidate_overview(db, FullCategoryClient(), aion_category)
    assert ranked and overview.matched > 0


def test_the_analysis_also_works_without_the_form(api_session_factory, aion_category):
    with api_session_factory() as db:
        analysis = market.analyze_category(db, FullCategoryClient(), aion_category)
    assert analysis.total > 0


def test_copying_still_reports_the_limit_notice():
    client = FullCategoryClient()
    # Read-only callers get the page and no form...
    page, form = market.cached_page_and_form(client, 1, 44, require_form=False)
    assert page.offers and form is None
    # ...but a copy asks for the form and gets FunPay's own notice, even if the page is cached.
    with pytest.raises(FunPayPageError, match="ліміт"):
        market.cached_page_and_form(client, 1, 44)
