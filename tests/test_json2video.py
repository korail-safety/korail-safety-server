import json
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from fastapi import HTTPException

from app.api.routes import internal
from app.services import json2video


def row(index, section, *, duration=5):
    return {
        "durationSec": duration, "sceneSourceKey": f"scenes/test/{index}.mp4",
        "narrationCues": [{"text": "문을 확인합니다.", "section": section,
                           "audio_key": f"voice-{index}.wav", "start": 0, "seconds": 2}],
    }


class SingleRenderTest(unittest.TestCase):
    def test_preview_uses_the_same_cue_timing_and_headings_as_the_movie(self):
        from app.ai.schemas import PreviewScene
        from app.services.scene_preview import public_scenes

        first = row(1, "사건개요")
        second = row(2, "사고 원인", duration=8)
        second["narrationCues"].append({"section": "재발 방지", "text": "확인합니다.",
                                        "audio_key": "last.wav", "start": 3.25, "seconds": 2.5})
        rows = {"1": {**first, "description": ""}, "2": {**second, "description": ""}}
        with patch.object(json2video.storage, "presigned_url", side_effect=lambda key: key):
            preview = [PreviewScene.model_validate(s) for s in public_scenes(rows)]
            movie = json2video.timed_scenes([first, second], {"scenes/test/1.mp4": 5, "scenes/test/2.mp4": 8})
        for scene, rendered in zip(preview, movie, strict=True):
            self.assertEqual(scene.duration_sec, rendered["duration"])
            tracks = [(e["start"], e["src"]) for e in rendered["elements"] if e["type"] == "audio"]
            self.assertEqual([(cue.start, cue.audio_url) for cue in scene.narration], tracks)
        self.assertEqual(preview[1].narration[-1].heading, "3. 재발 방지 대책")

    def test_short_long_sources_and_cue_timing(self):
        first = row(1, "사건개요")
        first["narrationCues"].append({"text": '두 번째 "문장"', "section": "사고 원인",
                                       "audio_key": "second.wav", "start": 2.25, "seconds": 2})
        second = row(2, "사고 원인")
        durations = {first["sceneSourceKey"]: 4, second["sceneSourceKey"]: 6}
        with patch.object(json2video.storage, "presigned_url", side_effect=lambda key: "signed/" + key):
            scenes = json2video.timed_scenes([first, second], durations)
        video, hold, audio, caption, heading, audio2, caption2, heading2 = scenes[0]["elements"]
        self.assertEqual((hold["type"], hold["start"] + hold["duration"]), ("html", 5))
        self.assertLessEqual(hold["start"], 4)
        self.assertIn(video["src"], hold["html"])
        self.assertEqual((video["loop"], video["muted"]), (1, True))
        self.assertEqual(scenes[1]["elements"][0]["speed"], 1.2)
        self.assertEqual((caption["duration"], heading["duration"], audio2["start"]), (2.25, 2.25, 2.25))
        self.assertIn(">두 번째 &quot;문장&quot;<", caption2["html"])
        self.assertEqual(caption2["duration"], 2.75)
        self.assertEqual(audio["src"], "signed/voice-1.wav")
        for overlay, label in zip((heading, heading2, scenes[1]["elements"][-1]),
                                  ("1. 사건개요", "2. 사고 원인", "2. 사고 원인"), strict=True):
            self.assertIn(f">{label}<", overlay["html"])

    def test_narrated_caption_wraps_only_at_spaces_and_pads_both_boxes(self):
        text = "테스트 화면에서 자막 상자의 줄바꿈과 여백을 확인합니다."
        shot = row(1, "사건개요")
        shot["narrationCues"][0]["text"] = text
        with patch.object(json2video.storage, "presigned_url", return_value="clip"):
            scene, = json2video.narrated_body_scenes([shot], {shot["sceneSourceKey"]: 5})
        _, voice, caption, heading = scene["elements"]
        self.assertEqual(voice["text"], text)
        self.assertIn(">테스트 화면에서 자막 상자의\n줄바꿈과 여백을 확인합니다.<", caption["html"])
        self.assertIn('.korail-label{white-space:pre', caption["html"])
        self.assertIn('<span class="korail-label"', heading["html"])
        self.assertIn("padding:14px 24px", caption["html"])
        self.assertIn("padding:10px 24px", heading["html"])

    def test_unspaced_term_explicit_break_and_literal_markup_survive_layout(self):
        term = "철도안전관리체계" * 3 + "-KTX"
        caption = json2video._text(f"{term}\n<확인> & 점검", 0, 5, heading=False)
        self.assertIn(f">{term}\n&lt;확인&gt; &amp; 점검<", caption["html"])
        self.assertNotIn("font:700 38px", caption["html"])

    def test_only_negotiated_and_fully_timed_jobs_select_the_new_mode(self):
        for version, second, expected in [(None, row(2, "사고 원인"), False), (1, {}, False),
                                          (1, row(2, "사고 원인"), True)]:
            with self.subTest(version=version, expected=expected):
                rows = {"2": second, "1": row(1, "사건개요")}
                job = SimpleNamespace(intro_title=None, type=internal.JobType.GENERATION, step=None, scene_results=rows, progress=80, status=internal.JobStatus.IN_PROGRESS)
                db = Mock()
                db.get.return_value = job
                payload = internal.StepUpdatePayload(generationId=9, step="MERGE_VIDEO", timedRenderVersion=version)
                with patch.object(internal, "timed_scenes", return_value=[{"duration": 5}]) as build:
                    result = internal.report_generation_step(payload, db)
                self.assertEqual("timedScenes" in result, expected)
                if expected:
                    build.assert_called_once_with([rows["1"], rows["2"]], {})
                    self.assertEqual(json.loads("[" + result["timedScenes"] + "]"), [{"duration": 5}])
                    self.assertTrue(all(r["timedRenderVersion"] == 1 for r in job.scene_results.values()))
                else:
                    build.assert_not_called()

    def test_callback_accepts_only_existing_original_output_without_encoding(self):
        job = SimpleNamespace(intro_title=None, id=7, scene_results={"1": {**row(1, "사건개요"), "timedRenderVersion": 1}})
        payload = internal.GenerationCallbackPayload(generationId=7, status="COMPLETED",
            videoKey="videos/7/final.mp4", durationSec=5, renderDurationSec=5)
        with patch.object(internal.storage, "exists", return_value=True) as exists:
            self.assertEqual(internal._completed_render(job, payload, 27), (payload.video_key, 5))
            for key, seconds in [("videos/8/final.mp4", 5), (payload.video_key, 5.4),
                                 (payload.video_key, 27.01), (payload.video_key, None)]:
                with self.subTest(key=key, seconds=seconds):
                    bad = payload.model_copy(update={"video_key": key, "render_duration_sec": seconds})
                    self.assertIsNone(internal._completed_render(job, bad, 27))
            self.assertIsNone(internal._completed_render(job, payload, 27, corrected=True))
            fitted = payload.model_copy(update={"video_key": "videos/7/fitted.mp4"})
            self.assertEqual(internal._completed_render(job, fitted, 27, corrected=True), (fitted.video_key, 5))
            exists.return_value = False
            with self.assertRaises(HTTPException) as err:
                internal._completed_render(job, payload, 27)
            self.assertEqual(err.exception.status_code, 503)

    def test_missing_source_fails_only_the_current_job(self):
        job = SimpleNamespace(intro_title=None, step=None, status=internal.JobStatus.IN_PROGRESS, scene_results={"1": row(1, "사고 원인")})
        db = Mock()
        db.get.return_value = job
        step = internal.StepUpdatePayload(generationId=7, step="MERGE_VIDEO", timedRenderVersion=1)
        self.assertFalse(internal.report_generation_step(step, db)["ok"])
        self.assertEqual(job.status, internal.JobStatus.FAILED)
        self.assertFalse(internal.report_generation_step(step, db)["ok"])

    def test_oversize_legacy_render_is_retimed_once_with_its_sound(self):
        job = SimpleNamespace(intro_title=None, id=7, video_id="fixture", scene_results={}, step=None)
        payload = internal.RenderCallbackPayload(generationId=7, status="COMPLETED", videoKey="videos/7/final.mp4",
            videoUrl="https://assets.json2video.com/test.mp4", durationSec=27, renderDurationSec=27.35)
        with patch.object(internal.httpx, "post") as post:
            self.assertTrue(internal._request_fit(job, payload, 27, False))
            self.assertTrue(internal._request_fit(job, payload, 27, False))
            self.assertFalse(internal._request_fit(job, payload, 27, True))
            post.assert_called_once()
            request = post.call_args.kwargs["json"]
            self.assertIn("generation/callback?corrected=true", request["finalCallbackUrl"])
            video = json.loads(request["fitScenes"])["elements"][0]
            self.assertEqual(video["src"], payload.video_url)
            self.assertGreater(video["speed"], 1)
            self.assertFalse(video.get("muted", False))

    def test_confirmed_title_is_first_scene_in_both_render_modes(self):
        for timed in (True, False):
            rows = {"1": row(1, "사건개요")} if timed else {"1": {}}
            title = '승강장 "문 닫힘" 확인'
            job = SimpleNamespace(intro_title=title, step=None, type=internal.JobType.INTRO, scene_results=rows, progress=0,
                                  status=internal.JobStatus.IN_PROGRESS)
            db = Mock()
            db.get.return_value = job
            step = internal.StepUpdatePayload(generationId=7, step="MERGE_VIDEO",
                timedRenderVersion=1, introRenderVersion=1, sourceDurations={"scenes/test/1.mp4": 5})
            with patch.object(internal.storage, "presigned_url", side_effect=lambda key: key):
                response = internal.report_generation_step(step, db)
            body = response.get("timedScenes", '{"elements":[]}')
            scenes = json.loads("[" + response["introScenePrefix"] + body + "]")
            self.assertEqual(len(scenes), 2)
            self.assertEqual(scenes[0]["duration"], 3)
            self.assertEqual(scenes[0]["elements"][1]["text"], title)
            self.assertEqual("timedScenes" in response, timed)

    def test_titled_generation_rejects_body_only_and_never_requests_length_correction(self):
        job = SimpleNamespace(id=7, video_id="fixture", type=internal.JobType.GENERATION,
                              progress=90, step="MERGE_VIDEO", status=internal.JobStatus.IN_PROGRESS,
                              intro_title="승강장 점검", scene_results={
                                  "1": {**row(1, "사건개요", duration=27), "timedRenderVersion": 1}})
        payload = internal.GenerationCallbackPayload(generationId=7, status="COMPLETED",
            videoKey="videos/7/final.mp4", renderDurationSec=30)
        with patch.object(internal.storage, "exists", return_value=True):
            self.assertEqual(internal._completed_render(job, payload, 30), (payload.video_key, 30))
            self.assertIsNone(internal._completed_render(job, payload.model_copy(update={"render_duration_sec": 27}), 30))
            db = Mock()
            db.get.side_effect = [job, Mock()]
            with patch.object(internal.httpx, "post") as webhook:
                internal.generation_callback(payload.model_copy(update={"render_duration_sec": 31}), db)
                webhook.assert_not_called()
            self.assertEqual((job.status, job.error_code), (internal.JobStatus.FAILED, "E-306"))

    def test_title_requires_compatible_make_scenario(self):
        db = Mock()
        db.get.return_value = SimpleNamespace(intro_title="승강장 점검", step=None, scene_results={},
                                              status=internal.JobStatus.IN_PROGRESS)
        step = internal.StepUpdatePayload(generationId=7, step="MERGE_VIDEO")
        self.assertFalse(internal.report_generation_step(step, db)["ok"])
        self.assertEqual(db.get.return_value.status, internal.JobStatus.FAILED)
