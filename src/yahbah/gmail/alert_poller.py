"""
Background Gmail poller for job alert emails.

Detects job alert emails via configurable sender patterns, extracts job
URLs, fetches each page for a description, scores relevance via LLM,
and inserts qualifying jobs into the scheduled_job table.  After each
poll cycle, promotes scheduled jobs whose delay has elapsed.

Routing: an alert belongs to the user whose connected job emails
(``app_user.alert_emails``) include one of its recipient addresses (``To``
or ``Delivered-To``; lowercase, ``+tag`` ignored); the first such user by
creation wins. An alert no user has connected is left alone (not fetched,
queued or labelled). Scoring, the threshold and the promotion delay are that
user's (their ``personal.yaml`` and ``settings.yaml``); dedup is per user.

Admission: only a job that was actually scored, at or above
``job_alert_min_match_score``, becomes SCHEDULED; a job that could not be
scored is SKIPPED ("not scored: ..."). Alerts older than
``job_alert_max_age_days`` are left alone (not fetched, queued or labelled).
Promotion expires SCHEDULED rows older than that and promotes at most
``job_alert_max_promotions_per_cycle`` per cycle.

Runs as a background asyncio task in the worker process (alongside the
status poller).  Uses its own GmailCheckpoint (key ``alert_poller``).
Nothing runs, at startup or later, unless ``job_alert_polling_enabled``.
"""
import asyncio
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses
from pathlib import Path

from loguru import logger
from sqlalchemy import select, update

from yahbah.config import get_runtime_settings, personal_path, settings
from yahbah.db.models import (
    AppUser,
    GmailCheckpoint,
    ScheduledJob,
)
from yahbah.db.session import AsyncSessionLocal
from yahbah.db.users import list_users, route_alert_recipient
from yahbah.gmail.alert_parser import (
    ExtractedJob,
    build_profile_summary,
    extract_job_urls,
    fetch_job_description,
    score_job,
    sender_is_alert,
)
from yahbah.gmail.client import GmailClient, InvalidHistoryIdError
from yahbah.gmail.parser import get_body_parts
from yahbah.run_state import possibly_applied_url

_INBOX_LABEL_ID = "INBOX"
_CHECKPOINT_KEY = "alert_poller"
_RECIPIENT_HEADERS = ("to", "delivered-to")


@dataclass(frozen=True)
class UserContext:
    """What scoring and admission need for one user, built once per poll cycle."""
    personal_path: Path
    profile_text: str
    min_score: int
    delay_hours: int


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def trigger_alert_poll() -> tuple[int, int]:
    """Run a single poll cycle on demand. Returns (processed, skipped)."""
    rt = await get_runtime_settings()
    return await poll_for_alert_emails(rt)


async def run_alert_poller(temporal_client=None) -> None:
    """Background loop: poll Gmail for job alert emails every N minutes.

    Each cycle (the first one right after startup) ingests alerts and then
    promotes ready jobs, only while ``job_alert_polling_enabled`` is true.
    Disabled, the poller makes no Gmail calls, label changes or promotions.

    *temporal_client* is the connected Temporal client from the worker,
    passed through for the promotion step.
    """
    await asyncio.sleep(8)  # stagger vs status poller (which sleeps 5s)
    logger.info("[alert-poller] Background poller started")

    while True:
        try:
            rt = await get_runtime_settings()
            if rt.get("job_alert_polling_enabled") is not True:
                await asyncio.sleep(60)
                continue

            interval = rt.get(
                "job_alert_polling_interval_minutes",
                settings.job_alert_polling_interval_minutes,
            )

            try:
                processed, skipped = await poll_for_alert_emails(rt)
                logger.info(
                    f"[alert-poller] Poll complete: "
                    f"{processed} job(s) queued, {skipped} skipped"
                )
                promoted = await _promote_ready_jobs(temporal_client, rt)
                if promoted:
                    logger.info(f"[alert-poller] Promoted {promoted} job(s)")
            except Exception as exc:
                logger.error(f"[alert-poller] Error during poll cycle: {exc}")

            await asyncio.sleep(interval * 60)

        except asyncio.CancelledError:
            logger.info("[alert-poller] Shutting down")
            return
        except Exception as exc:
            logger.error(f"[alert-poller] Unexpected error: {exc}")
            await asyncio.sleep(60)


