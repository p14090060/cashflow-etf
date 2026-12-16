"""國泰官網持股權重 Excel 備援（scripts/cathay_xlsx.py、fetch_active_etf.fetch_cathay）測試。
fixtures/cathay/00400A_2026-12-15.xlsx 為 PO 2026-12-16 自國泰投信官網下載的原件（未改動），封網執行。"""
import io
import shutil
import socket
import sys
import zipfile
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
socket.socket.connect = lambda *a, **k: (_ for _ in ()).throw(OSError("network blocked by test"))
import cathay_xlsx as cx          # noqa: E402

F = ROOT / "tests" / "fixtures" / "cathay" / "00400A_2026-12-15.xlsx"
SHA = "2f79d32fc009f9248d06c6556918ade5bd2c3d9d23504a7a5f35a27837a9a3ee"


def raw():
    return F.read_bytes()


def _patch(old, new):
    """改 sharedStrings 裡的一段文字，模擬格式／內容被改過的檔案。"""
    src = zipfile.ZipFile(io.BytesIO(raw()))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in src.namelist():
            b = src.read(n)
            if n == "xl/sharedStrings.xml":
                assert old.encode() in b
                b = b.replace(old.encode(), new.encode(), 1)
            z.writestr(n, b)
    return buf.getvalue()


def test_fixture_is_original():
    assert cx.parse(raw(), "00400A")["sha256"] == SHA


def test_parse_real():
    r = cx.parse(raw(), "00400A")
    assert r["data_date"] == "2026-12-15"
    assert len(r["holdings"]) == 53
    assert r["holdings"]["2330"] == {"name": "台積電", "shares": 1378000}
    assert r["holdings"]["5274"] == {"name": "信驊", "shares": 76400}        # 名稱中間空白去掉
    assert r["holdings"]["2313"]["shares"] == 1107336                         # 非整張持股照原值
    assert r["holdings"]["3533"]["name"] == "Lotes Co Ltd"                     # 英文名保留空白
    assert r["holdings"]["6257"]["name"] == "Sigurd Microelectronics"
    assert r["holdings"]["3665"]["name"] == "貿聯-KY"
    assert r["nav_twd"] == 25455408407 and r["stock_twd"] == 22815093912


def test_parse_rejects_wrong_fund():
    with pytest.raises(ValueError):
        cx.parse(raw(), "00878")


@pytest.mark.parametrize("old,new", [
    ("2026/12/15基金持股權重", "基金持股權重"),          # 沒有資料日
    ("10.83%", "30.83%"),                                 # 權重合計與股票占比對不上
    ("1,378,000", "1,378,000張"),                         # 股數格式壞
    ("股數", "單位數"),                                   # 表頭不符
])
def test_parse_rejects_tampered(old, new):
    with pytest.raises(ValueError):
        cx.parse(_patch(old, new), "00400A")


def test_latest_newer(tmp_path):
    shutil.copy(F, tmp_path / "00400A_2026-12-15.xlsx")
    (tmp_path / "00400A_2026-12-16.xlsx").write_bytes(raw())   # 檔名日期與檔內資料日不符 → 略過
    (tmp_path / "00878_2026-12-17.xlsx").write_bytes(raw())    # 別檔
    r = cx.latest_newer(str(tmp_path), "00400A", "2026-12-09")
    assert r["data_date"] == "2026-12-15" and r["path"].endswith("00400A_2026-12-15.xlsx")
    assert cx.latest_newer(str(tmp_path), "00400A", "2026-12-15") is None   # 同日不算新
    assert cx.latest_newer(str(tmp_path / "nope"), "00400A", None) is None


def test_fetch_cathay_fallback(tmp_path, monkeypatch):
    import datetime
    import fetch_active_etf as fa
    shutil.copy(F, tmp_path / "00400A_2026-12-15.xlsx")
    monkeypatch.setattr(fa, "CATHAY_MANUAL_DIR", tmp_path)
    monkeypatch.setattr(fa, "_cathay_get", lambda *a, **k: (_ for _ in ()).throw(OSError("HTTP Error 403: Forbidden")))
    monkeypatch.setattr(fa.time, "sleep", lambda s: None)
    snap = {"etfs": {"00400A": {"data_date": "2026-12-09", "holdings": {}}}}
    monkeypatch.setattr(fa, "load_json", lambda p, default=None: snap)
    out = fa.fetch_cathay(datetime.date(2026, 12, 16))
    assert out["00400A"]["data_date"] == "2026-12-15" and len(out["00400A"]["holdings"]) == 53
    assert out["00400A"]["issuer"] == "國泰"
    # 快照已是 12-15 → 同一份檔不再採用，維持「沒抓到」（告警照常）
    snap["etfs"]["00400A"]["data_date"] = "2026-12-15"
    assert fa.fetch_cathay(datetime.date(2026, 12, 17)) == {}
    # 回補（specific）不讀備援
    snap["etfs"]["00400A"]["data_date"] = "2026-12-09"
    assert fa.fetch_cathay(datetime.date(2026, 12, 12), specific=True) == {}
