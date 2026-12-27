#!/usr/bin/env python3
"""Copy a binary stream unchanged, reporting only byte counters on stderr."""
import os
import sys
import time

def main(total, offset=None):
    start = last = time.monotonic()
    count = 0
    def report():
        elapsed = max(time.monotonic()-start, .001)
        if offset is None:
            msg = f"BTCZ_TRANSFER bytes={count} total={total} elapsed_ms={int(elapsed*1000)}"
        else:
            msg = f"BTCZ_BOOTSTRAP_TRANSFER bytes={offset+count} total={total} sent={count} elapsed_ms={int(elapsed*1000)}"
        print(msg, file=sys.stderr, flush=True)
    report()
    while True:
        chunk = os.read(0, 1024*1024)
        if not chunk:
            break
        view = memoryview(chunk)
        while view:
            n = os.write(1, view)
            count += n
            view = view[n:]
        if time.monotonic()-last >= 1:
            report()
            last = time.monotonic()
    report()
    return 0

if __name__ == "__main__":
    try:
        sys.exit(main(int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv)>2 else None))
    except (OSError, ValueError):
        sys.exit(1)
