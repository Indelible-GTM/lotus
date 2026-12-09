#!/usr/bin/env python3
"""Builds "Lotus.shortcut": a one-action iOS Shortcut that opens the room page, for the Action Button (docs/room.md).

    python3 scripts/room_shortcut.py https://<your site>/room/ [OUT]          # OUT defaults to Lotus.shortcut
    shortcuts sign --mode anyone --input Lotus.shortcut --output Lotus-signed.shortcut

An unsigned file won't import; `shortcuts sign` (macOS) signs it with the Apple ID signed in on that Mac, and anyone can
then open the signed file. Making it on the iPhone in the Shortcuts app and sharing its iCloud link does the same.
"""
import plistlib, sys


def shortcut(url):
    text = {"WFSerializationType": "WFTextTokenString", "Value": {"string": url, "attachmentsByRange": {}}}
    return {
        "WFWorkflowClientVersion": "2607.0.2",
        "WFWorkflowMinimumClientVersion": 900,
        "WFWorkflowMinimumClientVersionString": "900",
        "WFWorkflowIcon": {"WFWorkflowIconStartColor": 463140863, "WFWorkflowIconGlyphNumber": 59511},
        "WFWorkflowTypes": [],
        "WFWorkflowInputContentItemClasses": [],
        "WFWorkflowImportQuestions": [],
        "WFWorkflowHasShortcutInputVariables": False,
        "WFWorkflowActions": [
            {"WFWorkflowActionIdentifier": "is.workflow.actions.openurl", "WFWorkflowActionParameters": {"WFInput": text}},
        ],
    }


if __name__ == "__main__":
    if len(sys.argv) < 2: sys.exit(__doc__)
    out = sys.argv[2] if len(sys.argv) > 2 else "Lotus.shortcut"
    with open(out, "wb") as f: plistlib.dump(shortcut(sys.argv[1]), f, fmt=plistlib.FMT_BINARY)
    print(f"{out}: opens {sys.argv[1]} (unsigned; sign it with `shortcuts sign --mode anyone`)")
