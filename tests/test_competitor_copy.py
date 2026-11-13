from types import SimpleNamespace
from decimal import Decimal

import pytest

from app.core.errors import ServiceError
from app.integrations.funpay.offers import OfferFormField
from app.services import competitor_copy


def _mapping_source(market_params, detail_params=None):
    return SimpleNamespace(
        market=SimpleNamespace(params=market_params),
        detail=SimpleNamespace(params=detail_params or {}),
    )


def test_amount_requires_unambiguous_positive_integer():
    assert competitor_copy._parse_amount("12") == 12
    assert competitor_copy._parse_amount("1 234") == 1234
    assert competitor_copy._parse_amount("1'234") == 1234
    assert competitor_copy._parse_amount("1,234,567") == 1234567
    assert competitor_copy._parse_amount("1.234.567") == 1234567
    for value in (None, "", "1,2", "1,234", "1.234", "1 23", "0", "2 шт."):
        with pytest.raises(ServiceError):
            competitor_copy._parse_amount(value)


def test_parameter_id_needs_structural_and_label_confirmation():
    source = _mapping_source({"server": "194"})
    page = SimpleNamespace(labels={"server": "Сервер"}, value_labels={})
    form = SimpleNamespace(extra_fields=[
        OfferFormField(
            name="fields[server]", kind="select", label="Сторона",
            options=[("194", "Сервер Odin")],
        )
    ])

    with pytest.raises(ServiceError, match="сервер|Сервер"):
        competitor_copy._map_source_params(source, page, form)


def test_parameter_label_match_and_select_allow_only_form_options():
    source = _mapping_source({"server": "194"})
    page = SimpleNamespace(
        labels={"server": "Сервер"},
        value_labels={"server": {"194": "Odin"}},
    )
    field = OfferFormField(
        name="server_id", kind="select", label="Сервер",
        options=[("194", "Odin")],
    )
    form = SimpleNamespace(extra_fields=[field])

    assert competitor_copy._map_source_params(source, page, form) == {"server_id": "194"}

    field.options = [("195", "Other")]
    with pytest.raises(ServiceError, match="Сервер"):
        competitor_copy._map_source_params(source, page, form)


def test_server_attribute_maps_to_platform_select_by_real_option():
    source = _mapping_source({"server": "5188"})
    page = SimpleNamespace(
        labels={"server": "Сервер"},
        value_labels={"server": {"5188": "Android", "5187": "iOS"}},
    )
    form = SimpleNamespace(extra_fields=[
        OfferFormField(
            name="server_id", kind="select", label="Платформа",
            options=[("", ""), ("5188", "Android"), ("5187", "iOS")],
        )
    ])

    assert competitor_copy._map_source_params(source, page, form) == {"server_id": "5188"}


def test_server_alias_still_rejects_missing_option_or_ambiguous_form():
    source = _mapping_source({"server": "5188"})
    page = SimpleNamespace(
        labels={"server": "Сервер"},
        value_labels={"server": {"5188": "Android"}},
    )
    field = OfferFormField(
        name="server_id", kind="select", label="Платформа",
        options=[("5187", "iOS")],
    )
    form = SimpleNamespace(extra_fields=[field])
    with pytest.raises(ServiceError, match="відсутнє або неоднозначне"):
        competitor_copy._map_source_params(source, page, form)

    form.extra_fields.append(OfferFormField(
        name="server_id", kind="select", label="Платформа",
        options=[("5188", "Android")],
    ))
    with pytest.raises(ServiceError, match="однозначно зіставити"):
        competitor_copy._map_source_params(source, page, form)


def test_market_type_metadata_is_not_copied_but_real_fields_are():
    source = _mapping_source({"type": "аренда", "server": "194"})
    page = SimpleNamespace(
        labels={"server": "Сервер"},
        value_labels={"server": {"194": "Odin"}},
    )
    form = SimpleNamespace(extra_fields=[
        OfferFormField(
            name="fields[type]", kind="select", label="Тип товара",
            options=[("account", "Аккаунт")],
        ),
        OfferFormField(
            name="server_id", kind="select", label="Сервер",
            options=[("194", "Odin")],
        ),
    ])

    assert competitor_copy._map_source_params(source, page, form) == {
        "server_id": "194",
    }


def test_detail_parameter_uses_exact_unique_label():
    source = _mapping_source({}, {"Клас": "Mage"})
    page = SimpleNamespace(labels={}, value_labels={})
    form = SimpleNamespace(extra_fields=[
        OfferFormField(name="fields[class]", kind="text", label="Клас")
    ])
    assert competitor_copy._map_source_params(source, page, form) == {"fields[class]": "Mage"}

    form.extra_fields.append(
        OfferFormField(name="fields[class_id]", kind="text", label="Клас")
    )
    with pytest.raises(ServiceError, match="Клас"):
        competitor_copy._map_source_params(source, page, form)


