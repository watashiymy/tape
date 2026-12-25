import importlib.util
import json
import os
import sys
from datetime import date, datetime, timedelta
from pathlib import Path

import pandas as pd
import pytest
import yaml
from streamlit.testing.v1 import AppTest

from quant.config import load_settings
from quant.data.symbols import load_symbols, save_symbols
from tests.conftest import (app_module, click_row_button, copy_app, element_path, goto_page,
                            make_bars, sits_on_the_right)

ROOT = Path(__file__).resolve().parent.parent
REAL_CONFIG = ROOT / "config" / "settings.yaml"
PAGE = "信号池"
SIGNALS_PAGE = "信号"
SCAN_HEADER = "date,symbol,name,strategy,close,pct_chg,amount,amount_ratio_20d\n"


def _load_pool():
    spec = importlib.util.spec_from_file_location("qd_pool_probe",
                                                  ROOT / "app" / "pool.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["qd_pool_probe"] = mod
    spec.loader.exec_module(mod)
    return mod


pool = _load_pool()


def _config(tmp_path: Path, universe=("600519", "000333", "601318")) -> Path:
    """要用真实配置：手写的几行 YAML 没有注释和别的段，「只改 universe 块」就没有东西可比。"""
    from quant.config_edit import replace_universe_block
    path = tmp_path / "config" / "settings.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        replace_universe_block(REAL_CONFIG.read_text(encoding="utf-8"), universe),
        encoding="utf-8")
    return path


def _outside_universe(text: str) -> tuple[str, str]:
    """故意不复用被测实现的定位逻辑：复用的话，定位错了两边一起错，测不出来。"""
    return text[:text.index("universe:")], text[text.index("\nbenchmark:"):]


class FakeProvider:
    calls = 0
    pool_rows = [("600519", "贵州茅台"), ("000333", "美的集团"),
                 ("601318", "中国平安"), ("600036", "招商银行")]
    fail_with: Exception | None = None

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def get_trade_calendar(self, start, end):
        return [date(2026, 8, 26), date(2026, 8, 27)]

    def get_all_symbols(self, as_of):
        type(self).calls += 1
        if self.fail_with is not None:
            raise self.fail_with
        return pd.DataFrame(self.pool_rows, columns=["symbol", "name"])


@pytest.fixture
def fake_provider(monkeypatch):
    """面板要在函数体内取 baostock_provider.BaostockProvider，这里才换得掉；改成模块级 from … import 的话，
    测试会真的去登录 baostock。
    """
    from quant.data import baostock_provider
    FakeProvider.calls = 0
    FakeProvider.fail_with = None
    monkeypatch.setattr(baostock_provider, "BaostockProvider", FakeProvider)
    return FakeProvider


def _listing_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "symbols.parquet"


def _save_listing(tmp_path: Path, *, days_old: int = 0,
                  rows=(("600519", "贵州茅台"), ("000333", "美的集团"))) -> date:
    as_of = date.today() - timedelta(days=days_old)
    save_symbols(pd.DataFrame(list(rows), columns=["symbol", "name"]), as_of,
                 _listing_path(tmp_path))
    return as_of


def _notices(at: AppTest) -> str:
    return "\n".join(e.proto.body for e in at.get("html") if 'class="qd-notice"' in e.proto.body)


def _at(tmp_path: Path, page: str = PAGE) -> AppTest:
    return goto_page(
        AppTest.from_file(str(copy_app(tmp_path)), default_timeout=30).run(), page)


def _texts(at: AppTest) -> str:
    parts = [e.value for e in (*at.main.caption, *at.main.info, *at.main.warning,
                               *at.main.error, *at.main.markdown)]
    parts += [t.value for t in at.get("toast")]
    return "\n".join(parts)


def _pool_heading(at: AppTest) -> str:
    heads = [b for e in at.get("html")
             if 'class="qd-section"' in (b := e.proto.body) and "当前信号池" in b
             and not b.lstrip().startswith("<style>")]
    assert len(heads) == 1, heads
    return heads[0]


def _errors(at: AppTest) -> str:
    """查失败提示要用它，不能用 _texts：_texts 把几秒后就消失的 toast 也算进去了。"""
    return "\n".join(e.value for e in at.main.error)


def _table(at: AppTest, index: int = 0) -> pd.DataFrame:
    value = at.get("dataframe")[index].value
    return getattr(value, "data", value)


def test_current_reads_the_universe_from_the_config(tmp_path):
    path = _config(tmp_path, ("600519", "000333"))
    assert pool.current(path) == ("600519", "000333")


