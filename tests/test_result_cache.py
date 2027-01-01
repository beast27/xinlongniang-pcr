from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3

from longniang_pcr.sim.cache import ResultCache, request_key


def test_result_cache_rotation_and_reopen(tmp_path):
    p = tmp_path / "cache.sqlite"
    c = ResultCache(p, generation_bytes=64*1024)
    for i in range(40):
        c.put_many({str(i): {"n": i, "payload": "x"*4200}})
        assert c.get_many([str(i)])[str(i)]["n"] == i
    assert c.previous.exists()
    assert p.stat().st_size <= 64*1024
    assert c.previous.stat().st_size <= 64*1024
    assert c.get_many(["0"]) == {}
    c.close()
    again = ResultCache(p, generation_bytes=64*1024)
    assert again.get_many(["39", "38"])["39"]["n"] == 39
    again.close()


def test_result_cache_compacts_legacy_preserving_recent_data(tmp_path):
    p = tmp_path / "cache.sqlite"
    db = sqlite3.connect(p)
    db.execute("create table result (key text primary key, body text not null, at real not null)")
    # Legacy DB exceeds the limit; never test using user's actual runtime file.
    db.executemany("insert into result values (?, ?, ?)",
                   [(str(i), '{"payload":"' + "x"*800 + '"}', i) for i in range(700)])
    db.commit()
    db.close()
    old_size = p.stat().st_size
    c = ResultCache(p, generation_bytes=512*1024)
    assert p.stat().st_size < old_size
    assert p.stat().st_size <= 512*1024
    assert "699" in c.get_many(["699"])
    assert "0" not in c.get_many(["0"])
    c.put_many({"new": {"ok": True}})
    assert c.get_many(["new"]) == {"new": {"ok": True}}
    c.close()


def test_concurrent_access_and_ownership(tmp_path):
    p = tmp_path / "cache.sqlite"
    c = ResultCache(p)
    other = ResultCache(p)
    other.put_many({"blocked": {"ok": True}})
    assert other.get_many(["blocked"]) == {}
    assert c.get_many(["blocked"]) == {}
    def job(i):
        c.put_many({str(i): {"n": i}})
        return c.get_many([str(i)])[str(i)]["n"]
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert list(pool.map(job, range(32))) == list(range(32))
    c.close()
    other.close()
    resumed = ResultCache(p)
    assert resumed.get_many(["0", "31"]) == {"0": {"n": 0}, "31": {"n": 31}}
    resumed.close()


def test_sqlite_full_degrades_without_exception(tmp_path):
    p = tmp_path / "cache.sqlite"
    c = ResultCache(p)
    c._db.execute("pragma max_page_count=3")
    c.put_many({"large": {"payload": "x"*50000}})
    assert c.get_many(["large"]) == {}
    # SQLite write locks also degrade rather than aborting the battle.
    blocker = sqlite3.connect(p)
    blocker.execute("begin exclusive")
    c.put_many({"locked": {"ok": True}})
    assert c.get_many(["locked"]) == {}
    blocker.close()
    c.put_many({"recover": {"ok": True}})
    assert c.get_many(["recover"]) == {"recover": {"ok": True}}
    c.close()


def test_request_identity():
    assert request_key({"u":1}, "prog", "data") != request_key({"u":2}, "prog", "data")
    assert request_key({"u":1}, "prog", "data") != request_key({"u":1}, "new", "data")
    assert request_key({"u":1}, "prog", "data") != request_key({"u":1}, "prog", "new")
def test_reset_all_generations_and_preserve_live_cache(tmp_path):
    from tools import reset
    from longniang_pcr.sim.cache import disk_usage
    (tmp_path / "tools").mkdir()
    (tmp_path / "tools/gui.py").touch()
    (tmp_path / "longniang_pcr").mkdir()
    (tmp_path / "longniang_pcr/__init__.py").touch()
    rt = tmp_path / "runtime"
    p = rt / "sim_cache.sqlite"
    c = ResultCache(p, generation_bytes=64*1024)
    for i in range(35):
        c.put_many({str(i): {"n": i, "payload": "x"*4200}})
    assert c.previous.exists()
    report = disk_usage(p)
    assert report["bytes"] == p.stat().st_size+c.previous.stat().st_size
    assert set(report["files"]) == {p.name, c.previous.name}
    unrelated = rt / "not-a-cache.sqlite"
    unrelated.write_text("preserve")
    (tmp_path / "logs").mkdir()
    log = tmp_path / "logs/test.log"
    log.write_text("preserve while running")
    listed = {f for f, *_ in reset.plan(tmp_path, rt)}
    assert p in listed and c.previous in listed
    assert reset.run(["--yes"], root=tmp_path, rt=rt, say=lambda _:None) == 1
    assert log.exists()
    assert c.get_many(["34"])["34"]["n"] == 34
    c.close()
    assert reset.run(["--yes"], root=tmp_path, rt=rt, say=lambda _:None) == 0
    assert disk_usage(p)["bytes"] == 0 and not log.exists()
    assert unrelated.read_text() == "preserve"
    c = ResultCache(p)
    assert c.get_many(["34"]) == {}
    c.close()


