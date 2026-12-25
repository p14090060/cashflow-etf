// mood-weather.js — 首頁標語用的臺北實際天氣（中央氣象署 O-A0003-001，臺北站 466920）
// 來源：氣象署登錄於 AWS 開放資料目錄的公開檔（registry.opendata.aws/cwa_opendata，免金鑰），約 0.67 MB。
// ⚠ 只是點綴：任何失敗、缺值、過期都回 null，標語退回純行情文案；不得阻擋或影響市場資料。
// 節流：同一裝置每小時最多請求一次（失敗也算；先記時間再送，跨分頁共用 localStorage）。
//   存不了紀錄（無痕／停用儲存）就不請求，因為無法保證頻率。省流量模式不請求。不取得訪客位置。
const WX_URL = 'https://cwaopendata.s3.ap-northeast-1.amazonaws.com/Observation/O-A0003-001.json';
const WX_STATION = '466920';
const WX_KEY = 'etfRadar.weather';
const WX_EVERY = 60 * 60e3, WX_MAX_AGE = 90 * 60e3, WX_TIMEOUT = 15e3;

const WX_CLAUSES = {
  clearDay: ['台北陽光正好', '台北天空藍藍的', '台北出了大太陽', '台北晴空萬里', '台北陽光灑滿街', '台北曬得到太陽'],
  clear:    ['台北天氣晴朗', '台北天空很乾淨', '台北一片晴朗', '台北天上沒什麼雲', '台北的雲都下班了', '台北晴朗又清爽'],
  cloudy:   ['台北雲朵排排站', '台北天空多雲', '台北的雲有點多', '台北雲層來來去去', '台北的雲在天上開會', '台北天上鋪了棉花'],
  overcast: ['台北天空灰灰的', '台北是陰天', '台北雲層蓋得厚厚的', '台北天色有點沉', '台北天空拉上了窗簾', '台北陰陰的'],
  haze:     ['台北景色有點朦朧', '台北朦朦朧朧的', '台北像加了柔焦', '台北的遠景有點模糊'],
  rain:     ['台北飄著雨', '台北雨滴答響', '台北街頭撐起了傘', '台北濕答答的', '台北下著雨', '台北的雨聲當背景音樂'],
};
const WX_EMOJI = { clearDay: '☀️', clear: '✨', cloudy: '⛅', overcast: '☁️', haze: '🌫️', rain: '🌧️' };

// 氣象署描述 → 類別；缺值（-99）或沒見過的描述 → null，不猜
function wxClass(text) {
  if (typeof text !== 'string') return null;
  const m = /^(晴|多雲|陰)(?:有(.+))?$/.exec(text.trim());
  if (!m) return null;
  if (!m[2]) return { '晴': 'clear', '多雲': 'cloudy', '陰': 'overcast' }[m[1]];
  if (/雨/.test(m[2])) return 'rain';
  return /^(靄|霧|霾)$/.test(m[2]) ? 'haze' : null;
}
function _wxTime(s) {                        // 只收含時區的 ISO 時間
  return typeof s === 'string' && /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\+08:00|Z)$/.test(s) ? Date.parse(s) : NaN;
}
// 從整份觀測檔只取臺北站需要的三欄
function wxPick(doc) {
  const list = doc && doc.cwaopendata && doc.cwaopendata.dataset && doc.cwaopendata.dataset.Station;
  const s = Array.isArray(list) ? list.find(x => x && x.StationId === WX_STATION) : null;
  const el = s && s.WeatherElement;
  if (!el || !s.ObsTime || !wxClass(el.Weather) || !isFinite(_wxTime(s.ObsTime.DateTime))) return null;
  const t = parseFloat(el.AirTemperature);
  return { obs: s.ObsTime.DateTime, weather: el.Weather.trim(), temp: t > -20 && t < 50 ? t : null };
}
// 觀測 → 可顯示的天氣；超過 90 分鐘、未來時間、缺值 → null
function wxView(d, nowMs) {
  const t = d ? _wxTime(d.obs) : NaN, cls = d ? wxClass(d.weather) : null;
  if (!cls || !(t <= nowMs) || nowMs - t > WX_MAX_AGE) return null;
  const tw = new Date(t + 8 * 3600e3).toISOString(), hour = +tw.slice(11, 13);
  // 「陽光」只在白天說：冬天約 6:40 日出、17:05 日落，取 7～16 點
  const key = cls === 'clear' && hour >= 7 && hour <= 16 ? 'clearDay' : cls;
  const lines = WX_CLAUSES[key], day = Math.floor((nowMs + 8 * 3600e3) / 864e5);
  return { cls: cls, clause: lines[day % lines.length], emoji: WX_EMOJI[key],
           line: '臺北 ' + d.weather + (typeof d.temp === 'number' ? ' ' + d.temp.toFixed(1) + '°C' : '') + '・' + tw.slice(5, 10).replace('-', '/') + '\u00a0' + tw.slice(11, 16) + '\u00a0觀測' };
}

function _wxLoad() {                         // {try: 上次請求時間, data} ；讀不到或壞掉 → {}
  try { const o = JSON.parse(localStorage.getItem(WX_KEY)); return o && typeof o === 'object' ? o : {}; } catch (e) { return {}; }
}
function _wxSave(o) {
  try { localStorage.setItem(WX_KEY, JSON.stringify(o)); return _wxLoad().try === o.try; } catch (e) { return false; }
}
function wxCurrent(nowMs) { return wxView(_wxLoad().data, nowMs == null ? Date.now() : nowMs); }
function _wxSaveData() {
  const c = navigator.connection;
  return !!(c && c.saveData) || !!(window.matchMedia && matchMedia('(prefers-reduced-data: reduce)').matches);
}
// 行情畫完後才叫。需要時在背景請求一次，成功後呼叫 done()
function wxRefresh(done) {
  const now = Date.now(), o = _wxLoad();
  if (document.visibilityState === 'hidden' || _wxSaveData()) return;
  if (typeof o.try === 'number' && o.try <= now && now - o.try < WX_EVERY) return;
  if (!_wxSave({ try: now, data: o.data })) return;
  const ac = typeof AbortController === 'function' ? new AbortController() : null;
  const timer = setTimeout(() => { if (ac) ac.abort(); }, WX_TIMEOUT);
  fetch(WX_URL, { cache: 'no-store', credentials: 'omit', referrerPolicy: 'no-referrer', signal: ac ? ac.signal : undefined })
    .then(r => { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
    .then(doc => { const d = wxPick(doc); if (d) { _wxSave({ try: now, data: d }); done(); } })
    .catch(e => console.info('[天氣] 本次未取得，使用行情標語：', e && e.message))
    .then(() => clearTimeout(timer));
}
