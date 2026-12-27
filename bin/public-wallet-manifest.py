#!/usr/bin/env python3
"""Decode only a public v306 wallet manifest, never print rejected input."""
import base64, json, re, sys

def parse(raw, stream, destination):
    if not 1 <= len(raw) <= 4096 or not re.fullmatch(r'[A-Za-z0-9_-]+={0,2}', raw):
        raise ValueError()
    b = json.loads(base64.b64decode(raw, altchars=b'-_', validate=True))
    if not isinstance(b, dict) or set(b) != set('session planHash planDigest destination version threshold height zAddress stream commitments'.split()):
        raise ValueError()
    if stream not in ('BP','ZF','MG') or b['stream'] != stream or b['destination'] != destination or not re.fullmatch(r't3[A-Za-z0-9]+', destination):
        raise ValueError()
    if type(b['version']) is not int or b['version'] != 306 or type(b['threshold']) is not int or b['threshold'] != 3:
        raise ValueError()
    if type(b['height']) is not int or not 0 <= b['height'] <= 2**53-1:
        raise ValueError()
    if not re.fullmatch(r'rescue-[0-9]+-[a-f0-9]{8}', b['session']) or not re.fullmatch(r'z[A-Za-z0-9]{20,200}', b['zAddress']):
        raise ValueError()
    if not isinstance(b['commitments'],dict) or set(b['commitments']) != {'k1','k2','k3'}:
        raise ValueError()
    if not all(re.fullmatch(r'[a-f0-9]{64}', v) for v in [b['planHash'], b['planDigest'], *b['commitments'].values()]):
        raise ValueError()
    return b

if __name__ == '__main__':
    try:
        print(json.dumps(parse(sys.stdin.read(4097).strip(), sys.argv[1], sys.argv[2]), separators=(',',':')))
    except Exception:
        sys.exit(1)
