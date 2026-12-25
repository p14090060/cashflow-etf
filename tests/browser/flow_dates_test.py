"""持股異動日期與狀態（D1～D3、FS）：首屏 flowMeta／flowSpan／標籤與 flowTip／flowCover 依 active_flow.json 欄位如實呈現。

執行方式同其他 browser 測試（http 8765、Chrome remote debugging 9223）。
D1：flow_to 晚於 data_date 時，不得宣稱「無異動」。
D2：fetched:false 一律「本次未取得新資料」，不說無異動、不推測原因。
D3：金額換算日 price_date（YYYYMMDD）顯示為 YYYY-MM-DD。
FS：狀態在 ETF 名稱下方、比較區間在金額上方、舊異動標「上次」，手機首屏看得到，圖下方不重複。
"""
import sys, json, re
src = open('tests/browser/detail_ui_test.py', encoding='utf-8').read()
exec(src.split("# ── T2 開啟 0050")[0])   # 載入頁面、helper、T0

ev("clearInterval(_pollTimer); true")
ev("new Promise(r=>{const t=Date.now();const i=setInterval(()=>{if(_flowData||Date.now()-t>15000){clearInterval(i);r(1)}},100)})", True)
ev("switchPage('tools'); true"); wait_ms(200)
codes = ev("Object.keys(_flowData.etfs).sort()")
ev("openFlow(%s); true" % json.dumps(codes[0])); wait_ms(500)

def view(code):
    ev("flowSelect(%s); true" % json.dumps(code)); wait_ms(80)
    return ev("""(()=>{const g=i=>document.getElementById(i), t=i=>g(i).textContent, r=i=>g(i).getBoundingClientRect();
      return {meta:t('flowMeta'), span:g('flowSpan').hidden?'':t('flowSpan'), bl:t('flowBuyLb'), sl:t('flowSellLb'), tip:t('flowTip'), cover:t('flowCover'),
        cells:document.querySelectorAll('#treemap .tm-cell').length, order:r('flowSelName').bottom<=r('flowMeta').top+1 && r('flowMeta').bottom<=r('flowBuy').top}})()""")

CHG, NOCHG, MISS, BASEL = '本期有異動', '已更新，本期無異動', '本次未取得新資料', '首次比對基準，尚無法比較'
rows = ev("Object.fromEntries(Object.entries(_flowData.etfs).map(([k,e])=>[k,{dd:e.data_date,ft:e.flow_to,pd:e.price_date,f:e.fetched,adv:e.advanced,n:(e.flow||[]).length,np:(e.no_price||[]).length}]))")
codes = [c for c in codes if not re.fullmatch(r'\d{5}D', c)]
views = {c: view(c) for c in codes}
if '--dump' in sys.argv:
    for c in codes: print('DUMP', c, json.dumps(views[c], ensure_ascii=False))
bad = {k: [] for k in ('miss', 'nochg', 'old', 'dup', 'price', 'cells', 'order')}
for c in codes:
    r, v = rows[c], views[c]
    has = r['n'] or r['np']
    if (r['f'] is False) != (MISS in v['meta']): bad['miss'].append((c, v['meta']))
    if (NOCHG in v['meta'] or '無異動' in v['meta']) and not (r['f'] is True and r['adv'] is True and (not r['ft'] or r['ft'] < r['dd'])): bad['nochg'].append((c, v['meta']))
    if bool(has and r['ft'] and r['ft'] < r['dd']) != (v['bl'] == '上次加碼' and v['sl'] == '上次減碼'): bad['old'].append((c, v))
    if bool(has) != bool(v['span']): bad['old'].append((c, v['span']))
    if '持股無異動' in v['tip'] or '未取得' in v['tip'] or '最新資料日' in v['cover']: bad['dup'].append((c, v))
    if re.search(r'\d{8}', v['cover']) or (r['pd'] and re.fullmatch(r'\d{8}', r['pd']) and '%s-%s-%s' % (r['pd'][:4], r['pd'][4:6], r['pd'][6:]) not in v['cover']): bad['price'].append((c, v['cover']))
    if r['n'] and not v['cells']: bad['cells'].append(c)
    if not v['order']: bad['order'].append(c)