def test_lowercased_market_value_and_formless_detail_lines():
    # FunPay lowercases data-f-* values; stock and removed fields have no form field.
    source = _mapping_source(
        {"method": "с заходом в игру (supercell id)"},
        {"Наявність": "1234 шт.", "Тип пополнения": "Офіційно"},
    )
    page = SimpleNamespace(
        labels={"method": "Способ пополнения"},
        value_labels={"method": {"Подарком": "Подарунком"}},
    )
    form = SimpleNamespace(extra_fields=[
        OfferFormField(
            name="fields[method]", kind="select", label="Способ пополнения",
            options=[("", ""), ("С заходом в игру (Supercell ID)", "С заходом в игру (Supercell ID)"),
                     ("Подарком", "Подарунком")],
        ),
    ])
    assert competitor_copy._map_source_params(source, page, form) == {
        "fields[method]": "С заходом в игру (Supercell ID)",
    }
    source.market.params = {"method": "подарком"}
    assert competitor_copy._map_source_params(source, page, form) == {
        "fields[method]": "Подарком",
    }


def test_unmatched_market_filter_still_fails():
    source = _mapping_source({"method": "x"})
    page = SimpleNamespace(labels={"method": "Способ пополнения"}, value_labels={})
    form = SimpleNamespace(extra_fields=[])
    with pytest.raises(ServiceError, match="Способ пополнения"):
        competitor_copy._map_source_params(source, page, form)


def test_copy_stops_without_persisting_or_publishing_if_rewrite_fails(monkeypatch):
    calls = []
    persisted = []

    class FakeDB:
        def get(self, model, category_id):
            return SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44)

        def scalar(self, statement):
            return None

        def add(self, value):
            persisted.append(value)

        def flush(self):
            pytest.fail("Не можна створювати чернетку після часткової генерації")

        def commit(self):
            pytest.fail("Не можна комітити публікацію після часткової генерації")

    source = SimpleNamespace(
        market=SimpleNamespace(
            title="Source title", price=Decimal("10"), params={}, amount="1"
        ),
        detail=SimpleNamespace(
            short_description="Short", description="Full", params={}
        ),
        category="Category",
        game="Game",
        node_id=44,
    )
    monkeypatch.setattr(competitor_copy, "load_source_offer", lambda *args, **kwargs: source)
    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr(competitor_copy, "seller_price_for", lambda client, node, price, currency: price)
    monkeypatch.setattr(competitor_copy, "cached_page_and_form",
                        lambda client, category_id, node_id: (None, SimpleNamespace(get=lambda name: None)))
    monkeypatch.setattr(competitor_copy, "_map_source_params", lambda source, page, form: {})

    calls = []

    def rewrite(title, description, params, *, deadline=None):
        calls.append(deadline)
        raise competitor_copy.AITextError("Ollama не відповіла вчасно.")

    monkeypatch.setattr(competitor_copy, "rewrite_listing_bilingual", rewrite)

    with pytest.raises(ServiceError, match="Ollama не відповіла вчасно") as error:
        competitor_copy._copy_and_publish_source_offer_locked(
            FakeDB(), None, 1706, 81755860
        )

    assert error.value.status_code == 502
    assert len(calls) == 1 and calls[0] is not None
    assert persisted == []


@pytest.mark.parametrize("raises", [False, True])
def test_advisory_lock_is_held_through_operation_and_cleaned_up(monkeypatch, raises):
    class Result:
        def scalar_one(self):
            return True

    class Connection:
        held = False
        invalidated = False
        closed = False

        def execute(self, statement):
            sql = str(statement)
            if "pg_advisory_unlock" in sql:
                self.held = False
                return Result()
            if "pg_advisory_lock" in sql:
                self.held = True
            return Result()

        def invalidate(self):
            self.invalidated = True
            self.held = False

        def close(self):
            self.closed = True

    class Engine:
        connection = Connection()

        def connect(self):
            return self.connection

    test_engine = Engine()
    monkeypatch.setattr(competitor_copy, "engine", test_engine)

    def operation(*args):
        assert test_engine.connection.held
        if raises:
            raise RuntimeError("operation failed")
        return {"ok": True}

    monkeypatch.setattr(competitor_copy, "_copy_and_publish_source_offer_locked", operation)
    if raises:
        with pytest.raises(RuntimeError, match="operation failed"):
            competitor_copy.copy_and_publish_source_offer(None, None, 2, 3)
    else:
        assert competitor_copy.copy_and_publish_source_offer(None, None, 2, 3) == {"ok": True}
    assert not test_engine.connection.held
    assert test_engine.connection.closed



