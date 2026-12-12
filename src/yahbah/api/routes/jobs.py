"""
POST /jobs — enqueue a new application run for the active user (409 if the job was, or may have been,
applied to by them, or they have no profile).
"""
from fastapi import APIRouter, Depends, Request
from pydantic import BaseModel

from yahbah.api.deps import current_user
from yahbah.api.errors import api_error, enqueue_refused
from yahbah.db.models import AppUser
from yahbah.jobs import AlreadyApplied, ProfileMissing, RunInFlight, submit_job_for_application
from yahbah.url_utils import UnsafeURLError, normalize_job_url

router = APIRouter()


class EnqueueJobRequest(BaseModel):
    job_url: str  # Greenhouse application URL


class EnqueueJobResponse(BaseModel):
    run_id: str
    status: str
    job_url: str


@router.post("", response_model=EnqueueJobResponse, status_code=201)
async def enqueue_job(
    request: Request,
    body: EnqueueJobRequest,
    user: AppUser = Depends(current_user),
) -> EnqueueJobResponse:
    try:
        job_url = await normalize_job_url(body.job_url)
    except UnsafeURLError as exc:
        raise api_error(422, "invalid_url", f"URL not allowed: {exc}") from exc

    try:
        temporal = request.app.state.temporal
        run_id = await submit_job_for_application(job_url, temporal, user_id=user.id)
    except (AlreadyApplied, RunInFlight, ProfileMissing) as exc:
        raise enqueue_refused(exc) from exc
    except Exception as exc:
        raise api_error(503, "temporal_unavailable", f"Failed to start workflow: {exc}") from exc

    return EnqueueJobResponse(
        run_id=run_id,
        status="PENDING",
        job_url=job_url,
    )
