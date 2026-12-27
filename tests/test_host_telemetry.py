import os
from pathlib import Path
import subprocess
import tempfile
import unittest

SCRIPT=Path(__file__).resolve().parents[1]/"bin/rescue-host-telemetry.sh"

class TestHostTelemetry(unittest.TestCase):
    def test_large_counters_and_disk_fallback(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)
            initial="cpu  9876543210 0 2345678901 12345678901 0 0 0 0 0 0\n"
            final="cpu  9876543260 0 2345678926 12345678926 0 0 0 0 0 0\n"
            (p/"stat").write_text(initial)
            (p/"stat.next").write_text(final)
            (p/"uptime").write_text("987650.01 0\n")
            (p/"uptime.next").write_text("987651.01 0\n")
            def disks(r,w,busy):
                return f"8 0 sda 1 0 {r} 0 1 0 {w} 0 0 {busy} 0\n"
            (p/"diskstats").write_text(disks(12345678901,23456789012,3456789012))
            (p/"diskstats.next").write_text(disks(12345680949,23456793108,3456789512))
            # One physical whole device, one virtual device (must not double count).
            for name,location,dev in [("sda","devices/pci/block/sda","8:0"),("dm-0","devices/virtual/block/dm-0","253:0")]:
                dest=p/location
                dest.mkdir(parents=True)
                (dest/"dev").write_text(dev+"\n")
                (p/"block").mkdir(exist_ok=True)
                (p/"block"/name).symlink_to(dest)
            commands=p/"cmd";commands.mkdir()
            def command(name,body):
                f=commands/name;f.write_text("#!/bin/bash\n"+body+"\n");f.chmod(0o755)
            command("sleep",f'for f in stat uptime diskstats; do cp "{p}/$f.next" "{p}/$f"; done')
            command("findmnt",'case "$*" in *MAJ:MIN*) echo 0:99;; *SOURCE*) echo virtualfs;; esac')
            command("docker",'exit 1')
            command("ip",'exit 1')
            script=SCRIPT.read_text()
            for a,b in [("/proc/stat",str(p/"stat")),("/proc/uptime",str(p/"uptime")),("/proc/diskstats",str(p/"diskstats")),
                        ("/sys/block",str(p/"block")),("/sys/devices/",str(p/"devices")+"/")]:
                script=script.replace(a,b)
            env={**os.environ,"PATH":str(commands)+":"+os.environ["PATH"]}
            result=subprocess.run(["bash","-s","--",tmp],input=script,text=True,capture_output=True,env=env,check=True)
            self.assertIn("CPU 75.0",result.stdout)
            self.assertIn("IO 1048576 2097152 50.0",result.stdout)
            self.assertIn("IO_SCOPE host-disks",result.stdout)
            self.assertIn("CONTAINER unavailable",result.stdout)
if __name__=="__main__":unittest.main()