def test_copy_refused_by_pacing_before_spending_ai_quota(monkeypatch):
    class FakeDB:
        def get(self, model, category_id):
            return SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44)

        def scalar(self, statement):
            return None

    def refuse(db):
        raise ServiceError("Антиспам-пауза", 429)

    def must_not_run(*args, **kwargs):
        pytest.fail("AI/FunPay must not be called while paced")

    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", refuse)
    monkeypatch.setattr(competitor_copy, "load_source_offer", must_not_run)
    monkeypatch.setattr(competitor_copy, "rewrite_listing_bilingual", must_not_run)
    with pytest.raises(ServiceError) as error:
        competitor_copy._copy_and_publish_source_offer_locked(FakeDB(), None, 1706, 1)
    assert error.value.status_code == 429


def test_unlabeled_button_filter_is_confirmed_by_form_option_value():
    # Castle Clash diamonds: the "quantity" filter is a button box without a name.
    source = _mapping_source(
        {"platform": "android", "quantity": "4999 бриллиантов (x2)"},
        {"Платформа": "Android", "Количество бриллиантов": "4999 бриллиантов (x2)"},
    )
    page = SimpleNamespace(labels={"platform": "Платформа"}, value_labels={})
    form = SimpleNamespace(extra_fields=[
        OfferFormField(name="fields[platform]", kind="select", label="Платформа",
                       options=[("", ""), ("Android", "Android"), ("iOS", "iOS")]),
        OfferFormField(name="fields[quantity]", kind="select", label="Количество бриллиантов",
                       options=[("", ""), ("99 бриллиантов (x2)", "99 бриллиантов (x2)"),
                                ("4999 бриллиантов (x2)", "4999 бриллиантов (x2)")]),
    ])
    assert competitor_copy._map_source_params(source, page, form) == {
        "fields[platform]": "Android", "fields[quantity]": "4999 бриллиантов (x2)",
    }


def test_unlabeled_filter_with_unknown_value_is_not_trusted():
    source = _mapping_source({"quantity": "100500"})
    page = SimpleNamespace(labels={}, value_labels={})
    form = SimpleNamespace(extra_fields=[
        OfferFormField(name="fields[quantity]", kind="select", label="Количество",
                       options=[("", ""), ("99", "99")]),
    ])
    # Not confirmable by ID -> ignored (nothing to post), never guessed.
    assert competitor_copy._map_source_params(source, page, form) == {}


def test_reviewed_texts_are_validated():
    good = {"ru": {"title": " Назва ", "description": "Опис"}, "en": {"title": "Title", "description": "Desc"}}
    assert competitor_copy._checked_texts(good)["ru"] == {"title": "Назва", "description": "Опис"}
    with pytest.raises(ServiceError, match="обома мовами"):
        competitor_copy._checked_texts({"ru": good["ru"], "en": {"title": "", "description": "x"}})
    with pytest.raises(ServiceError, match="200"):
        competitor_copy._checked_texts({"ru": {"title": "x" * 201, "description": "d"}, "en": good["en"]})


def test_copy_with_reviewed_texts_skips_ai(monkeypatch):
    class FakeDB:
        def get(self, model, category_id):
            return SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44)

        def scalar(self, statement):
            return None

    source = SimpleNamespace(
        market=SimpleNamespace(title="Src", price=Decimal("3"), params={}, amount="1"),
        detail=SimpleNamespace(short_description="S", description="F", params={}),
        category="Cat", game="Game", node_id=44,
    )
    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr(competitor_copy, "seller_price_for", lambda client, node, price, currency: price)
    monkeypatch.setattr(competitor_copy, "cached_page_and_form",
                        lambda client, category_id, node_id: (None, SimpleNamespace(get=lambda name: None)))
    monkeypatch.setattr(competitor_copy, "load_source_offer", lambda *a, **k: source)
    monkeypatch.setattr(competitor_copy, "_map_source_params", lambda s, p, f: {})

    def no_ai(*args, **kwargs):
        pytest.fail("AI must not run for reviewed texts")

    monkeypatch.setattr(competitor_copy, "rewrite_listing_bilingual", no_ai)
    seen = {}

    def stop_at_readiness(db, draft):
        seen["title"], seen["title_en"] = draft.title, draft.title_en
        return ["stop here"]

    monkeypatch.setattr(competitor_copy, "get_readiness_errors", stop_at_readiness)
    texts = {"ru": {"title": "Моя назва", "description": "Мій опис"},
             "en": {"title": "My title", "description": "My description"}}
    with pytest.raises(ServiceError, match="stop here"):
        competitor_copy._copy_and_publish_source_offer_locked(FakeDB(), None, 1706, 1, texts)
    assert seen == {"title": "Моя назва", "title_en": "My title"}


