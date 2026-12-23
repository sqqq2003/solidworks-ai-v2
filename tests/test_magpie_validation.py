"""Invalid Magpie responses/configs stay actionable and never expose secrets."""
import io
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock
from urllib.error import HTTPError, URLError

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from ai_assistant.client import AssistantError
from ai_assistant.magpie import available_models, load_magpie_config, read_magpie_config


class MagpieValidationTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.path = Path(temp.name) / 'config.toml'
        self.valid = ('model="chat"\n[model_providers.magpie]\n'
                      'base_url="http://127.0.0.1:3425/v1"\n'
                      'wire_api="responses"\napi_key="synthetic-private-token"\n')
        self.path.write_text(self.valid, encoding='utf-8')

    def opener(self, body):
        opener = Mock()
        opener.open.return_value = io.BytesIO(json.dumps(body).encode())
        return opener

    def test_invalid_config_field_types_are_sanitized(self):
        for old, new in (
            ('base_url="http://127.0.0.1:3425/v1"', 'base_url=123'),
            ('base_url="http://127.0.0.1:3425/v1"', 'base_url=["synthetic-private-token"]'),
            ('wire_api="responses"', 'wire_api=["responses"]'),
            ('api_key="synthetic-private-token"', 'api_key=42'),
            ('api_key="synthetic-private-token"', 'env_key=["synthetic-private-token"]'),
        ):
            with self.subTest(new=new):
                self.path.write_text(self.valid.replace(old, new), encoding='utf-8')
                op = self.opener({'data': [{'id': 'chat'}]})
                with self.assertRaises(AssistantError) as caught:
                    load_magpie_config(self.path, opener=op)
                self.assertNotIn('synthetic-private-token', str(caught.exception))
                op.open.assert_not_called()

    def test_blank_or_control_character_model_ids_are_ignored(self):
        cfg = read_magpie_config(self.path)
        rows = [{'id': value} for value in ('   ', '\n', 'bad\rmodel', 'bad\x00id', 'chat')]
        self.assertEqual(available_models(cfg, opener=self.opener({'data': rows})), ('chat',))

    def test_explicit_non_chat_model_is_refused(self):
        for row in ({'id': 'music', 'modalities': {'output': ['text', 'audio']}},
                    {'id': 'image', 'modalities': {'output': ['image']}},
                    {'id': 'embed', 'type': 'embedding'}):
            with self.subTest(row=row), self.assertRaises(AssistantError):
                load_magpie_config(self.path, model=row['id'], opener=self.opener({'data': [row]}))

    def test_explicit_text_model_still_overrides_free_preference(self):
        rows = [{'id': 'free', 'modalities': {'output': ['text']},
                 'pricing': {'prompt': '0', 'completion': '0'}}, {'id': 'chat'}]
        cfg = load_magpie_config(self.path, model='chat', opener=self.opener({'data': rows}))
        self.assertEqual(cfg.model, 'chat')

    def test_auth_and_rate_errors_explain_next_action_without_body(self):
        cfg = read_magpie_config(self.path)
        for code, expected in ((401, '认证'), (403, '权限'), (429, '限流')):
            with self.subTest(code=code):
                op = Mock()
                op.open.side_effect = HTTPError('http://localhost/v1/models', code,
                                               'synthetic-private-token', {},
                                               io.BytesIO(b'synthetic-private-token'))
                with self.assertRaises(AssistantError) as caught:
                    available_models(cfg, opener=op)
                self.assertIn(expected, str(caught.exception))
                self.assertNotIn('synthetic-private-token', str(caught.exception))

    def test_network_failure_is_sanitized(self):
        cfg = read_magpie_config(self.path)
        for error in (TimeoutError('synthetic-private-token'), URLError('synthetic-private-token')):
            with self.subTest(error=type(error).__name__):
                op = Mock(); op.open.side_effect = error
                with self.assertRaises(AssistantError) as caught:
                    available_models(cfg, opener=op)
                self.assertNotIn('synthetic-private-token', str(caught.exception))

    def test_malformed_catalog_remains_a_controlled_error(self):
        cfg = read_magpie_config(self.path)
        for body in (None, 5, [], {'data': None}, {'data': [{}]}, {'data': ['chat']}):
            with self.subTest(body=body), self.assertRaises(AssistantError):
                available_models(cfg, opener=self.opener(body))


if __name__ == '__main__':
    unittest.main()