for k, t in (('miss', 'D2 沒取得新資料才標「本次未取得新資料」，且不說無異動'), ('nochg', '「無異動」只在本輪投信有出新資料、且異動日早於資料日'),
             ('old', '「上次」標籤與比較區間和欄位一致'), ('dup', '圖下方與封面不重複資料日／狀態'), ('price', 'D3 金額換算日皆為 YYYY-MM-DD'),
             ('cells', '有 flow 的檔 treemap 照常畫出'), ('order', '順序：名稱 → 狀態 → 金額')):
    check('正式資料 %d 檔：%s' % (len(codes), t), not bad[k], bad[k])

# ── 合成情境：直接塞進 _flowData（不碰 JSON 檔）
UPD = ev("_flowData.updated"); ev("_flowData.updated='2026-10-08 15:00'; true")
FLOW = [{'code': '2330', 'name': '台積電', 'amount': 3e8}, {'code': '2317', 'name': '鴻海', 'amount': -2e8}]
BASE_E = {'name': '測試', 'issuer': '測試', 'holdings': 10, 'data_date': '2026-10-08', 'advanced': True, 'reason': 'ok', 'fetched': True,
          'first_seen': '2026-09-01', 'anomaly': None, 'flow_from': '2026-10-07', 'flow_to': '2026-10-08', 'price_date': '20261008', 'no_price': [], 'scale_pct': None,
          'buy': 3e8, 'sell': -2e8, 'changed': 2, 'flow': FLOW}
OLD = dict(flow_from='2026-10-01', flow_to='2026-10-02', price_date='20261002')
NONE = dict(flow_from=None, flow_to=None, price_date=None, flow=[], buy=0, sell=0, changed=0)
def synth(upd='2026-10-08 15:00', **kw):
    ev("_flowData.updated=%s; _flowData.etfs['ZZ99A'] = %s; true" % (json.dumps(upd), json.dumps(dict(BASE_E, **kw), ensure_ascii=False)))
    return view('ZZ99A')
def case(name, want_meta, want_span, old, extra=lambda v: True, **kw):
    v = synth(**kw)
    check('情境 ' + name, v['meta'] == want_meta and v['span'] == want_span and (v['bl'], v['sl']) == (('上次加碼', '上次減碼') if old else ('加碼', '減碼')) and extra(v), v)