# ---------------------------------------------------------------------------
# Single poll cycle
# ---------------------------------------------------------------------------

async def poll_for_alert_emails(rt: dict) -> tuple[int, int]:
    """Single poll cycle. Returns (jobs_queued, skipped)."""
    gmail = GmailClient()

    alert_label = rt.get("job_alert_label", settings.job_alert_label)
    auto_archive = rt.get("job_alert_auto_archive", True)
    sender_patterns: list[str] = rt.get("job_alert_sender_patterns", [])
    max_age_days = int(rt.get("job_alert_max_age_days", settings.job_alert_max_age_days))

    if not sender_patterns:
        logger.debug("[alert-poller] No sender patterns configured — skipping")
        return 0, 0

    # Resolve label ID
    alert_label_id = await gmail._get_or_create_label(alert_label)

    # Load checkpoint
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(GmailCheckpoint).where(
                GmailCheckpoint.email == _CHECKPOINT_KEY
            )
        )
        checkpoint = result.scalar_one_or_none()

    if checkpoint is None:
        # First run: check if a backfill date is configured
        backfill_since = rt.get("job_alert_backfill_since")
        if backfill_since:
            logger.info(
                f"[alert-poller] First run — backfilling alerts since {backfill_since}"
            )
            messages = await _search_alert_emails_since(
                gmail, sender_patterns, backfill_since
            )
        else:
            logger.info("[alert-poller] First run — seeding checkpoint (no backfill date set)")
            messages = []

        new_history_id = await gmail.get_current_history_id()
        async with AsyncSessionLocal() as session:
            session.add(GmailCheckpoint(
                email=_CHECKPOINT_KEY,
                history_id=new_history_id,
            ))
            await session.commit()

        if not messages:
            return 0, 0
    else:
        # Incremental fetch
        try:
            messages, new_history_id = await gmail.get_history_since(
                checkpoint.history_id
            )
        except InvalidHistoryIdError:
            logger.warning(
                "[alert-poller] History ID expired — falling back to search"
            )
            messages = await _search_alert_emails_since(
                gmail, sender_patterns,
                rt.get("job_alert_backfill_since"),
            )
            new_history_id = await gmail.get_current_history_id()

    if not messages:
        await _update_checkpoint(new_history_id)
        return 0, 0

    async with AsyncSessionLocal() as session:
        users = await list_users(session)
    user_context: dict[uuid.UUID, UserContext] = {}  # filled lazily, per routed user

    queued = 0
    skipped = 0

    for msg_meta in messages:
        msg_id = msg_meta.get("id") or msg_meta.get("message", {}).get("id")
        if not msg_id:
            continue

        try:
            count = await _process_message(
                gmail,
                msg_id,
                sender_patterns=sender_patterns,
                alert_label_id=alert_label_id,
                auto_archive=auto_archive,
                max_age_days=max_age_days,
                users=users,
                user_context=user_context,
            )
            queued += count
            if count == 0:
                skipped += 1
        except Exception as exc:
            logger.warning(
                f"[alert-poller] Failed to process message {msg_id}: {exc}"
            )
            skipped += 1

    await _update_checkpoint(new_history_id)
    return queued, skipped


# ---------------------------------------------------------------------------
# Message processing
# ---------------------------------------------------------------------------

def _recipient_addresses(raw_headers: list[dict]) -> list[str]:
    """Recipient addresses in routing order: every ``To``, then every ``Delivered-To``."""
    addresses: list[str] = []
    for name in _RECIPIENT_HEADERS:
        values = [h["value"] for h in raw_headers if h.get("name", "").lower() == name]
        addresses += [addr for _, addr in getaddresses(values) if "@" in addr]
    return addresses


async def _user_context(user: AppUser, cache: dict[uuid.UUID, UserContext]) -> UserContext:
    """*user*'s scoring profile and admission settings, read once per cycle into *cache*."""
    if (ctx := cache.get(user.id)) is None:
        path = personal_path(user.slug)
        rt = await get_runtime_settings(user.slug)
        ctx = cache[user.id] = UserContext(
            personal_path=path,
            profile_text=build_profile_summary(path),
            min_score=rt.get("job_alert_min_match_score", settings.job_alert_min_match_score),
            delay_hours=rt.get(
                "job_alert_promotion_delay_hours",
                settings.job_alert_promotion_delay_hours,
            ),
        )
    return ctx


