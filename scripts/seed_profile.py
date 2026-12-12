"""
Seeds (or updates) a user's applicant profile row from their config/users/<slug>/personal.yaml.

    uv run python scripts/seed_profile.py                # the active user
    uv run python scripts/seed_profile.py --user SLUG    # another user
"""
import argparse
import asyncio
import sys
from pathlib import Path

# Make src/ importable when running from repo root
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from yahbah.config import PROJECT_ROOT, get_active_user_slug, load_personal_config, personal_path
from yahbah.db.profile import get_profile, upsert_profile
from yahbah.db.session import AsyncSessionLocal
from yahbah.db.users import get_user_by_slug


async def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Seed a user's applicant profile row from their personal.yaml.")
    ap.add_argument("--user", help="the user's slug (default: the active user)")
    args = ap.parse_args(argv)
    slug = args.user or await get_active_user_slug()

    async with AsyncSessionLocal() as session:
        user = await get_user_by_slug(session, slug)
        if user is None:
            raise SystemExit(f"no user {slug!r}: create it on the dashboard first")
        path = personal_path(slug)
        shown = path.relative_to(PROJECT_ROOT) if path.is_relative_to(PROJECT_ROOT) else path
        try:
            profile_data = load_personal_config(path)["profile"]
        except FileNotFoundError:
            raise SystemExit(f"{shown} not found: fill in the Profile page first") from None
        except KeyError:
            raise SystemExit(f"{shown} has no `profile:` section") from None
        print("Profile already exists — updating." if await get_profile(session, user.id) is not None
              else "Creating new profile.")
        profile = await upsert_profile(session, user.id, profile_data)
        await session.commit()
        print(f"Profile saved for {slug}: {profile.full_name} <{profile.email}>")


if __name__ == "__main__":
    asyncio.run(main())
