# name: Filesystem MCP Update Checker
# keywords: [filesystem, mcp, docker, version-check, update, scheduled-task]
# description: Compares the @modelcontextprotocol/server-filesystem version pinned in ./Dockerfile against npm's 'latest' dist-tag; writes UPDATE_STATUS.txt and pops a Windows notification when a newer release exists or the two can't be ordered. Read-only — modifies no source files.
#
# Intended to run weekly via a Windows Scheduled Task (interactive session, so the
# notification is visible). On a newer release it pops a message box and records the
# result in UPDATE_STATUS.txt next to this script. A code-claude session then reads that
# file to drive the actual upgrade: review patch notes -> rebuild image -> retag :latest.
#
# Version order: upstream has used three numbering schemes, in this order in time:
# 0.x, then dates (2025.1.14 to 2026.8.31), then semantic versions from 1.0.0
# (2026-10-11). A plain numeric comparison ranks every date above every semantic
# version, so version_key() compares the scheme first and the numbers second.
#
# "UP TO DATE" is reported only when pinned and latest are identical, pre-releases
# included. If they differ, and latest doesn't rank higher or either one isn't three
# plain numbers (2.6.0-rc.1, say), the status is CHECK BY HAND, with a popup.
#
# Network: one unauthenticated GET to registry.npmjs.org. No other egress.
#
# Command line arguments:
#   --no-pause:     Skip end-of-run pause (for the scheduled/automation path)
#   --test-notify:  Fire a sample notification and exit (verify the task's UI works)
#   --quiet:        Write the status file but suppress the popup
#
# changed 2026-09-26: added the SDK schema-dialect fix watch (PR #2085 + SDK 1.x
#   release after merge), active only while the Dockerfile has its PATCH block.
# changed 2026-12-28: fixed "UP TO DATE" being reported for every release since 1.0.0
#   (2026-10-11), because 2026.8.31 compared as newer than 2.6.0. Added the CHECK BY
#   HAND status. Removed the SDK fix watch along with the Dockerfile patch it served.

import argparse
import json
import re
import subprocess
import sys
import time
import urllib.request
from datetime import datetime
from pathlib import Path

NPM_LATEST_URL = "https://registry.npmjs.org/@modelcontextprotocol/server-filesystem/latest"
HERE = Path(__file__).resolve().parent
DOCKERFILE = HERE / "Dockerfile"
STATUS_FILE = HERE / "UPDATE_STATUS.txt"

UP_TO_DATE = "UP TO DATE"
UPDATE_AVAILABLE = "UPDATE AVAILABLE"
CHECK_BY_HAND = "CHECK BY HAND"

DETACHED_PROCESS = 0x00000008
# MB_ICONINFORMATION | MB_SYSTEMMODAL | MB_SETFOREGROUND
MB_FLAGS = 0x40 | 0x1000 | 0x10000


def notify(title, text):
    """Pop a Windows message box in a detached process so this script can exit cleanly."""
    code = (
        "import ctypes;"
        "ctypes.windll.user32.MessageBoxW(0, %r, %r, %d)" % (text, title, MB_FLAGS)
    )
    try:
        subprocess.Popen([sys.executable, "-c", code], creationflags=DETACHED_PROCESS)
    except Exception as e:
        print(f"  (notification failed: {e})")


def parse_pinned_version():
    """Read the pinned version straight from the Dockerfile (single source of truth).

    Takes the whole pin, suffix included, so 2.6.0-rc.1 isn't mistaken for 2.6.0.
    compare_versions() sends anything it doesn't recognise to CHECK BY HAND.
    """
    text = DOCKERFILE.read_text(encoding="utf-8")
    m = re.search(r"server-filesystem@([^\s\"'\\;&|]+)", text)
    if not m:
        raise ValueError(f"Could not find a pinned version in {DOCKERFILE}")
    return m.group(1)


def fetch_latest_version():
    req = urllib.request.Request(NPM_LATEST_URL, headers={"Accept": "application/json",
                                                          "User-Agent": "filesystem-mcp-update-check"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return json.load(resp)["version"]


def version_key(v):
    """Version -> (scheme, numbers), ordered the way upstream released them.

    Scheme 0 is 0.x, 1 is the date versions, 2 is semantic versions from 1.0.0.
    Raises ValueError for anything that isn't three plain numbers.
    """
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", v)
    if not m:
        raise ValueError(f"unrecognised version: {v}")
    nums = tuple(int(p) for p in m.groups())
    scheme = 0 if nums[0] == 0 else 1 if nums[0] >= 2000 else 2
    return scheme, nums


def compare_versions(pinned, latest):
    """-> UP_TO_DATE, UPDATE_AVAILABLE or CHECK_BY_HAND."""
    if pinned == latest:
        return UP_TO_DATE
    try:
        newer = version_key(latest) > version_key(pinned)
    except ValueError:
        return CHECK_BY_HAND
    return UPDATE_AVAILABLE if newer else CHECK_BY_HAND


def write_status(checked, pinned, latest, status):
    STATUS_FILE.write_text(
        "Filesystem MCP version check\n"
        f"Checked: {checked}\n"
        f"Pinned (Dockerfile): {pinned}\n"
        f"Latest (npm):        {latest}\n"
        f"Status: {status}\n",
        encoding="utf-8",
    )


def main():
    start = time.time()
    ap = argparse.ArgumentParser(description="Check for a newer filesystem MCP release.")
    ap.add_argument("--no-pause", action="store_true", help="Skip end-of-run pause")
    ap.add_argument("--test-notify", action="store_true", help="Fire a sample notification and exit")
    ap.add_argument("--quiet", action="store_true", help="Write status file but suppress popup")
    args = ap.parse_args()

    if args.test_notify:
        notify("Filesystem MCP", "Test notification — the scheduled check can pop a popup.")
        print("Test notification fired.")
        print(f"Runtime: {time.time() - start:.2f}s")
        return

    checked = datetime.now().strftime("%Y-%m-%d %H:%M")

    try:
        pinned = parse_pinned_version()
    except Exception as e:
        print(f"ERROR reading pinned version: {e}")
        sys.exit(1)

    try:
        latest = fetch_latest_version()
    except Exception as e:
        # Transient/offline: record it, don't nag with a popup.
        print(f"Version check failed (network?): {e}")
        write_status(checked, pinned, "unknown", f"CHECK FAILED ({e})")
        print(f"Runtime: {time.time() - start:.2f}s")
        return

    status = compare_versions(pinned, latest)
    print(f"{status}: pinned {pinned}, latest {latest}")

    if status != UP_TO_DATE and not args.quiet:
        if status == UPDATE_AVAILABLE:
            title = "Filesystem MCP update available"
            lead = "A newer @modelcontextprotocol/server-filesystem is out."
        else:
            title = "Filesystem MCP version needs a look"
            lead = ("npm's latest @modelcontextprotocol/server-filesystem differs from the pinned "
                    "version, but this check can't tell that it's newer. The pin may be a "
                    "pre-release, 'latest' may have moved back, or the numbering may have changed.")
        notify(title,
               f"{lead}\n"
               f"Pinned (Dockerfile): {pinned}\n"
               f"Latest (npm):        {latest}"
               "\n\nBring this to a code-claude session to review.")

    write_status(checked, pinned, latest, status)
    print(f"Status written to {STATUS_FILE}")
    print(f"Runtime: {time.time() - start:.2f}s")

    if not args.no_pause:
        input("\nPress Enter to close...")


if __name__ == "__main__":
    main()