async def _process_message(
    gmail: GmailClient,
    message_id: str,
    *,
    sender_patterns: list[str],
    alert_label_id: str,
    auto_archive: bool,
    max_age_days: int,
    users: list[AppUser],
    user_context: dict[uuid.UUID, UserContext],
) -> int:
    """Process a single Gmail message. Returns number of jobs queued."""
    try:
        msg = await gmail._get_message(message_id)
    except Exception as exc:
        if "404" in str(exc) or "notFound" in str(exc):
            # Message was deleted/trashed since the history event — skip silently
            return 0
        raise
    raw_headers = msg.get("payload", {}).get("headers", [])
    headers = {h["name"].lower(): h["value"] for h in raw_headers}

    sender = headers.get("from", "")
    subject = headers.get("subject", "")

    # Check sender against configured patterns
    source = sender_is_alert(sender, sender_patterns)
    if source is None:
        return 0

    # An alert nobody connected is left alone: no fetches, no rows, no label changes
    recipients = _recipient_addresses(raw_headers)
    user = await route_alert_recipient(users, recipients)
    if user is None:
        logger.info(
            f"[alert-poller] no user has {', '.join(recipients) or 'its recipient'} connected: skipped"
        )
        return 0

    # A stale alert (e.g. from a backfill) is left alone: no fetches, no rows, no label changes
    now = datetime.now(timezone.utc)
    received = datetime.fromtimestamp(int(msg.get("internalDate", "0")) // 1000, tz=timezone.utc)
    if now - received > timedelta(days=max_age_days):
        logger.info(
            f"[alert-poller] Alert {message_id} is {(now - received).days} days old "
            f"(max {max_age_days}): not processed"
        )
        return 0

    # Extract HTML body
    html, _plain = get_body_parts(msg["payload"])
    if not html:
        logger.debug(f"[alert-poller] No HTML body in message {message_id}")
        return 0

    # Extract job URLs
    extracted = await extract_job_urls(html, source)
    if not extracted:
        return 0

    logger.info(
        f"[alert-poller] Found {len(extracted)} job URL(s) in alert from "
        f"{sender} — {subject!r}"
    )

    ctx = await _user_context(user, user_context)
    promote_after = now + timedelta(hours=ctx.delay_hours)
    queued = 0

    for job in extracted:
        # Dedup: already in this user's scheduled queue (active)?
        async with AsyncSessionLocal() as session:
            existing = await session.execute(
                select(ScheduledJob.id).where(
                    ScheduledJob.user_id == user.id,
                    ScheduledJob.job_url == job.url,
                    ScheduledJob.status.notin_(["SKIPPED", "EXPIRED"]),
                )
            )
            if existing.scalar_one_or_none() is not None:
                logger.debug(f"[alert-poller] Already scheduled: {job.url}")
                continue

        # Dedup: already (or possibly) applied to by this user? (contract §5)
        async with AsyncSessionLocal() as session:
            if blocker := await possibly_applied_url(session, user.id, job.url):
                logger.debug(f"[alert-poller] Already applied: {job.url} (run {blocker.run_id}: {blocker.reason})")
                continue

        admission = await _evaluate_job(job, ctx)

        # Insert scheduled job
        async with AsyncSessionLocal() as session:
            sj = ScheduledJob(
                id=uuid.uuid4(),
                user_id=user.id,
                job_url=job.url,
                source=job.source,
                title=None,  # populated later by metadata extraction
                company=None,
                location=None,
                description=admission.description,
                snippet=job.snippet,
                match_score=admission.match_score,
                match_rationale=admission.match_rationale,
                status=admission.status,
                gmail_message_id=message_id,
                promote_after=promote_after,
            )
            session.add(sj)
            await session.commit()

        if admission.status == "SCHEDULED":
            queued += 1
            logger.info(
                f"[alert-poller] Queued for {user.slug}: {job.url} "
                f"(score={admission.match_score}, promotes {promote_after.isoformat()})"
            )
        elif admission.match_score is None:
            logger.info(f"[alert-poller] Skipped {job.url} ({admission.match_rationale})")
        else:
            logger.debug(
                f"[alert-poller] Auto-skipped {job.url} "
                f"(score {admission.match_score} < {ctx.min_score})"
            )

    # Label the alert email
    add_labels = [alert_label_id]
    remove_labels: list[str] | None = None
    if auto_archive:
        remove_labels = [_INBOX_LABEL_ID]
    await gmail._modify_labels(message_id, add_labels, remove_labels)

    return queued


# ---------------------------------------------------------------------------
# Admission
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Admission:
    status: str  # "SCHEDULED" (promotable) or "SKIPPED"
    match_score: int | None
    match_rationale: str | None
    description: str | None


async def _evaluate_job(job: ExtractedJob, ctx: UserContext) -> Admission:
    """Fetch and score one extracted job for *ctx*'s user, and decide whether it may be promoted.

    Only a job that was actually scored, at or above ``ctx.min_score`` (0 = any score), is
    SCHEDULED. A job that could not be scored (nothing to score, the scorer raised or returned no
    score) is SKIPPED with match_rationale "not scored: <reason>"; it is re-evaluated if it shows up
    in a later alert.
    """
    description = await fetch_job_description(job.url)
    score_text = description or job.snippet
    if not score_text:
        return Admission("SKIPPED", None, "not scored: no description or snippet", description)
    try:
        score, rationale = await score_job(ctx.profile_text, score_text, personal_path=ctx.personal_path)
    except Exception as exc:
        logger.warning(f"[alert-poller] Failed to score {job.url}: {type(exc).__name__}")
        return Admission("SKIPPED", None, f"not scored: {type(exc).__name__}", description)
    if score is None:
        return Admission("SKIPPED", None, "not scored: no score returned", description)
    if ctx.min_score > 0 and score < ctx.min_score:
        return Admission("SKIPPED", score, rationale, description)
    return Admission("SCHEDULED", score, rationale, description)


# ---------------------------------------------------------------------------
# Promotion
# ---------------------------------------------------------------------------

def plan_promotions(rows, *, now: datetime, max_age_days: int, cap: int) -> tuple[list, list]:
    """Split scheduled rows into (to_expire, to_promote).

    Only SCHEDULED rows that aren't on hold count. Rows created more than *max_age_days* ago
    expire instead of being promoted. Of the rest, rows whose promote_after has passed are
    promoted oldest first, at most *cap* of them (0 or less: none).
    """
    cutoff = now - timedelta(days=max_age_days)
    eligible = [r for r in rows if r.status == "SCHEDULED" and not r.hold]
    expire = [r for r in eligible if r.created_at < cutoff]
    ready = sorted(
        (r for r in eligible if r.created_at >= cutoff and r.promote_after <= now),
        key=lambda r: r.promote_after,
    )
    return expire, ready[:max(cap, 0)]


async def _promote_ready_jobs(temporal_client, rt: dict) -> int:
    """Expire stale SCHEDULED jobs, then promote the ready ones, at most
    ``job_alert_max_promotions_per_cycle`` per call (see plan_promotions).

    Uses the extracted submit_job_for_application() to create real
    ApplicationRuns and kick off Temporal workflows.
    """
    if temporal_client is None:
        return 0

    now = datetime.now(timezone.utc)
    max_age_days = int(rt.get("job_alert_max_age_days", settings.job_alert_max_age_days))
    cap = int(rt.get(
        "job_alert_max_promotions_per_cycle",
        settings.job_alert_max_promotions_per_cycle,
    ))

    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(ScheduledJob).where(
                ScheduledJob.status == "SCHEDULED",
                ScheduledJob.hold == False,  # noqa: E712
            )
        )
        rows = result.scalars().all()

    expire, ready = plan_promotions(rows, now=now, max_age_days=max_age_days, cap=cap)

    if expire:
        async with AsyncSessionLocal() as session:
            await session.execute(
                update(ScheduledJob)
                .where(
                    ScheduledJob.id.in_([r.id for r in expire]),
                    ScheduledJob.status == "SCHEDULED",
                )
                .values(status="EXPIRED")
            )
            await session.commit()
        logger.info(
            f"[alert-poller] Expired {len(expire)} scheduled job(s) older than {max_age_days} days"
        )

    if not ready:
        return 0

    from yahbah.jobs import AlreadyApplied, ProfileMissing, RunInFlight, submit_job_for_application

    promoted = 0
    for job in ready:
        try:
            run_id = await submit_job_for_application(
                job.job_url, temporal_client, user_id=job.user_id, origin="discovered"
            )
            async with AsyncSessionLocal() as session:
                sj = await session.get(ScheduledJob, job.id)
                sj.status = "PROMOTED"
                sj.promoted_run_id = uuid.UUID(run_id)
                await session.commit()
            promoted += 1
            logger.info(
                f"[alert-poller] Promoted {job.job_url} → run {run_id}"
            )
        except ProfileMissing as exc:
            # Stays SCHEDULED: promotable once the user fills in the Profile page (or it expires).
            logger.warning(
                f"[alert-poller] Not promoting {job.job_url}: user {exc.user.slug!r} has no profile"
            )
        except AlreadyApplied as exc:
            # Applied (or possibly) since it was scheduled: never promote it automatically.
            async with AsyncSessionLocal() as session:
                sj = await session.get(ScheduledJob, job.id)
                sj.status = "SKIPPED"
                await session.commit()
            logger.info(f"[alert-poller] Not promoting {job.job_url}: {exc}")
        except RunInFlight as exc:
            logger.info(f"[alert-poller] Not promoting {job.job_url} yet: {exc}")  # retried next cycle
        except Exception as exc:
            logger.warning(
                f"[alert-poller] Failed to promote {job.job_url}: {exc}"
            )

    return promoted


