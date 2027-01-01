// mood.js — 首頁大盤標語：行情狀態判斷、文案與每日輪替（純函式，不連網、不碰 DOM）
// ⚠ 一律用傳統 <script> 載入，順序在 trading-calendar.js 之後、render.js 之前。
//
// 文案規則（PO 2026-12-25）：天氣與行情是兩件獨立的事，不寫因果；不提供買賣指示、不預測後續；
//   不拿大盤漲跌推論資金進出。行情句一律「大盤＋述語」，述語要能直接接在「卻」後面（反差用），所以不寫「今天」。
// 輪替：行情句依「行情日期」、天氣句與休市句依台北日期選句；同日同狀態重新整理不變，跨分段才換。
//   每段 11 組：2026～2027 官方交易日曆的相鄰交易日間隔是 1～5、10、12 天，都不是 11 的倍數 → 相鄰交易日不會同句
//   （春節 2027-02-01 → 02-11 剛好隔 10 天，用 10 組會撞）。開盤前、尚無今日行情各 7 句，同理。
// 首頁不寫「今天、今日、當日、最近交易日」（既有規則 D5／D6，d56_freshness_test 把關），一律直接標行情日期。
// 有真實天氣同框，行情句避免寫成像在報天氣（吹風、降溫…）。

// 五個區間沿用原門檻（漲跌幅 %）
const MOOD_BANDS = [
  { min: 1.0, id: 'surge', emoji: '😄', lines: [
    ['腳步邁得特別大', '漲幅達 1% 以上，先泡杯茶，慢慢看數字'],
    ['一口氣爬了好幾階', '爬得快的日子，更要看清楚腳下'],
    ['精神好得像喝了雙份咖啡', '熱鬧歸熱鬧，自己的步調還是自己的'],
    ['火力全開', '數字很亮眼，心情記得保持常溫'],
    ['像搭上了快速電梯', '在電梯裡站穩就好，不用跟著跳'],
    ['嗓門特別大', '聲音大的時候，更適合靜下來看細節'],
    ['跑出了漂亮的衝刺', '看人衝刺很過癮，自己的呼吸也要顧'],
    ['開心得像中了發票', '高興歸高興，對獎還是要看清楚'],
    ['把音量轉到了最大', '黑盒子照常記錄，不跟著大聲'],
    ['走路都帶風', '風大的時候，帽子先抓好'],
    ['笑得合不攏嘴', '開心歸開心，筆記還是照寫'],
  ] },
  { min: 0.3, id: 'up', emoji: '🙂', lines: [
    ['踩著小碎步往上', '小幅上揚，適合邊喝咖啡邊看'],
    ['心情還不錯', '不吵不鬧，剛剛好的熱度'],
    ['輕輕哼起了歌', '旋律輕快，音量剛好'],
    ['往上挪了一小格', '一小格也是一格，照實記下來'],
    ['伸了個舒服的懶腰', '筋骨鬆開了，看數字也放鬆一點'],
    ['散步散出了好心情', '慢慢走，沿路風景看得比較清楚'],
    ['微微揚起了嘴角', '淺淺的笑，最耐看'],
    ['像剛出爐的麵包，溫溫的', '熱度適中，不燙手'],
    ['腳步很輕快', '輕快不等於要趕路'],
    ['默默加了一點糖', '微甜就好，不用全糖'],
    ['開著小火慢慢燉', '火候不大，香氣剛好'],
  ] },
  { min: -0.3, id: 'flat', emoji: '😐', lines: [
    ['幾乎原地踏步', '漲跌都很小，難得安靜的一天'],
    ['正在發呆', '讓它發呆，我們看看別的'],
    ['像一杯放涼的白開水', '平平淡淡，也是一種日常'],
    ['話很少', '話少的日子，適合整理筆記'],
    ['打了個小盹', '黑盒子放低音量，繼續記錄'],
    ['在原地轉圈圈', '轉了一圈，差不多回到原點'],
    ['走的是極簡風', '數字變化不大，畫面很清爽'],
    ['像等紅燈一樣安靜', '停一下，剛好喘口氣'],
    ['把手插在口袋裡', '一派悠閒，沒什麼大動作'],
    ['翻到了一頁空白', '空白頁也照樣編號存檔'],
    ['坐在蹺蹺板的正中間', '兩邊差不多重，平平穩穩的'],
  ] },
  { min: -1.0, id: 'down', emoji: '😕', lines: [
    ['踩了一下煞車', '小幅回落，先把數字看清楚'],
    ['有點沒睡飽', '精神差了一點，給它一杯溫水'],
    ['往下挪了一小格', '挪了多少，就照實記多少'],
    ['腳步有點沉', '走得慢的日子，也有慢的看法'],
    ['打了個小噴嚏', '披件外套，數字慢慢看'],
    ['悄悄皺了一下眉頭', '表情有點悶，先別急著下結論'],
    ['電量少了一格', '插上充電線，數字慢慢看清楚'],
    ['嘆了一小口氣', '陪它坐一下，不急著說話'],
    ['把音量調小了', '安靜一點，細節反而聽得清楚'],
    ['往下走了幾級階梯', '扶好扶手，一階一階看'],
    ['有點低氣壓', '悶悶的日子，適合把步調放慢'],
  ] },
  { min: -Infinity, id: 'drop', emoji: '😟', lines: [
    ['跌得比較深', '跌幅超過 1%，先深呼吸，再看數字'],
    ['往下走了一大段', '路有點陡，看清楚每一步'],
    ['情緒有點重', '心情受影響很正常，先照顧好自己'],
    ['重重地坐了下來', '先坐一會兒，把數字看完整'],
    ['晃得比較厲害', '抓穩扶手，一個數字一個數字看'],
    ['連下了好幾級階梯', '幅度不小，慢慢看才看得清楚'],
    ['臉色不太好', '不用跟著板起臉，喝口水再看'],
    ['踩到了很滑的地板', '地有點滑，先站穩再說'],
    ['安靜不下來', '外面很吵，黑盒子照常記錄'],
    ['把燈光調暗了', '暗一點沒關係，數字還是看得見'],
    ['特別需要一杯熱茶', '茶先泡好，再回來慢慢看數字'],
  ] },
];

