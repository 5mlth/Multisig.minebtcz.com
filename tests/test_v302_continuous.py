import fcntl
import os
import pty
import re
import select
import signal
import struct
import tempfile
import termios
import time
import unittest
from pathlib import Path

from test_rescue_dashboard import mod, ROOT

class ContinuousWizard(unittest.TestCase):
    def test_setup_pagination_preserves_parameters(self):
        d=mod.Dashboard(5,"Configuration","BP",0)
        d.setup_prompt="Confirm transaction? [y/N]"
        fields=["Mode: coinbase_production",
                "Source T3: t3SOURCE", "Destination: t3DEST",
                "Selection: first", "Amount: all minus fee",
                "Expiry: 5000", "Fee: 1 sat/byte",
                "Private WebUI: https://example.invalid/"+"a"*64]
        d.setup_rows=fields
        frames=[]
        for page in range(20):
            d.setup_page=page
            frame=re.sub(r"\x1b\[[0-9;]*m","",d.frame(55,21))
            frames.append(frame)
            self.assertLessEqual(len(frame.splitlines()),20)
            self.assertTrue(all(len(x)==54 for x in frame.splitlines()))
            self.assertIn("BTCZ MULTISIG RESCUE",frame)
            if page==d.setup_pages-1: break
        self.assertGreater(len(frames),1)
        text="\n".join(frames)
        for field in fields[:-1]: self.assertIn(field,text)
        self.assertIn("Confirm transaction? [y/N]",frames[-1])
        self.assertNotIn("Confirm transaction? [y/N]",frames[0])

    def test_single_alternate_screen_with_real_prompts_and_monitor(self):
        source=(ROOT/"bin/keyholder-authorize-start.sh").read_text()
        helpers=source[source.index("wizard_note() {"):source.index("wait_for_custom_quorum_keys() {")]
        wrapper=source[source.index("dashboard_run() {"):source.index("prepare_rescue_for_stream() {")]
        with tempfile.TemporaryDirectory() as td:
            script=helpers+wrapper+r'''
PROJECT_DIR="$1"
dashboard_state_dir="$2"
wizard_started=$SECONDS
sid=BP
host_id=HOLDER1
export BTCZ_DASHBOARD_CONTINUOUS=1
printf '\033[?1049h' >&2
trap 'printf "\033[?25h\033[?1049l" >&2' EXIT
wizard_prompt 1 stream "Choose stream:" "1) BitcoinZ Project" || exit 1
[[ "$stream" == 1 ]] || exit 2
wizard_prompt 3 user "SSH user:" "Host: HOLDER1" "Private link: TEST_PRIVATE_TOKEN" || exit 3
[[ "$user" == btcz-rescue ]] || exit 4
dashboard_run 4 "Checking authenticated SSH" bash -c 'echo "SSH: OK"; sleep .6' || exit 5
wizard_prompt 5 fee "Fee rate sat/byte [1]:" "Expiry blocks: 5000" || exit 6
[[ "$fee" == 1 ]] || exit 7
dashboard_run 8 "Starting Docker and signing relay" bash -c 'echo "Public signing relay: keyholder@multisig.example.invalid -p 24489"; sleep .5' || exit 8
BTCZ_DASHBOARD_STATE="$dashboard_state_dir/state.json" python3 "$PROJECT_DIR/bin/rescue-dashboard.py" --monitor BP 10
'''
            pid,master=pty.fork()
            if pid==0:
                fcntl.ioctl(2,termios.TIOCSWINSZ,struct.pack("HHHH",32,120,0,0))
                os.environ["TERM"]="xterm"
                os.execvp("bash",["bash","-c",script,"_",str(ROOT),td])
            data=b""
            def wait_for(needle):
                nonlocal data
                deadline=time.monotonic()+8
                while needle not in data and time.monotonic()<deadline:
                    if select.select([master],[],[],.1)[0]:
                        try: data+=os.read(master,65536)
                        except OSError: break
                self.assertTrue(needle in data, f"Missing {needle!r}")
            try:
                for marker, response in [(b"Choose stream:",b"1\n"),(b"SSH user:",b"btcz-rescue\n"),(b"Fee rate sat/byte",b"1\n"),(b"KEYHOLDER SSH PORT: 24489",b"q")]:
                    wait_for(marker)
                    self.assertNotIn(b"\x1b[?1049l",data)
                    os.write(master,response)
                wait_for(b"\x1b[?1049l")
                _,status=os.waitpid(pid,0)
                pid=None
                self.assertEqual(status,0)
                self.assertEqual(data.count(b"\x1b[?1049h"),1)
                self.assertEqual(data.count(b"\x1b[?1049l"),1)
                self.assertNotIn("TEST_PRIVATE_TOKEN",(Path(td)/"state.json").read_text())
            finally:
                os.close(master)
                if pid is not None:
                    try: os.kill(pid,signal.SIGKILL); os.waitpid(pid,0)
                    except ProcessLookupError: pass

if __name__=="__main__": unittest.main()
