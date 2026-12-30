"""盘中盯盘：盯持仓的计划止损价，14:45 预判信号池，15:05 记收盘确认。
提醒只记进 output/alerts/ 下当天的日志，同时打在这个窗口里；收盘确认记完自己退出。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from quant.watch import loop


def say(text: str) -> None:
    print(text, flush=True)


def keep_awake() -> None:
    """电脑自动睡眠的话就没人盯了。合上盖子仍然会睡。别的系统上没有这个命令，跳过。"""
    try:
        subprocess.Popen(["/usr/bin/caffeinate", "-i", "-w", str(os.getpid())])
    except OSError:
        say("这台机器拦不住自动睡眠，要一直盯的话别让它睡。")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    ap.add_argument("--may-sleep", action="store_true", help="不拦电脑的自动睡眠")
    args = ap.parse_args()
    os.chdir(ROOT)
    if not args.may_sleep:
        keep_awake()
    try:
        return loop.run(ROOT, echo=say)
    except KeyboardInterrupt:
        say("停了。")
        return 130


if __name__ == "__main__":
    sys.exit(main())
