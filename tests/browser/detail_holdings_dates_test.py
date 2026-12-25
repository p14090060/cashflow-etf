"""Detail 持股分頁日期提示（與 flow.js D1～D3 同一套語意）。

執行方式同其他 browser 測試（http 8765、Chrome remote debugging 9223）。
- 最上方＝資料日＋本期狀態，與持股異動頁 flowMeta 一字不差（共用 flowStatus）
- fetched:false：「本次未取得新資料」，不推測原因、不說無異動
- flow_to 晚於 data_date：中性並列日期，不說無異動
- 條件互斥；金額換算日 YYYY-MM-DD
- 舊快取 flow.js（沒有 _flowYmd）配新 detail.js：持股分頁不得掛掉
"""
import sys, json, re
src = open('tests/browser/detail_ui_test.py', encoding='utf-8').read()
exec(src.split("# ── T2 開啟 0050")[0])   # 載入頁面、helper、T0

ev("clearInterval(_pollTimer); true")
ev("new Promise(r=>{const t=Date.now();const i=setInterval(()=>{if(_flowStatus==='ok'||Date.now()-t>15000){clearInterval(i);r(1)}},100)})", True)
codes = ev("Object.keys(_flowData.etfs).filter(k=>ETFS.some(e=>e.code===k)).sort()")

def detail(code):
    ev("openDetail(%s); detailTab('holdings'); true" % json.dumps(code)); wait_ms(150)
    r = ev("""(()=>{const p=document.querySelector('[data-pane=holdings]'); if(!p) return null;
      const rows={}; p.querySelectorAll('.dt-row').forEach(x=>{const k=x.firstElementChild&&x.firstElementChild.textContent.trim(); if(k) rows[k]=x.lastElementChild.textContent.trim()});
      return {st:(p.querySelector('.dt-flow-st')||{}).textContent||null, notes:[...p.querySelectorAll('.dt-note')].map(x=>x.textContent.trim()), rows:rows, btn:!!p.querySelector('.gs-flow-btn')}})()""")
    ev("closeDetail(); true"); wait_ms(80)
    return r
def flowhead(code):
    ev("Router.openFlow(%s); true" % json.dumps(code)); wait_ms(250)
    ev("flowSelect(%s); true" % json.dumps(code)); wait_ms(80)
    t = ev("[document.getElementById('flowMeta').textContent, document.getElementById('flowSpan').textContent, document.getElementById('flowBuyLb').textContent]")
    ev("history.back(); true"); wait_ms(250)
    return t

CHG, NOCHG, MISS, D1 = '本期有異動', '無異動', '本次未取得新資料', '早於異動比較區間'

rows = ev("Object.fromEntries(Object.entries(_flowData.etfs).map(([k,e])=>[k,{data_date:e.data_date,flow_from:e.flow_from,flow_to:e.flow_to,price_date:e.price_date,fetched:e.fetched,advanced:e.advanced,reason:e.reason,last_change_date:e.last_change_date}]))")
dv = {c: detail(c) for c in codes}
if '--dump' in sys.argv:
    for c in codes: print('DUMP', c, json.dumps(dv[c], ensure_ascii=False))
