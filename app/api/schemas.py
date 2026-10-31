from pydantic import BaseModel, ConfigDict

from app.services.funpay_categories import SubcategoryWithGame


class GameResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    funpay_id: int
    name: str
    region: str | None
    url: str | None
    is_active: bool


class SubcategoryResponse(BaseModel):
    id: int
    funpay_id: int
    kind: str
    name: str
    url: str | None
    is_active: bool
    game: GameResponse


def serialize_subcategory(item: SubcategoryWithGame) -> SubcategoryResponse:
    subcategory = item.subcategory
    return SubcategoryResponse(
        id=subcategory.id,
        funpay_id=subcategory.funpay_id,
        kind=subcategory.kind,
        name=subcategory.name,
        url=subcategory.url,
        is_active=subcategory.is_active,
        game=GameResponse.model_validate(item.game),
    )
