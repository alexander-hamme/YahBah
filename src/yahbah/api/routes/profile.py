"""
GET /profile — the active user's personal.yaml profile: section in the ProfileUpdate shape, its cover-letter
               prompt, and whether the user's applicant_profile row runs read still matches it (db_in_sync)
PUT /profile — save both: personal.yaml first (yahbah.llm.facts_file.save_profile), then the row

personal.yaml (config/users/<slug>/personal.yaml) stays the readable source; the row is the copy runs use,
so a PUT writes it in the same request. Errors follow contract §8; messages name fields, never values.
"""
import asyncio
import weakref
from datetime import date
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, StringConstraints, ValidationError, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from yahbah.api.deps import current_user
from yahbah.api.errors import api_error
from yahbah.config import personal_path
from yahbah.db.models import AppUser
from yahbah.db.profile import PROFILE_COLUMNS, get_profile, upsert_profile
from yahbah.db.session import get_session
from yahbah.llm.facts_file import FactWriteRefused, read_profile, save_profile

router = APIRouter()

_SINGLE_LINE = r"^[^\n\r\t\x00-\x1f]*$"
_FILE_STATUS = {"facts_file_missing": 409, "facts_file_invalid": 409, "facts_file_changed": 409,
                "facts_write_failed": 500}
_DEFAULT_COVER_LETTER = "cover_letter.pdf"


def _db_failed(slug: str) -> str:
    return (f"config/users/{slug}/personal.yaml was updated but the database copy wasn't: save again or run "
            f"scripts/seed_profile.py --user {slug}.")


def _line(min_length: int, max_length: int | None):
    return Annotated[str, StringConstraints(strip_whitespace=True, min_length=min_length, max_length=max_length,
                                            pattern=_SINGLE_LINE)]


