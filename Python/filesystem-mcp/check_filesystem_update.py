# name: Filesystem MCP Update Checker
# keywords: [filesystem, mcp, docker, version-check, update, scheduled-task]
# description: Compares the @modelcontextprotocol/server-filesystem version pinned in ./Dockerfile against npm's 'latest' dist-tag; writes UPDATE_STATUS.txt and pops a Windows notification when a newer release exists or the two can't be ordered. Read-only — modifies no source files.
#
# Intended to run weekly via a Windows Scheduled Task (interactive session, so the
# notification is visible). On a newer release it pops a message box and records the
# result in UPDATE_STATUS.txt next to this script. A code-claude session then reads that
# file to drive the actual upgrade: review patch notes -> rebuild image -> retag :latest.
#
# Version format: upstream has switched between semantic versions (0.6.2, 2.6.0) and
# dates (2026.8.31) twice, and numbers from different formats can't be compared. So the
# format is checked first, and any change of format goes to a person instead of being
# ranked. The result is one of:
#   UP TO DATE        pinned and latest are identical
#   UPDATE AVAILABLE  same known format, and latest is higher
#   CHECK BY HAND     anything else, with a reason: the format changed, neither format is
#                     known (2.6.0-rc.1, say), latest is lower, or a semantic major version
#                     rose by more than one (2.x to 27.x could be a two-digit year)
# The last two pop a notification.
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
# changed 2026-12-28: any change of version format now goes to CHECK BY HAND, with the
#   reason shown, instead of being ranked by a hard-coded order of formats.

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

# Version formats, named as they appear in the reason shown to the user
DATE = "date (like 2026.8.31)"
SEMANTIC = "semantic (like 2.6.0)"
OTHER = "one this check doesn't know"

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


def parse_version(v):
    """Version -> (format, numbers). Format is DATE, SEMANTIC or, with no numbers, OTHER."""
    m = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)", v)
    if not m:
        return OTHER, None
    nums = tuple(int(p) for p in m.groups())
    return (DATE if nums[0] >= 2000 else SEMANTIC), nums


def compare_versions(pinned, latest):
    """-> (status, reason). The reason is empty unless the status is CHECK_BY_HAND.

    Numbers are only compared when both versions use the same known format.
    """
    if pinned == latest:
        return UP_TO_DATE, ""
    (old_format, old), (new_format, new) = parse_version(pinned), parse_version(latest)
    if old_format != new_format:
        return CHECK_BY_HAND, f"the version format changed, from {old_format} to {new_format}"
    if old_format == OTHER:
        return CHECK_BY_HAND, "neither version is in a format this check knows"
    if new < old:
        return CHECK_BY_HAND, "npm's latest is lower than the pinned version"
    if new_format == SEMANTIC and new[0] - old[0] > 1:
        return CHECK_BY_HAND, (f"the major version jumped from {old[0]} to {new[0]}, "
                               "which may mean a new version format")
    return UPDATE_AVAILABLE, ""


def write_status(checked, pinned, latest, status, reason=""):
    STATUS_FILE.write_text(
        "Filesystem MCP version check\n"
        f"Checked: {checked}\n"
        f"Pinned (Dockerfile): {pinned}\n"
        f"Latest (npm):        {latest}\n"
        f"Status: {status}\n"
        + (f"Reason: {reason}\n" if reason else ""),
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

    status, reason = compare_versions(pinned, latest)
    print(f"{status}: pinned {pinned}, latest {latest}" + (f" ({reason})" if reason else ""))

    if status != UP_TO_DATE and not args.quiet:
        if status == UPDATE_AVAILABLE:
            title = "Filesystem MCP update available"
            lead = "A newer @modelcontextprotocol/server-filesystem is out."
        else:
            title = "Filesystem MCP version needs a manual review"
            lead = ("This check can't tell whether npm's latest @modelcontextprotocol/server-filesystem "
                    f"is newer than the pinned version: {reason}.")
        notify(title,
               f"{lead}\n"
               f"Pinned (Dockerfile): {pinned}\n"
               f"Latest (npm):        {latest}"
               "\n\nBring this to a code-claude session to review.")

    write_status(checked, pinned, latest, status, reason)
    print(f"Status written to {STATUS_FILE}")
    print(f"Runtime: {time.time() - start:.2f}s")

    if not args.no_pause:
        input("\nPress Enter to close...")


if __name__ == "__main__":
    main()
