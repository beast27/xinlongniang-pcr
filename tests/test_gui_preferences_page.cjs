// Runs actual app.js preference handlers with a small DOM/network stub; no game or browser profile.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const app = fs.readFileSync(process.argv[2] || path.join(__dirname, '../tools/gui_page/app.js'), 'utf8');
const boot = app.indexOf("\n(async () => {\n  const u = '/logo.png");
assert(boot > 0);

async function main(){
  const listeners = {}, elements = {}, timers = new Map(), requests = [], beacons = [];
  let timerCount = 0, notice = '', saveDiagnostics = false;
  const context = vm.createContext({
    URLSearchParams, location: {search: '?t=mock'}, encodeURIComponent, setInterval: () => {},
    Date, Math, Promise, JSON, Array, setTimeout: fn => (timers.set(++timerCount, fn), timerCount),
    clearTimeout: id => timers.delete(id),
    window: {addEventListener: (name, fn) => { listeners[name] = fn; }},
    document: {addEventListener(){}, getElementById(id){
      return elements[id] || (elements[id] = {addEventListener(){}, set textContent(v){ notice = v; }});
    }},
    navigator: {sendBeacon: (url, body) => (beacons.push([url, JSON.parse(body)]), true)},
    fetch: async (url, request) => {
      requests.push([url, JSON.parse(request.body)]);
      return {json: async () => ({ok: url.includes('/api/diagnostics') && saveDiagnostics, msg: 'disk full'})};
    },
  });
  vm.runInContext(app.slice(0, boot), context);
  assert.equal(vm.runInContext("displayLog('快速模式（达标队） 按期望分数购买（V1.05）')",context), '高效模式（达标队） 按预期得分购买');
  vm.runInContext("spec = () => ({lo: 1, hi: 100, choices: []}); drawOpeningStatus = () => {}; menu = {opening: {ready: true, bosses: {}, settings: {opening_replace: false}}}; drawOpening();", context);
  assert.match(elements['opening-controls'].innerHTML, /id="opening_replace" type="checkbox"\s*>/);
  vm.runInContext("menu.opening.settings.opening_replace = true; drawOpening();", context);
  assert.match(elements['opening-controls'].innerHTML, /id="opening_replace" type="checkbox" checked>/);
  vm.runInContext("menu = {profile: 'legacy'}; mazeOpts = () => ({think: 9}); openingOpts = () => ({}); savePrefsSoon();", context);
  vm.runInContext("mazeOpts = () => ({think: 11}); savePrefsSoon();", context);
  listeners.pagehide();
  assert.equal(requests.length, 0); // no debounce timer had a chance to fire
  assert.equal(beacons[0][0], '/api/bye?t=mock');
  assert.equal(beacons[0][1].prefs.opts.think, 11);
  assert.equal(beacons[0][1].prefs.seq, 2);
  assert.equal(timers.size, 0);
  await vm.runInContext('savePrefsNow()', context);
  assert.equal(notice, 'disk full');
  assert.equal(vm.runInContext('prefsPending.opts.think', context), 11);
  vm.runInContext("menu.diagnostics = {notify_end:true, full_shots:false}; drawDiagnostics();", context);
  assert.match(elements.diagnostics.innerHTML, /id="d_notify_end" checked/);
  assert.match(elements.diagnostics.innerHTML, /id="d_full_shots" onchange/);
  saveDiagnostics = true;
  vm.runInContext("var nbox={checked:false}, sbox={checked:true}; setDiagnostic('notify_end', nbox); setDiagnostic('full_shots', sbox);", context);
  assert.deepEqual(requests.slice(-2).map(r=>r[1]), [{name:'notify_end',value:false},{name:'full_shots',value:true}]);
  listeners.pagehide();
  await vm.runInContext('diagnosticWrite', context);
  assert.equal(vm.runInContext('menu.diagnostics.notify_end', context), false);
  assert.equal(vm.runInContext('menu.diagnostics.full_shots', context), true);
  saveDiagnostics = false;
  vm.runInContext("sbox.checked=false; setDiagnostic('full_shots', sbox);", context);
  assert.equal(await vm.runInContext('diagnosticWrite', context), false);
  assert.equal(vm.runInContext('sbox.checked', context), true);
  assert.equal(notice, 'disk full');
  // A different successful key must not heal this key's failed write.
  saveDiagnostics = true;
  vm.runInContext("nbox.checked=true; setDiagnostic('notify_end', nbox);", context);
  assert.equal(await vm.runInContext('diagnosticWrite', context), false);
  assert.equal(notice, 'disk full');
  // Retry the same key; the first run must now succeed, not swallow the click.
  vm.runInContext("sbox.checked=false; setDiagnostic('full_shots', sbox);", context);
  assert.equal(await vm.runInContext('diagnosticWrite', context), true);
  assert.equal(notice, '');
  vm.runInContext("var starts=0; menu.other=[];menu.test=[];api=async()=>{starts++;return {ok:true}};detail=()=>{};poll=()=>{};dlgOpen=async()=>{};", context);
  await vm.runInContext("run('noop')", context);
  assert.equal(vm.runInContext('starts',context),1);
  // Failure still gives an explanation, and no run request slips through.
  saveDiagnostics = false;
  vm.runInContext("nbox.checked=false;setDiagnostic('notify_end',nbox);var warned=0;dlgOpen=async()=>{warned++}",context);
  await vm.runInContext("run('noop')", context);
  assert.equal(vm.runInContext('starts',context),1);
  assert.equal(vm.runInContext('warned',context),1);
}
main().catch(e => { console.error(e); process.exitCode = 1; });