def test_reset_busy_legacy_database_preserves_generations(tmp_path):
    from longniang_pcr.sim.cache import acquire_owner, clear_owned_cache
    p = tmp_path / "cache.sqlite"
    c = ResultCache(p)
    c.put_many({"k": {"ok": True}})
    c.close()
    db = sqlite3.connect(p)
    db.execute("begin exclusive")
    owner = acquire_owner(p)
    try:
        assert owner is not None
        assert p in clear_owned_cache(p)
        assert p.exists()
    finally:
        owner.close()
        db.close()
def test_limit_configuration_is_global_and_strict(tmp_path):
    import json
    from unittest.mock import patch
    from longniang_pcr import config, paths, profiles
    from longniang_pcr.sim.cache import generation_limit_bytes
    p = tmp_path / "config" / "settings.json"
    p.parent.mkdir()
    local = tmp_path / "profile"
    (local / "config").mkdir(parents=True)
    (local / "config/settings.json").write_text('{"sim_cache_limit_mib":8192}')
    legacy = profiles.Profile(profiles.LEGACY, tmp_path)
    named = profiles.Profile("a"*32, local)
    with patch.object(paths, "PROJECT_ROOT", tmp_path):
        assert config.load(legacy)["sim_cache_limit_mib"] == 2048
        config.save_patch({"sim_cache_limit_mib": 512}, root=tmp_path)
        assert config.load(legacy)["sim_cache_limit_mib"] == 512
        assert config.load(named)["sim_cache_limit_mib"] == 512
        original = p.read_bytes()
        for bad in (True, False, 256.0, "256", 255, 16385, None, [], {}):
            try:
                config.save_patch({"sim_cache_limit_mib": bad}, root=tmp_path)
            except ValueError:
                pass
            else:
                raise AssertionError(f"accepted {bad!r}")
            assert p.read_bytes() == original
        p.write_text(json.dumps({"sim_cache_limit_mib": -1}))
        assert config.load(named)["sim_cache_limit_mib"] == 2048
    assert generation_limit_bytes(2048) == 680*1024*1024
    for limit in (256, 512, 2048, 16384):
        assert generation_limit_bytes(limit)*3 < limit*1024*1024


def test_manual_clear_reports_busy_and_real_bytes(tmp_path):
    from longniang_pcr.sim.cache import clear_cache, disk_usage
    p = tmp_path / "sim_cache.sqlite"
    c = ResultCache(p, generation_bytes=65536)
    for i in range(35):
        c.put_many({str(i): {"n": i, "payload":"x"*4200}})
    total = disk_usage(p, limit_mib=512)["bytes"]
    busy = clear_cache(p)
    assert not busy["ok"] and busy["why"] and busy["freed_bytes"] == 0
    assert busy["remaining_bytes"] == total
    assert c.get_many(["34"])["34"]["n"] == 34
    c.close()
    result = clear_cache(p)
    assert result["ok"] and result["freed_bytes"] == total and result["remaining_bytes"] == 0
    assert clear_cache(p)["ok"]
def test_manual_cleanup_refuses_reparse_parent_and_files(tmp_path):
    from unittest.mock import patch
    from longniang_pcr.sim import cache
    target = tmp_path / "sim_cache.sqlite"
    c = ResultCache(target)
    c.put_many({"x":{"ok": True}})
    c.close()
    original = target.read_bytes()
    for bad in (target.parent, target, target.with_name(target.name+".previous"),
                target.with_name(target.name+".lock")):
        # Inject the Windows filesystem reparse observation without requiring
        # elevated privileges to create a junction in the test sandbox.
        with patch.object(cache, "_is_reparse", side_effect=lambda p: p == bad):
            assert not cache.clear_cache(target)["ok"]
            assert not cache.disk_usage(target)["ok"]
        assert target.read_bytes() == original



def test_manual_clear_refuses_shared_hardlink(tmp_path):
    # Controlled NTFS metadata: this sandbox may not allow creating hard links.
    # No external file or real user's data is involved.
    from types import SimpleNamespace
    from unittest.mock import patch
    from longniang_pcr.sim.cache import clear_cache
    import stat
    p = tmp_path / "cache.sqlite"
    p.write_bytes(b"keep shared file")
    real = Path.lstat

    def metadata(path, *args, **kwargs):
        if path == p:
            return SimpleNamespace(st_mode=stat.S_IFREG, st_nlink=2, st_file_attributes=0)
        return real(path, *args, **kwargs)

    with patch.object(Path, "lstat", metadata):
        assert not clear_cache(p)["ok"]
        c = ResultCache(p)
        assert c._owner is None
        c.close()
    assert p.read_bytes() == b"keep shared file"
