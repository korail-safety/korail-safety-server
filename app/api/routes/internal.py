import json
import math
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx
from fastapi import APIRouter, Depends, HTTPException
from pydantic import Field, FiniteFloat

from app.ai.schemas import CamelModel
from app.api.deps import DbSession, verify_internal_token
from app.core import storage
from app.core.config import settings
from app.core.video_timing import BODY_SECONDS, INTRO_SECONDS, MAX_VIDEO_SECONDS
from app.models.job import Job, JobStatus
from app.models.enums import JobType
from app.models.video import Video

from app.services import library as library_service
from app.services import scene_preview as preview
from app.services.json2video import intro_scene, narrated_body_scenes, timed_scenes


router = APIRouter(prefix="/internal", tags=["internal"], dependencies=[Depends(verify_internal_token)])

# 진행률(0~100) 배분: 장면 영상 만들기가 제일 오래 걸려서 0~70%를 준다
SCENES_PROGRESS_MAX = 70
# Make가 progress 없이 단계만 보낼 때 쓰는 기본값
STEP_DEFAULT_PROGRESS = {"ADD_NARRATION": preview.NARRATION_PROGRESS, "MERGE_VIDEO": 90}


def _raise_progress(job: Job, value: int) -> None:
    """진행률은 올라가기만 한다 (늦게 온 요청 때문에 바가 뒤로 가지 않게)"""
    job.progress = max(job.progress or 0, min(max(value, 0), 100))


def _scenes_progress(results: dict) -> int:
    """다 만든 장면 수 / 전체 장면 수로 장면 단계 진행률을 계산한다.
    재사용한 장면(처음부터 COMPLETED)과 업로드를 시작한 장면을 다 만든 것으로 본다."""
    if not results:
        return 0
    done = sum(
        1 for item in results.values() if item.get("status") == "COMPLETED" or item.get("uploaded")
    )
    return round(SCENES_PROGRESS_MAX * done / len(results))


class SceneProgressPayload(CamelModel):
    generation_id: int
    index: int
    status: str
    scene_video_url: str | None = None
    error_code: str | None = None
    provider_request_id: str | None = None

@router.post("/generation/progress")
def report_scene_progress(payload: SceneProgressPayload, db: DbSession):
    job = db.get(Job, payload.generation_id, with_for_update=True)
    if job is None:
        raise HTTPException(404, "job not found")
    results = dict(job.scene_results or {})
    existing = results.get(str(payload.index), {})
    if preview.is_rendered_body(job):
        if not existing:
            raise HTTPException(400, "unknown scene index")
        if job.status == JobStatus.COMPLETED or existing.get("status") in ("COMPLETED", "FAILED"):
            return {"ok": True}
        if payload.provider_request_id and payload.status == "IN_PROGRESS":
            existing = dict(existing)
            existing.setdefault("providerRequestId", payload.provider_request_id)
            existing.setdefault("submittedAt", datetime.now(UTC).isoformat())
        if payload.status == "FAILED" and job.status == JobStatus.IN_PROGRESS:
            job.status = JobStatus.FAILED
            job.error_code = payload.error_code or "E-301"
            job.finished_at = datetime.now(UTC)
    results[str(payload.index)] = {
        **existing,
        "status": payload.status,
        "sceneVideoUrl": payload.scene_video_url,
        "errorCode": payload.error_code,
    }
    job.scene_results = results
    db.commit()
    return {"ok": True}

class UploadUrlRequest(CamelModel):
    generation_id: int
    index: int
    content_type: str

class StepUpdatePayload(CamelModel):
    generation_id: int
    step: str
    progress: int | None = None
    intro_render_version: int | None = None
    timed_render_version: int | None = None
    source_durations: dict[str, FiniteFloat] = Field(default_factory=dict)

