import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from app.api.routes import library
from app.core.errors import AppError
from app.models.enums import VideoStage
from app.schemas.library import SaveVideoRequest


class ConfirmedTitleSaveTest(unittest.TestCase):
    def test_save_publishes_the_existing_movie_without_queueing_any_job(self):
        video_id = uuid4()
        for stage in (VideoStage.GENERATION, VideoStage.COMPLETED):
            db = Mock()
            video = SimpleNamespace(created_by=1, stage=stage, video_key="videos/7/final.mp4",
                                    body_video_key=None)
            db.get.return_value = video
            db.scalar.return_value = None
            body = SaveVideoRequest(fileName="저장용 파일명", accidentTypeName="철도사고")
            with patch.object(library.library_service, "save_video") as save:
                self.assertEqual(library.save_video(video_id, body, SimpleNamespace(id=1), db, Mock()),
                                 {"status": "COMPLETED"})
            save.assert_called_once_with(db, 1, video_id, "저장용 파일명", "철도사고")
            db.add.assert_not_called()
            self.assertEqual(video.video_key, "videos/7/final.mp4")

    def test_old_unpublished_body_requires_explicit_generation(self):
        video_id = uuid4()
        db = Mock()
        db.scalar.return_value = None
        db.get.return_value = SimpleNamespace(created_by=1, stage=VideoStage.GENERATION,
                                              body_video_key="videos/7/final.mp4")
        body = SaveVideoRequest(fileName="저장용 파일명", accidentTypeName="철도사고")
        with patch.object(library.library_service, "save_video") as save:
            with self.assertRaises(AppError) as raised:
                library.save_video(video_id, body, SimpleNamespace(id=1), db, Mock())
            self.assertEqual(raised.exception.code, "INTRO_TITLE_REQUIRED")
            save.assert_not_called()
        db.add.assert_not_called()

    def test_preparation_stops_make_before_render_including_repeated_step(self):
        from app.api.routes import internal
        from app.models.enums import JobStatus
        from app.services import scene_preview as preview

        for uploaded in (True, False):
            video_id = uuid4()
            job = SimpleNamespace(step=preview.PREPARING, video_id=video_id, progress=0,
                                  status=JobStatus.IN_PROGRESS, scene_results={
                                      "1": {"sceneSourceKey": f"scenes/{video_id}/1/1.mp4"}})
            db = Mock()
            db.get.return_value = job
            for reported, progress, expected in (
                ("GENERATE_SCENES", 100, preview.PREPARING),
                ("ADD_NARRATION", 1, preview.PREPARING_NARRATION),
                ("GENERATE_SCENES", 10, preview.PREPARING_NARRATION),
            ):
                update = internal.StepUpdatePayload(generationId=1, step=reported, progress=progress)
                self.assertTrue(internal.report_generation_step(update, db)["ok"])
                self.assertEqual(preview.display_step(job), expected)
            self.assertEqual(job.step, preview.PREPARING)
            self.assertEqual(job.progress, 75)
            step = internal.StepUpdatePayload(generationId=1, step="MERGE_VIDEO")
            with patch.object(internal.storage, "exists", return_value=uploaded):
                self.assertFalse(internal.report_generation_step(step, db)["ok"])
                self.assertFalse(internal.report_generation_step(step, db)["ok"])
            self.assertEqual(job.status, JobStatus.COMPLETED if uploaded else JobStatus.FAILED)

    def test_final_render_gate_opens_once(self):
        from app.api.routes import internal
        from app.models.enums import JobStatus, JobType

        db = Mock()
        db.get.return_value = SimpleNamespace(type=JobType.INTRO, intro_title="확정 제목",
            step=None, progress=0, status=JobStatus.IN_PROGRESS, scene_results={"1": {}})
        step = internal.StepUpdatePayload(generationId=2, step="MERGE_VIDEO", introRenderVersion=1)
        with patch.object(internal.storage, "presigned_url", return_value="signed"):
            self.assertTrue(internal.report_generation_step(step, db)["ok"])
            self.assertFalse(internal.report_generation_step(step, db)["ok"])

    def test_repeated_save_keeps_the_first_pending_title_and_rejects_a_stale_preview(self):
        from app.models.enums import JobStatus

        video_id = uuid4()
        db = Mock()
        db.get.return_value = SimpleNamespace(id=video_id, created_by=1, stage=VideoStage.GENERATION,
                                              accident_type=SimpleNamespace(name="철도사고"))
        generation = SimpleNamespace(id=4, status=JobStatus.COMPLETED, scene_results={})
        final = SimpleNamespace(status=JobStatus.IN_PROGRESS, intro_title="확정 제목")
        tasks = Mock()
        user = SimpleNamespace(id=1)
        def save(title, generation_id):
            body = SaveVideoRequest(fileName=title, accidentTypeName="철도사고", previewGenerationId=generation_id)
            return library.save_video(video_id, body, user, db, tasks)

        with patch.object(library.preview, "latest_generation", return_value=generation), \
             patch.object(library.preview, "latest_final", return_value=final):
            self.assertEqual(save("확정 제목", 4)["status"], "IN_PROGRESS")
            with self.assertRaises(AppError) as changed:
                save("다른 제목", 4)
            self.assertEqual(changed.exception.code, "SAVE_IN_PROGRESS")
            with self.assertRaises(AppError) as stale:
                save("확정 제목", 3)
            self.assertEqual(stale.exception.code, "PREVIEW_CHANGED")
            db.get.return_value.stage = VideoStage.COMPLETED
            final.status = JobStatus.COMPLETED
            self.assertEqual(save("확정 제목", 4)["status"], "COMPLETED")
            with self.assertRaises(AppError) as published:
                save("다른 제목", 4)
            self.assertEqual(published.exception.code, "ALREADY_SAVED")
        tasks.add_task.assert_not_called()
        db.add.assert_not_called()
