// 新龙娘pcr 的界面。后台是 tools/gui.py；这里只管把选项画出来、把点了什么告诉后台、把后台说的显示出来。
const T = new URLSearchParams(location.search).get('t') || '';
const $ = id => document.getElementById(id);
let next = 0, running = false, wasRunning = false, gone = false, miss = 0;
let menu = null, queue = [], lastQ = '';
const DLG = {done: null};

// ---- 和后台说话 ----
async function api(path, body){
  const r = await fetch(path + (path.includes('?') ? '&' : '?') + 't=' + encodeURIComponent(T), body === undefined ? {} :
    {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  return r.json();
}
function esc(s){ return String(s).replace(/[&<>"]/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;'}[c])); }

// ---- 窗口大小：一直是 340×412，页面不量、不改（2026-12-04 用户定：就现在这个大小，永远不要变）----
// 大小只在后台定（tools/gui.py 的 WINDOW_SIZE）。下拉栏打开、首次设置那一栏出来、多排几个公会、跑起来上面多出几行，
// 都不撑大窗口：左边那一栏在窗口里上下滚。

// ---- 页面里自己的提示框 ----
function dlgClose(v){ const d = DLG.done; DLG.done = null; $('dlg').hidden = true; if (d) d.call(null, !!v); }
function dlgOpen(text, both){
  return new Promise(res => {
    if (DLG.done) dlgClose(false);
    $('dlgmsg').textContent = String(text == null ? '' : text);
    $('dlgno').style.display = both ? '' : 'none';
    DLG.done = res;
    $('dlg').hidden = false;
    $('dlgmsg').scrollTop = 0;
    setTimeout(() => { try { $(both ? 'dlgno' : 'dlgok').focus(); } catch (e) {} }, 0);
  });
}
const askBox = text => dlgOpen(text, true);
const tellBox = text => dlgOpen(text, false);
document.addEventListener('keydown', e => {
  if ($('dlg').hidden) return;
  if (e.key === 'Escape'){ e.preventDefault(); dlgClose(false); }
  else if (e.key === 'Tab'){ e.preventDefault(); const a = $('dlgno'), b = $('dlgok'); (document.activeElement === b && a.style.display !== 'none' ? a : b).focus(); }
}, true);

// ---- 最上面那一栏：黎明界迷宫 ----
function spec(key){ return menu.maze.specs.find(s => s.key === key); }
function checkHtml(s, cls){
  return '<label' + (cls ? ' class="' + cls + '"' : '') + ' title="' + esc(s.note || '') + '"><input type="checkbox" id="o_' + s.key + '"' + (s.value ? ' checked' : '') + '> ' + esc(s.label) + '</label>';
}
function numberHtml(s, extra){
  return '<label title="' + esc(s.note || '') + '">' + esc(s.label) + ' <input type="number" class="wide" id="o_' + s.key + '" min="' + s.lo + '" max="' + s.hi + '" value="' + s.value + '"' + (extra || '') + '></label>';
}
function choiceHtml(s, extra){
  return '<label title="' + esc(s.note || '') + '">' + esc(s.label) + ' <select id="o_' + s.key + '"' + (extra || '') + '>' +
    (s.choices || []).map(c => '<option' + (c === s.value ? ' selected' : '') + '>' + esc(c) + '</option>').join('') + '</select></label>';
}
// 性能档位那一行下面的换算（2026-12-04 用户要的）：按现在选的档位和填的秒数，换到别的档位要想几秒才算得差不多一样细。
// 只写两行关系：第一行是判断时间，第二行是首领判断时间
function perfNote(){
  const el = $('perfnote'), p = spec('perf');
  if (!el || !p) return;
  const eq = p.equiv || {}, lv = ($('o_perf') || {}).value || p.value, f = eq[lv] || 1;
  const fmt = v => (v >= 10 ? Math.round(v) : Math.round(v * 10) / 10) + ' 秒';
  const line = t => ['低', '中', '高'].map(k => k + '性能 ' + fmt(t / f * (eq[k] || 1))).join(' ≈ ');
  const t = Number(($('o_think') || {}).value) || 5, b = Number(($('o_boss_think') || {}).value) || 30;
  el.innerHTML = '<div>' + esc(line(t)) + '</div><div>' + esc(line(b)) + '</div>';     // 两行：判断时间、首领判断时间各一行（15:58 用户定：不要前面的说明字）
}
function drawQueue(){
  const opts = g => menu.maze.guilds.map(n => '<option' + (n === g ? ' selected' : '') + '>' + esc(n) + '</option>').join('');
  $('queue').innerHTML = queue.map(([g, n], i) =>
    '<div class="qrow"><span>' + (i + 1) + '.</span><select onchange="queueSet(' + i + ',0,this.value)">' + opts(g) + '</select>' +
    '<span>打</span><input type="number" min="1" max="50" value="' + n + '" onchange="queueSet(' + i + ',1,this.value)"><span>局</span>' +
    '<button title="去掉这一行" onclick="queueDrop(' + i + ')"' + (queue.length < 2 ? ' disabled' : '') + '>×</button></div>').join('') +
    '<button class="qadd" onclick="queueAdd()">＋ 再排一个公会</button><span class="qsum">一共 ' + queue.reduce((a, r) => a + r[1], 0) + ' 局</span>';
}
function queueSet(i, col, v){ queue[i][col] = col ? Math.min(50, Math.max(1, parseInt(v, 10) || 1)) : v; drawQueue(); savePrefsSoon(); }
function queueDrop(i){ if (queue.length > 1){ queue.splice(i, 1); drawQueue(); savePrefsSoon(); } }
function queueAdd(){ queue.push([menu.maze.guilds[0], 1]); drawQueue(); savePrefsSoon(); }
// 选项一改就记下（性能档位、判断时间这些，下次打开还是上次选的；2026-12-04 16:01 用户要的）。「使用门票」「接着打」不记，后台会去掉
let prefsTimer = 0;
function savePrefsSoon(){ clearTimeout(prefsTimer); prefsTimer = setTimeout(() => { api('/api/prefs', {opts: mazeOpts(false)}).catch(() => {}); }, 400); }
function drawHero(){
  const m = menu.maze, hero = $('hero');
  queue = spec('queue').value.map(r => [r[0], r[1]]);
  const old = hero.querySelector('details.adv');
  // 「使用门票」下面是「到多少分才结算」；「更多选项」从上到下：性能档位和判断时间（加换算那一行）→ 别的开关 → 选遗物只选高星和四个重开选项（2026-12-04 15:50 用户定）
  const perf = m.specs.filter(s => s.group === 'perf');
  const rest = m.specs.filter(s => s.kind === 'bool' && s.group === 'main' && s.key !== 'spend' && s.key !== 'resume');
  const lower = m.specs.filter(s => s.kind === 'bool' && (s.group === 'pick' || s.group === 'reroll'));
  hero.innerHTML = '<h2>' + esc(m.title) + '</h2>' +
    '<div class="queue" id="queue"></div>' +
    '<div class="optrow">' + checkHtml(spec('spend'), 'spend') + '</div>' +
    '<div class="optrow">' + numberHtml(spec('settle')) + '</div>' +
    '<details class="adv"' + (old && old.open ? ' open' : '') + '><summary>更多选项</summary>' +
    '<div class="optrow perf">' + perf.map(s => s.kind === 'choice' ? choiceHtml(s, ' onchange="perfNote()"') : numberHtml(s, ' oninput="perfNote()"')).join('') + '</div>' +
    '<div class="note perfnote" id="perfnote"></div>' +
    '<div class="optrow">' + rest.map(s => checkHtml(s)).join('') + '</div>' +
    '<div class="optrow reroll">' + lower.map(s => checkHtml(s)).join('') + '</div></details>' +
    '<div class="gorow"><button class="primary" data-key="maze" onclick="runMaze(false)"' + (m.ready ? '' : ' disabled') + '>开始</button>' +
    '<button class="ghost" data-key="maze" title="' + esc(spec('resume').note || spec('resume').label) + '" onclick="runMaze(true)"' + (m.ready ? '' : ' disabled') + '>接着打</button></div>';
  hero.style.display = '';
  hero.addEventListener('change', savePrefsSoon);
  hero.addEventListener('input', savePrefsSoon);
  const eq = $('o_equip');
  if (eq) eq.addEventListener('change', equipChanged);
  perfNote();
  drawQueue();
}
function mazeOpts(resume){
  const o = {queue: queue.map(r => [r[0], r[1]]), resume: !!resume};
  for (const s of menu.maze.specs){
    const el = $('o_' + s.key);
    if (!el) continue;
    o[s.key] = s.kind === 'bool' ? el.checked : s.kind === 'choice' ? el.value : Number(el.value);
  }
  return o;
}
async function runMaze(resume){
  const o = mazeOpts(resume), laps = o.queue.reduce((a, r) => a + r[1], 0);
  if (!menu.flags.join_anim){
    if (!await askBox('第一次开始之前：\n\n请先在游戏的设定里，把黎明界迷宫里「角色加入」的动画（演出）关掉。开着的话每次有角色加入都要多等几秒，工具也更容易认错画面。\n\n关好了点「确定」，以后不再提醒。')) return;
    await api('/api/flag', {name: 'join_anim'});
    menu.flags.join_anim = true;
  }
  if (o.spend && !await askBox('注意：这一次会真实使用门票。\n\n勾了「使用门票」：每成功打完一局（打掉最终首领、结算）用 1 张门票，排队表一共 ' + laps + ' 局，最多用 ' + laps + ' 张。' +
      (o.settle > 0 ? '\n估分没到 ' + o.settle + ' 的局会撤退重打，不用门票、不算一局。' : '') + '\n确定开始吗？')) return;
  if (o.resume && !await askBox('接着打进行中的一局。\n\n游戏里如果有一局打到一半，工具会从那一局的地图接手往下打；该撤退重开的时候（某一场打了几次都没过、勾了的重开选项不满足）会把那一局撤退掉。' +
      '\n中途接手的局不估分（接手以前打了几场看不到）' + (o.spend ? '，走到最终首领跟前也不按分数线撤退，直接打。' : '。') +
      (o.spend ? '' : '\n没勾「使用门票」：走到最终首领跟前就停下，不打它。') + '\n确定开始吗？')) return;
  const r = await api('/api/run', {key: 'maze', opts: o});
  if (!r.ok && r.msg) await tellBox(r.msg);
  poll();
}

// ---- 首次设置：没做过的时候最上面出这一栏（模拟程序准备好了才点得了：扫描要用它的国服数据）----
let firstRun = false;
function drawFirst(){
  const el = $('first');
  if (!firstRun){ el.style.display = 'none'; el.innerHTML = ''; return; }
  el.innerHTML = '<h2>首次设置 <small>只在第一次用的时候做一遍</small></h2>' +
    '<div class="note">看运行环境、MuMu、挂机要用的几样行不行（不点游戏，约一分钟），提醒你改游戏里的一项设置，最后扫描一次角色和练度。先把 MuMu 和游戏开起来。</div>' +
    '<div class="gorow"><button class="primary" data-key="first_run" onclick="run(\'first_run\')">开始首次设置</button>' +
    '<button class="ghost" onclick="skipFirst()">不用了</button></div>';
  el.style.display = '';
  setButtons();
}
async function skipFirst(){
  if (!await askBox('不做首次设置了吗？\n\n以后这一栏不再出现。要扫描角色和练度，在「其他」里点「扫描角色和练度」。')) return;
  const r = await api('/api/first_skip', {});
  if (!r.ok && r.msg){ await tellBox(r.msg); return; }
  firstRun = false; drawFirst();
}
// ---- 第一次勾「编完队自动装备特别装备」：说清楚工具要去游戏设定里改什么，同意才留着这个勾（2026-12-02 用户定）----
async function equipChanged(e){
  const box = e.target;
  if (!box.checked || (menu.flags || {}).ex_ok) return;
  const ok = await askBox('勾了「编完队自动装备特别装备」：工具编好队以后用游戏里的一键装备给这队装特别装备（EX 装备）。\n\n' +
    '开打之前，工具会先去游戏的「设定 → 角色」看「特别装备一键装备时的排除设定」。它开着的话，一键装备不会拿 3 队战斗里其他角色、' +
    '竞技场防卫角色、支援角色已经装着的特别装备，所以工具会把它改成「关闭」——这样那些角色身上的特别装备也可能被换走。\n\n' +
    '还会核对「自动特别装备设定」：四个优先属性值都是「稀有度」、勾着「选择其他角色装备中的特别装备」，不对的话停下来告诉你。\n\n' +
    '同意工具去改这一项吗？不同意的话，这个勾会取消。');
  if (ok){ await api('/api/flag', {name: 'ex_ok'}); menu.flags.ex_ok = true; }
  else box.checked = false;
}

// ---- 「其他」和「测试」两栏 ----
function btnHtml(it){
  return '<button data-key="' + esc(it.key) + '" title="' + esc(it.desc || '') + '" onclick="run(\'' + esc(it.key) + '\')">' + esc(it.title) + '</button>';
}
function drawLists(){
  $('grid').innerHTML = menu.other.map(btnHtml).join('');
  $('simcard').style.display = menu.devmode ? '' : 'none';     // 「模拟和账号」只在开发版有
  $('tests').style.display = menu.test.length ? '' : 'none';
  const c = menu.dev && menu.dev.claude;
  $('testgrid').innerHTML = menu.test.map(btnHtml).join('') + (c ?
    '<div class="devrow"><label title="认不出的画面等过时限以后，先把截图发给 Claude 看一眼，在规矩以内选下一步。只在开发时有。">' +
    '<input type="checkbox" id="claude_on"' + (c.on ? ' checked' : '') + ' onchange="claudeSet(this.checked)"> 认不出的画面问 Claude</label>' +
    (c.key ? '<span class="note">API 密钥已经有了</span>' :
      '<span class="keyrow"><input type="password" id="claude_key" placeholder="还没有 API 密钥：贴在这里" autocomplete="off"><button onclick="claudeKey()">存</button></span>') + '</div>' : '');
}
async function claudeSet(on){ await api('/api/flag', {name: 'claude_help', value: !!on}); menu.dev.claude.on = !!on; }
async function claudeKey(){
  const v = $('claude_key').value.trim();
  if (!v) return;
  const r = await api('/api/key', {key: v});
  if (!r.ok){ await tellBox(r.msg || '没存上'); return; }
  menu.dev.claude.key = true; drawLists(); setButtons();
}
function find(key){ return menu.other.concat(menu.test).find(it => it.key === key); }
async function run(key){
  const it = find(key);
  if (it && it.confirm && !await askBox(it.confirm)) return;
  const r = await api('/api/run', {key});
  if (!r.ok && r.msg) await tellBox(r.msg);
  detail(true);
  poll();
}
function setButtons(){
  for (const b of document.querySelectorAll('button[data-key]')){
    if (b.dataset.t === undefined) b.dataset.t = b.title || '';
    const why = simWhy(b.dataset.key);
    b.disabled = running || (b.dataset.key === 'maze' && !menu.maze.ready) || !!why;
    b.title = why || b.dataset.t;
  }
}
// 模拟程序还没好（没下载、在下载、在准备、在热身）时功能都不能点；没接上时只有不用模拟程序的几项（导出排查包、恢复初始状态）能点
function featNeedsSim(key){
  if (key === 'maze') return true;
  const it = [].concat(menu.other || [], menu.test || []).find(x => x.key === key);
  return !it || it.sim !== false;
}
function simWhy(key){
  const b = simBrief;
  if (!b || !b.blocked) return '';
  if (!featNeedsSim(key) && b.state === '没接模拟' && !b.missing && !b.job) return '';
  return b.blocked;
}
function simStatus(b){            // 没有在跑的功能、模拟程序又没好的时候，最上面那一栏写什么
  if (!b || !b.blocked) return null;
  if (b.job === 'download' || b.job === 'sync') return {cls: 'run', what: '正在下载模拟程序', doing: b.text + '，下完才能操作'};
  if (b.missing) return {cls: 'ask', what: '还没有模拟程序', doing: '先下载 PCRCalculator 的模拟程序才能用——点下面「模拟」那一行'};
  if (b.job === 'start' || b.state === '模拟正在准备')
    return {cls: 'run', what: '模拟正在准备', doing: 'PCRCalculator 在加载数据（' + (b.waited || 0) + ' 秒），好了以后热身，热完才能操作'};
  if (b.job === 'warm'){
    const w = b.warm || [0, 0];
    return {cls: 'run', what: '正在热身', doing: '模拟程序在读角色和关卡的资源' + (w[1] ? '（' + w[0] + '/' + w[1] + ' 场）' : '') + '，热完才能操作'};
  }
  return {cls: 'bad', what: '没接模拟', doing: (b.reason || '模拟程序没接上') + '——点下面「模拟」那一行重新启动'};
}
function detail(set){
  const on = set === undefined ? !document.body.classList.contains('detail') : set;
  document.body.classList.toggle('detail', on);
  $('bdetail').textContent = on ? '◂ 返回' : '输出 ▸';
  try { localStorage.setItem('xlnpcr_detail', on ? '1' : '0'); } catch (e) {}
  if (on){ const log = $('log'); log.scrollTop = log.scrollHeight; }
}

// ---- 脚本问问题的时候：把问的那一行拆成「问的话」和「能选的答案」 ----
async function send(){ const v = $('inp').value; $('inp').value = ''; lastQ = ''; const r = await api('/api/input', {text: v}); if (!r.ok && r.msg) await tellBox(r.msg); }
function quick(c){ $('inp').value = c; send(); }
function askParts(q){
  let text = String(q || '').trim().replace(/[>＞:：]\s*$/, '').trim();
  const out = {text: text, choices: [], free: true};
  const parts = text.split(/[；;]/).map(x => x.trim()).filter(x => x);
  const kv = parts.map(p => p.match(/^(直接回车|回车|[A-Za-z0-9]{1,3})\s*=\s*(.+)$/));
  if (kv.length >= 2 && kv.every(m => m)){
    out.text = '这一步怎么办？'; out.free = false;
    for (const m of kv) out.choices.push([m[1].indexOf('回车') >= 0 ? '' : m[1], m[2]]);
    return out;
  }
  const yn = text.match(/\s*\[(Y\/n|y\/N)\]$/);
  if (yn){
    out.text = text.slice(0, yn.index).trim(); out.free = false;
    const yes = ['y', '是'], no = ['n', '否'];
    out.choices = yn[1] === 'Y/n' ? [yes, no] : [no, yes];
    return out;
  }
  if (/然后回车/.test(text)){ out.choices.push(['', '我弄好了']); out.free = false; out.text = text.replace(/[，,]?\s*然后回车/, ''); }
  return out;
}
function drawAsk(s){
  const on = !!(s.running && s.asking);
  $('ask').className = on ? 'on' : '';
  if (!on){ lastQ = ''; return; }
  const q = (s.tail || '').trim();
  if (q === lastQ) return;
  lastQ = q;
  const a = askParts(q);
  $('askq').textContent = a.text;
  $('askbtns').innerHTML = a.choices.map(([v, lb], i) => '<button' + (i === 0 ? ' class="pri"' : '') + ' onclick="quick(\'' + v + '\')">' + esc(lb) + '</button>').join(' ');
  $('inp').style.display = $('asksend').style.display = a.free ? '' : 'none';
  if (a.free) $('inp').focus();
}
async function stop(force){ if (force && !await askBox('强制结束会立刻掐掉这一项。如果它正在点游戏，手指可能还按着，回游戏里看一眼。确定吗？')) return; await api('/api/stop', {force: !!force}); }

// ---- 状态下面那排小标签（脚本报上来的进度）----
function fmt(s){ const h = Math.floor(s / 3600), m = Math.floor(s % 3600 / 60); return (h ? h + ' 小时 ' : '') + (m ? m + ' 分 ' : '') + (s % 60) + ' 秒'; }
function drawChips(f){
  const c = [];
  if (f.guild) c.push('<span class="chip gold"><b>' + esc(f.guild) + '</b></span>');
  if (f.train) c.push('<span class="chip">训练 <b>' + esc(f.train) + '</b> 关</span>');
  if (f.lap) c.push('<span class="chip">第 <b>' + esc(f.lap) + '</b>' + (f.laps ? ' / ' + esc(f.laps) : '') + ' 局</span>');
  if (f.area) c.push('<span class="chip">区域 <b>' + esc(f.area) + '</b></span>');
  if (f.wins || f.losses) c.push('<span class="chip">战斗 赢 <b>' + (f.wins || 0) + '</b> · 输 <b>' + (f.losses || 0) + '</b></span>');
  if (f.restarts) c.push('<span class="chip">重开 <b>' + esc(f.restarts) + '</b> 次</span>');
  if (f.recovers) c.push('<span class="chip">走回迷宫 <b>' + esc(f.recovers) + '</b> 次</span>');
  if (f.hand) c.push('<span class="chip gold"><b>有个画面认不出来：请到模拟器里手动点过去</b></span>');
  if (f.score) c.push('<span class="chip gold">打掉最终首领能得 <b>' + esc(f.score) + '</b> 分</span>');
  $('chips').innerHTML = c.join(''); $('chips').className = c.length ? 'on' : '';
}

// ---- 统计 ----
function tbl(head, rows){
  return '<table class="st"><tr>' + head.map(h => '<th>' + esc(h) + '</th>').join('') + '</tr>' +
    rows.map(r => '<tr>' + r.map(c => '<td>' + esc(c === null || c === undefined ? '—' : c) + '</td>').join('') + '</tr>').join('') + '</table>';
}
let runsOpen = true;                 // 「运行记录」那一块开着没有（重画的时候照旧）
async function loadStats(){          // 统计：各公会的成绩、运行记录（照 V1.14：每跑一次一条，新的在前；整块能收起，每一条也能点开 / 收起。2026-12-04 16:14 用户定）
  try {
    const s = await api('/api/stats');
    const g = (s.guilds || []).filter(r => r.scored), runs = s.runs || [];
    let h = '';
    if (g.length) h += '<h4>各公会的成绩</h4>' + tbl(['公会', '局数', '平均', '最高', '一局约几分钟'], g.map(r => [r.guild, r.scored, r.avg, r.best, r.minutes]));
    if (runs.length) h += '<details class="runs"' + (runsOpen ? ' open' : '') + ' ontoggle="runsOpen = this.open"><summary>运行记录</summary><div class="runlist">' +
      runs.map((r, i) => '<details' + (i === 0 ? ' open' : '') + '><summary>' + esc(r.when) + '　' + esc(r.title) + (r.head ? '　' + esc(r.head) : '') +
        '</summary><pre>' + esc(r.text) + '</pre></details>').join('') + '</div></details>';
    $('statsbody').innerHTML = h || '<div>还没有数据：跑完一次这里就有运行记录；走到最终首领跟前算过分，这里就有各公会的成绩。</div>';
  } catch (e) {}
}

// ---- 模拟：状态下面那一行（两个版本都有）和「模拟和账号」那一栏（只在开发版有） ----
// 正式版没有那一栏：首次设置的下载、同步到新版、没接上时重启，都是点「模拟」那一行；开发版点那一行打开那一栏。
let simInfo = null, simBrief = null;
function simAction(b){
  if (menu && menu.devmode) return 'open';
  if (!b || b.job) return '';
  if (b.missing) return 'download';
  if (b.newer) return 'sync';
  if (b.state === '没接模拟') return 'restart';
  return '';
}
function drawSimLine(b){
  if (!b) return;
  simBrief = b;
  const act = simAction(b), dev = !!(menu && menu.devmode);
  const cls = b.job ? 'wait' : b.state === '在' ? 'ok' : b.state === '模拟正在准备' ? 'wait' : 'bad';     // 热身、下载时也是黄的：还没好
  $('simline').className = cls + (act ? ' act' : '');
  let t;
  if (b.missing && !b.job) t = '没接模拟：还没有 PCRCalculator 的模拟程序——' + (dev ? '在「模拟和账号」里下载' : '点这里下载');
  else if (b.state === '没接模拟' && !b.job) t = '没接模拟：' + (b.reason || b.text) + (act === 'restart' ? '——点这里重新启动' : '');
  else t = '模拟：' + b.text;
  if (b.newer && !b.missing && b.job !== 'sync') t += '（有新版 ' + b.latest + (b.auto === 'on' ? '，会自动同步' : act === 'sync' ? '，点这里同步' : '') + '）';
  $('simtxt').textContent = t;
  const si = (menu && menu.sim) || {};
  $('simline').title = (b.reason ? b.reason + '\n' : '') + '战斗模拟由 PCRCalculator 提供' +
    (si.source ? '（' + si.source + '，许可证 ' + si.license_name + '）' : '') + '。新龙娘pcr 只通过它的接口调用，不改它的程序。';
  $('cn').textContent = b.cn ? '当前版本：国服 ' + b.cn : '';
  $('simsum').textContent = b.newer ? '有新版' : '';
}
// ---- 一打开就要处理的几件事，一件一件来（这一次打开里问过的不再问）：
// ① 新龙娘pcr 有新版本 → ② 还没有模拟程序（首次下载）→ ③ PCRCalculator 有新版本。每次打开界面都查（2026-12-02 用户定），没有手动「检查更新」。
// 有新版本就自动更新（2026-12-05 用户定）：① 和 ③ 由后台自己换，这里只把输出打开给你看；后台说要问的（设置里关了自动更新、
// PCRCalculator 新版的许可证变了、用的是你自己装的那一份）才弹窗。② 首次下载要你看过许可证、自己点同意，照旧弹窗。
const sleep = ms => new Promise(r => setTimeout(r, ms));
async function until(ok, sec){ const end = Date.now() + sec * 1000; while (Date.now() < end){ if (ok()) return true; await sleep(400); } return ok(); }
let popped = false;
async function startupPopups(){
  if (popped) return;
  popped = true;
  let u = null;
  for (let i = 0; i < 25; i++){
    try { u = await api('/api/update_info'); } catch (e) { u = null; break; }
    if (u.state !== 'pending') break;
    await sleep(1000);
  }
  if (u && u.state === 'new' && u.auto){ detail(true); return; }      // 后台在自动更新：看着输出，换好了界面自己重新打开
  if (u && u.state === 'new'){
    await until(() => $('dlg').hidden, 600);
    if (await askBox('新龙娘pcr 有新版本 ' + u.show + '（现在是 ' + u.have + '）。\n\n现在更新吗？只换程序本身，你的设置、账号数据、运行记录都不动，换下来的旧文件留一份。' +
        '更新好了界面会自己重新打开。')){
      const r = await api('/api/run', {key: 'update'});
      if (r.ok){ detail(true); return; }            // 在更新：看着输出，别的等重新打开以后再问
      if (r.msg) await tellBox(r.msg);
    }
  }
  await until(() => simBrief && (simBrief.missing || simBrief.job || simBrief.state !== '没接模拟'), 15);
  if (simBrief && simBrief.missing && !simBrief.job){
    await until(() => $('dlg').hidden, 600);
    await simDownload(false);
    return;
  }
  await until(() => simBrief && simBrief.checked && simBrief.auto !== 'pending', 120);
  if (simBrief && simBrief.newer && simBrief.auto === 'ask' && !simBrief.missing && !(simBrief.job === 'download' || simBrief.job === 'sync')){
    await until(() => $('dlg').hidden, 600);
    await simDownload(true);
  }
}
async function restartNow(){         // 新龙娘pcr 换上了新版本：这个窗口关掉，后台会重新打开一个新的
  if (gone) return;
  gone = true;
  try { await api('/api/restart', {}); } catch (e) {}
  document.body.innerHTML = '<div style="padding:28px;font-size:14px">更新好了，新的界面窗口马上打开；这个窗口可以关了。</div>';
  setTimeout(() => { try { window.close(); } catch (e) {} }, 400);
}
async function simClick(){
  const b = simBrief, act = simAction(b);
  if (act === 'open') openSim();
  else if (act === 'download') simDownload(false);
  else if (act === 'sync') simSync();
  else if (act === 'restart' && await askBox('模拟程序没接上：' + (b.reason || b.text) + '\n\n重新启动它吗？（要等它加载、热身，一般一两分钟）')) simRestart();
}
function simRefresh(){ if (menu && menu.devmode && $('simcard').open) loadSim(); }
function openSim(){ const c = $('simcard'); c.open = true; loadSim(); c.scrollIntoView({block: 'nearest'}); }
async function loadSim(){
  try { simInfo = await api('/api/sim'); } catch (e) { return; }
  const i = simInfo, u = i.update || {}, a = i.account;
  const mem = i.memory_mb ? '　内存 ' + (i.memory_mb / 1024).toFixed(1) + ' GB' : '';
  const rows = [];
  rows.push('<div><b>' + esc(i.text) + '</b>' + mem + '</div>');
  if (i.reason && i.state === '没接模拟') rows.push('<div class="warn">' + esc(i.reason) + '</div>');
  rows.push('<div>模拟程序：' + (i.folder ? esc(i.folder) + (i.version ? '（' + esc(i.version) + '）' : '') + (i.own ? '　你自己装的' : '　下载的') : '还没有') + '</div>');
  if (i.cn) rows.push('<div>国服数据：' + esc(i.cn) + '</div>');
  if (u.newer) rows.push('<div class="warn">有新版 ' + esc(u.latest) + '（你现在是 ' + esc(u.have || '？') + '）<button onclick="simSync()">同步</button></div>');
  else if (u.error) rows.push('<div>新版：' + esc(u.error) + '</div>');
  else if (u.latest) rows.push('<div>新版：没有（GitHub 上最新是 ' + esc(u.latest) + '，' + esc(u.checked || '') + ' 查的）</div>');
  if (!i.folder || (!i.installed && !i.own)) rows.push('<div><button class="primary" onclick="simDownload()">下载 PCRCalculator 的模拟程序</button></div>');
  rows.push('<div class="keyrow"><input id="simfolder" placeholder="或者填你自己装好的 PCRCalculator 文件夹" value="' + esc(i.own ? i.folder : '') + '"><button onclick="simFolder()">用这个</button></div>');
  rows.push('<div><button onclick="simRestart()">重新启动模拟程序</button></div>');
  rows.push('<div>它自己下载的游戏数据和资源放在：' + esc(i.cache_dir) + '</div>');
  if (i.error) rows.push('<div class="warn">上一次出错：' + esc(i.error) + '</div>');
  rows.push('<h4>账号数据</h4>');
  rows.push(a ? '<div>' + a.units + ' 个角色（' + esc(a.source) + '，' + esc(a.updated) + '）；阿尔法强化 ' + a.alpha + ' 个节点（扫描时问的）</div>'
              : '<div class="warn">还没有：点下面「其他」里的「扫描角色和练度」。</div>');
  rows.push('<div class="fine">战斗模拟由 PCRCalculator 提供（' + esc(i.source) + '，许可证 ' + esc(i.license_name) + '）。新龙娘pcr 只通过它的接口调用，不改它的程序。</div>');
  $('simbody').innerHTML = rows.join('');
}
async function simDownload(sync){
  const r = await api('/api/sim/release');
  if (!r.ok){ await tellBox((r.msg || '查不到发布页') + '\n\n连上网以后，点状态下面「模拟」那一行再试。'); return; }
  const have = (simBrief && simBrief.have) || '';
  const text = (sync ? 'PCRCalculator 有新版本 ' + r.version + (have ? '（现在是 ' + have + '）' : '') + '。\n\n同步到新版：' : '首次设置：') +
    '从 PCRCalculator 的官方发布页下载 ' + r.asset + '（' + r.size_mb + ' MB）\n' + r.url +
    '\n\n只取出里面的 server 文件夹（模拟程序），原样使用，不改它。下好以后先体检，通过了才用' + (sync ? '；旧版留着，不通过就继续用旧版' : '') + '。' +
    '\n\n源码：' + r.source + '\n许可证：' + r.license_name + '\n' + r.license_url + (r.license ? '\n\n—— 许可证原文 ——\n' + r.license : '') +
    '\n\n同意许可证、开始下载吗？';
  if (!await askBox(text)) return;
  const x = await api(sync ? '/api/sim/sync' : '/api/sim/download', {});
  if (!x.ok && x.msg) await tellBox(x.msg);
  simRefresh();
}
function simSync(){ return simDownload(true); }
async function simFolder(){ const r = await api('/api/sim/folder', {path: $('simfolder').value}); if (r.msg) await tellBox(r.msg); loadSim(); }
async function simRestart(){ const r = await api('/api/sim/restart', {}); if (!r.ok && r.msg) await tellBox(r.msg); simRefresh(); }

// ---- 每隔一会儿问后台一次 ----
async function poll(){
  if (gone || !menu) return;
  let s;
  try { s = await api('/api/state?since=' + next); miss = 0; }
  catch (e) { if (++miss >= 4){ $('status').className = 'bad'; $('what').textContent = '后台不在了'; $('doing').textContent = '关掉这个窗口，重新双击启动。'; } return; }
  const log = $('log'), stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  const old = log.querySelector('.tail'); if (old) old.remove();
  if (s.lines.length) log.insertAdjacentText('beforeend', s.lines.join('\n') + '\n');
  if (s.tail){ const sp = document.createElement('span'); sp.className = 'tail'; sp.textContent = s.tail; log.appendChild(sp); }
  next = s.next;
  if (stick) log.scrollTop = log.scrollHeight;
  running = s.running;
  const bad = !running && s.last && (s.why || s.last.indexOf('正常') < 0);
  const hand = running && !!(s.facts || {}).hand;
  const sst = running ? null : simStatus(s.sim);      // 模拟程序没好：最上面写明（正在热身之类），功能都点不了
  $('status').className = running ? ((s.asking || hand) ? 'ask' : 'run') : sst ? sst.cls : (bad ? 'bad' : '');
  $('what').textContent = running ? (s.asking ? '在问你' : hand ? '等你动手' : '正在运行') + '：' + s.name + '（' + fmt(s.seconds) + '）' : sst ? sst.what : (s.last ? '上一项' : '空闲');
  $('doing').textContent = running ? (s.asking ? '等你回答——在下面选一个' : hand ? '有个画面认不出来——请到模拟器里手动点过去，我会接着跑' : (s.doing || '……')) : sst ? sst.doing : (s.last ? (s.why ? s.why + '　' : '') + s.last : '点「开始」');
  $('doing').title = $('doing').textContent;
  $('bstop').style.display = running ? '' : 'none';
  $('bforce').style.display = running && s.stop_asked ? '' : 'none';
  drawAsk(s);
  drawChips(s.facts || {});
  drawSimLine(s.sim);
  if (s.restart){ restartNow(); return; }
  if (!!s.first !== firstRun){ firstRun = !!s.first; drawFirst(); }
  if ($('simcard').open && s.sim && (s.sim.job || s.sim.state !== (simInfo || {}).state)) loadSim();
  if (wasRunning && !running) loadStats();
  wasRunning = running;
  setButtons();
}
window.addEventListener('pagehide', () => { if (!gone) navigator.sendBeacon('/api/bye?t=' + encodeURIComponent(T), '{}'); });
(async () => {
  const u = '/logo.png?t=' + encodeURIComponent(T);
  $('logo').src = u;
  const l = document.createElement('link'); l.rel = 'icon'; l.type = 'image/png'; l.href = u; document.head.appendChild(l);
  try { if (localStorage.getItem('xlnpcr_detail') === '1') detail(true); } catch (e) {}
  menu = await api('/api/menu');
  firstRun = !!menu.first_run;
  drawFirst(); drawHero(); drawLists(); loadStats(); drawSimLine(menu.sim); poll(); setInterval(poll, 450);
  startupPopups();
})();
