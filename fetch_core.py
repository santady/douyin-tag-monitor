#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""抓取层公共件：传输指纹、自适应限流、响应分类、抓取回放。

2026-12-02：参考 Scrapling 的四个设计落地（douyin/xhs共用，只在传输层与
调度层生效，不碰业务语义——整点、防抖、归档一概不动）：

1. **传输指纹**：优先用 curl_cffi 模拟 Chrome 的 TLS/JA3 + HTTP/2 指纹，
   装不上或调用失败就静默回退 urllib。平台开始校验指纹时不用改业务代码。
   实测（2026-12-02）dsp平台详情接口两边都 200、耗时相当，所以这层是保险不是救火。
2. **自适应限流**：固定 gap 换成「正常缓降回基线、被限流立刻翻倍、恢复后
   逐步回落」，上限可配。见 AdaptiveThrottle。
3. **响应分类**：把「空对象 / 限流 / 登录失效 / 风控页 / 结构变更」分成可
   程序判断的 outcome，上层据此退避、降级或报警，而不是一律当网络抖动重试。
4. **抓取回放**：CAPTURE_DIR 落盘原始响应、REPLAY_DIR 本地回放。改解析
   逻辑、修页面兜底正则时不用反复打真接口（也就不会给风控送样本）。

环境变量（都为可选，不设则行为与 2026-12-02 之前一致）：
    TLS_ENGINE        auto（默认，curl 优先）/ urllib（强制回退，排障用）
    TLS_IMPERSONATE   默认 chrome；可填 safari / chrome110 等 curl_cffi 支持值
    ADAPTIVE_THROTTLE 0 关闭自适应（退回固定 gap）
    MAX_GAP           自适应上限秒数，默认 base_gap * 8
    CAPTURE_DIR       把原始响应写到这个目录
    CAPTURE_MODE      all（默认，命中 CAPTURE_DIR 时）/ fail（只记非 OK）
    REPLAY_DIR        从这个目录回放；命中就不发网络请求
    BROWSER_FALLBACK  1 时允许用 scrapling 隐身浏览器抓页面（需自行安装）
