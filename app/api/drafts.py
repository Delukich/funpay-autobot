
from collections.abc import Generator

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import ListingDraft, Product
from app.db.session import SessionLocal

router = APIRouter(prefix="/api/drafts", tags=["Drafts"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class DraftCreate(BaseModel):
    product_id: int = Field(gt=0)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1)
    status: str = "draft"


class DraftRead(DraftCreate):
    id: int
    model_config = ConfigDict(from_attributes=True)

class DraftUpdate(BaseModel):
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1)

@router.get("", response_model=list[DraftRead])
def list_drafts(db: Session = Depends(get_db)):
    statement = select(ListingDraft).order_by(ListingDraft.id.desc())
    return db.scalars(statement).all()


@router.post(
    "",
    response_model=DraftRead,
    status_code=status.HTTP_201_CREATED,
)
def create_draft(
    data: DraftCreate,
    db: Session = Depends(get_db),
):
    product = db.get(Product, data.product_id)
    if product is None:
        raise HTTPException(
            status_code=404,
            detail="Товар не знайдено.",
        )

    draft = ListingDraft(
        product_id=data.product_id,
        title=data.title,
        description=data.description,
        status="draft",
    )
    db.add(draft)

    try:
        db.commit()
        db.refresh(draft)
        return draft
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Не вдалося зберегти чернетку.",
        ) from None


@router.put("/{draft_id}", response_model=DraftRead)
def update_draft(
    draft_id: int,
    data: DraftUpdate,
    db: Session = Depends(get_db),
):
    draft = db.get(ListingDraft, draft_id)

    if draft is None:
        raise HTTPException(
            status_code=404,
            detail="Чернетку не знайдено.",
        )

    draft.title = data.title
    draft.description = data.description

    try:
        db.commit()
        db.refresh(draft)
        return draft
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=500,
            detail="Не вдалося оновити чернетку.",
        ) from None