@router.post("/generation/upload-url")
def issue_scene_upload_url(payload: UploadUrlRequest, db: DbSession):
    job = db.get(Job, payload.generation_id, with_for_update=True)
    if job is None:
        raise HTTPException(404, "job not found")

    key = f"scenes/{job.video_id}/{job.id}/{payload.index}.mp4"
    upload_url = storage.presigned_upload_url(key, payload.content_type, expires_in=900)

    # Make는 장면 영상을 다 만든 뒤 업로드 주소를 받으러 오므로, 이때 그 장면을 완료로 보고 진행률을 올린다
    results = dict(job.scene_results or {})
    scene = dict(results.get(str(payload.index), {}))
    scene["uploaded"] = True
    results[str(payload.index)] = scene
    job.scene_results = results
    _raise_progress(job, _scenes_progress(results))
    db.commit()

    return {
        "uploadUrl": upload_url,
        "requiredContentType": payload.content_type,
        "expiresInSeconds": 900,
        "key": key,
    }

@router.post("/generation/step")
def report_generation_step(payload: StepUpdatePayload, db: DbSession):
    job = db.get(Job, payload.generation_id, with_for_update=True)
    if job is None:
        raise HTTPException(404, "job not found")
    if job.status in (JobStatus.FAILED, JobStatus.COMPLETED):
        return {"ok": False}
    rows = job.scene_results or {}
    if job.step == preview.PREPARING:
        if payload.step == "MERGE_VIDEO":
            keys = [preview.source_key(job.video_id, row) for row in rows.values()]
            if not keys or not all(key and storage.exists(key) for key in keys):
                job.status, job.error_code = JobStatus.FAILED, "E-305"
            else:
                job.scene_results = {i: {**row, "status": "COMPLETED"} for i, row in rows.items()}
                job.step, job.status, job.progress = preview.READY, JobStatus.COMPLETED, 100
            job.finished_at = datetime.now(UTC)
            db.commit()
            # Make's filter ahead of JSON2Video must stop here, including on repeated notifications.
            return {"ok": False}
        if payload.step == "ADD_NARRATION":
            _raise_progress(job, max(preview.NARRATION_PROGRESS, payload.progress or 0))
        elif payload.step == "GENERATE_SCENES":
            _raise_progress(job, min(SCENES_PROGRESS_MAX, payload.progress or 0))
        db.commit()
        return {"ok": True}
    if job.step == preview.RENDER_SENT:
        return {"ok": False}
    response = {"ok": True}
    body = preview.is_rendered_body(job) and job.type == JobType.GENERATION
    if body and payload.step == "GENERATE_SCENES":
        if any(row.get("parallelDispatchId") == job.id for row in rows.values()):
            return {"ok": False}
        job.scene_results = {key: {**row, "parallelDispatchId": job.id} for key, row in rows.items()}
    if payload.step == "MERGE_VIDEO" and job.intro_title:
        if payload.intro_render_version != 1:
            job.status = JobStatus.FAILED
            job.error_code = "E-305"
            job.finished_at = datetime.now(UTC)
            db.commit()
            return {"ok": False, "errorCode": job.error_code}
        response["introScenePrefix"] = json.dumps(intro_scene(job.intro_title), ensure_ascii=False) + ","
    if body and payload.step in ("ADD_NARRATION", "MERGE_VIDEO") and any(
        row.get("status") != "COMPLETED" for row in rows.values()
    ):
        job.status, job.error_code, job.finished_at = JobStatus.FAILED, "E-305", datetime.now(UTC)
        db.commit()
        return {"ok": False}
    if body and payload.step == "MERGE_VIDEO":
        try:
            scenes = narrated_body_scenes([rows[k] for k in sorted(rows, key=int)], payload.source_durations)
        except ValueError:
            job.status, job.error_code, job.finished_at = JobStatus.FAILED, "E-305", datetime.now(UTC)
            db.commit()
            return {"ok": False}
        response["timedScenes"] = ",".join(json.dumps(scene, ensure_ascii=False) for scene in scenes)
    elif (payload.step == "MERGE_VIDEO" and payload.timed_render_version == 1
            and rows and all(row.get("narrationCues") for row in rows.values())):
        ordered = [rows[index] for index in sorted(rows, key=int)]
        try:
            scenes = timed_scenes(ordered, payload.source_durations)
        except ValueError as exc:
            job.status = JobStatus.FAILED
            job.error_code = "E-305"
            job.finished_at = datetime.now(UTC)
            db.commit()
            return {"ok": False, "errorCode": job.error_code, "message": str(exc)}
        # The Make aggregator supplies a comma-separated list inside the movie's scenes array.
        response["timedScenes"] = ",".join(json.dumps(scene, ensure_ascii=False) for scene in scenes)
        job.scene_results = {index: {**row, "timedRenderVersion": 1} for index, row in rows.items()}
    single_render = body or (job.type == JobType.INTRO and job.intro_title)
    job.step = preview.RENDER_SENT if payload.step == "MERGE_VIDEO" and single_render else payload.step
    if payload.progress is not None:
        # Make가 직접 보낸 값이 우선
        job.progress = min(max(payload.progress, 0), 100)
    elif payload.step in STEP_DEFAULT_PROGRESS:
        _raise_progress(job, STEP_DEFAULT_PROGRESS[payload.step])
    db.commit()
    return response

