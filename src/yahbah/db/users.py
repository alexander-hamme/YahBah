"""
Users: switchable applicants (no logins). Each app_user row owns its runs, scheduled jobs and profile
row; its files live in config/users/<slug>/ (yahbah.config.user_dir). The active user is the global
setting `active_user` (yahbah.config.get_active_user_slug): one switch for the dashboard, worker and
pollers.
"""
import re
import uuid
from collections.abc import Iterable

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from yahbah.config import SLUG_RE, get_active_user_slug
from yahbah.db.models import AppUser

__all__ = ["SLUG_RE", "UserExists", "active_user", "create_user", "get_user", "get_user_by_slug", "list_users",
           "normalize_email", "route_alert_recipient", "slugify"]


class UserExists(Exception):
    """A user with this slug already exists."""

    def __init__(self, slug: str) -> None:
        self.slug = slug
        super().__init__(f"a user with slug {slug!r} already exists")


def slugify(name: str) -> str:
    """The slug derived from a name: lowercase, runs of other characters become "-", trimmed ("" if nothing
    is left). The caller checks the result against SLUG_RE."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


async def get_user(session: AsyncSession, user_id: uuid.UUID) -> AppUser | None:
    return await session.get(AppUser, user_id)


async def get_user_by_slug(session: AsyncSession, slug: str) -> AppUser | None:
    return (await session.execute(select(AppUser).where(AppUser.slug == slug))).scalar_one_or_none()


async def list_users(session: AsyncSession) -> list[AppUser]:
    return list((await session.execute(select(AppUser).order_by(AppUser.created_at, AppUser.slug))).scalars())


async def active_user(session: AsyncSession) -> AppUser | None:
    """The active user's row; None when the active slug has none."""
    return await get_user_by_slug(session, await get_active_user_slug())


async def create_user(session: AsyncSession, *, name: str, slug: str, alert_emails: Iterable[str] = ()) -> AppUser:
    """Insert a user and commit. Raises UserExists for a taken slug."""
    user = AppUser(slug=slug, name=name, alert_emails=list(alert_emails))
    session.add(user)
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise UserExists(slug) from exc
    return user


def normalize_email(addr: str) -> str:
    """Lowercase, with any "+tag" removed from the local part: jane+alerts@x.test -> jane@x.test."""
    local, at, domain = addr.strip().lower().rpartition("@")
    if not at:
        return domain
    return f"{local.split('+', 1)[0]}@{domain}"


async def route_alert_recipient(users: list[AppUser], addresses: list[str]) -> AppUser | None:
    """The user an alert sent to `addresses` belongs to: the first user (by created_at) whose connected
    alert_emails contain one of them, compared normalised (normalize_email). None if nobody has one."""
    wanted = {normalize_email(a) for a in addresses if a}
    for user in sorted(users, key=lambda u: u.created_at):
        if wanted & {normalize_email(e) for e in user.alert_emails or ()}:
            return user
    return None
