from contextlib import closing
import json
from pathlib import Path
import sqlite3
import subprocess
import unittest
from unittest.mock import patch
import test_mrmem_reader as fixtures
from atlas.backends.mrmem_full import MrMemFull
from atlas.model_readout import ModelReadout
from atlas.codex_cli import CodexCli


class ModelReadTests(unittest.TestCase):
    write_memory=fixtures.ReaderTests.write_memory
    def setUp(self):
        fixtures.ReaderTests.setUp(self)
        class Service:
            def search(inner,user,query):return [dict(id='raw:r',content='虚构花圃')]
        self.reader=MrMemFull(self.root,'fiction-user',Service())
        class Completion:
            model='gpt-6.1-terra';effort='medium';calls=0
            def complete(inner,prompt):
                inner.calls+=1
                return json.dumps(dict(claims=[dict(text='虚构花圃',citations=['E1'],kind='supported')],insufficient_evidence=False,gaps=[]))
        self.completion=Completion();self.readout=ModelReadout(self.reader,self.completion)

    def test_source_citations_and_unknown_time(self):
        result=self.readout.read('虚构花圃')
        self.assertEqual(result['claims'][0]['citations'],['E1'])
        self.assertIsNone(result['evidence'][0]['time'])
        self.assertEqual(result['evidence'][0]['ref']['fingerprint'],self.fp)
        self.assertEqual(result['model'],'gpt-6.1-terra')

    def test_invalid_citation_and_post_model_source_change_rejected(self):
        self.completion.complete=lambda prompt:json.dumps(dict(claims=[dict(text='unsupported',citations=['E999'],kind='supported')],insufficient_evidence=False,gaps=[]))
        with self.assertRaises(OSError):self.readout.read('fiction')
        def changed(prompt):
            with closing(sqlite3.connect(self.root/'aml_source.sqlite')) as db:
                db.execute("UPDATE messages SET content='changed'");db.commit()
            return json.dumps(dict(claims=[dict(text='fiction',citations=['E1'],kind='supported')],insufficient_evidence=False,gaps=[]))
        self.completion.complete=changed
        with self.assertRaises(ValueError):self.readout.read('fiction')

    def test_no_evidence_never_calls_model(self):
        self.reader.search_service.search=lambda user,q:[]
        result=self.readout.read('fiction')
        self.assertTrue(result['insufficient_evidence']);self.assertEqual(self.completion.calls,0)

    def test_cli_arguments_unicode_and_cache(self):
        calls=[]
        def run(args,**kwargs):
            calls.append((args,kwargs))
            Path(args[args.index('-o')+1]).write_text('{"answer":"虚构花圃"}',encoding='utf8')
            return subprocess.CompletedProcess(args,0,'{"type":"turn.completed","usage":{"output_tokens":4}}','')
        with patch('atlas.codex_cli.shutil.which',return_value='codex'),patch('atlas.codex_cli.subprocess.run',side_effect=run):
            client=CodexCli(self.root/'cache')
            self.assertEqual(client.complete('虚构证据 🌿'),client.complete('虚构证据 🌿'))
            self.assertEqual(len(calls),1)
            args,kwargs=calls[0]
            self.assertIn('gpt-6.1-terra',args);self.assertIn('model_reasoning_effort="medium"',args)
            self.assertIn('read-only',args);self.assertIn('--ignore-user-config',args)
            self.assertIn('虚构证据 🌿',kwargs['input'])
            self.assertNotIn('shell',kwargs)
            self.assertIn('shell_tool',args)
            self.assertIn('view_image',args)

    def test_compiler_transport_preserves_native_stop_marker(self):
        def run(args,**kwargs):
            Path(args[args.index('-o')+1]).write_text('ANALYSIS: fictional\nJSON: []\nSTOP: 1',encoding='utf8')
            return subprocess.CompletedProcess(args,0,'','')
        with patch('atlas.codex_cli.shutil.which',return_value='codex'),patch('atlas.codex_cli.subprocess.run',side_effect=run):
            self.assertTrue(CodexCli(self.root/'native-cache').complete('fictional native protocol').endswith('STOP: 1'))

    def test_private_evidence_is_model_readable_and_labels_claims(self):
        with closing(sqlite3.connect(self.root/'aml_source.sqlite')) as db:
            db.execute('CREATE TABLE atlas_source_precision(record_id,sensitive)')
            db.execute("INSERT INTO atlas_source_precision VALUES('r',1)");db.commit()
        result=self.readout.read('fiction')
        self.assertEqual(self.completion.calls,1)
        self.assertTrue(result['evidence'][0]['sensitive'])
        self.assertTrue(result['claims'][0]['sensitive'])
        self.assertTrue(result['gaps_sensitive'])
        self.assertTrue(self.reader.search({'q':'fiction'})['items'][0]['sensitive'])

    def test_credentials_never_reach_model(self):
        with self.assertRaises(ValueError):self.readout.read('password=fictional_secret')
        self.assertEqual(self.completion.calls,0)
