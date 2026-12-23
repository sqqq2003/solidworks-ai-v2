"""Magpie discovery/config contracts with synthetic credentials; no network."""
import io,json,sys,tempfile,unittest
from pathlib import Path
from unittest.mock import Mock,patch
sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'src')]
from ai_assistant import AssistantError
from ai_assistant.magpie import read_magpie_config,load_magpie_config,available_models

class MagpieConnectionTests(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory();self.addCleanup(temp.cleanup)
        self.path=Path(temp.name)/'config.toml'
        self.path.write_text('model="unavailable-model"\n[model_providers.magpie]\nbase_url="http://127.0.0.1:3425/v1"\nwire_api="responses"\nexperimental_bearer_token="synthetic-local-secret"\n',encoding='utf-8')
    def opener(self,models):
        opener=Mock();opener.open.return_value=io.BytesIO(json.dumps({'data':[{'id':m} for m in models]}).encode())
        return opener
    def test_fallback_uses_advertised_model_without_changing_config(self):
        before=self.path.read_bytes();opener=self.opener(['auto/glm-5.3-flash'])
        config=load_magpie_config(self.path,opener=opener)
        self.assertEqual(config.model,'auto/glm-5.3-flash');self.assertEqual(self.path.read_bytes(),before)
        self.assertNotIn('synthetic-local-secret',repr(config));self.assertNotIn('synthetic-local-secret',json.dumps(config.public_status()))
        request=opener.open.call_args.args[0]
        self.assertEqual(request.full_url,'http://127.0.0.1:3425/v1/models')
        self.assertEqual(request.get_header('Authorization'),'Bearer synthetic-local-secret')
    def test_explicit_unknown_model_refused(self):
        with self.assertRaises(AssistantError):load_magpie_config(self.path,model='missing',opener=self.opener(['available']))
    def test_remote_config_refused_without_network(self):
        self.path.write_text(self.path.read_text(encoding='utf-8').replace('http://127.0.0.1:3425','https://example.com'),encoding='utf-8')
        opener=self.opener(['available'])
        with self.assertRaises(AssistantError):load_magpie_config(self.path,opener=opener)
        opener.open.assert_not_called()
    def test_bad_model_listing_refused(self):
        config=read_magpie_config(self.path)
        for body in (b'[]',b'{"data":[]}',b'not-json',b'x'*1048577):
            with self.subTest(size=len(body)),self.assertRaises(AssistantError):
                opener=Mock();opener.open.return_value=io.BytesIO(body);available_models(config,opener=opener)
    def test_missing_config_has_sanitized_error(self):
        with self.assertRaises(AssistantError) as caught:read_magpie_config(self.path.parent/'missing')
        self.assertNotIn(str(self.path.parent),str(caught.exception))

    def test_mixed_music_image_and_unknown_price_models_never_pick_non_text_or_fake_free(self):
        from ai_assistant.magpie import selection_note
        def raw_opener(rows):
            op=Mock();op.open.return_value=io.BytesIO(json.dumps({'data':rows}).encode());return op
        # Even when music/image models come first and are priced 0, fallback must pick text model and not claim free when pricing is missing.
        rows=[
            {'id':'suno/music-free','modalities':{'output':['audio']},'pricing':{'prompt':'0','completion':'0'}},
            {'id':'flux/image-free','modalities':{'output':['image']},'pricing':{'prompt':'0','completion':'0'}},
            {'id':'omni/image-out','modalities':{'output':['text','image']},'pricing':{'prompt':'0','completion':'0'}},
            {'id':'chat/unpriced-free-in-name','modalities':{'output':['text']}},
        ]
        cfg=load_magpie_config(self.path,opener=raw_opener(rows))
        self.assertEqual(cfg.model,'chat/unpriced-free-in-name')
        self.assertIn('未确认免费',selection_note(cfg))
        # When an explicit zero-priced text-only model exists, prefer it over unpriced text models.
        rows_with_free=rows+[{'id':'chat/verified-zero','modalities':{'output':['text']},'pricing':{'prompt':'0','completion':'0'}}]
        cfg_free=load_magpie_config(self.path,opener=raw_opener(rows_with_free))
        self.assertEqual(cfg_free.model,'chat/verified-zero')
        self.assertIn('标价为零',selection_note(cfg_free))
        # Catalog with only music/image output models must refuse rather than select audio/image for text chat.
        with self.assertRaises(AssistantError):
            load_magpie_config(self.path,opener=raw_opener(rows[:3]))

if __name__=='__main__':unittest.main()