bad_sem, bad_fmt = {}, {}
for c in codes:
    d = dv[c]; r = rows[c]
    if not d['st'] or (r['fetched'] is False) != (MISS in d['st']) or (NOCHG in d['st'] and r['fetched'] is not True): bad_sem[c] = d['st']
    old = bool(r.get('flow_to') and r['flow_to'] < r['data_date'])
    if old != ('上次加碼／減碼' in d['rows']) or bool(r.get('flow_to')) != ('比較區間' in d['rows']): bad_sem[c] = d['rows']
    pd = d['rows'].get('金額換算日')
    if r.get('price_date') and (pd is None or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', pd)): bad_fmt[c] = pd
check('Detail 持股：%d 檔狀態／上次／比較區間與欄位一致' % len(codes), not bad_sem, bad_sem)
check('Detail 持股：金額換算日皆為 YYYY-MM-DD', not bad_fmt, bad_fmt)
same = [c for c in codes if not re.fullmatch(r'\d{5}D', c)][:12] + [c for c in ('00990A', '00993A') if c in codes]
bad_pair = {}
for c in same:
    m, sp, bl = flowhead(c); d = dv[c]
    if m != d['st'] or sp.replace('比較區間 ', '') != d['rows'].get('比較區間', '') or (bl == '上次加碼') != ('上次加碼／減碼' in d['rows']): bad_pair[c] = (m, sp, bl, d['st'], d['rows'])
check('入口一致：Detail 與持股異動頁的狀態、區間、「上次」相同（%d 檔）' % len(same), not bad_pair, bad_pair)

# ── 合成情境：借一檔真的主動式 ETF，暫時改它的 _flowData 欄位（不碰 JSON），測完還原
host = codes[0]
orig = ev("JSON.stringify(_flowData.etfs[%s])" % json.dumps(host))
BASE_E = {'name': '測試', 'issuer': '測試', 'holdings': 10, 'data_date': '2026-10-08', 'advanced': True, 'reason': 'ok', 'fetched': True, 'first_seen': '2026-09-01',
          'flow_from': '2026-10-07', 'flow_to': '2026-10-08', 'price_date': '20261008', 'no_price': [], 'scale_pct': None,
          'buy': 3e8, 'sell': -2e8, 'changed': 2, 'last_change_date': '2026-10-08',
          'flow': [{'code': '2330', 'name': '台積電', 'amount': 3e8}, {'code': '2317', 'name': '鴻海', 'amount': -2e8}]}
def synth(**kw):
    e = dict(BASE_E, **kw)
    for k in [k for k, v in e.items() if v is None and k in ('data_date', 'flow_from', 'flow_to', 'price_date')]: e.pop(k)
    ev("_flowData.etfs[%s] = %s; true" % (json.dumps(host), json.dumps(e, ensure_ascii=False)))
    return detail(host), e
ev("window.__u=_flowData.updated; _flowData.updated='2026-10-08 15:00'; true")
cases = [
    ('最新有異動', {}, lambda t, d: d['st'] == '持股資料 10/08・本期有異動' and '⚠' not in t and d['rows'].get('比較區間') == '10/07→10/08' and '加碼／減碼' in d['rows'] and d['rows'].get('金額換算日') == '2026-10-08'),
    ('抓取失敗', dict(fetched=False, flow_from='2026-10-01', flow_to='2026-10-02'), lambda t, d: d['st'] == '持股資料 10/08・本次未取得新資料' and NOCHG not in t and '上次加碼／減碼' in d['rows']),
    ('這輪沒出新的', dict(flow_from='2026-10-01', flow_to='2026-10-02', advanced=False, reason='not_updated'), lambda t, d: d['st'] == '持股資料 10/08・目前沒有新異動紀錄' and '上次加碼／減碼' in d['rows']),
    ('已確認無異動', dict(flow_from='2026-10-01', flow_to='2026-10-02', price_date='20261002'),
     lambda t, d: d['st'] == '持股資料 10/08・已更新，本期無異動' and '上次加碼／減碼' in d['rows'] and d['rows'].get('比較區間') == '10/01→10/02'),
    ('跨年區間', dict(flow_from='2025-12-31', flow_to='2026-01-02'), lambda t, d: d['rows'].get('比較區間') == '2025/12/31→2026/01/02'),
    ('初始無基準', dict(reason='no_basis', advanced=False, flow_from=None, flow_to=None, flow=[], buy=0, sell=0, first_seen='2026-10-08'), lambda t, d: '尚無法比較' in d['st'] and '比較區間' not in d['rows'] and NOCHG not in t),
    ('日期矛盾（D1）', dict(data_date='2026-10-07', advanced=False, reason='not_updated'), lambda t, d: '日期不一致' in d['st'] and D1 in t and NOCHG not in t + d['st']),
    ('缺 data_date', dict(data_date=None), lambda t, d: '持股資料日不明' in d['st'] and NOCHG not in d['st']),
    ('缺 flow_to／flow_from', dict(flow_to=None, flow_from=None, advanced=False, reason='not_updated'), lambda t, d: '待確認' in d['st'] and d['rows'].get('比較區間') == '日期不明'),
    ('缺 price_date', dict(price_date=None), lambda t, d: '金額換算日' not in d['rows']),
    ('非股票部位', dict(reason='not_applicable', advanced=False, flow_from=None, flow_to=None, flow=[], buy=0, sell=0, non_equity_changes={'to': '2026-10-07'}), lambda t, d: d['st'] == '官方資料 10/07・不適用股票持股異動' and '持股檔數' not in d['rows'] and '加碼／減碼' not in d['rows']),
]
for name, kw, ok in cases:
    d, e = synth(**kw); t = '　'.join(d['notes'])
    check('情境 %s' % name, d is not None and d['btn'] and ok(t, d), (d['st'], d['notes'], d['rows']))
ev("_flowData.updated=window.__u; true")
ev("_flowData.etfs[%s] = JSON.parse(%s); true" % (json.dumps(host), json.dumps(orig)))

# ── 快取混用：新 detail.js 配上沒有 _flowYmd 的舊 flow.js（git 73b83734 版本），持股分頁仍要畫得出來
OLD_FLOW = __import__('subprocess').run(['git', 'show', '73b8373417ab0fa292528b36eaff4473d998a1e0:js/flow.js'], capture_output=True).stdout
if OLD_FLOW and b'_flowYmd' not in OLD_FLOW:
    import base64
    cdp('Network.enable'); cdp('Network.setCacheDisabled', {'cacheDisabled': True})
    cdp('Fetch.enable', {'patterns': [{'urlPattern': '*js/flow.js*', 'requestStage': 'Request'}]})
    exc0 = len([e for e in events if e.get('method') == 'Runtime.exceptionThrown'])
    ws.send(json.dumps({'id': 99001, 'method': 'Page.navigate', 'params': {'url': BASE}}))
    t0 = time.time(); served = False
    while time.time() - t0 < 20 and not served:
        m = json.loads(ws.recv())
        if m.get('method') == 'Fetch.requestPaused':
            ws.send(json.dumps({'id': 99002, 'method': 'Fetch.fulfillRequest', 'params': {'requestId': m['params']['requestId'], 'responseCode': 200,
                    'responseHeaders': [{'name': 'Content-Type', 'value': 'application/javascript'}], 'body': base64.b64encode(OLD_FLOW).decode()}}))
            served = True
        else:
            events.append(m)
    cdp('Fetch.disable')
    ev("new Promise(r=>{const t=Date.now();const i=setInterval(()=>{if((typeof ETFS!=='undefined'&&ETFS.length>0&&_flowStatus==='ok')||Date.now()-t>30000){clearInterval(i);r(1)}},200)})", True)
    ev("clearInterval(_pollTimer); true")
    has = ev("typeof _flowYmd")
    c = '00403A' if '00403A' in codes else codes[0]
    d = detail(c)
    exc = [e for e in events[exc0:] if e.get('method') == 'Runtime.exceptionThrown']
    check('快取混用（舊 flow.js 無 _flowYmd）：Detail 持股分頁正常、退回原始日期、無例外', served and has == 'undefined' and d is not None and d['btn']
          and d['rows'].get('金額換算日') == rows[c]['price_date'] and not exc, (served, has, d and d['rows'].get('金額換算日'), len(exc)))
    events[:] = [e for e in events if not (e.get('method') == 'Runtime.exceptionThrown' and e in exc)]
else:
    print('   SKIP 快取混用：取不到舊版 flow.js')

exc = [e for e in events if e.get('method') == 'Runtime.exceptionThrown']
for e in exc: print('   EXC:', e['params']['exceptionDetails'].get('text'))
check('no uncaught exceptions', len(exc) == 0, len(exc))
fails = [r for r in results if not r[1]]
print('\nTOTAL %d  PASS %d  FAIL %d' % (len(results), len(results) - len(fails), len(fails)))
ws.close()
