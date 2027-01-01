const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const page = process.argv[2] || path.join(__dirname, '../tools/gui_page');
const app = fs.readFileSync(path.join(page, 'app.js'), 'utf8');
const markup = fs.readFileSync(path.join(page, 'index.html'), 'utf8');
assert.match(markup, /存储与缓存/);
assert.match(markup, /id="storage-mib"[^>]*min="256" max="16384"/);
assert.match(markup, /不会删除头像、账号设置、数据库、游戏资源或日志/);

const nodes = {}, fake = id => (nodes[id] ||= {addEventListener(){}, value: '', open:false});
const requests = [], timers = new Map();
let seq = 0, confirm = true, fail = false, readBarrier = null;
let info = {busy:false, scanning:false, limit_mib:2048, generation_mib:680, usage:null};
const context = vm.createContext({
  URLSearchParams, location: {search:''}, window:{addEventListener(){}},
  document:{getElementById:fake,addEventListener(){}},
  setTimeout(fn, delayed){timers.set(++seq,{fn,delayed});return seq;},
  clearTimeout(id){timers.delete(id);},
  fetch: async (url, request) => {
    const body = request.body ? JSON.parse(request.body) : null;
    requests.push([url,body]);
    const reply = x => ({json:async()=>x});
    if (url.startsWith('/api/storage?t=')) { if (readBarrier) await readBarrier; return reply({...info}); }
    if (url.startsWith('/api/storage/refresh?t=')) { info.scanning=true; return reply({ok:true}); }
    if (url.startsWith('/api/storage/limit?t=')) {
      if (fail) return reply({ok:false,why:'保存失败'});
      info.limit_mib=body.mib;info.generation_mib=1000;return reply({ok:true});
    }
    if (url.startsWith('/api/storage/clear?t=')) {
      if (fail || info.busy) return reply({ok:false,why:'缓存占用中'});
      info.scanning=true; return reply({ok:true,freed_bytes:3145728});
    }
    throw Error(url);
  },
  choose: async () => confirm,
});
const boot=app.indexOf("\n(async () => {\n  const u = '/logo.png");
assert(boot>0);
vm.runInContext(app.slice(0,boot),context);
const run = s => vm.runInContext(s,context);
(async()=>{
  // Override the confirmation helper in isolated test only.
  run("dlgOpen = async () => choose()");
  fake('storage').open=true;
  await run('storageRead(true)');
  assert.equal(requests.filter(([url])=>url.includes('/refresh')).length,1);
  assert.equal(fake('storage-mib').value,'2048');
  assert.match(fake('storage-limit-note').textContent,/680 MiB，两代合计约 1360 MiB/);
  assert.match(fake('storage-state').textContent,/正在统计/);
  assert(fake('storage-clear').disabled);
  assert.equal(timers.size,1);

  // Completed scan, partial count, escaped category and description content.
  info.scanning=false;
  info.usage={rows:[{key:'cache',label:'模拟结果缓存',bytes:2147483648,detail:'<script>',clearable:true},
    {key:'logs',label:'日志与截图',bytes:null,detail:'保留',clearable:false}],total_bytes:2147483648,incomplete:true};
  await run('storageRead()');
  assert.match(fake('storage-summary').textContent,/2.00 GiB（部分）/);
  assert.equal(fake('storage-updated').textContent,'');
  info.usage_at='2026-12-31T12:30:45+08:00';
  await run('storageRead()');
  assert.match(fake('storage-updated').textContent,/上次统计：.*（部分）/);
  info.usage.incomplete=false;await run('storageRead()');
  assert.match(fake('storage-updated').textContent,/上次统计：.*（完整）/);
  assert.match(fake('storage-rows').innerHTML,/&lt;script&gt;/);
  assert.match(fake('storage-rows').innerHTML,/未知/);
  assert.doesNotMatch(fake('storage-rows').innerHTML,/<button/);
  assert.equal(timers.size,0);
  assert(!fake('storage-clear').disabled);

  // Editing is not overwritten by status refreshes.
  fake('storage-mib').value='3000';run('storageLimitEdited=true');
  await run('storageRead()');
  assert.equal(fake('storage-mib').value,'3000');
  await run('storageSave()');
  assert.deepEqual(requests.findLast(([url])=>url.includes('/limit'))[1],{mib:3000});
  assert.match(fake('storage-message').textContent,/3000 MiB/);
  assert.match(fake('storage-limit-note').textContent,/1000 MiB，两代合计约 2000 MiB/);
  fake('storage-mib').value='20000';
  const limitCalls=requests.filter(([url])=>url.includes('/limit')).length;
  await run('storageSave()');
  assert.equal(requests.filter(([url])=>url.includes('/limit')).length,limitCalls);

  info.busy=true;info.busy_reason='另一个进程正在使用缓存';
  await run('storageRead()');
  assert(fake('storage-clear').disabled && fake('storage-save').disabled);
  assert.match(fake('storage-state').textContent,/另一个进程/);
  const beforeClear=requests.filter(([url])=>url.includes('/clear')).length;
  await run('storageClear()');
  assert.equal(requests.filter(([url])=>url.includes('/clear')).length,beforeClear);
  info.busy=false;await run('storageRead()');
  confirm=false;await run('storageClear()');
  assert.equal(requests.filter(([url])=>url.includes('/clear')).length,beforeClear);
  confirm=true;fail=true;await run('storageClear()');
  assert.match(fake('storage-message').textContent,/缓存占用中/);
  fail=false;await run('storageClear()');
  assert.deepEqual(requests.findLast(([url])=>url.includes('/clear'))[1],{confirm:true});
  assert.match(fake('storage-message').textContent,/3.0 MiB/);
  fake('storage').open=false;run('storageToggle()');
  assert.equal(timers.size,0);

  // Reopen refreshes the previous snapshot; ordinary status polling never
  // starts walks, and already-running scans coalesce.
  const refreshCount=()=>requests.filter(([url])=>url.includes('/refresh')).length;
  info.scanning=false;
  let prior=refreshCount();
  fake('storage').open=true;run('storageToggle()');
  await run('storageReadDone');
  assert.equal(refreshCount(),prior+1);
  await run('storageRead()');
  fake('storage').open=false;run('storageToggle()');
  fake('storage').open=true;run('storageToggle()');
  await run('storageReadDone');
  assert.equal(refreshCount(),prior+1);

  // A reopen during an in-flight status read must not lose its one refresh.
  info.scanning=false;
  let unblock;
  readBarrier=new Promise(resolve=>{unblock=resolve});
  const waiting=run('storageRead()');
  fake('storage').open=false;run('storageToggle()');
  fake('storage').open=true;run('storageToggle()');
  readBarrier=null;unblock();
  await waiting;
  assert.equal(refreshCount(),prior+2);

  // Main UI task-state polling requests exactly one refresh on completion,
  // without turning every running/idle poll into a directory walk.
  info.scanning=false;info.busy=false;
  prior=refreshCount();
  run('running=true; wasRunning=false; storageTaskState(); wasRunning=true;');
  await run('storageReadDone');
  assert.equal(refreshCount(),prior);
  run('running=false; storageTaskState(); wasRunning=false;');
  await run('storageReadDone');
  assert.equal(refreshCount(),prior+1);
  run('storageTaskState()');
  assert.equal(refreshCount(),prior+1);
  info.scanning=false;
  fake('storage').open=false;run('storageToggle()');
  run('running=false; wasRunning=true; storageTaskState(); wasRunning=false;');
  assert.equal(refreshCount(),prior+1);
  assert.equal(timers.size,0);
  console.log('Storage page controls and API contracts passed.');
})().catch(e=>{console.error(e);process.exitCode=1;});
