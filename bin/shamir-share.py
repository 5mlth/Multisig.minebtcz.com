#!/usr/bin/env python3
"""BTCZ v288 T1 backup envelope; Shamir arithmetic is performed by Debian ssss."""
import getpass
import hashlib
import hmac
import itertools
import os
import re
import resource
import secrets
import subprocess
import sys
import warnings

PREFIX = "BTCZSSS1-T1"
BASE58 = re.compile(rb"[1-9A-HJ-NP-Za-km-z]{20,100}")
SHARE = re.compile(r"BTCZSSS1-T1\.([0-9a-f]{32})\.([123])\.([0-9A-Fa-f]{72,232})")
TAG = b"BTCZSSS1-T1\x00"


def run_tool(name, args, data):
    # The ssss CLI writes split results to stdout and combine results to stderr.
    # Never forward diagnostics; they could contain secret material.
    result = subprocess.run(
        ["/usr/bin/" + name, *args], input=data,
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        timeout=15, check=True,
        env={"PATH": "/usr/bin:/bin", "LC_ALL": "C"},
    )
    return result


def split(secret):
    if not BASE58.fullmatch(secret):
        raise ValueError("invalid text format")
    group = secrets.token_hex(16)
    payload = secret + hashlib.sha256(TAG + bytes.fromhex(group) + secret).digest()[:16]
    result = run_tool("ssss-split", ["-t", "2", "-n", "3", "-x", "-Q",
                      "-s", str(len(payload) * 8)], payload.hex().encode() + b"\n")
    lines = result.stdout.decode("ascii").splitlines()
    shares = {}
    for line in lines:
        m = re.fullmatch(r"([123])-([0-9A-Fa-f]+)", line)
        if not m or len(m[2]) != 2 * len(payload) or m[1] in shares:
            raise ValueError("invalid generator response")
        shares[m[1]] = f"{PREFIX}.{group}.{m[1]}.{m[2].upper()}"
    if set(shares) != {"1", "2", "3"}:
        raise ValueError("incomplete generator response")
    return [shares[str(i)] for i in range(1, 4)]


def combine(first, second):
    a, b = SHARE.fullmatch(first), SHARE.fullmatch(second)
    if not a or not b or a[1] != b[1] or a[2] == b[2] or len(a[3]) != len(b[3]):
        raise ValueError("incompatible fragments")
    if len(a[3]) % 2:
        raise ValueError("invalid fragment length")
    data = f"{a[2]}-{a[3]}\n{b[2]}-{b[3]}\n".encode("ascii")
    result = run_tool("ssss-combine", ["-t", "2", "-x", "-Q"], data)
    raw = result.stderr.strip()
    if result.stdout.strip() or not re.fullmatch(rb"[0-9A-Fa-f]+", raw) or len(raw) != len(a[3]):
        raise ValueError("invalid reconstruction response")
    payload = bytes.fromhex(raw.decode("ascii"))
    secret, checksum = payload[:-16], payload[-16:]
    expected = hashlib.sha256(TAG + bytes.fromhex(a[1]) + secret).digest()[:16]
    if not BASE58.fullmatch(secret) or not hmac.compare_digest(checksum, expected):
        raise ValueError("reconstruction integrity failed")
    return secret


def hidden(prompt):
    # Refuse non-TTY use; never fall back to visible input.
    with open("/dev/tty", "r") as tty:
        if not os.isatty(tty.fileno()):
            raise ValueError("TTY required")
    with warnings.catch_warnings():
        warnings.simplefilter("error", getpass.GetPassWarning)
        return getpass.getpass(prompt).strip()


def self_test():
    value = b"5" + b"A" * 50  # synthetic text, NOT a wallet key
    shares = split(value)
    for a, b in itertools.combinations(shares, 2):
        if combine(a, b) != value:
            raise ValueError("round trip failed")
    other = split(value)
    corrupt = shares[1][:-1] + ("0" if shares[1][-1] != "0" else "1")
    for a, b in [(shares[0], shares[0]), (shares[0], other[1]),
                 (shares[0], corrupt), (shares[0], "invalid")]:
        try:
            combine(a, b)
        except ValueError:
            continue
        raise ValueError("negative test failed")
    print("Shamir self-test OK (3 pairs and 4 rejection cases).")


def main():
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.umask(0o077)
    if sys.argv[1:] == ["generate-t1"]:
        secret = hidden("Paste your T1 private key (hidden): ").encode("ascii")
        shares = split(secret)
        # Do not print any fragments until all three possible pairs have passed.
        # This checks only the backup encoding, not the wallet/daemon.
        for a, b in itertools.combinations(shares, 2):
            if combine(a, b) != secret:
                raise ValueError("inconsistent backups")
        print("\nStore these three personal backup fragments separately. Any two recover your T1.")
        for share in shares:
            print(share)
        print("No backup has been saved by this program. Clear your terminal scrollback after copying.")
    elif len(sys.argv) == 3 and sys.argv[1] == "combine-t1":
        secret = combine(hidden("T1 Shamir fragment 1 (hidden): "),
                         hidden("T1 Shamir fragment 2 (hidden): "))
        # The caller verifies that this path is in tmpfs; exclusive file stops symlink overwrite.
        fd = os.open(sys.argv[2], os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(secret + b"\n")
    elif sys.argv[1:] == ["self-test"]:
        self_test()
    else:
        raise ValueError("invalid operation")


if __name__ == "__main__":
    try:
        main()
    except (Exception, KeyboardInterrupt):
        print("Shamir operation refused. Check fragments, terminal and installed ssss.", file=sys.stderr)
        sys.exit(1)
