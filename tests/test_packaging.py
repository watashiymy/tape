from __future__ import annotations

import re
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
PYPROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
README = (ROOT / "README.md").read_text(encoding="utf-8")
REFERENCE = (ROOT / "docs" / "reference.md").read_text(encoding="utf-8")


def _requirements() -> dict[str, str]:
    proj = PYPROJECT["project"]
    specs = list(proj["dependencies"])
    for extra in proj.get("optional-dependencies", {}).values():
        specs.extend(extra)
    out = {}
    for spec in specs:
        name = spec.split(">")[0].split("<")[0].split("=")[0].split("[")[0].strip()
        out[name.lower()] = spec
    return out


def test_the_version_matches_the_readme_title():
    version = PYPROJECT["project"]["version"]
    first_line = README.splitlines()[0]
    assert f"v{version}" in first_line, \
        f"pyproject 写 {version}，而 README 首行是 {first_line!r}——两者必须一致"


@pytest.mark.parametrize("package", sorted(_requirements()))
def test_every_dependency_has_both_bounds(package):
    spec = _requirements().get(package)
    assert spec, f"{package} 不在任何依赖列表里"
    assert ">=" in spec, f"{package} 没有下界：{spec}"
    assert "<" in spec, f"{package} 没有上界：{spec}"


def test_openpyxl_is_declared_because_the_export_path_needs_it():
    reqs = _requirements()
    assert "openpyxl" in reqs, "openpyxl 没被声明，而导出 Excel 必须有它"
    dev = [s.lower() for s in PYPROJECT["project"]["optional-dependencies"]["dev"]]
    assert any(s.startswith("openpyxl") for s in dev), \
        "dev 里必须含 openpyxl：少了它 tests/test_journal_export.py 等 8 项直接红"

    msg = (ROOT / "src" / "quant" / "journal" / "export.py").read_text(encoding="utf-8")
    assert "已写进 pyproject.toml 的依赖" not in msg, \
        "报错文案又在宣称它是主依赖了——它是可选依赖（extra: excel）"


def test_the_docs_never_hardcode_a_test_count():
    bad = [ln.strip() for ln in (README + "\n" + REFERENCE).splitlines()
           if re.search(r"\d[\d,]*\s*(passed|failed)", ln)]
    assert not bad, (
        "文档里写死了通过条数，下一批用例就会让它过期——改成不带数目的说法：\n"
        + "\n".join(bad))


def test_the_two_small_numbers_the_reference_does_quote_are_true():
    # 排除本文件：要数的字样就写在下面这段代码里，不排除会多数一个。
    here = Path(__file__).resolve()
    sources = [q.read_text(encoding="utf-8") for q in (ROOT / "tests").glob("test_*.py")
               if q.resolve() != here]

    skips = sum(s.count("pytest.skip(") for s in sources)
    assert skips == 1, (
        f"条件跳过现在有 {skips} 条，而参考手册写着「1 skipped」——"
        f"要么改参考手册，要么想清楚新增那条为什么要跳过")

    import ast
    marked = 0
    for q in (ROOT / "tests").glob("test_*.py"):
        if q.resolve() == here:
            continue
        tree = ast.parse(q.read_text(encoding="utf-8"))
        module_marked = any(
            isinstance(n, ast.Assign)
            and any(getattr(tg, "id", "") == "pytestmark" for tg in n.targets)
            and "network" in ast.unparse(n.value)
            for n in tree.body)
        for n in ast.walk(tree):
            if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef)) \
                    and n.name.startswith("test_"):
                decorated = any("network" in ast.unparse(d) for d in n.decorator_list)
                marked += bool(module_marked or decorated)
    assert marked == 6, (
        f"联网用例现在有 {marked} 项，而参考手册写着「6 deselected」")


def test_no_upper_bound_excludes_the_version_actually_installed():
    import importlib.metadata as md

    from packaging.requirements import Requirement
    from packaging.specifiers import SpecifierSet

    for spec in _requirements().values():
        req = Requirement(spec)
        try:
            installed = md.version(req.name)
        except md.PackageNotFoundError:
            continue
        assert SpecifierSet(str(req.specifier)).contains(installed, prereleases=True), \
            (f"{req.name} 本机装的是 {installed}，却不满足 pyproject 的 {req.specifier}"
             f"——照 README 装一遍会把实测环境改掉")


def test_the_quickstart_section_pointers_all_resolve():
    quickstart = REFERENCE[REFERENCE.index("## 5 分钟上手"):REFERENCE.index("## 1. 安装")]
    refs = sorted(set(re.findall(r"§(\d+)", quickstart)))
    assert refs, "导航块里一个指针都没有？"
    for n in refs:
        assert re.search(rf"^## {n}\. ", REFERENCE, re.M), \
            f"「5 分钟上手」指向 §{n}，但参考手册里没有 `## {n}.` 这一节"


def test_the_readme_points_at_the_reference_manual():
    assert "docs/reference.md" in README, "README 没有指向参考手册 docs/reference.md"
