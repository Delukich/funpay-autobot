from decimal import Decimal
from types import SimpleNamespace

import pytest

from app.core.errors import ServiceError
from app.services import auto_copy, competitor_copy


# ---------- a category at FunPay's limit stops, it does not keep knocking ----------

def test_a_limit_notice_instead_of_the_form_is_recognised():
    notice = "На сторінці FunPay немає форми лота. FunPay пише: «Ви досягли максимальної кількості лотів»"
    assert auto_copy._is_form_limit(notice)
    # A page without a form and without a limit notice is not a limit.
    assert not auto_copy._is_form_limit("На сторінці FunPay немає форми лота.")
    assert not auto_copy._is_form_limit("Заповніть усі поля. Лімiт тексту")


def test_the_category_moves_to_limit_when_the_form_is_hidden_by_it(api_session_factory, catalog, monkeypatch):
    from datetime import datetime

    from sqlalchemy import select

    from app.db.models import AppSettings, AutoCopyCategory
    from app.services.funpay_publisher import PermanentPublishError

    auto_copy.reset_state()
    with api_session_factory() as db:
        db.add(AppSettings(id=1, auto_copy_enabled=True))
        db.add(AutoCopyCategory(category_id=catalog["active"]))
        db.commit()

    def candidates(*args, **kwargs):
        raise PermanentPublishError("На сторінці FunPay немає форми лота. FunPay пише: «Досягнуто ліміт лотів»")

    monkeypatch.setattr(auto_copy, "copy_candidates", candidates)
    monkeypatch.setattr(auto_copy.publish_pacing, "blocking_reason", lambda db: None)
    monkeypatch.setattr(auto_copy.funpay_session, "ensure", lambda client, notify=None: True)
    monkeypatch.setattr(auto_copy, "_own_seller_id", lambda client: None)
    with api_session_factory() as db:
        auto_copy.run_auto_copy_once(db, SimpleNamespace(get_account_info=lambda: None))
    with api_session_factory() as db:
        entry = db.scalars(select(AutoCopyCategory)).one()
        assert entry.status == "limit" and "ліміт" in entry.last_error  # no more attempts until a slot is freed


# ---------- a required field the original lacks: skip at once, say why ----------

@pytest.fixture(autouse=True)
def clean_learned():
    competitor_copy.reset_learned_fields()
    yield
    competitor_copy.reset_learned_fields()


def form_with(*fields):
    return SimpleNamespace(fields=[SimpleNamespace(label=label, name=name) for name, label in fields])


def test_the_required_field_is_learned_from_funpays_refusal():
    labels = competitor_copy.learn_required_fields(7, "Заповніть усі поля. Количество матчей: Заповніть це поле.")
    assert labels == ["Количество матчей"]


def test_an_offer_without_the_learned_value_is_skipped_with_a_reason():
    competitor_copy.learn_required_fields(7, "Заповніть усі поля. Количество матчей: Заповніть це поле.")
    form = form_with(("f1", "Количество матчей"), ("f2", "Сервер"))
    with pytest.raises(ServiceError, match=r"^Обов'язкове поле «Количество матчей» не заповнене") as error:
        competitor_copy._check_learned_required(7, form, {"f2": "EU"})
    assert error.value.status_code == 422  # this offer is skipped, the category goes on
    # The offer that has the value passes; other categories are not affected.
    competitor_copy._check_learned_required(7, form, {"f1": "120"})
    competitor_copy._check_learned_required(8, form, {})


def test_the_quantity_keeps_its_own_rule():
    competitor_copy.learn_required_fields(7, "Заповніть усі поля. Кількість: Заповніть це поле.")
    # The quantity field ("amount") is handled by the default of one item, not by this check.
    competitor_copy._check_learned_required(7, form_with(("amount", "Кількість")), {})


def test_a_skipped_missing_value_never_stops_the_category(api_session_factory, catalog):
    from sqlalchemy import select

    from app.db.models import AutoCopyCategory

    auto_copy.reset_state()
    with api_session_factory() as db:
        db.add(AutoCopyCategory(category_id=catalog["active"]))
        db.commit()
        entry = db.scalars(select(AutoCopyCategory)).one()
        message = f"{competitor_copy.REQUIRED_FIELD_SKIP} «Количество матчей» не заповнене в оригіналі."
        stops = [auto_copy._skip(entry, offer_id, message, streak=False) for offer_id in range(1, 6)]
        assert not any(stops) and entry.status == "active"
        assert "Количество матчей" in entry.last_error  # the reason stays visible
