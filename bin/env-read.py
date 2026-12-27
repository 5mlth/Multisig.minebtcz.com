#!/usr/bin/env python3
import sys, json, re
from pathlib import Path

def parse_env(path):
    data = {}
    p = Path(path)
    if not p.exists():
        return data
    for raw in p.read_text(errors='replace').splitlines():
        line = raw.strip()
        if not line or line.startswith('#') or '=' not in line:
            continue
        k, v = line.split('=', 1)
        k = k.strip()
        if not re.match(r'^[A-Za-z_][A-Za-z0-9_]*$', k):
            continue
        v = v.strip()
        if (len(v) >= 2) and ((v[0] == v[-1] == '"') or (v[0] == v[-1] == "'")):
            v = v[1:-1]
        data[k] = v
    return data

if __name__ == '__main__':
    data = parse_env(sys.argv[1] if len(sys.argv) > 1 else '.env')
    if len(sys.argv) > 2:
        print(data.get(sys.argv[2], ''))
    else:
        print(json.dumps(data, indent=2, sort_keys=True))
