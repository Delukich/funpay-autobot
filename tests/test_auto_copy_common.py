"""Common auto-copy criteria: shared by every category that has no own ones."""

from app.db.models import AppSettings, AutoCopyCategory, FunPayCategory
from app.services import auto_copy


def add_category(client, category_id, **body):
    response = client.post("/api/auto-copy/categories", json={"category_id": category_id, **body})
    assert response.status_code == 201, response.text
    return response.json()


def by_category(state, category_id):
    return next(item for item in state["categories"] if item["category"]["id"] == category_id)


def second_category(api_session_factory, catalog):
    with api_session_factory() as db:
        item = FunPayCategory(kind="lots", funpay_id=3487, name="Предмети", parent_id=catalog["game"])
        db.add(item)
        db.commit()
        return item.id


def test_common_criteria_apply_to_following_categories_only(client, catalog, api_session_factory):
    other = second_category(api_session_factory, catalog)
    add_category(client, catalog["active"])  # follows the common criteria
    add_category(client, other, filters={"min_rating": 5}, sort_by="reviews")  # own ones

    state = client.put("/api/auto-copy/common", json={
        "filters": {"min_reviews": 30, "online_only": True}, "sort_by": "cheapest",
    }).json()
    assert state["common"]["criteria"] == "відгуків від 30 · лише онлайн · порядок: найдешевші"
    assert state["common"]["following"] == 1

    common = by_category(state, catalog["active"])
    assert (common["own_filters"], common["own_sort"]) == (False, False)
    assert common["filters"]["min_reviews"] == 30 and common["sort_by"] == "cheapest"

    own = by_category(state, other)
    assert (own["own_filters"], own["own_sort"]) == (True, True)
    assert own["filters"]["min_reviews"] is None and own["filters"]["min_rating"] == 5
    assert own["sort_by"] == "reviews"


def test_common_falls_back_to_market_filter_until_set(client, catalog):
    client.put("/api/settings/market-filters", json={"min_rating": 4})
    state = add_category(client, catalog["active"])
    assert state["common"]["filters"]["min_rating"] == 4
    assert by_category(state, catalog["active"])["filters"]["min_rating"] == 4

    state = client.put("/api/auto-copy/common", json={"filters": {"min_reviews": 10}}).json()
    assert state["common"]["filters"]["min_rating"] is None  # own common criteria now
    assert by_category(state, catalog["active"])["filters"]["min_reviews"] == 10


def test_invalid_common_criteria_are_refused(client, catalog):
    response = client.put("/api/auto-copy/common", json={"filters": {"min_price": "10", "max_price": "1"}})
    assert response.status_code == 422
    assert client.put("/api/auto-copy/common", json={"sort_by": "random"}).status_code == 422


def test_category_goes_back_to_common(client, catalog, api_session_factory):
    entry = add_category(client, catalog["active"], filters={"min_rating": 5}, sort_by="reviews")["categories"][0]
    state = client.patch(f"/api/auto-copy/categories/{entry['id']}", json={"use_common": True}).json()
    row = state["categories"][0]
    assert (row["own_filters"], row["own_sort"], row["sort_by"]) == (False, False, "strongest")
    with api_session_factory() as db:
        stored = db.get(AutoCopyCategory, entry["id"])
        assert (stored.filters, stored.sort_by) == (None, None)


def test_changing_common_criteria_reopens_exhausted_followers(client, catalog, api_session_factory):
    other = second_category(api_session_factory, catalog)
    follower = add_category(client, catalog["active"])["categories"][0]
    own = by_category(add_category(client, other, filters={"min_rating": 5}, sort_by="reviews"), other)
    with api_session_factory() as db:
        for entry_id in (follower["id"], own["id"]):
            db.get(AutoCopyCategory, entry_id).status = "exhausted"
        db.commit()

    state = client.put("/api/auto-copy/common", json={"filters": {"min_rating": 1}}).json()
    assert by_category(state, catalog["active"])["status"] == "active"
    assert by_category(state, other)["status"] == "exhausted"  # own criteria did not change


def test_background_copy_uses_common_criteria(api_session_factory, catalog):
    with api_session_factory() as db:
        db.add(AppSettings(id=1, auto_copy_filters={"min_reviews": 7}, auto_copy_sort="reviews",
                           market_filters={"min_rating": 5}))
        entry = AutoCopyCategory(category_id=catalog["active"], position=1)
        db.add(entry)
        db.commit()
        app = db.get(AppSettings, 1)
        assert auto_copy.entry_filter(entry, app).min_reviews == 7
        assert auto_copy.entry_filter(entry, app).min_rating is None
        assert auto_copy.entry_sort(entry, app) == "reviews"

        entry.filters, entry.sort_by = {"min_rating": 3}, "cheapest"
        assert auto_copy.entry_filter(entry, app).min_rating == 3
        assert auto_copy.entry_sort(entry, app) == "cheapest"
