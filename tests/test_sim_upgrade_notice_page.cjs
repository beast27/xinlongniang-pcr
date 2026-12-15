
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const page = process.argv[2] || path.join(__dirname, '../tools/gui_page');
const app = fs.readFileSync(path.join(page, 'app.js'), 'utf8');
const markup = fs.readFileSync(path.join(page, 'index.html'), 'utf8');
assert.match(markup, /账号和工具<small id="sim-upgrade-badge" hidden>/);
assert.match(markup, /id="sim-upgrade-notice"[^>]+hidden/);
assert.match(markup, /onclick="openAccount\(\)">角色与练度/);
assert.match(markup, /未|没及时开启.*NPC/);
const nodes = {};
const fake = id => (nodes[id] ||= {addEventListener(){}, hidden: true});
let requests = [];
const context = vm.createContext({
  URLSearchParams, location: {search: ''}, window: {addEventListener(){}},
  document: {getElementById: fake, addEventListener(){}},
  fetch: async (url, request) => {
    requests.push([url, JSON.parse(request.body)]);
    return {json: async () => ({ok: true})};
  },
});
const boot = app.indexOf("\n(async () => {\n  const u = '/logo.png");
assert(boot > 0);
vm.runInContext(app.slice(0, boot), context);
const run = s => vm.runInContext(s, context);
(async () => {
  run("updateSimControls = () => {}; drawSimLine({state: '在', upgrade_notice: null});");
  assert(fake('sim-upgrade-notice').hidden);
  run("drawSimLine({state: '在', upgrade_notice: {previous: '2.11.0', version: '2.11.1', profile:'a', remaining:2, unopened:1, unknown:0}});");
  assert.equal(fake('sim-upgrade-notice').hidden, false);
  assert.equal(fake('sim-upgrade-badge').hidden, false);
  assert.match(fake('sim-upgrade-title').textContent, /2\.11\.0 → 2\.11\.1/);
  assert.match(fake('sim-upgrade-progress').textContent, /2 名未满练，1 名有专武未开/);
  await run('dismissSimUpgrade()');
  assert.equal(fake('sim-upgrade-notice').hidden, true);
  assert.deepEqual(requests, [['/api/sim/upgrade-seen?t=', {version:'2.11.1',profile:'a'}]]);
  run('drawSimLine(simBrief)');
  assert.equal(fake('sim-upgrade-notice').hidden, true);
  run("drawSimLine({state: '在', upgrade_notice: {previous: '2.11.1', version: '2.12.0'}});");
  assert.equal(fake('sim-upgrade-notice').hidden, false);
  run("drawSimLine({state: '在', upgrade_notice: {previous: '2.11.0', version: '2.11.1', profile:'b'}});");
  assert.equal(fake('sim-upgrade-badge').hidden, false);
  run("drawSimLine({state: '在', upgrade_notice: null});");
  assert.equal(fake('sim-upgrade-badge').hidden, true);
  console.log('PCRCalculator upgrade notice behavior passed.');
})().catch(e => {console.error(e); process.exitCode = 1;});