// 不是「今天的行情」時的句子：不進漲跌分段。{d}＝最近可確認行情的日期（時間）
const MOOD_STATES = {
  holiday: { emoji: '🌙', who: '股市', lines: ['放假去了', '休息一天', '把鐵門拉下來了', '沒有開工', '掛上了公休牌', '睡到自然醒', '關燈休息中'],
             sub: '休市中，以下是最近可確認的 {d}' },
  preopen: { emoji: '🌅', who: '大盤', lines: ['還沒開盤', '還在暖身', '還沒打卡上班', '正在吃早餐', '還在整理書包', '剛按掉鬧鐘', '正在路上通勤'], sub: '09:00 開盤，以下是最近可確認的 {d}' },
  stale:   { emoji: '⏳', who: '大盤', lines: ['的新數字還在路上', '的新行情還沒送到', '的成績單還沒發下來', '的進度還沒回報', '的消息還沒傳來', '的新資料還沒到站', '的畫面還沒接上'], sub: '還沒收到新行情，以下是 {d}' },
  aged:    { emoji: '⏳', who: '大盤', lines: ['的最新數字還在路上', '的更新慢了一點'], sub: '目前只收到 {d}，之後的變化還不知道' },
  unknown: { emoji: '🗓️', who: '大盤', lines: ['有沒有開盤，還在確認'], sub: '以下是最近可確認的 {d}' },
  missing: { emoji: '📡', who: '大盤', lines: ['資料暫時沒取得', '數字還沒送到'], sub: '不是平盤，是還沒收到資料，晚點再看看' },
};
// 節日與週末主標（PO 2027-01-01）：像朋友聊天、有生活感；只用在休市日，已知原因時不接天氣句（天氣仍在小字行）。
// re 比對 trading-calendar.js 的官方休市名稱；連續多天的節日至少兩句，相鄰兩天不重複。紀念性的日子用平實的說法。
const MOOD_DAYS = [
  { re: /開國紀念日/, on: '01-01', emoji: '🎉', lines: ['新年第一天，昨晚嗨翻了，好好休息'] },
  { re: /開國紀念日/, emoji: '🎆', lines: ['跨年倒數先卡位，股市提早收工'] },
  { re: /結算交割/, emoji: '🧹', lines: ['年前大掃除，股市也把桌面收乾淨了', '紅包袋備好了沒？股市先下班了'] },
  { re: /春節/, emoji: '🧧', lines: ['紅包收好，麻將先打，股市過完年再說', '年菜還沒吃完，股市還在放假', '走春塞在路上，股市在家補眠', '親戚問股市怎麼樣？就說它在放假',
                                     '電視重播第三遍了，股市還沒開工', '瓜子嗑到停不下來，股市先不管了', '褲子好像變緊了，股市也在消化年菜'] },
  { re: /和平紀念日/, emoji: '🕊️', lines: ['和平紀念日，股市休息，慢慢過一天', '和平紀念日連假，陪家人走走'] },
  { re: /兒童節/, emoji: '🌿', lines: ['清明連假，先陪家人，股市晚點再看', '連假回家一趟，股市也放假', '春天正好，股市休息，出門走走'] },
  { re: /勞動節/, emoji: '🛠️', lines: ['辛苦了，勞動節股市也不上班', '勞動節就是要休息，股市帶頭示範'] },
  { re: /端午/, emoji: '🚣', lines: ['粽子吃太飽，股市也去散步消化一下'] },
  { re: /中秋/, emoji: '🌕', lines: ['股市改天再看，我要月圓人團圓'] },
  { re: /教師節/, emoji: '🍎', lines: ['教師節快樂，股市也下課了'] },
  { re: /國慶/, emoji: '🎆', lines: ['股市休息，要去看煙火了沒？', '國慶連假，煙火比數字好看'] },
  { re: /光復/, emoji: '🍂', lines: ['秋天放個假，股市也出門走走了', '難得多放一天，股市睡到自然醒'] },
  { re: /行憲/, emoji: '🎄', lines: ['聖誕快樂，股市去拆禮物了', '襪子掛好了，股市先放假'] },
];
// 11 句：週六、週日與隔週同一天都不會同句
const MOOD_WEEKEND = { emoji: '🛋️', lines: ['沒有股市的日子，是不是有點無聊？', '忙了一週，股市也要睡到自然醒', '週末到了，股市已讀不回', '別再刷了，股市週末不開門', '追劇追到一半，股市也在追',
  '棉被封印中，股市也起不來', '早午餐吃起來，股市還沒起床', '洗衣機在轉，股市沒在轉', '手機放下，股市不會跑掉', '週末限定：股市安靜模式', '咖啡慢慢喝，股市週一再聊'] };
