"""抓到頁面卻解不出持股時要留下頁面特徵（只寫 log，不改採用結果）。全離線。

背景：00990A（12-07、12-11、12-23、12-25）與 00407A（12-25）偶發抓空，
原本的 log 只說「解不到」，分不出暫時回空、被擋或改版。
"""
import contextlib
import datetime
import io
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import fetch_active_etf as F  # noqa: E402

DAY = datetime.date(2026, 12, 25)
KGI_OK = (ROOT / "docs/incidents/00407A/raw/kgi_J024_latest.html").read_text(encoding="utf-8")
YUANTA_OK = ('<div>交易日期: <br class="d-lg-none">2026/12/24</div><script>window.__NUXT__=(function(a){'
             'return {StockWeights:[{code:"2330",weights:1,name:"台積電",qty:5000}]}}("x"));</script>')


def run(monkeypatch, fn, page):
    monkeypatch.setattr(F.time, "sleep", lambda s: None)
    monkeypatch.setattr(F.urllib.request, "urlopen", lambda *a, **k: io.BytesIO(page.encode("utf-8")))
    buf = io.StringIO()
    with contextlib.redirect_stdout(buf):
        out = fn(DAY)
    return out, buf.getvalue()


@pytest.mark.parametrize("fn,tag", [(F.fetch_yuanta, "元大"), (F.fetch_kgi, "凱基")])
@pytest.mark.parametrize("page", ["", "<html><script>secret()</script><body>系統維護中</body></html>"])
def test_unparsable_page_logs_features_and_is_not_adopted(monkeypatch, fn, tag, page):
    out, log = run(monkeypatch, fn, page)
    assert out == {}
    assert f"[{tag}] 頁面特徵：{len(page)} 字元" in log
    assert "secret" not in log
    if page:
        assert "系統維護中" in log


def test_long_page_text_is_truncated(monkeypatch):
    _, log = run(monkeypatch, F.fetch_yuanta, "<p>" + "字" * 5000 + "</p>")
    assert log.count("字" * 200) == 1 and "字" * 201 not in log


@pytest.mark.parametrize("fn,page,code,n", [
    (F.fetch_yuanta, YUANTA_OK, "00990A", 1), (F.fetch_kgi, KGI_OK, "00407A", 50)])
def test_normal_page_unchanged(monkeypatch, fn, page, code, n):
    out, log = run(monkeypatch, fn, page)
    assert len(out[code]["holdings"]) == n
    assert "頁面特徵" not in log
