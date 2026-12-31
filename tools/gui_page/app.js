// 新龙娘pcr 的界面。后台是 tools/gui.py；这里只管把选项画出来、把点了什么告诉后台、把后台说的显示出来。
const T = new URLSearchParams(location.search).get('t') || '';
const $ = id => document.getElementById(id);
let next = 0, running = false, wasRunning = false, gone = false, miss = 0;
let menu = null, queue = [], lastQ = '';
let openingAccountBusy = false;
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
  const custom = $('o_custom_cpus'), meta = spec('custom_cpus');
  if (custom && meta){
    custom.disabled = lv !== '自定义';
    if (lv === '自定义'){
      el.textContent = '可用：1–' + meta.hi + ' 个逻辑处理器。线程由 Windows 调度；暂无等效耗时。';
      return;
    }
  }
  const fmt = v => (v >= 10 ? Math.round(v) : Math.round(v * 10) / 10) + ' 秒';
  const line = t => ['低', '中', '高'].map(k => k + '性能 ' + fmt(t / f * (eq[k] || 1))).join(' ≈ ');
  const t = Number(($('o_think') || {}).value) || 5, b = Number(($('o_boss_think') || {}).value) || 30;
  el.innerHTML = '<div>' + esc(line(t)) + '</div><div>' + esc(line(b)) + '</div>';     // 两行：判断时间、首领判断时间各一行（15:58 用户定：不要前面的说明字）
}
function drawQueue(){
  const opts = g => menu.maze.guilds.map(n => '<option' + (n === g ? ' selected' : '') + '>' + esc(n) + '</option>').join('');
  $('queue').innerHTML = queue.map(([g, n], i) =>
    '<div class="qrow"><span>' + (i + 1) + '.</span><select onchange="queueSet(' + i + ',0,this.value)">' + opts(g) + '</select>' +
    '<span>打</span><input type="number" min="1" max="50" value="' + n + '" oninput="queueSet(' + i + ',1,this.value,false)" onchange="queueSet(' + i + ',1,this.value)"><span>局</span>' +
    '<button title="去掉这一行" onclick="queueDrop(' + i + ')"' + (queue.length < 2 ? ' disabled' : '') + '>×</button></div>').join('') +
    '<button class="qadd" onclick="queueAdd()">＋ 添加公会</button><span class="qsum">共 ' + queue.reduce((a, r) => a + r[1], 0) + ' 局</span>';
}
function queueSet(i, col, v, redraw = true){
  if (col && !redraw && (v === '' || !Number.isFinite(Number(v)))) return;
  queue[i][col] = col ? Math.min(50, Math.max(1, parseInt(v, 10) || 1)) : v;
  if (redraw) drawQueue();
  savePrefsSoon();
}
function queueDrop(i){ if (queue.length > 1){ queue.splice(i, 1); drawQueue(); savePrefsSoon(); } }
function queueAdd(){ queue.push([menu.maze.guilds[0], 1]); drawQueue(); savePrefsSoon(); }
// 选项一改就记下（性能档位、判断时间这些，下次打开还是上次选的；2026-12-04 16:01 用户要的）。「使用门票」「接着打」不记，后台会去掉
let prefsTimer = 0, prefsWrite = Promise.resolve(true), prefsPending = null, prefsSeq = 0;
const prefsClient = window.crypto?.randomUUID?.() || (Date.now().toString(36) + '-' + Math.random().toString(36).slice(2));
function prefsNotice(msg){
  const el = $('prefs-save-note');
  if (!el) return;
  el.textContent = msg || '';
  el.hidden = !msg;
}
function savePrefsNow(){
  clearTimeout(prefsTimer);
  prefsTimer = 0;
  const body = prefsPending;
  if (!body) return prefsWrite;
  prefsWrite = prefsWrite.then(async () => {
    if (prefsPending !== body) return true;  // 更新的选项已有自己的保存任务
    try {
      const result = await api('/api/prefs', body);
      if (!result.ok) throw new Error(result.msg || '设置未保存。');
      if (prefsPending === body){ prefsPending = null; prefsNotice(''); }
      return true;
    } catch (e) {
      if (prefsPending === body) prefsNotice(e.message || '设置未保存，请重试。');
      return false;
    }
  });
  return prefsWrite;
}
function savePrefsSoon(){
  if (!menu || gone) return;
  prefsPending = {profile: menu.profile, client: prefsClient, seq: ++prefsSeq, opts: {...mazeOpts(false), ...openingOpts()}};
  clearTimeout(prefsTimer);
  prefsTimer = setTimeout(savePrefsNow, 120);
}
function drawHero(){
  const m = menu.maze, hero = $('hero');
  queue = spec('queue').value.map(r => [r[0], r[1]]);
  const old = hero.querySelector('details.adv');
  // 「使用门票」下面是「到多少分才结算」；「更多选项」从上到下：性能档位和判断时间（加换算那一行）→ 别的开关 → 选遗物只选高星和四个重开选项（2026-12-04 15:50 用户定）
  const perf = m.specs.filter(s => s.group === 'perf' && s.kind !== 'bool');
  const gpu = spec('gpu_acceleration');
  const rest = m.specs.filter(s => s.kind === 'bool' && s.group === 'main' && !['spend', 'resume', 'brush_before'].includes(s.key));
  const lower = m.specs.filter(s => s.kind === 'bool' && (s.group === 'pick' || s.group === 'reroll'));
  hero.innerHTML = '<h2>' + esc(m.title) + '</h2>' +
    '<div class="queue" id="queue"></div>' +
    '<div class="optrow">' + checkHtml(spec('spend'), 'spend') + '</div>' +
    '<div class="optrow">' + numberHtml(spec('settle')) + '</div>' +
    '<div class="optrow">' + checkHtml(spec('brush_before')) +
    '<button type="button" class="ghost" onclick="showOpening()">刷开局设置</button></div>' +
    '<details class="adv"' + (old && old.open ? ' open' : '') + '><summary>更多选项</summary>' +
    '<div class="optrow perf">' + perf.map(s => s.kind === 'choice' ? choiceHtml(s, ' onchange="perfNote()"') : numberHtml(s, ' oninput="perfNote()"')).join('') + '</div>' +
    '<div class="note perfnote" id="perfnote"></div>' +
    '<div class="optrow">' + checkHtml(gpu) + '</div>' +
    '<div class="note perfnote">' + esc(gpu.note) + '</div>' +
    '<div class="optrow">' + rest.map(s => checkHtml(s)).join('') + '</div>' +
    '<div class="optrow reroll">' + lower.map(s => checkHtml(s)).join('') + '</div></details>' +
    '<p id="prefs-save-note" class="note" role="status" hidden></p>' +
    '<div class="gorow"><button class="primary" data-key="maze" onclick="runMaze(false)"' + (m.ready ? '' : ' disabled') + '>开始</button>' +
    '<button class="ghost" data-key="maze" title="' + esc(spec('resume').note || spec('resume').label) + '" onclick="runMaze(true)"' + (m.ready ? '' : ' disabled') + '>接着打</button></div>';
  hero.style.display = '';
  hero.onchange = hero.oninput = savePrefsSoon;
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
  const brushSettings = openingOpts();
  if (o.brush_before && (!resume || o.spend)){
    if (!openingReady()) return;
    if (!await askBox('使用 B 服账号「' + menu.opening.selected_account + '」刷开局。请确认模拟器登录的是同一账号。\n' +
        '每局沿用排队表当前任务的公会，难度固定为 5，刷到符合条件的开局后再打。' +
        (brushSettings.opening_replace ? '\n已有的一局也可能被无报酬撤退。' : ''))) return;
  }
  Object.assign(o, brushSettings);
  if (!menu.flags.join_anim){
    if (!await askBox('第一次开始之前：\n\n请先在游戏的设定里，把黎明界迷宫里「角色加入」的动画（演出）关掉。开着的话每次有角色加入都要多等几秒，工具也更容易认错画面。\n\n关好了点「确定」，以后不再提醒。')) return;
    await api('/api/flag', {name: 'join_anim'});
    menu.flags.join_anim = true;
  }
  if (o.spend && !await askBox('注意：这一次会真实使用门票。\n\n勾了「使用门票」：每成功打完一局（打掉最终首领、结算）用 1 张门票，排队表一共 ' + laps + ' 局，最多用 ' + laps + ' 张。' +
      (o.settle > 0 ? '\n估分没到 ' + o.settle + ' 的局会撤退重打，不用门票、不算一局。' : '') + '\n确定开始吗？')) return;
  if (o.resume && !await askBox('接着打进行中的一局。\n\n游戏里如果有一局打到一半，工具会从那一局的地图接手往下打；该撤退重开的时候（某一场打了几次都没过、勾了的重开选项不满足）会把那一局撤退掉。' +
    '\n续打会先核对进度记录和当前地图。完整记录可以恢复估分' + (o.spend ? '，缺少开头记录时沿用直接打首领的规则。' : '。') +
      (o.spend ? '' : '\n没勾「使用门票」：走到最终首领跟前会询问是否继续；只有确认继续才用票。') + '\n确定开始吗？')) return;
  if (!await waitDiagnostics()) return;
  const r = await api('/api/run', {key: 'maze', opts: o, profile: menu.profile});
  if (!r.ok && r.msg) await tellBox(r.msg);
  poll();
}

