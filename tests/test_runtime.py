import copy
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import dispatch, production, rsi, state
from scripts.ledger import Ledger, digest, inside, manifest

ROOT = Path(__file__).resolve().parents[1]


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.log = Ledger(self.root/'state.json')
        self.st = dict(id='e', kind='episode', revision=1, generation=1, test=False,
                       state='PRE_RENDER_REVIEW', approvals={}, baseline={'course':'c'}, steps={})

    def test_replay_after_snapshot_failure(self):
        with patch('scripts.ledger.atomic', side_effect=OSError):
            with self.assertRaises(OSError):
                self.log.commit('k','a',self.st)
        log = Ledger(self.log.path)
        self.assertEqual(log.commit('k','a',self.st)['seq'], 1)
        self.assertEqual(len(log.events), 1)
        with self.assertRaises(ValueError):
            log.commit('k','b',self.st)
        log.path.write_text(json.dumps(dict(log.value, state='READY_RENDER')))
        with self.assertRaises(ValueError):
            Ledger(log.path)

    def test_permissions(self):
        st = self.st
        for stage in ('production','pre_render'):
            with self.assertRaises(ValueError):
                state.advance(st, 'READY_RENDER')
            st['approvals'][stage] = dict(state.binding(st, stage), actor='a',source='s')
        before = copy.deepcopy(st['approvals'])
        state.advance(st, 'READY_RENDER')
        self.assertEqual(st['approvals'], before)
        for field, value in [('id','other'), ('revision',2), ('generation',2)]:
            with self.assertRaises(ValueError):
                state.permission(dict(st, **{field:value}), 'pre_render')
        st['approvals']['pre_render']['revoked'] = True
        with self.assertRaises(ValueError):
            production.authorize(st,'render',{})

    def test_wrong_change(self):
        st = self.st
        with patch.object(state,'inputs',return_value={'content':'new'}), patch.object(state,'compute_hashes',return_value={}):
            st['test'] = True
            with self.assertRaises(ValueError):
                state.change_version(st, 'publish')
            state.change_version(st, 'terms')
            self.assertEqual((st['revision'], st['state']), (2,'SPEC_DRAFT'))

    def request(self, i):
        return dict(request_id=str(i), instance_id='instance'+str(i), estimate=50000,
                    role='writer', material_hash='m',candidate_hash='c')

    def test_budget(self):
        for i in range(4):
            dispatch.reserve(self.log,self.request(i),'routine')
        dispatch.reserve(self.log,self.request(0),'routine')
        self.assertEqual(len(self.log.events),4)
        with self.assertRaises(ValueError):
            dispatch.reserve(self.log,self.request(4),'routine')

    def test_missing_and_duplicate(self):
        req = self.request(1)
        dispatch.reserve(self.log,req,'routine')
        with self.assertRaises(ValueError):
            dispatch.reserve(self.log,dict(req,request_id='2'),'routine')
        receipt = dict(req,tokens=None,executor='Muse',backend='local-test',
                       session_id='s',output_hash='o',log_path='p',exit_code=1)
        with self.assertRaises(ValueError):
            dispatch.settle(self.log,dict(receipt,candidate_hash='wrong'))
        dispatch.settle(self.log,receipt)
        with self.assertRaises(ValueError):
            dispatch.reserve(self.log,self.request(2),'routine')
        dispatch.settle(self.log,dict(receipt,tokens=11))
        dispatch.reserve(self.log,self.request(2),'routine')

    def test_material(self):
        (self.root/'link').symlink_to(self.root.parent)
        for name in ('../secret','/tmp/secret','link/secret'):
            with self.assertRaises(ValueError):
                inside(self.root,name)
        spec = rsi.load_spec(ROOT/'specs/ep01-1.yaml')
        student = dispatch.student_handout(spec)
        self.assertNotIn(spec['exercise']['answer'], student)
        self.assertNotIn('/end', student)
        spec['segments'][0]['handout'] = spec['exercise']['answer']
        with self.assertRaises(ValueError):
            dispatch.student_handout(spec)

    def test_media_denied(self):
        for step in production.ORDER:
            with self.subTest(step=step):
                with patch.object(state, 'RSI',self.root), patch.object(rsi,'RSI',self.root):
                    args = type('Args',(),dict(spec=str(self.root/'specs/e.yaml'),cmd=step,
                                               dry_run=False,hash_only=False,allow_legacy=False,no_realrun=False))
                    with self.assertRaisesRegex(ValueError,'未初始化'):
                        production.execute(rsi,args,{'episode':{'id':'e'}})
                    self.assertFalse((self.root/'runs').exists())

    def test_assembly_drift(self):
        tpl = self.root/'tpl'
        spec = {'segments':[{'num':1}]}
        for path in (self.root/'audio/seg01.mp3',tpl/'public/audio/seg01.mp3',
                     self.root/'data.json',tpl/'src/data.json'):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'1')
        production.verify_assembly(self.root,tpl,spec)
        (tpl/'public/audio/seg01.mp3').write_bytes(b'2')
        with self.assertRaises(ValueError):
            production.verify_assembly(self.root,tpl,spec)

    def test_pipeline_simulated(self):
        from scripts import muse
        import argparse
        import shutil
        spec = {'episode':{'id':'e'}, 'segments':[{'num':1}]}
        st = self.st
        st.update(run_id='run',baseline={'course':'c','repo':'commit','source':'s'})
        st['approvals']['production'] = dict(state.binding(st,'production'), actor='user',source='signed')
        log = self.log
        log.commit('init','init',st)
        tpl = self.root/'templates'
        for name in ('node_modules/.bin/remotion','src/index.ts','package.json','package-lock.json','remotion.config.ts','tsconfig.json'):
            p = tpl/name
            p.parent.mkdir(exist_ok=True,parents=True)
            p.write_bytes(b'test')

        def write(name, value='data'):
            p = rsi.ep_dir(spec)/name
            p.parent.mkdir(parents=True,exist_ok=True)
            p.write_text(value)

        def build(_):
            for name in ('data.json','e.srt','e-同步讲义.md'):
                write(name)
            (rsi.TEMPLATES/'public/audio').mkdir(parents=True)
            shutil.copy(rsi.ep_dir(spec)/'audio/seg01.mp3',rsi.TEMPLATES/'public/audio')
            shutil.copy(rsi.ep_dir(spec)/'data.json',rsi.TEMPLATES/'src')

        def render(_,stills_only=False):
            if stills_only:
                write('frames/index.json','{"frames":[{"file":"test.png"}]}')
                write('frames/test.png')
            else:
                write('e.mp4')

        args = argparse.Namespace(spec=str(self.root/'specs/e.yaml'),dry_run=False,hash_only=False,
                                  allow_legacy=False,no_realrun=False)
        with patch.multiple(state, RSI=self.root, journal=lambda *a:log, guard=lambda *a:None), \
             patch('scripts.production.subprocess.check_output',return_value=b''), \
             patch.multiple(rsi, RSI=self.root,TEMPLATES=tpl,validate=lambda s:([],[]),
                            load_spec=lambda p:spec if Path(p).name=='e.yaml' else rsi.COURSE,
                            effective_repo=lambda s:{'commit':'commit'},
                            cmd_tts=lambda s:(write('audio/seg01.mp3'),write('audio/seg01.hash')),
                            cmd_build=build,cmd_render=render,cmd_qc=lambda *a,**kw:write('qc-report.md') or 0):
            for step in production.ORDER:
                args.cmd = step
                if step=='render':
                    current = copy.deepcopy(log.value)
                    current['approvals']['pre_render'] = dict(state.binding(current,'pre_render'),actor='r',source='s')
                    state.advance(current,'READY_RENDER')
                    log.commit('review','review',current)
                self.assertEqual(production.execute(rsi,args,spec),0)
            count = len(log.events)
            production.execute(rsi,args,spec)
            self.assertEqual(len(log.events),count)
            current = copy.deepcopy(log.value)
            (production.checkpoint(current,'qc',spec)/'qc-report.md').unlink()
            self.assertEqual(muse.recover(current,spec),'qc')
            self.assertIn('render',current['steps'])
            (production.checkpoint(current,'tts',spec)/'audio/seg01.mp3').write_bytes(b'drift')
            self.assertEqual(muse.recover(current,spec),'tts')
            self.assertFalse(current['steps'])

    def test_video_evidence(self):
        from scripts.acceptance import evidence
        repo = dict(url='https://example.test/repo',chapter_dir='ch01')
        text = repo['url']+' ch01'
        for name in ('description.txt','pinned_comment.txt','e-同步讲义.md','e.mp4','video_footer.png','end_card.png'):
            (self.root/name).write_text(text)
        row = dict(artifact_hash=manifest(self.root,['e.mp4'])['e.mp4'][1],
                   start_ms=0,end_ms=100,observed_text=text,readable=True)
        video = dict(video_footer=row,end_card=row)
        rows = evidence(self.root,'e',repo,'ch01',video,100)
        self.assertEqual(len({r['slot'] for r in rows}),5)
        with self.assertRaises(ValueError):
            evidence(self.root,'e',repo,'ch01',video,99)
        (self.root/'pinned_comment.txt').write_text('wrong')
        with self.assertRaises(ValueError):
            evidence(self.root,'e',repo,'ch01',video,100)

    def test_mixed_review(self):
        from scripts.acceptance import reviews
        records = {}
        for i,role in enumerate(('beginner-critic','tech-critic','final-acceptor')):
            req = dict(self.request(i),role=role)
            result = dict(req, decision='pass', independent=True, exit_code=0,tokens=10,runtime='Muse')
            records[role] = dict(request=req,result=result)
        st = {'frozen':{'candidate_hash':'c'}}
        self.assertEqual(len(reviews(st,records,True)),3)
        records['tech-critic']['result']['material_hash']='wrong'
        with self.assertRaises(ValueError):
            reviews(st,records,True)
