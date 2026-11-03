from collections.abc import Generator

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.db.models import ListingTemplate, Product
from app.db.session import SessionLocal
from app.services.templates import (
    PLACEHOLDERS,
    render_template,
    validate_template_text,
)

router = APIRouter(prefix="/api/templates", tags=["Templates"])


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


class TemplateWrite(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1)
    title_en: str | None = Field(default=None, max_length=200)
    description_en: str | None = None

    @field_validator("name", "title", "description", "title_en", "description_en", mode="before")
    @classmethod
    def strip_text(cls, value):
        if isinstance(value, str):
            value = value.strip()
        return value or None

    @field_validator("title", "description", "title_en", "description_en")
    @classmethod
    def check_placeholders(cls, value):
        validate_template_text(value)
        return value


class TemplateRead(TemplateWrite):
    model_config = ConfigDict(from_attributes=True)

    id: int


class RenderRequest(BaseModel):
    product_id: int = Field(gt=0)
    funpay_subcategory_id: int | None = Field(default=None, gt=0)


class RenderedTemplate(BaseModel):
    title: str | None
    description: str | None
    title_en: str | None
    description_en: str | None


def get_template_or_404(db: Session, template_id: int) -> ListingTemplate:
    template = db.get(ListingTemplate, template_id)
    if template is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Шаблон не знайдено.")
    return template


def save(db: Session, template: ListingTemplate) -> ListingTemplate:
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Шаблон із такою назвою вже є.",
        ) from None
    except SQLAlchemyError:
        db.rollback()
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Не вдалося зберегти шаблон.",
        ) from None

    db.refresh(template)
    return template


@router.get("/placeholders")
def get_placeholders() -> dict[str, str]:
    return PLACEHOLDERS


@router.get("", response_model=list[TemplateRead])
def list_templates(db: Session = Depends(get_db)):
    return db.scalars(select(ListingTemplate).order_by(ListingTemplate.name)).all()


@router.post("", response_model=TemplateRead, status_code=status.HTTP_201_CREATED)
def create_template(data: TemplateWrite, db: Session = Depends(get_db)):
    template = ListingTemplate(**data.model_dump())
    db.add(template)
    return save(db, template)


@router.put("/{template_id}", response_model=TemplateRead)
def update_template(template_id: int, data: TemplateWrite, db: Session = Depends(get_db)):
    template = get_template_or_404(db, template_id)
    for name, value in data.model_dump().items():
        setattr(template, name, value)
    return save(db, template)


@router.delete("/{template_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_template(template_id: int, db: Session = Depends(get_db)):
    template = get_template_or_404(db, template_id)
    db.delete(template)
    db.commit()


@router.post("/{template_id}/render", response_model=RenderedTemplate)
def render(template_id: int, data: RenderRequest, db: Session = Depends(get_db)):
    """Preview of a template filled with a product's data."""

    template = get_template_or_404(db, template_id)
    product = db.get(Product, data.product_id)
    if product is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Товар не знайдено.")

    return render_template(db, template, product, data.funpay_subcategory_id)