def test_add_appends_to_the_end_and_leaves_every_other_byte_alone(tmp_path):
    path = _config(tmp_path, ("600519", "000333"))
    before = path.read_text(encoding="utf-8")

    msg = pool.add("601318", config_path=path,
                   allowed={"601318", "600036"})

    assert "601318" in msg, msg
    assert pool.current(path) == ("600519", "000333", "601318")
    assert _outside_universe(path.read_text(encoding="utf-8")) == _outside_universe(before)


def test_add_refuses_a_symbol_outside_the_scan_pool_without_touching_the_file(tmp_path):
    path = _config(tmp_path, ("600519",))
    before = path.read_bytes()

    with pytest.raises(ValueError, match="扫描池"):
        pool.add("300750", config_path=path, allowed={"600519", "000333"})

    assert path.read_bytes() == before, "被拒绝的添加不许留下任何写入"


def test_add_is_idempotent_and_says_so(tmp_path):
    path = _config(tmp_path, ("600519", "000333"))
    before = path.read_bytes()

    msg = pool.add("600519", config_path=path, allowed={"600519"})

    assert "已在" in msg, msg
    assert path.read_bytes() == before, "已在池中时不该重写文件"


def test_remove_drops_the_symbol_and_keeps_the_rest_of_the_file(tmp_path):
    path = _config(tmp_path, ("600519", "000333", "601318"))
    before = path.read_text(encoding="utf-8")

    msg = pool.remove("000333", config_path=path)

    assert "000333" in msg, msg
    assert pool.current(path) == ("600519", "601318")
    assert _outside_universe(path.read_text(encoding="utf-8")) == _outside_universe(before)


def test_remove_refuses_to_empty_the_pool(tmp_path):
    path = _config(tmp_path, ("600519",))
    before = path.read_bytes()

    with pytest.raises(ValueError, match="至少"):
        pool.remove("600519", config_path=path)

    assert path.read_bytes() == before


def test_remove_rejects_a_symbol_that_is_not_in_the_pool(tmp_path):
    path = _config(tmp_path, ("600519", "000333"))
    with pytest.raises(ValueError, match="不在信号池"):
        pool.remove("601318", config_path=path)


def test_options_are_code_plus_name_so_you_can_search_by_either():
    df = pd.DataFrame([("600519", "贵州茅台"), ("000333", "美的集团")],
                      columns=["symbol", "name"])
    assert pool.options(df) == ["600519 贵州茅台", "000333 美的集团"]
    assert pool.symbol_of("600519 贵州茅台") == "600519"


def test_symbol_of_rejects_anything_that_is_not_a_six_digit_code():
    with pytest.raises(ValueError):
        pool.symbol_of("茅台")


def test_pool_table_shows_code_name_and_latest_close(tmp_path):
    from quant.report import fmt

    cache = tmp_path / "cache"
    cache.mkdir()
    flat = {"open": 1.0, "high": 1.0, "low": 1.0, "volume": 1, "amount": 1.0}
    make_bars([{"date": "2026-08-26", "close": 1520.5, **flat},
               {"date": "2026-08-27", "close": 1600.0, **flat}]).to_parquet(cache / "600519.parquet")

    quote = pool.latest_close("600519", cache)
    assert (quote.price, quote.day) == (1600.0, date(2026, 8, 27)), "取的是最后一根"
    assert pd.isna(pool.latest_close("000333", cache).price), "没缓存就是 NaN，不许编 0"

    table = pool.pool_table(("600519", "000333"), {"600519": "贵州茅台"}, cache)

    assert list(table["代码"]) == ["600519", "000333"]
    assert list(table["名称"]) == ["贵州茅台", fmt.MISSING]
    assert list(table["最新价"]) == ["1,600.00", fmt.MISSING]
    assert "None" not in list(table["最新价"])
    assert list(table["价格日期"]) == ["2026-08-27", fmt.MISSING]
    assert list(table[pool.ACTION_COLUMN]) == [pool.REMOVE_LABEL] * 2


def test_a_corrupt_cache_file_leaves_the_price_blank_instead_of_crashing(tmp_path):
    from quant.report import fmt

    cache = tmp_path / "cache"
    cache.mkdir()
    (cache / "600519.parquet").write_bytes("这不是 parquet".encode())

    assert pd.isna(pool.latest_close("600519", cache).price), "缓存坏了也不许编一个 0 出来"
    table = pool.pool_table(("600519",), {}, cache)
    assert list(table["最新价"]) == list(table["价格日期"]) == [fmt.MISSING]