function drawOpening(){
  const o = menu.opening;
  if (!o?.ready) return;
  const controls = $('opening-controls');
  const select = (key, label, choices) => `<label>${label}<select id="${key}">${choices.map(([value, caption]) =>
    `<option value="${esc(value)}" ${value === o.settings[key] ? 'selected' : ''}>${esc(caption)}</option>`).join('')}</select></label>`;
  const bosses = (key, label) => `<fieldset id="${key}" class="opening-bosses"><legend>${label}</legend>
    ${(o.bosses[key] || []).map(name => `<label><input type="checkbox" value="${esc(name)}"
      ${o.settings[key].includes(name) ? 'checked' : ''}>${esc(name)}</label>`).join('')}</fieldset>`;
  const tries = spec('opening_tries');
  const pick = key => select(key, spec(key).label, spec(key).choices.map(value => [value, value]));
  controls.innerHTML = `<p class="note">难度固定为 5。单独刷开局使用主界面排队表第一行的公会。</p>
    <div id="opening-account-controls" class="opening-login">
      <div id="opening-saved-accounts" hidden>
        <label>当前 B 服账号<select id="opening-account" onchange="changeOpeningAccount({action: 'select', username: this.value})"></select></label>
        <div class="account-actions"><button type="button" onclick="editOpeningPassword()">修改当前账号密码</button>
        <button type="button" onclick="deleteOpeningAccount()">删除当前账号</button></div>
      </div>
      <form autocomplete="off" onsubmit="saveOpeningAccount();return false">
        <label>B 服账号<input id="opening-username" type="text" maxlength="256" autocomplete="off" required></label>
        <label>密码<input id="opening-password" type="password" maxlength="256" autocomplete="new-password" required></label>
        <div class="account-actions"><button type="submit">保存并使用</button></div>
      </form>
      <p id="opening-account-status" class="note" role="status"></p>
    </div>
    <div class="training-grid">${pick('opening_area2')}${pick('opening_area35')}
    <label>刷开局次数上限<input id="opening_tries" type="number" min="${tries.lo}" max="${tries.hi}" value="${o.settings.opening_tries}" required></label></div>
    <label class="opening-check"><input id="opening_perfect" type="checkbox" ${o.settings.opening_perfect ? 'checked' : ''}>完美开局</label>
    <p class="note">要求各区域都能走通目标路线。区域 1 双角色，区域 4 双角色和双极难，区域 2、3、5 按所选格子筛选。</p>
    <label class="opening-check"><input id="opening_dual" type="checkbox" ${o.settings.opening_dual ? 'checked' : ''}>首层双角色格</label>
    <div class="training-grid">${bosses('opening_boss3', '区域 3 首领')}${bosses('opening_boss5', '区域 5 首领')}</div>
    <p class="note">每个区域可多选，命中其中一个即可。全空为任意。</p>
    <label class="opening-check"><input id="opening_replace" type="checkbox" ${o.settings.opening_replace ? 'checked' : ''}>允许放弃已有进度</label>
    <button type="button" class="primary" data-key="opening" onclick="runOpening()">开始刷开局</button>`;
  $('opening-panel').hidden = false;
  controls.onchange = controls.oninput = e => {
    if (e.target.closest('#opening-account-controls')) return;
    $('opening_dual').disabled = $('opening_perfect').checked;
    savePrefsSoon();
  };
  $('opening_dual').disabled = $('opening_perfect').checked;
  drawOpeningStatus();
}
function showOpening(){
  const panel = $('opening-panel');
  panel.open = true;
  panel.scrollIntoView({block: 'start'});
}
function openingOpts(){
  if (!$('opening_tries')) return {};
  const opts = {};
  for (const key of ['opening_area2', 'opening_area35']) opts[key] = $(key).value;
  opts.opening_tries = Number($('opening_tries').value);
  for (const key of ['opening_boss3', 'opening_boss5'])
    opts[key] = Array.from($(key).querySelectorAll('input:checked'), input => input.value);
  for (const key of ['opening_dual', 'opening_perfect', 'opening_replace']) opts[key] = $(key).checked;
  return opts;
}
function drawOpeningStatus(){
  const {accounts, selected_account, account_error} = menu.opening;
  const select = $('opening-account');
  select.replaceChildren(...accounts.map(name => new Option(name, name)));
  if (selected_account) select.value = selected_account;
  $('opening-saved-accounts').hidden = !selected_account;
  $('opening-account-status').textContent = account_error || (selected_account ? '' : '请先保存一个 B 服账号。');
}
async function changeOpeningAccount(body){
  if (running || openingAccountBusy) return false;
  openingAccountBusy = true;
  setButtons();
  try {
    if (!await savePrefsNow()) return false;
    const r = await api('/api/opening/account', body);
    if (!r.ok) { await tellBox(r.msg); return false; }
    if (r.profile !== menu.profile){
      const fresh = await api('/api/menu');
      menu = fresh;
      statsGame = '';
      statsData = null;
      statsFilters = {from: '', to: '', guild: ''};
      $('statsbody').textContent = '正在读取统计……';
      drawHero();
      drawOpening();
      drawSimLine(menu.sim);
      loadStats();
    } else {
      Object.assign(menu.opening, {accounts: r.accounts, selected_account: r.selected_account, account_error: ''});
    }
    return true;
  } catch {
    await tellBox('账号操作失败，请重试。');
    return false;
  } finally {
    openingAccountBusy = false;
    drawOpeningStatus();
    setButtons();
  }
}
async function saveOpeningAccount(){
  const username = $('opening-username'), password = $('opening-password');
  const change = changeOpeningAccount({action: 'save', username: username.value, password: password.value});
  password.value = '';
  if (await change) username.value = '';
}
function editOpeningPassword(){
  $('opening-username').value = menu.opening.selected_account;
  $('opening-password').focus();
}
async function deleteOpeningAccount(){
  const username = menu.opening.selected_account;
  if (username && await askBox('删除「' + username + '」的密码和登录会话？'))
    await changeOpeningAccount({action: 'delete', username});
}
function openingReady(){
  if (openingAccountBusy) return false;
  if (!menu.opening.selected_account) {
    showOpening();
    tellBox('刷开局需要登录。请在「刷开局」里保存账号和密码。');
    return false;
  }
  return $('opening_tries').reportValidity();
}
async function runOpening(){
  if (!openingReady()) return;
  const opts = {...openingOpts(), queue: queue.map(row => [...row])};
  const replace = opts.opening_replace ? '\n开始前已经存在的一局会被撤退，原进度会丢失。' : '';
  if (!await askBox('将使用 B 服账号「' + menu.opening.selected_account + '」。刷到后，请在模拟器登录同一账号，重新打开黎明界并点击「出发」。' +
      replace + '\n使用排队表第一行「' + opts.queue[0][0] + '」，难度 5，最多尝试 ' + opts.opening_tries + ' 次。开始吗？')) return;
  if (!await waitDiagnostics()) return;
  const r = await api('/api/run', {key: 'opening', opts, profile: menu.profile});
  if (!r.ok){ await tellBox(r.msg); return; }
  detail(true);
  poll();
}

// ---- 首次设置 ----
let firstRun = false;
function drawFirst(){
  const el = $('first');
  if (!firstRun){ el.style.display = 'none'; el.innerHTML = ''; return; }
  el.innerHTML = '<h2>首次设置</h2>' +
    '<div class="note">检查运行环境、MuMu 和游戏设置（约1分钟，不操作游戏）。</div>' +
    '<div class="gorow"><button class="primary" data-key="first_run" onclick="run(\'first_run\')">开始检查</button>' +
    '<button class="ghost" onclick="skipFirst()">跳过</button></div>';
  el.style.display = '';
  setButtons();
}
async function skipFirst(){
  if (!await askBox('不做首次设置了吗？\n\n以后这一栏不再出现。你仍可用「角色与练度」手动设置账号。')) return;
  const r = await api('/api/first_skip', {});
  if (!r.ok && r.msg){ await tellBox(r.msg); return; }
  firstRun = false; drawFirst();
}
// ---- 第一次勾「编完队自动装备特别装备」：说清楚工具要去游戏设定里改什么，同意才留着这个勾（2026-12-02 用户定）----
async function equipChanged(e){
  const box = e.target;
  if (!box.checked || (menu.flags || {}).ex_ok) return;
  const ok = await askBox('开启「自动穿戴 EX 装备」后，编队完成时使用游戏的一键装备功能。\n\n' +
    '开打前会检查游戏「设定 → 角色 → 特别装备一键装备时的排除设定」。' +
    '如果已开启，将改为关闭。其他队伍、竞技场防卫和支援角色的装备可能被换走。\n\n' +
    '其他自动装备选项沿用游戏内设置。\n\n' +
    '同意修改吗？取消则关闭本选项。');
  if (ok){ await api('/api/flag', {name: 'ex_ok'}); menu.flags.ex_ok = true; }
  else box.checked = false;
}

