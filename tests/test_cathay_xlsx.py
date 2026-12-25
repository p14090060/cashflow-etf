"""國泰官網持股權重 Excel 備援（scripts/cathay_xlsx.py、fetch_active_etf.fetch_cathay_manual）測試。
fixtures/cathay/00400A_2026-12-15.xlsx 為 PO 2026-12-16 自國泰投信官網下載的原件（未改動），封網執行。"""
import datetime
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


D = datetime.date


def test_any_filename_uses_content_date(tmp_path):
    (tmp_path / "基金持股權重 (1).xlsx").write_bytes(raw())
    (tmp_path / "README.md").write_text("x")
    good, issues = cx.scan(str(tmp_path), "00400A", D(2026, 12, 25))
    assert [r["data_date"] for r in good] == ["2026-12-15"] and issues == []


def test_scan_reports_bad_files_and_keeps_good(tmp_path):
    shutil.copy(F, tmp_path / "00400A_2026-12-15.xlsx")
    (tmp_path / "a.xlsx").write_bytes(b"not a zip")
    (tmp_path / "b.xls").write_bytes(b"old")
    (tmp_path / "c.xlsx").write_bytes(_patch("2026/12/15基金持股權重", "2027/01/05基金持股權重"))   # 未來
    (tmp_path / "d.xlsx").write_bytes(_patch("00400A", "00878"))                                     # 別檔
    good, issues = cx.scan(str(tmp_path), "00400A", D(2026, 12, 25))
    assert [r["data_date"] for r in good] == ["2026-12-15"]
    assert [x[0] for x in issues] == list("abcd")


def test_reason_is_truncated(tmp_path):
    (tmp_path / "a.xlsx").write_bytes(_patch("1,378,000", "9" * 9000 + "x"))
    assert len(cx.scan(str(tmp_path), "00400A", D(2026, 12, 25))[1][0]) < 300


def test_same_day_conflict_not_adopted(tmp_path):
    (tmp_path / "a.xlsx").write_bytes(raw())
    (tmp_path / "b.xlsx").write_bytes(raw())
    assert len(cx.scan(str(tmp_path), "00400A", D(2026, 12, 25))[0]) == 1        # 重複上傳同一份：沒事
    (tmp_path / "b.xlsx").write_bytes(_patch("1,378,000", "1,379,000"))
    good, issues = cx.scan(str(tmp_path), "00400A", D(2026, 12, 25))
    assert good == [] and "內容不同" in issues[0]


def test_fetch_manual_never_connects(tmp_path, monkeypatch):
    import fetch_active_etf as fa
    monkeypatch.setattr(fa, "CATHAY_MANUAL_DIR", tmp_path)
    monkeypatch.setattr(fa.urllib.request, "urlopen",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("不得連線國泰")))
    snap = {"etfs": {"00400A": {"data_date": "2026-12-09", "holdings": {}}}}
    monkeypatch.setattr(fa, "load_json", lambda p, default=None: snap)
    day = D(2026, 12, 16)
    assert fa.fetch_cathay_manual(day) == {}                    # 沒有上傳檔
    shutil.copy(F, tmp_path / "x.xlsx")
    out = fa.fetch_cathay_manual(day)["00400A"]
    assert out["data_date"] == "2026-12-15" and len(out["holdings"]) == 53 and out["issuer"] == "國泰"
    assert fa.fetch_cathay_manual(day, specific=True) == {}
    snap["etfs"]["00400A"]["data_date"] = "2026-12-15"
    assert fa.fetch_cathay_manual(day) == {}                    # 同一份不重複採用
    assert "cathaysite" not in Path(fa.__file__).read_text(encoding="utf-8")
