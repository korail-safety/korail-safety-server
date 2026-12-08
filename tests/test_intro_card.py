import json
import unittest
from unittest.mock import patch

from app.ai.intro_card import build_intro_scene, prepare_intro_scene_prefix, title_lines


class IntroCardTests(unittest.TestCase):
    @patch('app.api.routes.ai.httpx.post')
    @patch('app.api.routes.ai.prepare_intro_scene_prefix', return_value='{"duration":3},')
    def test_webhook_sends_intro_separately_from_generation_scenes(self, prepare, post):
        from app.api.routes.ai import _send_generation_webhook
        from uuid import UUID
        scenes = []
        _send_generation_webhook(165, UUID('958f111a-0d7a-4080-8e56-a2580c199721'), scenes, '마스콘키 인계 확인')
        prepare.assert_called_once_with('마스콘키 인계 확인')
        payload = post.call_args.kwargs['json']
        self.assertEqual(payload['introScenePrefix'], '{"duration":3},')
        self.assertIs(payload['scenes'], scenes)
        self.assertEqual(payload['voiceElementsByIndex'], {})

    def test_report_title_is_escaped_and_fits_two_lines(self):
        for title in ('마스콘키 미인계로 인한 열차 지연', '가' * 100, '<b>안전</b> "교육"', None):
            with self.subTest(title=title):
                lines = title_lines(title)
                self.assertLessEqual(len(lines), 2)
                self.assertLessEqual(sum(map(len, lines)), 30)
                scene = build_intro_scene(title, 'https://example.com/template.png')
                self.assertEqual(scene['duration'], 3)
                self.assertEqual([e['type'] for e in scene['elements']], ['image', 'text'])
                self.assertNotIn('<b>', scene['elements'][1]['text'])

    @patch('app.ai.intro_card.make_files.download_url', return_value='https://example.com/signed.png')
    @patch('app.ai.intro_card.storage')
    def test_template_uploaded_once_and_prefix_preserves_body_timing(self, storage, download):
        storage.object_exists.side_effect = [False, True]
        body = {'elements': [{'type': 'voice', 'start': 0, 'text': '본편'}]}
        for _ in range(2):
            prefix = prepare_intro_scene_prefix('마스콘키 인계 확인')
            scenes = json.loads('[' + prefix + json.dumps(body) + ']')
            self.assertEqual(len(scenes), 2)
            self.assertEqual(scenes[0]['duration'], 3)
            self.assertEqual(scenes[1], body)
        storage.upload_bytes.assert_called_once()
        self.assertTrue(storage.upload_bytes.call_args.args[1].startswith(b'\x89PNG'))
        self.assertEqual(download.call_args.kwargs['expires_in'], 86400)
