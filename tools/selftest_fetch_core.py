#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取层自检：响应分类 / 自适应限流 / 抓取回放 / 传输回退。纯离线，不联网。

2026-12-02 新增。这四件是参考 Scrapling 落地到采集层的公共件，一旦判错
会直接表现为「整轮静默降级」或「被限流还继续猛打」，所以单独挡住：
  · classify_text 把空对象、限流、登录失效、风控页分开，别再一律当网络抖动；
  · AdaptiveThrottle 被限流要翻倍、恢复要回落、显式 gap 不能污染状态；
  · CAPTURE_DIR/REPLAY_DIR 录下来的响应必须能原样回放（改解析逻辑用）；
  · TLS_ENGINE=urllib 时仍能正常抓取（curl_cffi 装不上/排障时的退路）。
"""
import http.server
import json
import os
import shutil
import sys
import tempfile
import threading
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import fetch_core as fc  # noqa: E402

FAILED = []
PY = sys.executable


def check(desc, got, want):
    ok = got == want
    print("  %s   %-42s got=%s want=%s" % ("OK " if ok else "FAIL", desc, got, want))
    if not ok:
        FAILED.append(desc)


def check_true(desc, cond, detail=""):
    ok = bool(cond)
    print("  %s   %-42s %s" % ("OK " if ok else "FAIL", desc, detail))
    if not ok:
        FAILED.append(desc)


# ---------------------------------------------------------------- 1. 响应分类
print("\n[1] classify_text：把失败分成能程序判断的几类")
check("429 限流", fc.classify_text("", 429), fc.RATE_LIMIT)
check("461 note平台限流", fc.classify_text("", 461), fc.RATE_LIMIT)
check("412 风控", fc.classify_text("", 412), fc.RATE_LIMIT)
check("dsp平台 2483 未登录", fc.classify_text('{"status_code":2483}', 200), fc.AUTH)
check("note平台 -100 登录过期", fc.classify_text('{"code":-100,"success":false}', 200), fc.AUTH)
check("空对象算没数据", fc.classify_text("{}", 200), fc.EMPTY)
check("success=false 算没数据", fc.classify_text('{"success":false,"code":0}', 200), fc.EMPTY)
check("空串算没数据", fc.classify_text("   ", 200), fc.EMPTY)
check("正常 JSON 放行", fc.classify_text('{"status_code":0,"ch_info":{"view_count":1}}', 200), fc.OK)
# 曾经把裸数字 461 当关键词：dsp平台 JSON 里 view_count 含 461 就被误判限流，
# 一轮 93 主题误报 9 次、gap 被拉到 1.05s、整轮耗时翻倍。别再把数字当特征。
check("正文里的 461 数字不算限流",
      fc.classify_text('{"status_code":0,"ch_info":{"view_count":1461234567}}', 200), fc.OK)
check("验证码页判风控", fc.classify_text("<html>请完成安全验证后继续</html>", 200), fc.BLOCKED)
check("太短的 HTML 判结构异常", fc.classify_text("<html></html>", 200), fc.STRUCTURE)
check_true("长 HTML 页面放行（页面兜底靠正则）",
           fc.classify_text("<html>" + "x" * 800 + "</html>", 200) == fc.OK)
check("网络异常分类", fc.classify_text("", None, exc=TimeoutError("t")), fc.NET_ERROR)

# ---------------------------------------------------------------- 2. 自适应限流
print("\n[2] AdaptiveThrottle：被限流翻倍、恢复回落、显式 gap 不污染状态")
th = fc.AdaptiveThrottle(0.05, max_gap=0.4)
check("初始 gap 等于基线", round(th.gap, 3), 0.05)
th.report(fc.RATE_LIMIT, 100)
check("一次限流 gap 翻倍", round(th.gap, 3), 0.1)
th.report(fc.RATE_LIMIT, 100)
th.report(fc.BLOCKED, 100)
check("连续限流到上限封顶", round(th.gap, 3), 0.4)
for _ in range(8):
    th.report(fc.OK, 80)
check_true("连续成功 8 次后开始回落", th.gap < 0.4, "gap=%.3f" % th.gap)
for _ in range(64):
    th.report(fc.OK, 80)
check("长时间正常回到基线", round(th.gap, 3), 0.05)
th.report(fc.RATE_LIMIT, 100)
before = th.gap
th.wait(gap=0.0)
check("显式 gap 的 wait 不改内部自适应值", round(th.gap, 3), round(before, 3))
th_off = fc.AdaptiveThrottle(0.05, enabled=False)
th_off.report(fc.RATE_LIMIT, 100)
check("ADAPTIVE_THROTTLE=0 时 gap 不动", round(th_off.gap, 3), 0.05)

# ---------------------------------------------------------------- 3. 录制与回放
print("\n[3] CAPTURE_DIR / REPLAY_DIR：录下来的响应能离线回放")
PAYLOAD = {"status_code": 0, "ch_info": {"cha_name": "测试主题", "view_count": 123456}}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):                                   # noqa: N802
        body = json.dumps(PAYLOAD, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *a):                          # 别刷屏
        pass


srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
port = srv.server_address[1]
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = "http://127.0.0.1:%d/api/detail?ch_id=1" % port

tmp = tempfile.mkdtemp(prefix="fetch-core-")
try:
    fc.init_capture(capture_dir=tmp, replay_dir="", mode="all")
    fc.reset_metrics()
    text, outcome, status = fc.fetch(url, tries=1, expect_json=True)
    check("在线抓取拿到正文", text, json.dumps(PAYLOAD, ensure_ascii=False))
    check("在线抓取分类为 OK", outcome, fc.OK)
    files = [n for n in os.listdir(tmp) if n.endswith(".json")]
    check("响应已落盘", len(files), 1)

    # 关掉服务端再回放：能读到同内容 = 确实没走网络
    srv.shutdown()
    srv.server_close()
    fc.init_capture(capture_dir="", replay_dir=tmp)
    fc.reset_metrics()
    text2, outcome2, status2 = fc.fetch(url, tries=1, expect_json=True)
    check("回放内容一致", text2, text)
    check("回放分类为 OK", outcome2, fc.OK)
    check("回放状态码一致", status2, status)
    check("回放不发网络请求", fc.metrics_snapshot()["request"], 0)
finally:
    shutil.rmtree(tmp, ignore_errors=True)
    fc.init_capture(capture_dir="", replay_dir="")

# ---------------------------------------------------------------- 4. 传输回退
print("\n[4] 传输层回退：TLS_ENGINE=urllib 仍能抓；指标口径完整")
srv2 = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
port2 = srv2.server_address[1]
threading.Thread(target=srv2.serve_forever, daemon=True).start()
try:
    os.environ["TLS_ENGINE"] = "urllib"
    fc._tls_state["curl"] = None            # 让本次重新按 env 选择
    fc.reset_metrics()
    text3, outcome3, _ = fc.fetch("http://127.0.0.1:%d/x" % port2, tries=2, expect_json=True)
    snap = fc.metrics_snapshot()
    check("强制 urllib 也能拿到正文", json.loads(text3)["status_code"], 0)
    check("强制 urllib 分类为 OK", outcome3, fc.OK)
    check_true("urllib 通路计数", snap["urllib"] >= 1, "urllib=%d curl=%d" % (snap["urllib"], snap["curl"]))
    for k in ("request", "ok", "rate", "avg_ms"):
        check_true("指标含 %s" % k, k in snap)
finally:
    os.environ.pop("TLS_ENGINE", None)
    fc._tls_state["curl"] = None
    srv2.shutdown()
    srv2.server_close()

print()
if FAILED:
    print("FAILED %d 项：" % len(FAILED))
    for f in FAILED:
        print("  -", f)
    sys.exit(1)
print("OK  抓取层自检全部通过")
