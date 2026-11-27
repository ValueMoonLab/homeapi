"""HomeAPI 纯逻辑自测：标准库 only，不依赖任何运行中的服务。
用 mock + 临时目录覆盖数据文件读写、/join 限额、usage 聚合、适配层 CRUD 等。
运行：python selftest.py
"""
import json
import os
import tempfile
import threading
import unittest
from unittest import mock
from datetime import datetime, timezone, timedelta
from pathlib import Path

# 自测必须与部署 .env 隔离：导入被测模块前清掉所有 HOMEAPI_* 环境变量，
# 并把 envfile.load_env 置为 no-op（否则生产 .env 的 LAN_CIDR/MODELS 会污染断言）。
for _k in [k for k in os.environ if k.startswith("HOMEAPI_")]:
    os.environ.pop(_k)
import envfile
_real_load_env = envfile.load_env
envfile.load_env = lambda *a, **k: None

import agw_adapter as agw
import autojoin
import server


class TempBase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._orig_base = agw.BASE
        agw.BASE = self.base
        (self.base / "key_meta.json").write_text("{}", encoding="utf-8")
        (self.base / "people.json").write_text("[]", encoding="utf-8")
        (self.base / "labels.json").write_text(
            json.dumps([{"id": 1, "name": "device", "color": "blue"},
                        {"id": 2, "name": "app", "color": "violet"},
                        {"id": 3, "name": "shared", "color": "gray"}]), encoding="utf-8")
        (self.base / "issued_keys.json").write_text("{}", encoding="utf-8")

    def tearDown(self):
        agw.BASE = self._orig_base
        self._tmp.cleanup()

    def meta(self):
        return json.loads((self.base / "key_meta.json").read_text(encoding="utf-8"))


