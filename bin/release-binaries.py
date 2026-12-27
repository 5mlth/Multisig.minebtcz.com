#!/usr/bin/env python3
"""Fetch only stable official releases; verify archive digest before extraction."""
import hashlib
import json
import os
import platform
import re
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

API = "https://api.github.com/repos/btcz/bitcoinz/releases/latest"
MIN = (2, 3, 1)
MAX_ARCHIVE = 512 * 1024 * 1024


def get(url):
    return urllib.request.urlopen(urllib.request.Request(url, headers={
        "User-Agent": "BTCZ-Multisig-v289", "Accept": "application/vnd.github+json"
    }), timeout=60)


def get_release():
    with get(API) as response:
        release = json.load(response)
    tag = release.get("tag_name", "")
    match = re.fullmatch(r"v?(\d+)\.(\d+)\.(\d+)", tag)
    if release.get("draft") or release.get("prerelease") or not match:
        raise ValueError("latest release is not a stable semantic version")
    numbers = tuple(map(int, match.groups()))
    if numbers < MIN:
        raise ValueError("latest release is below security floor")
    return release, ".".join(match.groups())


def asset_url(asset, tag):
    url = asset["browser_download_url"]
    prefix = "https://github.com/btcz/bitcoinz/releases/download/" + tag + "/"
    if url != prefix + asset["name"]:
        raise ValueError("unexpected release asset URL")
    return url


def extract(archive, target):
    target = Path(target)
    with tarfile.open(archive, "r:gz") as tf:
        members = {}
        for member in tf:
            name = Path(member.name).name
            if name not in ("bitcoinzd", "bitcoinz-cli"):
                continue
            if name in members or not member.isfile() or not 0 < member.size <= MAX_ARCHIVE:
                raise ValueError("invalid or duplicate binary archive member")
            members[name] = member
        if set(members) != {"bitcoinzd", "bitcoinz-cli"}:
            raise ValueError("release does not contain both binaries")
        # Never use extractall: no archive-controlled path or links.
        for name, member in members.items():
            with tf.extractfile(member) as src, (target / name).open("xb") as dst:
                shutil.copyfileobj(src, dst)
            (target / name).chmod(0o755)


def download(release, version, target):
    machine = platform.machine().lower()
    arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}.get(machine)
    if not arch:
        raise ValueError("no supported precompiled target; choose source build")
    name = f"bitcoinz-{version}-linux-{arch}.tar.gz"
    assets = {a["name"]: a for a in release["assets"]}
    asset = assets.get(name)
    if not asset:
        raise ValueError(f"official release has no {name}; choose source build")
    tag = release["tag_name"]
    digest = asset.get("digest") or ""
    expected = digest.removeprefix("sha256:") if digest.startswith("sha256:") else ""
    sidecar = assets.get(name + ".sha256")
    if sidecar:
        with get(asset_url(sidecar, tag)) as response:
            text = response.read(4097).decode("ascii")
        match = re.fullmatch(r"\s*([0-9a-fA-F]{64})(?:[ \t]+\*?"+re.escape(name)+r")?\s*", text)
        if not match or (expected and expected.lower() != match[1].lower()):
            raise ValueError("invalid or conflicting upstream checksum")
        expected = match[1]
    if not re.fullmatch("[0-9a-fA-F]{64}", expected):
        raise ValueError("no authoritative SHA256 available")
    archive = Path(target) / "release.tar.gz"
    h = hashlib.sha256()
    size = 0
    with get(asset_url(asset, tag)) as response, archive.open("xb") as dst:
        while chunk := response.read(1024 * 1024):
            size += len(chunk)
            if size > MAX_ARCHIVE:
                raise ValueError("archive exceeds safety limit")
            h.update(chunk)
            dst.write(chunk)
    if size != asset["size"] or h.hexdigest() != expected.lower():
        raise ValueError("download size or SHA256 mismatch")
    extract(archive, target)
    archive.unlink()
    print(f"Official archive SHA256 verified: {h.hexdigest()}")


def main():
    action = sys.argv[1]
    if action == "inspect":
        release, version = get_release()
        print(release["tag_name"])
    elif action == "download":
        release, version = get_release()
        if release["tag_name"] != sys.argv[2]:
            raise ValueError("release changed since approval; rerun installer")
        download(release, version, sys.argv[3])
    else:
        raise ValueError("unknown operation")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"Release operation failed: {exc}", file=sys.stderr)
        sys.exit(1)