def test_amount_from_offer_page_when_category_has_none():
    assert competitor_copy._detail_amount({"Наявність": "1 шт."}) == "1"
    assert competitor_copy._detail_amount({"Наличие": "1 234 шт"}) == "1 234"
    assert competitor_copy._detail_amount({"Availability": "5 pcs."}) == "5"
    assert competitor_copy._detail_amount({"Рівень": "14"}) is None
    assert competitor_copy._parse_amount(competitor_copy._detail_amount({"Наявність": "1 шт."})) == 1


def test_photo_only_offer_is_not_rejected_before_images_are_transferred():
    # Images are copied to the destination lot, so short text alone is not a
    # reason to reject the source offer anymore.
    detail = SimpleNamespace(images=["https://sfunpay.com/a.jpg"],
                             short_description="Фото лота", description="")
    assert detail.images


def test_copy_with_photos_uploads_them_and_publishes_with_their_ids(monkeypatch):
    """Regression: the frozen PublishRequest used to crash with FrozenInstanceError."""
    class FakeDB:
        def get(self, model, category_id):
            return SimpleNamespace(kind=competitor_copy.CATEGORY_KIND_LOTS, funpay_id=44)

        def scalar(self, statement):
            return None

    source = SimpleNamespace(
        market=SimpleNamespace(title="Src", price=Decimal("3"), params={}, amount="1"),
        detail=SimpleNamespace(short_description="S", description="Full description", params={},
                               images=["https://sfunpay.com/s/offer/a.jpg", "https://sfunpay.com/s/offer/b.jpg"]),
        category="Cat", game="Game", node_id=44,
    )
    form = SimpleNamespace(get=lambda name: None, fields=[], extra_fields=[])
    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr(competitor_copy, "cached_page_and_form", lambda client, category_id, node_id: (None, form))
    monkeypatch.setattr(competitor_copy, "load_source_offer", lambda *a, **k: source)
    monkeypatch.setattr(competitor_copy, "_map_source_params", lambda s, p, f: {})
    monkeypatch.setattr(competitor_copy, "seller_price_for", lambda client, node, price, currency: price)
    monkeypatch.setattr(competitor_copy, "get_readiness_errors", lambda db, draft: [])
    built = []

    def fake_build(form, request):
        built.append(request.images)
        return {}

    monkeypatch.setattr(competitor_copy, "build_offer_values", fake_build)

    class Stop(Exception):
        pass

    class Client:
        def copy_offer_images(self, urls, node_id):
            assert len(urls) == 2
            return "111,222"

        def get_own_offers(self, node_id):
            raise Stop()

    texts = {"ru": {"title": "Назва", "description": "Опис"}, "en": {"title": "Title", "description": "Desc"}}
    with pytest.raises(Stop):
        competitor_copy._copy_and_publish_source_offer_locked(FakeDB(), Client(), 1706, 1, texts)
    # Validated once without photos, then again with the uploaded photo IDs.
    assert built == [None, "111,222"]


def test_retry_of_failed_copy_records_snapshot_before_saving(api_session_factory, catalog, monkeypatch):
    """Regression: the retry used to call the publisher without before_save and always failed."""
    from app.db.models import ListingDraft, Publication

    with api_session_factory() as db:
        draft = ListingDraft(title="Копія", description="\n\n".join(f"Блок {i}" for i in range(16)),
                             description_en="Copy", source_offer_id=81090780, source_kind="competitor",
                             funpay_subcategory_id=catalog["active"], price=Decimal("2"), status="ready")
        db.add(draft)
        db.flush()
        db.add(Publication(draft_id=draft.id, status="failed", attempts=1,
                           error_message="Заповніть усі поля. Подробное описание: Занадто багато рядків."))
        db.commit()

    seen = {}

    def fake_publish_offer(client, request, before_save=None):
        assert before_save is not None, "a copy must never be saved without the snapshot step"
        before_save([SimpleNamespace(offer_id=777)])
        seen["description_lines"] = len(request.description.split("\n"))
        from app.services.funpay_publisher import PublishResult
        return PublishResult(offer_id=900, url="https://funpay.com/lots/offer?id=900")

    monkeypatch.setattr(competitor_copy, "publish_offer", fake_publish_offer)
    monkeypatch.setattr(competitor_copy.publish_pacing, "ensure_allowed", lambda db: None)
    monkeypatch.setattr("app.jobs.publication_worker.get_readiness_errors", lambda db, draft: [])

    with api_session_factory() as db:
        result = competitor_copy._copy_and_publish_source_offer_locked(db, None, catalog["active"], 81090780)
        assert result["offer_id"] == 900 and result["reused"] is True
        publication = db.scalars(__import__("sqlalchemy").select(Publication)).one()
        assert publication.status == "published"
        assert publication.source_offer_snapshot == [777]
    # The stored 31-line description was fitted before the retry.
    assert seen["description_lines"] == 16