# ---------------------------------------------------------------------------
# Backfill search
# ---------------------------------------------------------------------------

async def _search_alert_emails_since(
    gmail: GmailClient,
    sender_patterns: list[str],
    since: str | None,
) -> list[dict]:
    """Search Gmail for alert emails from known senders since a given date.

    *since* is an ISO date string (e.g. "2026-04-10") or None (returns []).
    """
    if not since:
        return []

    from dateutil.parser import parse as parse_date
    try:
        dt = parse_date(since)
        epoch = int(dt.timestamp())
    except (ValueError, TypeError):
        logger.warning(f"[alert-poller] Invalid backfill date: {since!r}")
        return []

    # Build OR query from sender patterns.  Gmail search doesn't support
    # wildcards, so we extract the domain part from *@domain patterns.
    from_parts: list[str] = []
    for pat in sender_patterns:
        if pat.startswith("*@"):
            # *@linkedin.com → from:linkedin.com
            from_parts.append(f"from:{pat[2:]}")
        else:
            from_parts.append(f"from:{pat}")

    if not from_parts:
        return []

    query = f"({' OR '.join(from_parts)}) after:{epoch}"
    logger.info(f"[alert-poller] Backfill search: {query}")

    results = await gmail._search_messages(query, max_results=200)
    messages = [{"id": m["id"]} for m in results]
    logger.info(f"[alert-poller] Backfill found {len(messages)} email(s)")
    return messages


async def trigger_backfill(since: str) -> tuple[int, int]:
    """Delete the alert checkpoint and run a backfill poll from *since* date.

    Called by the API when the user sets a backfill date.
    """
    # Delete existing checkpoint so the poller does a fresh search
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(GmailCheckpoint).where(
                GmailCheckpoint.email == _CHECKPOINT_KEY
            )
        )
        cp = result.scalar_one_or_none()
        if cp:
            await session.delete(cp)
            await session.commit()

    # Set the backfill date in runtime settings, then trigger a poll
    from yahbah.config import set_runtime_setting
    await set_runtime_setting("job_alert_backfill_since", since)

    return await trigger_alert_poll()


# ---------------------------------------------------------------------------
# Checkpoint management
# ---------------------------------------------------------------------------

async def _update_checkpoint(history_id: str) -> None:
    async with AsyncSessionLocal() as session:
        result = await session.execute(
            select(GmailCheckpoint).where(
                GmailCheckpoint.email == _CHECKPOINT_KEY
            )
        )
        cp = result.scalar_one()
        cp.history_id = history_id
        await session.commit()
