"""Prepare the official Playwright sandbox profile for a cap-drop ALL container.

Input is an operator-verified local copy of utils/docker/seccomp_profile.json
from Playwright. Never fetch mutable code or change the daemon-wide profile.
"""
import hashlib
import json
import re
import sys
from pathlib import Path


def reviewed_profile(source, expected):
    if not re.fullmatch(r"[a-f0-9]{64}", expected) or hashlib.sha256(source).hexdigest() != expected:
        raise ValueError("profile digest mismatch")
    profile = json.loads(source)
    if profile["defaultAction"] != "SCMP_ACT_ERRNO":
        raise ValueError("unexpected default")
    rules = [row for row in profile["syscalls"] if "unshare" in row["names"]
             and not row.get("includes") and row["action"] == "SCMP_ACT_ALLOW"]
    if len(rules) != 1 or set(rules[0]["names"]) != {"unshare", "clone", "setns"}:
        raise ValueError("unexpected namespace rules")
    # Chromium creates a restricted root within its new user namespace.
    # Docker still drops all initial capabilities, including SYS_CHROOT.
    rules[0]["names"].append("chroot")
    return json.dumps(profile)


if __name__ == "__main__":
    original, expected = sys.argv[1:]
    print(reviewed_profile(Path(original).read_bytes(), expected))
