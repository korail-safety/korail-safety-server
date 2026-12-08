import json
import unittest
import importlib.util
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from test_video_plan import shot
from app.ai.video_plan import build_generation_clips
from app.ai.section_labels import section_elements_by_index


def labels(clip):
    fragment = section_elements_by_index([clip]).get(str(clip["index"]), "")
    return json.loads('[{"type":"video"}' + fragment + ']')[1:]


class SectionLabelTests(unittest.TestCase):
    def test_migration_preserves_existing_storyboards(self):
        from alembic.migration import MigrationContext
        from alembic.operations import Operations
        from sqlalchemy import create_engine, text
        path = Path(__file__).resolve().parents[1] / 'alembic/versions/2026_12_08_0400-a46d2c109b87_add_storyboard_section.py'
        spec = importlib.util.spec_from_file_location('section_migration', path)
        migration = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(migration)
        engine = create_engine('sqlite://')
        with engine.begin() as connection:
            connection.execute(text('CREATE TABLE storyboards (id INTEGER PRIMARY KEY, description TEXT)'))
            connection.execute(text("INSERT INTO storyboards VALUES (1, '기존 설명')"))
            with patch.object(migration, 'op', Operations(MigrationContext.configure(connection))):
                migration.upgrade()
                self.assertEqual(tuple(connection.execute(text('SELECT description, section FROM storyboards')).one()), ('기존 설명', None))
                connection.execute(text("UPDATE storyboards SET section = 'incident'"))
                self.assertEqual(connection.execute(text('SELECT section FROM storyboards')).scalar_one(), 'incident')
                migration.downgrade()
                self.assertEqual(connection.execute(text('SELECT description FROM storyboards')).scalar_one(), '기존 설명')
        engine.dispose()

    def test_sections_follow_clip_boundaries_without_extending_video(self):
        shots = [shot(i, 10) for i in range(1, 6)]
        for sb, section in zip(shots, ("incident", "incident", "action_taken", "action_taken", "prevention")):
            sb.section = section
        clips = build_generation_clips(shots)
        self.assertEqual([c["durationSec"] for c in clips], [30, 20])
        for clip, expected in zip(clips, (
            [("01  사건 경위", 0, 20), ("02  당시 조치", 20, 10)],
            [("02  당시 조치", 0, 10), ("03  재발방지", 10, 10)],
        )):
            elements = labels(clip)
            self.assertEqual([(e["text"], e["start"], e["duration"]) for e in elements
                              if e["type"] == "text"], expected)
            self.assertEqual([e["type"] for e in elements], ["html", "text"] * len(expected))
            self.assertTrue(all(e["start"] + e["duration"] <= clip["durationSec"] for e in elements))
            for panel, caption in zip(elements[::2], elements[1::2]):
                self.assertEqual(panel["start"], caption["start"])
                self.assertEqual(panel["duration"], caption["duration"])
                self.assertGreater(caption["x"], panel["x"])
                self.assertLess(caption["x"] + caption["width"], panel["x"] + panel["width"])

    def test_old_storyboards_do_not_receive_guessed_labels(self):
        self.assertEqual(labels(build_generation_clips([shot(1)])[0]), [])

    def test_label_duration_is_clamped_to_clip(self):
        clip = {"index": 1, "durationSec": 5, "narrationSegments": [
            {"section": "prevention", "start": 3, "durationSec": 10},
        ]}
        self.assertEqual(labels(clip)[0]["duration"], 2)

    @patch('app.api.routes.ai.prepare_intro_scene_prefix', return_value='{"duration":3},')
    @patch('app.api.routes.ai.httpx.post')
    def test_webhook_labels_are_separate_from_voice_and_intro(self, post, intro):
        from app.api.routes.ai import _send_generation_webhook
        sb = shot(1)
        sb.section = "incident"
        clips = build_generation_clips([sb])
        _send_generation_webhook(1, uuid4(), clips)
        payload = post.call_args.kwargs['json']
        self.assertEqual(payload['sectionElementsByIndex'], section_elements_by_index(clips))
        self.assertEqual(json.loads('[' + payload['voiceElementsByIndex']['1'][1:] + ']')[0]['text'], sb.description)
        self.assertEqual(labels(clips[0])[0]['start'], 0)


if __name__ == '__main__':
    unittest.main()
