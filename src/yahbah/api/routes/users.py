"""
GET    /users          — every user (by created_at) and the active user's id
POST   /users          — create a user, their config/users/<slug>/ directory and a starter personal.yaml
PUT    /users/active   — switch the active user (dashboard, worker and pollers alike)
PUT    /users/{id}     — rename a user or change their connected job-alert emails
DELETE /users/{id}     — delete a user without runs, scheduled jobs or submission claims (files are left on disk)

There are no logins: the active user (the global setting `active_user`) is who every other route works for.
Errors follow contract §8.
"""
import re
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Response
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, exists, select
from sqlalchemy.ext.asyncio import AsyncSession

from yahbah.api.errors import api_error
from yahbah.config import get_active_user_slug, init_user_files, set_runtime_setting
from yahbah.db.models import ApplicantProfile, ApplicationRun, AppUser, ScheduledJob, SubmissionClaim
from yahbah.db.session import get_session
from yahbah.db.users import SLUG_RE, UserExists, create_user, get_user, list_users, slugify

router = APIRouter()

_EMAIL = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_MAX_EMAILS, _MAX_NAME = 10, 80


def _invalid(message: str):
    return api_error(422, "invalid_user", message)


def _name(value: str) -> str:
    name = value.strip()
    if not 1 <= len(name) <= _MAX_NAME:
        raise _invalid(f"name: give 1-{_MAX_NAME} characters.")
    return name


def _emails(value: list[str]) -> list[str]:
    """Lowercased, deduplicated (first occurrence kept), each address-shaped; at most 10."""
    out: list[str] = []
    for raw in value:
        addr = raw.strip().lower()
        if not _EMAIL.match(addr):
            raise _invalid("alert_emails: each connected email must be an email address.")
        if addr not in out:
            out.append(addr)
    if len(out) > _MAX_EMAILS:
        raise _invalid(f"alert_emails: at most {_MAX_EMAILS} connected emails.")
    return out


class UserCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str
    slug: str | None = None
    alert_emails: list[str] = []


class UserUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str | None = None
    alert_emails: list[str] | None = None


class ActiveUser(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: str


class UserResponse(BaseModel):
    id: str
    slug: str
    name: str
    alert_emails: list[str]
    created_at: datetime | None


class UsersResponse(BaseModel):
    users: list[UserResponse]
    active_user_id: str


def _user(u: AppUser) -> UserResponse:
    return UserResponse(id=str(u.id), slug=u.slug, name=u.name, alert_emails=list(u.alert_emails or []),
                        created_at=u.created_at)


def _user_id(user_id: str) -> uuid.UUID:
    try:
        return uuid.UUID(user_id)
    except ValueError:
        raise api_error(404, "user_not_found", "User not found") from None


async def _load(session: AsyncSession, user_id: str) -> AppUser:
    user = await get_user(session, _user_id(user_id))
    if user is None:
        raise api_error(404, "user_not_found", "User not found")
    return user


async def _users(session: AsyncSession) -> UsersResponse:
    users = await list_users(session)
    slug = await get_active_user_slug()
    active = next((u for u in users if u.slug == slug), None)
    if active is None:
        raise api_error(409, "no_active_user", "No active user; create one on the Profile page.")
    return UsersResponse(users=[_user(u) for u in users], active_user_id=str(active.id))


@router.get("", response_model=UsersResponse)
async def get_users(session: AsyncSession = Depends(get_session)) -> UsersResponse:
    return await _users(session)


@router.post("", response_model=UserResponse, status_code=201)
async def create_user_route(body: UserCreate, session: AsyncSession = Depends(get_session)) -> UserResponse:
    name, emails = _name(body.name), _emails(body.alert_emails)
    slug = body.slug if body.slug is not None else slugify(name)
    if not SLUG_RE.match(slug):
        raise _invalid("slug: use lowercase letters, digits and '-' (1-40 characters, starting and ending with "
                       "a letter or digit).")
    try:
        user = await create_user(session, name=name, slug=slug, alert_emails=emails)
    except UserExists:
        raise api_error(409, "user_exists", f"A user with the slug {slug!r} already exists.") from None
    init_user_files(slug, name)
    return _user(user)


@router.put("/active", response_model=UsersResponse)
async def set_active_user(body: ActiveUser, session: AsyncSession = Depends(get_session)) -> UsersResponse:
    user = await _load(session, body.user_id)
    await set_runtime_setting("active_user", user.slug)
    return await _users(session)


@router.put("/{user_id}", response_model=UserResponse)
async def update_user(user_id: str, body: UserUpdate, session: AsyncSession = Depends(get_session)) -> UserResponse:
    user = await _load(session, user_id)
    if body.name is not None:
        user.name = _name(body.name)
    if body.alert_emails is not None:
        user.alert_emails = _emails(body.alert_emails)
    await session.commit()
    return _user(user)


@router.delete("/{user_id}", status_code=204)
async def delete_user(user_id: str, session: AsyncSession = Depends(get_session)) -> Response:
    """The user and their profile row; refused for the active user and for a user with any run, scheduled
    job or submission claim (their history and duplicate protection). Files in config/users/<slug>/ stay."""
    user = await _load(session, user_id)
    if user.slug == await get_active_user_slug():
        raise api_error(409, "user_active", "Switch to another user first.")
    has_data = (await session.execute(select(
        exists().where(ApplicationRun.user_id == user.id)
        | exists().where(ScheduledJob.user_id == user.id)
        | exists().where(SubmissionClaim.user_id == user.id)
    ))).scalar()
    if has_data:
        raise api_error(409, "user_has_data", f"{user.name} has applications or scheduled jobs, so they can't "
                                              f"be deleted.")
    await session.execute(delete(ApplicantProfile).where(ApplicantProfile.user_id == user.id))
    await session.delete(user)
    await session.commit()
    return Response(status_code=204)
