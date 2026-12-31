"""更新多市场日线、推进本地模拟跟踪，写出盘后简报。可供外部定时任务调用。"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from quant.research.daily import run_daily
from quant.research.notebook import DATA_ERRORS


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--offline", action="store_true", help="不下载行情，使用本地日线推进模拟跟踪")
    args = parser.parse_args(argv)
    try:
        report = run_daily(ROOT, offline=args.offline)
    except DATA_ERRORS as exc:
        print(f"盘后更新未完成。{exc}", file=sys.stderr)
        return 1
    print(f"盘后简报已保存到 {report.path}")
    for message in report.errors:
        print(message, file=sys.stderr)
    return int(bool(report.errors))


if __name__ == "__main__":
    sys.exit(main())
