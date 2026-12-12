import json
import logging
import re
from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException

from app.ai.schemas import CamelModel
from app.api.deps import DbSession, verify_internal_token
from app.core import storage
from app.core.video_timing import BODY_SECONDS, MAX_VIDEO_SECONDS
from app.models.job import Job, JobStatus
from app.models.video import Video

from app.services import library as library_service
from app.services.json2video import timed_scenes
from app.services.video_duration import fit_render, verify_timed_body
from app.services.narrated_render import render_narrated_body
from app.services.section_overlay import labeled_scene_key

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/internal", tags=["internal"], dependencies=[Depends(verify_internal_token)])

# 진행률(0~100) 배분: 장면 영상 만들기가 제일 오래 걸려서 0~70%를 준다
SCENES_PROGRESS_MAX = 70
# Make가 progress 없이 단계만 보낼 때 쓰는 기본값
STEP_DEFAULT_PROGRESS = {"ADD_NARRATION": 75, "MERGE_VIDEO": 90}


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

@router.post("/generation/progress")
def report_scene_progress(payload: SceneProgressPayload, db: DbSession):
    job = db.get(Job, payload.generation_id, with_for_update=True)
    if job is None:
        raise HTTPException(404, "job not found")
    results = dict(job.scene_results or {})
    existing = results.get(str(payload.index), {})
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
    timed_render_version: int | None = None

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
    response = {"ok": True}
    rows = job.scene_results or {}
    if (payload.step == "MERGE_VIDEO" and payload.timed_render_version == 1
            and rows and all(row.get("narrationCues") for row in rows.values())):
        ordered = [rows[index] for index in sorted(rows, key=int)]
        scenes = timed_scenes(ordered)
        # The Make aggregator supplies a comma-separated list inside the movie's scenes array.
        response["timedScenes"] = ",".join(json.dumps(scene, ensure_ascii=False) for scene in scenes)
        job.scene_results = {index: {**row, "timedRenderVersion": 1} for index, row in rows.items()}
    job.step = payload.step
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
def issue_scene_download_url(payload: DownloadUrlRequest, db: DbSession):
    if not payload.key.startswith("scenes/"):
        raise HTTPException(400, "invalid key")

    key = payload.key
    match = re.fullmatch(r"scenes/([0-9a-f-]{36})/([0-9]{1,18})/([0-9]+)\.mp4", key)
    if match:
        video_id, job_id, index = match.groups()
        job = db.get(Job, int(job_id))
        if job and str(job.video_id) == video_id:
            row = (job.scene_results or {}).get(index, {})
            heading = row.get("sectionHeading")
            if heading and not row.get("narrationCues"):
                key = labeled_scene_key(key, heading)

    download_url = storage.presigned_url(key, expires_in=3600)
    return {
        "downloadUrl": download_url,
        "expiresInSeconds": 3600,
    }

class SceneResultPayload(CamelModel):
    index: int
    scene_video_url: str

class GenerationCallbackPayload(CamelModel):
    generation_id: int
    status: str
    video_key: str | None = None
    duration_sec: int | None = None
    error_code: str | None = None
    scenes: list[SceneResultPayload] | None = None


def _completed_render(job: Job, key: str | None, limit: int) -> tuple[str, int] | None:
    output_key = f"videos/{job.video_id}/{job.id}/fitted-{limit}s.mp4"
    try:
        rows = job.scene_results or {}
        if limit == BODY_SECONDS and rows and all(row.get("timedRenderVersion") == 1 for row in rows.values()):
            if key != f"videos/{job.id}/final.mp4":
                return None
            if not storage.exists(key):
                raise HTTPException(503, "완성 영상 업로드를 기다리는 중입니다.")
            return verify_timed_body(key, sum(row["durationSec"] for row in rows.values()), limit)
        if limit == BODY_SECONDS and rows and all(row.get("narrationCues") for row in rows.values()):
            ordered = [rows[index] for index in sorted(rows, key=int)]
            return render_narrated_body(ordered, f"videos/{job.video_id}/{job.id}/narrated.mp4")
        if not key or not storage.exists(key):
            return None
        return fit_render(key, output_key, limit)
    except HTTPException:
        raise
    except Exception:
        logger.exception("작업 %s MP4 재생 시간 검증 실패", job.id)
        return None


@router.post("/generation/callback")
def generation_callback(payload: GenerationCallbackPayload, db: DbSession):
    job = db.get(Job, payload.generation_id, with_for_update=True)
    if job is None:
        raise HTTPException(404, "job not found")
    if job.status == JobStatus.COMPLETED:
        return {"ok": True}
    video = db.get(Video, job.video_id)
    completed = payload.status == "COMPLETED"
    render = _completed_render(job, payload.video_key, BODY_SECONDS) if completed else None
    if render:
        job.status = JobStatus.COMPLETED
        job.error_code = None
        job.progress = 100
        video.video_key, video.duration_sec = render
        video.body_video_key = video.video_key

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
        job.error_code = "E-305" if completed else payload.error_code
    job.finished_at = datetime.now(UTC)
    db.commit()
    return {"ok": True}



class IntroCallbackPayload(CamelModel):
    generation_id: int
    status: str
    video_key: str | None = None
    duration_sec: int | None = None
    error_code: str | None = None

@router.post("/intro/callback")
def intro_callback(payload: IntroCallbackPayload, db: DbSession):
    job = db.get(Job, payload.generation_id, with_for_update=True)
    if job is None:
        raise HTTPException(404, "job not found")
    if job.status == JobStatus.COMPLETED:
        return {"ok": True}
    video = db.get(Video, job.video_id)
    if video is None:
        raise HTTPException(404, "video not found")
    completed = payload.status == "COMPLETED"
    render = _completed_render(job, payload.video_key, MAX_VIDEO_SECONDS) if completed else None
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
        job.error_code = "E-305" if completed else payload.error_code
        db.commit()
    return {"ok": True}