def test_scan_table_marks_symbols_that_are_already_in_the_pool():
    df = pd.DataFrame({"symbol": ["600519", "000333"], "name": ["贵州茅台", "美的集团"]})
    table = pool.scan_table(df, ("000333",))
    assert list(table[pool.ADD_COLUMN]) == [pool.ADD_LABEL, pool.IN_POOL_LABEL]


def test_fetching_falls_back_to_the_previous_trading_day(fake_provider, monkeypatch, tmp_path):
    calls: list[date] = []

    def get_all_symbols(self, as_of):
        calls.append(as_of)
        if as_of == date(2026, 8, 27):
            raise ValueError("query_all_stock(2026-08-27) 返回空")
        return pd.DataFrame([("600519", "贵州茅台")], columns=["symbol", "name"])

    # 必须走 monkeypatch：fake_provider 是类，直接赋值会一直留到后面的测试里。
    monkeypatch.setattr(fake_provider, "get_all_symbols", get_all_symbols)
    df, as_of = pool.fetch_listing(_listing_path(tmp_path))

    assert calls == [date(2026, 8, 27), date(2026, 8, 26)], calls
    assert as_of == date(2026, 8, 26), as_of
    assert list(df["symbol"]) == ["600519"]
    saved, saved_as_of = load_symbols(_listing_path(tmp_path))
    assert list(saved["symbol"]) == ["600519"] and saved_as_of == as_of


def test_a_fetch_that_fails_leaves_the_old_listing_alone(fake_provider, tmp_path):
    _save_listing(tmp_path, days_old=30)
    before = _listing_path(tmp_path).read_bytes()
    fake_provider.fail_with = ValueError("返回空")

    with pytest.raises(RuntimeError, match="最近两个交易日"):
        pool.fetch_listing(_listing_path(tmp_path))

    assert fake_provider.calls == 2
    assert _listing_path(tmp_path).read_bytes() == before


def test_the_universe_page_lists_the_pool_with_a_remove_button(tmp_path):
    path = _config(tmp_path, ("600519", "000333"))
    at = _at(tmp_path)

    assert not at.exception, at.exception
    table = _table(at)
    assert list(table["代码"]) == ["600519", "000333"]
    assert pool.ACTION_COLUMN in dict(at.get("dataframe")[0].proto.button_click_widgets), \
        "移除列没注册成按钮列（on_click 不会被调用）"
    heading = _pool_heading(at)
    assert f"当前信号池（{len(pool.current(path))} 只）" in heading, \
        "没说当前池子有多少只（§3.4 A）"
    tip = heading.split('class="qd-help-tip">', 1)[1]
    assert "立即生效" in tip, "没说改动立即生效"
    assert "立即生效" not in _texts(at), "那句话又常驻在页面上了"
    assert "universe.local.yaml" not in _texts(at) + heading, \
        "改动写进哪个文件是实现细节，正常状态的页面上不写（2026-09-05）"


def test_clicking_remove_rewrites_the_config_and_toasts(tmp_path):
    path = _config(tmp_path, ("600519", "000333", "601318"))
    before = path.read_text(encoding="utf-8")
    at = _at(tmp_path)

    at = click_row_button(at, pool.ACTION_COLUMN, 1, pool.REMOVE_LABEL)

    assert not at.exception, at.exception
    assert load_settings(path).universe == ("600519", "601318")
    assert _outside_universe(path.read_text(encoding="utf-8")) == _outside_universe(before)
    toasts = [t.value for t in at.get("toast")]
    assert any("000333" in t for t in toasts), toasts
    assert list(_table(at)["代码"]) == ["600519", "601318"], "表格没刷新"


def test_clicking_remove_on_the_last_symbol_explains_instead_of_breaking(tmp_path):
    path = _config(tmp_path, ("600519",))
    before = path.read_bytes()
    at = _at(tmp_path)

    at = click_row_button(at, pool.ACTION_COLUMN, 0, pool.REMOVE_LABEL)

    assert not at.exception, at.exception
    assert path.read_bytes() == before
    assert "至少" in _errors(at), f"失败提示必须是留在页面上的 st.error：{_texts(at)}"


def test_a_stale_row_index_is_ignored_instead_of_crashing(tmp_path):
    path = _config(tmp_path, ("600519", "000333"))
    before = path.read_bytes()
    at = _at(tmp_path)

    at = click_row_button(at, pool.ACTION_COLUMN, 7, pool.REMOVE_LABEL)

    assert not at.exception, at.exception
    assert path.read_bytes() == before


