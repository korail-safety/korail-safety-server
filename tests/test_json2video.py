import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

from app.api.routes import internal
from app.services import json2video, video_duration


def row(index, section, *, duration=5):
    return {
        "durationSec": duration, "sceneSourceKey": f"scenes/test/{index}.mp4",
        "narrationCues": [{"text": "문을 확인합니다.", "section": section,
                           "audio_key": f"voice-{index}.wav", "start": 0, "seconds": 2}],
    }


class SingleRenderTest(unittest.TestCase):
    def test_short_long_sources_and_cue_timing(self):
        first = row(1, "사건개요")
        first["narrationCues"].append({"text": '두 번째 "문장"', "section": "사고 원인",
                                       "audio_key": "second.wav", "start": 2.25, "seconds": 2})
        with patch.object(json2video.storage, "download_file"), \
                patch.object(json2video, "media_seconds", side_effect=[4, 6]), \
                patch.object(json2video, "_last_frame_url", return_value="signed/still.png"), \
                patch.object(json2video.storage, "presigned_url", side_effect=lambda key: "signed/" + key):
            scenes = json2video.timed_scenes([first, row(2, "사고 원인")])
        video, hold, audio, caption, heading, audio2, caption2, heading2 = scenes[0]["elements"]
        self.assertEqual((hold["type"], hold["start"], hold["duration"], hold["src"]), ("image", 4, 1, "signed/still.png"))
        self.assertEqual((video["loop"], video["muted"]), (1, True))
        self.assertEqual(scenes[1]["elements"][0]["speed"], 1.2)
        self.assertEqual((caption["duration"], heading["duration"], audio2["start"]), (2.25, 2.25, 2.25))
        self.assertEqual((caption2["text"], caption2["duration"]), ('두 번째 "문장"', 2.75))
        self.assertEqual(audio["src"], "signed/voice-1.wav")
        self.assertEqual([heading["text"], heading2["text"], scenes[1]["elements"][-1]["text"]],
                         ["1. 사건개요", "2. 사고 원인", "2. 사고 원인"])

    def test_only_negotiated_and_fully_timed_jobs_select_the_new_mode(self):
        for version, second, expected in [(None, row(2, "사고 원인"), False), (1, {}, False),
                                          (1, row(2, "사고 원인"), True)]:
            with self.subTest(version=version, expected=expected):
                rows = {"2": second, "1": row(1, "사건개요")}
                job = SimpleNamespace(scene_results=rows, progress=80)
                db = Mock()
                db.get.return_value = job
                payload = internal.StepUpdatePayload(generationId=9, step="MERGE_VIDEO", timedRenderVersion=version)
                with patch.object(internal, "timed_scenes", return_value=[{"duration": 5}]) as build:
                    result = internal.report_generation_step(payload, db)
                self.assertEqual("timedScenes" in result, expected)
                if expected:
                    build.assert_called_once_with([rows["1"], rows["2"]])
                    self.assertEqual(json.loads("[" + result["timedScenes"] + "]"), [{"duration": 5}])
                    self.assertTrue(all(r["timedRenderVersion"] == 1 for r in job.scene_results.values()))
                else:
                    build.assert_not_called()

    def test_callback_accepts_only_existing_original_output_without_encoding(self):
        job = SimpleNamespace(id=7, video_id="fixture", scene_results={
            "1": {"durationSec": 5, "timedRenderVersion": 1}})
        with patch.object(internal, "render_narrated_body") as old, patch.object(internal, "fit_render") as fit, \
                patch.object(video_duration.storage, "exists", return_value=True) as exists, \
                patch.object(video_duration.storage, "download_file"), patch.object(video_duration, "media_seconds", return_value=5):
            self.assertEqual(internal._completed_render(job, "videos/7/final.mp4", 27), ("videos/7/final.mp4", 5))
            self.assertIsNone(internal._completed_render(job, "videos/8/final.mp4", 27))
            exists.return_value = False
            with self.assertRaises(HTTPException) as err:
                internal._completed_render(job, "videos/7/final.mp4", 27)
            self.assertEqual(err.exception.status_code, 503)
            old.assert_not_called()
            fit.assert_not_called()

    def test_rejects_wrong_actual_duration_instead_of_speeding_up_completed_body(self):
        with patch.object(video_duration.storage, "download_file"), patch.object(video_duration, "media_seconds", return_value=27.4):
            with self.assertRaises(ValueError):
                video_duration.verify_timed_body("videos/7/final.mp4", 27, 27)
