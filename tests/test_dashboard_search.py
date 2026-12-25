from datetime import date
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from quant.config_edit import replace_universe_block
from quant.data.symbols import save_symbols
from tests.conftest import PAGE_URL_PATHS, copy_app, goto_page, make_bars

ROOT = Path(__file__).resolve().parent.parent
KEY = "stock_search"
CHART = "个股K线"
NAMES = {"600519": "贵州茅台", "600036": "招商银行", "000333": "美的集团", "000858": "五粮液"}


def _config(root: Path, *universe: str, text: str | None = None) -> None:
    path = root / "config" / "settings.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    real = (ROOT / "config" / "settings.yaml").read_text(encoding="utf-8")
    path.write_text(replace_universe_block(real, universe) if text is None else text, encoding="utf-8")


def _bars(root: Path, *symbols: str) -> Path:
    cache = root / "data" / "cache"
    cache.mkdir(parents=True, exist_ok=True)
    df = make_bars([{"date": d, "open": 10.0, "high": 11.0, "low": 9.5, "close": 10.0,
                     "volume": 1_000_000, "amount": 1e7} for d in pd.bdate_range("2026-01-05", periods=5)])
    for s in symbols:
        df.to_parquet(cache / f"{s}.parquet")
    return cache


def _listing(root: Path, names: dict[str, str]) -> Path:
    path = root / "data" / "symbols.parquet"
    save_symbols(pd.DataFrame(list(names.items()), columns=["symbol", "name"]), date(2026, 8, 26), path)
    return path


@pytest.fixture
def root(tmp_path) -> Path:
    _config(tmp_path, "600519", "600036")
    _bars(tmp_path, *NAMES)
    _listing(tmp_path, NAMES)
    return tmp_path


def _open(root: Path, page: str = "信号", **params) -> AppTest:
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    for k, v in params.items():
        at.query_params[k] = v
    at = goto_page(at, page)
    assert not at.exception, at.exception
    return at


def _box(at: AppTest):
    return at.sidebar.selectbox(key=KEY)


def _listed(at: AppTest) -> list[str]:
    return [o.rstrip() for o in _box(at).options]


def _pick(at: AppTest, symbol: str) -> AppTest:
    box = _box(at)
    at = box.set_value(next(o for o in box.options if o.startswith(symbol))).run()
    assert not at.exception, at.exception
    return at


def _htmls(at: AppTest) -> str:
    return "\n".join(b for e in at.main.get("html") if not (b := e.proto.body).startswith("<style>"))


def _charted(at: AppTest) -> list[str]:
    return [name for name in NAMES.values() if name in _htmls(at)]


def test_every_page_has_the_box_above_the_menu(root):
    at = AppTest.from_file(str(copy_app(root)), default_timeout=30).run()
    for page in PAGE_URL_PATHS:
        at = goto_page(at, page)
        assert not at.exception, (page, at.exception)
        top = next(iter(at.sidebar.children.values()))
        assert getattr(top, "key", None) == KEY, f"「{page}」页的侧栏最上面不是搜索框：{top}"
    assert (_box(at).label, _box(at).placeholder) == ("搜股票", "代码、名称或拼音首字母")
    assert _box(at).value is None


def test_a_stock_can_be_found_by_code_name_and_every_reading_of_its_initials(root):
    assert _listed(_open(root)) == ["600519 贵州茅台 GZMT", "600036 招商银行 ZSYH ZSYX",
                                    "000333 美的集团 MDJT", "000858 五粮液 WLY"]


def test_only_stocks_with_local_prices_are_listed_and_the_pool_comes_first(tmp_path):
    _config(tmp_path, "601318", "600036", "600519")
    cache = _bars(tmp_path, "600519", "000333", "600036", "sh.000300")
    (cache / "600036.meta.json").write_text("{}", encoding="utf-8")
    _listing(tmp_path, NAMES | {"601318": "中国平安"})
    assert [o[:6] for o in _listed(_open(tmp_path))] == ["600036", "600519", "000333"], \
        "601318 在信号池里但本地没有行情，000858 只在清单里"


def test_options_are_equally_long_so_a_short_name_is_not_ranked_first(root):
    assert len({len(o) for o in _box(_open(root)).options}) == 1


def test_a_stock_nobody_knows_the_name_of_is_listed_by_code(root):
    _bars(root, "600999")
    assert "600999" in _listed(_open(root))


@pytest.mark.parametrize("start", ["信号", CHART])
def test_picking_a_stock_opens_its_chart_and_empties_the_box(root, start):
    at = _pick(_open(root, start), "000333")
    assert f'class="qd-title">{CHART}<' in _htmls(at)
    assert at.query_params["symbol"] in ("000333", ["000333"]) and _charted(at) == ["美的集团"]
    assert _box(at).value is None
    assert _box(at).proto.set_value, "没有告诉浏览器清空，框里还留着上一只"

    at = _pick(at, "600036")
    assert at.query_params["symbol"] in ("600036", ["600036"]) and _charted(at) == ["招商银行"]


def test_a_search_leaves_the_day_of_an_earlier_trade_behind(root):
    at = _pick(_open(root, CHART, symbol="600519", day="2026-01-06"), "600036")
    assert at.query_params["symbol"] in ("600036", ["600036"]) and "day" not in at.query_params


def test_newly_downloaded_prices_and_changed_names_show_up_without_a_restart(root):
    at = _open(root)
    _bars(root, "600999")
    assert "600999" in _listed(at.run())
    _listing(root, NAMES | {"600999": "测试股份"})
    assert "600999 测试股份 CSGF" in _listed(at.run())


def test_a_broken_name_list_costs_the_names_and_says_nothing_in_the_sidebar(root):
    (root / "data" / "symbols.parquet").write_bytes(b"broken")
    at = _open(root)
    assert _listed(at) == ["600519", "600036", "000333", "000858"]
    assert not at.sidebar.warning


def test_a_broken_config_only_costs_the_order(root):
    _config(root, text="universe: [\n")
    assert [o[:6] for o in _listed(_open(root))] == sorted(NAMES)


def test_there_is_no_box_until_there_are_local_prices(tmp_path):
    at = _open(tmp_path)
    assert KEY not in [s.key for s in at.sidebar.selectbox]
    assert at.sidebar.get("page_link"), "菜单还得在"
