import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch
from uuid import uuid4

from app.api.routes import library
from app.core.errors import AppError
from app.models.enums import VideoStage
from app.schemas.library import UpdateVideoInfoRequest


class ConfirmedTitleSaveTest(unittest.TestCase):
    def test_save_publishes_the_existing_movie_without_queueing_any_job(self):
        video_id = uuid4()
        for stage in (VideoStage.GENERATION, VideoStage.COMPLETED):
            db = Mock()
            video = SimpleNamespace(created_by=1, stage=stage, video_key="videos/7/final.mp4",
                                    body_video_key=None)
            db.get.return_value = video
            body = UpdateVideoInfoRequest(fileName="저장용 파일명", accidentTypeName="철도사고")
            with patch.object(library.library_service, "save_video") as save:
                self.assertEqual(library.save_video(video_id, body, SimpleNamespace(id=1), db),
                                 {"status": "COMPLETED"})
            save.assert_called_once_with(db, 1, video_id, "저장용 파일명", "철도사고")
            db.add.assert_not_called()
            self.assertEqual(video.video_key, "videos/7/final.mp4")

    def test_old_unpublished_body_requires_explicit_generation(self):
        video_id = uuid4()
        db = Mock()
        db.get.return_value = SimpleNamespace(created_by=1, stage=VideoStage.GENERATION,
                                              body_video_key="videos/7/final.mp4")
        body = UpdateVideoInfoRequest(fileName="저장용 파일명", accidentTypeName="철도사고")
        with patch.object(library.library_service, "save_video") as save:
            with self.assertRaises(AppError) as raised:
                library.save_video(video_id, body, SimpleNamespace(id=1), db)
            self.assertEqual(raised.exception.code, "INTRO_TITLE_REQUIRED")
            save.assert_not_called()
        db.add.assert_not_called()
