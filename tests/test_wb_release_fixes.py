"""Regression for WB MAGPIE-1 and PACKAGE-1; no CAD/network calls."""
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'work')]
from ai_assistant.magpie import free_text_model,load_magpie_config
from prepare_test_handoff import committed_sources,build_package
from unittest.mock import patch


class FreeChatModelTests(unittest.TestCase):
    def row(self,outputs,inputs=None):
        return {'id':'candidate','modalities':{'input':inputs or ['text'],'output':outputs},'pricing':{'prompt':'0','completion':'0'}}
    def test_music_and_image_generation_are_not_free_chat(self):
        for outputs in (['text','audio'],['audio','text'],['text','image'],['audio'],[],['text',{}]):
            with self.subTest(outputs=outputs):self.assertFalse(free_text_model(self.row(outputs)))
    def test_vision_input_text_output_is_eligible(self):
        self.assertTrue(free_text_model(self.row(['text'],['text','image'])))
    def test_missing_price_and_nonzero_or_nonfinite_are_not_free(self):
        for pricing in ({},{'prompt':'0'},{'prompt':'NaN','completion':'0'},{'prompt':'0','completion':'Infinity'},{'prompt':'0.01','completion':'0'}):
            row=self.row(['text']);row['pricing']=pricing
            with self.subTest(pricing=pricing):self.assertFalse(free_text_model(row))
    def test_automatic_selection_skips_lyria(self):
        from ai_assistant.client import AIConfig
        config=AIConfig(model='old',api_key='',base_url='http://127.0.0.1:3425/v1')
        music=self.row(['text','audio']);music['id']='google/models/lyria-3-clip-preview'
        chat=self.row(['text']);chat['id']='auto/glm-5.3-flash'
        with patch('ai_assistant.magpie.read_magpie_config',return_value=config),patch('ai_assistant.magpie.model_catalog',return_value=(music,chat)):
            self.assertEqual(load_magpie_config().model,chat['id'])


class CommittedPackageTests(unittest.TestCase):
    def test_both_outputs_use_commit_despite_later_disk_and_index_changes(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder);repo=root/'repo';repo.mkdir()
            def git(*args):return subprocess.check_output(['git',*args],cwd=repo,stdin=subprocess.DEVNULL,stderr=subprocess.STDOUT)
            git('init');git('config','core.autocrlf','false');git('config','user.email','test@example.invalid');git('config','user.name','Synthetic Test')
            (repo/'src').mkdir();source=repo/'src/chat.py';source.write_bytes(b'original = True\n')
            (repo/'src/credentials.py').write_bytes(b'excluded = True\n')
            git('add','.');git('commit','-m','synthetic baseline');revision=git('rev-parse','HEAD').decode().strip()
            source.write_bytes(b'changed after build starts\n')
            (repo/'src/late.py').write_bytes(b'late indexed source\n');git('add','src/late.py')
            pinned,payloads=committed_sources(repo,revision)
            self.assertEqual(pinned,revision);self.assertEqual(payloads,{'src/chat.py':b'original = True\n'})
            result=build_package(repo,root/'source.zip',revision,committed=True)
            with zipfile.ZipFile(result['package']) as archive:
                self.assertEqual(archive.read('src/chat.py'),payloads['src/chat.py'])
                manifest=json.loads(archive.read('HANDOFF.json'))
            self.assertFalse(manifest['tracked_workspace_dirty'])
            self.assertEqual(manifest['collection_policy'],'immutable_git_commit')
            self.assertEqual(manifest['files']['src/chat.py'],hashlib.sha256(payloads['src/chat.py']).hexdigest())
            self.assertEqual(result['revision'],revision)
            with self.assertRaises(subprocess.CalledProcessError):committed_sources(repo,'does-not-exist')

if __name__=='__main__':unittest.main()