def test_the_universe_page_survives_a_corrupt_cache_file(tmp_path):
    from quant.report import fmt

    _config(tmp_path, ("600519", "000333"))
    cache = tmp_path / "data" / "cache"
    cache.mkdir(parents=True)
    (cache / "600519.parquet").write_bytes("这不是 parquet".encode())
    at = _at(tmp_path)

    assert not at.exception, at.exception
    assert list(_table(at)["最新价"]) == [fmt.MISSING, fmt.MISSING]


def test_the_universe_page_survives_a_missing_config(tmp_path):
    at = _at(tmp_path)
    assert not at.exception, at.exception
    assert at.main.error, "读不到配置时必须明说"
    assert "settings.yaml" in _texts(at)


def test_the_add_box_only_fetches_the_pool_when_asked(tmp_path, fake_provider):
    _config(tmp_path, ("600519",))
    at = _at(tmp_path)

    assert fake_provider.calls == 0, "打开页面就联网拉了清单"
    assert at.button(key=pool.LOAD_BUTTON_KEY), "没有加载候选清单的按钮"

    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()

    assert not at.exception, at.exception
    assert fake_provider.calls == 1
    labels = at.selectbox(key=pool.PICK_KEY).options
    assert "000333 美的集团" in labels, labels
    assert "600519 贵州茅台" not in labels, "已在池中的标的不该再出现在候选里"
    assert any("2026-08-27" in t.value for t in at.get("toast")), [t.value for t in at.get("toast")]


def test_a_fetched_listing_is_kept_for_the_next_visit(tmp_path, fake_provider):
    _config(tmp_path, ("600519",))
    _at(tmp_path).button(key=pool.LOAD_BUTTON_KEY).click().run()

    at = _at(tmp_path)

    assert not at.exception, at.exception
    assert "000333 美的集团" in at.selectbox(key=pool.PICK_KEY).options, "换个窗口打开又要等 2–4 分钟"
    assert fake_provider.calls == 1


def test_a_local_listing_can_be_searched_right_away(tmp_path, fake_provider):
    _config(tmp_path, ("600519",))
    as_of = _save_listing(tmp_path)

    at = _at(tmp_path)

    assert not at.exception, at.exception
    assert at.selectbox(key=pool.PICK_KEY).options == ["000333 美的集团"]
    assert app_module("guide").POOL_AS_OF.format(day=as_of, n=1) in [c.value for c in at.main.caption]
    assert pool.LOAD_BUTTON_KEY not in [b.key for b in at.button], "清单是新的，没什么要更新的"
    assert fake_provider.calls == 0


def test_a_listing_older_than_a_week_still_works_and_offers_an_update(tmp_path, fake_provider):
    path = _config(tmp_path, ("600519",))
    as_of = _save_listing(tmp_path, days_old=40)

    at = _at(tmp_path)

    assert not at.exception, at.exception
    guide = app_module("guide")
    assert guide.POOL_AS_OF.format(day=as_of, n=1) in [c.value for c in at.main.caption]
    update = at.button(key=pool.LOAD_BUTTON_KEY)
    assert (update.label, update.proto.icon) == ("更新清单", ":material/refresh:")
    assert update.proto.help == guide.POOL_REFRESH_HELP
    assert sits_on_the_right(at, pool.LOAD_BUTTON_KEY)
    assert fake_provider.calls == 0, "没点「更新清单」就联网了"

    at = at.selectbox(key=pool.PICK_KEY).set_value("000333 美的集团").run()
    at = at.button(key=pool.ADD_BUTTON_KEY).click().run()
    assert load_settings(path).universe == ("600519", "000333"), "旧清单里的票加不进去"

    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()
    assert not at.exception, at.exception
    assert fake_provider.calls == 1
    assert "600036 招商银行" in at.selectbox(key=pool.PICK_KEY).options
    assert load_symbols(_listing_path(tmp_path))[1] == date(2026, 8, 27)


def test_an_update_that_fails_says_why_and_keeps_the_old_listing(tmp_path, fake_provider):
    _config(tmp_path, ("600519",))
    _save_listing(tmp_path, days_old=40)
    fake_provider.fail_with = OSError("baostock login failed: 网络不可达")

    at = _at(tmp_path).button(key=pool.LOAD_BUTTON_KEY).click().run()

    assert not at.exception, at.exception
    said = _notices(at)
    assert "网络不可达" in said and "仍用旧的" in said, said
    assert at.selectbox(key=pool.PICK_KEY).options == ["000333 美的集团"]


