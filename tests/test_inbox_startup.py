"""Regression tests for v287; no real daemon, wallet, or key is used."""
import os
from pathlib import Path
import re
import subprocess
import tempfile
import unittest

BIN = Path(__file__).resolve().parents[1] / "rescue-image/bin"


class InboxStartup(unittest.TestCase):
    def test_single_purge_before_ssh(self):
        entry = (BIN / "entrypoint.sh").read_text()
        scripts = list(BIN.glob("*.sh"))
        callers = []
        for script in scripts:
            for line in script.read_text().splitlines():
                if not line.lstrip().startswith("#") and re.search(
                    r"/rescue/bin/purge-sensitive-session\.sh(?:\s|;|$)", line
                ):
                    callers.append(script.name)
        self.assertEqual(callers, ["entrypoint.sh"])
        self.assertLess(entry.index("/rescue/bin/purge-sensitive-session.sh"),
                        entry.index("/rescue/bin/init-ssh-users.sh"))
        self.assertLess(entry.index("/rescue/bin/init-ssh-users.sh"),
                        entry.index("/usr/sbin/sshd -D"))
        self.assertIn('exit 1', entry[entry.index("if ! /rescue/bin/purge-sensitive-session.sh"):
                                    entry.index("/rescue/bin/write-rpc-conf.sh")])
        init = (BIN / "init-ssh-users.sh").read_text()
        for k in ("k1", "k2", "k3"):
            self.assertIn("test -w '$SESSION_DIR/inbox/" + k + "'", init)

    def test_purge_then_late_daemon_ensure_preserves_inboxes(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            session, datadir, mock = (root / p for p in ("session", "datadir", "mockbin"))
            for part in (session, datadir, mock):
                part.mkdir()
            def put(p, data):
                p.parent.mkdir(parents=True, exist_ok=True)
                p.write_text(data)
                return p
            def executable(p, data):
                put(p, data).chmod(0o700)
            # All data and processes are simulated. No real pgrep/pkill/CLI.
            executable(mock / "pgrep", '#!/bin/sh\n[ "${TEST_DAEMON_RUNNING:-0}" = 1 ]\n')
            executable(mock / "pkill", '#!/bin/sh\nexit 99\n')
            executable(mock / "bitcoinzd", '#!/bin/sh\nexit 99\n')
            executable(mock / "bitcoinz-cli", '#!/bin/sh\ncase "$1" in getblockcount) echo 100;; getconnectioncount) echo 1;; *) exit 99;; esac\n')
            put(session / "inbox/k1/stale-test-file", "old fixture")
            put(session / "inbox/.hidden-test-file", "old fixture")
            put(datadir / "wallet.dat", "old fixture")
            put(session / "plan.json", '{"fixture":true}')
            env = {**os.environ, "SESSION_DIR": str(session),
                   "BTCZ_DATADIR": str(datadir), "BTCZ_CLI": str(mock / "bitcoinz-cli"),
                   "PATH": str(mock) + ":" + os.environ["PATH"],
                   "TEST_DAEMON_RUNNING": "0", "BTCZ_BOOTSTRAP_REQUIRED": "1"}
            subprocess.run(["bash", str(BIN / "purge-sensitive-session.sh")], env=env,
                           check=True, timeout=5)
            self.assertEqual(list((session / "inbox").iterdir()), [])
            self.assertFalse((datadir / "wallet.dat").exists())
            self.assertTrue((session / "plan.json").exists())
            # Fixtures represent the state after SSH initialization and key receipt.
            for k in ("k1", "k2", "k3"):
                slot = session / "inbox" / k
                slot.mkdir(mode=0o700)
                put(slot / "receipt.json", "fixture")
            put(datadir / "wallet.dat", "new fixture")
            put(session / ".bootstrap-extracted", "100")
            put(datadir / "bootstrap-height.txt", "100")
            (datadir / "blocks").mkdir()
            (datadir / "chainstate").mkdir()
            # Redirect the hardcoded binary paths in a temporary test copy only.
            ensure = put(root / "ensure-test.sh",
                         (BIN / "ensure-bitcoinzd.sh").read_text()
                         .replace("/btcz-bin", str(mock))
                         .replace("/root/.bitcoinz", str(datadir)))
            env["TEST_DAEMON_RUNNING"] = "1"
            for _ in range(2):
                subprocess.run(["bash", str(ensure)], env=env, check=True, timeout=5)
                for k in ("k1", "k2", "k3"):
                    self.assertEqual((session / "inbox" / k / "receipt.json").read_text(), "fixture")
                self.assertEqual((datadir / "wallet.dat").read_text(), "new fixture")


if __name__ == "__main__":
    unittest.main()
