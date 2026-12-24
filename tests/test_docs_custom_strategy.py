import importlib.util
import re
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
DOC = ROOT / "docs" / "custom-strategy.md"
BODY = DOC.read_text(encoding="utf-8")
README = (ROOT / "README.md").read_text(encoding="utf-8")


def test_the_doc_exists_and_the_readme_points_at_it():
    assert DOC.exists()
    assert "docs/custom-strategy.md" in README, "README 没指向自定义策略的文档"


def test_the_doc_has_the_two_steps_and_three_hard_rules():
    assert "REGISTRY" in BODY, "没讲注册那一步（REGISTRY 加一行）"
    assert "label" in BODY and "name" in BODY, "没讲内部键与显示名的分工"
    assert "adj_close" in BODY, "没讲「价格一律用后复权」这条硬规则"
    assert "shift(1)" in BODY, "没讲「前 N 日窗口自己 shift(1)」这条硬规则"
    assert "未来函数" in BODY, "没讲「只用当日及以前数据」这条硬规则"
    assert "死信号" in BODY, "没引用唐奇安全 0 死信号的教训"


def test_the_code_template_actually_works(tmp_path):
    m = re.search(r"```python\n(.*?)```", BODY, re.S)
    assert m, "文档里没有策略类的 python 代码块"
    path = tmp_path / "my_break_template.py"
    path.write_text(m.group(1), encoding="utf-8")
    spec = importlib.util.spec_from_file_location("my_break_template", path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    strat = mod.MyBreak(n=3)
    close = [10.0, 11.0, 12.0, 11.0, 13.0, 12.0]
    df = pd.DataFrame({"adj_close": close},
                      index=pd.bdate_range("2026-01-05", periods=len(close)))
    pos = strat.generate_positions(df)
    # 第 5 根 13 高于前三根的最高价 12，其余各根都没有超过。
    assert list(pos) == [0, 0, 0, 0, 1, 0]
    with pytest.raises(ValueError):
        mod.MyBreak(n=0)


def test_the_panel_no_longer_carries_the_custom_strategy_page():
    guide_src = (ROOT / "app" / "guide.py").read_text(encoding="utf-8")
    assert "guide_custom" not in guide_src
    assert "自定义策略" not in guide_src.split("GUIDE_PAGES", 1)[1].split(")\n\n", 1)[0]
