"""Read actual closed bars and stream them to the advisor's TypeScript T research engine."""
import argparse
from datetime import date, datetime, time
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'backend')]
from app.dependencies import get_risk_advisor
from application.services.risk_advisor import SHANGHAI
from infrastructure.repositories.risk_reader import snapshot
from infrastructure.repositories.intraday_reader import t_strategy_inputs


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--through', type=date.fromisoformat, required=True)
    p.add_argument('--sessions', type=int, default=10)
    p.add_argument('--codes', nargs='+', required=True)
    a = p.parse_args()
    if not 1 <= a.sessions <= 30:
        p.error('sessions must be 1–30')
    if datetime.combine(a.through, time(15), SHANGHAI) > datetime.now(SHANGHAI):
        p.error('choose a closed session')
    reader = get_risk_advisor().reader
    with snapshot(reader.market) as db:
        days = [r[0] for r in db.execute("SELECT date FROM daily_bar WHERE asset='index' AND code='000001' AND date<=? ORDER BY date DESC LIMIT ?", (str(a.through), a.sessions))][::-1]
        with subprocess.Popen(['node', '--experimental-strip-types', str(ROOT / 'scripts/replay_intraday_t.mjs')], stdin=subprocess.PIPE, text=True, encoding='utf-8') as process:
            for code in a.codes:
                for day in days:
                    series = t_strategy_inputs(db, code, datetime.combine(date.fromisoformat(day), time(15), SHANGHAI))
                    print(json.dumps(dict(code=code, day=day, series=series), ensure_ascii=False, allow_nan=False), file=process.stdin)
            process.stdin.close()
            if process.wait():
                raise SystemExit('replay failed')


if __name__ == '__main__':
    main()
