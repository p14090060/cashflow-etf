"""首頁標語＋臺北天氣（畫面、背景取用、節流、失敗退回）。執行方式同其他 browser 測試（http 8765、Chrome remote debugging 9223）。
時間、market.json、天氣檔都用固定假資料，不連外部來源；純規則另見 tests/test_mood.py。"""
import base64, json, os, sys
src = open('tests/browser/detail_ui_test.py', encoding='utf-8').read()
exec(src.split("def load_page():")[0])
OUT = os.environ.get('MOOD_OUT')
MARKET = json.load(open('data/market.json', encoding='utf-8'))
_script = [None]

def boot(at, market, wx, keep=False, save=False, hidden=False, storage=True, size=(390, 844), theme='dark', wait=2300, mfail=False):
    """at：台北時間；market：覆寫大盤欄位（None＝沒有大盤）；wx：dict 天氣欄位／'http500'／'hang'／'reject'／'badjson'"""
    m = dict(MARKET, market=None if market is None else dict(MARKET['market'], **market))
    day = at[:10]
    m.update(updated=day + ' ' + at[11:16], market_state='live', is_closed=False, is_holiday=False)
    if _script[0]: cdp('Page.removeScriptToEvaluateOnNewDocument', {'identifier': _script[0]})
    cdp('Emulation.setEmulatedMedia', {'features': [{'name': 'prefers-color-scheme', 'value': theme}]})
    cdp('Emulation.setDeviceMetricsOverride', {'width': size[0], 'height': size[1], 'deviceScaleFactor': 2 if size[0] < 500 else 1, 'mobile': size[0] < 500})
    js = """(()=>{ const T0=Date.parse(%s+'+08:00'), R=Date, t1=R.now(); window.__skew=0;
      const nowF=()=>T0+(R.now()-t1)+window.__skew;
      window.Date=new Proxy(R,{construct:(t,a)=>a.length?new t(...a):new t(nowF()), get:(t,k)=>k==='now'?nowF:Reflect.get(t,k), apply:()=>new R(nowF()).toString()});
      window.__wx=0; window.__wxAtPaint=null; const F=window.fetch, M=%s, W=%s;
      window.fetch=(u,o)=>{ u=String(u);
        if(u.includes('cwaopendata')){ window.__wx++; window.__wxOpt={cache:o.cache,credentials:o.credentials,ref:o.referrerPolicy,url:u}; window.__wxAtPaint=document.getElementById('moodText').textContent;
          if(W==='reject') return Promise.reject(new Error('net'));
          if(W==='http500') return Promise.resolve(new Response('x',{status:500}));
          if(W==='badjson') return Promise.resolve(new Response('<html>',{status:200}));
          if(W==='hang') return new Promise((_,j)=>o.signal.addEventListener('abort',()=>{window.__aborted=1;j(new Error('abort'))}));
          return Promise.resolve(new Response(JSON.stringify({cwaopendata:{dataset:{Station:[{StationId:'466920',ObsTime:{DateTime:W.obs},WeatherElement:{Weather:W.w,AirTemperature:W.t,Secret:'不該存'}}]}}}))); }
        if(u.includes('market.json')) return %s ? Promise.reject(new Error('m')) : Promise.resolve(new Response(JSON.stringify(M)));
        return F(u,o); };
      if(%s) Object.defineProperty(navigator,'connection',{value:{saveData:true},configurable:true});
      if(%s) Object.defineProperty(document,'visibilityState',{value:'hidden',configurable:true});
      if(!%s) Storage.prototype.setItem=()=>{throw new Error('blocked')};
      if(!%s) try{localStorage.removeItem('etfRadar.weather')}catch(e){}
    })()""" % (json.dumps(at), json.dumps(m, ensure_ascii=False), json.dumps(wx, ensure_ascii=False), *(json.dumps(x) for x in (mfail, save, hidden, storage, keep)))
    _script[0] = cdp('Page.addScriptToEvaluateOnNewDocument', {'source': js})['result']['identifier']
    cdp('Page.navigate', {'url': BASE}); time.sleep(.5)
    ev("new Promise(r=>{const t=performance.now();const i=setInterval(()=>{if(document.getElementById('moodText')&&document.getElementById('moodText').textContent!=='—'||performance.now()-t>8000){clearInterval(i);r(1)}},50)})", True)
    first = view(); wait_ms(wait)
    return first, view()