class DownloadUrlRequest(CamelModel):
    key: str

@router.post("/generation/download-url")
def issue_scene_download_url(payload: DownloadUrlRequest):
    if not payload.key.startswith("scenes/"):
        raise HTTPException(400, "invalid key")

    download_url = storage.presigned_url(payload.key, expires_in=3600)
    return {
        "downloadUrl": download_url,
        "expiresInSeconds": 3600,
    }

class SceneResultPayload(CamelModel):
    index: int
    scene_video_url: str

class RenderCallbackPayload(CamelModel):
    generation_id: int
    status: str
    video_key: str | None = None
    video_url: str | None = None
    duration_sec: int | None = None
    render_duration_sec: FiniteFloat | None = None
    error_code: str | None = None


class GenerationCallbackPayload(RenderCallbackPayload):
    scenes: list[SceneResultPayload] | None = None


def _completed_render(job: Job, payload: RenderCallbackPayload, limit: int, corrected: bool = False) -> tuple[str, int] | None:
    key, seconds = payload.video_key, payload.render_duration_sec
    filename = "fitted.mp4" if corrected else "final.mp4"
    if key != f"videos/{job.id}/{filename}" or seconds is None or not 0 < seconds <= limit:
        return None
    if not storage.exists(key):
        raise HTTPException(503, "완성 영상 업로드를 기다리는 중입니다.")
    rows = job.scene_results or {}
    intro_seconds = INTRO_SECONDS if job.intro_title else 0
    if intro_seconds and seconds <= intro_seconds:
        return None
    if preview.is_rendered_body(job) and job.type == JobType.GENERATION:
        return key, math.ceil(seconds)
    if (intro_seconds or limit == BODY_SECONDS) and rows and all(row.get("narrationCues") for row in rows.values()):
        expected = intro_seconds + sum(row["durationSec"] for row in rows.values())
        if (not all(row.get("timedRenderVersion") == 1 for row in rows.values())
                or not 0 < expected <= limit or abs(seconds - expected) > 1 / 25):
            return None
        return key, expected
    return key, math.ceil(seconds)


def _request_fit(job: Job, payload: RenderCallbackPayload, limit: int, corrected: bool) -> bool:
    """Only older, over-length renders need a second cloud pass."""
    if job.step == "FIT_VIDEO" and not corrected:
        return True  # A duplicate notification for the original render.
    if corrected or payload.status != "COMPLETED" or payload.video_key != f"videos/{job.id}/final.mp4":
        return False
    seconds = payload.render_duration_sec
    if seconds is None or not (limit < seconds <= 4 * (limit - 0.12)):
        return False
    if limit == BODY_SECONDS and any(r.get("timedRenderVersion") for r in (job.scene_results or {}).values()):
        return False
    source = urlsplit(payload.video_url or "")
    if source.scheme != "https" or not (
        (source.hostname or "").endswith(".json2video.com")
        or source.hostname == "json2video-cdn1.s3.amazonaws.com"
    ):
        return False
    route = "generation" if limit == BODY_SECONDS else "intro"
    scene = {"elements": [{"type": "video", "src": payload.video_url, "speed": seconds / (limit - 0.12),
                            "duration": -1, "resize": "contain"}]}
    try:
        response = httpx.post(settings.make_generation_webhook_url, json={
            "type": "introMerge", "generationId": job.id, "videoId": str(job.video_id),
            "fitScenes": json.dumps(scene),
            "finalCallbackUrl": f"{settings.public_base_url}/internal/{route}/callback?corrected=true",
            "internalToken": settings.internal_api_token,
        }, headers={"X-Internal-Token": settings.internal_api_token}, timeout=10)
        response.raise_for_status()
    except httpx.HTTPError:
        raise HTTPException(503, "영상 길이 보정 요청을 다시 시도해 주세요.") from None
    job.step = "FIT_VIDEO"
    return True