case('最新有異動', '持股資料 10/08・' + CHG, '比較區間 10/07→10/08', False, lambda v: v['cells'] == 2 and v['tip'] == '')
case('同一份資料下一輪（not_updated）仍是本期有異動', '持股資料 10/08・' + CHG, '比較區間 10/07→10/08', False, advanced=False, reason='not_updated')
case('已確認無異動', '持股資料 10/08・' + NOCHG, '比較區間 10/01→10/02', True, **OLD)
case('沒取得新資料＋手上那份無異動：不說無異動', '持股資料 10/08・' + MISS, '比較區間 10/01→10/02', True, fetched=False, **OLD)
case('沒取得新資料＋手上那份有異動', '持股資料 10/08・' + MISS, '比較區間 10/07→10/08', False, fetched=False)
case('初始無基準', '持股資料 10/08・' + BASEL, '', False, lambda v: '沒有前一份' in ev("document.getElementById('treemap').textContent"), advanced=False, reason='no_basis', first_seen='2026-10-08', **NONE)
case('初始無基準、同一份資料下一輪變 not_updated：仍不說無異動', '持股資料 10/08・' + BASEL, '', False, advanced=False, reason='not_updated', first_seen='2026-10-08', **NONE)
case('這輪投信沒出新的：不說已更新、不說無異動', '持股資料 10/08・目前沒有新異動紀錄', '比較區間 10/01→10/02', True, advanced=False, reason='not_updated', **OLD)
case('這輪沒出新的、從無異動紀錄', '持股資料 10/08・目前沒有新異動紀錄', '', False, lambda v: '持股與前一份相同' not in ev("document.getElementById('treemap').textContent"), advanced=False, reason='not_updated', **NONE)
case('中途重建基準、仍有上次紀錄：照畫上次、不矛盾', '持股資料 10/08・剛重建比對基準，尚無法比較', '比較區間 10/01→10/02', True, lambda v: v['cells'] == 2, advanced=False, reason='no_basis', **OLD)
case('比較過但從未異動', '持股資料 10/08・' + NOCHG, '', False, lambda v: '持股與前一份相同' in ev("document.getElementById('treemap').textContent"), **NONE)
case('日期不一致（D1）', '持股資料 10/07・日期不一致，本期狀態待確認', '比較區間 10/07→10/08', False, lambda v: '早於異動比較區間（2026-10-07 → 2026-10-08）' in v['tip'], data_date='2026-10-07', advanced=False, reason='not_updated')
case('缺資料日', '持股資料日不明・本期狀態待確認', '比較區間 10/07→10/08', False, data_date=None)
case('缺比較起日', '持股資料 10/08・' + CHG, '比較區間日期不明', False, flow_from=None)
case('fetched 欄位缺漏', '持股資料 10/08・本期狀態待確認', '比較區間 10/01→10/02', True, fetched=None, **OLD)
case('異動自檢有問題（anomaly）', '持股資料 10/08・本期狀態待確認', '比較區間 10/01→10/02', True, anomaly='x', **OLD)
case('未知 reason', '持股資料 10/08・本期狀態待確認', '比較區間 10/01→10/02', True, reason='new_reason', **OLD)
case('跨年區間', '持股資料 01/04・' + CHG, '比較區間 2026/12/31→2027/01/04', False, upd='2027-01-04 15:00', data_date='2027-01-04', flow_from='2026-12-31', flow_to='2027-01-04')
case('新年看去年的異動', '持股資料 01/05・' + NOCHG, '比較區間 2026/12/29→2026/12/30', True, upd='2027-01-05 15:00', data_date='2027-01-05', flow_from='2026-12-29', flow_to='2026-12-30')
case('資料日仍是去年', '持股資料 2026/12/31・' + CHG, '比較區間 2026/12/30→2026/12/31', False, upd='2027-01-02 09:00', data_date='2026-12-31', flow_from='2026-12-30', flow_to='2026-12-31')
case('全海外：有異動但無金額', '持股資料 10/08・' + CHG, '比較區間 10/07→10/08', False, lambda v: ev("document.getElementById('flowBuy').textContent") == '—', flow=[], buy=0, sell=0, changed=0, no_price=[{'code': 'NVDA US', 'name': 'NVIDIA', 'delta_shares': 5}])
v = synth(price_date='2026-10-08')
check('情境 price_date 已是 YYYY-MM-DD：原樣顯示', '2026-10-08 收盤價' in v['cover'], v)
# 切到債券部位再切回：不殘留上一檔的區間／「上次」
synth(**OLD)
na = ev("(()=>{_flowRenderNonEquity(document.getElementById('treemap'), {name:'債',issuer:'復華',fetched:true}, {as_of:'2026-10-08'}); const g=i=>document.getElementById(i); return {hid:g('flowSpan').hidden, b:g('flowBuyLb').textContent, m:g('flowMeta').textContent}})()")
check('非股票部位：不顯示比較區間、不標「上次」', na == {'hid': True, 'b': '加碼', 'm': '官方持股為期貨、債券與基金部位'}, na)
ne = ev("flowStatus({fetched:false,reason:'not_applicable',data_date:'2026-09-01',non_equity_changes:{to:'2026-10-07'}}, '2026-10-08 15:00')")
check('非股票部位狀態：用官方部位日期、不說無異動', ne['line'] == '官方資料 10/07・本次未取得新資料，不適用股票持股異動' and ne['kind'] == 'na', ne)

# ── 手機首屏 390×844：狀態、區間、金額都在畫面內
cdp('Emulation.setDeviceMetricsOverride', {'width': 390, 'height': 844, 'deviceScaleFactor': 1, 'mobile': True}); wait_ms(300)
synth(**OLD)
b = ev("(()=>{document.getElementById('flowQBtn'); return ['flowMeta','flowSpan','flowBuy','flowSell'].map(i=>{const r=document.getElementById(i).getBoundingClientRect(); return [r.top, r.bottom, r.right]})})()")
check('手機 390×844 首屏：狀態／比較區間／金額都在畫面內、不超出右緣', all(t > 0 and bt < 844 and r <= 390 for t, bt, r in b), b)
cdp('Emulation.clearDeviceMetricsOverride')
ev("_flowData.updated=%s; delete _flowData.etfs['ZZ99A']; true" % json.dumps(UPD))

exc = [e for e in events if e.get('method') == 'Runtime.exceptionThrown']
for e in exc: print('   EXC:', e['params']['exceptionDetails'].get('text'))
check('no uncaught exceptions', len(exc) == 0, len(exc))
fails = [r for r in results if not r[1]]
print('\nTOTAL %d  PASS %d  FAIL %d' % (len(results), len(results) - len(fails), len(fails)))
ws.close()
