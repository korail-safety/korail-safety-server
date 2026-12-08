from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException

from app.ai.schemas import CamelModel
from app.api.deps import DbSession, verify_internal_token
from app.core import storage
from app.models.job import Job, JobStatus
from app.models.video import Video

from app.services import library as library_service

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
    job = db.get(Job, payload.generation_id)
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

@router.post("/generation/upload-url")
def issue_scene_upload_url(payload: UploadUrlRequest, db: DbSession):
    job = db.get(Job, payload.generation_id)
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
    job = db.get(Job, payload.generation_id)
    if job is None:
        raise HTTPException(404, "job not found")
    job.step = payload.step
    if payload.progress is not None:
        # Make가 직접 보낸 값이 우선
        job.progress = min(max(payload.progress, 0), 100)
    elif payload.step in STEP_DEFAULT_PROGRESS:
        _raise_progress(job, STEP_DEFAULT_PROGRESS[payload.step])
    db.commit()
    return {"ok": True}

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

class GenerationCallbackPayload(CamelModel):
    generation_id: int
    status: str
    video_key: str | None = None
    duration_sec: int | None = None
    error_code: str | None = None
    scenes: list[SceneResultPayload] | None = None

@router.post("/generation/callback")
def generation_callback(payload: GenerationCallbackPayload, db: DbSession):
    job = db.get(Job, payload.generation_id)
    if job is None:
        raise HTTPException(404, "job not found")
    video = db.get(Video, job.video_id)
    upload_missing = (
        payload.status == "COMPLETED"
        and payload.video_key is not None
        and not storage.exists(payload.video_key)
    )
    if payload.status == "COMPLETED" and not upload_missing:
        job.status = JobStatus.COMPLETED
        job.error_code = None          # ← 추가: 이전 실패 기록 지우기
        job.progress = 100
        video.video_key = payload.video_key
        video.body_video_key = payload.video_key   # ← 추가: 최종 영상(인트로x) 원본도 같이 보관
        video.duration_sec = payload.duration_sec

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
        job.error_code = "E-305" if upload_missing else payload.error_code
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
    job = db.get(Job, payload.generation_id)
    if job is None:
        raise HTTPException(404, "job not found")
    video = db.get(Video, job.video_id)
    if video is None:
        raise HTTPException(404, "video not found")
    # 완료인데 videoKey가 없으면 video_key를 None으로 덮어써 본편까지 잃으므로 실패로 본다
    upload_missing = payload.status == "COMPLETED" and (
        payload.video_key is None or not storage.exists(payload.video_key)
    )
    job.finished_at = datetime.now(UTC)
    if payload.status == "COMPLETED" and not upload_missing:
        job.status = JobStatus.COMPLETED
        job.error_code = None
        job.progress = 100
        video.video_key = payload.video_key
        video.duration_sec = payload.duration_sec
        db.commit()
        library_service.save_video(
            db, video.created_by, video.id, video.title, video.accident_type.name
        )
    else:
        job.status = JobStatus.FAILED
        job.error_code = "E-305" if upload_missing else payload.error_code
        db.commit()
    return {"ok": True}