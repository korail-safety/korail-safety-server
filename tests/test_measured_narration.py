import unittest
from unittest.mock import patch

from app.ai.storyboard_service import _assign_lines, _validate_script, plan_storyboard
from app.core.video_sections import section_headings
from app.services.narration import fits_speech_budget, time_shot


def line(section, text="확인합니다.", seconds=3):
    return {"section": section, "text": text, "seconds": seconds, "audio_key": "example.wav"}


class MeasuredNarrationTest(unittest.TestCase):
    def test_cutoff_and_unanswered_question(self):
        for invalid in ("문만 열리고 안전문은 닫혔습니", "문만 열리고 안전문은 닫혔습니."):
            with self.assertRaises(ValueError):
                _validate_script([line("사건개요", invalid)])
        with self.assertRaises(ValueError):
            _validate_script([line("사건개요"), line("학습 확인", "어디를 확인합니까?")])

    def test_section_change_and_two_sentences_share_one_image(self):
        recorded = [line("사건개요"), line("재발 방지", seconds=4)]
        shots = [{"last_line": 2}]
        _assign_lines(shots, recorded)
        cues = shots[0]["narration_cues"]
        self.assertEqual([cue["start"] for cue in cues], [0, 3.25])
        self.assertEqual(section_headings([cue["section"] for cue in cues]), ["1. 사건개요", "2. 재발 방지 대책"])
        self.assertEqual(shots[0]["duration_sec"], 10)

    def test_old_and_new_prevention_labels_share_one_section_number(self):
        self.assertEqual(section_headings(["사건개요", "재발 방지", "재발 방지 대책"]),
                         ["1. 사건개요", "2. 재발 방지 대책", "2. 재발 방지 대책"])

    def test_readability_budget_allows_five_distinct_shots(self):
        shots = [{"last_line": i} for i in range(1, 6)]
        _assign_lines(shots, [line("사건개요", seconds=4) for _ in shots])
        self.assertEqual(sum(s["duration_sec"] for s in shots), 25)

    def test_rejects_missing_or_overlapping_lines_and_long_cuts(self):
        for ends in ([1], [2, 2], [3], [2]):
            speech = 10 if ends == [2] else 3
            with self.assertRaises(ValueError):
                _assign_lines([{"last_line": end} for end in ends], [line("사건개요", seconds=speech)] * 2)
        self.assertFalse(fits_speech_budget([line("사건개요", seconds=25)]))

    def test_dense_sentence_replans_even_when_total_fits(self):
        script = {"lines": [{"section": "사건개요", "text": "상태를 확인했습니다."}]}
        plan = {"scenes": [{"last_line": 1}], "characters": []}
        with patch("app.ai.storyboard_service._plan_json", side_effect=[script, script, script, script, plan]), \
             patch("app.ai.storyboard_service.record_line", side_effect=[
                 line("사건개요", seconds=13), line("사건개요", seconds=5)
             ]) as record:
            plan_storyboard(None, {}, "fixture")
        self.assertEqual(record.call_count, 2)

    def test_long_recording_replans_before_images(self):
        too_long = {"lines": [{"section": "사건개요", "text": "이상 상태를 확인했습니다."}]}
        shortened = {"lines": [{"section": "사건개요", "text": "상태를 확인했습니다."}]}
        plan = {"scenes": [{"last_line": 1}], "characters": []}
        with patch("app.ai.storyboard_service._plan_json", side_effect=[too_long, too_long, shortened, shortened, plan]) as planner, \
             patch("app.ai.storyboard_service.record_line", side_effect=[
                 line("사건개요", seconds=26), line("사건개요", seconds=5)
             ]):
            shots, _ = plan_storyboard(None, {}, "fixture")
        self.assertEqual([call.args[1] for call in planner.call_args_list],
                         ["narration_script", "reviewed_narration", "narration_script", "reviewed_narration", "scene_breakdown"])
        self.assertEqual(len(shots), 1)
        self.assertEqual(time_shot(shots[0]["narration_cues"], 1)[1], 8)