"""
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

# ---------------------------------------------------------------- outcome

OK = "ok"                  # 拿到内容（能不能解析由上层判断）
EMPTY = "empty"            # 200 但没数据：空对象 / success=false
RATE_LIMIT = "rate"        # 429 / 461 / 412，或响应里明说「访问频繁」
AUTH = "auth"              # 登录态失效：dsp平台 2483、note平台 -100
BLOCKED = "blocked"        # 验证码 / 滑块 / 风控拦截页
STRUCTURE = "structure"    # 返回了东西，但既不是 JSON 也不是可解析页面
NET_ERROR = "net"          # 超时、连接失败

OUTCOMES = (OK, EMPTY, RATE_LIMIT, AUTH, BLOCKED, STRUCTURE, NET_ERROR)

# 分类用关键词。宁少勿多：这里只做「该不该退避/报警」的判断，
# 真正的解析成败仍由各采集器自己按字段判定，避免误杀正常内容。
_RATE_WORDS = ("访问过于频繁", "请求过于频繁", "操作太频繁", "请稍后再试",
               "too many requests", "rate limit")
_AUTH_WORDS = ("登录已过期", "请重新登录", "未登录", "login required")
_BLOCK_WORDS = ("验证码", "滑块", "captcha", "人机验证", "安全验证",
                "访问异常", "异常流量")

_latency_lock = threading.Lock()
_metrics = {"request": 0, "curl": 0, "urllib": 0, "replay": 0,
            "ok": 0, "empty": 0, "rate": 0, "auth": 0, "blocked": 0,
            "structure": 0, "net": 0, "latency_ms": 0}


def metrics_snapshot():
    """本次进程的抓取指标快照（报表/告警可引用）。"""
    with _latency_lock:
        snap = dict(_metrics)
    n = max(1, snap["request"])
    snap["avg_ms"] = int(snap["latency_ms"] / n)
    return snap


def reset_metrics():
    with _latency_lock:
        for k in _metrics:
            _metrics[k] = 0


def _bump(key, latency_ms=0):
    with _latency_lock:
        _metrics[key] = _metrics.get(key, 0) + 1
        _metrics["latency_ms"] += max(0, int(latency_ms or 0))


class FetchError(RuntimeError):
    """传输层彻底失败（重试后仍拿不到响应）。带 outcome 便于上层分流。"""

    def __init__(self, message, outcome=NET_ERROR, status=None):
        super().__init__(message)
        self.outcome = outcome
        self.status = status


# ---------------------------------------------------------------- 响应分类

def classify_text(text, status=None, exc=None, expect_json=False):
    """把一次响应归类成 outcome。不抛异常、不做业务解析。"""
    if exc is not None:
        code = getattr(exc, "code", None)
        if code in (412, 429, 461, 403):
            return RATE_LIMIT
        return NET_ERROR
    if status in (412, 429, 461):
        return RATE_LIMIT
    if status == 403:
        return RATE_LIMIT
    if status in (401,):
        return AUTH
    body = (text or "").strip()
    if not body:
        return EMPTY
    low = body[:4000].lower()
    for w in _AUTH_WORDS:
        if w in body or w in low:
            return AUTH
    for w in _RATE_WORDS:
        if w in body or w in low:
            return RATE_LIMIT
    for w in _BLOCK_WORDS:
        if w in body or w in low:
            return BLOCKED
    if body[:1] in "{[":
        try:
            obj = json.loads(body)
        except ValueError:
            return STRUCTURE if expect_json else EMPTY
        if isinstance(obj, dict):
            if not obj:
                return EMPTY
            # 先看错误码（-100 / 2483 这类要优先于「没数据」），再看 success
            code = obj.get("status_code")
            if isinstance(code, int) and code != 0:
                if code == 2483:
                    return AUTH
                if code in (429, 461, 412):
                    return RATE_LIMIT
                return EMPTY
            code = obj.get("code")
            if isinstance(code, int) and code != 0:
                if code == -100:
                    return AUTH
                if code in (429, 461, 412, -915):
                    return RATE_LIMIT
                if obj.get("success") is False:
                    return EMPTY
            if obj.get("success") is False and obj.get("status_code") in (None, 0):
                # note平台那套用 success 表达「这条主题没数据」，不是错误
                return EMPTY
        return OK
    # 非 JSON：HTML 页面兜底是有意为之，只要不是空壳就交给上层用正则判断
    if body[:1] == "<":
        return OK if len(body) > 512 else STRUCTURE
    return STRUCTURE


# ---------------------------------------------------------------- 自适应限流

class AdaptiveThrottle:
    """全局串行闸门 + 自适应 gap。

    与原先 `throttle()` 的差别只有 gap 会变：正常时缓慢降回 base，遇到
    限流/超时立刻放大（上限 max_gap），恢复后按成功次数逐步回落。
    所有方法线程安全，和原实现一样用一把锁串行化，保证整体频率不超过 1/gap。
    """

    def __init__(self, base_gap, max_gap=None, enabled=True, window=20):
        self.base = max(0.0, float(base_gap))
        self.max_gap = float(max_gap) if max_gap else max(self.base * 8, self.base + 1.0)
        self.enabled = bool(enabled) and self.base >= 0
        self.window = max(4, int(window))
        self._gap = self.base
        self._last = 0.0
        self._lock = threading.Lock()
        self._streak = 0            # 连续成功次数
        self._samples = []          # 最近 window 次耗时（毫秒）

    @property
    def gap(self):
        return self._gap

    def wait(self, gap=None):
        """排队等闸门。显式传 gap 时用固定间隔，且不改内部自适应值
        （页面兜底这种「故意放慢」的场景用）。"""
        with self._lock:
            g = self._gap if gap is None else max(0.0, float(gap))
            wait = g - (time.time() - self._last)
            if wait > 0:
                time.sleep(wait)
            self._last = time.time()
            if gap is not None:
                self._last = time.time()

    def report(self, outcome, latency_ms=0):
        """请求结束后回报结果，按它调 gap。"""
        if not self.enabled:
            return
        with self._lock:
            if outcome == OK:
                self._streak += 1
                self._samples.append(max(0.0, float(latency_ms or 0)))
                if len(self._samples) > self.window:
                    self._samples.pop(0)
                # 连续成功且耗时没有恶化才降速；一次成功就降会让 gap 抖。
                # 5 连击 ×0.75：被限流翻倍后大约 40 次成功回到基线，既不僵也不跳。
                if self._streak >= 5:
                    self._gap = max(self.base, self._gap * 0.75)
                    self._streak = 0
                return
            if outcome in (RATE_LIMIT, BLOCKED):
                self._streak = 0
                self._gap = min(self.max_gap, max(self._gap * 2, self.base * 2))
                return
            if outcome in (NET_ERROR, EMPTY):
                self._streak = 0
                self._gap = min(self.max_gap, max(self._gap * 1.5, self.base))
                return
            # AUTH / STRUCTURE 不是频率问题，别乱加间隔
            self._streak = 0

    def reset(self):
        with self._lock:
            self._gap = self.base
            self._streak = 0
            self._samples = []
            self._last = 0.0


# ---------------------------------------------------------------- 抓取回放

_capture_lock = threading.Lock()
_capture_conf = {"capture": "", "mode": "all", "replay": ""}


def init_capture(capture_dir=None, replay_dir=None, mode=None):
    """初始化录制/回放。各采集器在 main 里调一次即可；不调也能用。"""
    cap = capture_dir if capture_dir is not None else os.environ.get("CAPTURE_DIR", "")
    rep = replay_dir if replay_dir is not None else os.environ.get("REPLAY_DIR", "")
    md = mode or os.environ.get("CAPTURE_MODE", "all")
    with _capture_lock:
        _capture_conf["capture"] = cap or ""
        _capture_conf["replay"] = rep or ""
        _capture_conf["mode"] = md if md in ("all", "fail") else "all"
    return dict(_capture_conf)


def _key(method, url, data):
    raw = "%s %s" % (method, url)
    if data:
        raw += " " + hashlib.sha1(data).hexdigest()
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def _replay_lookup(method, url, data):
    rep = _capture_conf["replay"]
    if not rep:
        return None
    path = os.path.join(rep, _key(method, url, data) + ".json")
    if not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as f:
            item = json.load(f)
    except (OSError, ValueError):
        return None
    return item if isinstance(item.get("text"), str) else None


def _capture_store(method, url, data, status, text, outcome):
    cap = _capture_conf["capture"]
    if not cap:
        return
    if _capture_conf["mode"] == "fail" and outcome == OK:
        return
    try:
        os.makedirs(cap, exist_ok=True)
        item = {"url": url, "method": method, "status": status,
                "outcome": outcome, "at": int(time.time()), "text": text or ""}
        path = os.path.join(cap, _key(method, url, data) + ".json")
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(item, f, ensure_ascii=False)
        os.replace(tmp, path)
        _bump("replay")     # 计入「有落盘」，报表里能看出录制是否生效
    except OSError:
        pass


# ---------------------------------------------------------------- 传输层

_tls_state = {"curl": None, "warned": False}
_tls_lock = threading.Lock()


def _curl():
    """懒加载 curl_cffi；装不上返回 None（只警告一次）。"""
    with _tls_lock:
        if _tls_state["curl"] is not None:
            return _tls_state["curl"] or None
        if os.environ.get("TLS_ENGINE", "auto").lower() == "urllib":
            _tls_state["curl"] = False
            return None
        try:
            from curl_cffi import requests as creq
            _tls_state["curl"] = creq
            return creq
        except Exception:
            _tls_state["curl"] = False
            if not _tls_state["warned"]:
                print("提示：未安装 curl_cffi，抓取回退 urllib（pip install curl_cffi 可启用指纹模拟）")
                _tls_state["warned"] = True
            return None


def _via_curl(creq, method, url, headers, data, timeout):
    imp = os.environ.get("TLS_IMPERSONATE", "chrome")
    kw = {"headers": headers, "timeout": timeout, "impersonate": imp}
    if method == "POST":
        resp = creq.post(url, data=data, **kw)
    else:
        resp = creq.get(url, **kw)
    return resp.status_code, resp.text


def _via_urllib(method, url, headers, data, timeout):
    req = urllib.request.Request(url, headers=headers, data=data, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return getattr(r, "status", 200), r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")
        except Exception:
            pass
        return e.code, body


def fetch(url, headers=None, data=None, timeout=25, tries=2,
          throttle=None, gap=None, tag="", expect_json=False, method=None):
    """带指纹 / 限流 / 回放的 HTTP 抓取。

    返回 (text, outcome, status)；tries 次都失败则抛 FetchError。
    与旧 `_get` 的差别：多返回分类结果，且每次尝试都会给 throttle 回报耗时。
    """
    method = method or ("POST" if data else "GET")
    if isinstance(data, str):
        data = data.encode("utf-8")

    hit = _replay_lookup(method, url, data)
    if hit is not None:
        _bump("replay")
        outcome = classify_text(hit.get("text"), hit.get("status"), expect_json=expect_json)
        _bump(outcome)
        return hit.get("text") or "", outcome, hit.get("status")

    headers = dict(headers or {})
    last_exc = None
    for i in range(max(1, int(tries))):
        if throttle is not None:
            throttle.wait(gap)
        t0 = time.time()
        status, text, err = None, "", None
        try:
            creq = _curl()
            if creq is not None:
                try:
                    status, text = _via_curl(creq, method, url, headers, data, timeout)
                    _bump("curl")
                except Exception as e:          # 指纹层自身的问题不该断流
                    last_exc = e
                    status, text = _via_urllib(method, url, headers, data, timeout)
                    _bump("urllib")
            else:
                status, text = _via_urllib(method, url, headers, data, timeout)
                _bump("urllib")
        except Exception as e:
            err = e
            last_exc = e
            status, text = getattr(e, "code", None), ""
        latency = (time.time() - t0) * 1000
        outcome = classify_text(text, status, exc=None if status else err,
                                expect_json=expect_json)
        _bump("request", latency)
        _bump(outcome)      # 耗时只记在 request 上，否则 avg_ms 会翻倍
        if throttle is not None:
            throttle.report(outcome, latency)
        if outcome in (OK, EMPTY, AUTH, RATE_LIMIT, BLOCKED, STRUCTURE) and status is not None:
            _capture_store(method, url, data, status, text, outcome)
            _note(tag, outcome, latency)
            return text, outcome, status
        time.sleep(1.5 + i)
    _capture_store(method, url, data, None, "", NET_ERROR)
    _note(tag, NET_ERROR, 0)
    raise FetchError("request failed: %s" % (last_exc or "no response"),
                     outcome=NET_ERROR, status=None)


_notes_lock = threading.Lock()
_notes = {}


def _note(tag, outcome, latency_ms):
    if not tag:
        return
    with _notes_lock:
        row = _notes.setdefault(tag, {k: 0 for k in OUTCOMES})
        row[outcome] = row.get(outcome, 0) + 1


def notes_snapshot():
    """按 tag（douyin / xhs / xhs-discuss）分组的成功/失败计数。"""
    with _notes_lock:
        return {k: dict(v) for k, v in _notes.items()}


# ---------------------------------------------------------------- 可选浏览器兜底

def browser_html(url, timeout=45):
    """用 scrapling 的隐身浏览器抓页面（需 pip install "scrapling[fetchers]"
    并跑 scrapling install）。只作为接口+页面都失败后的最后一级，默认不启用。"""
    if os.environ.get("BROWSER_FALLBACK", "0") != "1":
        raise FetchError("浏览器兜底未启用（BROWSER_FALLBACK=1）", outcome=NET_ERROR)
    try:
        from scrapling.fetchers import StealthyFetcher
    except Exception as e:
        raise FetchError("scrapling 不可用：%s" % type(e).__name__, outcome=NET_ERROR)
    page = StealthyFetcher.fetch(url, headless=True, network_idle=True,
                                 timeout=timeout * 1000, disable_resources=False)
    html = getattr(page, "html_content", None) or str(page)
    if not html:
        raise FetchError("浏览器兜底返回空页面", outcome=EMPTY)
    _bump("ok")
    return html
