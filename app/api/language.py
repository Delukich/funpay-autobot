"""Switching the interface language."""

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.core.i18n import SUPPORTED_LANGUAGES
from app.db.session import get_db
from app.services.language import LANGUAGE_COOKIE, save_language

router = APIRouter(prefix="/api/language", tags=["language"])

ONE_YEAR = 60 * 60 * 24 * 365


class LanguageUpdate(BaseModel):
    language: str


@router.put("")
def set_language(data: LanguageUpdate, response: Response, db: Session = Depends(get_db)):
    """Remember the language (for this browser and for the Telegram bot)."""
    code = data.language.strip().lower()
    if code not in SUPPORTED_LANGUAGES:
        response.status_code = 422
        return {"detail": "Unsupported language."}
    save_language(db, code)
    response.set_cookie(
        LANGUAGE_COOKIE,
        code,
        max_age=ONE_YEAR,
        httponly=True,
        samesite="lax",
    )
    return {"language": code}
