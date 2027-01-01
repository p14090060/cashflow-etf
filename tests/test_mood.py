"""首頁標語：行情分段與狀態、每日輪替、天氣判讀與時效（mood.js／mood-weather.js 純函式，node 離線執行）。"""
import datetime as D
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
pytestmark = pytest.mark.skipif(not shutil.which("node"), reason="需要 node")
NODE = r"""
const fs = require('fs'), vm = require('vm');
const ctx = {console}; vm.createContext(ctx);
for (const f of ['trading-calendar', 'mood', 'mood-weather']) vm.runInContext(fs.readFileSync(process.argv[1] + '/js/' + f + '.js', 'utf8'), ctx);
const jobs = JSON.parse(fs.readFileSync(0, 'utf8'));
process.stdout.write(JSON.stringify(jobs.map(([f, ...a]) => { ctx.a = a; const r = vm.runInContext(f + '(...a)', ctx); return r === undefined ? null : r; })));
"""


def js(jobs):
    p = subprocess.run(["node", "-e", NODE, str(ROOT)], input=json.dumps(jobs), capture_output=True, text=True, check=True)
    return json.loads(p.stdout)


def mk(pct=0.5, day="2026-12-28", hm="10:50", **kw):
    return dict({"price": 38000.0, "change_pct": pct, "change_pt": pct * 380, "quote_date": day, "mis_time": hm, "close_confirmed": False}, **kw)


def now(day="2026-12-28", hm="11:00"):
    return {"ymd": day, "min": int(hm[:2]) * 60 + int(hm[3:])}


def ms(iso):
    return int(D.datetime.fromisoformat(iso + "+08:00").timestamp() * 1000)


def trading_days():
    t = (ROOT / "js/trading-calendar.js").read_text(encoding="utf-8")
    days = json.loads(re.search(r"days:\s*(\{[^}]*\})", t).group(1))
    d, out = D.date(2026, 1, 1), []
    while d.year < 2028:
        n = days.get(d.isoformat())
        if d.weekday() < 5 and (n is None or re.search("開始交易|最後交易", n)):
            out.append(d.isoformat())
        d += D.timedelta(1)
    return out


BANDS = json.loads(subprocess.run(["node", "-e", "const vm=require('vm'),fs=require('fs');const c={};vm.createContext(c);vm.runInContext(fs.readFileSync(process.argv[1],'utf8')+';this.o=JSON.stringify([MOOD_BANDS,MOOD_STATES,MOOD_DAYS.map(d=>d.lines),MOOD_WEEKEND.lines])',c);process.stdout.write(c.o)",
                                   str(ROOT / "js/mood.js")], capture_output=True, text=True).stdout or "[[],{},[],[]]") if shutil.which("node") else [[], {}, [], []]


def test_band_edges():
    cases = [(4.08, "surge"), (1.0, "surge"), (0.99, "up"), (0.3, "up"), (0.29, "flat"), (0, "flat"), (-0.3, "flat"), (-0.31, "down"),
             (-1.0, "down"), (-1.01, "drop"), (-9.9, "drop")]
    got = js([["moodState", mk(p), now(), "trading"] for p, _ in cases])
    assert [g["id"] for g in got] == [w for _, w in cases]


def test_copy_count_unique_and_banned_words():
    lines = [l for b in BANDS[0] for l in b["lines"]]
    assert all(len(b["lines"]) == 11 for b in BANDS[0]) and len(lines) == 55
    assert len({a for a, _ in lines}) == 55 and len({b for _, b in lines}) == 55
    states = [x for s in BANDS[1].values() for x in s["lines"] + [s["sub"]]]
    closed = [x for d in BANDS[2] for x in d] + BANDS[3]
    assert len(set(closed)) == len(closed) and len(BANDS[3]) == 11
    states += closed
    wx = re.findall(r"'(台北[^']*)'", (ROOT / "js/mood-weather.js").read_text(encoding="utf-8"))
    text = "\n".join([x for l in lines for x in l] + states + wx)
    # 買賣指示、資金推論、預測、因果
    for w in ("買", "賣", "進場", "出場", "加碼", "減碼", "撿", "便宜", "機會", "上車", "觀望", "建議", "資金", "水位", "流出", "流入",
              "即將", "明天", "會漲", "會跌", "反彈", "因為", "所以", "因此", "影響", "帶動", "導致"):
        hits = [x for x in text.split("\n") if w in x and x != "心情受影響很正常，先照顧好自己"]
        assert not hits, (w, hits)
    assert not [w for w in ("今天", "今日", "當日", "最近交易日") if w in text]      # 首頁既有規則 D5／D6


