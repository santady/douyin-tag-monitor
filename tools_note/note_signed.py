#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""带签名的请求客户端 —— note平台 `api/sns/web/*` 那套接口的通行证。

免登录的只有 `web_api/sns/v3/page/topic`（按 page_id 取单个主题）。
「按名字搜主题」必须走签名接口，而签名里有一步是浏览器指纹
（页面里 `window.mnsv2` + `buildEncSskSign`），本地复刻不了 ——
所以这里借 `xhshow`（纯 Python 实现，含 mns0301 算法）：

    python -m pip install xhshow

没有这个包也能跑，只是只能走免登录的那几条路（`resolve_names.py` 会自动降级）。

用法：
    from note_signed import Signed
    c = Signed(open(os.path.expanduser("~/.xhs_cookie")).read())
    print(c.get("https://www.xiaohongshu.com/web_api/sns/v1/topic/search",
                {"keyword": "白鹿"}))
"""

import json
import ssl
import urllib.error
import urllib.parse
import urllib.request

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/156.0.0.0 Safari/537.36")

# 浏览器实际会带、缺了容易被风控标记的头
BROWSER_HEADERS = {
    "sec-ch-ua": '"Chromium";v="156", "Not:A-Brand";v="24", "Google Chrome";v="156"',
    "sec-ch-ua-mobile": "?0",
    "sec-ch-ua-platform": '"Windows"',
    "Accept-Language": "zh-CN,zh;q=0.9",
    "sec-fetch-site": "same-site",
    "sec-fetch-mode": "cors",
    "sec-fetch-dest": "empty",
}


def parse_cookie(blob):
    """`a=b; c=d` / `Cookie: a=b` / copy-as-cURL 都能吃，返回 (dict, 原始串)。"""
    s = (blob or "").strip()
    if not s:
        return {}, ""
    import re
    for pat in (r"-H\s+'[Cc]ookie:\s*([^']+)'", r'-H\s+"[Cc]ookie:\s*([^"]+)"',
                r"--header\s+'[Cc]ookie:\s*([^']+)'", r"(?:^|\s)-b\s+'([^']+)'"):
        m = re.search(pat, s, re.I)
        if m:
            s = m.group(1)
            break
    else:
        m = re.search(r"^\s*cookie:\s*(.+)$", s, re.I | re.M)
        if m:
            s = m.group(1)
    s = re.sub(r"\\\s*\n", "", s)
    s = re.sub(r"\s+", " ", s.replace("\r", " ").replace("\n", " ")).strip().strip("'\"")
    d = {}
    for seg in s.split(";"):
        seg = seg.strip()
        if "=" in seg and " " not in seg.split("=", 1)[0]:
            k, v = seg.split("=", 1)
            d[k] = v
    return d, "; ".join("%s=%s" % (k, v) for k, v in d.items())


def available():
    try:
        import xhshow  # noqa: F401
        return True
    except Exception:
        return False


class Signed(object):
    """一个带签名的会话。第一次用到 xhshow 时才 import。"""

    def __init__(self, cookie, appid=None):
        self.cookies, self.cookie_hdr = parse_cookie(cookie)
        if not self.cookies:
            raise ValueError("cookie 是空的")
        # 跟 cookie 里的 xsecappid 对齐，省得签名头自称的身份和会话对不上
        self.appid = appid or self.cookies.get("xsecappid") or "xhs-pc-web"
        try:
            from xhshow import Xhshow
        except ImportError:
            raise SystemExit("缺 xhshow，先装：python -m pip install xhshow")
        self._cl = Xhshow()
        self._ctx = ssl.create_default_context()
        self._ctx.check_hostname = False
        self._ctx.verify_mode = ssl.CERT_NONE

    # -------------------------------------------------- 底层

    def _send(self, url, method, params=None, payload=None, referer=None, origin=None):
        if method == "GET":
            hdrs = self._cl.sign_headers_get(uri=url, cookies=self.cookies,
                                             params=params or {}, xsec_appid=self.appid)
            full = url + ("?" + urllib.parse.urlencode(params) if params else "")
            data = None
        else:
            body = json.dumps(payload or {}, separators=(",", ":"), ensure_ascii=False)
            hdrs = self._cl.sign_headers_post(uri=url, cookies=self.cookies,
                                              payload=payload or {}, xsec_appid=self.appid)
            full, data = url, body.encode("utf-8")
        hdrs = dict(hdrs)
        hdrs.update({
            "User-Agent": UA, "Cookie": self.cookie_hdr,
            "Referer": referer or "https://www.xiaohongshu.com/",
            "Accept": "application/json, text/plain, */*",
            "Origin": origin or "https://www.xiaohongshu.com",
        })
        hdrs.update(BROWSER_HEADERS)
        if method != "GET":
            hdrs["Content-Type"] = "application/json;charset=UTF-8"
        req = urllib.request.Request(full, data=data, method=method, headers=hdrs)
        try:
            with urllib.request.urlopen(req, timeout=20, context=self._ctx) as r:
                return r.status, r.read().decode("utf-8", "ignore")
        except urllib.error.HTTPError as e:
            return e.code, e.read().decode("utf-8", "ignore")
        except Exception as e:
            return 0, "ERR %s" % e

    def get(self, url, params=None, referer=None, origin=None):
        return self._send(url, "GET", params=params, referer=referer, origin=origin)

    def post(self, url, payload=None, referer=None, origin=None):
        return self._send(url, "POST", payload=payload, referer=referer, origin=origin)

    # -------------------------------------------------- 语义

    def json_get(self, url, params=None):
        st, body = self.get(url, params)
        try:
            return st, json.loads(body)
        except Exception:
            return st, {"_raw": body[:200]}

    def json_post(self, url, payload=None, referer=None, origin=None):
        st, body = self.post(url, payload, referer=referer, origin=origin)
        try:
            return st, json.loads(body)
        except Exception:
            return st, {"_raw": body[:200]}

    def probe(self):
        """摸清这份会话到什么程度，返回一句人话。

        401/461 + 300031 → 会话被判定异常（多半是值不完整或被截断）
        -101             → 没登录（匿名）
        -104             → 登录了但账号没这个接口的权限
        """
        st, data = self.json_get(
            "https://edith.xiaohongshu.com/api/sns/web/v1/user/selfinfo")
        if not isinstance(data, dict) or data.get("code") is None:
            st, data = self.json_get(
                "https://edith.xiaohongshu.com/api/sns/web/v1/user/me")
        code = data.get("code") if isinstance(data, dict) else None
        msg = data.get("msg") if isinstance(data, dict) else ""
        if code == 0:
            return "会话正常：%s" % (data.get("data") or {})
        if code == -101:
            return "没带上登录态（-101），cookie 里没有有效的 web_session"
        if code == -104:
            return "登录了但账号没权限（-104）：%s" % msg
        if st == 461 or code == 300031:
            return ("会话被判异常（461/300031）：%s —— 多半 web_session 不完整或被截断"
                    % msg)
        return "状态 %s：%s" % (st, msg or data)
