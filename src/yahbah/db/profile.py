"""
Each user's applicant_profile row, which runs read: written from the user's personal.yaml profile:
section by the dashboard's Profile page (api/routes/profile.py) and by scripts/seed_profile.py.
load_applicant() is how an activity finds the user, profile row and personal.yaml of its run.
"""
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from yahbah.config import personal_path
from yahbah.db.models import ApplicantProfile, ApplicationRun, AppUser
from yahbah.db.session import AsyncSessionLocal

# The profile: keys stored in the row; others (cover_letter_filename) live only in personal.yaml.
PROFILE_COLUMNS = ("full_name", "email", "phone", "location", "linkedin_url", "github_url", "portfolio_url",
                   "resume_path", "years_of_experience", "skills", "work_experience", "education", "bio")


async def get_profile(session: AsyncSession, user_id: uuid.UUID) -> ApplicantProfile | None:
    return (await session.execute(
        select(ApplicantProfile).where(ApplicantProfile.user_id == user_id))).scalar_one_or_none()


# Taken for the upsert's transaction: two first saves (the API and the seed script, or a double-clicked Save)
# would otherwise both find no row and insert one each (the unique user_id index would fail the second).
_UPSERT_LOCK = 0x5961686250726F66  # "YahbProf"


async def upsert_profile(session: AsyncSession, user_id: uuid.UUID, data: Mapping[str, Any]) -> ApplicantProfile:
    """Set the user's row's PROFILE_COLUMNS present in `data` (other keys are ignored), creating the row if
    there is none. Flushes; the caller commits (which releases the transaction's advisory lock)."""
    values = {column: data[column] for column in PROFILE_COLUMNS if column in data}
    await session.execute(text("SELECT pg_advisory_xact_lock(:key)"), {"key": _UPSERT_LOCK})
    profile = await get_profile(session, user_id)
    if profile is None:
        profile = ApplicantProfile(user_id=user_id, **values)
        session.add(profile)
    else:
        for column, value in values.items():
            setattr(profile, column, value)
    await session.flush()
    return profile


@dataclass(frozen=True)
class Applicant:
    """A run's applicant: its user, their profile row and their personal.yaml."""

    user: AppUser
    profile: ApplicantProfile
    personal_path: Path


async def load_applicant(run_id: str) -> Applicant:
    """The applicant of run `run_id` (application_run.user_id). RuntimeError when the run is unknown or
    its user has no profile row."""
    async with AsyncSessionLocal() as session:
        row = (await session.execute(
            select(AppUser, ApplicantProfile)
            .select_from(ApplicationRun)
            .join(AppUser, AppUser.id == ApplicationRun.user_id)
            .outerjoin(ApplicantProfile, ApplicantProfile.user_id == AppUser.id)
            .where(ApplicationRun.id == uuid.UUID(run_id))
        )).one_or_none()
    if row is None:
        raise RuntimeError(f"run {run_id} not found")
    user, profile = row
    if profile is None:
        raise RuntimeError(f"run {run_id}: user {user.slug!r} has no profile; fill in the Profile page")
    return Applicant(user=user, profile=profile, personal_path=personal_path(user.slug))