def test_same_day_stable_and_adjacent_trading_days_differ():
    td = trading_days()
    assert "2027-02-01" in td and td[td.index("2027-02-01") + 1] == "2027-02-11"       # 春節
    for pct in (2, 0.5, 0, -0.5, -2):
        got = js([["moodView", mk(pct, d), now(d), "trading", None] for d in td])
        assert all(a["title"] != b["title"] and a["sub"] != b["sub"] for a, b in zip(got, got[1:]))
        assert len({g["title"] for g in got}) == 11
    a = js([["moodView", mk(0.5, hm="09:10"), now(hm="09:15"), "trading", None], ["moodView", mk(0.9, hm="13:20"), now(hm="13:25"), "trading", None],
            ["moodView", mk(0.5, close_confirmed=True, mis_time=None), now(hm="23:50"), "trading", None]])
    assert a[0]["title"] == a[1]["title"] == a[2]["title"]                             # 同日同分段不變
    assert js([["moodView", mk(-0.5), now(), "trading", None]])[0]["title"] != a[0]["title"]


def test_preopen_and_stale_do_not_repeat_on_adjacent_trading_days():
    td = trading_days()
    prev = mk(1, "2025-12-31", None, close_confirmed=True)
    for hm in ("08:30", "09:01"):
        got = js([["moodView", prev, now(d, hm), "trading", None] for d in td])
        assert all(a["title"] != b["title"] for a, b in zip(got, got[1:]))


def test_one_percent_wording_true_at_edge():
    sub = [l[1] for l in BANDS[0][0]["lines"] if "1%" in l[1]]
    assert sub and all("達 1% 以上" in s for s in sub)                 # 門檻含 1.00%


def test_not_today_never_uses_bands():
    prev = dict(day="2026-12-24", hm=None, close_confirmed=True)
    cases = [
        (mk(2.06, **prev), now("2026-12-25"), "holiday", "holiday"), (mk(2.06, **prev), now("2026-12-26"), "weekend", "holiday"),
        (mk(2.06, **prev), now("2026-12-28", "08:59"), "trading", "preopen"), (mk(2.06, **prev), now("2026-12-28", "09:01"), "trading", "stale"),
        (mk(2.06, **prev), now("2026-12-28"), "unknown", "unknown"),
        (mk(hm="10:00"), now(hm="10:30"), "trading", "up"), (mk(hm="10:00"), now(hm="10:31"), "trading", "aged"),
        (mk(hm="13:25"), now(hm="22:00"), "trading", "up"), (mk(hm="10:00"), now(hm="22:00"), "trading", "aged"),
        (mk(hm=None), now(), "trading", "aged"), (mk(hm=None, close_confirmed=True), now(hm="15:10"), "trading", "up"),
        (mk(hm="12:00"), now(hm="11:00"), "trading", "aged"),
    ]
    got = js([["moodView", m, n, k, None] for m, n, k, _ in cases])
    assert [g["state"] for g in got] == [c[3] for c in cases]
    for g in got[:5]:
        assert "12/24 收盤" in g["sub"]
    assert "股市" in got[0]["title"] and "大盤" not in got[0]["title"] and "休市中" in got[0]["sub"]
    assert "還沒收到新行情" in got[3]["sub"] and "12/28 10:00" in got[6]["sub"]


def test_missing_is_not_flat():
    bad = [None, {}, mk(0, change_pct=None), mk(0, change_pt=None), mk(0, change_pct="0.5"), mk(0, price=0), mk(0, price=None),
           mk(0, day=None), mk(0, day="2026-02-30"), mk(0, day="2026-12-29")]
    got = js([["moodView", b, now(), "trading", None] for b in bad])
    assert {g["state"] for g in got} == {"missing"} and not any(g["ok"] for g in got) and all("不是平盤" in g["sub"] for g in got)
    h = js([["moodView", None, now("2026-12-25"), "holiday", None]])[0]
    assert h["state"] == "holiday" and "沒取得" in h["sub"] and "{d}" not in h["sub"]


def test_holiday_run_rotates():
    got = js([["moodView", mk(1, "2027-02-01", None, close_confirmed=True), now("2027-02-%02d" % d), "holiday", None] for d in range(2, 11)])
    assert all(a["title"] != b["title"] for a, b in zip(got, got[1:])) and all("02/01 收盤" in g["sub"] for g in got)


