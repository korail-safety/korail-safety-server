import json
import struct
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from app.api.routes import internal
from app.models.enums import JobStatus, JobType
from app.services.browser_movie import final_duration


def box(kind, data):
    return struct.pack(">I4s", len(data) + 8, kind) + data


def movie(ms, *packets):
    header = box(b"mvhd", bytes(12) + struct.pack(">II", 1000, ms))
    return box(b"moov", header) + b"".join(box(b"mdat", data) for data in packets)


class BrowserIntroTest(unittest.TestCase):
    def test_final_contains_exact_body_and_three_more_seconds(self):
        body = movie(27000, b"approved")
        self.assertEqual(final_duration(body, movie(30000, b"title", b"approved")), 30)
        for wrong in (movie(29000, b"title", b"approved"), movie(30000, b"title", b"other"),
                      movie(30000, b"approved"), b"broken"):
            with self.assertRaises(ValueError):
                final_duration(body, wrong)

    def test_one_render_uses_original_voice_for_both_old_and_new_script_rows(self):
        job = SimpleNamespace(
            type=JobType.GENERATION, intro_title=None, status=JobStatus.IN_PROGRESS,
            step="ADD_NARRATION", progress=75,
            scene_results={"1": {"bodyPreviewVersion": 1, "status": "COMPLETED", "sceneSourceKey": "clip",
                                 "description": "승강장 안전문을 확인합니다.",
                                 "narrationCues": [
                                     {"text": "문을 확인합니다.", "section": "사건개요", "start": 0,
                                      "audio_key": "old-voice.wav"},
                                     {"text": "신호를 확인합니다.", "section": "재발 방지", "start": 2},
                                 ]}})
        db = Mock()
        db.get.return_value = job
        step = internal.StepUpdatePayload(generationId=1, step="MERGE_VIDEO", sourceDurations={"clip": 5})
        with patch.object(internal.storage, "presigned_url", return_value="scene"):
            first = internal.report_generation_step(step, db)
            second = internal.report_generation_step(step, db)
        self.assertTrue(first["ok"])
        self.assertFalse(second["ok"])
        scenes = json.loads("[" + first["timedScenes"] + "]")
        self.assertEqual(len(scenes), 2)
        for scene in scenes:
            video, voice, caption, heading = scene["elements"]
            self.assertTrue(video["muted"])
            self.assertEqual(voice["voice"], "fHzGR8qcnsDR2uaj9r16")
            self.assertEqual(voice["model"], "elevenlabs-v4")
            self.assertIn(f'>{voice["text"]}<', caption["html"])
            self.assertEqual(heading["duration"], -2)

    def test_parallel_scene_receipts_and_failure_preserve_completed_siblings(self):
        rows = {str(i): {"bodyPreviewVersion": 1, "status": "IN_PROGRESS"} for i in (1, 2, 3)}
        job = SimpleNamespace(scene_results=rows, status=JobStatus.IN_PROGRESS)
        db = Mock()
        db.get.return_value = job
        def progress(index, status, **kwargs):
            internal.report_scene_progress(internal.SceneProgressPayload(
                generationId=1, index=index, status=status, **kwargs), db)
        progress(3, "IN_PROGRESS", providerRequestId="provider-id")
        submitted = job.scene_results["3"]["submittedAt"]
        progress(3, "COMPLETED", sceneVideoUrl="scenes/example/3.mp4")
        progress(3, "IN_PROGRESS", providerRequestId="provider-id")
        self.assertEqual(job.scene_results["3"]["submittedAt"], submitted)
        self.assertEqual(job.scene_results["3"]["status"], "COMPLETED")
        progress(1, "FAILED", errorCode="E-301")
        progress(2, "COMPLETED", sceneVideoUrl="scenes/example/2.mp4")
        self.assertEqual(job.status, JobStatus.FAILED)
        self.assertEqual(job.scene_results["2"]["status"], "COMPLETED")

    def test_long_body_fails_without_submitting_another_cloud_render(self):
        job = SimpleNamespace(type=JobType.GENERATION, status=JobStatus.IN_PROGRESS,
                              step="FINAL_RENDER_SUBMITTED", intro_title=None, video_id=12, id=9,
                              scene_results={"1": {"bodyPreviewVersion": 1}})
        db = Mock()
        db.get.side_effect = [job, SimpleNamespace()]
        callback = internal.GenerationCallbackPayload(generationId=9, status="COMPLETED",
                          videoKey="videos/9/final.mp4", renderDurationSec=27.5)
        with patch.object(internal.httpx, "post") as submit:
            internal.generation_callback(callback, db)
        submit.assert_not_called()
        self.assertEqual(job.error_code, "E-306")

    def test_partial_batch_cannot_advance_to_narration_or_merge(self):
        for step in ("ADD_NARRATION", "MERGE_VIDEO"):
            job = SimpleNamespace(
                type=JobType.GENERATION, intro_title=None, status=JobStatus.IN_PROGRESS,
                step="GENERATE_SCENES", progress=47,
                scene_results={
                    "1": {"bodyPreviewVersion": 1, "status": "COMPLETED"},
                    "2": {"bodyPreviewVersion": 1, "status": "IN_PROGRESS"},
                },
            )
            db = Mock()
            db.get.return_value = job
            result = internal.report_generation_step(
                internal.StepUpdatePayload(generationId=1, step=step), db)
            self.assertFalse(result["ok"])
            self.assertEqual(job.status, JobStatus.FAILED)

    def test_replayed_generation_cannot_submit_the_same_scenes_twice(self):
        job = SimpleNamespace(
            id=8, type=JobType.GENERATION, intro_title=None, status=JobStatus.IN_PROGRESS,
            step="GENERATE_SCENES", scene_results={"1": {"bodyPreviewVersion": 1, "parallelDispatchId": 7}},
        )
        db = Mock()
        db.get.return_value = job
        start = internal.StepUpdatePayload(generationId=8, step="GENERATE_SCENES")
        self.assertTrue(internal.report_generation_step(start, db)["ok"])
        self.assertFalse(internal.report_generation_step(start, db)["ok"])
