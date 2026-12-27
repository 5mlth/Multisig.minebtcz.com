import importlib.util
import io
import json
import os
import pty
import re
import struct
import subprocess
import sys
import tempfile
import termios
import fcntl
import time
import unittest
from unittest.mock import patch
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "bin/rescue-dashboard.py"
spec = importlib.util.spec_from_file_location("dashboard", SCRIPT)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

class TestDashboard(unittest.TestCase):
    def test_events_and_layout(self):
        d = mod.Dashboard(6, "Build", "BP", 0)
        d.feed("PARAMS_TRANSFER_SIZE_BYTES=777876868")
        d.feed("82MiB 00:00:50 [1.68MiB/s] [==>] 11% ETA 0:06:32")
        self.assertIn("11.0%", d.progress)
        self.assertIn("1.68MiB/s", d.detail)
        d.feed("secret TESTSECRET ssh-ed25519")
        frame = d.frame(100, 24)
        self.assertNotIn("TESTSECRET", frame)
        self.assertIn(">6", frame)
        self.assertIn("[ACTIVE]", frame)
        self.assertIn("11.0%", frame)
        clean = re.sub(r"\x1b\[[0-9;]*m", "", d.frame(55,19))
        self.assertTrue(all(len(line) <= 54 for line in clean.splitlines()))
        d.feed("PARAMS_SYNC_OK")
        self.assertEqual(d.progress, "")
        d.feed("WAIT_TEMPLATE_FULL_SYNC blocks=123 headers=456 remaining=333 connections=8")
        self.assertIn("blocks: 123", d.progress)
        d.feed("ERROR: arbitrary TESTSECRET Permission denied")
        self.assertEqual(d.status,"Permission denied")

    def test_heartbeat_header(self):
        d = mod.Dashboard(6, "Build", "BP", 0)
        d.start = 100.0
        d.record_host_sample(mod.parse_telemetry("CONTAINER running\nNODE running"),100.0)
        for elapsed, heart in [(0.1,"♥"), (0.6,"♡"), (1.1,"♥")]:
            with patch.object(mod.time, "monotonic", return_value=100+elapsed), \
                 patch.object(mod.sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="utf-8")):
                for width in (55, 80, 100, 150):
                    header = d.frame(width,24).splitlines()[1]
                    self.assertIn("\x1b[91m"+heart+"\x1b[0m │", header)
                    clean = re.sub(r"\x1b\[[0-9;]*m", "", header)
                    self.assertEqual(len(clean), min(width-1,132))
                    self.assertIn("[ LIVE ]", clean)
        with patch.object(mod.time, "monotonic", return_value=100.1), \
             patch.object(mod.sys, "stderr", io.TextIOWrapper(io.BytesIO(), encoding="ascii")):
            header = d.frame(55,24).splitlines()[1]
            self.assertTrue(header.isascii())
            self.assertIn("\x1b[91m<3\x1b[0m |", header)

    def test_real_transfers_and_eta(self):
        d=mod.Dashboard(6,"Preparing blockchain and parameters","BP",60)
        d.feed("BTCZ_COPY_START kind=bootstrap total=100000000")
        d.feed("btcz-chain-bootstrap.tar  10%  10MB  1.0MB/s  01:30 ETA")
        self.assertEqual(d.transfer_pct,10)
        self.assertEqual(d.transfer_eta,90)
        old=d.remaining()
        d.feed("btcz-chain-bootstrap.tar  80%  80MB  1.0MB/s  00:20 ETA")
        self.assertLess(d.remaining(),old)
        self.assertLess(d.overall()[0],100)
        d.feed("BTCZ_COPY_COMPLETE kind=bootstrap")
        self.assertEqual(d.status,"Snapshot uploaded; extracting")
        self.assertIsNone(d.transfer_pct)
        d.feed("HTTPS_TEMPLATE_BOOTSTRAP_DOWNLOAD_START")
        d.feed("Length: 10000000")
        d.feed("25.5%")
        self.assertEqual(d.transfer_pct,25.5)
        d.feed("PARAMS_TRANSFER_SIZE_BYTES=10000")
        d.feed("BTCZ_TRANSFER bytes=5000 total=10000 elapsed_ms=10000")
        self.assertEqual(d.transfer_pct,50)
        self.assertEqual(d.transfer_eta,10)
        d.feed("BTCZ_HOST_STREAM_SIZE_BYTES=1000000")
        d.feed("500000 bytes (500 kB) copied, 2 s, 250 kB/s")
        self.assertEqual(d.transfer_pct,50)
        self.assertEqual(d.transfer_eta,2)
        d.expanded=2
        self.assertIn("Mode",d.details()[0])
        d.expanded=7
        self.assertIn("Waiting",d.details()[1])

    def test_bootstrap_resumed_progress(self):
        d=mod.Dashboard(6,"Build","BP",0)
        d.feed("BTCZ_COPY_START kind=bootstrap total=100000000")
        d.feed("BTCZ_BOOTSTRAP_RESUME bytes=60000000 total=100000000")
        self.assertEqual(d.transfer_pct,60)
        d.feed("BTCZ_BOOTSTRAP_TRANSFER bytes=70000000 total=100000000 sent=10000000 elapsed_ms=10000")
        self.assertEqual(d.transfer_pct,70)
        self.assertEqual(d.transfer_eta,30)
        d.feed("BTCZ_BOOTSTRAP_RETRY attempt=1 max=12 delay=5")
        self.assertIn("Retry 1/12",d.progress)
        d.feed("BTCZ_BOOTSTRAP_RESUME bytes=69000000 total=100000000")
        self.assertEqual(d.transfer_pct,69)
        d.feed("BOOTSTRAP_VERIFY_START")
        self.assertIn("SHA256",d.status)

    def test_console_adapts_and_keeps_real_metrics(self):
        d=mod.Dashboard(6,"Preparing blockchain and parameters","BP",125)
        d.feed("BOOTSTRAP_IDENTITY_START")
        d.feed("BTCZ_BOOTSTRAP_RESUME bytes=60000000 total=100000000")
        d.feed("BTCZ_BOOTSTRAP_TRANSFER bytes=70000000 total=100000000 sent=10000000 elapsed_ms=10000")
        for encoding in ("utf-8","ascii"):
            with patch.object(mod.sys,"stderr",io.TextIOWrapper(io.BytesIO(),encoding=encoding)):
                for w,h in ((55,21),(80,24),(100,24),(132,33),(180,40)):
                    frame=d.frame(w,h)
                    clean=re.sub(r"\x1b\[[0-9;]*m","",frame)
                    self.assertLessEqual(len(clean.splitlines()),h-1)
                    self.assertTrue(all(len(x)==min(w-1,132) for x in clean.splitlines()))
                    self.assertIn("70.0%",clean)
                    self.assertIn("Rate",clean)
                    self.assertIn("ETA",clean)
                    self.assertIn("DETAILS 6",clean)
                    self.assertIn("[ACTIVE]",clean)
                    if encoding=="ascii": self.assertTrue(clean.isascii())
        self.assertEqual(len(d.rate_samples),1)
        now=int(d.transfer_at)
        self.assertEqual(d.velocity_graph(now+61,60,False)," "*60)
        d.feed("BOOTSTRAP_VERIFY_START")
        self.assertEqual(d.checksum,"Verifying")
        d.feed("BOOTSTRAP_UPLOAD_COMPLETE bytes=100000000")
        self.assertEqual(d.checksum,"Verified")
        self.assertFalse(d.rate_samples)

    def test_arrow_navigation_fragmented(self):
        d=mod.Dashboard(6,"Build","BP",0)
        d.handle_keys(b"\x1b[")
        self.assertEqual(d.focus,6)
        d.handle_keys(b"A")
        self.assertEqual(d.focus,5)
        self.assertEqual(d.expanded,6)
        d.handle_keys(b"\r")
        self.assertEqual(d.expanded,5)
        d.handle_keys(b"\x1b[C")
        self.assertEqual(d.page,1)
        d.handle_keys(b"\x1b[D")
        self.assertEqual(d.page,0)
        d.handle_keys(b"\r")
        self.assertIsNone(d.expanded)
        d.handle_keys(b"1")
        self.assertEqual(d.expanded,1)
        d.handle_keys(b"\x1b[15~")
        self.assertEqual(d.expanded,1)

    def test_reconnect_freezes_estimate_and_keeps_reason(self):
        d=mod.Dashboard(6,"Preparing blockchain and parameters","BP",125)
        d.feed("BOOTSTRAP_IDENTITY_START")
        d.feed("BTCZ_COPY_START kind=bootstrap total=100000000")
        d.feed("BOOTSTRAP_LOCK_BUSY")
        d.feed("BOOTSTRAP_PROBE_FAILED")
        d.feed("BTCZ_BOOTSTRAP_RETRY attempt=1 max=12 delay=5")
        self.assertIn("Previous receiver still holds lock",d.detail)
        self.assertIn("ETA paused",d.frame(120,30))
        self.assertIn("unknown",d.frame(120,30))
        self.assertEqual(d.overall(d.start+900),d.overall(d.start+1500))
        d.feed("BTCZ_BOOTSTRAP_RESUME bytes=60000000 total=100000000")
        d.feed("BTCZ_BOOTSTRAP_TRANSFER bytes=70000000 total=100000000 sent=10000000 elapsed_ms=10000")
        self.assertFalse(d.estimate_paused())
        self.assertTrue(d.estimate_paused(d.transfer_at+10))
        self.assertEqual(d.overall(d.transfer_at+10),d.overall(d.transfer_at+60))
        d.feed("BOOTSTRAP_RECEIVER_TIMEOUT")
        d.feed("BTCZ_BOOTSTRAP_RETRY attempt=2 max=12 delay=5")
        pct=d.overall()
        self.assertEqual(d.overall(d.start+900),pct)
        self.assertIn("Last confirmed resume offset: 57.2 MiB",d.frame(120,30))
        d.feed("BTCZ_BOOTSTRAP_RESUME bytes=69000000 total=100000000")
        self.assertTrue(d.estimate_paused())
        d.feed("BTCZ_BOOTSTRAP_TRANSFER bytes=71000000 total=100000000 sent=2000000 elapsed_ms=1000")
        self.assertFalse(d.estimate_paused())

    def test_public_plan_fields_and_redaction(self):
        t3="t3"+"A"*33
        t1s=["t1"+c*33 for c in "BCD"]
        keys=["02"+c*64 for c in "abc"]
        redeem="52"+"".join("21"+k for k in keys)+"53ae"
        fixture={"rescueMode":"coinbase_production","t3Source":t3,"t3Return":t3,
            "required":2,"total":3,"pubkeys":keys,"redeemScript":redeem,
            "redeemDecoded":{"p2sh":t3,"addresses":t1s},
            "planHash":"f"*64,"sessionId":"rescue-123456-abcdef12",
            "feePolicy":{"feeRateSatByte":1,"returnAllMinusFee":True,"maxFeeBtcz":0.001},
            "transactionPolicy":{"returnLockedToSource":True,"destinationType":"t3"},
            "transactionPreview":{"estimatedFeeSats":1213,"expiryBlocks":500,"currentBlock":1234},
            "coinbasePlan":{"totalDetectedCoinbaseUtxos":43,"totalSelectedCoinbaseUtxos":1,
                "totalAmount":2500,"expectedBatchCount":1,
                "batches":[{"inputCount":1,"amount":2500,"estimatedBytes":1213,
                    "utxos":[{"txid":"d"*64,"vout":2,"amount":2500,"height":1781443,
                        "coinbase":True,"confirmations":42}]}]},
            "ssh":{"k1":{"authorized":True,"type":"ssh-ed25519","fingerprint":"e"*64,
                "pubkey":"SECRET_SHOULD_NOT_BE_SHOWN","masked":"SECRET_SHOULD_NOT_BE_SHOWN"}},
            "customSshQuorum":{"enabled":True,"token":"SECRET_SHOULD_NOT_BE_SHOWN"},
            "resetPin":"SECRET_SHOULD_NOT_BE_SHOWN","privkey":"SECRET_SHOULD_NOT_BE_SHOWN"}
        identity,policy,rows,overview=mod.public_plan_details(fixture)
        joined="\n".join(rows)
        for val in [t3,*t1s,*keys,redeem,"d"*64,"2500","1781443","1213","2-of-3"]:
            self.assertIn(val,joined)
        self.assertNotIn("SECRET_SHOULD_NOT_BE_SHOWN",joined)
        with tempfile.TemporaryDirectory() as tmp:
            plan=Path(tmp)/"plan.json"
            state=Path(tmp)/"state.json"
            plan.write_text(json.dumps({"ok":True,"plan":fixture}))
            out=subprocess.run([sys.executable,str(SCRIPT),"--summary",str(plan)],
                env={**os.environ,"BTCZ_DASHBOARD_STATE":str(state)},capture_output=True,text=True,check=True)
            saved=state.read_text()
            self.assertNotIn("SECRET_SHOULD_NOT_BE_SHOWN",saved+out.stdout)
            self.assertEqual(state.stat().st_mode&0o777,0o600)
            self.assertIn(t1s[2],saved)
            self.assertIn("UTXO 1",saved)

        self.assertIn("T1 #1",identity[1])
        # No invented T1 if decode does not supply it; reject malformed script.
        fixture["redeemDecoded"]["addresses"]=[]
        fixture["redeemScript"]=redeem+"00"
        self.assertIn("unavailable",mod.public_plan_details(fixture)[0][1])
        self.assertEqual(mod.verified_public_script(fixture),"-")
        # Transparent mode must not confuse all available funds with selected inputs.
        direct={"rescueMode":"t3_transparent_spendable","directSpendUtxos":[
            {"txid":"1"*64,"vout":0,"satoshis":123456789,"amount":1.23456789}],
            "feePolicy":{"utxoEstimate":{"inputCount":5,"amount":100,"selectedInputCount":1,"selectedAmount":1.23456789}}}
        self.assertIn("1.23456789",mod.public_plan_details(direct)[3][1])

    def test_plan_paging_and_metrics(self):
        d=mod.Dashboard(6,"Build","BP",40)
        d.state["5"]={"plan":[f"UTXO test {i}" for i in range(1000)]}
        d.expanded=5
        first=d.frame(100,24)
        self.assertIn("UTXO test 0",first)
        d.page=-1000000000
        last=d.frame(100,24)
        self.assertNotEqual(first,last)
        self.assertTrue(any("UTXO test 999" in x for x in d.detail_cache[(5,95)]))
        d.feed("BOOTSTRAP_CACHE_CHECK current=123 cached=100 delta=23 age_seconds=10 max_delta=4032 max_age=604800")
        self.assertIn("delta 23",d.metrics["cache_heights"])
        d.feed("HOST_DOCKER_BITCOINZD_OK height=123 expected_bootstrap_height=100 peers=8")
        self.assertIn("peers 8",d.metrics["daemon"])

    def test_binary_meter(self):
        data=os.urandom(50001)
        p=subprocess.run([sys.executable,str(ROOT/"bin/transfer-meter.py"),str(len(data))],input=data,capture_output=True)
        self.assertEqual(p.returncode,0)
        self.assertEqual(p.stdout,data)
        self.assertIn(b"bytes=50001 total=50001",p.stderr)

    def test_summary(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)/"p.json"
            p.write_text(json.dumps({"ok":True,"plan":{"coinbasePlan":{
                "totalDetectedCoinbaseUtxos":41,"totalSelectedCoinbaseUtxos":1,
                "totalAmount":2500,"expectedBatchCount":1},"secret":"TESTSECRET"}}))
            out = subprocess.check_output([sys.executable,str(SCRIPT),"--summary",str(p)],text=True)
            self.assertIn("2500",out)
            self.assertIn("41",out)
            self.assertNotIn("TESTSECRET",out)
            p.write_text('{"ok":false}')
            self.assertNotEqual(subprocess.run([sys.executable,str(SCRIPT),"--summary",str(p)],capture_output=True).returncode,0)

    def test_pty(self):
        master, slave = pty.openpty()
        fcntl.ioctl(slave, termios.TIOCSWINSZ, struct.pack("HHHH",24,100,0,0))
        proc = subprocess.Popen([sys.executable,str(SCRIPT),"6","Build","BP","0"],
            stdin=subprocess.PIPE, stdout=slave, stderr=slave, env={**os.environ,"TERM":"xterm"})
        os.close(slave)
        proc.stdin.write(b"PARAMS_TRANSFER_SIZE_BYTES=10000\n11% ETA 0:00:15\nTESTSECRET\n")
        proc.stdin.flush()
        time.sleep(1.2)
        proc.stdin.close()
        proc.wait(timeout=5)
        chunks=[]
        while True:
            try: chunks.append(os.read(master,65536))
            except OSError: break
        os.close(master)
        data=b"".join(chunks)
        self.assertIn(b"\x1b[?1049h",data)
        self.assertIn(b"\x1b[?1049l",data)
        self.assertIn(b"11.0%",data)
        if "UTF" in (sys.stderr.encoding or "").upper():
            self.assertNotIn("♥".encode(),data)
            self.assertIn("♡".encode(),data)
        self.assertNotIn(b"TESTSECRET",data)
        self.assertEqual(proc.returncode,0)

    def test_controlling_tty_keys(self):
        import select
        child, master = pty.fork()
        if child == 0:
            r,w=os.pipe()
            worker=os.fork()
            if worker==0:
                os.close(r)
                time.sleep(2.5)
                os.close(w)
                os._exit(0)
            os.close(w)
            os.dup2(r,0)
            os.close(r)
            fcntl.ioctl(2,termios.TIOCSWINSZ,struct.pack("HHHH",28,100,0,0))
            os.environ["TERM"]="xterm"
            os.execv(sys.executable,[sys.executable,str(SCRIPT),"6","Build","BP","0"])
        chunks=[]
        try:
            deadline=time.monotonic()+1.5
            while b"DETAILS 6" not in b"".join(chunks) and time.monotonic()<deadline:
                if select.select([master],[],[],.1)[0]: chunks.append(os.read(master,65536))
            os.write(master,b"2")
            end=time.monotonic()+5
            while time.monotonic()<end:
                if select.select([master],[],[],.2)[0]:
                    try: chunks.append(os.read(master,65536))
                    except OSError: break
            _,status=os.waitpid(child,0)
            data=b"".join(chunks)
            self.assertIn(b"DETAILS 2",data)
            self.assertIn(b"02: Mode",data)
            self.assertIn(b"\x1b[?1049l",data)
            self.assertEqual(status,0)
        finally:
            os.close(master)

    def test_wrapper_exit(self):
        source=(ROOT/"bin/keyholder-authorize-start.sh").read_text()
        func=source[source.index("dashboard_run() {"):source.index("prepare_rescue_for_stream() {")]
        script=func+'\nPROJECT_DIR="$1"; sid=BP; wizard_started=$SECONDS\nif dashboard_run 6 Build bash -c "echo TESTSECRET; exit 86"; then exit 0; else exit $?; fi'
        p=subprocess.run(["bash","-c",script,"_",str(ROOT)],capture_output=True,text=True)
        self.assertEqual(p.returncode,86)
        self.assertNotIn("TESTSECRET",p.stdout+p.stderr)

if __name__ == "__main__":
    unittest.main()
