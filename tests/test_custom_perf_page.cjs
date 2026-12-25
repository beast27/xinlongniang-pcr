// Actual page logic with a tiny DOM stub; no game, network, or user profile.
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), vm = require('node:vm');
const app = fs.readFileSync(path.join(__dirname, '../tools/gui_page/app.js'), 'utf8');
const boot = app.indexOf("\n(async () => {\n  const u = '/logo.png");
assert.ok(boot > 0);
const elems = {
  perfnote:{}, o_perf:{value:'中'}, o_custom_cpus:{value:'7'}, o_think:{value:'5'}, o_boss_think:{value:'30'}
};
const ctx=vm.createContext({
  URLSearchParams, location:{search:'?t=mock'}, encodeURIComponent,
  window:{addEventListener(){}}, document:{addEventListener(){},getElementById(id){return elems[id] || (elems[id]={addEventListener(){}});}},
  navigator:{}, console
});
vm.runInContext(app.slice(0,boot),ctx);
vm.runInContext(`menu={maze:{specs:[
  {key:'perf',kind:'choice',value:'高',equiv:{'高':1,'中':1.5,'低':5.2},choices:['低','中','高','自定义']},
  {key:'custom_cpus',kind:'int',lo:1,hi:16,value:7},
  {key:'think',kind:'int',lo:2,hi:120,value:5},
  {key:'boss_think',kind:'int',lo:5,hi:600,value:30}
]}}; queue=[['刷分',1]]; perfNote();`,ctx);
assert.equal(elems.o_custom_cpus.disabled,true);
assert.match(elems.perfnote.innerHTML,/低性能/);
elems.o_perf.value='自定义';
vm.runInContext('perfNote()',ctx);
assert.equal(elems.o_custom_cpus.disabled,false);
assert.match(elems.perfnote.textContent,/1–16/);
assert.match(elems.perfnote.textContent,/未实测/);
const saved=JSON.parse(JSON.stringify(vm.runInContext('mazeOpts(false)',ctx)));
assert.equal(saved.perf,'自定义');
assert.equal(saved.custom_cpus,7);
elems.o_perf.value='高';
vm.runInContext('perfNote()',ctx);
assert.equal(elems.o_custom_cpus.disabled,true);
assert.equal(elems.o_custom_cpus.value,'7');
console.log('custom CPU control and saved preference passed');
