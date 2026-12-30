"""盘中盯盘：盯持仓的计划止损价，14:45 预判信号池，15:05 记收盘确认。
提醒只记进 output/alerts/ 下当天的日志，同时打在这个窗口里；收盘确认记完自己退出。
面板开着的时候会替你启动它，不开面板就自己运行这个脚本。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from quant import watch
from quant.watch import hold, loop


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
    ap.add_argument("--by-panel", action="store_true", help="面板启动它时带的：今天手动停过就不启动")
    args = ap.parse_args()
    os.chdir(ROOT)
    if not args.may_sleep:
        keep_awake()
    try:
        return loop.run(ROOT, echo=say, by_panel=args.by_panel)
    except KeyboardInterrupt:
        # 人按停的，今天面板就别再把它启动起来；再运行一次这个脚本就接着盯。
        try:
            hold.put(ROOT, watch.now())
        except OSError:
            pass
        say("停了。今天面板不会再自动启动它。")
        return 130


if __name__ == "__main__":
    sys.exit(main())
