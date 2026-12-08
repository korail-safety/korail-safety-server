import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

from fastapi import HTTPException

from app.api.routes.internal import (
    GenerationCallbackPayload, StepUpdatePayload, generation_callback, report_generation_step,
)
from app.services.final_video import ensure_final_video

SOURCE = "https://json2video-cdn1.s3.amazonaws.com/clients/test/renders/test.mp4"
MP4 = b"\x00\x00\x00\x18ftypisom" + b"test-payload"


class FinalVideoTests(unittest.TestCase):
    @patch("app.api.routes.internal.storage.object_exists", return_value=False)
    def test_empty_and_partial_scenes_cannot_enter_merge(self, exists):
        for results in ({}, {"1": {"status": "COMPLETED", "sceneVideoUrl": "cached"},
                              "2": {"status": "IN_PROGRESS", "uploaded": True}}):
            for step in ("ADD_NARRATION", "MERGE_VIDEO"):
                job = SimpleNamespace(id=165, video_id="video", scene_results=results,
                                      step="GENERATE_SCENES", progress=35)
                db = MagicMock()
                db.get.return_value = job
                with self.assertRaises(HTTPException) as raised:
                    report_generation_step(StepUpdatePayload(generation_id=165, step=step), db)
                self.assertEqual(raised.exception.status_code, 409)
                self.assertEqual(job.step, "GENERATE_SCENES")
                self.assertEqual(job.progress, 35)
                db.commit.assert_not_called()

    @patch("app.api.routes.internal.storage.object_exists", return_value=True)
    def test_stored_and_reused_scenes_can_enter_merge(self, exists):
        job = SimpleNamespace(id=165, video_id="video", scene_results={
            "1": {"status": "COMPLETED", "sceneVideoUrl": "cached"},
            "2": {"status": "IN_PROGRESS", "uploaded": True},
        }, step="GENERATE_SCENES", progress=70)
        db = MagicMock()
        db.get.return_value = job
        report_generation_step(StepUpdatePayload(generation_id=165, step="MERGE_VIDEO"), db)
        self.assertEqual(job.progress, 90)
        self.assertEqual(job.step, "MERGE_VIDEO")
        exists.assert_called_once_with("scenes/video/165/2.mp4")
        db.commit.assert_called_once()

    @patch("app.services.final_video.httpx.stream")
    @patch("app.services.final_video.storage")
    def test_download_before_completion_and_idempotency(self, storage, stream):
        storage.object_exists.side_effect = [False, True, True]
        response = stream.return_value.__enter__.return_value
        response.headers = {"content-length": str(len(MP4))}
        response.iter_bytes.return_value = [MP4[:5], MP4[5:]]
        captured = []
        storage.upload_fileobj.side_effect = lambda key, file, mime: captured.append((key, file.read(), mime))
        ensure_final_video(159, "videos/159/final.mp4", SOURCE)
        ensure_final_video(159, "videos/159/final.mp4", SOURCE)
        self.assertEqual(captured, [("videos/159/final.mp4", MP4, "video/mp4")])
        self.assertEqual(stream.call_count, 1)
        self.assertFalse(stream.call_args.kwargs["follow_redirects"])

    @patch("app.services.final_video.storage.object_exists", return_value=False)
    def test_missing_file_and_source_are_not_success(self, exists):
        with self.assertRaises(RuntimeError):
            ensure_final_video(159, "videos/159/final.mp4", None)

    @patch("app.services.final_video.storage.object_exists", return_value=False)
    @patch("app.services.final_video.httpx.stream")
    def test_untrusted_source_and_wrong_key_rejected(self, stream, exists):
        for source in ("http://127.0.0.1/admin", "https://example.com/video.mp4", SOURCE.replace("https", "http")):
            with self.assertRaises(ValueError):
                ensure_final_video(159, "videos/159/final.mp4", source)
        with self.assertRaises(ValueError):
            ensure_final_video(159, "videos/160/final.mp4", SOURCE)
        stream.assert_not_called()

    @patch("app.services.final_video.httpx.stream")
    @patch("app.services.final_video.storage")
    def test_error_page_not_saved_as_mp4(self, storage, stream):
        storage.object_exists.return_value = False
        response = stream.return_value.__enter__.return_value
        response.headers = {}
        response.iter_bytes.return_value = [b"<html>File missing</html>"]
        with self.assertRaises(ValueError):
            ensure_final_video(159, "videos/159/final.mp4", SOURCE)
        storage.upload_fileobj.assert_not_called()

    @patch("app.api.routes.internal.ensure_final_video")
    def test_callback_failure_keeps_job_in_progress(self, ensure):
        ensure.side_effect = RuntimeError("storage unavailable")
        job = SimpleNamespace(id=159, video_id="video", status="IN_PROGRESS", progress=90)
        video = SimpleNamespace(video_key=None)
        db = MagicMock()
        db.get.side_effect = [job, video]
        with self.assertRaises(HTTPException) as raised:
            generation_callback(GenerationCallbackPayload(
                generation_id=159, status="COMPLETED", video_key="videos/159/final.mp4", video_url=SOURCE,
            ), db)
        self.assertEqual(raised.exception.status_code, 503)
        self.assertEqual(job.status, "IN_PROGRESS")
        self.assertIsNone(video.video_key)
        db.commit.assert_not_called()

    @patch("app.api.routes.internal.ensure_final_video")
    def test_callback_success_only_after_persistence(self, ensure):
        job = SimpleNamespace(id=159, video_id="video", status="IN_PROGRESS", progress=90)
        video = SimpleNamespace(video_key=None)
        db = MagicMock()
        db.get.side_effect = [job, video]

        def verify_order(*args):
            self.assertEqual(job.status, "IN_PROGRESS")
            self.assertIsNone(video.video_key)

        ensure.side_effect = verify_order
        generation_callback(GenerationCallbackPayload(
            generation_id=159, status="COMPLETED", video_key="videos/159/final.mp4", video_url=SOURCE, duration_sec=32,
        ), db)
        self.assertEqual(job.status, "COMPLETED")
        self.assertEqual(video.video_key, "videos/159/final.mp4")
        self.assertEqual(video.duration_sec, 32)
        db.commit.assert_called_once()


if __name__ == "__main__":
    unittest.main()