def view():
    return ev("""(()=>{const g=i=>document.getElementById(i), t=i=>g(i).textContent; return {title:t('moodText'), sub:t('moodSub'), idx:t('moodIdx'), cls:g('moodIdx').className,
      wx:g('moodWx').hidden?'':g('moodWx').textContent.replace(/\\u00a0/g,' '), emoji:t('moodEmoji'), n:window.__wx, rows:document.querySelectorAll('#waitItems > *').length,
      ov:document.documentElement.scrollWidth>innerWidth, bottom:document.querySelector('.mood-card').getBoundingClientRect().bottom, cache:localStorage.getItem('etfRadar.weather')}})()""")
def shot(name):
    if OUT: open(os.path.join(OUT, name + '.png'), 'wb').write(base64.b64decode(cdp('Page.captureScreenshot', {'format': 'png'})['result']['data']))

AT = '2026-12-28T11:00:00'
def mk(p, **kw): return dict(dict(price=38000.0, change_pct=p, change_pt=round(p * 380, 1), quote_date='2026-12-28', mis_time='10:50', close_confirmed=False, is_live=True), **kw)
PREV = dict(quote_date='2026-12-24', mis_time=None, close_confirmed=True, change_pct=2.06, change_pt=768.89)
def W(w, t='24.0', obs='2026-12-28T10:40:00+08:00'): return {'w': w, 't': t, 'obs': obs}

# ── 代表畫面：手機與桌面
for sz, tag in (((390, 844), 'm'), ((1280, 900), 'd')):
    for name, at, m, w in (('sun_drop', AT, mk(-1.8), W('晴')), ('rain_up', AT, mk(1.6), W('陰有雨', '17.2')),
                           ('holiday', '2026-12-25T13:00:00', PREV, W('陰', '17.5', '2026-12-25T12:40:00+08:00'))):
        a, b = boot(at, m, w, size=sz); shot('%s_%s' % (tag, name))
        if name == 'holiday': ok = '股市' in b['title'] and '大盤' not in b['title'] and '12/24 收盤' in b['sub'] and '・12/24 收盤' in b['idx']
        else: ok = '大盤卻' in b['title'] and b['title'].startswith('台北') and '・12/28 10:50' in b['idx'] and ('up' if m['change_pct'] > 0 else 'dn') in b['cls']
        check('%s %s：標語、行情時間、天氣時間各自正確，無水平溢出、在首屏內' % (tag, name), ok and '觀測・中央氣象署' in b['wx'] and b['wx'].startswith('臺北 ' + w['w']) and not b['ov'] and b['bottom'] < sz[1], b)
        check('%s %s：行情先出現，天氣才到背景取用' % (tag, name), a['n'] == 0 and a['wx'] == '' and '台北' not in a['title'] and a['rows'] > 0 and ev("window.__wxAtPaint") == a['title'] and b['n'] == 1, a)
boot(AT, mk(-0.6), W('多雲', '21.0'), theme='light'); shot('m_light')

# ── 取用方式與快取欄位
a, b = boot(AT, mk(0.5), W('多雲'))
c = json.loads(b['cache'])
check('只快取所需欄位', set(c) == {'try', 'data'} and set(c['data']) == {'obs', 'weather', 'temp'}, c)
o = ev("window.__wxOpt")
check('請求不帶 cookie／來源頁／位置，網址固定', o['credentials'] == 'omit' and o['ref'] == 'no-referrer' and o['cache'] == 'no-store' and '?' not in o['url'], o)
title = b['title']
_, r = boot('2026-12-28T11:20:00', mk(0.6, mis_time='11:10'), 'reject', keep=True)
check('一小時內重新整理：不再請求、沿用快取、標語不變', r['n'] == 0 and r['title'] == title and r['wx'], r)
ev("window.__skew=0; drawMood(); drawMood(); true")
check('定時重畫標語不變', view()['title'] == title)
_, r = boot('2026-12-28T12:01:00', mk(0.6, mis_time='11:52'), W('陰', obs='2026-12-28T11:50:00+08:00'), keep=True)
check('滿一小時才再請求一次並換成新觀測', r['n'] == 1 and '陰' in r['wx'] and '11:50' in r['wx'], r)