// ---- 「其他」和「测试」两栏 ----
function btnHtml(it){
  return '<button data-key="' + esc(it.key) + '" title="' + esc(it.desc || '') + '" onclick="run(\'' + esc(it.key) + '\')">' + esc(it.title) + '</button>';
}
// 各项只保留最近一次保存结果；其他开关的成功不能掩盖尚未保存的项目。
const diagnosticWrites = new Map();
let diagnosticWrite = Promise.resolve(true);
async function waitDiagnostics(){
  while (true){
    const current = diagnosticWrite;
    const ok = await current;
    if (current !== diagnosticWrite) continue; // 等待期间又改了设置
    if (!ok) await tellBox('诊断设置尚未保存，请重试失败的开关后再运行。');
    return ok;
  }
}
function drawDiagnostics(){
  const el = $('diagnostics');
  if (!el) return;
  const d = menu.diagnostics || {};
  const item = (name, label, note, checked) => '<label title="' + esc(note) + '"><input type="checkbox" id="d_' + name + '"' +
    (checked ? ' checked' : '') + ' onchange="setDiagnostic(\'' + name + '\',this)"> ' + esc(label) + '</label>';
  el.innerHTML = item('notify_end', '结束通知', '关闭后仍保留人工协助提醒。', d.notify_end !== false) +
    item('full_shots', '保存完整截图', '默认仅异常时导出截图。开启后保存每步截图，便于排查误识别。下次运行生效。', !!d.full_shots);
}
function setDiagnostic(name, box){
  const value = box.checked;
  box.disabled = true;
  const previous = diagnosticWrites.get(name);
  const entry = {error:'', promise:null, pending:true};
  diagnosticWrites.set(name, entry);
  const showErrors = () => {
    const note = $('diagnostics-note');
    if (note) note.textContent = Array.from(diagnosticWrites.values(), item=>item.error).filter(Boolean).join('；');
  };
  const send = async () => {
    try {
      const r = await fetch('/api/diagnostics?t=' + encodeURIComponent(T), {method:'POST',
        headers:{'Content-Type':'application/json'}, body:JSON.stringify({name,value}), keepalive:true});
      const data = await r.json();
      if (!data.ok) throw new Error(data.msg || '设置未保存。');
      menu.diagnostics = menu.diagnostics || {};
      menu.diagnostics[name] = value; // 同项请求串行，以实际成功的最后值为准
      return true;
    } catch (e) {
      entry.error = e.message || '设置未保存，请重试。';
      if (diagnosticWrites.get(name) === entry)
        box.checked = name === 'notify_end' ? menu.diagnostics?.[name] !== false : !!menu.diagnostics?.[name];
      return false;
    } finally {
      entry.pending = false;
      if (diagnosticWrites.get(name) === entry){
        box.disabled = false;
        showErrors();
      }
    }
  };
  // 其它项目立即发出 keepalive；同项重入才排在前一次之后，防止服务器写反顺序。
  entry.promise = previous?.pending ? previous.promise.then(send) : send();
  diagnosticWrite = Promise.all(Array.from(diagnosticWrites.values(), item=>item.promise)).then(values=>values.every(Boolean));
}

