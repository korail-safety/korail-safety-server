import json
import re
import unittest
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import unquote
from unittest.mock import patch
from uuid import uuid4

from app.ai.video_plan import (
    build_generation_clips,
    estimate_duration,
    validate_storyboard_plan,
    voice_elements_by_index,
)


def shot(index, duration=8, characters=None, text="핵심 행동을 확인합니다."):
    characters = ["characters/engineer.png"] if characters is None else characters
    return SimpleNamespace(
        id=index, scene_index=index, duration_sec=duration,
        image_key=f"storyboards/{index}.png", character_keys=characters,
        prompt="Review image", description=text,
        video_prompt="Use Image 1 for the scene." + (
            " Image 2 is the engineer." if characters else ""
        ),
    )


class VideoPlanTests(unittest.TestCase):
    def test_short_report_is_one_clip_with_three_review_shots(self):
        clips = build_generation_clips([shot(1), shot(2), shot(3)])
        self.assertEqual([c["durationSec"] for c in clips], [24])
        self.assertEqual(clips[0]["storyboardIds"], [1, 2, 3])
        self.assertEqual([s["start"] for s in clips[0]["narrationSegments"]], [0, 8, 16])

    def test_long_report_has_no_total_cap_or_dropped_shots(self):
        clips = build_generation_clips([shot(i, 10) for i in range(1, 9)])
        self.assertEqual([c["durationSec"] for c in clips], [30, 30, 20])
        self.assertEqual([i for c in clips for i in c["storyboardIds"]], list(range(1, 9)))

    def test_boundary_does_not_shorten_a_shot(self):
        clips = build_generation_clips([shot(1, 8), shot(2, 7), shot(3, 9), shot(4, 9, [])])
        self.assertEqual([c["durationSec"] for c in clips], [24, 9])

    def test_references_are_renumbered_and_character_deduplicated(self):
        clip = build_generation_clips([shot(1), shot(2), shot(3, characters=[])])[0]
        self.assertEqual(len(clip["imageKeys"]), 4)
        self.assertIn("Image 4 is the engineer", clip["videoPrompt"])
        self.assertIn("Use Image 2 for the scene", clip["videoPrompt"])
        self.assertIn("Use Image 3 for the scene", clip["videoPrompt"])

    def test_zero_characters_and_invalid_reference(self):
        self.assertEqual(len(build_generation_clips([shot(1, characters=[])])[0]["imageKeys"]), 1)
        invalid = shot(1, characters=[])
        invalid.video_prompt = "Use Image 2"
        with self.assertRaises(ValueError):
            build_generation_clips([invalid])

    def test_narration_is_not_silently_capped(self):
        self.assertEqual(estimate_duration("가" * 120), 31)
        with self.assertRaises(ValueError):
            build_generation_clips([shot(1, text="가" * 120)])
        self.assertEqual(estimate_duration("짧은 설명", 12), 12)

    def test_source_sections_can_be_omitted_but_order_and_duration_floor_remain(self):
        scenes = [{"section": s, "description": c * 24, "duration_sec": 3}
                  for s, c in zip(("incident", "action_taken", "prevention"), "가나다")]
        self.assertEqual([s["duration_sec"] for s in validate_storyboard_plan(scenes)], [7, 7, 7])
        self.assertEqual(len(validate_storyboard_plan([scenes[0], scenes[2]])), 2)
        self.assertEqual(len(validate_storyboard_plan(scenes[:1])), 1)
        with self.assertRaises(ValueError):
            validate_storyboard_plan(scenes[1:])
        with self.assertRaises(ValueError):
            validate_storyboard_plan(scenes[::-1])

    def test_99_second_plan_requests_editorial_compaction(self):
        durations = [9, 12, 11, 9, 12, 10, 9, 10, 9, 8]
        sections = ["incident"] * 4 + ["action_taken"] * 2 + ["prevention"] * 4
        scenes = [{"section": section, "description": f"핵심 내용 {i}", "duration_sec": duration}
                  for i, (section, duration) in enumerate(zip(sections, durations))]
        with self.assertRaisesRegex(ValueError, "99초"):
            validate_storyboard_plan(scenes, prefer_compact=True)
        # The editorial target is not a global hard cap for complex source reports.
        self.assertEqual(sum(s["duration_sec"] for s in validate_storyboard_plan(scenes)), 99)

    def test_duplicate_narration_is_rejected(self):
        scenes = [{"section": s, "description": "같은 행동입니다.", "duration_sec": 5}
                  for s in ("incident", "action_taken", "prevention")]
        with self.assertRaisesRegex(ValueError, "중복"):
            validate_storyboard_plan(scenes)

    def test_compaction_starts_above_35_seconds_without_truncating_safety_content(self):
        scenes = [{"section": section, "description": letter * length, "duration_sec": duration}
                  for section, letter, length, duration in zip(
                      ("incident", "action_taken", "prevention"), "가나다", (36, 36, 56), (10, 10, 15))]
        self.assertEqual(sum(s["duration_sec"] for s in
                             validate_storyboard_plan(scenes, prefer_compact=True)), 35)
        scenes[-1]["duration_sec"] = 16
        with self.assertRaisesRegex(ValueError, "30~35초"):
            validate_storyboard_plan(scenes, prefer_compact=True)
        self.assertEqual(sum(s["duration_sec"] for s in validate_storyboard_plan(scenes)), 36)

    def test_missing_source_notice_is_rejected_even_after_retry(self):
        for text in ("당시 조치는 보고서에 없습니다.",
                     "보고서에 당시 조치가 기재되지 않아 확인이 필요합니다.",
                     "당시 조치는 기재되지 않았습니다."):
            with self.subTest(text=text), self.assertRaisesRegex(ValueError, "검수 안내"):
                validate_storyboard_plan([
                    {"section": "incident", "description": text, "duration_sec": 8}
                ])
        # Operational checking is educational content, not a missing-source notice.
        validate_storyboard_plan([
            {"section": "incident", "description": "출입문 상태 확인이 필요합니다.", "duration_sec": 8}
        ])

    def test_long_incident_and_idle_padding_request_rewrite_without_cutting_audio(self):
        for text, duration in (("가" * 60, 16), ("핵심 행동입니다.", 12)):
            scenes = [{"section": "incident", "description": text, "duration_sec": duration}]
            with self.subTest(duration=duration), self.assertRaisesRegex(ValueError, "무음 대기"):
                validate_storyboard_plan(scenes, prefer_compact=True)
            self.assertEqual(validate_storyboard_plan(scenes)[0]["duration_sec"], duration)

    def test_cache_fingerprint_changes_for_any_member_revision(self):
        shots = [shot(1), shot(2)]
        original = build_generation_clips(shots)[0]["planFingerprint"]
        self.assertEqual(original, build_generation_clips(shots)[0]["planFingerprint"])
        shots[1].id = 99
        self.assertNotEqual(original, build_generation_clips(shots)[0]["planFingerprint"])

    def test_voice_json_quotes_and_starts_and_legacy_fallback(self):
        clips = build_generation_clips([shot(1, text='"확인" 후\n진행합니다.'), shot(2)])
        fragment = voice_elements_by_index(clips)["1"]
        elements = json.loads('[{"type":"video"}' + fragment + ']')
        self.assertEqual(elements[1]["text"], '"확인" 후\n진행합니다.')
        self.assertEqual(elements[2]["start"], 8)
        self.assertEqual(voice_elements_by_index([{"index": 1}]), {})

    def test_webhook_includes_timed_voice_fragments(self):
        from app.api.routes.ai import _send_generation_webhook

        clips = build_generation_clips([shot(1), shot(2)])
        with (
            patch("app.api.routes.ai.httpx.post") as post,
            patch("app.api.routes.ai.prepare_intro_scene_prefix", return_value='{"duration":3},'),
        ):
            _send_generation_webhook(123, uuid4(), clips)
        payload = post.call_args.kwargs["json"]
        self.assertEqual(len(payload["scenes"]), 1)
        voices = json.loads("[" + payload["voiceElementsByIndex"]["1"][1:] + "]")
        self.assertEqual([v["start"] for v in voices], [0, 8])
        self.assertTrue(all(v["speed"] == 1 for v in voices))

    def test_make_template_selects_one_narration_source(self):
        template = (Path(__file__).resolve().parents[1]
                    / "docs/local-testing/make-module38-after.txt").read_text().strip()
        # Check the actual Make selection expression, including the legacy JSON
        # fragments, so reintroducing an unconditional voice breaks this test.
        pattern = (r'\{\{ifempty\(get\(1\.voiceElementsByIndex; 96\.data\.index\); '
                   r'join\(add\(emptyarray; decodeURL\("([^"]*)"\); '
                   r'escapeJSON\(96\.data\.description\); decodeURL\("([^"]*)"\)\); '
                   r'emptystring\)\)\}\}')
        selection = re.search(pattern, template)
        self.assertIsNotNone(selection)
        prefix, suffix = map(unquote, selection.groups())
        texts = ['"확인" 후\n진행합니다.', '경로 C:\\rail, 기호 $&를 확인합니다.']
        clip = build_generation_clips([shot(1, text=texts[0]), shot(2, text=texts[1])])[0]
        timed = voice_elements_by_index([clip])["1"]
        for fragment in (timed, "", None):
            with self.subTest(timed=bool(fragment)):
                fallback = prefix + json.dumps(clip["description"], ensure_ascii=False)[1:-1] + suffix
                rendered = template.replace(selection.group(), fragment or fallback)
                rendered = rendered.replace('{{99.data.downloadUrl}}', 'https://example.com/clip.mp4')
                rendered = rendered.replace('{{ifempty(get(1.sectionElementsByIndex; 96.data.index); emptystring)}}', '')
                elements = json.loads(rendered)["elements"]
                voices = [e for e in elements if e["type"] == "voice"]
                self.assertEqual([e["text"] for e in voices], texts if fragment else [clip["description"]])
                self.assertTrue(all("condition" not in e for e in voices))
                if fragment:
                    self.assertNotIn(clip["description"], [e["text"] for e in voices])


if __name__ == "__main__":
    unittest.main()