function moodClosedSet(ymd, kind) {          // 先看官方節日（含落在週末的），再看週末；都對不到 → null，用一般休市句
  const cal = typeof TW_TRADING_CAL !== 'undefined' && TW_TRADING_CAL.days || {}, name = cal[ymd] || '';
  const hit = name && !/開始交易|最後交易/.test(name) && MOOD_DAYS.find(d => d.re.test(name) && (!d.on || d.on === String(ymd).slice(5)));
  return hit || (kind === 'weekend' ? MOOD_WEEKEND : null);
}
const MOOD_AGED_MIN = 30;   // 盤中行情落後超過這麼多分鐘就不當成「現在」（正常每 10 分鐘更新，含發布與快取約 20 分鐘內）

function _moodDay(s) {                       // 合法 YYYY-MM-DD → 1970 起算的天數；其餘 null
  if (typeof s !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(s)) return null;
  const t = Date.parse(s + 'T00:00:00Z');
  return isFinite(t) && new Date(t).toISOString().slice(0, 10) === s ? t / 864e5 : null;
}
function _moodMin(hm) {
  const m = /^([01]\d|2[0-3]):([0-5]\d)$/.exec(hm || '');
  return m ? +m[1] * 60 + +m[2] : null;
}
function moodBand(pct) { return MOOD_BANDS.find(b => pct >= b.min); }

