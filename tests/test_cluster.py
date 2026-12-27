import importlib.util
import os
import re
import time
import unittest
from pathlib import Path
from unittest.mock import patch
PATH=Path(__file__).resolve().parents[1]/"bin/rescue-dashboard.py"
spec=importlib.util.spec_from_file_location("dashboard",PATH)
mod=importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

SAMPLE="""CPU 20.1
RAM 2048000 8192000
LOAD 0.22 1.22 1.24
DISK 21474836480 107374182400
IO 1048576 2097152 27.8
IO_SCOPE host-disks
ETH eno1 1048576 2097152 1000
WG wg0 2097152 1048576 0
CONTAINER running
DOCKER 125.0 30.0
PROC 42 100.0 1048576 bitcoinzd
PROC 43 0.1 1200 PRIVATE_SECRET
KEYS received connected authorized waiting_keys 2026-12-21T22:08:00Z
BAD PRIVATE_SECRET
"""
class TestCluster(unittest.TestCase):
    def test_sanitize_and_layout(self):
        with patch.dict(os.environ,{"BTCZ_DASHBOARD_TELEMETRY":"1"}):
            d=mod.Dashboard(8,"Rescue","BP",0)
        now=time.monotonic()
        for i in range(4): d.record_host_sample(mod.parse_telemetry(SAMPLE),now-18+6*i)
        d.handle_keys(b"M")
        self.assertTrue(d.cluster)
        for w,h in [(55,21),(80,24),(100,24),(132,33)]:
            frame=re.sub(r"\x1b\[[0-9;]*m","",d.frame(w,h))
            self.assertLessEqual(len(frame.splitlines()),h)
            self.assertTrue(all(len(x)<=w-1 for x in frame.splitlines()))
            self.assertIn("CLUSTER",frame)
            self.assertNotIn("PRIVATE_SECRET",frame)
        frame=re.sub(r"\x1b\[[0-9;]*m","",d.frame(132,40))
        for term in ("bitcoinzd","K1: RECEIVED","K2: CONNECTED","K3: AUTHORIZED","waiting_keys","27.8%","125.0%","host disks / peak busy","NETWORK","RX"):
            self.assertIn(term,frame)
        d.host_sample_at-=30
        self.assertIn("stale",d.frame(132,40))
    def test_missing_and_invalid(self):
        self.assertEqual(mod.parse_telemetry("KEYS received connected authorized PRIVATE_SECRET x"),{})
        data=mod.parse_telemetry("CONTAINER absent\nCPU nan\nPROC 2 4.0 100 SECRET")
        self.assertNotIn("CPU",data)
        self.assertEqual(data["CONTAINER"],"absent")
        self.assertEqual(data["processes"][0][-1],"other")
        self.assertNotIn("KEYS",data)
    def test_absent_and_unknown(self):
        with patch.dict(os.environ,{"BTCZ_DASHBOARD_TELEMETRY":"1"}):
            d=mod.Dashboard(6,"Build","BP",0)
        d.record_host_sample(mod.parse_telemetry("CONTAINER absent\nRAM 100 200"),time.monotonic())
        d.handle_keys(b"M")
        frame=re.sub(r"\x1b\[[0-9;]*m","",d.frame(132,33))
        self.assertIn("NOT DEPLOYED",frame)
        self.assertIn("CPU",frame)
        self.assertIn("N/A",frame)
        self.assertIn("Waiting for deployment",frame)
    def test_disabled_without_host(self):
        d=mod.Dashboard(6,"Build","BP",0)
        self.assertFalse(mod.HostSampler(d).enabled)
if __name__=="__main__":unittest.main()
