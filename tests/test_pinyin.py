import pytest

from quant.data.pinyin import initials

LETTERS = "ABCDEFGHJKLMNOPQRSTWXYZ"


@pytest.mark.parametrize("chars", ["啊芭擦搭蛾发噶哈击喀垃妈拿哦啪期然撒塌挖昔压匝",
                                   "澳怖错堕贰咐过祸骏阔络穆诺沤瀑群弱所唾误迅孕座"])
def test_the_first_and_last_common_character_of_every_letter(chars):
    assert "".join(initials(c)[0] for c in chars) == LETTERS


@pytest.mark.parametrize("name, letters", [
    ("贵州茅台", "GZMT"),
    ("泸州老窖", "LZLJ"),
    ("璞泰来", "PTL"),
    ("天齐锂业", "TQLY"),
    ("亍钴鑫煜濮衢骅翎齄", "CGXYPQHLZ"),  # 头尾两个是二级汉字的第一个和最后一个
    ("万科Ａ", "WKA"),
    ("TCL科技", "TCLKJ"),
    ("*ST 测试", "STCS"),
    ("𠮷利", "L"),
    ("", ""),
])
def test_initials_of_a_name(name, letters):
    assert initials(name) == (letters,)


@pytest.mark.parametrize("name, readings", [
    ("招商银行", {"ZSYH", "ZSYX"}),
    ("重庆啤酒", {"CQPJ", "ZQPJ"}),
    ("长江电力", {"CJDL", "ZJDL"}),
    ("厦门钨业", {"XMWY", "SMWY"}),
    ("东阿阿胶", {"DEEJ", "DAAJ", "DAEJ", "DEAJ"}),
])
def test_every_reading_of_a_polyphone_can_be_typed(name, readings):
    got = initials(name)
    assert set(got) == readings and len(got) == len(readings)


def test_the_usual_reading_in_company_names_comes_first():
    assert [initials(n)[0] for n in ("招商银行", "长城汽车", "西藏药业", "厦门象屿")] == [
        "ZSYH", "CCQC", "XZYY", "XMXY"]
