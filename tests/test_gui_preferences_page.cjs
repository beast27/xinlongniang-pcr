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
  let timerCount = 0, notice = '';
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
      return {json: async () => ({ok: false, msg: 'disk full'})};
    },
  });
  vm.runInContext(app.slice(0, boot), context);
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
}
main().catch(e => { console.error(e); process.exitCode = 1; });
