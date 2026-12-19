"""Stream closed-session inputs to the same TypeScript rules used by the risk advisor."""
import argparse
from datetime import date, datetime, time
import json
from pathlib import Path
import sqlite3
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]


def main():
    sys.path[:0] = [str(ROOT), str(ROOT / "backend")]
    from app.dependencies import get_risk_advisor
    from infrastructure.repositories.risk_reader import snapshot
    from infrastructure.repositories.structure_reader import SHANGHAI, structure_inputs

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--through", type=date.fromisoformat, required=True)
    parser.add_argument("--asset", choices=("bond", "stock"), default="bond")
    parser.add_argument("--codes", nargs="+")
    args = parser.parse_args()
    clock = datetime.combine(args.through, time(16), SHANGHAI)
    now = datetime.now(SHANGHAI)
    if clock.date() > now.date() or (clock.date() == now.date() and now.hour < 15):
        parser.error("choose a closed session")
    reader = get_risk_advisor().reader
    with snapshot(reader.market) as db:
        sessions = [r[0] for r in db.execute("""SELECT date FROM daily_bar
            WHERE asset='index' AND code='000001' AND date<=? ORDER BY date DESC LIMIT 30""",
                                             (args.through.isoformat(),))][::-1]
        if len(sessions) != 30 or sessions[-1] != args.through.isoformat():
            parser.error("missing calendar sessions")
        codes = sorted(set(args.codes)) if args.codes else [r[0] for r in db.execute(
            "SELECT DISTINCT code FROM daily_bar WHERE asset=? AND date BETWEEN ? AND ? ORDER BY code",
            (args.asset, sessions[0], sessions[-1]))]
    cmd = ["node", "--experimental-strip-types", str(ROOT / "scripts/replay_price_structure.mjs")]
    with subprocess.Popen(cmd, stdin=subprocess.PIPE, text=True, encoding="utf-8") as process:
        print(json.dumps(dict(asset=args.asset, sessions=sessions)), file=process.stdin)
        for code in codes:
            try:
                data = structure_inputs(reader, args.asset, code, clock)
                data.pop("periods")  # minute pivots never participate in admission
                payload = json.dumps(data, allow_nan=False)
            except (sqlite3.Error, ValueError, TypeError) as exc:
                payload = json.dumps({"code": code, "error": str(exc)})
            print(payload, file=process.stdin)
        process.stdin.close()
        if process.wait():
            raise SystemExit("Structure replay failed")


if __name__ == "__main__":
    main()
