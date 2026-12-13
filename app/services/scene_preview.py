"""Prepare source clips for review and reuse those same clips for the final render."""
import json
import logging
from datetime import UTC, datetime
from uuid import UUID

import httpx
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core import storage
from app.core.config import settings
from app.core.database import SessionLocal
from app.core.video_sections import section_headings
from app.models import Job, Storyboard
from app.models.enums import JobStatus, JobType
from app.services.json2video import legacy_heading_elements

logger = logging.getLogger(__name__)
PREPARING = "PREPARE_SCENES"
PREPARING_NARRATION = "PREPARE_NARRATION"
NARRATION_PROGRESS = 75
READY = "PREVIEW_READY"
RENDER_SENT = "FINAL_RENDER_SUBMITTED"


def is_rendered_body(job: Job) -> bool:
    rows = job.scene_results or {}
    return bool(rows) and all(row.get("bodyPreviewVersion") == 1 for row in rows.values())


def display_step(job: Job) -> str | None:
    # Scene uploads can reach 70%; the next milestone is Make's ADD_NARRATION callback.
    if job.step == RENDER_SENT and job.type == JobType.GENERATION and is_rendered_body(job):
        return "MERGE_VIDEO"
    if job.step == PREPARING and (job.progress or 0) >= NARRATION_PROGRESS:
        return PREPARING_NARRATION
    return job.step


def latest_generation(db: Session, video_id: UUID) -> Job | None:
    return db.scalar(select(Job).where(Job.video_id == video_id, Job.type == JobType.GENERATION)
                     .order_by(Job.id.desc()).limit(1))


def latest_final(db: Session, generation: Job) -> Job | None:
    return db.scalar(select(Job).where(Job.video_id == generation.video_id, Job.type == JobType.INTRO,
                                      Job.id > generation.id).order_by(Job.id.desc()).limit(1))


def source_key(video_id: UUID, row: dict) -> str | None:
    for key in (row.get("sceneSourceKey"), row.get("sceneVideoUrl")):
        if key and key.startswith(f"scenes/{video_id}/"):
            return key
    return None


def preview_rows(db: Session, job: Job) -> dict[str, dict]:
    rows = {}
    for index, raw in sorted((job.scene_results or {}).items(), key=lambda pair: int(pair[0])):
        key = source_key(job.video_id, raw)
        if not key:
            return {}
        row = {**raw, "sceneSourceKey": key}
        if "description" not in row:
            storyboard = db.get(Storyboard, row.get("storyboardId"))
            if not storyboard or storyboard.video_id != job.video_id:
                return {}
            row.update(description=storyboard.description or "", durationSec=storyboard.duration_sec)
            row.setdefault("narrationCues", storyboard.narration_cues or [])
        rows[index] = row
    return rows


def public_scenes(rows: dict[str, dict]) -> list[dict]:
    headings = iter(section_headings([cue.get("section") for row in rows.values()
                                    for cue in row.get("narrationCues", [])]))
    return [{
        "index": int(index), "videoUrl": storage.presigned_url(row["sceneSourceKey"]),
        "durationSec": row.get("durationSec"), "sectionHeading": row.get("sectionHeading"),
        "description": row["description"],
        "narration": [{"text": cue["text"], "audioUrl": storage.presigned_url(cue["audio_key"]),
                       "start": cue["start"], "seconds": cue["seconds"], "heading": next(headings)}
                      for cue in row.get("narrationCues", [])],
    } for index, row in rows.items()]


def reused_scenes(rows: dict[str, dict]) -> list[dict]:
    return [{"index": int(index), "needsGeneration": False,
             "existingSceneVideoUrl": row["sceneSourceKey"], "description": row["description"],
             "durationSec": row.get("durationSec"), "sectionHeading": row.get("sectionHeading"),
             "narrationCues": row.get("narrationCues", [])}
            for index, row in rows.items()]


def send_generation_webhook(job_id: int, video_id: UUID, scenes: list[dict]) -> None:
    try:
        voices = {}
        for scene in scenes:
            cues = scene.get("narrationCues", [])
            if scene.get("bodyPreviewVersion") == 1:
                continue  # The body render supplies the voice and captions together.
            if cues:
                elements = [{"type": "audio", "src": storage.presigned_url(cue["audio_key"]),
                             "start": cue["start"]} for cue in cues]
            elif scene.get("sectionHeading"):
                elements = legacy_heading_elements(scene["description"], scene["sectionHeading"])
            else:
                continue
            voices[str(scene["index"])] = "".join("," + json.dumps(element) for element in elements)
        response = httpx.post(
            settings.make_generation_webhook_url,
            json={
                "generationId": job_id,
                "videoId": str(video_id),
                "scenes": [{k: v for k, v in scene.items() if k != "narrationCues"} for scene in scenes],
                "voiceElementsByIndex": voices,
                "progressCallbackUrl": f"{settings.public_base_url}/internal/generation/progress",
                "finalCallbackUrl": f"{settings.public_base_url}/internal/generation/callback",
                "internalToken": settings.internal_api_token,
                "internalBaseUrl": f"{settings.public_base_url}/internal/generation",
            },
            #Make에서 특정헤더만 통과되도록 인증 필터 걸어놓음.
            headers={"X-Internal-Token": settings.internal_api_token},
            timeout=10,
        )
        response.raise_for_status()
    except httpx.HTTPError:
        logger.exception("생성 웹훅 전송 실패 (job %s)", job_id)
        db = SessionLocal()
        try:
            job = db.get(Job, job_id, with_for_update=True)
            if job is not None and job.status == JobStatus.IN_PROGRESS and job.step != RENDER_SENT:
                job.status = JobStatus.FAILED
                job.error_code = "E-301"
                job.finished_at = datetime.now(UTC)
                db.commit()
        finally:
            db.close()