// market＋台北現在 {ymd, min}＋今天的日曆分類（trading／holiday／weekend／unknown）→ 狀態
function moodState(market, now, kind) {
  const m = market || {}, qd = _moodDay(m.quote_date), today = _moodDay(now.ymd);
  const ok = typeof m.change_pct === 'number' && isFinite(m.change_pct) && typeof m.change_pt === 'number' && isFinite(m.change_pt)
    && typeof m.price === 'number' && m.price > 0 && qd !== null && qd <= today;
  const closed = kind === 'holiday' || kind === 'weekend';
  if (!ok) return { id: closed ? 'holiday' : 'missing', ok: false };
  const min = _moodMin(m.mis_time);
  const when = m.quote_date.slice(5).replace('-', '/') + (m.close_confirmed === true ? ' 收盤' : min !== null ? ' ' + m.mis_time : '');
  if (closed) return { id: 'holiday', ok: true, when: when };
  if (qd < today) return { id: kind !== 'trading' ? 'unknown' : now.min < 540 ? 'preopen' : 'stale', ok: true, when: when };
  // 今天的行情，但盤中停在很久以前（或不知道幾點）→ 不當成現在；收盤後以 13:30 為準
  if (m.close_confirmed !== true && (min === null || min > now.min + 5 || Math.min(now.min, 810) - min > MOOD_AGED_MIN)) return { id: 'aged', ok: true, when: when };
  return { id: moodBand(m.change_pct).id, ok: true, when: when };
}

// 開盤前的美股主標（PO 2027-01-01）：只講前一晚漲跌，不寫原因。「昨晚」在週一改成「上週五」。
// 兩個指數方向相反（各超過 0.3%）→ mixed；其餘用兩者平均，門檻同大盤。
const MOOD_US = {
  surge: { emoji: '🤩', lines: ['美股昨晚 sugar high', '美股昨晚開心到睡不著', '美股昨晚心情超好', '美股昨晚笑著下班'] },
  up:    { emoji: '🙂', lines: ['美股昨晚心情不錯', '美股昨晚小小開心了一下', '美股昨晚順順地收工'] },
  flat:  { emoji: '😌', lines: ['美股昨晚沒什麼事', '美股昨晚挺平靜的', '美股昨晚跟前一天差不多'] },
  down:  { emoji: '😮‍💨', lines: ['美股昨晚有跌，但不多'] },
  drop:  { emoji: '😣', lines: ['美股昨晚不太好過', '美股昨晚跌得比較多', '美股昨晚臉色不太好'] },
  mixed: { emoji: '🙃', lines: ['美股昨晚意見不合', '美股昨晚有人笑有人悶', '美股昨晚各走各的'] },
};
function moodUs(us, ymd) {                   // 日期必須正好是前一晚（週一＝上週五），否則 null → 用原本的開盤前句子
  const day = _moodDay(ymd), d = us && _moodDay(us.date);
  const ok = v => typeof v === 'number' && isFinite(v);
  if (day === null || !us || d === null || !ok(us.ixic) || !ok(us.sox)) return null;
  const dow = (day + 3) % 7;                 // 0＝週一
  if (dow > 4 || day - d !== (dow === 0 ? 3 : 1)) return null;
  const a = us.ixic, b = us.sox, mixed = (a > 0.3 && b < -0.3) || (a < -0.3 && b > 0.3);
  const s = MOOD_US[mixed ? 'mixed' : moodBand((a + b) / 2).id], f = v => { const r = Math.round(v * 10) / 10 || 0; return (r > 0 ? '+' : '') + r.toFixed(1) + '%'; };
  const n = Math.floor((day + 3) / 7) * 5 + dow;       // 用平日序號輪替：週五接週一也不同句
  const t = s.lines[n % s.lines.length];
  return { emoji: s.emoji, title: dow === 0 ? t.replace('昨晚', '上週五') : t, sub: us.date.slice(5).replace('-', '/') + ' 那斯達克 ' + f(a) + '，費半 ' + f(b) };
}

