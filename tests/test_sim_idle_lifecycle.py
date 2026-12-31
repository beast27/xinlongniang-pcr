"""真实本机HTTP GUI入口、受控本机服务和任务子进程：不启动游戏/PCR。"""
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import time
from tempfile import TemporaryDirectory
from types import SimpleNamespace as N
from urllib.request import Request, urlopen
from unittest import TestCase
from unittest.mock import patch, Mock

from longniang_pcr import profiles, paths
from longniang_pcr.sim import simulator as S, lifecycle
from tools import gui

GS = sys.modules[gui.SimKeeper.__module__]
FAKE_SERVER = """
import argparse
from http.server import BaseHTTPRequestHandler, HTTPServer
p=argparse.ArgumentParser()
p.add_argument('--server',action='store_true')
p.add_argument('--host')
p.add_argument('--port',type=int)
a=p.parse_args()
class H(BaseHTTPRequestHandler):
 def do_POST(self):
  self.rfile.read(int(self.headers.get('Content-Length',0)))
  self.send_response(200);self.send_header('Content-Type','application/json');self.end_headers();self.wfile.write(b'[]')
 def log_message(self,*args):pass
print('manifest version 202612111840 loaded from cache',flush=True)
HTTPServer((a.host,a.port),H).serve_forever()
"""
FAKE_TASK = """
import json,os,time,sys
from pathlib import Path
root=Path.cwd()
rt=root/'runtime'
seq=root/'task-seq'
n=int(seq.read_text())+1 if seq.exists() else 1
seq.write_text(str(n))
q=sys.argv[sys.argv.index('--queue')+1] if '--queue' in sys.argv else '刷分:1'
laps=sum(int(row.rsplit(':',1)[1]) for row in q.split(','))
stop=Path(os.environ['LNPCR_STOP_FILE'])
for lap in range(1,laps+1):
 d=json.loads((rt/'sim_server.json').read_text())
 (root/f'round-{n}-{lap}').write_text(str(d['pid']))
 while not (root/f'go-{n}-{lap}').exists():
  if stop.exists():sys.exit(0)
  time.sleep(.025)
 if (root/f'error-{n}').exists():sys.exit(9)
"""
LEASE_CHILD = """
import sys
from pathlib import Path
from longniang_pcr.sim import lifecycle
p=Path(sys.argv[1])
with lifecycle.gate(p):
 l=lifecycle.lease(p,sys.argv[2])
print('LEASE',flush=True)
try:sys.stdin.readline()
finally:l.close()
"""

# 模拟独立 CLI 所有者：不同 OS 进程，真实 Simulator，不用真实游戏/PCR。
OWNER_CHILD = """
import sys
from pathlib import Path
from types import SimpleNamespace as N
from unittest.mock import patch
from longniang_pcr import paths
from longniang_pcr.sim import simulator as S
root=Path(sys.argv[1]);rt=root/'runtime';logs=root/'logs';backend=root/'dummy_calculator.py'
cfg={'maze':{'difficulty':5},'sim':{'command':[sys.executable,'-B',str(backend)],'port':19300,'ready_timeout':7},'logs':{}}
with patch.object(paths,'runtime_dir',return_value=rt),patch.object(paths,'logs_dir',return_value=logs),patch.object(S.install,'server_dir',return_value=root),patch.object(S.install,'version_of',return_value='fixture'),patch.object(S,'cache_dir',return_value=rt):
 sim=S.Simulator(cfg,None,cache_path=rt/'cli-cache.sqlite',snapshot_dir=rt,server_log=logs/'cli-server.log')
 sim._load_gamedata=lambda cn,*args,**kw:N(version=cn)
 sim._latest_snapshot=lambda:None
 assert sim.start() and sim.status.owner
 print('READY '+str(sim.status.pid),flush=True)
 sys.stdin.readline()
 print('CLOSING',flush=True)
 sim.close()
 print('DONE',flush=True)
"""