@pytest.mark.parametrize("days_old", [None, 40])
def test_the_listing_is_not_fetched_while_a_job_is_running(tmp_path, fake_provider, days_old):
    _config(tmp_path, ("600519",))
    if days_old is not None:
        _save_listing(tmp_path, days_old=days_old)
    runs = tmp_path / "output" / "runs"
    (runs / "logs").mkdir(parents=True)
    log = runs / "logs" / "market_scan_x.log"
    log.write_text("login success!\n", encoding="utf-8")
    (runs / "market_scan.json").write_text(json.dumps({
        "script": "market_scan", "run_id": "market_scan_x", "pid": os.getpid(),
        "argv": [sys.executable, "-u", "scripts/run_market_scan.py"], "log_path": str(log),
        "started_at": datetime.now().isoformat(timespec="seconds"), "status": "running",
        "exit_code": None, "finished_at": None}), encoding="utf-8")

    button = _at(tmp_path).button(key=pool.LOAD_BUTTON_KEY)

    assert button.disabled is True, "数据源只认一个登录，这时候拉清单会把扫描挤掉"
    assert "全市场扫描" in button.proto.help and "正在运行" in button.proto.help, button.proto.help


def test_the_load_button_says_how_long_it_may_take_on_hover(tmp_path, fake_provider):
    _config(tmp_path, ("600519",))
    at = _at(tmp_path)
    guide = app_module("guide")
    button = at.button(key=pool.LOAD_BUTTON_KEY)
    assert (button.label, button.proto.icon) == ("加载可选标的清单", ":material/download:")
    assert button.proto.help == guide.POOL_LOAD_HINT and guide.FACTS["pool_fetch"] in button.proto.help
    assert "候选清单 =" not in _texts(at), "那三行灰字又常驻在页面上了"
    assert sits_on_the_right(at, pool.LOAD_BUTTON_KEY)


def test_the_add_button_sits_at_the_right_end_of_the_search_row(tmp_path, fake_provider):
    _config(tmp_path, ("600519",))
    at = _at(tmp_path)
    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()
    assert not at.exception, at.exception
    row = element_path(at, pool.ADD_BUTTON_KEY)[-1]
    assert [e.key for e in row.children.values()] == [pool.PICK_KEY, pool.ADD_BUTTON_KEY]
    flex = row.proto.flex_container
    assert flex.direction == flex.Direction.HORIZONTAL and flex.align == flex.Align.ALIGN_END, \
        "搜索框与按钮要底边对齐"
    assert sits_on_the_right(at, pool.ADD_BUTTON_KEY)
    # 按比例分的窄栏在窄屏上会把按钮挤成两行，所以外面不许有分栏。
    assert not [n for n in element_path(at, pool.ADD_BUTTON_KEY) if getattr(n, "type", "") == "column"]


def test_the_candidate_list_says_how_fresh_it_is_in_plain_sight(tmp_path, fake_provider):
    _config(tmp_path, ("600519",))
    at = _at(tmp_path)
    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()
    guide = app_module("guide")
    choices = len(at.selectbox(key=pool.PICK_KEY).options)
    assert guide.POOL_AS_OF.format(day="2026-08-27", n=choices) in [c.value for c in at.main.caption]
    assert at.selectbox(key=pool.PICK_KEY).proto.help == guide.POOL_PICK_HELP
    assert "不再列出" not in _texts(at)


def test_a_corrupt_local_listing_is_named_instead_of_silently_refetching(tmp_path,
                                                                        fake_provider):
    _config(tmp_path, ("600519",))
    _save_listing(tmp_path)
    path = _listing_path(tmp_path)
    path.write_bytes(path.read_bytes()[:20])

    at = _at(tmp_path)

    assert not at.exception, at.exception
    assert "symbols.parquet" in _texts(at), _texts(at)
    assert fake_provider.calls == 0

    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()

    assert not at.exception, at.exception
    assert "symbols.parquet" not in _texts(at), "重拉一份之后，坏文件应该已经换掉了"
    assert "000333 美的集团" in at.selectbox(key=pool.PICK_KEY).options


def test_the_listing_is_not_refetched_on_every_interaction(tmp_path, fake_provider):
    _config(tmp_path, ("600519",))
    at = _at(tmp_path)
    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()
    assert fake_provider.calls == 1

    at.run()
    at.run()

    assert fake_provider.calls == 1, "清单被反复重拉"


def test_picking_a_symbol_and_adding_it_writes_the_config(tmp_path, fake_provider):
    path = _config(tmp_path, ("600519",))
    before = path.read_text(encoding="utf-8")
    at = _at(tmp_path)
    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()

    at = at.selectbox(key=pool.PICK_KEY).set_value("000333 美的集团").run()
    at = at.button(key=pool.ADD_BUTTON_KEY).click().run()

    assert not at.exception, at.exception
    assert load_settings(path).universe == ("600519", "000333")
    assert _outside_universe(path.read_text(encoding="utf-8")) == _outside_universe(before)
    assert any("000333" in t.value for t in at.get("toast")), \
        [t.value for t in at.get("toast")]
    assert list(_table(at)["代码"]) == ["600519", "000333"], "表格没刷新"