def test_every_closed_day_2026_2027():
    """兩年官方日曆每個休市日都跑：相鄰兩天不同句、節日對得到自己的句子、有天氣也不改主標。"""
    td, d, days = set(trading_days()), D.date(2026, 1, 1), []
    while d.year < 2028:
        if d.isoformat() not in td:
            days.append(d.isoformat())
        d += D.timedelta(1)
    kinds = js([["twDayKind", x] for x in days])
    assert set(kinds) == {"holiday", "weekend"}
    prev = mk(1, "2025-12-31", None, close_confirmed=True)
    wx = {"cls": "rain", "clause": "台北下著雨", "emoji": "🌧️"}
    got = {x: g for x, g in zip(days, js([["moodView", prev, now(x), k, wx] for x, k in zip(days, kinds)]))}
    for a, b in zip(days, days[1:]):
        if (D.date.fromisoformat(b) - D.date.fromisoformat(a)).days == 1:
            assert got[a]["title"] != got[b]["title"], (a, b)
    assert not [x for x in days if "台北" in got[x]["title"] or "休市中" not in got[x]["sub"]]      # 每天都有專屬句，沒有落到一般句
    want = {"2026-01-01": "新年第一天", "2027-01-01": "新年第一天", "2027-12-31": "跨年倒數", "2027-02-02": "年前|紅包袋", "2027-02-05": "紅包收好|年菜|走春|親戚|重播|瓜子|褲子",
            "2027-09-15": "月圓人團圓", "2027-10-11": "煙火", "2027-10-10": "煙火", "2027-06-09": "粽子", "2027-02-28": "和平紀念日", "2027-12-24": "聖誕|襪子"}
    for x, w in want.items():
        assert re.search(w, got[x]["title"]), (x, got[x]["title"])
    assert len({got[x]["title"] for x in days if x[:7] == "2027-02" and "02-04" <= x[5:] <= "02-10"}) == 7


def test_unknown_holiday_falls_back():
    g = js([["moodView", mk(1, "2028-01-03", None, close_confirmed=True), now("2028-01-05"), "holiday", None]])[0]
    assert g["title"].startswith("股市") and g["emoji"] == "🌙"


def test_weather_class():
    want = {"晴": "clear", "多雲": "cloudy", "陰": "overcast", "陰有雨": "rain", "多雲有陣雨": "rain", "晴有雷雨": "rain", "陰有靄": "haze", "多雲有靄": "haze",
            "多雲有霾": "haze", "陰有霧": "haze", "-99": None, "": None, "X": None, "晴有雷": None, "多雲有雪": None, None: None}
    assert js([["wxClass", k] for k in want]) == list(want.values())


def doc(weather="晴", temp="24.0", obs="2026-12-28T10:40:00+08:00", sid="466920"):
    return {"cwaopendata": {"dataset": {"Station": [{"StationId": "466910", "ObsTime": {"DateTime": obs}, "WeatherElement": {"Weather": "陰有雨", "AirTemperature": "9"}},
                                                    {"StationId": sid, "ObsTime": {"DateTime": obs}, "WeatherElement": {"Weather": weather, "AirTemperature": temp}}]}}}


def test_weather_pick_only_taipei_and_missing():
    got = js([["wxPick", x] for x in (doc(), doc(temp="-99"), doc(weather="-99"), doc(sid="1"), doc(obs="2026-12-28 10:40"), {}, None, {"cwaopendata": {"dataset": {"Station": {}}}})])
    assert got[0] == {"obs": "2026-12-28T10:40:00+08:00", "weather": "晴", "temp": 24} and got[1]["temp"] is None
    assert got[2:] == [None] * 6


def test_weather_age():
    d = {"obs": "2026-12-28T10:40:00+08:00", "weather": "晴", "temp": 24}
    got = js([["wxView", d, ms(t)] for t in ("2026-12-28T10:40:00", "2026-12-28T12:10:00", "2026-12-28T12:10:01", "2026-12-28T10:39:59")] + [["wxView", None, ms("2026-12-28T11:00:00")]])
    assert got[0]["line"] == "臺北 晴 24.0°C・12/28\u00a010:40\u00a0觀測" and got[1] and got[2:] == [None] * 3


def test_night_never_says_sun():
    for h in range(24):
        for day in range(1, 8):
            t = "2026-12-%02dT%02d:00:00" % (day, h)
            g = js([["wxView", {"obs": t + "+08:00", "weather": "晴", "temp": 20}, ms(t)]])[0] if h in (0, 6, 17, 23) else None
            if g:
                assert "陽光" not in g["clause"] and "太陽" not in g["clause"] and "藍" not in g["clause"]


def test_combination_independent_and_contrast():
    def wx(w):
        return js([["wxView", {"obs": "2026-12-28T10:40:00+08:00", "weather": w, "temp": 20}, ms("2026-12-28T11:00:00")]])[0]
    plain = {p: js([["moodView", mk(p), now(), "trading", None]])[0] for p in (2, 0.5, 0, -0.5, -2)}
    for w, contrast in (("晴", (-0.5, -2)), ("陰有雨", (2, 0.5)), ("陰", ()), ("多雲", ()), ("陰有靄", ())):
        x = wx(w)
        for p, base in plain.items():
            v = js([["moodView", mk(p), now(), "trading", x]])[0]
            assert v["title"] == x["clause"] + "，" + (base["title"].replace("大盤", "大盤卻", 1) if p in contrast else base["title"])
            assert v["sub"] == base["sub"] and v["state"] == base["state"]                # 天氣不改行情判斷
