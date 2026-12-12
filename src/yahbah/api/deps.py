"""The active user as route dependencies. Every run, application, scheduled-job, fact and profile route
works for the active user only (yahbah.config.get_active_user_slug); there are no logins."""
from fastapi import Depends
from sqlalchemy.ext.asyncio import AsyncSession

from yahbah.api.errors import api_error
from yahbah.config import get_active_user_slug
from yahbah.db.models import AppUser
from yahbah.db.session import get_session
from yahbah.db.users import get_user_by_slug


async def current_slug() -> str:
    """The active user's slug (file-only routes need no database row)."""
    return await get_active_user_slug()


async def current_user(session: AsyncSession = Depends(get_session),
                       slug: str = Depends(current_slug)) -> AppUser:
    """The active user's row; 409 no_active_user when the active slug has none."""
    user = await get_user_by_slug(session, slug)
    if user is None:
        raise api_error(409, "no_active_user", "No active user; create one on the Profile page.")
    return user