def test_the_page_degrades_to_read_only_when_the_pool_cannot_be_fetched(tmp_path,
                                                                       fake_provider):
    _config(tmp_path, ("600519", "000333"))
    fake_provider.fail_with = OSError("baostock login failed: 网络不可达")
    at = _at(tmp_path)

    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()

    assert not at.exception, at.exception
    said = _notices(at)
    assert "网络不可达" in said, f"没把真实原因说出来: {said}"
    assert pool.PICK_KEY not in [s.key for s in at.selectbox], \
        "拉不到清单时不该渲染候选下拉框（一个空下拉框等于假装还能选）"
    assert list(_table(at)["代码"]) == ["600519", "000333"], "表格该照常显示"

    fake_provider.fail_with = None
    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()
    assert "601318 中国平安" in at.selectbox(key=pool.PICK_KEY).options, "再点一次应该能重试"
    assert _notices(at) == ""


def _scan_csv(tmp_path: Path, rows: str) -> Path:
    path = tmp_path / "output" / "scan" / "2026-08-27.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SCAN_HEADER + rows, encoding="utf-8")
    return path


def test_the_scan_table_gets_a_plus_button_per_row(tmp_path):
    _config(tmp_path, ("600519",))
    _scan_csv(tmp_path,
              "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n"
              "2026-08-27,600519,贵州茅台,ma_cross,1600.0,1.2,3400000000,1.8\n")
    at = _at(tmp_path, SIGNALS_PAGE)

    assert not at.exception, at.exception
    table = _table(at)
    assert list(table[pool.ADD_COLUMN]) == [pool.ADD_LABEL, pool.IN_POOL_LABEL], \
        "已在池中的行必须显示禁用态文案，不能给个能点的 ＋"


def test_clicking_plus_in_the_scan_table_adds_the_symbol(tmp_path):
    path = _config(tmp_path, ("600519",))
    _scan_csv(tmp_path,
              "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n")
    at = _at(tmp_path, SIGNALS_PAGE)

    at = click_row_button(at, pool.ADD_COLUMN, 0, pool.ADD_LABEL)

    assert not at.exception, at.exception
    assert load_settings(path).universe == ("600519", "000333")
    assert any("000333" in t.value for t in at.get("toast")), \
        [t.value for t in at.get("toast")]


def test_clicking_the_already_in_pool_cell_changes_nothing(tmp_path):
    path = _config(tmp_path, ("600519",))
    _scan_csv(tmp_path,
              "2026-08-27,600519,贵州茅台,ma_cross,1600.0,1.2,3400000000,1.8\n")
    before = path.read_bytes()
    at = _at(tmp_path, SIGNALS_PAGE)

    at = click_row_button(at, pool.ADD_COLUMN, 0, pool.IN_POOL_LABEL)

    assert not at.exception, at.exception
    assert path.read_bytes() == before
    assert "已在" in _texts(at), _texts(at)


def test_the_scan_table_still_renders_without_a_config(tmp_path):
    _scan_csv(tmp_path,
              "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n")
    at = _at(tmp_path, SIGNALS_PAGE)

    assert not at.exception, at.exception
    table = _table(at)
    assert list(table["symbol"]) == ["000333"]
    assert pool.ADD_COLUMN not in table.columns


def _break_the_write_check(monkeypatch) -> None:
    from quant import config_edit

    def boom(path):
        raise yaml.YAMLError("写下去的配置读回来是坏的")

    # 要换 config_edit 里的这个名字：换 quant.config.load_settings 对它无效，还会把读取一起弄坏，
    # 测到的就成了「读不到配置」。
    monkeypatch.setattr(config_edit, "load_settings", boom)


def test_remove_reports_the_rollback_instead_of_crashing_the_page(tmp_path, monkeypatch):
    path = _config(tmp_path, ("600519", "000333"))
    before = path.read_bytes()
    at = _at(tmp_path)
    _break_the_write_check(monkeypatch)

    at = click_row_button(at, pool.ACTION_COLUMN, 1, pool.REMOVE_LABEL)

    assert not at.exception, at.exception
    assert path.read_bytes() == before, "复核失败必须回滚成原文件"
    assert "回滚" in _errors(at), f"失败提示必须是留在页面上的 st.error：{_texts(at)}"


