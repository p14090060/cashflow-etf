"""CURATED 名稱＝官方簡稱。自訂簡稱會讓 SITCA 身分核對失敗，配息公告永遠讀不進來（identity_missing）。"""
import ast
import datetime
import json
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import official_frequency as of  # noqa: E402

SITCA = ROOT / "tests/fixtures/automatic_policy_recovery/sitca_202609.html"
TODAY = datetime.date(2026, 11, 2)
RENAMED = {"00713": "台灣高息低波", "00981A": "統一台股增長", "00403A": "統一台股升級50",
           "00878": "國泰永續高息", "00850": "元大ESG永續"}


def curated():
    tree = ast.parse((ROOT / "fetch_etf.py").read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and getattr(node.targets[0], "id", None) == "CURATED":
            return dict(ast.literal_eval(node.value))
    raise AssertionError("CURATED not found")


@pytest.fixture(scope="module")
def statement():
    st = of.parse_sitca(SITCA.read_bytes(), "202609", TODAY)
    return dict(st, url=of.SITCA_URL.format(ym="202609"), sha256="0" * 64)


def test_curated_names_equal_isin_short_names():
    pool = {r["code"]: r["name"] for r in json.loads((ROOT / "data/etf_pool_cache.json").read_text(encoding="utf-8"))}
    diff = {c: (n, pool[c]) for c, n in curated().items() if c in pool and n != pool[c]}
    assert diff == {}


@pytest.mark.parametrize("code", sorted(RENAMED))
def test_official_name_verifies_and_nickname_still_rejected(code, statement):
    assert of.sitca_policy(code, curated()[code], statement, TODAY)[0] == "verified"
    # 反向：身分核對沒有放寬，舊的自訂簡稱仍然不通過
    assert of.sitca_policy(code, RENAMED[code], statement, TODAY)[0] == "conflict"


def test_high_dividend_classification_unchanged():
    kws = ["高股息", "高息", "精選高息", "永續高息", "價值高息"]
    names = curated()
    for code, old in RENAMED.items():
        assert any(k in old for k in kws) == any(k in names[code] for k in kws)
