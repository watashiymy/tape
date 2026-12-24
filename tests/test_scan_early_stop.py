import pytest

from quant.data.baostock_provider import SourceUnavailable
from quant.runner import failure
from tests.test_run_market_scan import run_market_scan as scan

DOWN = SourceUnavailable("10002007", "网络接收错误")


def _reason(errors):
    return scan.stop_early_reason(errors, done=len(errors), total=3000)


def test_a_few_bad_symbols_do_not_stop_the_scan():
    assert _reason([]) is None
    assert _reason([ValueError("无可用数据")] * (scan.MAX_FAILURES_IN_A_ROW - 1)) is None
    assert _reason([DOWN]) is None


@pytest.mark.parametrize("errors", [[ValueError("无可用数据")] * scan.MAX_FAILURES_IN_A_ROW,
                                    [ValueError("无可用数据"), DOWN, DOWN]])
def test_a_long_streak_or_two_outages_stop_it_in_words_the_panel_understands(errors):
    text = failure.diagnose("\n" + _reason(errors) + "\n", 1).text
    assert text.startswith(f"连续 {len(errors)} 只股票取不到数据"), text


def test_an_outage_is_not_retried_again_by_the_scan():
    class Service:
        calls = 0

        def get_bars(self, *args):
            self.calls += 1
            raise DOWN

    service = Service()
    with pytest.raises(SourceUnavailable):
        scan.fetch_with_retry(service, "600519", None, None)
    assert service.calls == 1