def test_the_scan_plus_reports_the_rollback_instead_of_crashing_the_page(tmp_path,
                                                                        monkeypatch):
    path = _config(tmp_path, ("600519",))
    _scan_csv(tmp_path,
              "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n")
    before = path.read_bytes()
    at = _at(tmp_path, SIGNALS_PAGE)
    _break_the_write_check(monkeypatch)

    at = click_row_button(at, pool.ADD_COLUMN, 0, pool.ADD_LABEL)

    assert not at.exception, at.exception
    assert path.read_bytes() == before
    assert "回滚" in _errors(at), f"失败提示必须是留在页面上的 st.error：{_texts(at)}"


def test_the_add_box_reports_the_rollback_instead_of_crashing_the_page(tmp_path,
                                                                      fake_provider,
                                                                      monkeypatch):
    path = _config(tmp_path, ("600519",))
    before = path.read_bytes()
    at = _at(tmp_path)
    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()
    at = at.selectbox(key=pool.PICK_KEY).set_value("000333 美的集团").run()
    _break_the_write_check(monkeypatch)

    at = at.button(key=pool.ADD_BUTTON_KEY).click().run()

    assert not at.exception, at.exception
    assert path.read_bytes() == before
    assert "回滚" in _errors(at), f"失败提示必须是留在页面上的 st.error：{_texts(at)}"


def _sha256(path: Path) -> str:
    import hashlib
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _local(path: Path) -> Path:
    from quant.config import local_universe_path
    return local_universe_path(path)


def test_removing_a_symbol_leaves_settings_yaml_byte_identical(tmp_path):
    path = _config(tmp_path, ("600519", "000333", "601318"))
    before = _sha256(path)
    at = _at(tmp_path)

    at = click_row_button(at, pool.ACTION_COLUMN, 1, pool.REMOVE_LABEL)

    assert not at.exception, at.exception
    assert _sha256(path) == before, "改池子却动了受版本控制的 config/settings.yaml"
    assert _local(path).exists(), "没有写本地覆盖文件"
    assert load_settings(path).universe == ("600519", "601318")


def test_adding_from_the_scan_table_leaves_settings_yaml_byte_identical(tmp_path):
    path = _config(tmp_path, ("600519",))
    _scan_csv(tmp_path,
              "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n")
    before = _sha256(path)
    at = _at(tmp_path, SIGNALS_PAGE)

    at = click_row_button(at, pool.ADD_COLUMN, 0, pool.ADD_LABEL)

    assert not at.exception, at.exception
    assert _sha256(path) == before
    assert load_settings(path).universe == ("600519", "000333")
    assert "000333" in _local(path).read_text(encoding="utf-8")


def test_adding_from_the_search_box_leaves_settings_yaml_byte_identical(tmp_path,
                                                                       fake_provider):
    path = _config(tmp_path, ("600519",))
    before = _sha256(path)
    at = _at(tmp_path)
    at = at.button(key=pool.LOAD_BUTTON_KEY).click().run()

    at = at.selectbox(key=pool.PICK_KEY).set_value("000333 美的集团").run()
    at = at.button(key=pool.ADD_BUTTON_KEY).click().run()

    assert not at.exception, at.exception
    assert _sha256(path) == before
    assert load_settings(path).universe == ("600519", "000333")


def test_the_page_shows_your_own_pool_without_naming_any_file(tmp_path):
    path = _config(tmp_path, ("600519",))
    pool.add("000333", config_path=path, allowed={"000333"})
    at = _at(tmp_path)

    assert not at.exception, at.exception
    text = _texts(at) + _pool_heading(at)
    assert "universe.local.yaml" not in text and "settings.yaml" not in text, text
    assert "默认池子" not in text, "已经是自己的池子了，别再说它是默认池子"
    assert "qd-section-pill" not in _pool_heading(at), "自己的池子，小标题旁不该有小标签"
    assert list(_table(at)["代码"]) == ["600519", "000333"]


def test_the_page_says_the_pool_is_the_default_when_there_is_no_local_file(tmp_path):
    _config(tmp_path, ("600519", "000333"))
    at = _at(tmp_path)

    assert not at.exception, at.exception
    heading = _pool_heading(at)
    pill = heading.split('class="qd-section-pill">', 1)[1]
    assert ">默认池子<" in pill and "qd-pill-idle" in pill, heading
    assert 'title="' in pill and "还没改过" in pill, heading
    assert "**" not in pill, "悬停提示是纯文字，星号会原样显示"
    assert "默认池子" not in _texts(at), "那句话又常驻在页面上了"
    assert "settings.yaml" not in _texts(at) + heading