# ── 失敗、缺值、過期 → 純行情標語；失敗也節流
for name, w in (('HTTP 500', 'http500'), ('網路失敗', 'reject'), ('不是 JSON', 'badjson'), ('天氣缺值', W('-99')), ('沒見過的描述', W('下青蛙')),
                ('觀測超過 90 分鐘', W('晴', obs='2026-12-28T09:29:00+08:00')), ('觀測在未來', W('晴', obs='2026-12-28T11:30:00+08:00'))):
    a, b = boot(AT, mk(0.5), w)
    check('%s：只剩行情標語、市場資料照常' % name, b['n'] == 1 and b['wx'] == '' and b['title'] == a['title'] and b['title'].startswith('大盤') and b['rows'] > 0, b)
    _, r = boot('2026-12-28T11:30:00', mk(0.5, mis_time='11:20'), w, keep=True, wait=1900)
    check('%s：一小時內不重試' % name, r['n'] == 0, r['n'])
_, b = boot(AT, mk(0.5), W('晴', '-99'))
check('只有溫度缺值：照列天氣、不列溫度', b['wx'].startswith('臺北 晴・') and '-99' not in b['wx'], b['wx'])
ev("window.__skew=91*60e3; drawMood(); true"); v = view()
check('頁面開著直到觀測過期：天氣自動消失', v['wx'] == '' and '台北' not in v['title'], v)
a, b = boot(AT, mk(0.5), 'hang', wait=17500)
check('逾時 15 秒中止、退回行情標語', ev("window.__aborted") == 1 and b['title'] == a['title'], b)
for name, kw in (('省流量模式', dict(save=True)), ('背景分頁', dict(hidden=True)), ('無法存紀錄', dict(storage=False))):
    _, b = boot(AT, mk(0.5), W('晴'), **kw)
    check('%s：不請求天氣、行情照常' % name, b['n'] == 0 and b['title'].startswith('大盤') and b['rows'] > 0, b)

# ── 行情狀態
for name, at, m, want in (('缺大盤', AT, None, '不是平盤'), ('缺漲跌幅', AT, mk(0, change_pct=None), '不是平盤'), ('開盤後仍是前一交易日', '2026-12-28T09:01:00', PREV, '還沒收到新行情'),
                          ('開盤前', '2026-12-28T08:30:00', PREV, '09:00 開盤'), ('盤中停在很久以前', '2026-12-28T12:30:00', mk(3), '目前只收到 12/28 10:50')):
    a, _ = boot(at, m, 'reject', wait=100)
    check('%s：不進漲跌分段' % name, want in a['sub'] and (a['idx'] == '') == name.startswith('缺'), a)
a, b = boot(AT, mk(1), W('晴'), mfail=True)
check('市場資料載入失敗：寫明沒取得、不留白也不請求天氣', '不是平盤' in a['sub'] and b['n'] == 0, a)
# ── mood.js 沒載入、舊 HTML 缺節點：市場資料照常
boot(AT, mk(0.5), W('晴'))
for name, brk in (('mood.js 沒載入', "window.__mv=moodView; moodView=undefined"), ('舊 HTML 沒有天氣節點', "moodView=window.__mv; document.getElementById('moodWx').remove()"),
                  ('舊 HTML 沒有副句節點', "document.getElementById('moodSub').remove()")):
    ev(brk + "; document.getElementById('waitItems').innerHTML=''; fetchData(); true"); wait_ms(500)
    r = ev("({t:document.getElementById('moodText').textContent, rows:document.querySelectorAll('#waitItems > *').length, err:document.getElementById('dataError').hidden})")
    check('%s：排行照常顯示、不報資料載入失敗' % name, r['rows'] > 0 and r['err'] is True and (name != '舊 HTML 沒有天氣節點' or r['t'].startswith('大盤')), r)
check('頁尾有完整來源標示與授權連結', ev("(()=>{const e=document.getElementById('wxSource');return e.textContent.includes('交通部中央氣象署')&&e.textContent.includes('O-A0003-001')&&!!e.querySelector('a[href=\"https://data.gov.tw/license\"]')&&!!e.querySelector('a[href=\"https://data.gov.tw/dataset/9178\"]')})()") is True)

exc = [e for e in events if e.get('method') == 'Runtime.exceptionThrown']
check('no uncaught exceptions', len(exc) == 0, [e['params']['exceptionDetails'].get('text') for e in exc][:3])
fails = [r for r in results if not r[1]]
print('\nTOTAL %d  PASS %d  FAIL %d' % (len(results), len(results) - len(fails), len(fails)))
ws.close()