class WorkExperience(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: _line(1, 200)
    company: _line(1, 200)
    location: _line(0, 200) = ""
    duration: _line(1, 100)
    use_in_custom_prompts: bool = True
    summary: str = Field(default="", max_length=4000)


class Education(BaseModel):
    model_config = ConfigDict(extra="forbid")

    school: _line(1, 200)
    degree_type: _line(0, 100) = ""
    discipline: _line(0, 100) = ""
    start_month: _line(0, 100) = ""
    start_year: _line(0, 100) = ""
    end_month: _line(0, 100) = ""
    end_year: _line(0, 100) = ""
    gpa: _line(0, 100) = ""


class ProfileUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_name: _line(1, 200)
    email: _line(1, 200)
    phone: _line(1, 200)
    location: _line(1, 200)
    linkedin_url: _line(0, None) | None = None
    github_url: _line(0, None) | None = None
    portfolio_url: _line(0, None) | None = None
    resume_path: _line(1, 1000)  # an existing absolute file: checked by the handler (invalid_profile)
    years_of_experience: int = Field(ge=0, le=80)
    skills: list[_line(1, 100)] = Field(default=[], max_length=100)
    work_experience: list[WorkExperience] = Field(default=[], max_length=30)
    education: list[Education] = Field(default=[], max_length=20)
    bio: str | None = Field(default=None, max_length=4000)
    cover_letter_filename: _line(1, 200) = _DEFAULT_COVER_LETTER
    cover_letter_prompt: str = Field(max_length=8000)  # "" = the shipped default prompt

    @field_validator("email")
    @classmethod
    def _email(cls, v: str) -> str:
        if "@" not in v:
            raise ValueError("must be an email address")
        return v

    @field_validator("linkedin_url", "github_url", "portfolio_url")
    @classmethod
    def _url(cls, v: str | None) -> str | None:
        if not v:
            return None
        if not v.startswith(("http://", "https://")):
            raise ValueError("must start with http:// or https://")
        return v

    @field_validator("skills")
    @classmethod
    def _unique(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("must not repeat a skill")
        return v

    @field_validator("bio")
    @classmethod
    def _bio(cls, v: str | None) -> str | None:
        return v if v and v.strip() else None

    @field_validator("cover_letter_filename")
    @classmethod
    def _filename(cls, v: str) -> str:
        if not v.endswith(".pdf") or "/" in v or "\\" in v:
            raise ValueError("must be a file name ending in .pdf")
        return v


class ProfileResponse(BaseModel):
    profile: dict[str, Any] | None  # ProfileUpdate's fields but cover_letter_prompt
    cover_letter_prompt: str
    db_in_sync: bool


def _text(value: Any) -> str | None:
    """A YAML scalar as text: hand-written numbers and dates (`start_year: 2013`) are read as text."""
    if isinstance(value, str):
        return value
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return None


def _list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _lenient(raw: dict) -> dict[str, Any]:
    """The YAML profile in the Profile shape whatever it holds: missing or unusable fields get their defaults."""
    def text(source: dict, key: str, default: str | None = "") -> str | None:
        value = _text(source.get(key))
        return default if value is None else value

    years = raw.get("years_of_experience")
    if isinstance(years, str) and years.strip().isdigit():
        years = int(years)
    return {
        **{key: text(raw, key) for key in ("full_name", "email", "phone", "location")},
        **{key: text(raw, key, None) for key in ("linkedin_url", "github_url", "portfolio_url")},
        "resume_path": text(raw, "resume_path"),
        "years_of_experience": years if isinstance(years, int) and not isinstance(years, bool) else 0,
        "skills": [s for s in map(_text, _list(raw.get("skills"))) if s is not None],
        "work_experience": [
            {**{key: text(e, key) for key in ("title", "company", "location", "duration")},
             "use_in_custom_prompts": e.get("use_in_custom_prompts") if isinstance(e.get("use_in_custom_prompts"),
                                                                                   bool) else True,
             "summary": text(e, "summary")}
            for e in _list(raw.get("work_experience")) if isinstance(e, dict)],
        "education": [{key: text(e, key) for key in Education.model_fields}
                      for e in _list(raw.get("education")) if isinstance(e, dict)],
        "bio": text(raw, "bio", None),
        "cover_letter_filename": text(raw, "cover_letter_filename", _DEFAULT_COVER_LETTER),
    }


def _normalised(raw: dict) -> tuple[dict[str, Any], bool]:
    """(the profile as a PUT would store it, True) when it validates; else (_lenient's shape, False)."""
    lenient = _lenient(raw)
    try:
        body = ProfileUpdate.model_validate({**lenient, "cover_letter_prompt": ""})
    except ValidationError:
        return lenient, False
    return body.model_dump(exclude={"cover_letter_prompt"}), True


async def _current(session: AsyncSession, user: AppUser) -> ProfileResponse:
    try:
        raw, prompt = await asyncio.to_thread(read_profile, personal_path(user.slug))
    except FactWriteRefused as exc:
        raise api_error(_FILE_STATUS.get(exc.code, 500), exc.code, exc.message) from None
    if raw is None:
        return ProfileResponse(profile=None, cover_letter_prompt=prompt, db_in_sync=False)
    profile, valid = _normalised(raw)
    row = await get_profile(session, user.id)
    in_sync = valid and row is not None and all(getattr(row, c) == profile[c] for c in PROFILE_COLUMNS)
    return ProfileResponse(profile=profile, cover_letter_prompt=prompt, db_in_sync=in_sync)


# One profile save at a time, file write through commit, so the row always ends as the file's last save.
# Per event loop: an asyncio.Lock can't be shared between loops.
_save_locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = weakref.WeakKeyDictionary()


def _save_lock() -> asyncio.Lock:
    return _save_locks.setdefault(asyncio.get_running_loop(), asyncio.Lock())


@router.get("", response_model=ProfileResponse)
async def get_profile_route(session: AsyncSession = Depends(get_session),
                            user: AppUser = Depends(current_user)) -> ProfileResponse:
    return await _current(session, user)


@router.put("", response_model=ProfileResponse)
async def save_profile_route(body: ProfileUpdate, session: AsyncSession = Depends(get_session),
                             user: AppUser = Depends(current_user)) -> ProfileResponse:
    resume = Path(body.resume_path)
    if not (resume.is_absolute() and resume.is_file()):
        raise api_error(422, "invalid_profile", "resume_path: no such file (give the absolute path of your resume).")
    data = body.model_dump(exclude={"cover_letter_prompt"})
    async with _save_lock():
        try:
            await asyncio.to_thread(save_profile, personal_path(user.slug), data, body.cover_letter_prompt)
        except FactWriteRefused as exc:
            raise api_error(_FILE_STATUS.get(exc.code, 500), exc.code, exc.message) from None
        try:
            await upsert_profile(session, user.id, data)
            await session.commit()
        except Exception as exc:  # the error text can carry the row's values: only its type is logged
            logger.error(f"[profile] personal.yaml saved but the database copy wasn't: {type(exc).__name__}")
            raise api_error(500, "profile_db_failed", _db_failed(user.slug)) from None
        return await _current(session, user)
