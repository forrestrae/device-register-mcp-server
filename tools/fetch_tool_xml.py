#!/usr/bin/env python3
"""Place TI's USBCPD tool register XML in a device's docs/ and verify it.

The tool XML (TI's USB-C Application Customization Tool, register detail file) is
pinned by SHA-256, not by a literature number. The pin comes from the device
manifest's "sources" list, the entry with "kind": "tool_asset" (id TOOL_XML_0.8),
with url, sha256, version, and file. When the manifest has no such entry, the
built-in constants below are used.

The file is kept as devices/<device>/docs/<file> (gitignored; TI files are not
redistributable), and verified against the pinned SHA-256 whenever it is used.

Modes:
  --check        verify the local copy in docs/ only (no network). Exit 0 on a
                 match, 1 when the file is missing or its SHA-256 differs.
  --from PATH    copy a local file into docs/ and verify it.
  (default)      download from the pinned URL into docs/ and verify.

The default download URL was confirmed by a HEAD request on 2026-11-28 (HTTP 200,
text/xml, 1,350,008 bytes, the size of the local copy).

Usage:
  uv run --group tools tools/fetch_tool_xml.py devices/tps25751/device.json --check
  uv run --group tools tools/fetch_tool_xml.py devices/tps25751/device.json --from ~/Downloads/<file>.xml
  uv run --group tools tools/fetch_tool_xml.py devices/tps25751/device.json
"""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import sys
import tempfile
import urllib.request
from pathlib import Path

USER_AGENT = "device-register-tools/0.1"
TIMEOUT = 60

# Built-in pin, used when the manifest's sources list has no tool_asset entry.
# The URL was confirmed by HEAD on 2026-11-28 (200, 1,350,008 bytes).
DEFAULT_TOOL_XML = {
    "url": (
        "https://dev.ti.com/gallery/view/USBPD/USBCPD_Application_Customization_Tool/"
        "ver/2.0.2/src/assets/xml-assets/TPS25751x_D_intel_Register_Detail_V0.8.xml"
    ),
    "sha256": "47656b142f429706e3ee8b42b81db701382f12f3929c46e3c4bca64f74529e1d",
    "version": "0.8",
    "file": "TPS25751x_D_intel_Register_Detail_V0.8.xml",
}


def tool_xml_source(manifest_path: Path) -> dict:
    """The tool XML pin: the manifest's tool-XML source entry when present, else the built-in one.

    The manifest's "sources" is a list of entries with unique ids. The tool-XML entry is
    the first one with "kind": "tool_asset"; its url, sha256, version, and file override
    the built-in pin.
    """
    manifest = json.loads(manifest_path.read_text())
    sources = manifest.get("sources") or []
    source = next((s for s in sources if isinstance(s, dict) and s.get("kind") == "tool_asset"), None)
    if not source:
        return dict(DEFAULT_TOOL_XML)
    merged = dict(DEFAULT_TOOL_XML)
    merged.update({k: v for k, v in source.items() if k in DEFAULT_TOOL_XML})
    return merged


def docs_dir(manifest_path: Path) -> Path:
    return manifest_path.resolve().parent / "docs"


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify(path: Path, expected: str) -> bool:
    """Print the SHA-256 of path and report whether it matches the pin."""
    actual = sha256_of(path)
    print(f"sha256:  {actual}")
    print(f"pinned:  {expected}")
    if actual != expected:
        print("SHA-256 differs from the pin.", file=sys.stderr)
        return False
    return True


def download(url: str, target: Path) -> None:
    """Download url to target through a temporary file, so a failed download leaves no partial file."""
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    target.parent.mkdir(parents=True, exist_ok=True)
    with urllib.request.urlopen(req, timeout=TIMEOUT) as resp, \
            tempfile.NamedTemporaryFile(dir=target.parent, suffix=".part", delete=False) as tmp:
        shutil.copyfileobj(resp, tmp)
    Path(tmp.name).replace(target)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("manifest", type=Path, help="the device's device.json")
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--check", action="store_true",
                      help="verify the local copy in docs/ only; no network")
    mode.add_argument("--from", dest="source_path", type=Path, metavar="PATH",
                      help="copy a local file into docs/ and verify it")
    args = ap.parse_args()

    source = tool_xml_source(args.manifest)
    target = docs_dir(args.manifest) / source["file"]
    print(f"file:    {target}")

    if args.check:
        if not target.exists():
            print("missing: run without --check, or with --from PATH, to place it.", file=sys.stderr)
            return 1
        return 0 if verify(target, source["sha256"]) else 1

    if args.source_path:
        if not args.source_path.is_file():
            print(f"not a file: {args.source_path}", file=sys.stderr)
            return 1
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(args.source_path, target)
        return 0 if verify(target, source["sha256"]) else 1

    # Default: download from the pinned gallery URL.
    print(f"url:     {source['url']}")
    download(source["url"], target)
    return 0 if verify(target, source["sha256"]) else 1


if __name__ == "__main__":
    sys.exit(main())