@router.post("/generation/callback")
def generation_callback(payload: GenerationCallbackPayload, db: DbSession, corrected: bool = False):
    job = db.get(Job, payload.generation_id, with_for_update=True)
    if job is not None and job.type == JobType.INTRO and job.intro_title:
        return intro_callback(payload, db, corrected)
    if job is None or job.type != JobType.GENERATION:
        raise HTTPException(404, "job not found")
    if job.status in (JobStatus.COMPLETED, JobStatus.FAILED):
        return {"ok": True}
    if corrected and job.step != "FIT_VIDEO":
        return {"ok": True}
    limit = MAX_VIDEO_SECONDS if job.intro_title else BODY_SECONDS
    if not preview.is_rendered_body(job) and job.step != preview.PREPARING and not job.intro_title and _request_fit(job, payload, limit, corrected):
        db.commit()
        return {"ok": True}
    video = db.get(Video, job.video_id)
    completed = payload.status == "COMPLETED"
    render = _completed_render(job, payload, limit, corrected) if completed and job.step != preview.PREPARING else None
    if render:
        job.status = JobStatus.COMPLETED
        job.error_code = None
        job.progress = 100
        video.video_key, video.duration_sec = render
        video.body_video_key = None if job.intro_title else video.video_key

        if payload.scenes:
            results = dict(job.scene_results or {})
            for scene in payload.scenes:
                existing = results.get(str(scene.index), {})
                results[str(scene.index)] = {
                    **existing,
                    "status": "COMPLETED",
                    "sceneVideoUrl": scene.scene_video_url,
                    "errorCode": None,
                }
            job.scene_results = results
    else:
        job.status = JobStatus.FAILED
        if completed and (job.intro_title or preview.is_rendered_body(job)) and (payload.render_duration_sec or 0) > limit:
            job.error_code = "E-306"
        else:
            job.error_code = "E-305" if completed else payload.error_code
    job.finished_at = datetime.now(UTC)
    db.commit()
    return {"ok": True}



@router.post("/intro/callback")
def intro_callback(payload: RenderCallbackPayload, db: DbSession, corrected: bool = False):
    job = db.get(Job, payload.generation_id, with_for_update=True)
    if job is None or job.type != JobType.INTRO:
        raise HTTPException(404, "job not found")
    if job.status in (JobStatus.COMPLETED, JobStatus.FAILED):
        return {"ok": True}
    if corrected and job.step != "FIT_VIDEO":
        return {"ok": True}
    if not job.intro_title and _request_fit(job, payload, MAX_VIDEO_SECONDS, corrected):
        db.commit()
        return {"ok": True}
    video = db.get(Video, job.video_id)
    if video is None:
        raise HTTPException(404, "video not found")
    completed = payload.status == "COMPLETED"
    render = _completed_render(job, payload, MAX_VIDEO_SECONDS, corrected) if completed else None
    job.finished_at = datetime.now(UTC)
    if render:
        job.status = JobStatus.COMPLETED
        job.error_code = None
        job.progress = 100
        video.video_key, video.duration_sec = render
        library_service.save_video(
            db, video.created_by, video.id, video.title, video.accident_type.name
        )
    else:
        job.status = JobStatus.FAILED
        job.error_code = ("E-306" if job.intro_title and (payload.render_duration_sec or 0) > MAX_VIDEO_SECONDS
                          else "E-305") if completed else payload.error_code
        db.commit()
    return {"ok": True}
