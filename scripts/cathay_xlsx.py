# -*- coding: utf-8 -*-
"""國泰投信官網「基金持股權重」Excel（PO 手動下載、存進 repo）的解析與備援讀取。

起因（2026-12-16）：國泰 cwapi 自 12-11 起對 GitHub Actions 與雲端一律回 Akamai 403，
00400A 持股停在 12-09。官網同一份資料可由一般瀏覽器下載成 Excel，PO 下載後放進
data/manual_pcf/<代號>_<YYYY-MM-DD>.xlsx。fetch_cathay 在 API 失敗時才讀，
且只採「資料日晚於目前快照」的檔案——同一份檔不會被當成每天都有抓到，
API 沒恢復、也沒有新檔時仍是 fetched=false，既有告警照常觸發。

只用標準函式庫（zipfile＋xml），不新增套件、不動 workflow。
解析失敗或任何核對不過 → ValueError，不採用該檔。
"""
import datetime
import hashlib
import os
import re
import zipfile
import xml.etree.ElementTree as ET
from decimal import Decimal, InvalidOperation

NS = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
FILE_RE = re.compile(r"(0[0-9]{3,5}[A-Z]?)_([0-9]{4}-[0-9]{2}-[0-9]{2})\.xlsx")


def _rows(raw):
    """xlsx bytes → 非空列（字串 list，依欄位 A..）。只讀第一張工作表。"""
    import io
    z = zipfile.ZipFile(io.BytesIO(raw))
    shared = []
    if "xl/sharedStrings.xml" in z.namelist():
        for si in ET.fromstring(z.read("xl/sharedStrings.xml")).findall("m:si", NS):
            shared.append("".join(t.text or "" for t in si.iter("{%s}t" % NS["m"])))
    sheet = ET.fromstring(z.read("xl/worksheets/sheet1.xml"))
    out = []
    for row in sheet.find("m:sheetData", NS).findall("m:row", NS):
        cells = {}
        for c in row.findall("m:c", NS):
            col = re.match(r"[A-Z]+", c.get("r", "")).group(0)
            idx = 0
            for ch in col:
                idx = idx * 26 + ord(ch) - 64
            v = c.find("m:v", NS)
            if c.get("t") == "s" and v is not None:
                val = shared[int(v.text)]
            elif c.get("t") == "inlineStr":
                val = "".join(t.text or "" for t in c.iter("{%s}t" % NS["m"]))
            else:
                val = v.text if v is not None else ""
            cells[idx - 1] = (val or "").strip()
        if any(cells.values()):
            out.append([cells.get(i, "") for i in range(max(cells) + 1)])
    return out


def _money(s):
    m = re.fullmatch(r"(?:NT\$|\(TWD\) \$ ?)(-?[0-9,]+)", s.replace("\u00a0", " ").strip())
    if not m:
        raise ValueError("金額格式不符：%r" % s)
    return int(m.group(1).replace(",", ""))


def parse(raw, code):
    """→ {data_date, holdings{code:{name,shares}}, nav_twd, stock_twd, sha256}；任何核對不過 → ValueError。"""
    rows = _rows(raw)
    if not rows or ("股票代號：%s" % code) not in rows[0][0].replace(" ", ""):
        raise ValueError("檔案不是 %s 的持股權重表" % code)
    m = len(rows) > 1 and re.fullmatch(r"([0-9]{4})/([0-9]{2})/([0-9]{2})基金持股權重", rows[1][0])
    if not m:
        raise ValueError("讀不到資料日")
    data_date = datetime.date(int(m.group(1)), int(m.group(2)), int(m.group(3))).isoformat()
    kv = {r[0]: r[1] for r in rows if len(r) >= 2 and r[0] in ("基金淨資產價值", "股票")}
    nav, stock_total = _money(kv.get("基金淨資產價值", "")), _money(kv.get("股票", ""))
    hdr = [i for i, r in enumerate(rows) if r[:4] == ["股票代號", "股票名稱", "股數", "持股權重"]]
    if len(hdr) != 1:
        raise ValueError("股票表頭缺漏或重複")
    holdings, wsum = {}, Decimal(0)
    for r in rows[hdr[0] + 1:]:
        if len(r) < 4 or not r[1]:
            break                                   # 下一區段（期貨／ETF／基金…）的標題列
        c = r[0].strip()
        if not re.fullmatch(r"[0-9]{4,6}[A-Z]?", c):
            raise ValueError("股票代號格式不符：%r" % c)
        if c in holdings:
            raise ValueError("股票代號重複：%s" % c)
        try:
            shares = int(r[2].replace(",", ""))
            w = Decimal(r[3].rstrip("%"))
        except (ValueError, InvalidOperation):
            raise ValueError("股數或權重格式不符：%r" % (r,))
        if shares <= 0 or not (0 <= w <= 100):
            raise ValueError("股數或權重超出範圍：%r" % (r,))
        # 中文名中間的排版空白（「信  驊」）去掉；英文名（「Lotes Co Ltd」）保留單一空白
        name = re.sub(r"(?<=[^\x00-\x7f])\s+(?=[^\x00-\x7f])", "", r[1])
        holdings[c] = {"name": re.sub(r"\s+", " ", name).strip(), "shares": shares}
        wsum += w
    if not holdings:
        raise ValueError("沒有股票持股")
    # 權重合計應等於「股票」占淨資產比（四捨五入到 0.01% 逐檔加總，容許 0.5 個百分點）
    expect = Decimal(stock_total) / Decimal(nav) * 100
    if abs(wsum - expect) > Decimal("0.5"):
        raise ValueError("權重合計 %s%% 與股票占淨資產 %.2f%% 不符" % (wsum, expect))
    return {"data_date": data_date, "holdings": holdings, "nav_twd": nav, "stock_twd": stock_total,
            "sha256": hashlib.sha256(raw).hexdigest()}


def latest_newer(dir_path, code, after_date):
    """dir_path 內 <code>_<日期>.xlsx 中，資料日嚴格晚於 after_date（ISO 字串或 None）的最新一份 → parse 結果＋path；沒有 → None。
    檔名日期須與檔內資料日一致；解析失敗的檔案略過並印原因。"""
    if not dir_path or not os.path.isdir(dir_path):
        return None
    cands = []
    for n in os.listdir(dir_path):
        m = FILE_RE.fullmatch(n)
        if m and m.group(1) == code and (after_date is None or m.group(2) > after_date):
            cands.append((m.group(2), n))
    for d, n in sorted(cands, reverse=True):
        p = os.path.join(dir_path, n)
        try:
            with open(p, "rb") as f:
                rec = parse(f.read(), code)
            if rec["data_date"] != d:
                raise ValueError("檔名日期 %s 與檔內資料日 %s 不符" % (d, rec["data_date"]))
        except (ValueError, KeyError, OSError, zipfile.BadZipFile, ET.ParseError) as e:
            print("[國泰-Excel] %s 不採用：%s" % (n, e))
            continue
        rec["path"] = p
        return rec
    return None
