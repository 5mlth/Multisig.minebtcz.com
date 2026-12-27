import json, os, pathlib, subprocess, tarfile, tempfile, unittest
from test_rescue_dashboard import mod
ROOT=pathlib.Path(__file__).resolve().parents[1]
SCRIPT=ROOT/'bin/rescue-host-layout.sh'
SID='rescue-123-abcdef12'

class Layout(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name)
        self.base=self.root/'host';self.current=self.base/'current';self.current.mkdir(parents=True)
        self.bin=self.root/'bin';self.bin.mkdir()
        path=self.bin/'docker';path.write_text('#!/bin/sh\ncase "$1" in ps) printf "%s\\n" "$MOCK_CONTAINERS";; volume) printf "%s\\n" "$MOCK_VOLUMES";; *) exit 99;; esac\n');path.chmod(0o700)
        jq=self.bin/'jq';jq.write_text('#!/usr/bin/env python3\nimport sys,json\nprint(json.load(open(sys.argv[3]))[sys.argv[2][1:]])\n');jq.chmod(0o700)
    def run_layout(self,action,*args,containers=''):
        return subprocess.run(['bash',str(SCRIPT),action,str(self.base),*args],env={**os.environ,'PATH':str(self.bin)+':'+os.environ['PATH'],'MOCK_CONTAINERS':containers},capture_output=True,text=True)
    def test_protect_existing_state(self):
        r=self.run_layout('check',containers='btcz-dedicated-rescue-session')
        self.assertEqual(r.returncode,93);self.assertIn('HOST_LAYOUT_CONTAINER_PRESENT',r.stderr)
        session=self.current/'session';session.mkdir();plan=session/'plan.json';plan.write_text('keep')
        self.assertIn('HOST_LAYOUT_PLAN_PRESENT',self.run_layout('prepare').stderr)
        self.assertEqual(plan.read_text(),'keep')
        plan.unlink(); wallet=session/'wallet.dat';wallet.write_text('synthetic')
        self.assertIn('HOST_LAYOUT_CONTENT_PRESENT',self.run_layout('prepare').stderr)
        self.assertEqual(wallet.read_text(),'synthetic')
        wallet.unlink();(session/'dangling').symlink_to('missing');self.assertEqual(self.run_layout('prepare').returncode,93)
    def test_empty_scaffold_and_atomic_deployment(self):
        (self.current/'session'/'logs').mkdir(parents=True)
        self.assertEqual(self.run_layout('check').returncode,0)
        self.assertTrue((self.current/'session').exists())
        self.assertEqual(self.run_layout('prepare').returncode,0)
        self.assertEqual(list(self.current.iterdir()),[])
        incoming=self.base/'incoming'
        (incoming/'bad.tar').write_text('invalid')
        self.assertNotEqual(self.run_layout('deploy','bad.tar',SID).returncode,0)
        self.assertEqual(list(self.current.iterdir()),[])
        package=self.root/'package';(package/'session').mkdir(parents=True)
        for f in ('start-host.sh','stop-host.sh','status-host.sh','cleanup-host.sh'):(package/f).write_text('#!/bin/sh\nexit 0\n')
        (package/'session'/'plan.json').write_text(json.dumps({'sessionId':SID,'planHash':'a'*64,'zwalletMode':'reuse'}))
        (package/'session'/'plan.hash').write_text('a'*64+'\n')
        with tarfile.open(incoming/'good.tar','w') as tar:tar.add(package,arcname='package')
        self.assertNotEqual(self.run_layout('deploy','good.tar','rescue-999-abcdef12').returncode,0)
        self.assertEqual(list(self.current.iterdir()),[])
        r=self.run_layout('deploy','good.tar',SID)
        self.assertEqual(r.returncode,0,r.stderr)
        self.assertEqual(json.loads((self.current/'session'/'plan.json').read_text())['sessionId'],SID)
        self.assertEqual(self.run_layout('deploy','good.tar',SID).returncode,93)
    def test_preflight_order_and_dashboard_error(self):
        s=(ROOT/'bin/keyholder-authorize-start.sh').read_text()
        self.assertLess(s.index('host-preflight fresh || return'),s.index('prepare_rescue_for_stream "$sid" "$mode" "$purpose"'))
        d=mod.Dashboard(7,'Preparing remote layout','BP',0)
        d.feed('HOST_LAYOUT_PLAN_PRESENT')
        self.assertEqual(d.status,'Existing rescue plan')
        self.assertEqual(d.metrics['layout_error'],'Existing rescue plan')