def test_a_broken_local_file_degrades_the_page_and_names_it(tmp_path):
    path = _config(tmp_path, ("600519",))
    _local(path).write_text("universe: []\n", encoding="utf-8")
    at = _at(tmp_path)

    assert not at.exception, at.exception
    text = _errors(at)
    assert "universe.local.yaml" in text, f"没指名坏的是哪个文件：{text}"
    assert "删除" in text, f"没给出路（删掉它就回到默认池子）：{text}"
    assert not at.get("dataframe"), \
        f"坏本地文件时还画了池子表格（画的必然是默认池子）：{list(_table(at)['代码'])}"


REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")


def test_the_reference_documents_how_to_use_the_signal_pool():
    assert "信号池" in REFERENCE, "参考手册没提到信号池页"
    heading = [ln for ln in REFERENCE.splitlines()
               if ln.startswith("###") and "信号池" in ln]
    assert heading, "参考手册没有「信号池」这一节的标题"
    for point in (
        "＋",
        "− 移除",
        guide_fact("pool_fetch"),
        "至少留 1 只",
        "逐字节",
        "回滚",
    ):
        assert point in REFERENCE, f"参考手册的信号池一节没交代「{point}」"


def guide_fact(key: str) -> str:
    import importlib.util as _il
    spec = _il.spec_from_file_location("qd_guide_pool", ROOT / "app" / "guide.py")
    mod = _il.module_from_spec(spec)
    sys.modules["qd_guide_pool"] = mod
    spec.loader.exec_module(mod)
    return mod.FACTS[key]


def _multi(at, label: str):
    return next(m for m in at.get("multiselect") if m.label == label)


def test_the_scan_table_offers_a_strategy_filter_when_there_is_more_than_one(tmp_path):
    _config(tmp_path, ("600519",))
    _scan_csv(tmp_path,
              "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n"
              "2026-08-27,600036,招商银行,donchian,38.0,0.9,2200000000,1.6\n")
    at = _at(tmp_path, SIGNALS_PAGE)
    assert not at.exception, at.exception
    assert _multi(at, "按策略筛"), "多策略时应有筛选控件"
    assert _multi(at, "按策略筛").proto.placeholder == "不限", \
        "不给的话浏览器里显示的是出厂的英文 Choose options"

    one = tmp_path / "output" / "scan" / "2026-08-28.csv"
    one.write_text(SCAN_HEADER + "2026-08-28,000333,美的集团,ma_cross,72.5,3.1,1.2e9,2.4\n",
                   encoding="utf-8")
    at2 = _at(tmp_path, SIGNALS_PAGE)
    assert [m for m in at2.get("multiselect") if m.label == "按策略筛"] == [], \
        "只有一个策略时不该出这个控件"


def test_the_title_reports_how_many_rows_are_on_screen(tmp_path):
    _config(tmp_path, ("600519",))
    _scan_csv(tmp_path,
              "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n"
              "2026-08-27,600036,招商银行,donchian,38.0,0.9,2200000000,1.6\n")
    at = _at(tmp_path, SIGNALS_PAGE)
    blob = " ".join(e.proto.body for e in at.get("html"))
    assert "报出 2 只，共 2 条信号" in blob, blob[:400]


def test_filtering_keeps_the_table_and_the_plus_buttons_on_the_same_rows(tmp_path):
    cfg = _config(tmp_path, ("600519",))
    _scan_csv(tmp_path,
              "2026-08-27,000333,美的集团,ma_cross,72.5,3.1,1200000000,2.4\n"
              "2026-08-27,600036,招商银行,donchian,38.0,0.9,2200000000,1.6\n"
              "2026-08-27,601318,中国平安,donchian,45.0,1.5,1800000000,2.1\n")
    at = _at(tmp_path, SIGNALS_PAGE)
    _multi(at, "按策略筛").select("donchian").run()
    assert not at.exception, at.exception

    table = _table(at)
    assert list(table["symbol"]) == ["600036", "601318"], \
        f"筛选没生效: {list(table['symbol'])}"
    assert "筛出 2 / 3 只" in " ".join(e.proto.body for e in at.get("html"))

    # AppTest 不暴露 column_config 里的 args，只能真点一次：筛后第 0 行是 600036，筛前第 0 行是 000333。
    at = click_row_button(at, pool.ADD_COLUMN, 0, pool.ADD_LABEL)
    assert not at.exception, at.exception

    got = load_settings(cfg).universe
    assert "600036" in got, f"点了筛后第一行的 ＋，加进去的却不是它：{got}"
    assert "000333" not in got, "加错票了——按钮拿的是筛选前的行序"