class TestDataFiles(TempBase):
    def test_save_load_roundtrip(self):
        agw.save_json("key_meta.json", {"k": {"person": "爸爸", "layer": "app"}})
        self.assertEqual(agw.load_json("key_meta.json", {}), {"k": {"person": "爸爸", "layer": "app"}})

    def test_load_corrupt_returns_default(self):
        (self.base / "key_meta.json").write_text("{half json", encoding="utf-8")
        self.assertEqual(agw.load_json("key_meta.json", {"d": 1}), {"d": 1})

    def test_save_is_atomic_valid_json(self):
        errors = []
        def writer(n):
            try:
                for i in range(40):
                    with agw.LOCK:
                        agw.save_json("key_meta.json", {"n": n, "i": i})
            except Exception as exc:
                errors.append(exc)
        threads = [threading.Thread(target=writer, args=(n,)) for n in range(6)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(errors, [])
        json.loads((self.base / "key_meta.json").read_text(encoding="utf-8"))

    def test_autojoin_store_roundtrip(self):
        orig = autojoin.STORE
        autojoin.STORE = self.base / "issued.json"
        try:
            autojoin._save({"a": {"key": "sk-home-x"}})
            self.assertEqual(autojoin._load(), {"a": {"key": "sk-home-x"}})
            autojoin.STORE.write_text("{bad", encoding="utf-8")
            self.assertEqual(autojoin._load(), {})
        finally:
            autojoin.STORE = orig

    def test_ensure_data_files_creates_missing_only(self):
        (self.base / "key_meta.json").unlink()
        (self.base / "labels.json").unlink()
        (self.base / "people.json").write_text('[{"id": 9, "name": "keep"}]', encoding="utf-8")
        agw.ensure_data_files()
        self.assertEqual(agw.load_json("key_meta.json", None), {})
        self.assertEqual(len(agw.load_json("labels.json", [])), 3)
        self.assertEqual(agw.load_json("people.json", []), [{"id": 9, "name": "keep"}])


class TestJoin(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.base = Path(self._tmp.name)
        self._orig = (autojoin.STORE, autojoin._upstream, autojoin.RATE_MAX)
        autojoin.STORE = self.base / "issued.json"
        autojoin.RATE_MAX = 1000
        autojoin._attempts.clear()
        autojoin._people_cache.clear()
        autojoin._label_cache.clear()
        self.keys = {}
        self.people = {}
        self.posts = []
        autojoin._upstream = self.fake_upstream

    def tearDown(self):
        autojoin.STORE, autojoin._upstream, autojoin.RATE_MAX = self._orig
        autojoin._attempts.clear()
        self._tmp.cleanup()

    def fake_upstream(self, method, path, master_key, payload=None):
        if method == "GET" and path.startswith("/api/keys"):
            return 200, {"data": [{"name": n, "status": r.get("status", "active"),
                                   "blocked": r.get("blocked", False)} for n, r in self.keys.items()]}
        if method == "POST" and path == "/api/keys":
            self.posts.append(payload)
            name = payload["name"]
            self.keys[name] = {"status": "active"}
            return 201, {"id": len(self.keys), "key": "sk-home-" + "a" * 48, "key_hint": "sk-...aaaa"}
        if method == "GET" and path.startswith("/api/labels"):
            return 200, {"data": [{"id": 1, "name": "device"}, {"id": 2, "name": "app"}, {"id": 3, "name": "shared"}]}
        if method == "GET" and path.startswith("/api/people"):
            return 200, {"data": [{"id": i, "name": n} for n, i in self.people.items()]}
        if method == "POST" and path == "/api/people":
            self.people[payload["name"]] = len(self.people) + 1
            return 201, {"id": self.people[payload["name"]]}
        if method == "POST" and path == "/api/labels":
            return 201, {"id": 9}
        raise AssertionError("unexpected upstream " + method + " " + path)

    def test_lan_ok(self):
        for ip in ("10.0.1.5", "172.16.0.9", "100.64.1.1", "127.0.0.1"):
            self.assertTrue(autojoin.lan_ok(ip), ip)
        for ip in ("8.8.8.8", "192.0.2.5", "not-an-ip"):
            self.assertFalse(autojoin.lan_ok(ip), ip)

    def test_lan_cidr_override(self):
        orig = autojoin.ALLOWED_NETS
        autojoin.ALLOWED_NETS = autojoin._parse_cidrs("192.0.2.0/24")
        try:
            self.assertTrue(autojoin.lan_ok("192.0.2.5"))
            self.assertTrue(autojoin.lan_ok("127.0.0.1"))
            self.assertFalse(autojoin.lan_ok("10.0.1.5"))
        finally:
            autojoin.ALLOWED_NETS = orig

    def test_limit_and_reuse(self):
        ip = "10.0.1.50"
        for dev in ("pc1", "pc2", "pc3"):
            status, _ = autojoin.join(ip, dev, "mk")
            self.assertEqual(status, 201)
        status, body = autojoin.join(ip, "pc4", "mk")
        self.assertEqual(status, 409)
        self.assertIn("已领满", body["error"])
        status, body = autojoin.join(ip, "pc1", "mk")
        self.assertEqual(status, 200)
        self.assertTrue(body["reused"])

    def test_foreign_ip_denied(self):
        status, _ = autojoin.join("8.8.8.8", "pc", "mk")
        self.assertEqual(status, 403)

    def test_stale_deleted_reissues(self):
        ip = "10.0.1.60"
        status, first = autojoin.join(ip, "pc", "mk")
        self.assertEqual(status, 201)
        del self.keys[first["name"]]
        status, second = autojoin.join(ip, "pc", "mk")
        self.assertEqual(status, 201)
        self.assertFalse(second["reused"])

    def test_blocked_refused_not_bypassed(self):
        ip = "10.0.1.61"
        status, first = autojoin.join(ip, "pc", "mk")
        self.assertEqual(status, 201)
        self.keys[first["name"]]["status"] = "blocked"
        status, body = autojoin.join(ip, "pc", "mk")
        self.assertEqual(status, 409)
        self.assertIn("停用", body["error"])

    def test_person_normalized(self):
        status, body = autojoin.join("10.0.1.62", "phone", "mk", person="  爸爸  ", layer="app")
        self.assertEqual(status, 201)
        self.assertEqual(body["person"], "爸爸")
        self.assertIn("爸爸", self.people)

    def test_app_layer_requires_person(self):
        status, _ = autojoin.join("10.0.1.63", "phone", "mk", layer="app")
        self.assertEqual(status, 400)

    def test_device_app_sent_in_payload(self):
        autojoin.join("10.0.1.64", "mac-linux", "mk")
        payload = self.posts[-1]
        self.assertEqual(payload["device"], "mac-linux")
        self.assertIsNone(payload["app"])


class TestAdapter(TempBase):
    def test_infer_meta_explicit_device_wins(self):
        meta = agw.infer_meta("lan-10-0-0-5-mac-linux",
                              {"device": "mac-linux", "app": None, "labels": [1]})
        self.assertEqual(meta["device"], "mac-linux")
        self.assertIsNone(meta["app"])
        self.assertEqual(meta["layer"], "device")

    def test_infer_meta_legacy_name_parse(self):
        meta = agw.infer_meta("lan-10-0-0-5-mac-linux", {"labels": [1]})
        self.assertEqual(meta["device"], "mac")
        self.assertEqual(meta["app"], "linux")

    def test_create_key_put_includes_name(self):
        captured = {}
        def fake_admin(method, path, payload=None):
            if method == "PUT":
                captured.update(payload)
                return {"resources": [{"id": "uuid-1", "createdAt": "2026-11-27T00:00:00Z",
                                       "value": payload["resources"][0]["value"]}]}
            if method == "GET":
                return {"resources": []}
            return {}
        orig = agw.admin
        agw.admin = fake_admin
        try:
            status, result = agw.create_key({"name": "k1", "person_name": "爸爸"})
        finally:
            agw.admin = orig
        self.assertEqual(status, 201)
        self.assertEqual(captured["resources"][0]["name"], "k1")
        self.assertTrue(captured["resources"][0]["value"]["key"].startswith("sk-home-"))
        self.assertTrue(result["key"].startswith("sk-home-"))
        self.assertEqual(self.meta()["k1"]["key_hint"], "sk-..." + result["key"][-4:])

    def test_create_key_duplicate_race(self):
        state = {"resources": []}
        slock = threading.Lock()
        def fake_admin(method, path, payload=None):
            if method == "GET":
                with slock:
                    return {"resources": list(state["resources"])}
            if method == "PUT":
                with slock:
                    res = {"id": "uuid-%d" % len(state["resources"]),
                           "createdAt": "2026-11-27T00:00:00Z",
                           "value": payload["resources"][0]["value"]}
                    state["resources"].append(res)
                    return {"resources": [res]}
            return {}
        orig = agw.admin
        agw.admin = fake_admin
        results = []
        def worker():
            try:
                results.append(agw.create_key({"name": "dup"})[0])
            except agw.APIError as exc:
                results.append(exc.status)
        try:
            threads = [threading.Thread(target=worker) for _ in range(10)]
            for t in threads: t.start()
            for t in threads: t.join()
        finally:
            agw.admin = orig
        self.assertEqual(results.count(201), 1)
        self.assertEqual(results.count(409), 9)

    def test_unblock_reuses_issued_key_and_preserves_meta(self):
        issued_key = "sk-home-" + "b" * 48
        (self.base / "issued_keys.json").write_text(json.dumps(
            {"k1": {"key": issued_key, "key_hint": "sk-...bbbb"}}), encoding="utf-8")
        (self.base / "key_meta.json").write_text(json.dumps(
            {"k1": {"revoked": True, "person": "爸爸", "layer": "app",
                    "app": "qoder", "device": "computer", "resource_id": "old"}}), encoding="utf-8")
        captured = {}
        def fake_admin(method, path, payload=None):
            if method == "PUT":
                captured.update(payload)
                return {"resources": [{"id": "uuid-new", "createdAt": "2026-11-27T00:00:00Z",
                                       "value": payload["resources"][0]["value"]}]}
            return {}
        orig_admin, orig_find = agw.admin, agw.find_resource
        agw.admin = fake_admin
        agw.find_resource = lambda identifier: None
        try:
            out = agw.block_key("old", False)
        finally:
            agw.admin, agw.find_resource = orig_admin, orig_find
        self.assertTrue(out["ok"])
        self.assertEqual(captured["resources"][0]["name"], "k1")
        self.assertEqual(captured["resources"][0]["value"]["key"], issued_key)
        meta = self.meta()["k1"]
        self.assertFalse(meta["revoked"])
        self.assertEqual(meta["person"], "爸爸")
        self.assertEqual(meta["layer"], "app")
        self.assertEqual(meta["resource_id"], "uuid-new")

    def test_unblock_missing_meta_no_keyerror(self):
        resource = {"id": "uuid-x", "name": "k2", "value": {"metadata": {"name": "k2"}, "key": "«redacted»"}}
        orig_find = agw.find_resource
        agw.find_resource = lambda identifier: resource
        try:
            out = agw.block_key("k2", False)
        finally:
            agw.find_resource = orig_find
        self.assertTrue(out["ok"])
        self.assertFalse(self.meta()["k2"]["revoked"])

    def test_local_create_concurrent_unique_ids(self):
        results = []
        def worker(i):
            try:
                results.append(agw.local_create("people", {"name": "p%d" % i})[1]["id"])
            except agw.APIError as exc:
                results.append(exc.status)
        threads = [threading.Thread(target=worker, args=(i,)) for i in range(12)]
        for t in threads: t.start()
        for t in threads: t.join()
        self.assertEqual(sorted(results), list(range(1, 13)))
        rows = json.loads((self.base / "people.json").read_text(encoding="utf-8"))
        self.assertEqual(len(rows), 12)
        self.assertEqual(len({r["id"] for r in rows}), 12)

    def test_key_hint_prefers_meta_then_issued(self):
        resource = {"id": "u", "name": "k1", "value": {"metadata": {"name": "k1"}, "key": "«redacted»"}}
        (self.base / "key_meta.json").write_text(json.dumps(
            {"k1": {"key_hint": "sk-...abcd", "layer": "device"}}), encoding="utf-8")
        self.assertEqual(agw.key_public(resource)["key_hint"], "sk-...abcd")
        (self.base / "key_meta.json").write_text(json.dumps({"k1": {"layer": "device"}}), encoding="utf-8")
        (self.base / "issued_keys.json").write_text(json.dumps(
            {"k1": {"key_hint": "sk-...ef01"}}), encoding="utf-8")
        self.assertEqual(agw.key_public(resource)["key_hint"], "sk-...ef01")
        (self.base / "issued_keys.json").write_text("{}", encoding="utf-8")
        self.assertEqual(agw.key_public(resource)["key_hint"], "sk-...????")


class TestUsage(TempBase):
    def test_collect_usage_aggregation(self):
        now = datetime.now(timezone.utc)
        old = (now.replace(day=1) - timedelta(days=2)).isoformat()
        logs = [
            {"startedAt": now.isoformat(), "httpStatus": 200, "durationMs": 100,
             "usage": {"inputTokens": 10, "outputTokens": 5},
             "attributes": {"agw.api_key.name": "k1"}, "genAi": {"requestModel": "qwen3.6"}},
            {"startedAt": now.isoformat(), "httpStatus": 500, "durationMs": 200, "error": "boom",
             "usage": {"inputTokens": 3, "outputTokens": 0},
             "attributes": {"agw.api_key.name": "k1"}, "genAi": {"requestModel": "qwen3.6"}},
            {"startedAt": old, "httpStatus": 200, "usage": {"inputTokens": 999, "outputTokens": 999},
             "attributes": {"agw.api_key.name": "k1"}},
        ]
        (self.base / "key_meta.json").write_text(json.dumps({"k1": {"person": "爸爸"}}), encoding="utf-8")
        (self.base / "people.json").write_text(json.dumps([{"id": 1, "name": "爸爸"}]), encoding="utf-8")
        orig_logs, orig_res = agw.fetch_logs, agw.key_resources
        agw.fetch_logs = lambda: logs
        agw.key_resources = lambda: []
        try:
            data = agw.collect_usage()
        finally:
            agw.fetch_logs, agw.key_resources = orig_logs, orig_res
        totals = data["totals"]
        self.assertEqual(totals["requests"], 2)
        self.assertEqual(totals["failed_requests"], 1)
        self.assertEqual(totals["prompt_tokens"], 13)
        self.assertEqual(totals["completion_tokens"], 5)
        self.assertEqual(totals["latency_ms"], 300)
        by_person = {row["person_name"]: row for row in data["by_person"]}
        self.assertEqual(by_person["爸爸"]["requests"], 2)
        self.assertEqual(by_person["爸爸"]["person_id"], 1)
        by_key = {row["key_name"]: row for row in data["by_key"]}
        self.assertEqual(by_key["k1"]["prompt_tokens"], 13)

    def test_add_usage_string_numbers(self):
        total = agw.empty_usage()
        agw.add_usage(total, {"httpStatus": 200, "usage": {"inputTokens": "7", "outputTokens": "2"},
                              "durationMs": "50"})
        self.assertEqual(total["prompt_tokens"], 7)
        self.assertEqual(total["completion_tokens"], 2)
        self.assertEqual(total["latency_ms"], 50)


class TestMisc(unittest.TestCase):
    def test_protect_master_key_nested(self):
        mk = "sk-master-secret-value"
        payload = {"a": [mk, {"b": "prefix " + mk + " suffix"}], "c": 1}
        out = server.protect_master_key(payload, mk)
        self.assertNotIn(mk, json.dumps(out))
        self.assertEqual(out["c"], 1)
        self.assertEqual(out["a"][0], "[已隐藏]")

    def test_portal_page_from_host_header(self):
        orig_url, orig_port = server.PUBLIC_URL, server.PORT
        server.PUBLIC_URL, server.PORT = "", 8081
        try:
            self.assertIn("http://192.0.2.10:8081/join", server.portal_page("192.0.2.10:80"))
            self.assertIn("http://127.0.0.1:8081/join", server.portal_page(None))
        finally:
            server.PUBLIC_URL, server.PORT = orig_url, orig_port

    def test_portal_page_public_url_and_escape(self):
        orig_url = server.PUBLIC_URL
        try:
            server.PUBLIC_URL = "http://192.0.2.20:9000"
            self.assertIn("http://192.0.2.20:9000/join", server.portal_page("ignored:80"))
            server.PUBLIC_URL = ""
            self.assertNotIn("<script>", server.portal_page('"><script>alert(1)</script>'))
        finally:
            server.PUBLIC_URL = orig_url

    def test_envfile_load_no_override(self):
        with tempfile.TemporaryDirectory() as tmp:
            env_path = Path(tmp) / ".env"
            env_path.write_text("HOMEAPI_TEST_VAR=fromfile\n# comment\nHOMEAPI_EXISTING=fromfile\n",
                                encoding="utf-8")
            with mock.patch.dict(os.environ, {"HOMEAPI_EXISTING": "fromenv"}):
                os.environ.pop("HOMEAPI_TEST_VAR", None)
                _real_load_env(env_path)
                self.assertEqual(os.environ.get("HOMEAPI_TEST_VAR"), "fromfile")
                self.assertEqual(os.environ.get("HOMEAPI_EXISTING"), "fromenv")


if __name__ == "__main__":
    unittest.main(verbosity=2)
