"""Records something a worker couldn't do (or did the long way) for lack of a tool, so machine/suggest.py can suggest
what to connect. A worker runs it (partner.py tells it how); each record is one line in logs/gaps.jsonl.

    python3 machine/gap.py --person Ana --wanted "pull last week's signups" --missing "PostHog"
"""
import argparse, datetime, json, os

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
GAPS = os.path.join(HERE, "logs", "gaps.jsonl")


def record(wanted, missing, person=None, path=GAPS):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    line = {"at": datetime.datetime.now().isoformat(timespec="seconds"), "person": person,
            "wanted": " ".join(wanted.split())[:500], "missing": " ".join(missing.split())[:200]}
    with open(path, "a") as f: f.write(json.dumps(line) + "\n")
    return line


if __name__ == "__main__":
    a = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    a.add_argument("--person"); a.add_argument("--wanted", required=True); a.add_argument("--missing", required=True)
    args = a.parse_args()
    record(args.wanted, args.missing, args.person)
    print("recorded")
