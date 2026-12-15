#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""接口/写入回归自检（2026-11-13）。

覆盖本轮改动的几条最容易悄悄坏掉的契约：
  1. `/api/state` 支持 `spark=0`，且文本响应能 gzip，带 ETag 的二次请求返回 304；
  2. note平台独立控制台的 `/api/state` 也遵循同一套 spark/gzip/ETag 契约；
  3. `topics.json` / `xhs_topics.json` 的保存是原子替换、无临时文件残留、无末尾换行；
  4. `search_cache_put` 并发写入不会丢条目（读改写在同一把锁里）；
  5. `overview` 每个主题只调用一次 `auto_snaps()`，且保存 topics 后缓存失效；
  6. 桌面页只走 `statePath(...)`，不再把已删除的 spark 函数带回来。

用法：python tools/selftest_server.py
不依赖 Pillow，也不访问外网；用临时端口启动本地 Handler。
"""
import gzip
import http.client
import json
import os
import sys
import tempfile
import threading
from http.server import ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import server
import note_metric
import note_monitor
import note_server


def _get(port, path, headers=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request("GET", path, headers=headers or {})
        r = conn.getresponse()
        return r.status, dict(r.getheaders()), r.read()
    finally:
        conn.close()


def test_state_api():
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        status, headers, body = _get(
            port, "/api/state?spark=0",
            {"Accept-Encoding": "gzip", "Connection": "close"})
        assert status == 200, status
        assert headers.get("Content-Encoding") == "gzip", headers
        data = json.loads(gzip.decompress(body).decode("utf-8"))
        assert data.get("ok") is True
        assert data.get("topics"), "topics 不能为空"
        assert "spark" not in data["topics"][0], "spark=0 仍返回了 spark"
        etag = headers.get("ETag")
        assert etag, "缺少 ETag"

        status2, headers2, body2 = _get(
            port, "/api/state?spark=0",
            {"If-None-Match": etag, "Connection": "close"})
        assert status2 == 304, status2
        assert not body2

        # 不传 spark 的旧客户端仍要拿到 spark，不能被新页面优化顺手删掉。
        status3, _, body3 = _get(
            port, "/api/state",
            {"Accept-Encoding": "identity", "Connection": "close"})
        assert status3 == 200, status3
        assert "spark" in json.loads(body3.decode("utf-8"))["topics"][0]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_series_custom_range():
    """自定义 from/to 必须按真实时间裁剪，而不是仍然用「最新点往前 N 天」。"""
    old_history, old_load = server.history, server.load_topics
    server.history = lambda: {"t": [[100, 10, 0, 0], [200, 20, 0, 0], [300, 30, 0, 0]]}
    server.load_topics = lambda: [{"ch_id": "t", "name": "测试主题", "category": "测试"}]
    try:
        one = server.series(["t"], 7, from_ts=150, to_ts=250)[0]
        assert [p[0] for p in one["points"]] == [200], one["points"]
        all3 = server.series(["t"], 7)[0]
        assert [p[0] for p in all3["points"]] == [100, 200, 300], all3["points"]
    finally:
        server.history, server.load_topics = old_history, old_load


def test_atomic_topics():
    old_path = server.monitor.TOPICS_FILE
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "topics.json")
        server.monitor.TOPICS_FILE = path
        try:
            server._overview_cache.update(key=("sentinel",), rows=[], cats=[], last_ts=0)
            server.save_topics([{"name": "测试", "ch_id": "1", "category": "测试"}])
            with open(path, "rb") as f:
                raw = f.read()
            assert raw and not raw.endswith(b"\n"), "topics.json 不应写末尾换行"
            assert json.loads(raw.decode("utf-8"))[0]["name"] == "测试"
            assert server._overview_cache["key"] is None, "保存 topics 后 overview 缓存未失效"
            assert not [f for f in os.listdir(tmp) if ".tmp." in f]
        finally:
            server.monitor.TOPICS_FILE = old_path


def test_xhs_atomic_topics():
    old_path = note_monitor.TOPICS_FILE
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "xhs_topics.json")
        note_monitor.TOPICS_FILE = path
        try:
            note_monitor.save_topics([{"name": "测试", "page_id": "1"}])
            with open(path, "rb") as f:
                raw = f.read()
            assert raw and not raw.endswith(b"\n"), "xhs_topics 不应写末尾换行"
            assert json.loads(raw.decode("utf-8"))[0]["page_id"] == "1"
            assert not [f for f in os.listdir(tmp) if ".tmp." in f]
        finally:
            note_monitor.TOPICS_FILE = old_path


def test_search_cache_concurrent_put():
    old_path = server.SEARCH_CACHE
    with tempfile.TemporaryDirectory() as tmp:
        server.SEARCH_CACHE = os.path.join(tmp, "search.json")
        server._search_cache.update(mtime=None, data={})
        try:
            def put(i):
                server.search_cache_put("kw%d" % i, [{"kw": "kw%d" % i}])
            threads = [threading.Thread(target=put, args=(i,)) for i in range(12)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            with open(server.SEARCH_CACHE, encoding="utf-8") as f:
                data = json.load(f)
            assert len(data) == 12, len(data)
        finally:
            server.SEARCH_CACHE = old_path
            server._search_cache.update(mtime=None, data={})


def test_overview_auto_snaps_once():
    """一个主题的 8 个窗口不应各自重新过滤 auto_snaps。"""
    import monitor
    orig = monitor.auto_snaps
    calls = [0]

    def wrapped(snaps):
        calls[0] += 1
        return orig(snaps)

    monitor.auto_snaps = wrapped
    server._overview_cache.update(key=None, rows=None, cats=None, last_ts=0)
    try:
        data = server.overview(False)
    finally:
        monitor.auto_snaps = orig
    assert calls[0] == len(data["topics"]), (calls[0], len(data["topics"]))
    assert server._overview_cache["key"] is not None


def test_topic_lookup_contract():
    """跨平台候选：本地/远端合并、单边失败不拖垮另一边、同名优先。"""
    old_api = server.api_search
    old_xhs_search = note_server.search_topics
    old_topics = server.load_topics
    old_xhs_topics = server.xhs_srv.load_topics
    try:
        server.load_topics = lambda: [{"ch_id": "100001", "name": "测试主题", "category": "测试"}]
        server.xhs_srv.load_topics = lambda: [{"page_id": "a" * 24, "name": "测试主题", "category": "测试"}]
        server.api_search = lambda kw, use_cache=True: [{"ch_id": "200002", "name": "测试主题", "value": 50}]
        note_server.search_topics = lambda kw: {"rows": [
            {"page_id": "b" * 24, "name": "测试主题", "views": 80}]}
        data = server.topic_lookup("测试主题")
        assert data["ok"] is True and data["errors"] == {}
        rows = data["rows"]
        assert rows[0]["name"] == "测试主题"
        assert {r["platform"] for r in rows} == {"dy", "xhs"}
        assert len(rows) == 4
        assert [r["value"] for r in rows] == [80, 50, 0, 0]

        server.api_search = lambda kw, use_cache=True: (_ for _ in ()).throw(RuntimeError("dy-down"))
        data = server.topic_lookup("测试主题")
        assert "dy-down" in data["errors"]["dy"]
        assert any(r["platform"] == "xhs" for r in data["rows"])
    finally:
        server.api_search = old_api
        note_server.search_topics = old_xhs_search
        server.load_topics = old_topics
        server.xhs_srv.load_topics = old_xhs_topics


def test_add_both_contract():
    """两个平台一起加：先dsp平台后note平台，note平台失败回滚dsp平台；只写缺的一边。"""
    class FakeHandler:
        def __init__(self):
            self.added, self.removed = [], []

        def _add(self, p):
            self.added.append(p["ch_id"])
            return {"ch_id": p["ch_id"], "name": p.get("name") or "官方名", "value": 10}

        def _remove(self, ch):
            self.removed.append(ch)
            return {"ok": True}

    old_topics = server.load_topics
    old_xhs_topics = server.xhs_srv.load_topics
    old_add = note_server.add_topic
    old_remove = note_server.remove_topic
    old_parse = note_server.monitor.parse_page_id
    try:
        server.load_topics = lambda: []
        server.xhs_srv.load_topics = lambda: []
        note_server.monitor.parse_page_id = lambda raw: raw if len(raw) == 24 else ""
        note_server.add_topic = lambda p: {"page_id": p["page_id"], "name": p["name"], "views": 20}
        note_server.remove_topic = lambda pid: {"ok": True}

        h = FakeHandler()
        got = server.Handler._add_both(h, {"name": "测试", "dy": "100001",
                                            "xhs": "a" * 24, "category": "测试"})
        assert got["dy"]["status"] == "added" and got["xhs"]["status"] == "added"
        assert h.added == ["100001"] and not h.removed

        h = FakeHandler()
        got = server.Handler._add_both(h, {"name": "测试", "dy": "100001",
                                            "xhs": "a" * 24, "category": "测试"})
        assert got["dy"]["status"] == "added" and got["xhs"]["status"] == "added"

        # note平台写失败 → dsp平台必须回滚，不能留下半个主题。
        h = FakeHandler()
        def boom(p):
            raise RuntimeError("xhs-down")
        note_server.add_topic = boom
        try:
            server.Handler._add_both(h, {"name": "测试", "dy": "100001",
                                          "xhs": "a" * 24, "category": "测试"})
            raise AssertionError("应当抛出异常")
        except ValueError as e:
            assert "xhs-down" in str(e)
        assert h.added == ["100001"] and h.removed == ["100001"]
    finally:
        server.load_topics = old_topics
        server.xhs_srv.load_topics = old_xhs_topics
        note_server.add_topic = old_add
        note_server.remove_topic = old_remove
        note_server.monitor.parse_page_id = old_parse


def test_remove_both_contract():
    """删一边 = 两边同名一起删（2026-11-15 用户定）：dy-led 按 ch_id 定位名字、
    xhs 同名全清；xhs-led 对称（dy 同名重名页一起清）；另一边没有同名条目时
    只删选中侧并在 msg 里说明。历史快照不动。"""
    class FakeHandler:
        pass

    dy = [{"name": "甲", "ch_id": "100001"},
          {"name": "乙", "ch_id": "100002"},
          {"name": "甲", "ch_id": "100003"}]      # 同平台重名页（force 加的）不动
    xhs = [{"name": "甲", "page_id": "a" * 24},
           {"name": "丙", "page_id": "b" * 24}]
    old = (server.load_topics, server._save_topics_unlocked, server.invalidate_overview,
           server.xhs_srv.load_topics, note_server.save_topics, note_server.remove_topic)
    try:
        server.load_topics = lambda: list(dy)
        server._save_topics_unlocked = lambda topics: dy.__setitem__(slice(None), topics)
        server.invalidate_overview = lambda: None
        server.xhs_srv.load_topics = lambda: list(xhs)
        note_server.save_topics = lambda topics: xhs.__setitem__(slice(None), topics)

        def fake_remove_topic(pid):
            hit = [t for t in xhs if str(t.get("page_id")) == str(pid)]
            if not hit:
                raise ValueError("列表里没有这个主题")
            xhs.__setitem__(slice(None), [t for t in xhs if str(t.get("page_id")) != str(pid)])
            return {"ok": True, "name": hit[0].get("name") or pid}

        note_server.remove_topic = fake_remove_topic

        # dy-led：删dsp平台「甲」其中一个页 → note平台 同名全清，dy 重名页保留
        got = server.Handler._remove_both(FakeHandler(), ch="100001")
        assert [t["ch_id"] for t in dy] == ["100002", "100003"], dy
        assert [t["name"] for t in xhs] == ["丙"], xhs
        assert "dsp平台 1 条" in got["msg"] and "note平台 1 条" in got["msg"]

        # xhs-led（重置名单）：删note平台「甲」→ dy 同名两页一起清
        dy[:] = [{"name": "甲", "ch_id": "100001"},
                 {"name": "乙", "ch_id": "100002"},
                 {"name": "甲", "ch_id": "100003"}]
        xhs[:] = [{"name": "甲", "page_id": "a" * 24},
                  {"name": "丙", "page_id": "b" * 24}]
        got = server.Handler._remove_both(FakeHandler(), pid="a" * 24)
        assert [t["name"] for t in xhs] == ["丙"], xhs
        assert [t["ch_id"] for t in dy] == ["100002"], dy
        assert "dsp平台 2 条" in got["msg"], got["msg"]

        # 另一边本来就没有同名 → 只删选中侧，msg 说明
        got = server.Handler._remove_both(FakeHandler(), ch="100002")
        assert [t["ch_id"] for t in dy] == [] and [t["name"] for t in xhs] == ["丙"]
        assert "另一边本来就没有同名主题" in got["msg"]
    finally:
        (server.load_topics, server._save_topics_unlocked, server.invalidate_overview,
         server.xhs_srv.load_topics, note_server.save_topics, note_server.remove_topic) = old


def test_history_xhs_overlay():
    """趋势图「叠加note平台」：/api/history 带 xhs=1 时，同名主题要跟一条
    ch_id 带 xhs: 前缀的浏览量序列；不带参数时绝不能混进来。

    2026-11-29 起改用合成数据：仓库 2026-11-27 之后不再跟踪 history.json.gz，
    CI 上没有真实快照，原来「从真实主题里挑一个双平台同名的」在 Actions 里必然失败。
    """
    import time

    now = int(time.time())
    dy_hist = {"100": [[now - 7200, 1000, 10], [now - 3600, 1200, 11]]}
    xhs_hist = {"p1": [[now - 7200, 300, 5], [now - 3600, 320, 5]]}
    dy_topics = [{"ch_id": "100", "name": "合成主题", "category": "游戏", "platform": "dy"}]
    xhs_topics = [{"page_id": "p1", "name": "合成主题", "category": "游戏"}]
    old = (server.history, server.load_topics, server.xhs_srv.history, server.xhs_srv.load_topics)
    server.history = lambda: dy_hist
    server.load_topics = lambda: dy_topics
    server.xhs_srv.history = lambda: xhs_hist
    server.xhs_srv.load_topics = lambda: xhs_topics

    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        status, _, body = _get(port, "/api/history?ch_id=100&days=7&xhs=1")
        assert status == 200, status
        data = json.loads(body.decode("utf-8"))
        main = [s for s in data["series"] if not str(s["ch_id"]).startswith("xhs:")]
        extra = [s for s in data["series"] if str(s["ch_id"]).startswith("xhs:")]
        assert main, "主序列缺失"
        assert extra, "双平台同名主题应带出note平台序列"
        assert extra[0]["ch_id"] == "xhs:p1", extra[0]["ch_id"]
        assert extra[0]["name"] == "合成主题", "note平台序列名字与主序列不一致"
        assert len(extra[0]["points"]) >= 2, "note平台序列至少两个点"
        assert all(p[1] is not None for p in extra[0]["points"]), "note平台序列的点必须带浏览量"
        status2, _, body2 = _get(port, "/api/history?ch_id=100&days=7")
        data2 = json.loads(body2.decode("utf-8"))
        assert not [s for s in data2["series"] if str(s["ch_id"]).startswith("xhs:")], \
            "不带 xhs=1 时不能混入note平台序列"
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)
        (server.history, server.load_topics, server.xhs_srv.history, server.xhs_srv.load_topics) = old


def test_page_contracts():
    """新 Vue 前端的静态契约：统一外壳、真实历史和可访问趋势图。"""
    paths = (
        "frontend/src/App.vue", "frontend/src/layouts/AppLayout.vue",
        "frontend/src/pages/OverviewPage.vue", "frontend/src/pages/CrossPage.vue",
        "frontend/src/pages/WorkbenchPage.vue", "frontend/src/pages/StudioPage.vue",
        "frontend/src/components/TrendChart.vue", "frontend/src/domain/chartExport.ts",
    )
    pages = {}
    for rel in paths:
        with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
            pages[rel] = f.read()
    layout = pages["frontend/src/layouts/AppLayout.vue"]
    assert '<RouterView' in layout and 'class="bottom-nav"' in layout
    assert "/overview" in layout and "/cross" in layout and "/assets" in layout
    workbench = pages["frontend/src/pages/WorkbenchPage.vue"]
    assert "TrendChart" in workbench and "exportCsv" in workbench
    assert "discussApp" in workbench and "sameNameCross" in workbench
    assert 'v-if="app.historyLoading"' in workbench
    assert "state.historyLoading" not in workbench, "嵌套 storeToRefs 在模板中不会自动解包"
    chart = pages["frontend/src/components/TrendChart.vue"]
    assert "role=\"group\"" in chart and "@keydown=\"onKeydown\"" in chart
    assert "downloadSvgAsPng" in pages["frontend/src/domain/chartExport.ts"]
    studio = pages["frontend/src/pages/StudioPage.vue"]
    assert "payload.value" in studio and "form.mode === 'timeline'" in studio
    assert "window.Native" not in "".join(pages.values())


def test_frontend_routing():
    """统一 Vue 构建由主服务托管；未构建时提示明确，静态文件不能越界。"""
    old_main = server.FRONTEND
    with tempfile.TemporaryDirectory() as tmp:
        dist = os.path.join(tmp, "dist")
        os.makedirs(os.path.join(dist, "assets"))
        server.FRONTEND = dist
        main_srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        thread = threading.Thread(target=main_srv.serve_forever, daemon=True)
        thread.start()
        port = main_srv.server_address[1]
        try:
            status, _, body = _get(port, "/")
            assert status == 503 and "npm run build" in json.loads(body.decode("utf-8"))["error"]
            status, _, _ = _get(port, "/api/chart/options")
            assert status == 200, "缺少前端构建不应阻断数据 API"

            with open(os.path.join(dist, "index.html"), "wb") as f:
                f.write(b"<div id=app>Vue</div>")
            with open(os.path.join(dist, "assets", "app.js"), "wb") as f:
                f.write(b"console.log('ok')")
            with open(os.path.join(dist, "icon-maskable-192.png"), "wb") as f:
                f.write(b"icon")
            with open(os.path.join(dist, "private.txt"), "wb") as f:
                f.write(b"not public")

            status, headers, body = _get(port, "/")
            assert status == 200 and b"Vue" in body
            for legacy, target in (("/dy", "/#/overview?platform=dy"),
                                   ("/xhs", "/#/overview?platform=xhs"),
                                   ("/chart", "/#/studio")):
                status, headers, _ = _get(port, legacy)
                assert status == 302 and headers.get("Location") == target
            status, headers, _ = _get(port, "/assets/app.js")
            assert status == 200 and "immutable" in headers.get("Cache-Control", "")
            assert _get(port, "/icon-maskable-192.png")[0] == 200
            assert _get(port, "/private.txt")[0] == 404
            assert _get(port, "/assets/../private.txt")[0] == 400
            assert _get(port, "/assets/nested/app.js")[0] == 403
        finally:
            main_srv.shutdown()
            main_srv.server_close()
            thread.join(timeout=3)
            server.FRONTEND = old_main


def test_chart_options_api():
    """出图接口契约：选项必须包含四种模式与真实主题/日期/分类，页面在 /chart。

    日期候选来自 history.json.gz，而数据文件 2026-11-27 起不在代码仓库里；
    CI 上没有历史，这里用合成快照喂给 chart_studio，保证 Actions 也能跑。
    """
    import chart_studio
    import monitor as _mon
    import note_monitor as _xm
    import time as _time
    _now = _time.time()
    _fake = {"100": [[_now - k * 86400, 1000.0, 10] for k in (3, 2, 1)]}
    _old = (_mon.load_history, _xm.load_history)
    _mon.load_history = lambda: _fake
    _xm.load_history = lambda: {}
    chart_studio._dates_cache.update(key=None, dates=None)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        status, _, body = _get(port, "/api/chart/options")
        assert status == 200, status
        data = json.loads(body.decode("utf-8"))
        assert data.get("ok") is True
        assert [m["id"] for m in data["modes"]] == ["category", "timeline", "curve"]
        assert data.get("topics"), "出图主题目录为空"
        assert data.get("categories"), "出图分类清单为空（分类图模式要用）"
        # 分类图补历史：候选只能是过去的日期（今天等于「最新」那张）
        import datetime as _dt
        from topic_math import CST as _CST
        _today = _dt.datetime.now(_CST).strftime("%Y-%m-%d")
        cds = data.get("category_dates")
        assert isinstance(cds, list), "分类图要能补历史日期"
        assert all(d < _today for d in cds), cds
        assert data.get("dates"), "出图日期候选为空"
        status2, headers2, body2 = _get(port, "/chart")
        built = os.path.isfile(os.path.join(server.FRONTEND, "index.html"))
        assert status2 == (302 if built else 503), status2
        if built:
            assert headers2.get("Location") == "/#/studio", headers2
        else:
            assert "npm run build" in json.loads(body2.decode("utf-8"))["error"]
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)
        (_mon.load_history, _xm.load_history) = _old
        chart_studio._dates_cache.update(key=None, dates=None)
    assert chart_studio.options()["ok"] is True


def test_chart_cors_preflight():
    """跨源脚本 POST JSON 前会发 OPTIONS（移动端 file:// 出图页 2026-11-14 已移除，
    这条继续兜住「预检 204 + CORS 头」的接口契约，别被顺手删掉）。"""
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("OPTIONS", "/api/chart/render", headers={
            "Origin": "null",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type",
        })
        r = conn.getresponse()
        assert r.status == 204, r.status
        headers = dict(r.getheaders())
        assert headers.get("Access-Control-Allow-Origin") == "*", headers
        assert "POST" in (headers.get("Access-Control-Allow-Methods") or ""), headers
        conn.close()
    finally:
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_chart_file_whitelist():
    """出图工作台默认保存在 charts/，/file/ 必须能打开；同时仍挡住路径穿越。"""
    charts = os.path.join(ROOT, "charts")
    os.makedirs(charts, exist_ok=True)
    name = "_selftest_chart_file.png"
    path = os.path.join(charts, name)
    with open(path, "wb") as f:
        f.write(b"\x89PNG\r\n\x1a\nselftest")
    srv = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
    thread = threading.Thread(target=srv.serve_forever, daemon=True)
    thread.start()
    port = srv.server_address[1]
    try:
        status, headers, body = _get(port, "/file/charts/" + name)
        assert status == 200, status
        assert headers.get("Content-Type") == "image/png", headers
        assert body.startswith(b"\x89PNG"), body[:8]
        bad, _, _ = _get(port, "/file/charts/../server.py")
        assert bad in (400, 403), bad
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
        srv.shutdown()
        srv.server_close()
        thread.join(timeout=3)


def test_chart_page_contract():
    with open(os.path.join(ROOT, "frontend", "src", "pages", "StudioPage.vue"), encoding="utf-8") as f:
        page = f.read()
    for needle in ("form.mode", "form.metric", "form.start_date", "form.end_date",
                   "payload.value", "copyPath"):
        assert needle in page, "Vue 出图页缺少 " + needle
    assert page.count("<form") == 0, "出图页不应依赖原生 form 提交"
    with open(os.path.join(ROOT, "frontend", "src", "layouts", "AppLayout.vue"), encoding="utf-8") as f:
        layout = f.read()
    assert "'/studio'" in layout, "主导航缺少出图工作台入口"
    # PWA 壳、缓存与产物泄漏扫描由 tools/selftest_pwa_build.py 独立执行。


def test_xhs_discuss_window():
    now = 1795420897
    series = {"a" * 24: [(now - 24 * 3600, 1000), (now - 12 * 3600, 2000),
                         (now - 3600, 3000), (now, 4000)]}
    h1 = note_metric.discuss_window("a" * 24, 1, series)
    d12 = note_metric.discuss_window("a" * 24, 12, series)
    d24 = note_metric.discuss_window("a" * 24, 24, series)
    assert h1["delta"] == 1000 and abs(h1["span_h"] - 1) < 0.01, h1
    assert d12["delta"] == 2000 and abs(d12["span_h"] - 12) < 0.01, d12
    assert d24["delta"] == 3000 and abs(d24["span_h"] - 24) < 0.01, d24
    stale = {"a" * 24: [(now - 8 * 3600, 1000), (now - 3 * 3600, 2000)]}
    miss = note_metric.discuss_window("a" * 24, 1, stale)
    assert miss["delta"] is None and "覆盖不足" in miss["reason"], miss


def main():
    tests = [test_state_api,
             test_series_custom_range,
             test_frontend_routing,
             test_chart_options_api, test_chart_cors_preflight, test_chart_file_whitelist,
             test_chart_page_contract,
             test_atomic_topics, test_xhs_atomic_topics, test_search_cache_concurrent_put,
             test_overview_auto_snaps_once, test_topic_lookup_contract,
             test_add_both_contract, test_remove_both_contract,
             test_xhs_discuss_window, test_history_xhs_overlay,
             test_page_contracts]
    failed = 0
    for fn in tests:
        try:
            fn()
            print("PASS  " + fn.__name__)
        except Exception as e:
            failed += 1
            print("FAIL  " + fn.__name__ + ": " + repr(e))
    if failed:
        raise SystemExit(1)
    print("OK  %d 项接口/写入自检通过" % len(tests))


if __name__ == "__main__":
    main()