class IdleLifecycleTest(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.rt=self.root/'runtime';self.rt.mkdir()
        self.logs=self.root/'logs';self.logs.mkdir()
        self.enterContext(patch.object(paths,"runtime_dir",return_value=self.rt))
        self.enterContext(patch.object(paths,"logs_dir",return_value=self.logs))
        self.enterContext(patch.object(gui,"state_dir",return_value=self.rt))
        self.enterContext(patch.object(gui.opening_account,"account_status",return_value={"accounts":[],"selected_account":None}))
        (self.root/'tools').mkdir()
        (self.root/'tools/maze.py').write_text(FAKE_TASK,encoding='utf8')
        self.backend=self.root/'dummy_calculator.py';self.backend.write_text(FAKE_SERVER,encoding='utf8')
        self.cfg={"maze":{"difficulty":5},"sim":{"command":[sys.executable,"-B",str(self.backend)],"port":19300,"ready_timeout":7},"logs":{}}
        self.enterContext(patch.object(gui.config,"load",return_value=self.cfg))
        self.enterContext(patch.object(S.install,"server_dir",return_value=self.root))
        self.enterContext(patch.object(GS,"find_exe",return_value=True))
        self.enterContext(patch.object(S.install,"version_of",return_value="fixture"))
        self.enterContext(patch.object(S,"cache_dir",return_value=self.rt))
        self.instances=[];self.processes=[];self.warms=[]
        self.warm_allowed=threading.Event();self.warm_allowed.set()
        self.start_allowed=threading.Event();self.start_allowed.set()
        self.force_fail=False
        def factory(cfg,log):
            sim=self.real_sim()
            self.instances.append(sim)
            orig=sim.start
            def start(*args,**kw):
                while not self.start_allowed.wait(.02):
                    if kw.get("tick"):
                        kw["tick"](0)
                if self.force_fail:
                    sim.status.reason="受控启动失败"
                    return False
                ok=orig(*args,**kw)
                if ok and sim.status.owner:self.processes.append(sim.server.proc)
                return ok
            sim.start=start
            warmed=[False]
            sim.warm_ready=lambda _:warmed[0]
            def warm(_acc,_diff,progress=None,stop=None):
                self.warms.append(sim.status.pid)
                while not self.warm_allowed.wait(.02):
                    if stop and stop():return False
                if stop and stop():return False
                warmed[0]=True
                return True
            sim.warm_up=warm
            return sim
        self.enterContext(patch.object(GS,"Simulator",side_effect=factory))
        self.launcher=gui.Launcher(self.root,python=sys.executable,prefs_path=self.rt/'gui_prefs.json')
        self.launcher.profile=lambda *_: profiles.for_key(self.root,"a"*32)
        self.keeper=self.launcher.sim
        self.keeper.cfg_loader=lambda:self.cfg
        self.keeper.account=lambda:N(units={1:True},source="test",updated="",alpha_nodes=[])
        self.server=gui.Server(self.launcher)
        t=threading.Thread(target=self.server.httpd.serve_forever,args=(.01,),daemon=True);t.start()
        self.addCleanup(self.server.httpd.server_close)
        self.addCleanup(t.join,2)
        self.addCleanup(self.server.httpd.shutdown)
        self.addCleanup(self.finish)

    def real_sim(self):
        sim=S.Simulator(self.cfg,None,cache_path=self.rt/'cache.sqlite',snapshot_dir=self.rt,server_log=self.logs/'sim_server.log')
        sim._load_gamedata=lambda cn,*args,**kw:N(version=cn)
        sim._latest_snapshot=lambda:None
        return sim

    def finish(self):
        self.warm_allowed.set()
        self.start_allowed.set()
        if self.launcher.running():
            self.launcher.stop(force=True)
            self.until(lambda:not self.launcher.running())
        # 所有外部测试客户端都在用例自己的finally释放。
        self.keeper.stop()
        for proc in self.processes:
            if proc.poll() is None:
                proc.terminate();proc.wait(5)

    def until(self, pred, timeout=10):
        until=time.monotonic()+timeout
        while time.monotonic()<until:
            if pred():return
            time.sleep(.025)
        self.fail("等受控状态超时："+str(self.keeper.phase))

    def api(self,key,body=None):
        url=f"http://127.0.0.1:{self.server.port}/api/{key}?t={self.server.token}"
        q=Request(url,data=None if body is None else json.dumps(body).encode("utf8"),method="GET" if body is None else "POST")
        with urlopen(q,timeout=8) as r:return json.load(r)

    def boot(self):
        self.assertTrue(self.keeper.start_async(check_update=False))
        self.until(lambda:self.keeper.task_prepared()[0])

    def run_maze(self,n=1):
        r=self.api("run",{"key":"maze","profile":"a"*32,"opts":{"queue":[["刷分",n]]}})
        self.assertTrue(r["ok"],r)
        return r

    def round(self,task,lap):
        p=self.root/f"round-{task}-{lap}"
        self.until(p.exists)
        return int(p.read_text())

    def go(self,task,lap):
        (self.root/f"go-{task}-{lap}").touch()

    def wait_idle(self):
        self.until(lambda:self.keeper.state==GS.IDLE and not self.launcher.running())

    def test_gui_disk_cache_handoff_to_launched_child_and_rewarm(self):
        from longniang_pcr.sim.cache import ResultCache, clear_cache, generation_limit_bytes
        path = self.rt / "cache.sqlite"
        self.warm_allowed.clear()
        self.assertTrue(self.keeper.start_async(check_update=False))
        self.until(lambda: bool(self.warms))
        sim = self.keeper.sim
        memo = sim._memo
        sim.cache.put_many({"warm": {"ok": True}})
        self.assertFalse(clear_cache(path)["ok"])
        self.warm_allowed.set()
        self.until(lambda: self.keeper.task_prepared()[0])
        self.assertIsNone(sim.cache._owner)
        self.assertIs(sim._memo, memo)
        self.assertTrue(sim.ready)

        # An idle GUI warms again with the current global setting, then hands
        # disk ownership back without changing its server or memory cache.
        self.cfg["sim_cache_limit_mib"] = 512
        self.warm_allowed.clear()
        self.keeper.warm_async()
        self.until(lambda: len(self.warms) == 2)
        self.assertEqual(sim.cache.generation_bytes, generation_limit_bytes(512))
        self.assertFalse(clear_cache(path)["ok"])
        self.warm_allowed.set()
        self.until(lambda: self.keeper.task_prepared()[0])
        self.assertIsNone(sim.cache._owner)
        self.assertIs(sim._memo, memo)

        source = str(Path(__file__).resolve().parents[1])
        prefix = f"""
import atexit,sys
from pathlib import Path
sys.path.insert(0,{source!r})
from longniang_pcr.sim.cache import ResultCache
cache=ResultCache(Path.cwd()/'runtime'/'cache.sqlite')
atexit.register(cache.close)
assert cache.get_many(['warm']) == {{'warm':{{'ok':True}}}}, 'GUI did not release usable disk cache'
cache.put_many({{'battle':{{'ok':True}}}})
assert cache.get_many(['battle']) == {{'battle':{{'ok':True}}}}
"""
        (self.root/'tools/maze.py').write_text(prefix+FAKE_TASK, encoding='utf8')
        self.run_maze()
        self.assertEqual(self.round(1,1), sim.status.pid)
        self.assertFalse(clear_cache(path)["ok"])
        self.go(1,1)
        self.wait_idle()
        c = ResultCache(path)
        try:
            self.assertEqual(c.get_many(["battle"]), {"battle":{"ok":True}})
        finally:
            c.close()

    def test_two_laps_keep_owned_server_then_release_and_next_start_warms(self):
        self.boot();proc=self.processes[-1]
        self.run_maze(2);self.assertEqual(self.round(1,1),proc.pid)
        self.go(1,1);self.assertEqual(self.round(1,2),proc.pid)
        self.assertIsNone(proc.poll());self.assertEqual(len(self.processes),1)
        self.go(1,2);self.wait_idle()
        self.assertIsNotNone(proc.poll());self.assertFalse((self.rt/"sim_server.json").exists())
        idle=self.api("state")["sim"];self.assertTrue(idle["idle"]);self.assertEqual(idle["blocked"],"")
        self.assertEqual(self.keeper.catalog().version,"202612111840")
        self.run_maze();new=self.round(2,1)
        self.assertNotEqual(new,proc.pid);self.assertEqual(self.warms,[proc.pid,new])
        self.assertEqual(len(self.processes),2)
        self.go(2,1);self.wait_idle()
        self.assertIsNotNone(self.processes[-1].poll())

    def test_shared_client_holds_owner_and_new_task_reuses_then_final_releases(self):
        self.boot();proc=self.processes[-1]
        child=self.real_sim()
        try:
            self.assertTrue(child.start());self.assertFalse(child.status.owner)
            self.assertTrue(lifecycle.clients_active(child.state_file,child.status.instance))
            self.run_maze();self.assertEqual(self.round(1,1),proc.pid);self.go(1,1)
            self.until(lambda:not self.launcher.running() and bool(self.keeper._idle_wait_reason))
            self.assertIsNone(proc.poll())
            self.assertFalse(self.api("sim/restart",{})["ok"])
            # 释放还在等待别的任务。手动再开本项目一项，必须取消上一项释放。
            self.run_maze();self.assertEqual(self.round(2,1),proc.pid)
            child.close()
            self.assertIsNone(proc.poll());self.go(2,1);self.wait_idle()
            self.assertEqual(len(self.processes),1);self.assertIsNotNone(proc.poll())
        finally:
            child.close()

    def test_external_attached_service_is_not_auto_closed(self):
        external=self.real_sim()
        try:
            self.assertTrue(external.start());proc=external.server.proc;instance=external.status.instance
            self.assertTrue(self.keeper.start_async(check_update=False))
            # 初始化借用热身完成，没有本窗口的任务；不让外部主人空等。
            self.wait_idle()
            self.assertIsNone(proc.poll())
            self.assertFalse(lifecycle.clients_active(external.state_file,instance))
            self.assertIn("已断开共享服务",self.api("state")["sim"]["text"])
            self.assertEqual(self.keeper.catalog().version,"202612111840")
            self.run_maze();self.assertEqual(self.round(1,1),proc.pid)
            self.assertFalse(self.keeper.sim.status.owner)
            self.assertTrue(lifecycle.clients_active(external.state_file,instance))
            self.go(1,1);self.wait_idle()
            self.assertFalse(lifecycle.clients_active(external.state_file,instance))
            self.assertIsNone(proc.poll())
            # 外部仍在时，下一次按需挂回同一PID，不新建，也不结束它。
            self.run_maze();self.assertEqual(self.round(2,1),proc.pid)
            self.go(2,1);self.wait_idle()
            self.assertFalse(lifecycle.clients_active(external.state_file,instance))
            self.keeper.stop();self.assertIsNone(proc.poll())
        finally:
            external.close()

    def test_manual_stop_force_and_nonzero_exit_release(self):
        self.boot();proc=self.processes[-1]
        self.run_maze(2);self.round(1,1)
        self.assertTrue(self.api("stop",{})["ok"])
        self.wait_idle();self.assertIsNotNone(proc.poll())
        self.run_maze();self.round(2,1)
        proc=self.processes[-1]
        self.assertTrue(self.api("stop",{"force":True})["ok"])
        self.wait_idle();self.assertIsNotNone(proc.poll())
        self.run_maze();self.round(3,1);proc=self.processes[-1]
        (self.root/"error-3").touch();self.go(3,1);self.wait_idle()
        self.assertIsNotNone(proc.poll());self.assertIn("代码 9",self.launcher.last)

    def test_pending_start_cancel_and_single_dispatch(self):
        self.boot();self.run_maze();self.round(1,1);self.go(1,1);self.wait_idle()
        self.warm_allowed.clear()
        self.run_maze()
        self.until(lambda:self.keeper.job=="warm" and self.launcher.pending is not None)
        self.assertTrue(self.api("state")["running"])
        self.assertFalse(self.api("run",{"key":"maze","profile":"a"*32})["ok"])
        self.assertFalse((self.root/"round-2-1").exists())
        self.assertTrue(self.api("stop",{})["ok"])
        self.wait_idle()
        self.assertFalse((self.root/"round-2-1").exists())
        self.warm_allowed.set();self.run_maze();self.round(2,1);self.go(2,1);self.wait_idle()
        self.assertEqual((self.root/"task-seq").read_text(),"2")

    def test_on_demand_start_failure_does_not_start_task_or_loop(self):
        self.boot();self.run_maze();self.round(1,1);self.go(1,1);self.wait_idle()
        self.force_fail=True
        self.run_maze()
        self.until(lambda:not self.launcher.running() and self.keeper.job=="")
        self.assertFalse((self.root/"round-2-1").exists())
        self.assertIn("受控启动失败",self.launcher.last)
        self.assertEqual(self.keeper.state,S.OFF)
        self.force_fail=False
        self.assertTrue(self.api("sim/restart",{})["ok"])
        self.until(lambda:self.keeper.task_prepared()[0])
        self.run_maze();self.round(2,1);self.go(2,1);self.wait_idle()

    def test_os_lease_cross_process_force_exit_is_reaped(self):
        self.boot();proc=self.processes[-1];sim=self.keeper.sim
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]),PYTHONDONTWRITEBYTECODE="1")
        sub=subprocess.Popen([sys.executable,"-B","-c",LEASE_CHILD,str(sim.state_file),sim.status.instance],
                             stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env)
        try:
            self.assertEqual(sub.stdout.readline().strip(),b"LEASE")
            self.run_maze();self.round(1,1);self.go(1,1)
            self.until(lambda:not self.launcher.running() and bool(self.keeper._idle_wait_reason))
            self.assertIsNone(proc.poll())
            sub.kill();sub.wait(5)  # 内核解除租约；主人之后安全释放
            self.wait_idle();self.assertIsNotNone(proc.poll())
        finally:
            if sub.poll() is None:
                sub.terminate();sub.wait(5)
            sub.stdin.close();sub.stdout.close();sub.stderr.close()

    def test_manual_listener_on_requested_port_preserved(self):
        # 手动启动，无sim_server.json；程序另选端口，不猜测/终止这个进程。
        from longniang_pcr.sim.server import Server, ServerInfo
        info=ServerInfo(self.root,self.backend,"external:fixture",[sys.executable,"-B",str(self.backend)])
        external=Server(info,"127.0.0.1",self.cfg["sim"]["port"],self.logs/"external.log")
        try:
            external.start();self.assertTrue(external.wait_ready(7))
            self.boot();proc=self.processes[-1]
            self.assertNotEqual(self.keeper.sim.status.port,external.port)
            self.run_maze();self.round(1,1);self.go(1,1);self.wait_idle()
            self.assertIsNotNone(proc.poll());self.assertTrue(external.alive())
        finally:
            external.stop()

    def test_ownership_record_changed_does_not_close(self):
        self.boot();sim=self.keeper.sim;proc=self.processes[-1]
        old=sim.state_file.read_bytes()
        state=json.loads(old)
        state["instance"]="1"*32
        try:
            sim.state_file.write_text(json.dumps(state),encoding="utf8")
            self.assertFalse(sim.release_idle()[0]);self.assertIsNone(proc.poll())
            self.run_maze();self.round(1,1);self.go(1,1)
            self.until(lambda:not self.launcher.running() and not self.keeper._idle_requested.is_set())
            self.assertIsNone(proc.poll())
            self.assertIn("归属",self.keeper._idle_wait_reason)
        finally:
            sim.state_file.write_bytes(old)
        self.keeper.request_idle();self.wait_idle();self.assertIsNotNone(proc.poll())

    def test_start_during_release_serializes_and_restarts_once(self):
        self.boot();proc=self.processes[-1];sim=self.keeper.sim
        entered=threading.Event();allow=threading.Event()
        release=sim.release_idle
        def pause():
            entered.set()
            if not allow.wait(5):raise RuntimeError("test barrier timeout")
            return release()
        sim.release_idle=pause
        self.run_maze();self.round(1,1);self.go(1,1)
        self.assertTrue(entered.wait(5))
        result=[]
        t=threading.Thread(target=lambda:result.append(self.api("run",{"key":"maze","profile":"a"*32})))
        t.start()
        try:
            time.sleep(.1);self.assertTrue(t.is_alive())
        finally:
            allow.set();t.join(8)
        self.assertEqual(len(result),1);self.assertTrue(result[0]["ok"])
        new=self.round(2,1)
        self.assertNotEqual(new,proc.pid);self.assertIsNotNone(proc.poll())
        self.assertEqual(len(self.processes),2)
        self.go(2,1);self.wait_idle()

    def test_cancel_during_on_demand_server_start(self):
        self.boot();self.run_maze();self.round(1,1);self.go(1,1);self.wait_idle()
        self.start_allowed.clear();self.run_maze()
        self.until(lambda:self.keeper.job=="start" and self.launcher.pending is not None)
        self.assertTrue(self.api("stop",{})["ok"]);self.wait_idle()
        self.assertEqual(len(self.processes),1);self.assertFalse((self.root/"round-2-1").exists())
        self.start_allowed.set();self.run_maze();self.round(2,1);self.go(2,1);self.wait_idle()
        self.assertEqual(len(self.processes),2)

    def test_explicit_owner_close_waits_for_registered_client(self):
        owner=self.real_sim();client=self.real_sim()
        try:
            self.assertTrue(owner.start());proc=owner.server.proc
            self.assertTrue(client.start());self.assertFalse(client.status.owner)
            done=threading.Event()
            t=threading.Thread(target=lambda:(owner.close(),done.set()),daemon=True);t.start()
            self.assertFalse(done.wait(.5));self.assertIsNone(proc.poll())
            client.close();self.assertTrue(done.wait(5));t.join(1)
            self.assertIsNotNone(proc.poll())
        finally:
            client.close();owner.close()

    def test_cli_owner_waits_through_gui_queue_then_exits_without_closing_gui(self):
        env=dict(os.environ,PYTHONPATH=str(Path(__file__).resolve().parents[1]),PYTHONDONTWRITEBYTECODE="1")
        owner=subprocess.Popen([sys.executable,"-B","-c",OWNER_CHILD,str(self.root)],
                               stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.PIPE,env=env)
        try:
            ready=owner.stdout.readline().decode("utf-8").strip()
            self.assertTrue(ready.startswith("READY "),ready);backend=int(ready.split()[-1])
            self.assertTrue(self.keeper.start_async(check_update=False))
            self.until(lambda:not self.keeper.job and self.keeper.state in (S.READY,GS.IDLE))
            self.run_maze(2);self.assertEqual(self.round(1,1),backend)
            self.assertEqual(self.keeper.sim.status.owner_pid,owner.pid)
            instance=self.keeper.sim.status.instance
            port=self.keeper.sim.status.port
            owner.stdin.write(b"finish\n");owner.stdin.flush()
            self.assertEqual(owner.stdout.readline().strip(),b"CLOSING")
            self.assertIsNone(owner.poll())
            self.go(1,1);self.assertEqual(self.round(1,2),backend)
            self.assertIsNone(owner.poll())
            self.assertTrue(lifecycle.clients_active(self.keeper.sim.state_file,instance))
            self.go(1,2)
            self.until(lambda:not self.launcher.running() and not self.keeper._idle_requested.is_set())
            # 独立CLI的正常 close 不应等到用户关闭空闲GUI窗口。
            try:
                owner.wait(4)
            except subprocess.TimeoutExpired:
                self.fail("CLI主人仍等待空闲GUI解除租约，实测GUI状态="+self.keeper.state)
            self.assertEqual(owner.returncode,0)
            self.assertEqual(owner.stdout.read().strip(),b"DONE")
            self.assertFalse(S._pid_alive(backend))
            self.assertFalse(S.port_in_use("127.0.0.1",port))
            self.assertFalse(lifecycle.clients_active(self.rt/"sim_server.json",instance))
            self.assertEqual(self.keeper.state,GS.IDLE);self.assertFalse(self.api("state")["sim"]["blocked"])
            self.assertIn("已断开共享服务",self.api("state")["sim"]["text"])
            self.run_maze();self.assertNotEqual(self.round(2,1),backend)
            self.assertTrue(self.keeper.sim.status.owner)
            self.go(2,1);self.wait_idle()
        finally:
            self.keeper.stop()
            if owner.poll() is None:
                try:owner.wait(5)
                except subprocess.TimeoutExpired:owner.terminate();owner.wait(5)
            for pipe in (owner.stdin,owner.stdout,owner.stderr):pipe.close()

    def test_two_registered_clients_keep_owner_alive_until_both_leave(self):
        self.boot();proc=self.processes[-1]
        a,b=self.real_sim(),self.real_sim()
        try:
            self.assertTrue(a.start());self.assertTrue(b.start())
            self.assertFalse(a.status.owner);self.assertFalse(b.status.owner)
            self.run_maze(2);self.assertEqual(self.round(1,1),proc.pid);self.go(1,1)
            self.assertEqual(self.round(1,2),proc.pid);self.go(1,2)
            self.until(lambda:not self.launcher.running() and bool(self.keeper._idle_wait_reason))
            a.close()
            time.sleep(2.2)
            self.assertIsNone(proc.poll())
            b.close();self.wait_idle();self.assertIsNotNone(proc.poll())
        finally:
            a.close();b.close()

    def test_legacy_shared_record_is_detached_without_killing_external(self):
        external=self.real_sim()
        try:
            self.assertTrue(external.start());proc=external.server.proc
            path=external.state_file;initial=path.read_bytes()
            record=json.loads(initial);instance=record.pop("instance")
            path.write_text(json.dumps(record),encoding="utf8")
            try:
                self.assertTrue(self.keeper.start_async(check_update=False));self.wait_idle()
                self.assertIsNone(proc.poll());self.assertFalse(lifecycle.clients_active(path,instance))
                self.run_maze();self.assertEqual(self.round(1,1),proc.pid)
                self.assertFalse(self.keeper.sim.status.owner);self.assertFalse(self.keeper.sim.status.instance)
                self.go(1,1);self.wait_idle()
                self.assertIsNone(proc.poll());self.assertEqual(json.loads(path.read_text("utf8")),record)
                self.assertIn("已断开共享服务",self.api("state")["sim"]["text"])
            finally:
                self.keeper.stop();path.write_bytes(initial)
        finally:
            external.close()
