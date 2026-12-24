from __future__ import annotations

import os
import sys
from collections.abc import Sequence
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DASHBOARD = ROOT / "app" / "dashboard.py"
# 面板能在本机执行脚本，地址写死，不能对外监听。
ADDRESS = "127.0.0.1"


def build_argv(extra: Sequence[str] = ()) -> list[str]:
    return ["streamlit", "run", str(DASHBOARD), "--server.address", ADDRESS, *extra]


def main(argv: Sequence[str] | None = None) -> None:
    # streamlit 按当前工作目录找 .streamlit/config.toml，不切过去会静默退回默认配置。
    os.chdir(ROOT)
    sys.argv = build_argv(sys.argv[1:] if argv is None else argv)
    from streamlit.web.cli import main as streamlit_main
    sys.exit(streamlit_main())


if __name__ == "__main__":
    main()
