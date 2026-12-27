import pathlib
import time
import sys

def healthy(path="/tmp/discord-ready", now=None):
    try:
        stamped = pathlib.Path(path).stat().st_mtime
        age = (time.time() if now is None else now) - stamped
        return 0 <= age < 45
    except OSError:
        return False

if __name__ == "__main__":
    sys.exit(0 if healthy() else 1)