function drawLists(){
  drawDiagnostics();
  $('grid').innerHTML = '<button type="button" onclick="openAccount()">角色与练度</button>' +
    '<button type="button" onclick="openEnhancements()">账号强化</button>' + menu.other.map(btnHtml).join('');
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
  if (!await waitDiagnostics()) return;
  const r = await api('/api/run', {key, profile: menu.profile});
  if (!r.ok && r.msg) await tellBox(r.msg);
  detail(true);
  poll();
}
function setButtons(){
  if ($('stats-clear')) $('stats-clear').disabled = running || openingAccountBusy;
  for (const field of document.querySelectorAll('#opening-account-controls input, #opening-account-controls select, #opening-account-controls button'))
    field.disabled = running || openingAccountBusy;
  for (const b of document.querySelectorAll('button[data-key]')){
    if (b.dataset.t === undefined) b.dataset.t = b.title || '';
    const why = simWhy(b.dataset.key);
    b.disabled = running || (openingAccountBusy && ['maze', 'opening'].includes(b.dataset.key)) || (b.dataset.key === 'maze' && !menu.maze.ready) || !!why;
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
  if (key === 'opening') return '';
  const b = simBrief;
  if (!b || !b.blocked) return '';
  if (b.job === 'warm' && ['scan', 'scan_ex5', 'scan_enhancements'].includes(key)) return '';
  if (!featNeedsSim(key) && b.state === '没接模拟' && !b.missing && !b.job) return '';
  return b.blocked;
}
function simStatus(b){            // 没有在跑的功能、模拟程序又没好的时候，最上面那一栏写什么
  if (!b || !b.blocked) return null;
  if (b.job === 'download' || b.job === 'sync') return {cls: 'run', what: '正在下载模拟程序', doing: b.text + '，下完才能操作'};
  if (b.missing) return {cls: 'ask', what: '未安装模拟程序', doing: '在「模拟」中选择本地路径或下载安装'};
  if (b.job === 'start' || b.state === '模拟正在准备')
    return {cls: 'run', what: '模拟正在准备', doing: 'PCRCalculator 在加载数据（' + (b.waited || 0) + ' 秒），加载后自动热身'};
  if (b.job === 'warm'){
    const w = b.warm || [0, 0];
    return {cls: 'run', what: '正在热身', doing: '正在加载角色和关卡资源' + (w[1] ? '（' + w[0] + '/' + w[1] + ' 场）' : '') + '，可扫描账号数据'};
  }
  return {cls: 'bad', what: '没接模拟', doing: (b.reason || '模拟程序没接上') + '，点击「模拟」重启'};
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
  const finalTicket = text.match(/^【最终首领确认】\s*(.*?)\s*\[stop\/ticket\]$/);
  if (finalTicket) return {text: finalTicket[1],
    choices: [['stop', '停止并保留本局'], ['ticket', '继续打完（用 1 张票）']], free: false};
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
async function stop(force){ if (force && !await askBox('强制结束会立刻掐掉这一项，未导出的内存截图也会丢失。如果它正在点游戏，手指可能还按着，回游戏里看一眼。确定吗？')) return; await api('/api/stop', {force: !!force}); }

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
  if (f.hand) c.push('<span class="chip gold"><b>画面未识别，请手动操作</b></span>');
  if (f.score) c.push('<span class="chip gold">预计通关分数 <b>' + esc(f.score) + '</b> 分</span>');
  $('chips').innerHTML = c.join(''); $('chips').className = c.length ? 'on' : '';
}

// ---- 统计 ----
function tbl(head, rows){
  return '<table class="st"><tr>' + head.map(h => '<th>' + esc(h) + '</th>').join('') + '</tr>' +
    rows.map(r => '<tr>' + r.map(c => '<td>' + esc(c === null || c === undefined ? '—' : c) + '</td>').join('') + '</tr>').join('') + '</table>';
}
let statsData = null, statsGame = '';
let statsFilters = {from: '', to: '', guild: ''};
const relicSeries = ['加速', '削弱', '暴击', '强化', '守备'];
function gameDuration(seconds){
  if (seconds == null) return '未记录';
  const total = Math.round(seconds);
  return `${Math.floor(total / 60)} 分 ${total % 60} 秒`;
}
function gameScore(score){ return score == null ? '未记录' : Number(score).toLocaleString('zh-CN') + ' 分'; }
function gameDate(at){
  return new Date(at * 1000).toLocaleString('zh-CN', {year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'});
}
async function loadStats(){
  const profile = menu.profile;
  try {
    const data = await api('/api/stats');
    if (profile !== menu.profile || data.profile !== profile) return;
    statsData = data;
    drawStats();
  } catch {
    if (profile === menu.profile) $('statsbody').textContent = '统计读取失败。';
  }
}
function selectStatsGame(id){ statsGame = id; drawStats(); }
function statsGames(){
  const {from, to, guild} = statsFilters;
  const start = from ? new Date(from + 'T00:00:00').getTime() : -Infinity;
  const end = to ? new Date(to + 'T00:00:00') : null;
  if (end) end.setDate(end.getDate() + 1);
  return statsData.games.filter(game => game.at * 1000 >= start && (!end || game.at * 1000 < end.getTime()) &&
    (!guild || guild === (game.guild ?? '未记录')));
}
function setStatsFilter(key, value){
  statsFilters[key] = value;
  drawStats();
  $('stats-' + key)?.focus();
}
function stepStatsGame(step){
  const games = statsGames();
  const index = games.findIndex(game => game.id === statsGame);
  const next = games[index + step];
  if (next) selectStatsGame(next.id);
}
function goldChestLabel(game){
  if (!Object.prototype.hasOwnProperty.call(game, 'initial_gold_chests')) return '未记录';
  if (!Number.isInteger(game.initial_gold_chests) || game.initial_gold_chests < 0) return '未确认';
  return game.initial_gold_chests + ' 个';
}
function drawStats(){
  const games = statsGames();
  if (!games.some(game => game.id === statsGame)) statsGame = games[0]?.id || '';
  const index = games.findIndex(record => record.id === statsGame);
  const game = games[index];
  const guilds = Array.from(new Set(statsData.games.map(game => game.guild ?? '未记录'))).sort((a, b) => a.localeCompare(b, 'zh-CN'));
  let h = '<div class="stats-filters"><label>开始日期<input type="date" id="stats-from" value="' + esc(statsFilters.from) +
    '" onchange="setStatsFilter(\'from\',this.value)"></label>' +
    '<label>结束日期<input type="date" id="stats-to" value="' + esc(statsFilters.to) +
    '" onchange="setStatsFilter(\'to\',this.value)"></label>' +
    '<label>公会<select id="stats-guild" onchange="setStatsFilter(\'guild\',this.value)"><option value="">全部公会</option>' +
    guilds.map(guild => '<option value="' + esc(guild) + '"' + (guild === statsFilters.guild ? ' selected' : '') +
      '>' + esc(guild) + '</option>').join('') + '</select></label>' +
    '<div class="account-actions"><button type="button" onclick="loadStats()">刷新</button>' +
    (statsData.games.length ? '<button id="stats-clear" type="button" onclick="clearStats()">清除记录</button>' : '') + '</div></div>';
  if (game) {
    const wins = games.filter(row => row.cleared);
    const scores = wins.map(row => row.actual_score).filter(Number.isFinite);
    const times = wins.filter(row => !row.partial).map(row => row.seconds).filter(Number.isFinite);
    const avg = values => values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null;
    h += '<div class="stats-columns">' + tbl(['通关次数', '未通关次数', '平均通关用时'],
      [[wins.length, games.length - wins.length, gameDuration(avg(times))]]) +
      tbl(['平均实得分', '最高实得分', '得分记录'],
      [[gameScore(scores.length ? Math.round(avg(scores)) : null), gameScore(scores.length ? Math.max(...scores) : null), scores.length + ' 局']]) + '</div>';
    if (times.length < wins.length) h += '<p>平均用时按 ' + times.length + ' 局有全程用时的通关记录计算。</p>';
    h += '<label>选择单局<select id="stats-run" onchange="selectStatsGame(this.value)">' + games.map(row =>
      '<option value="' + esc(row.id) + '"' + (row.id === statsGame ? ' selected' : '') + '>' +
        esc((row.approximate_at ? '约 ' : '') + gameDate(row.at) + ' · ' + (row.guild ?? '公会未记录') +
          ' · 第 ' + row.number + ' 局 · ' + (row.cleared ? '通关' : row.result)) + '</option>').join('') + '</select></label>';
    h += '<div class="account-actions"><button id="stats-prev" type="button" onclick="stepStatsGame(1)"' + (index + 1 === games.length ? ' disabled' : '') + '>上一局</button>' +
      '<button id="stats-next" type="button" onclick="stepStatsGame(-1)"' + (index === 0 ? ' disabled' : '') + '>下一局</button></div>';
    const duration = gameDuration(game.seconds);
    const lines = [
      ['公会', game.guild ?? '未记录'],
      ['结果', game.result || (game.cleared ? '通关' : '未通关')],
      ['实得分', gameScore(game.actual_score)],
      ['获得角色', game.characters == null ? '未记录' : game.characters + ' 名'],
      ['获得遗物', game.relics == null ? '未记录' : game.relics + ' 件'],
      ['初始金箱', goldChestLabel(game)],
      [game.partial ? '接手后用时' : '用时', game.approximate_time && game.seconds != null ? '约 ' + duration : duration],
      ['第 3 层击败首领', game.bosses?.['3'] ?? '未记录'],
      ['第 5 层击败首领', game.bosses?.['5'] ?? '未记录'],
    ];
    h += '<div class="stats-columns"><section>' + tbl(['本局详情', '记录'], lines);
    if (game.reason && game.reason !== game.result) h += '<p>' + esc(game.reason) + '</p>';
    h += '</section><section><h4>遗物强化</h4>' + tbl(['系列', '等级', '标记'], relicSeries.map(name => {
      const strength = game.strength?.[name];
      return [name, strength?.level ?? '未记录', strength?.marks ?? '—'];
    })) + '</section></div>';
  } else {
    h += statsData.games.length ? '<p>筛选范围内没有单局记录。</p>' : '<p>当前账号还没有单局记录。</p>';
  }
  $('statsbody').innerHTML = h;
  setButtons();
}
async function clearStats(){
  const profile = menu.profile;
  if (!await askBox('清除当前账号的单局记录和成绩？详细日志与截图会保留。')) return;
  try {
    const r = await api('/api/stats/clear', {profile});
    if (!r.ok) await tellBox(r.msg);
    else statsGame = '';
  } catch { await tellBox('清除统计失败。'); }
  await loadStats();
}

// ---- PCRCalculator 设置 ----
let simInfo = null, simBrief = null;
let dismissedSimUpgrade = '', dismissingSimUpgrade = false;
function drawSimUpgrade(notice){
  const box = $('sim-upgrade-notice');
  const show = !!notice && notice.version + ':' + notice.profile !== dismissedSimUpgrade;
  box.hidden = $('sim-upgrade-badge').hidden = !show;
  if (!show) return;
  const title = $('sim-upgrade-title');
  const cnDate = v => v.replace(/^(\d{4})(\d{2})(\d{2})(\d{2})(\d{2})$/, '$1-$2-$3 $4:$5');
  const text = '国服数据已更新：' + cnDate(notice.previous) + ' → ' + cnDate(notice.version);
  if (title.textContent !== text) title.textContent = text;
  const progress = $('sim-upgrade-progress');
  const line = notice.remaining == null ? '暂无法核对角色库，请加载最新国服数据并登记角色。'
    : '当前档案：' + notice.remaining + ' 名未满练，' + notice.unopened + ' 名有专武未开'
      + (notice.unknown ? '，另有 ' + notice.unknown + ' 名资料未确认。' : '。');
  if (progress.textContent !== line) progress.textContent = line;
}
async function dismissSimUpgrade(){
  const notice = simBrief?.upgrade_notice;
  if (!notice || dismissingSimUpgrade) return;
  const button = $('sim-upgrade-dismiss');
  dismissingSimUpgrade = button.disabled = true;
  try {
    const r = await api('/api/sim/upgrade-seen', {version: notice.version, profile: notice.profile});
    if (!r.ok) { await tellBox(r.msg); return; }
    dismissedSimUpgrade = notice.version + ':' + notice.profile;
    drawSimUpgrade(simBrief?.upgrade_notice);
  } catch { await tellBox('未能保存提醒状态，请重试。'); }
  finally { dismissingSimUpgrade = button.disabled = false; }
}
function drawSimLine(b){
  if (!b) return;
  simBrief = b;
  const cls = b.job ? 'wait' : (b.state === '在' || b.idle) ? 'ok' : 'bad';
  $('simline').className = cls + ' act';
  $('simline').title = '配置 PCRCalculator 路径、下载或重启';
  $('simtxt').textContent = b.missing && !b.job ? '模拟：点此选择本地路径或下载安装' : '模拟：' + b.text;
  $('cn').textContent = b.cn ? '国服数据：' + b.cn : '';
  $('simsum').textContent = b.newer ? '有新版' : '';
  updateSimControls();
  drawSimUpgrade(b.upgrade_notice);
}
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
  await until(() => simBrief && (simBrief.missing || simBrief.state !== '没接模拟'), 15);
  if (simBrief?.missing && !simBrief.job) simClick();

}
async function restartNow(){         // 新龙娘pcr 换上了新版本：这个窗口关掉，后台会重新打开一个新的
  if (gone) return;
  gone = true;
  try {
    const result = await api('/api/restart', prefsPending ? {prefs: prefsPending} : {});
    if (!result.ok){ gone = false; prefsNotice(result.msg || '重启前没能保存设置。'); return; }
  } catch (e) { gone = false; prefsNotice('重启前没能保存设置。'); return; }
  document.body.innerHTML = '<div style="padding:28px;font-size:14px">更新完成，正在打开新窗口。</div>';
  setTimeout(() => { try { window.close(); } catch (e) {} }, 400);
}
function simClick(){
  detail(false);
  const card = $('simcard');
  card.open = true;
  card.scrollIntoView({block: 'nearest'});
  $('simfolder').focus({preventScroll: true});
}
function updateSimControls(){
  const info = simInfo || menu?.sim || {};
  const locked = running || !!simBrief?.job;
  $('simuse').disabled = $('simclear').disabled = $('simdownload').disabled = $('simrestart').disabled = locked;
  $('simclear').hidden = !!(!info.own);
  $('simdownload').hidden = !!info.own;
  $('simdownload').textContent = simBrief?.newer ? '同步新版' : '下载安装';
  $('simrestart').hidden = !info.folder;
  const path = info.folder ? (info.own ? '本地安装 · ' : '已下载 · ') + info.folder : '';
  $('simcurrent').textContent = [path, simBrief?.reason].filter(Boolean).join('\n');
}
async function loadSim(){
  try {
    simInfo = await api('/api/sim');
    $('simfolder').value = simInfo.own ? simInfo.folder : '';
    updateSimControls();
  } catch {
    $('simmessage').textContent = '读取模拟设置失败。';
  }
}
async function simDownload(){
  const sync = !!simBrief?.newer;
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
  if (x.ok) poll();
}
async function simFolder(clear = false){
  const path = clear ? '' : $('simfolder').value.trim();
  if (!clear && !path){ $('simmessage').textContent = '请填写本地路径。'; return; }
  try {
    const r = await api('/api/sim/folder', {path});
    $('simmessage').textContent = r.msg || '已保存，正在启动模拟程序。';
    if (r.ok){ await loadSim(); poll(); }
  } catch { $('simmessage').textContent = '保存模拟设置失败。'; }
}
async function simBrowse(){
  const button = $('simbrowse'), input = $('simfolder'), status = $('simmessage');
  button.disabled = true;
  status.textContent = '请在目录选择窗口中选择 PCRCalculator 安装目录。';
  try {
    const result = await api('/api/sim/browse', {path: input.value});
    status.textContent = result.ok ? (result.folder ? '已选择目录。点「使用路径」生效。' : '') : result.msg;
    if (result.ok && result.folder) input.value = result.folder;
  } catch { status.textContent = '目录选择失败，请重试。'; }
  finally { button.disabled = false; }
}
async function simRestart(){
  const r = await api('/api/sim/restart', {});
  $('simmessage').textContent = r.ok ? '正在重启模拟程序。' : r.msg;
  poll();
}

let accountEditor = null;
const basicTraining = [
  ['level', '等级', 1, 999], ['rank', '品级 / Rank', 1, 99], ['rarity', '星级', 1, 6],
  ['love', '好感度', 0, 12], ['uniqueEqLv', '专武 1（0 未装备）', 0, 999], ['uniqueEq2Lv', '专武 2（-1 未装备）', -1, 5],
];
const uniqueFilters = [
  {id: 'account-ue1', available: 'ue1', key: 'uniqueEqLv', unopened: 0, label: '专一'},
  {id: 'account-ue2', available: 'ue2', key: 'uniqueEq2Lv', unopened: -1, label: '专二'},
];
const talentNames = ['', '火', '水', '风', '光', '暗'];
const skillNames = ['UB', '技能 1', '技能 2', 'EX 技能'];
const defaultTraining = () => ({level: 1, rank: 1, rarity: 3, love: 0, uniqueEqLv: 0, uniqueEq2Lv: -1,
  equipLevel: Array(6).fill(-1), skillLevel: Array(4).fill(1)});

async function openAccount(){
  if ($('account-editor').open) return;
  try {
    const data = await api('/api/account');
    if (!data.ok){ await tellBox(data.msg); return; }
    accountEditor = {...data, byId: new Map(data.rows.map(row => [row.id, row])), changed: new Map(), busy: false};
    $('account-search').value = '';
    $('account-element').value = '';
    for (const {id} of uniqueFilters) $(id).value = '';
    setRosterFilter('all');
    $('account-filter').querySelector('[value="training"]').disabled = !data.limits?.level;
    showRoster();
    $('account-editor').showModal();
    $('account-search').focus();
  } catch { await tellBox('读取角色与练度失败。'); }
}
function closeAccount(){
  if (accountEditor.busy) return;
  if ((accountEditor.changed.size || !$('account-training').hidden) && !window.confirm('放弃本次未保存的编辑？')) return;
  $('account-editor').close();
}
$('account-editor').addEventListener('cancel', e => { e.preventDefault(); closeAccount(); });
$('account-search').addEventListener('input', drawRoster);
$('account-element').addEventListener('change', drawRoster);
for (const {id} of uniqueFilters) $(id).addEventListener('change', drawRoster);
$('account-filter').addEventListener('click', e => {
  const button = e.target.closest('button');
  if (button && !button.disabled){ setRosterFilter(button.value); drawRoster(); }
});

function setRosterFilter(filter){
  accountEditor.filter = filter;
  for (const button of $('account-filter').querySelectorAll('button')) button.setAttribute('aria-pressed', String(button.value === filter));
}

function currentTraining(row){
  return accountEditor.changed.has(row.id) ? accountEditor.changed.get(row.id) : row.training;
}
function setTraining(row, build){
  if (JSON.stringify(build) === JSON.stringify(row.training)) accountEditor.changed.delete(row.id);
  else accountEditor.changed.set(row.id, build);
}
function uniqueLevel(row, build, rule){
  if (!build || !row[rule.available]) return null;
  return Number.isInteger(build[rule.key]) ? build[rule.key] : rule.unopened;
}
function matchesUniqueFilter(row, build, rule, value){
  if (value === '') return true;
  const level = uniqueLevel(row, build, rule);
  if (level === null) return false;
  if (value === 'unopened') return level <= rule.unopened;
  if (value === 'opened') return level > rule.unopened;
  return level > rule.unopened && String(level) === value;
}
function refreshUniqueFilters(){
  for (const rule of uniqueFilters){
    const select = $(rule.id), chosen = select.value;
    const levels = new Set(accountEditor.rows.map(row => uniqueLevel(row, currentTraining(row), rule))
      .filter(level => level !== null && level > rule.unopened));
    // 编辑最后一个匹配项后保留当前筛选，避免突然跳回全部角色。
    if (/^\d+$/.test(chosen)) levels.add(Number(chosen));
    const options = '<option value="">不限</option><option value="unopened">未开</option><option value="opened">已开</option>' +
      [...levels].sort((a, b) => a - b).map(level => '<option value="' + level + '">' + level + (rule.unopened < 0 ? ' 星' : ' 级') + '</option>').join('');
    if (select.dataset.options !== options){
      select.innerHTML = options;
      select.value = chosen;
      select.dataset.options = options;
    }
  }
}
function matchingRows(){
  const query = $('account-search').value.trim().toLowerCase();
  const element = $('account-element').value;
  const uniqueValues = uniqueFilters.map(rule => $(rule.id).value);
  return accountEditor.rows.filter(row => {
    if (!(String(row.id).includes(query) || row.name.toLowerCase().includes(query)) || (element !== '' && row.talent !== Number(element))) return false;
    const build = currentTraining(row);
    return matchesTrainingFilter(row, build) && uniqueFilters.every((rule, i) => matchesUniqueFilter(row, build, rule, uniqueValues[i]));
  });
}
function matchesTrainingFilter(row, build){
  const {filter, limits} = accountEditor;
  if (filter === 'owned') return !!build;
  if (filter === 'unowned') return !build;
  if (filter !== 'training') return true;
  if (!build || !limits?.level || row.maxRank == null) return false;
  return build.level < limits.level || build.rank < row.maxRank || build.rarity < (row.six ? 6 : 5) ||
    build.love < (row.six ? 12 : 8) || build.skillLevel.some(v => v < limits.level) ||
    (row.ue1 && build.uniqueEqLv < limits.uniqueEqLv) || (row.ue2 && build.uniqueEq2Lv < limits.uniqueEq2Lv) ||
    (build.rank === row.maxRank && row.maxGear?.some((v, i) => build.equipLevel[i] < v));
}
function drawRoster(){
  refreshUniqueFilters();
  const list = $('account-list'), top = list.scrollTop;
  const rows = matchingRows();
  list.innerHTML = rows.map(row => {
    const build = currentTraining(row);
    const unique = uniqueFilters.flatMap(rule => {
      const level = uniqueLevel(row, build, rule);
      return level === null ? [] : [rule.label + (level <= rule.unopened ? '未开' : ' ' + level + (rule.unopened < 0 ? ' 星' : ' 级'))];
    });
    const summary = [talentNames[row.talent], ...unique, build ? `Lv.${build.level} · R${build.rank} · ${build.rarity}★` : ''].filter(Boolean).join(' · ');
    return `<div class="account-row"><label><input type="checkbox" ${build ? 'checked' : ''} onchange="toggleOwned(${row.id},this.checked)">
      <span>${esc(row.name)}<small>${esc(summary)}</small></span></label>
      <button type="button" ${build ? '' : 'disabled'} onclick="editTraining(${row.id})" aria-label="编辑${esc(row.name)}练度">编辑</button></div>`;
  }).join('') || '<p class="note">没有符合条件的角色。</p>';
  list.scrollTop = top;
  const count = accountEditor.rows.filter(currentTraining).length;
  $('account-count').textContent = `自有 ${count} 人`;
  $('account-save').disabled = !accountEditor.changed.size || accountEditor.busy;
}
function toggleOwned(id, checked){
  const row = accountEditor.byId.get(id);
  setTraining(row, checked ? (row.training || defaultTraining()) : null);
  drawRoster();
}
function selectMatching(){
  for (const row of matchingRows()) if (!currentTraining(row)) setTraining(row, defaultTraining());
  drawRoster();
}
function showRoster(message){
  $('account-title').textContent = '角色与练度';
  $('account-overview').hidden = false;
  $('account-training').hidden = true;
  $('account-save').hidden = false;
  $('account-message').textContent = message || (accountEditor.catalog ? '' : '角色目录尚未就绪。选好 PCRCalculator 并加载国服数据后，可在这里添加角色。');
  drawRoster();
}
function trainingInput([key, label, min, max], value, disabled = false, required = false){
  return `<label>${label}<input type="number" name="${key}" min="${min}" max="${max}" step="1" value="${value ?? ''}"
    ${disabled ? 'disabled' : ''} ${required && !disabled ? 'required' : ''}></label>`;
}
function editTraining(id){
  const row = accountEditor.byId.get(id), build = row ? currentTraining(row) : null;
  const bulk = id === null;
  const count = accountEditor.rows.filter(currentTraining).length;
  if (bulk && !count){ $('account-message').textContent = '请先勾选自有角色。'; return; }
  if (!bulk && !build) return;
  $('account-overview').hidden = true;
  $('account-save').hidden = true;
  $('account-message').textContent = '';
  $('account-title').textContent = bulk ? `批量设置 · ${count} 人` : row.name;
  const form = $('account-training');
  const limits = accountEditor.limits || {};
  const basic = basicTraining.map(spec => {
    const [key, label, min, max] = spec;
    const currentMax = (key === 'rank' ? row?.maxRank : null) ?? limits[key] ?? max;
    const cap = Math.max(key === 'rarity' && row && !row.six ? 5 : currentMax, build?.[key] ?? min);
    const disabled = (key === 'uniqueEqLv' && row?.ue1 === false) || (key === 'uniqueEq2Lv' && row?.ue2 === false);
    return trainingInput([key, label, min, cap], build?.[key], disabled, !bulk);
  });
  const details = bulk
    ? `${trainingInput(['equip', '装备强化（-1 未装备）', -1, 5])}<label class="account-check"><input type="checkbox" name="matchSkills" checked>技能等级随角色等级</label>`
    : `<fieldset><legend>技能等级</legend><div class="training-grid">${skillNames.map((name, i) => trainingInput(['skill' + i, name, 1, 999], build.skillLevel[i], false, true)).join('')}</div></fieldset>
       <fieldset><legend>普通装备（-1 未装备，0～5 强化星）</legend><div class="training-grid">${build.equipLevel.map((value, i) => trainingInput(['equip' + i, '槽 ' + (i + 1), -1, 5], value, false, true)).join('')}</div></fieldset>`;
  form.innerHTML = `${bulk ? `<p class="note">填写的项目应用到所有自有角色，留空保留原值。</p>
    <div class="account-actions"><button type="button" onclick="fillMaxTraining()" ${limits.level && limits.rank ? '' : 'disabled'}>填入当前版本满练</button>
    <small>${limits.level ? '国服 ' + esc(accountEditor.version) : '等待 PCRCalculator 加载版本资料'}</small></div>` : ''}
    <div class="training-grid">${basic.join('')}${bulk ? details : ''}</div>
    ${bulk ? `<fieldset><legend>应用装备强化的槽位</legend><div class="account-actions">${Array.from({length: 6}, (_, i) =>
      `<label><input type="checkbox" name="gearSlot" value="${i}" checked>${i + 1}</label>`).join('')}</div></fieldset>` : details}
    <div class="account-actions"><button type="button" onclick="showRoster()">返回</button>
    <button type="submit" class="primary">${bulk ? '应用到所有自有角色' : '应用到此角色'}</button></div>`;
  form.onsubmit = e => { e.preventDefault(); applyTraining(row, new FormData(form)); };
  form.dataset.maxTemplate = '';
  form.hidden = false;
  form.scrollTop = 0;
  form.elements.level.focus({preventScroll: true});
}
function fillMaxTraining(){
  const limits = accountEditor.limits, form = $('account-training');
  if (!limits.level || !limits.rank) return;
  for (const [key, value] of Object.entries({...limits, rarity: 6, love: 12})){
    if (form.elements.namedItem(key)) form.elements[key].value = value;
  }
  form.elements.matchSkills.checked = true;
  form.querySelectorAll('[name="gearSlot"]').forEach(input => { input.checked = true; });
  form.dataset.maxTemplate = '1';
  $('account-message').textContent = '已填入当前版本上限。应用时会按角色适配星级、好感、专武和可用装备槽。';
}
function applyTraining(row, values){
  const selected = row ? [row] : accountEditor.rows.filter(currentTraining);
  const bulk = !row;
  const maxTemplate = bulk && $('account-training').dataset.maxTemplate === '1';
  const gearSlots = new Set(values.getAll('gearSlot').map(Number));
  const draft = [];
  for (const unit of selected){
    const build = {...currentTraining(unit)};
    for (const [key] of basicTraining){
      const value = values.get(key);
      if (value === null || value === '') continue;
      if ((key === 'uniqueEqLv' && !unit.ue1) || (key === 'uniqueEq2Lv' && !unit.ue2)) continue;
      build[key] = bulk && key === 'rarity' && !unit.six ? Math.min(5, Number(value)) : Number(value);
    }
    if (bulk){
      if (unit.maxRank && values.get('rank')) build.rank = Math.min(build.rank, unit.maxRank);
      if (maxTemplate && values.get('love') && !unit.six) build.love = Math.min(build.love, 8);
      if (values.get('equip') !== '') build.equipLevel = build.equipLevel.map((value, i) => gearSlots.has(i) ? Number(values.get('equip')) : value);
      if (unit.maxGear && build.rank === unit.maxRank){
        const changedRank = currentTraining(unit).rank !== build.rank;
        build.equipLevel = build.equipLevel.map((value, i) => (values.get('equip') !== '' && gearSlots.has(i)) || changedRank
          ? Math.min(value, unit.maxGear[i]) : value);
      }
      if (values.has('matchSkills') && values.get('level') !== '') build.skillLevel = Array(4).fill(build.level);
    } else {
      build.equipLevel = Array.from({length: 6}, (_, i) => Number(values.get('equip' + i)));
      build.skillLevel = Array.from({length: 4}, (_, i) => Number(values.get('skill' + i)));
    }
    if (build.skillLevel.some(level => level > build.level)){
      $('account-message').textContent = `${unit.name}的技能等级不能高于角色等级。`;
      return;
    }
    draft.push([unit, build]);
  }
  for (const [unit, build] of draft) setTraining(unit, build);
  showRoster(`已应用到 ${draft.length} 个角色。点击「保存账号」写入练度。`);
}
async function saveAccount(){
  if (!accountEditor.changed.size || accountEditor.busy) return;
  accountEditor.busy = true;
  $('account-save').disabled = true;
  try {
    const {revision, version, changed, profile} = accountEditor;
    const r = await api('/api/account', {revision, version, changes: Object.fromEntries(changed), profile});
    if (!r.ok){ $('account-message').textContent = r.msg; return; }
    $('account-editor').close();
    await tellBox(r.msg);
  } catch { $('account-message').textContent = '保存账号失败，请重试。'; }
  finally { accountEditor.busy = false; $('account-save').disabled = !accountEditor.changed.size; }
}

let enhancements = null;
async function openEnhancements(){
  if ($('enhancement-editor').open) return;
  try {
    const data = await api('/api/enhancements');
    if (!data.ok){ await tellBox(data.msg); return; }
    enhancements = {...data, edits: {}, busy: false};
    drawEnhancements();
    $('enhancement-message').textContent = '';
    $('enhancement-editor').showModal();
  } catch { await tellBox('读取账号强化失败。'); }
}
function closeEnhancements(){
  if (enhancements.busy) return;
  if (Object.keys(enhancements.edits).length && !window.confirm('放弃未保存的账号强化？')) return;
  $('enhancement-editor').close();
}
$('enhancement-editor').addEventListener('cancel', e => { e.preventDefault(); closeEnhancements(); });

function boostInput(name, caption, max, value = '', min = 0){
  return trainingInput([name, caption, min, max], value);
}
function drawEnhancements(){
  const d = enhancements;
  $('enhancement-form').innerHTML = `<p class="note">国服 ${esc(d.version)}</p>
    <fieldset><legend>属性等级</legend><div class="training-grid">${d.attributes.map(a => boostInput('attr' + a.id, a.name, Math.max(d.attributeMax, a.level), a.level)).join('')}</div></fieldset>
    <fieldset><legend>属性技能和大师技能</legend><div class="training-grid">
      ${boostInput('pages', '属性技能已点满页数', d.pages, d.completedPages)}
      ${boostInput('masters', '大师技能已点满个数', d.masters, d.masterCount)}
    </div>${d.pages ? `<details class="boost-details"><summary>逐节点调整属性技能</summary>
      <label>页 <select id="boost-page">${Array.from({length: d.pages}, (_, i) => `<option value="${i + 1}">${i + 1}</option>`).join('')}</select></label>
      <div id="boost-nodes" class="training-grid boost-nodes"></div></details>` : ''}</fieldset>
    <fieldset><legend>职能精通</legend><div class="training-grid">
      ${boostInput('roleLevel', '统一槽位等级', Math.max(0, ...d.roles.flatMap(r => r.slots.map(s => s.limits[0]))))}
      ${boostInput('roleStars', '统一强化星数', Math.max(0, ...d.roles.flatMap(r => r.slots.map(s => s.limits[1]))))}</div>
      <div class="account-actions"><button type="button" onclick="fillMastery()" ${d.roles.length ? '' : 'disabled'}>应用到全部槽位</button></div>
      ${d.roles.map(r => `<details class="boost-details"><summary>${esc(r.name)}</summary><div class="training-grid">${r.slots.map(s =>
        boostInput('slotLevel' + s.id, '槽 ' + s.label + ' 等级', Math.max(s.limits[0], s.value[0]), s.value[0]) +
        boostInput('slotStars' + s.id, '槽 ' + s.label + ' 强化', Math.max(s.limits[1], s.value[1]), s.value[1])).join('')}</div></details>`).join('')}
    </fieldset>
    <fieldset><legend>黎明界阿尔法强化</legend><details class="boost-details"><summary>选择已解锁的节点</summary>
      <div class="account-actions"><button type="button" onclick="selectAlpha(true)">全选</button><button type="button" onclick="selectAlpha(false)">清空</button></div>
      <div class="training-grid boost-nodes">${d.alpha.map(n => `<label><input type="checkbox" name="alpha" value="${n.id}" ${n.active ? 'checked' : ''}>${esc(n.label)}</label>`).join('')}</div>
    </details></fieldset>
    <div class="account-actions"><button id="enhancement-save" class="primary" type="submit">保存强化</button></div>`;
  $('enhancement-form').oninput = updateBoostDraft;
  if ($('boost-page')){
    $('boost-page').onchange = drawBoostNodes;
    drawBoostNodes();
  }
}
function drawBoostNodes(){
  const d = enhancements;
  const page = Number($('boost-page').value);
  $('boost-nodes').innerHTML = d.talentNodes.filter(n => n.page === page).map(n => {
    const baseline = d.edits.pages === undefined ? n.level : n.page <= d.edits.pages ? n.max : 0;
    return boostInput('node' + n.id, '节点 ' + n.id, n.max, d.edits.talentNodes?.[n.id] ?? baseline);
  }).join('');
}
function updateBoostDraft(event){
  const {name, value} = event.target;
  const d = enhancements, form = $('enhancement-form'), edits = d.edits;
  if (name === 'alpha'){
    edits.alpha = new FormData(form).getAll('alpha').map(Number);
    return;
  }
  if (name === 'pages' || name === 'masters'){
    if (value === '') delete edits[name];
    else edits[name] = Number(value);
    if (name === 'pages' && $('boost-page')) drawBoostNodes();
    return;
  }
  const attribute = /^attr(\d+)$/.exec(name);
  const node = /^node(\d+)$/.exec(name);
  const slot = /^slot(?:Level|Stars)(\d+)$/.exec(name);
  if (attribute) (edits.attributes ??= {})[attribute[1]] = value === '' ? null : Number(value);
  if (node) (edits.talentNodes ??= {})[node[1]] = value === '' ? null : Number(value);
  if (slot){
    const id = slot[1];
    (edits.roles ??= {})[id] = ['slotLevel', 'slotStars'].map(prefix => {
      const v = form.elements[prefix + id].value;
      return v === '' ? null : Number(v);
    });
  }
}
function fillMastery(){
  const form = $('enhancement-form');
  const level = form.elements.roleLevel, stars = form.elements.roleStars;
  if (!level.reportValidity() || !stars.reportValidity() || level.value === '' || stars.value === ''){
    $('enhancement-message').textContent = '请填写槽位等级和强化星数。';
    return;
  }
  if (Number(level.value) === 0 && Number(stars.value) > 0){
    $('enhancement-message').textContent = '未解锁的槽位强化须为 0。';
    return;
  }
  const roles = enhancements.edits.roles ??= {};
  for (const slot of enhancements.roles.flatMap(r => r.slots)){
    const values = [Math.min(+level.value, slot.limits[0]), Math.min(+stars.value, slot.limits[1])];
    roles[slot.id] = values;
    form.elements['slotLevel' + slot.id].value = values[0];
    form.elements['slotStars' + slot.id].value = values[1];
  }
  $('enhancement-message').textContent = '已填写全部职能槽位，保存后生效。';
}
function selectAlpha(on){
  const inputs = Array.from($('enhancement-form').querySelectorAll('[name="alpha"]'));
  for (const input of inputs) input.checked = on;
  enhancements.edits.alpha = on ? inputs.map(input => Number(input.value)) : [];
}
async function saveEnhancements(event){
  event.preventDefault();
  const d = enhancements;
  if (d.busy) return;
  if (!Object.keys(d.edits).length){ $('enhancement-editor').close(); return; }
  d.busy = $('enhancement-save').disabled = true;
  try {
    const r = await api('/api/enhancements', {revision: d.revision, version: d.version, changes: d.edits, profile: d.profile});
    if (!r.ok){ $('enhancement-message').textContent = r.msg; return; }
    $('enhancement-editor').close();
    await tellBox(r.msg);
  } catch { $('enhancement-message').textContent = '保存账号强化失败，请重试。'; }
  finally { d.busy = $('enhancement-save').disabled = false; }
}

// 只替换界面展示，不改原始日志、结构化 method 或历史数据。
function displayLog(text){ return text.replaceAll('快速模式', '高效模式').replaceAll('按期望分数购买（V1.05）', '按预期得分购买'); }

// ---- 存储与缓存：查询只读快照，不在浏览器内遍历文件 ----
let storageInfo = null, storagePending = false, storageLimitEdited = false, storageTimer = 0, storageReading = false, storageReadDone = null, storageRefreshRequested = false;
function storageSize(bytes){
  if (bytes == null || !Number.isFinite(Number(bytes)) || Number(bytes) < 0) return '未知';
  const n = Number(bytes);
  return n >= 1073741824 ? (n / 1073741824).toFixed(2) + ' GiB' :
    n >= 1048576 ? (n / 1048576).toFixed(1) + ' MiB' :
    n >= 1024 ? (n / 1024).toFixed(1) + ' KiB' : n + ' B';
}
function storageControls(){
  const busy = running || !!storageInfo?.busy;
  $('storage-refresh').disabled = storagePending || storageReading || !!storageInfo?.scanning;
  $('storage-mib').disabled = storagePending || busy || !storageInfo;
  $('storage-save').disabled = storagePending || storageReading || busy || !storageInfo;
  $('storage-clear').disabled = storagePending || storageReading || busy || !storageInfo || !!storageInfo.scanning;
  $('storage-state').textContent = storageInfo?.scanning ? '正在统计磁盘占用…' :
    busy ? (storageInfo?.busy_reason || '任务正在运行或缓存被占用，暂不能修改或清理') : storageInfo?.error ? '统计失败，请刷新重试' : storageInfo?.usage ? '占用已统计' : '尚未统计';
}
function storageDraw(info){
  const oldError = storageInfo?.error;
  storageInfo = info;
  if (!storageLimitEdited && Number.isInteger(info.limit_mib))
    $('storage-mib').value = String(info.limit_mib);
  const generation = Number(info.generation_mib);
  if (Number.isInteger(info.limit_mib) && Number.isFinite(generation) && generation > 0) {
    $('storage-limit-note').textContent = '已保存总预算 ' + info.limit_mib + ' MiB；每代约 ' + generation +
      ' MiB，两代合计约 ' + (generation * 2) + ' MiB。其余预留 SQLite 事务峰值；旧库或清理失败留存可能超额。下次启动模拟任务时生效。';
  }
  const usage = info.usage;
  $('storage-summary').textContent = usage ? storageSize(usage.total_bytes) + (usage.incomplete ? '（部分）' : '') : '';
  const measured = info.usage_at ? new Date(info.usage_at) : null;
  $('storage-updated').textContent = usage && measured && Number.isFinite(measured.getTime()) ?
    '上次统计：' + measured.toLocaleString('zh-CN', {hour12:false}) + (usage.incomplete ? '（部分）' : '（完整）') : '';
  $('storage-rows').innerHTML = usage ? (usage.rows || []).map(row => {
    const detail = row.detail ? '<small>' + esc(row.detail) + '</small>' : '';
    return '<div class="storage-row"><div><b>' + esc(row.label || row.key) + '</b>' + detail +
      '</div><span>' + esc(storageSize(row.bytes)) + '</span></div>';
  }).join('') : '';
  $('storage-total').textContent = usage ? '合计：' + storageSize(usage.total_bytes) +
    (usage.incomplete ? '（部分路径无法统计，实际占用可能更大）' : '') : '';
  if (info.error) $('storage-message').textContent = String(info.error);
  else if (oldError && $('storage-message').textContent === oldError) $('storage-message').textContent = '';
  storageControls();
}
function storageSchedule(){
  clearTimeout(storageTimer);
  if (!$('storage').open || gone) return;
  if (storageRefreshRequested) storageTimer = setTimeout(() => storageRead(), 0);
  else if (storageInfo?.scanning || storageInfo?.busy)
    storageTimer = setTimeout(() => storageRead(), storageInfo?.scanning ? 1000 : 2500);
}
async function storageRead(refresh=false){
  if (!$('storage').open || gone) return;
  if (refresh) storageRefreshRequested = true;
  if (storageReading || storagePending) return;
  storageReading = true;
  const refreshOnRead = storageRefreshRequested;
  storageRefreshRequested = false;
  let finish;
  storageReadDone = new Promise(resolve => { finish = resolve; });
  storageControls();
  try {
    const info = await api('/api/storage');
    storageDraw(info);
    const requested = refreshOnRead || storageRefreshRequested;
    storageRefreshRequested = false;
    // An open or completed-task event refreshes the snapshot once. The
    // backend coalesces overlapping scans; ordinary status polls only read.
    if (requested && $('storage').open && !gone && !info.scanning) {
      const result = await api('/api/storage/refresh', {});
      if (!result.ok) $('storage-message').textContent = result.why || '无法开始统计。';
      else storageDraw(await api('/api/storage'));
    }
  } catch(e){
    storageInfo = null;
    storageControls();
    $('storage-message').textContent = '读取存储信息失败，请刷新重试。';
  } finally {
    storageReading = false;
    storageReadDone = null;
    finish();
    storageControls();
    storageSchedule();
  }
}
function storageToggle(){
  if ($('storage').open) storageRead(true);
  else { storageRefreshRequested = false; clearTimeout(storageTimer); }
}
async function storageAction(path, data, success, save=false){
  if (storagePending) return;
  if (storageReadDone) await storageReadDone;
  if (storagePending) return;
  if (path !== "/api/storage/refresh" && (running || storageInfo?.busy)) {
    $("storage-message").textContent = storageInfo?.busy_reason || "任务正在运行或缓存被占用。";
    return;
  }
  storagePending = true;
  clearTimeout(storageTimer);
  storageControls();
  $('storage-message').textContent = '正在处理…';
  try {
    const result = await api(path, data);
    if (!result.ok) {
      // 后台可能因其他进程刚开始任务拒绝操作；核对最新占用状态。
      try { storageDraw(await api('/api/storage')); } catch {}
      $('storage-message').textContent = result.why || '操作失败，请重试。';
      return;
    }
    if (save) storageLimitEdited = false;
    const info = await api('/api/storage');
    storageDraw(info);
    $('storage-message').textContent = info.error ? String(info.error) :
      save ? '已保存总预算：' + info.limit_mib + ' MiB，下次启动模拟任务时生效。' :
      path === '/api/storage/clear' && Number.isFinite(result.freed_bytes) ? '已清理 ' + storageSize(result.freed_bytes) + '。请查看刷新后的占用统计。' : (result.why || success);
  } catch(e){
    $('storage-message').textContent = '无法确认操作结果，请刷新后核对。';
  } finally {
    storagePending = false;
    storageControls();
    storageSchedule();
  }
}
async function storageRefresh(){
  await storageAction('/api/storage/refresh', {}, '已开始重新统计。');
}
async function storageSave(){
  const raw = $('storage-mib').value.trim(), n = Number(raw);
  if (!raw || !Number.isInteger(n) || n < 256 || n > 16384){
    $('storage-message').textContent = '请输入 256–16384 之间的整数（MiB）。';
    return;
  }
  await storageAction('/api/storage/limit', {mib:n}, '已保存。', true);
}
async function storageClear(){
  if ($('storage-clear').disabled || storagePending || storageReading) return;
  const yes = await askBox('确定清理全部模拟结果磁盘缓存？\n清理不影响账号、头像、游戏资源和日志，但之后可能需要重新模拟。');
  if (!yes) return;
  // 确认期间任务可能开始，后台仍须再次检查是否被占用。
  if (running || storageInfo?.busy){
    $('storage-message').textContent = storageInfo?.busy_reason || '任务正在运行或缓存被占用，暂不能清理。';
    return;
  }
  await storageAction('/api/storage/clear', {confirm:true}, '已清理模拟结果缓存，正在重新统计。');
}
function storageTaskState(){
  if (!$("storage").open) return;
  storageControls();
  if (running !== wasRunning) storageRead(wasRunning && !running);
}
// ---- 每隔一会儿问后台一次 ----
async function poll(){
  if (gone || !menu) return;
  let s;
  try { s = await api('/api/state?since=' + next); miss = 0; }
  catch (e) { if (++miss >= 4){ $('status').className = 'bad'; $('what').textContent = '后台连接中断'; $('doing').textContent = '请关闭窗口并重新启动。'; } return; }
  const log = $('log'), stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 30;
  const old = log.querySelector('.tail'); if (old) old.remove();
  if (s.lines.length) log.insertAdjacentText('beforeend', displayLog(s.lines.join('\n')) + '\n');
  if (s.tail){ const sp = document.createElement('span'); sp.className = 'tail'; sp.textContent = displayLog(s.tail); log.appendChild(sp); }
  next = s.next;
  if (stick) log.scrollTop = log.scrollHeight;
  running = s.running;
  storageTaskState();
  const bad = !running && s.last && (s.why || s.last.indexOf('正常') < 0);
  const hand = running && !!(s.facts || {}).hand;
  const verificationUrl = running && (s.facts || {}).verification_url;
  const verifying = /^http:\/\/127\.0\.0\.1:\d+\/verify\/[\w-]+$/.test(verificationUrl || '');
  $('bverify').hidden = !verifying;
  $('bverify').onclick = verifying ? () => window.open(verificationUrl, '_blank', 'noopener,noreferrer') : null;
  const sst = running ? null : simStatus(s.sim);      // 模拟程序没好：最上面写明（正在热身之类），功能都点不了
  $('status').className = running ? ((s.asking || hand || verifying) ? 'ask' : 'run') : sst ? sst.cls : (bad ? 'bad' : '');
  $('what').textContent = running ? (verifying ? '等待 B 服验证' : s.asking ? '等待确认' : hand ? '等待操作' : '正在运行') + '：' + s.name + '（' + fmt(s.seconds) + '）' : sst ? sst.what : (s.last ? '上一项' : '空闲');
  $('doing').textContent = running ? (s.asking ? '请在下方回答' : hand ? '画面未识别，请在模拟器中手动操作' : (s.doing || '……')) : sst ? sst.doing : (s.last ? (s.why ? s.why + '　' : '') + s.last : '点「开始」');
  $('doing').title = $('doing').textContent;
  $('bstop').style.display = running ? '' : 'none';
  $('bforce').style.display = running && s.stop_asked ? '' : 'none';
  drawAsk(s);
  drawChips(s.facts || {});
  drawSimLine(s.sim);
  if (s.restart){ restartNow(); return; }
  if (!!s.first !== firstRun){ firstRun = !!s.first; drawFirst(); }
  if (wasRunning && !running) loadStats();
  wasRunning = running;
  setButtons();
}
window.addEventListener('pagehide', () => {
  if (gone) return;
  clearTimeout(prefsTimer);
  const url = '/api/bye?t=' + encodeURIComponent(T), body = JSON.stringify(prefsPending ? {prefs: prefsPending} : {});
  if (!navigator.sendBeacon(url, body)) fetch(url, {method: 'POST', body, keepalive: true}).catch(() => {});
});
(async () => {
  const u = '/logo.png?t=' + encodeURIComponent(T);
  $('logo').src = u;
  try { if (localStorage.getItem('xlnpcr_detail') === '1') detail(true); } catch (e) {}
  menu = await api('/api/menu');
  firstRun = !!menu.first_run;
  drawFirst(); drawHero(); drawOpening(); drawLists(); loadStats(); drawSimLine(menu.sim); poll(); setInterval(poll, 450);
  startupPopups();
})();