// 聯準會利率會議（PO 2027-01-01）：鍵＝會議第二天（公布利率決定那天），台灣時間為隔天凌晨。只說有這件事，不寫和漲跌的因果。
// 來源：Fed 2026-11-12 修訂的 2027 暫定日程 federalreserve.gov/newsevents/pressreleases/monetary20261112a.htm（2027-01-01 以 WebSearch 查證）。
// ⚠ 10/26-27 只談策略、不決定利率，不列；12 月那次已改到 11/16-17。日程是暫定的，改期要同步；2028 年公布後再補。
const MOOD_FOMC = ['2027-01-27', '2027-03-17', '2027-04-28', '2027-06-09', '2027-07-28', '2027-09-15', '2027-11-17'];
function moodFomc(st, market, ymd) {         // 開會當天的開盤前與收盤確認後；盤中與休市日（節日句優先）不用
  if (MOOD_FOMC.indexOf(ymd) < 0) return null;
  if (st.id !== 'preopen' && !(market && market.close_confirmed === true && market.quote_date === ymd && st.id !== 'holiday' && st.ok)) return null;
  return { emoji: '🌙', title: '聯準會今晚開會，全球一起熬夜', sub: '台灣時間凌晨公布利率決定' };
}

// 組成畫面文字。wx＝有效天氣（mood-weather.js 的 {cls, clause, emoji}）或 null
function moodView(market, now, kind, wx, us) {
  const st = moodState(market, now, kind), day = _moodDay(now.ymd) || 0;
  const band = MOOD_BANDS.find(b => b.id === st.id);
  let emoji, body, sub;
  const ev = moodFomc(st, market, now.ymd);
  if (ev) return { state: st.id, ok: st.ok, when: st.when || '', emoji: ev.emoji, title: ev.title, sub: ev.sub };
  if (band) {
    const l = band.lines[_moodDay(market.quote_date) % band.lines.length];
    // 晴天遇跌、雨天遇漲：只加一個「卻」字表示反差，不說誰影響誰
    const contrast = wx && ((wx.cls === 'clear' && (band.id === 'down' || band.id === 'drop')) || (wx.cls === 'rain' && (band.id === 'up' || band.id === 'surge')));
    emoji = band.emoji; body = '大盤' + (contrast ? '卻' : '') + l[0]; sub = l[1];
  } else {
    const u = st.id === 'preopen' ? moodUs(us, now.ymd) : null;
    if (u) return { state: st.id, ok: st.ok, when: st.when || '', emoji: u.emoji, title: u.title, sub: u.sub };
    const s = MOOD_STATES[st.id], set = st.id === 'holiday' ? moodClosedSet(now.ymd, kind) : null;
    emoji = s.emoji; body = s.who + s.lines[day % s.lines.length];
    sub = st.id === 'holiday' && !st.ok ? '休市中，大盤資料暫時沒取得' : s.sub.replace('{d}', st.when || '');
    if (set) return { state: st.id, ok: st.ok, when: st.when || '', emoji: set.emoji, title: set.lines[day % set.lines.length], sub: sub };
  }
  return { state: st.id, ok: st.ok, when: st.when || '', emoji: wx ? wx.emoji : emoji, title: (wx ? wx.clause + '，' : '') + body, sub: sub };
}
