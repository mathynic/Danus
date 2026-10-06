#!/usr/bin/env python3
"""Deterministic stand-in for Pi's JSONL mode in verifier plumbing tests.

The historical filename is retained so existing test paths do not churn. This
stub judges no mathematics: it emits one Pi ``message_end`` event containing a
strict verifier response. The final argv item is the verifier prompt.
"""
from __future__ import annotations

import json
import os
import sys


def main() -> int:
    if len(sys.argv) < 2:
        sys.stderr.write("fake_pi: no prompt argument\n")
        return 2
    if os.environ.get("DANUS_ROLE") != "verifier":
        sys.stderr.write("fake_pi: DANUS_ROLE is not verifier\n")
        return 3
    if os.environ.get("DANUS_EXECUTION_PROFILE") != "verifier_text":
        sys.stderr.write("fake_pi: wrong execution profile\n")
        return 4

    prompt = sys.argv[-1]
    if "[[FAKE:wrong]]" in prompt:
        payload = {
            "verification_report": {
                "summary": "Fake Pi verifier rejected the marked proof.",
                "critical_errors": [
                    {"location": "proof", "issue": "Injected error marker is present."}
                ],
                "gaps": [],
            },
            "verdict": "wrong",
            "repair_hints": "Remove the injected error and supply a valid argument.",
        }
    else:
        payload = {
            "verification_report": {
                "summary": "Fake Pi verifier accepted the unmarked proof.",
                "critical_errors": [],
                "gaps": [],
            },
            "verdict": "correct",
            "repair_hints": "",
        }

    event = {
        "type": "message_end",
        "message": {
            "role": "assistant",
            "content": [{"type": "text", "text": json.dumps(payload)}],
            "stopReason": "stop",
        },
    }
    sys.stdout.write(json.dumps(event) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
