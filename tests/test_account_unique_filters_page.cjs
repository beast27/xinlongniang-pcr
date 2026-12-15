// Run the real account editor JS on a mock dialog/list; no game or account data.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const page = process.argv[2] || path.join(__dirname, '../tools/gui_page');
const app = fs.readFileSync(path.join(page, 'app.js'), 'utf8');
const markup = fs.readFileSync(path.join(page, 'index.html'), 'utf8');
const boot = app.indexOf("\n(async () => {\n  const u = '/logo.png");
assert(boot > 0);
assert(!markup.includes('value="unique"'), 'old combined filter button should be removed');
for (const id of ['account-ue1', 'account-ue2']) assert(markup.includes('id="' + id + '"'));

const elements = new Map();
const elt = id => {
  if (!elements.has(id)) elements.set(id, {
    value: '', dataset: {}, handlers: {},
    addEventListener(name, cb){ this.handlers[name] = cb; },
    querySelector(){ return {}; },
    querySelectorAll(){ return []; },
    showModal(){ this.open = true; },
    focus(){},
  });
  return elements.get(id);
};
const build = (u1, u2) => ({
  level: 40, rank: 3, rarity: 3, love: 0, uniqueEqLv: u1, uniqueEq2Lv: u2,
  equipLevel: Array(6).fill(-1), skillLevel: Array(4).fill(1),
});
const rows = [
  {id: 1, name: 'Alpha', talent: 1, ue1: true,  ue2: true,  training: build(130, 0)},
  {id: 2, name: 'Beta',  talent: 1, ue1: true,  ue2: true,  training: build(130, -1)},
  {id: 3, name: 'Gamma', talent: 2, ue1: true,  ue2: true,  training: build(0, 5)},
  {id: 4, name: 'Delta', talent: 2, ue1: true,  ue2: false, training: build(31, -1)},
  {id: 5, name: 'Epsilon', talent: 1, ue1: true, ue2: true, training: null},
  {id: 6, name: 'Zeta', talent: 1, ue1: false, ue2: true, training: build(0, -1)},
];
const context = vm.createContext({
  URLSearchParams, encodeURIComponent, location: {search: '?t=mock'}, setInterval(){},
  window: {addEventListener(){}}, document: {addEventListener(){}, getElementById: elt},
  fetch: async url => {
    assert.equal(url, '/api/account?t=mock');
    return {json: async () => ({ok: true, catalog: true, rows})};
  },
});
const run = expr => vm.runInContext(expr, context);
const matching = () => [...run('matchingRows().map(row => row.id)')];
const choose = (name, value) => {
  const control = elt('account-' + name);
  control.value = value;
  control.handlers.change(); // same UI entry path as the real select
};
async function main(){
  run(app.slice(0, boot));
  await run('openAccount()');
  assert.equal(elt('account-editor').open, true);
  assert.deepEqual(matching(), [1, 2, 3, 4, 5, 6]);
  assert.match(elt('account-ue1').innerHTML, /value="31">31 级[\s\S]*value="130">130 级/);
  assert.match(elt('account-ue2').innerHTML, /value="0">0 星[\s\S]*value="5">5 星/);
  assert.match(elt('account-list').innerHTML, /专一 130 级 · 专二 0 星/);
  choose('ue2', 'unopened');
  assert.deepEqual(matching(), [2, 6]); // ignores unequippable and unowned; 0-star is equipped.
  choose('ue1', '130');
  assert.deepEqual(matching(), [2]);
  choose('ue2', '0');
  assert.deepEqual(matching(), [1]);
  choose('ue1', '');
  choose('ue2', 'opened');
  assert.deepEqual(matching(), [1, 3]);
  choose('element', '2');
  assert.deepEqual(matching(), [3]);
  choose('element', '');
  choose('ue2', '');
  choose('ue1', 'unopened');
  assert.deepEqual(matching(), [3]); // level 0 means unopened only for UE1.
  choose('ue1', '');
  choose('ue2', '0');
  // Unsaved changes should add the new level option and preserve the selected old
  // level even when the last matching role drops out of the list.
  run('setTraining(accountEditor.byId.get(1), {...currentTraining(accountEditor.byId.get(1)), uniqueEq2Lv: 1}); drawRoster();');
  assert.equal(elt('account-ue2').value, '0');
  assert.match(elt('account-ue2').innerHTML, /value="0">0 星[\s\S]*value="1">1 星/);
  assert.deepEqual(matching(), []);
  choose('ue2', '1');
  assert.deepEqual(matching(), [1]);
  elt('account-search').value = 'gamma';
  elt('account-search').handlers.input();
  assert.deepEqual(matching(), []);
  elt('account-editor').open = false;
  await run('openAccount()');
  assert.deepEqual(matching(), [1, 2, 3, 4, 5, 6]);
  assert.equal(elt('account-ue2').value, '');
  console.log('Account UE1/UE2 UI filter checks passed.');
}
main().catch(e => { console.error(e); process.exitCode = 1; });
