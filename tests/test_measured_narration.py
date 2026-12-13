import unittest
from unittest.mock import patch

from app.ai.storyboard_service import _assign_lines, _timing_feedback, _validate_script, plan_storyboard
from app.core.video_sections import section_headings
from app.core.video_timing import narration_seconds
from app.services import narration
from app.services.narration import fits_speech_budget, time_shot


def line(section, text="확인합니다.", seconds=3):
    return {"section": section, "text": text, "seconds": seconds, "audio_key": "example.wav"}


class MeasuredNarrationTest(unittest.TestCase):
    def test_storyboard_timing_needs_only_the_script(self):
        cue = narration.plan_line("사건개요", "  문을 확인합니다.  ")
        self.assertEqual(cue["text"], "문을 확인합니다.")
        self.assertEqual(cue["seconds"], 9 / 7)
        self.assertEqual(narration_seconds(cue["text"]), 2)
        self.assertEqual(_timing_feedback([cue]), "")
        self.assertNotIn("audio_key", cue)

    def test_cutoff_and_unanswered_question(self):
        for invalid in ("문만 열리고 안전문은 닫혔습니", "문만 열리고 안전문은 닫혔습니."):
            with self.assertRaises(ValueError):
                _validate_script([line("사건개요", invalid)])
        with self.assertRaises(ValueError):
            _validate_script([line("사건개요"), line("학습 확인", "어디를 확인합니까?")])

    def test_section_change_and_two_sentences_share_one_image(self):
        planned = [line("사건개요"), line("재발 방지", seconds=4)]
        shots = [{"last_line": 2}]
        _assign_lines(shots, planned)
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
        with patch("app.ai.storyboard_service._plan_json", side_effect=[script, script, script, plan]) as planner, \
             patch("app.ai.storyboard_service.plan_line", side_effect=[
                 line("사건개요", seconds=13), line("사건개요", seconds=5)
             ]) as record:
            plan_storyboard(None, {})
        self.assertEqual(record.call_count, 2)
        feedback = planner.call_args_list[2].args[3]["수정할 사항"]
        self.assertIn("1번 문장", feedback)
        self.assertNotIn("전체 낭독", feedback)

    def test_total_only_overrun_keeps_review_and_does_not_split_short_lines(self):
        lines = [{"section": "사건개요", "text": f"{i}번을 확인합니다."} for i in range(5)]
        script = {"lines": lines}
        revised = {"lines": lines[:3]}
        plan = {"scenes": [{"last_line": 1}, {"last_line": 3}], "characters": []}
        report = {"분석": "같은 보고서"}
        with patch("app.ai.storyboard_service._plan_json", side_effect=[script, script, revised, plan]) as planner, \
             patch("app.ai.storyboard_service.plan_line",
                   side_effect=lambda section, text: line(section, text, seconds=5.8)):
            shots, _ = plan_storyboard(None, report)
        retry = planner.call_args_list[2]
        self.assertEqual(retry.args[1], "reviewed_narration")
        self.assertEqual(retry.args[3]["대본"], lines)
        self.assertEqual(retry.args[3]["보고서 분석"], report)
        self.assertIn("전체 낭독 29.00초", retry.args[3]["수정할 사항"])
        self.assertNotIn("번 문장", retry.args[3]["수정할 사항"])
        self.assertEqual([cue["text"] for shot in shots for cue in shot["narration_cues"]],
                         [item["text"] for item in revised["lines"]])

    def test_timing_feedback_accepts_exact_limits(self):
        self.assertEqual(_timing_feedback([line("사건개요", seconds=s) for s in (9, 9, 6.5)]), "")

    def test_long_recording_replans_before_images(self):
        too_long = {"lines": [{"section": "사건개요", "text": "이상 상태를 확인했습니다."}]}
        shortened = {"lines": [{"section": "사건개요", "text": "상태를 확인했습니다."}]}
        plan = {"scenes": [{"last_line": 1}], "characters": []}
        with patch("app.ai.storyboard_service._plan_json", side_effect=[too_long, too_long, shortened, plan]) as planner, \
             patch("app.ai.storyboard_service.plan_line", side_effect=[
                 line("사건개요", seconds=26), line("사건개요", seconds=5)
             ]):
            shots, _ = plan_storyboard(None, {})
        self.assertEqual([call.args[1] for call in planner.call_args_list],
                         ["narration_script", "reviewed_narration", "reviewed_narration", "scene_breakdown"])
        feedback = planner.call_args_list[2].args[3]["수정할 사항"]
        self.assertIn("전체 낭독", feedback)
        self.assertIn("1번 문장", feedback)
        self.assertEqual(len(shots), 1)
        self.assertEqual(time_shot(shots[0]["narration_cues"], 1)[1], 8)
