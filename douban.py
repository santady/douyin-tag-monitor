#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把最新一期榜单发到指定豆瓣小组。**手动触发**（自动那条走 douban_daily.py）。

2026-11-02 定的是「不排自动任务」；2026-11-09 用户要求每天自动发两个帖子，
自动那条单独写在 `douban_daily.py`（Gitee Go 流水线里跑，判重看小组页面）。
本文件继续做**手动**那部分：控制台点「发豆瓣」、临时换图换标题、改已发的帖。
放在一起是因为底层接口（发帖/上传/登录态）只有这一份，别复制第二份。

帖子内容 = 女明星 + 男明星两张合成图（combined_*.png，由 combine_charts.py 生成：
每张图里同一主题一行，dsp平台、note平台各两列。2026-11-05 起替代原先只有dsp平台数据的
chart_*.png 分类图，仍是女明星在前）。

先本地预览（不联网、不需要 Cookie）：
    python douban.py --dry-run

只验 Cookie 和小组（不发帖）：
    python douban.py --probe

把**今天已经发出去**的帖子里的图顺序改成和 CHARTS 一致（编辑，不删不重发）：
    python douban.py --fix-order

编辑**今天已经发出去**的帖子：改标题 + 把图换成 CHARTS 的合成图（原位编辑，不删不重发）：
    python douban.py --edit --title "11.5部分明星douyin/xhs主题24小时增量"
    （--title 不给就用默认标题模板）

真发（需要登录 Cookie 和小组 ID）：
    DOUBAN_COOKIE='...' DOUBAN_GROUP=123456 python douban.py

本次只发某个组（覆盖文件名 / 环境变量里的小组列表）：
    python douban.py --group 751504

临时换图 / 换标题发一次（不影响默认 CHARTS 和标题模板）：
    python douban.py --force --charts "combined_后会友期.png" --title "自定义标题"
    （--force 绕过「今天已发」检查；--charts 逗号分隔多张，标签取自文件名）

发帖前会校验时效，不合格直接不发（退出码 5）：
    - 数据本身超过 4 小时没更新（多半是忘了 git pull）
    - 图比最新数据还旧（真发时会先用 combine_charts 重出，重出后仍旧才拦）
    DOUBAN_MAX_AGE_H=8 python douban.py      # 放宽到 8 小时
    python douban.py --allow-stale           # 确知要发旧图，跳过校验

环境变量 / 本地文件（两个都支持，环境变量优先）：
    DOUBAN_COOKIE   douban_cookie.txt   豆瓣登录后的完整 Cookie（必须）
    DOUBAN_GROUP    douban_group.txt    小组链接或纯数字 ID（必须）
                                        如 https://www.douban.com/group/123456/
                                        **多个小组用逗号/空格/换行分隔**，按书写顺序依次发
    DOUBAN_TITLE    可选标题模板，支持 {date}（11月2日）与 {md}（11.2），
                    默认「{md}部分明星douyin/xhs主题24小时增量」
    DOUBAN_GREETING 可选正文首段
    DOUBAN_FORCE=1  忽略「今天已经发过」的检查，强制再发一条

多个小组时，每个小组都要各自重新取 ck 和 upload_auth_token、各自上传一次图
（图床接口是按 ck 归属的，不能跨组复用），组之间默认隔 20 秒，
免得连续两个帖被判成机器发帖。某个组失败不影响后面的组。

两个 txt 都已被 .gitignore 的 *_cookie*.txt / douban_group.txt 规则忽略，
本地跑不会误提交；云端走 Secrets，没有这两个文件。

豆瓣没有公开 API，这里走的是网页版现在真正用的那几个接口（2026-11 实测）：
    GET  https://www.douban.com/group/<gid>/new_topic
         取 ck、验证码（如有）、以及 __INIT_STATE__ 里的 upload_auth_token
    POST https://upload.douban.com/j/group/topic/add_photo   传图（multipart）
         字段：ck、upload_auth_token、image_file；返回 {"photo": {"id","url"}}
    POST https://m.douban.com/rexxar/api/v2/topic/post       发帖（JSON）
         必须带 X-CSRF-TOKEN: <ck>，否则一律 403 need_login
         content 是 Draft.js 的 JSON 字符串；image_ids 是「序号_id」逗号串
         （不是数组，传数组会被判 invalid_parameter）
    POST https://m.douban.com/rexxar/api/v2/group/topic/<tid>/post   改帖（JSON）
         改已有帖子走这条：字段同发帖，但**带 id、不带 group_id**
         （照 topic-editor 前端的拼法，2026-11 实测）
验证码：豆瓣在连续发帖或 IP 请求过多时会弹出。2026-11-10 起加了**本地打码**
（`captcha_ocr.py` → ddddocr，懒加载：第一次真要打码时才装依赖），识别成功就带着
答案提交；认不出来或打码被 `CAPTCHA_OCR=0` 关掉时，照旧明确报错并退出 ——
验证码本身就是风控信号，**别靠打码硬刷**，失败一两次就该人工在浏览器发一次。
"""
import base64
import gzip
import html as _html
import json
import mimetypes
import os
import random
import re
import string
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")
CST = timezone(timedelta(hours=8))
BASE = "https://www.douban.com"
UPLOAD = "https://upload.douban.com/j/group/topic/add_photo"   # 图床（2026-11 实测）
API = "https://m.douban.com/rexxar/api/v2"                     # 新版编辑器用的 JSON 接口
# 顺序即帖内图片顺序（2026-11-05 用户定：改用合成图，仍是女明星在前）
CHARTS = [("女明星", "combined_女明星.png"), ("男明星", "combined_男明星.png")]
STATE = "douban_last.json"       # 记最后一次发帖的日期，防重复发
POSTS = "douban_posts.json"      # 追加式发帖历史：按「标题+图片」签名判断是否已发过
GROUP_GAP = int(os.environ.get("DOUBAN_GAP", "20"))   # 两个小组之间隔几秒
# 编辑页把帖子状态塞在单独一行上：__INIT_STATE__.topic = {...}
_TOPIC_STATE = re.compile(r"^[ \t]*__INIT_STATE__\.topic\s*=\s*(\{.*\})\s*$", re.M)


# ---------------------------------------------------------------- 内容

def cst_now():
    return datetime.now(CST)


def date_cn(dt=None):
    dt = dt or cst_now()
    return "%d月%d日" % (dt.month, dt.day)


def parse_group(raw):
    """小组链接或纯数字 → 小组 ID"""
    s = str(raw or "").strip()
    m = re.search(r"/group/(\d+)", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"\d+", s):
        return s
    return ""


def parse_groups(raw):
    """一段文本 → 有序去重的小组 ID 列表

    支持逗号/中文逗号/分号/空白/换行分隔，每一项可以是完整链接或纯数字。
    保持书写顺序：先写的先发。
    """
    out = []
    for piece in re.split(r"[,，;；\s]+", str(raw or "").strip()):
        gid = parse_group(piece)
        if gid and gid not in out:
            out.append(gid)
    return out


def charts_override():
    """--charts "a.png,b.png"（或环境变量 DOUBAN_CHARTS）：临时换这次发帖的图

    文件名给仓库根目录相对路径即可；标签从文件名推（去掉 combined_/chart_ 前缀
    和扩展名）。不给就用默认 CHARTS。
    """
    raw = ""
    if "--charts" in sys.argv:
        i = sys.argv.index("--charts")
        if i + 1 < len(sys.argv):
            raw = sys.argv[i + 1].strip()
    raw = raw or os.environ.get("DOUBAN_CHARTS", "").strip()
    if not raw:
        return None
    out = []
    for name in [s.strip() for s in raw.replace("，", ",").split(",") if s.strip()]:
        base = os.path.basename(name)
        label = re.sub(r"\.(png|jpg|jpeg)$", "", base, flags=re.I)
        label = re.sub(r"^(combined_|chart_)", "", label)
        out.append((label or base, base))
    return out or None


def chart_files():
    """[(标题, 绝对路径)]，只取存在的图"""
    out = []
    for label, name in (charts_override() or CHARTS):
        p = os.path.join(HERE, name)
        if os.path.isfile(p):
            out.append((label, p))
    return out


# 数据超过这么久就不让发。云端每 2 小时一轮，正常发帖时本地数据不会是几小时前的；
# 4 小时能容忍「错过两轮」，再多基本就是没拉取。
MAX_AGE_H = 4.0


def data_freshness():
    """本机这份数据有多旧：((最新快照时刻, 距今小时数))，查不到就 (None, None)

    看 history.json.gz 里的**快照时刻**，不看图的 mtime —— `git pull` 会把 mtime
    刷成「拉下来的那一刻」，文件内容却可能是三天前的。快照时刻才是数据本身的年龄。
    """
    path = os.path.join(HERE, "history.json.gz")
    if not os.path.isfile(path):
        return None, None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            hist = json.load(f)
    except (OSError, ValueError):
        return None, None
    latest = 0
    for points in hist.values():
        if not isinstance(points, list):
            continue
        for p in points:
            if isinstance(p, (list, tuple)) and p and isinstance(p[0], (int, float)):
                if p[0] > latest:
                    latest = p[0]
    if not latest:
        return None, None
    return latest, (time.time() - latest) / 3600.0


def check_fresh(charts=None, max_age_h=None):
    """发帖前拦一道，只读本地文件、不联网。通过返回 None，否则返回 (问题, 怎么办)

    两条都要过：
      1. 数据本身不能太旧 —— 常见是忘了 git pull，发出去是昨天的图
      2. 图不能比数据还旧 —— 跑过 monitor.py 却没带 --charts 就会这样
    """
    if os.environ.get("DOUBAN_ALLOW_STALE") == "1":
        return None
    if max_age_h is None:
        try:
            max_age_h = float(os.environ.get("DOUBAN_MAX_AGE_H", MAX_AGE_H))
        except ValueError:
            max_age_h = MAX_AGE_H
    limit = max_age_h
    ts, age_h = data_freshness()
    if ts is None:
        return None                     # 没有 history 就不拦（老仓库也能照常发）
    when = datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M")
    if age_h > limit:
        cap = ("%.0f 小时" % limit) if limit >= 1 else ("%.0f 分钟" % (limit * 60))
        return ("本地数据停在 %s，已经 %.1f 小时没更新（上限 %s）。" % (when, age_h, cap),
                "先 git pull 把云端那几轮拉下来，再核对一下图。")
    old = [label for label, p in (charts or chart_files())
           if os.path.getmtime(p) + 600 < ts]
    if old:
        return ("%s 的图比最新数据还旧：数据已到 %s，图却更早生成。" % ("、".join(old), when),
                "重出一遍：python combine_charts.py（真发时会自动重出，手工只在重出失败时需要）")
    return None


def ensure_charts_fresh(charts):
    """图比数据旧就当场重出（本地几秒钟），返回刷新后的 [(标签, 路径)]。

    合成图在云端只在每天 0 点（北京时间）那轮重画（见 monitor.py 的 CHARTS 开关），
    白天发帖几乎必然撞上「图比数据旧」。让发帖脚本自己按需重出，比让用户看懂报错
    再手工跑命令可靠，也不必为了发帖把云端改成每轮出图（那样 git 每天多几十 MB 图片）。

    **例外**：用户明确说「就要发这批图」时绝不重出 —— `--allow-stale` 或显式
    `--charts` 指定的是一批特意挑好的图。重出会按当前时刻重画并覆盖它们，
    反而发出不是用户想要的那一版。只给 --charts 不给 --allow-stale 时，
    后面的 check_fresh 仍会照常拦旧图。
    """
    if os.environ.get("DOUBAN_ALLOW_STALE") == "1" or "--charts" in sys.argv:
        print("按指定图发帖，跳过自动重出（--allow-stale / --charts）")
        return charts
    ts, _ = data_freshness()
    if ts is None:
        return charts
    stale = [label for label, p in charts if os.path.getmtime(p) + 600 < ts]
    if charts and not stale:
        return charts
    print("合成图%s，先重出一遍…" % ("比最新数据旧（%s）" % "、".join(stale) if stale
                                else "还不存在"))
    try:
        import combine_charts
        combine_charts.build()
    except Exception as e:
        print("!! 重出失败：%s: %s" % (type(e).__name__, e))
    return chart_files()


def body_lines(greeting=""):
    """正文行。默认为空——用户要求只发两张图，不写描述文字。

    要临时加一句说明，设 DOUBAN_GREETING 即可（会作为唯一一段正文）。
    """
    return [greeting] if greeting else []


def _bkey():
    return "".join(random.choice(string.ascii_lowercase + string.digits) for _ in range(5))


def build_content(lines, images):
    """拼 Draft.js 的 content：文字用 unstyled，图片用 atomic + entityMap

    images 是 [{"id": 图床 id, "src": 图片地址}]。两个坑都已踩过：
    - 实体类型必须是大写 "IMAGE"，写 "image" 会被判「image is not a legal type」
    - IMAGE 实体的 data 里必须带 id，缺了报「id is required in IMAGE entity」
    """
    blocks, entity_map = [], {}
    for line in lines:
        blocks.append({"key": _bkey(), "text": line, "type": "unstyled", "depth": 0,
                       "inlineStyleRanges": [], "entityRanges": [], "data": {}})
        blocks.append({"key": _bkey(), "text": "", "type": "unstyled", "depth": 0,
                       "inlineStyleRanges": [], "entityRanges": [], "data": {}})
    for i, img in enumerate(images):
        ek = str(len(entity_map))
        entity_map[ek] = {"type": "IMAGE", "mutability": "IMMUTABLE",
                          "data": {"id": img["id"], "src": img["src"],
                                   "position": i, "display": "atomic"}}
        blocks.append({"key": _bkey(), "text": " ", "type": "atomic", "depth": 0,
                       "inlineStyleRanges": [],
                       "entityRanges": [{"offset": 0, "length": 1, "key": int(ek)}],
                       "data": {}})
        blocks.append({"key": _bkey(), "text": "", "type": "unstyled", "depth": 0,
                       "inlineStyleRanges": [], "entityRanges": [], "data": {}})
    return {"blocks": blocks, "entityMap": entity_map}


# ---------------------------------------------------------------- HTTP

def _read_text(*names):
    """按顺序找这些文件（仓库根目录、上一级各找一次），返回第一份非空内容"""
    for name in names:
        for base in (HERE, os.path.join(HERE, os.pardir)):
            try:
                with open(os.path.join(base, name), encoding="utf-8") as f:
                    val = f.read().strip()
            except OSError:
                continue
            if val:
                return val
    return ""


def _cookie():
    """环境变量优先；本地跑回退读 douban_cookie.txt（已被 .gitignore 忽略）"""
    return os.environ.get("DOUBAN_COOKIE", "").strip() or _read_text("douban_cookie.txt")


def group_raw():
    """小组链接或 ID，同上：环境变量优先，本地回退 douban_group.txt"""
    return os.environ.get("DOUBAN_GROUP", "").strip() or _read_text("douban_group.txt")


def _ck_from_cookie(cookie):
    m = re.search(r"(?:^|;\s*)ck=([^;]+)", cookie or "")
    return m.group(1).strip() if m else ""


def _ck_of(html, cookie):
    """页面里的 ck 隐藏域优先，退而用 Cookie 里的同名值

    发帖页和编辑页都带 <input name="ck">，它是**这次会话**的 ck；
    Cookie 里那份可能已经过期，所以能拿到页面上的就用页面上的。
    """
    m = re.search(r'name="ck"\s+value="([^"]+)"', html)
    ck = m.group(1) if m else _ck_from_cookie(cookie)
    if not ck:
        raise RuntimeError("拿不到 ck：Cookie 里没有 ck，页面上也没有隐藏域")
    return ck


class Blocked(RuntimeError):
    """/misc/sorry 拦截页：豆瓣认为这次访问有问题（bid 被风控标脏，或 IP 请求太密）"""


def strip_bid(cookie):
    """去掉 Cookie 里的 bid

    bid 是豆瓣发给浏览器的身份号。同一份 Cookie 先后从 GitHub 的美国机房和
    家里 IP 用过，豆瓣就把这个 bid 标成可疑：**带它的请求一律 302 到
    /misc/sorry，而同一个 dbcl2 去掉 bid 就一切正常**（2026-11-02 实测，
    去掉后首页 200、出现「退出」、发帖页也 200）。
    所以 bid 是可弃的 —— 丢了豆瓣会重新发一个（响应头 Set-Cookie: bid=...）。
    """
    s = re.sub(r"(?:^|;\s*)bid=[^;]*", "", cookie or "")
    return s.lstrip("; ").strip()


def _fetch(url, data, headers, timeout):
    return urllib.request.urlopen(
        urllib.request.Request(url, data=data, headers=headers), timeout=timeout)


def _req(url, data=None, headers=None, timeout=30):
    h = {"User-Agent": UA, "Referer": BASE + "/", "Accept-Language": "zh-CN,zh;q=0.9"}
    h.update(headers or {})
    r = _fetch(url, data, h, timeout)
    if "/misc/sorry" not in (r.geturl() or ""):
        return r
    # 被拦了。urllib 会自动跟随 302，所以手里拿到的是 **200 的拦截页** ——
    # 光看状态码永远发现不了，只能看落地的 URL。先去 bid 重试一次：
    # 十有八九是 bid 脏了，同一个 dbcl2 换个 bid 就通。
    r.close()
    cookie = h.get("Cookie") or ""
    if "bid=" in cookie:
        h["Cookie"] = strip_bid(cookie)
        r = _fetch(url, data, h, timeout)
        if "/misc/sorry" not in (r.geturl() or ""):
            return r
        r.close()
    raise Blocked("豆瓣返回了拦截页 /misc/sorry（bid 被风控，去掉也不通；"
                  "或是这台机器请求太密，等几小时再试）")


def _multipart(fields, files):
    """极简 multipart/form-data 编码：fields=dict[str,str]，files=dict[name,(filename,bytes,ctype)]"""
    boundary = "----DoubanForm" + uuid.uuid4().hex
    buf = bytearray()
    for k, v in fields.items():
        buf += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                % (boundary, k, v)).encode("utf-8")
    for k, (fn, content, ctype) in files.items():
        buf += ("--%s\r\nContent-Disposition: form-data; name=\"%s\"; filename=\"%s\"\r\n"
                "Content-Type: %s\r\n\r\n" % (boundary, k, fn, ctype)).encode("utf-8")
        buf += content + b"\r\n"
    buf += ("--%s--\r\n" % boundary).encode("utf-8")
    return bytes(buf), "multipart/form-data; boundary=%s" % boundary


def _strip_tags(s):
    return re.sub(r"\s*<[^>]+>\s*", "", s or "").strip()


def cookie_user(cookie):
    """从 Cookie 里的 talionusr 直接解出 (uid, 昵称)，不用请求网页

    talionusr 是 base64 的 {"id": "297849839", "name": "Observatrice."}，
    是登录态自带的身份凭据，比从 HTML 里正则挖昵称可靠得多
    —— 首页那个正则第一版匹配到了导航里的「个人主页」，白折腾一轮。
    解不出来就返回 ("", "")。
    """
    m = re.search(r'talionusr="?([A-Za-z0-9+/=]+)"?', cookie or "")
    if not m:
        return "", ""
    raw = m.group(1)
    try:
        # base64 的长度常常被截断成非 4 的倍数，补 '=' 才能解
        obj = json.loads(base64.b64decode(raw + "=" * (-len(raw) % 4)).decode("utf-8"))
    except Exception:
        return "", ""
    if not isinstance(obj, dict):
        return "", ""
    return str(obj.get("id") or ""), str(obj.get("name") or "")


def whoami(cookie):
    """判断这份 Cookie 到底还活着没，顺带说出是谁

    403 有两种完全不同的原因：Cookie 过期（未登录）和小组不让发。
    只看发帖页的 403 分不清，所以先看首页有没有「退出」。
    昵称从 talionusr 解，不靠 HTML 正则（第一版就匹配到了「个人主页」）。
    返回 (是否登录, 昵称或 uid)；网络异常时返回 (None, 原因)。
    """
    try:
        with _req(BASE + "/", headers={"Cookie": cookie}) as r:
            html = r.read().decode("utf-8", "replace")
    except Blocked as e:
        # 被风控拦住了，跟「未登录」是两码事：这时候既不能判定 Cookie 已死，
        # 也不能继续发帖，只能如实说查不到
        return None, str(e)
    except Exception as e:
        return None, "%s: %s" % (type(e).__name__, e)
    if "退出" not in html and "nav-user-account" not in html:
        return False, ""
    uid, name = cookie_user(cookie)
    return True, name or uid


CAPTCHA_ID_RE = re.compile(r'name="captcha-id"\s+value="([^"]+)"')
CAPTCHA_IMG_RE = re.compile(r'id="captcha_image"[^>]*src="([^"]+)"')


def captcha_from_page(html):
    """从页面 HTML 里取验证码信息 -> {"id":..., "img":...}（没有就是空串）

    豆瓣要验证码时，表单里会有 `name="captcha-id"` 的隐藏域和一张
    `/misc/captcha?id=...&size=s` 的图；两者**必须配对使用**：同一个 id 只能用一次，
    答错或重试都要重新拿图（2026-11-08 深夜回帖被风控时确认过）。
    发帖页、帖子页（回帖框）用的是同一套标记，所以两个地方都能复用这个解析。
    """
    cid = CAPTCHA_ID_RE.search(html or "")
    cimg = CAPTCHA_IMG_RE.search(html or "")
    return {"id": cid.group(1) if cid else "",
            "img": (cimg.group(1).replace("&amp;", "&") if cimg else "")}


CAPTCHA_LOG = os.path.join(
    HERE, os.environ.get("DOUBAN_CAPTCHA_LOG") or "douban_captcha_log.jsonl")


def log_captcha(ctx, event, detail=""):
    """验证码事件持久记录（2026-11-15 用户定：**成功和失败都要记**）。

    为什么三种载体都记：
    - JSONL（douban_captcha_log.jsonl）：本机跑和流水线 checkout 里各一份，
      一行一个事件，程序好查；流水线的 checkout 是一次性的，所以——
    - stdout：整行原样打出来，进 Gitee 流水线日志（后台可翻）；
    - 企业微信（配了 WECOM_WEBHOOK 就推）：验证码是低频事件（2026-11-08 之后
      没再遇到），成功失败各一条不会刷屏，却是唯一能跨环境长期留存、
      手机上直接翻的记录。
    这层自己永远不抛：记录坏了不能把发帖/回帖带崩。路径可用
    DOUBAN_CAPTCHA_LOG 环境变量改（测试用）。
    """
    rec = {"at": datetime.now(CST).strftime("%Y-%m-%d %H:%M:%S"),
           "ctx": ctx or "未标注", "event": event, "detail": (detail or "")[:200]}
    line = json.dumps(rec, ensure_ascii=False)
    try:
        with open(CAPTCHA_LOG, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except OSError:
        pass
    print("   [验证码记录] " + line)
    hook = os.environ.get("WECOM_WEBHOOK", "").strip()
    if not hook:
        return
    try:
        body = json.dumps({"msgtype": "text", "text": {"content":
                           "【豆瓣验证码】%s：%s%s" % (rec["ctx"], event,
                           ("｜" + rec["detail"]) if rec["detail"] else "")}}).encode()
        req = urllib.request.Request(
            hook, data=body, headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=10)
    except Exception:                            # noqa: BLE001
        pass                                     # 告警失败不影响主流程


def solve_captcha(cap, cookie, ctx=""):
    """把验证码图取回来交给 ddddocr 认 -> (答案或 "", 说明)

    任何一步失败都返回空答案（不抛异常）：调用方拿到空答案就走「停手 + 告警」，
    和没有打码能力时一模一样。别让打码这层把主流程带崩。
    每次真实识别（成功/失败）都会经 log_captcha 落一条记录（2026-11-15 用户定）。
    """
    if not cap.get("id"):
        log_captcha(ctx, "页面缺少 captcha-id")
        return "", "页面里没有 captcha-id"
    if not cap.get("img"):
        log_captcha(ctx, "页面缺少验证码图片地址")
        return "", "页面里没有验证码图片地址"
    try:
        import captcha_ocr
    except Exception as e:                       # noqa: BLE001
        log_captcha(ctx, "打码模块不可用", "%s: %s" % (type(e).__name__, e))
        return "", "打码模块不可用：%s: %s" % (type(e).__name__, e)
    # 开关放这里统一检查：手动发帖 / 手动回帖 / 周报帖回帖原先都绕过 CAPTCHA_OCR=0
    if not captcha_ocr.enabled():
        log_captcha(ctx, "打码已关", "CAPTCHA_OCR=0，豆瓣要求验证码")
        return "", "打码已关（CAPTCHA_OCR=0）"
    try:
        with _req(cap["img"], headers={"Cookie": cookie}) as r:
            data = r.read()
    except Exception as e:                       # noqa: BLE001
        log_captcha(ctx, "取图失败", "%s: %s" % (type(e).__name__, str(e)[:70]))
        return "", "取验证码图失败：%s: %s" % (type(e).__name__, str(e)[:70])
    text, why = captcha_ocr.solve(data)
    if text:
        log_captcha(ctx, "识别成功", why)
    else:
        # 模型结果不像 4 位字母数字 / 引擎出错，都按失败记
        log_captcha(ctx, "识别失败", why)
    return (text or ""), "图 %d 字节，%s" % (len(data), why)


def new_topic_page(gid, cookie):
    """打开发帖页，拿 ck、小组名与验证码信息"""
    try:
        with _req(BASE + "/group/%s/new_topic" % gid,
                  headers={"Cookie": cookie}) as r:
            html = r.read().decode("utf-8", "replace")
            final = r.geturl()
    except urllib.error.HTTPError as e:
        # 未登录时发帖页直接 403（已实测）；也见过 302 到登录页
        if e.code in (301, 302, 303, 403):
            # 把响应体带出来：403 可能是「没登录」，也可能是「IP/账号被限流」，
            # 看返回的是登录页还是提示语才能分清，光凭状态码永远猜不出来
            try:
                snippet = _strip_tags(e.read().decode("utf-8", "replace"))[:200]
            except Exception:
                snippet = ""
            raise RuntimeError("发帖页返回 HTTP %d（%s）：%s"
                               % (e.code, "Cookie 失效/未登录，或这组不让发",
                                  snippet or "(空响应)"))
        raise
    if "accounts.douban.com" in final:
        raise RuntimeError("Cookie 已失效：发帖页被重定向到登录页，请重新获取 DOUBAN_COOKIE")
    ck = _ck_of(html, cookie)
    cap = captcha_from_page(html)
    name = ""
    for pat in (r"<title>(.*?)</title>", r"<h1[^>]*>(.*?)</h1>"):
        mm = re.search(pat, html, re.S)
        if mm:
            name = _strip_tags(mm.group(1))
            if name:
                break
    # 新版编辑器上传图要带这个 token，藏在页面的 __INIT_STATE__ 里
    tk = (re.search(r"upload_auth_token:\s*'([^']+)'", html)
          or re.search(r'"upload_auth_token"\s*:\s*"([^"]+)"', html))
    return {"ck": ck,
            "captcha_id": cap["id"],
            "captcha_img": cap["img"],
            "name": name,
            "token": tk.group(1) if tk else "",
            "html": len(html)}


def topic_page(tid, cookie):
    """打开「编辑帖子」页，取 ck、上传 token 与帖子原有内容

    编辑页和发帖页是同一个前端（topic-editor），状态都塞在
    页面里那行 `__INIT_STATE__.topic = {...}` 上：标题、正文（Draft.js 的
    JSON 字符串）、主题标签、以及 is_personal_topic 等开关。

    改顺序时一定要**用读出来的正文改**，不要自己重拼一份 —— 重拼会把手动
    在网页上补过的内容（标签、说明文字）一起冲掉。
    """
    url = BASE + "/group/topic/%s/edit" % tid
    try:
        with _req(url, headers={"Cookie": cookie}) as r:
            html = r.read().decode("utf-8", "replace")
            final = r.geturl()
    except urllib.error.HTTPError as e:
        raise _http_error(e, "打开帖子 %s 的编辑页" % tid)
    if "accounts.douban.com" in final:
        raise RuntimeError("Cookie 已失效：编辑页被重定向到登录页，请重新获取 DOUBAN_COOKIE")
    m = _TOPIC_STATE.search(html)
    if not m:
        raise RuntimeError("编辑页里没有 __INIT_STATE__.topic：这条帖子可能不是你发的，"
                           "或者已经删了")
    try:
        topic = json.loads(m.group(1))
    except ValueError as e:
        raise RuntimeError("帖子 %s 的状态解不开：%s" % (tid, e))
    tk = (re.search(r"upload_auth_token:\s*'([^']+)'", html)
          or re.search(r'"upload_auth_token"\s*:\s*"([^"]+)"', html))
    return {"ck": _ck_of(html, cookie),
            "token": tk.group(1) if tk else "",
            "topic": topic,
            "html": len(html)}


def _http_error(e, what):
    """把 HTTPError 变成带状态码和响应体的 RuntimeError，方便定位是哪一步"""
    try:
        body = e.read().decode("utf-8", "replace")
    except Exception:
        body = ""
    return RuntimeError("%s 返回 HTTP %s：%s" % (what, e.code, body[:400] or "(空响应)"))


def upload_image(gid, ck, cookie, path, token=""):
    """上传一张图到豆瓣图床，返回 (photo_id, url)

    接口是 upload.douban.com（不是 www），字段名 image_file，还要页面里的
    upload_auth_token；返回 {"photo": {"id":..., "url":...}, "r": 0}
    """
    name = os.path.basename(path)
    ctype = mimetypes.guess_type(name)[0] or "image/png"
    with open(path, "rb") as f:
        raw = f.read()
    body, content_type = _multipart(
        {"ck": ck, "upload_auth_token": token, "primary_color": ""},
        {"image_file": (name, raw, ctype)})
    req = urllib.request.Request(
        UPLOAD, data=body,
        headers={"User-Agent": UA, "Cookie": cookie, "Content-Type": content_type,
                 "Referer": BASE + "/group/%s/new_topic" % gid,
                 "Origin": BASE,
                 "X-Requested-With": "XMLHttpRequest"})
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            text = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise _http_error(e, "上传 %s（%d KB）" % (name, len(raw) // 1024))
    try:
        obj = json.loads(text)
    except Exception:
        obj = None
    if isinstance(obj, dict):
        photo = obj.get("photo") or {}
        if isinstance(photo, dict) and photo.get("url"):
            return str(photo.get("id") or ""), photo["url"]
        if obj.get("r") not in (0, None):
            raise RuntimeError("图片上传被拒：%s" % text[:300])
    raise RuntimeError("图片上传失败，接口返回：%s" % text[:300])


def submit(gid, ck, cookie, title, content, image_ids, tid="", captcha=None):
    """提交：tid 为空是发新帖，否则是改已有帖子

    两条路只差 URL 和几个字段（2026-11 从 topic-editor 的打包代码里挖出来的）：
        发帖  POST {API}/topic/post                  body 带 group_id
        编辑  POST {API}/group/topic/<tid>/post      body 带 id，**不带 group_id**
    前端就是这么拼的，照着来最省事 —— 编辑时多塞 group_id 反而可能被判参数错。

    POST 都必须带 X-CSRF-TOKEN=<ck>，否则一律返回 403 need_login
    （见 topic-editor 的 axios 拦截器，非 GET 请求都会塞这个头）

    captcha：`{"id": ..., "solution": ...}`，只有页面要求验证码时才传。**字段名是猜的**
    —— 这个 JSON 接口没有公开文档，老表单用的是 `captcha-id` / `captcha-solution`，
    这边按 JSON 习惯写成 `captcha_id` / `captcha_solution`。豆瓣不认的话会返回报错，
    不会变成「发了但内容不对」，试错成本就是一次请求（2026-11-10 加）。
    """
    payload = {
        "title": title,
        "content": json.dumps(content, ensure_ascii=False),
        # 不是数组：前端会拼成「序号_id,序号_id」，直接传数组会被判 invalid_parameter
        "image_ids": ",".join("%d_%s" % (i + 1, pid) for i, pid in enumerate(image_ids)),
    }
    if captcha and captcha.get("solution"):
        payload["captcha_id"] = captcha.get("id") or ""
        payload["captcha_solution"] = captcha["solution"]
    if tid:
        payload["id"] = int(tid)
        path = "/group/topic/%s/post" % tid
        referer = BASE + "/group/topic/%s/edit" % tid
    else:
        payload["group_id"] = int(gid)
        path = "/topic/post"
        referer = BASE + "/group/%s/new_topic" % gid
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        API + path, data=body,
        headers={"User-Agent": UA, "Cookie": cookie,
                 "Content-Type": "application/json",
                 "Referer": referer,
                 "Origin": BASE,
                 "X-CSRF-TOKEN": ck,
                 "X-Requested-With": "XMLHttpRequest"})
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read().decode("utf-8", "replace"), r.geturl()
    except urllib.error.HTTPError as e:
        raise _http_error(e, "编辑帖子" if tid else "发布帖子")


def image_slots(content):
    """正文里的图片块：[(块下标, entity key, entity 数据)]，按出现顺序

    Draft.js 的一行图片是 type=atomic 的块，指向 entityMap 里的 IMAGE 实体；
    **显示顺序看块顺序**，entity 上的 position 只是编辑器自己记的序号。
    """
    out = []
    emap = content.get("entityMap") or {}
    for i, b in enumerate(content.get("blocks") or []):
        for er in b.get("entityRanges") or []:
            ent = emap.get(str(er.get("key")))
            if isinstance(ent, dict) and ent.get("type") == "IMAGE":
                out.append((i, str(er["key"]), ent.get("data") or {}))
                break
    return out


def reorder_slots(content, order):
    """把图片块按 order（entity key 的列表）重排到**原来那几个位置**上

    只换「哪张图占第几个图位」，文字块和空行块一个都不动 ——
    这样改顺序不会顺手把正文其它内容碰坏。
    position 也跟着重写，免得编辑器打开后序号和实际顺序对不上。
    """
    slots = image_slots(content)
    by_key = {k: i for i, k, _ in slots}
    missing = [k for k in order if k not in by_key]
    if missing or len(order) != len(slots):
        raise RuntimeError("要排的图（%d 张）和正文里的图（%d 张）对不上：%s"
                           % (len(order), len(slots), missing or "数量不一致"))
    blocks = content["blocks"]
    # 图位之间的置换：第 pos 个图位改成装 order[pos] 那张图的块
    moved = [blocks[by_key[k]] for k in order]
    for pos, (idx, _, _) in enumerate(slots):
        blocks[idx] = moved[pos]
    for pos, (_, _, data) in enumerate(image_slots(content)):
        data["position"] = pos
    return content

# ---------------------------------------------------------------- 主流程

def _topic_id(text):
    """从发帖响应里挖帖子 ID（不同版本返回形状不一样，挖不到就算了）"""
    try:
        obj = json.loads(text)
    except Exception:
        obj = None
    if isinstance(obj, dict):
        for k in ("tid", "topic_id", "id"):
            v = obj.get(k)
            if v is not None and str(v).isdigit():
                return str(v)
    m = (re.search(r'"(?:tid|topic_id)"\s*:\s*"?(\d+)', text or "")
         or re.search(r"/group/topic/(\d+)", text or ""))
    return m.group(1) if m else ""


def load_state():
    """读发帖记录；没有就是空

    现在的形状（按小组分别记，一个组一条）：
        {"date": "2026-11-03", "title": "...", "at": "...",
         "groups": {"735864": {"tid": "...", "at": "..."},
                    "664827": {"tid": "...", "at": "..."}}}
    早期只有单个组，形状是 {"date","title","tid","at"}，读的时候兼容。
    """
    try:
        with open(os.path.join(HERE, STATE), encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def posted_groups(state, today, gids):
    """今天已经发过的小组 ID 集合

    老格式没有 groups 字段、只有一个 tid，看不出是哪个组发的，
    这种情况保守地把**当前配置的所有组**都算作已发 —— 宁可漏发，也不要重复发。
    """
    if state.get("date") != today:
        return set()
    groups = state.get("groups")
    if isinstance(groups, dict):
        return set(str(k) for k in groups.keys())
    return set(gids) if state.get("tid") else set()


def load_posts():
    """发帖历史（列表，追加式）：[{gid, tid, title, sig, charts, at}]"""
    try:
        with open(os.path.join(HERE, POSTS), encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, list) else []
    except (OSError, ValueError):
        return []


def post_sig(title, charts):
    """一份内容的签名 = 标题 + 排序后的图片文件名（换标题或换图都能再发）"""
    names = sorted(os.path.basename(pt) for _, pt in (charts or []))
    return (title or "").strip() + "|" + ",".join(names)


def already_posted(gid, sig):
    """这个小组是否已发过完全相同的标题+图片组合"""
    return any(str(x.get("gid")) == str(gid) and x.get("sig") == sig
               for x in load_posts())


def record_group(gid, tid, title, charts=None):
    """发完一个组立刻落盘：后面那个组失败时，不会把这一条记录一起丢掉"""
    today = cst_now().strftime("%Y-%m-%d")
    at = cst_now().strftime("%Y-%m-%d %H:%M")
    state = load_state()
    if state.get("date") != today or not isinstance(state.get("groups"), dict):
        # 跨天，或从老格式升级上来：重新开一份，老 tid 只留着给人看
        state = {"date": today, "title": title, "at": at,
                 "groups": {}, "tid": state.get("tid", "")}
    state["date"] = today
    state["title"] = title
    state["at"] = at
    state["groups"][str(gid)] = {"tid": tid, "at": at}
    state["tid"] = tid                      # 最后一个发成功的，方便人肉看
    path = os.path.join(HERE, STATE)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    if charts is not None:
        posts = load_posts()
        posts.append({"gid": str(gid), "tid": tid, "title": title,
                      "sig": post_sig(title, charts),
                      "charts": [os.path.basename(pt) for _, pt in charts],
                      "at": at})
        with open(os.path.join(HERE, POSTS), "w", encoding="utf-8") as f:
            json.dump(posts[-500:], f, ensure_ascii=False, indent=2)
    return path


# ---------------------------------------------------------------- 改图顺序

SIG_SIZE = (108, 192)            # 比相似度时统一压到这个尺寸


def _chart_sigs():
    """本地各分类图的「指纹」：压成固定尺寸的灰度字节串

    用灰度缩略图比，不用哈希：豆瓣图床会把图重新压一遍，字节完全变了，
    但画面没变，缩略图逐点差的平均值仍然极小（实测同图 ~0.5，异图 ~3.1）。
    """
    from PIL import Image
    sigs = {}
    for label, name in CHARTS:
        p = os.path.join(HERE, name)
        if os.path.isfile(p):
            with Image.open(p) as im:
                sigs[label] = im.convert("L").resize(SIG_SIZE).tobytes()
    return sigs


def _label_of(raw, sigs):
    """这张图是哪个分类：最像的那个，且要明显比第二像的更像"""
    from io import BytesIO
    from PIL import Image
    with Image.open(BytesIO(raw)) as im:
        s = im.convert("L").resize(SIG_SIZE).tobytes()
    score = sorted((sum(abs(a - b) for a, b in zip(s, v)) / len(s), k)
                   for k, v in sigs.items())
    if not score:
        raise RuntimeError("本地没有 chart_*.png，没法认图")
    best_d, best = score[0]
    second_d = score[1][0] if len(score) > 1 else 1e9
    if best_d > 12 or second_d < best_d * 1.5:
        raise RuntimeError("认不出这张是哪个分类（最像 %s 差 %.1f，次像差 %.1f）"
                           % (best, best_d, second_d))
    return best


def _download(url, timeout=60):
    req = urllib.request.Request(url, headers={"User-Agent": UA,
                                               "Referer": BASE + "/"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def photo_ids(tid, cookie):
    """公开帖子页里图片的出现顺序（只认 group_topic 图床的）"""
    with _req(BASE + "/group/topic/%s/" % tid, headers={"Cookie": cookie}) as r:
        html = r.read().decode("utf-8", "replace")
    seen = []
    for pid in re.findall(r"/view/group_topic/[a-z]+/public/p(\d+)\.", html):
        if pid not in seen:
            seen.append(pid)
    return seen


def fix_order(gids, cookie):
    """把今天已发的帖子里图片顺序改成 CHARTS 的顺序（**编辑**，不删不重发）

    为什么不删了重发：删帖重发会换 tid，新帖在时间线上被压到后面，而且
    连着删两次很容易撞风控。编辑是同一份帖子原位改，tid、回复都不受影响。

    图也**不重新上传**：只是把正文里的图片块换个位置，用的还是帖子里原来那两张
    （同一批 photo id，一个字节没变）。所以既不吃图床额度，也不会因为
    「重复上传同一张图」被当成机器行为。
    """
    state = load_state()
    today = cst_now().strftime("%Y-%m-%d")
    if state.get("date") != today:
        print("今天（%s）还没发过帖子，没有需要改的" % today)
        return 0
    posted = state.get("groups") if isinstance(state.get("groups"), dict) else {}
    if not posted:
        print("发帖记录里没有分组的 tid，改不了。老格式记录只有单个 tid，看看 %s" % STATE)
        return 2
    sigs = _chart_sigs()
    want_labels = [label for label, _ in CHARTS if label in sigs]
    if len(want_labels) < 1:
        print("!! 本地没有合成图，先出图：%s" % "、".join(n for _, n in CHARTS))
        return 2

    ok, failed = [], []
    for i, gid in enumerate(gids, 1):
        tid = str((posted.get(gid) or {}).get("tid") or "")
        if not tid:
            print("\n== 小组 %s：今天没有发帖记录，跳过" % gid)
            continue
        if i > 1:
            print()
        print("== 小组 %s / tid %s ==" % (gid, tid))
        try:
            info = topic_page(tid, cookie)
            topic = info["topic"]
            content = json.loads(topic["text"])
            slots = image_slots(content)
            if len(slots) != len(want_labels):
                print("   帖子里有 %d 张图，本地有 %d 张，对不上，跳过"
                      % (len(slots), len(want_labels)))
                failed.append(gid)
                continue

            labels, ids, key_of, id_of = [], [], {}, {}
            for idx, key, data in slots:
                labels.append(_label_of(_download(data["src"]), sigs))
                ids.append(data["id"])
                key_of[key] = labels[-1]
                id_of[key] = data["id"]
                print("   图位 %d：id=%s 认出是 %s" % (idx, data["id"], labels[-1]))
            if labels == want_labels:
                print("   已经是「%s」的顺序，不用改" % " → ".join(labels))
                ok.append((gid, tid, "未改"))
                continue

            order = [k for k in sorted(key_of, key=lambda k: want_labels.index(key_of[k]))]
            reorder_slots(content, order)
            print("   顺序：原来 [%s] → 现在 [%s]"
                  % ("、".join(labels), "、".join(want_labels)))

            text, final = submit(gid, info["ck"], cookie, topic["title"],
                                 content, ids, tid=tid)
            if "accounts.douban.com" in final:
                raise RuntimeError("被重定向到登录页，Cookie 可能失效")
            print("   响应：", (text or "").strip()[:200] or "(空，豆瓣改帖成功时常常返回空)")

            back = photo_ids(tid, cookie)
            want_ids = [str(id_of[k]) for k in order]
            if back and back[:2] != want_ids:
                print("   !! 复核不一致：页面里的顺序是 %s，期望 %s（可能 CDN 还在缓存，"
                      "过几分钟再跑一次 --fix-order 看）" % (back[:2], want_ids))
                failed.append(gid)
                continue
            print("   复核 OK：公开页图片顺序 %s" % "、".join(back[:2]))
            ok.append((gid, tid, "已改"))
        except Exception as e:
            print("   !! 改失败：%s: %s" % (type(e).__name__, e))
            failed.append(gid)

    print("\n===== 结果 =====")
    for gid, tid, st in ok:
        print("  %s  %s  tid=%s" % (st, gid, tid))
    for gid in failed:
        print("  失败  %s" % gid)
    return 1 if failed else 0


def edit_today(gids, cookie, title):
    """编辑今天已发的帖子：改标题 + 把图片换成 CHARTS 里的合成图（原位编辑）

    与 --fix-order 同一思路：不删不重发，tid、回复都保留。
    与 --fix-order 不同：图**重新上传**（换图就得传新文件），正文文字块
    一个不动，只把图片实体里的 id/src 换成新图、提交新的 image_ids。
    每个组单独传一份 —— 图床的 photo id 不能跨组复用（见 main 里的注释）。
    """
    state = load_state()
    today = cst_now().strftime("%Y-%m-%d")
    if state.get("date") != today:
        print("今天（%s）还没发过帖子，没有可编辑的" % today)
        return 0
    posted = state.get("groups") if isinstance(state.get("groups"), dict) else {}
    if not posted:
        print("发帖记录里没有分组的 tid，改不了。")
        return 2
    charts = chart_files()
    if len(charts) < 1:
        print("!! 本地没有合成图，先出图：%s" % "、".join(n for _, n in CHARTS))
        return 2

    ok, failed = [], []
    for i, gid in enumerate(gids, 1):
        tid = str((posted.get(gid) or {}).get("tid") or "")
        if not tid:
            print("\n== 小组 %s：今天没有发帖记录，跳过" % gid)
            continue
        if i > 1:
            print()
        print("== 小组 %s / tid %s ==" % (gid, tid))
        try:
            info = topic_page(tid, cookie)
            topic = info["topic"]
            content = json.loads(topic["text"])
            slots = image_slots(content)
            if len(slots) != len(charts):
                print("   帖子里有 %d 张图，本地合成图 %d 张，数量不一致，跳过"
                      % (len(slots), len(charts)))
                failed.append(gid)
                continue
            print("   原标题：%s" % topic.get("title", ""))
            print("   新标题：%s" % title)

            # 逐张上传合成图（每组各传一份，photo id 不跨组复用）
            uploads = []
            for label, path in charts:
                pid, url = upload_image(gid, info["ck"], cookie, path,
                                        info.get("token") or "")
                pid = int(pid) if str(pid).isdigit() else pid
                uploads.append((pid, url))
                print("   已上传 %s（%d KB）-> photo %s"
                      % (os.path.basename(path), os.path.getsize(path) // 1024, pid))

            # 图片实体原位替换：块位置不动（文字一块不碰），实体换成新图
            for (_, _, data), (pid, url) in zip(slots, uploads):
                data["id"] = pid
                data["src"] = url
            for pos, (_, _, data) in enumerate(image_slots(content)):
                data["position"] = pos
            new_ids = [pid for pid, _ in uploads]

            resp, final = submit(gid, info["ck"], cookie, title,
                                 content, new_ids, tid=tid)
            if "accounts.douban.com" in final:
                raise RuntimeError("被重定向到登录页，Cookie 可能失效")
            print("   响应：", (resp or "").strip()[:200] or "(空，豆瓣改帖成功时常常返回空)")

            # 复核公开页：图片应是刚传的那批
            back = photo_ids(tid, cookie)
            if back and [str(x) for x in back[:len(new_ids)]] != [str(x) for x in new_ids]:
                print("   !! 复核不一致：页面图片 %s，期望 %s（可能 CDN 缓存，过几分钟再看）"
                      % (back[:len(new_ids)], new_ids))
                failed.append(gid)
                continue
            print("   复核 OK：公开页 %d 张图已换成合成图" % len(new_ids))
            record_group(gid, tid, title)
            ok.append((gid, tid))
        except Exception as e:
            print("   !! 编辑失败：%s: %s" % (type(e).__name__, e))
            failed.append(gid)

    print("\n===== 结果 =====")
    for gid, tid in ok:
        print("  已编辑  %s  tid=%s  标题=%s" % (gid, tid, title))
    for gid in failed:
        print("  失败  %s" % gid)
    return 1 if failed else 0


# ---------------------------------------------------------------- 今天已发的换图

# 标题关键词 → 该帖该换哪几张图（顺序即帖内图片顺序），与 douban_daily.PLAN 对应。
# 「会后友期」要排在「部分明星」前面判：两个标题都以「…douyin/xhs增长」结尾。
REPLACE_SETS = [
    # 注意两个名字不一样：**标题**写「会后友期」（与 douban_daily 的模板一致），
    # **图**叫 combined_后会友期.png（分类名就是「后会友期」）。
    ("会后友期", [("后会友期", "combined_后会友期.png")]),
    ("部分明星", [("女明星", "combined_女明星.png"), ("男明星", "combined_男明星.png")]),
]


def charts_for_title(title):
    """按标题关键词挑出该帖该用的图（挑不到返回空）"""
    for kw, charts in REPLACE_SETS:
        if kw in (title or ""):
            return charts
    return []


def my_topics(cookie):
    """「我发布的」列表 → [(tid, gid, title)]，页面顺序（最新的在前）

    为什么读这一页而不是本地 state：0 点那轮发帖跑在 Gitee Go 的干净检出里，
    本地 `douban_last.json` 根本没有今天的 tid。这一页一次请求覆盖所有小组。
    """
    uid, _ = cookie_user(cookie)
    if not uid:
        raise RuntimeError("Cookie 里没有 talionusr，解不出 uid，读不了「我发布的」")
    url = "%s/group/people/%s/publish" % (BASE, uid)
    with _req(url, headers={"Cookie": cookie}) as r:
        page = _html.unescape(r.read().decode("utf-8", "replace"))
    out = []
    for tr in re.findall(r"<tr>(.*?)</tr>", page, re.S):
        m = re.search(r"group/topic/(\d+)/", tr)
        t = re.search(r'title="([^"]+)"', tr)
        g = re.search(r'group/(\d+)/"', tr)
        if m and t and g:
            out.append((m.group(1), g.group(1), t.group(1).strip()))
    return out


def swap_images(gid, tid, charts, cookie, title="", dry=False):
    """把一条帖子里的图原位换掉（重新上传 → 只改图片实体 → 用 tid 提交）

    文字块一个不动，tid 和已有回复都保留 —— 和 --fix-order 一个思路，
    区别是这里**必须重新上传**（换了新图，photo id 跟着变），
    而且每个组各传一份：图床 photo id 不能跨组复用。
    """
    info = topic_page(tid, cookie)
    topic = info["topic"]
    title = title or topic.get("title", "")
    content = json.loads(topic["text"])
    slots = image_slots(content)
    if len(slots) != len(charts):
        raise RuntimeError("帖里有 %d 张图、要换 %d 张，数量对不上，先人工看一眼"
                           % (len(slots), len(charts)))
    if dry:
        print("   [plan] tid=%s  「%s」  会换成 %s"
              % (tid, title, "、".join(n for _, n in charts)))
        return True

    uploads = []
    for _, path in charts:
        if not os.path.isfile(path):
            raise RuntimeError("本地没有 %s，先出图" % path)
        pid, url = upload_image(gid, info["ck"], cookie, path, info.get("token") or "")
        pid = int(pid) if str(pid).isdigit() else pid
        uploads.append((pid, url))
        print("   已上传 %s（%d KB）-> photo %s"
              % (os.path.basename(path), os.path.getsize(path) // 1024, pid))
        time.sleep(random.uniform(2, 5))         # 连传会被当成机器行为

    for (_, _, data), (pid, url) in zip(slots, uploads):
        data["id"] = pid
        data["src"] = url
    for pos, (_, _, data) in enumerate(image_slots(content)):
        data["position"] = pos
    new_ids = [pid for pid, _ in uploads]

    resp, final = submit(gid, info["ck"], cookie, title, content, new_ids, tid=tid)
    if "accounts.douban.com" in final:
        raise RuntimeError("被重定向到登录页，Cookie 可能失效")
    print("   响应：", (resp or "").strip()[:160] or "(空，豆瓣改帖成功时常常返回空)")

    back = photo_ids(tid, cookie)
    if back and [str(x) for x in back[:len(new_ids)]] != [str(x) for x in new_ids]:
        raise RuntimeError("复核不一致：页面图片 %s，期望 %s（也可能只是 CDN 缓存，"
                           "过几分钟再看）" % (back[:len(new_ids)], new_ids))
    print("   复核 OK：公开页 %d 张图已换成新图" % len(new_ids))
    return True


def replace_today(gids, cookie, only_tids=None, plan=False):
    """把今天已发的帖子里的图换成当前本地合成图（原位编辑，不删不重发）

    用法：python douban.py --replace [--tids 1,2,3] [--plan]
    `--plan` 只打印将要做什么，不联网写。
    """
    d = cst_now() - timedelta(days=1)
    label = "%d.%d" % (d.month, d.day)      # 标题里的日期 = 采集日期的前一天
    rows = my_topics(cookie)
    todo = []
    for tid, gid, title in rows:
        if only_tids:
            if tid not in only_tids:
                continue
        elif not title.startswith(label):
            continue
        if gid not in gids:
            continue
        charts = charts_for_title(title)
        if not charts:
            continue
        todo.append((gid, tid, title, charts))

    print("「我发布的」里找到今天（%s 那批）可换图的帖子 %d 条：" % (label, len(todo)))
    for gid, tid, title, charts in todo:
        print("   %s  tid=%s  %s  ← %s"
              % (gid, tid, title, "、".join(n for _, n in charts)))
    if not todo:
        return 2
    if plan:
        for gid, tid, title, charts in todo:
            swap_images(gid, tid, charts, cookie, title, dry=True)
        return 0

    ok, failed = [], []
    for i, (gid, tid, title, charts) in enumerate(todo, 1):
        print("\n== [%d/%d] 小组 %s / tid %s" % (i, len(todo), gid, tid))
        print("   %s" % title)
        try:
            swap_images(gid, tid, charts, cookie, title)
            record_group(gid, tid, title)
            ok.append((gid, tid))
        except Blocked as e:
            print("   !! 豆瓣在拦这台机器：%s" % e)
            print("   !! 立即停手，剩下的等会儿再换，越刷越脏")
            failed.append((gid, tid, "被拦：%s" % str(e)[:80]))
            break
        except Exception as e:                   # noqa: BLE001
            print("   !! 换图失败：%s: %s" % (type(e).__name__, e))
            failed.append((gid, tid, "%s: %s" % (type(e).__name__, str(e)[:100])))
        if i < len(todo):
            nap = random.uniform(12, 22)
            print("   等 %.0f 秒再换下一条" % nap)
            time.sleep(nap)

    print("\n===== 结果 =====")
    for gid, tid in ok:
        print("  已换图  %s  tid=%s" % (gid, tid))
    for gid, tid, why in failed:
        print("  失败    %s  tid=%s  %s" % (gid, tid, why))
    return 1 if failed else 0


def dry_run():
    """不联网：打印标题、正文、图片和 payload，供人工校对"""
    gids = parse_groups(group_raw())
    title = ""
    if "--title" in sys.argv:
        i = sys.argv.index("--title")
        if i + 1 < len(sys.argv):
            title = sys.argv[i + 1].strip()
    title = title or title_text()
    lines = body_lines(os.environ.get("DOUBAN_GREETING", "").strip())
    charts = chart_files()
    state = load_state()
    today = cst_now().strftime("%Y-%m-%d")
    done = posted_groups(state, today, gids)
    print("小组    :", "、".join(gids) if gids else "（未配置）")
    for g in gids:
        print("          %s  %s" % (g, "今天已发" if g in done else "今天还没发"))
    print("Cookie  :", "已配置（%d 字符）" % len(_cookie()) if _cookie() else "未配置（真发还不行）")
    print("上次发帖:", state.get("date", "（无记录）"), state.get("tid", ""))
    print("标题    :", title)
    print("正文    :")
    for l in lines:
        print("   ", l)
    ts, age_h = data_freshness()
    print("数据时效:", ("最新快照 %s（%.1f 小时前）"
                        % (datetime.fromtimestamp(ts, CST).strftime("%m-%d %H:%M"), age_h))
          if ts else "查不到 history.json.gz，这一步跳过")
    problem = check_fresh(charts)
    if problem:
        print("  ** 时效校验不通过 **：%s" % problem[0])
        print("     %s" % problem[1])
    print("图片    :")
    for label, p in charts:
        print("    %s  %s  %.1f KB" % (label, os.path.basename(p), os.path.getsize(p) / 1024))
    content = build_content(lines, [{"id": "0", "src": "https://example.invalid/%s.png" % n}
                                    for n, _ in charts])
    print("Draft.js 块数 :", len(content["blocks"]), "| 实体数:", len(content["entityMap"]))
    print("\n（dry-run：没有联网，也没有发帖）")
    return 0


def probe(gids, cookie):
    """只验证 Cookie 与每个小组能不能打开发帖页，不发帖"""
    logged, who = whoami(cookie)
    if logged is None:
        print("登录态  : 查不到（%s）" % who)
    elif logged:
        print("登录态  : 已登录 %s" % (who or "(未取到昵称)"))
    else:
        print("登录态  : **未登录** —— 这份 Cookie 已经失效，先换了再来 probe")
        # 没登录就别再去开各组发帖页了：必然 403，只是白送两次请求，
        # 反而更容易把 IP 送进豆瓣的风控
        print("\n（未登录，不再检查小组。换 Cookie 后重跑 python douban.py --probe）")
        return 3
    print()

    bad = []
    for i, gid in enumerate(gids, 1):
        print("== 小组 %s（%d/%d）==" % (gid, i, len(gids)))
        try:
            info = new_topic_page(gid, cookie)
        except Exception as e:
            print("!! 打不开：%s: %s" % (type(e).__name__, e))
            bad.append(gid)
            print()
            continue
        print("页面标题:", info["name"] or "（没抓到）", "| HTML %d 字符" % info["html"])
        print("ck      :", info["ck"][:12] + "…" if len(info["ck"]) > 12 else info["ck"])
        if info["captcha_id"]:
            print("验证码  : 需要（%s）" % (info["captcha_img"] or "无图片地址"))
            print("          现在发会被拦，建议先在浏览器手动发一次")
        else:
            print("验证码  : 不需要，随时可以发")
        print()
    print("（probe：只打开发帖页，没有上传、没有发帖）")
    if not bad:
        return 0
    print("!! 有 %d 个组打不开：%s" % (len(bad), "、".join(bad)))
    return 1


def title_text():
    # 标题格式（2026-11-05 用户定，沿用今天编辑后的新格式）：
    # 11.5部分明星douyin/xhs主题24小时增量 —— 不再带「数据追踪｜」前缀，
    # 平台段写成「douyin/xhs」
    tpl = os.environ.get("DOUBAN_TITLE", "").strip() or "{md}部分明星douyin/xhs主题24小时增量"
    now = cst_now()
    # {date} → 11月2日；{md} → 11.2（日期在前，用 {md}）
    return tpl.replace("{date}", date_cn(now)).replace("{md}", "%d.%d" % (now.month, now.day))


def main():
    if "--dry-run" in sys.argv or os.environ.get("DOUBAN_DRY") == "1":
        return dry_run()

    cookie = _cookie()
    gids = parse_groups(group_raw())
    if not cookie:
        print("!! 缺少 DOUBAN_COOKIE：本地放进 douban_cookie.txt，云端配到仓库 Secrets")
        return 2
    if not gids:
        print("!! 缺少 DOUBAN_GROUP：本地放进 douban_group.txt，云端配到仓库 Secrets")
        return 2

    if "--probe" in sys.argv:
        try:
            return probe(gids, cookie)
        except Exception as e:
            print("!! 验证失败：%s: %s" % (type(e).__name__, e))
            return 4 if "Cookie 已失效" in str(e) else 1

    if "--fix-order" in sys.argv:
        # 改的是「今天已经发出去的帖子」的图顺序，跟今天发没发完无关，
        # 所以放在「今天已发过就跳过」那道检查之前
        try:
            return fix_order(gids, cookie)
        except Exception as e:
            print("!! 改顺序失败：%s: %s" % (type(e).__name__, e))
            return 4 if "Cookie 已失效" in str(e) else 1

    if "--edit" in sys.argv:
        # 编辑今天已发的帖子：--title 给新标题（不给就用默认模板），图片换成合成图
        try:
            t = ""
            if "--title" in sys.argv:
                t = sys.argv[sys.argv.index("--title") + 1].strip()
            return edit_today(gids, cookie, t or title_text())
        except Exception as e:
            print("!! 编辑失败：%s: %s" % (type(e).__name__, e))
            return 4 if "Cookie 已失效" in str(e) else 1

    if "--replace" in sys.argv:
        # 把今天已发帖子里的图换成本地当前合成图（原位编辑；--plan 只打印不写）
        only = []
        if "--tids" in sys.argv:
            j = sys.argv.index("--tids")
            if j + 1 < len(sys.argv):
                only = [x.strip() for x in sys.argv[j + 1].split(",") if x.strip()]
        try:
            return replace_today(gids, cookie, only_tids=only or None,
                                 plan="--plan" in sys.argv)
        except Exception as e:
            print("!! 换图失败：%s: %s" % (type(e).__name__, e))
            return 4 if "Cookie 已失效" in str(e) else 1

    today = cst_now().strftime("%Y-%m-%d")
    force = "--force" in sys.argv or os.environ.get("DOUBAN_FORCE") == "1"

    # 标题和图片先定下来，签名去重要用（同样标题+图片发过就不发，改了任一个都能再发）
    # 图比数据旧就按需重出：云端只在 0 点那轮画图，白天发帖全靠这一步兜住
    charts = ensure_charts_fresh(chart_files())
    if len(charts) < 1:
        print("!! 没有合成图，先出图再发：python combine_charts.py")
        return 2
    title = ""
    if "--title" in sys.argv:
        i = sys.argv.index("--title")
        if i + 1 < len(sys.argv):
            title = sys.argv[i + 1].strip()
    title = title or title_text()
    sig = post_sig(title, charts)
    done = {g for g in gids if already_posted(g, sig)}
    if done and not force:
        print("标题+图片已发过：%s，跳过" % "、".join(sorted(done)))
    todo = [g for g in gids if force or g not in done]
    if not todo:
        print("三个小组都发过相同的标题+图片了，不再重复发。改标题或换图即可再发；"
              "要强制重发加 --force")
        return 0
    gids = todo

    # 任何联网动作之前先卡时效：传图要占 ck、还可能触发验证码，白忙一场最亏
    problem = check_fresh(charts)
    if problem:
        print("!! 不发：%s" % problem[0])
        print("   %s" % problem[1])
        print("   确认要发旧图就加 --allow-stale（或设 DOUBAN_ALLOW_STALE=1）")
        return 5
    lines = body_lines(os.environ.get("DOUBAN_GREETING", "").strip())

    ok, failed = [], []
    for idx, gid in enumerate(gids, 1):
        tag = "小组 %s（%d/%d）" % (gid, idx, len(gids))
        print("\n===== %s =====" % tag)
        if idx > 1 and GROUP_GAP > 0:
            print("等 %d 秒再发下一个组，别让豆瓣觉得是机器在连着刷" % GROUP_GAP)
            time.sleep(GROUP_GAP)
        try:
            print("1/3 打开发帖页…")
            info = new_topic_page(gid, cookie)
            ck = info["ck"]
            cap = None
            cap_ctx = "手动发帖 %s" % gid
            if info["captcha_id"]:
                print("豆瓣要求验证码（%s），试本地打码…"
                      % (info["captcha_img"] or "无图片地址"))
                sol, why = solve_captcha({"id": info["captcha_id"],
                                          "img": info["captcha_img"]}, cookie,
                                         ctx=cap_ctx)
                if not sol:
                    print("!! 自动识别失败（%s），这个组跳过。" % why)
                    print("   处理办法：在浏览器里手动发一次，通常接下来一段时间不再要验证码。")
                    failed.append(gid)
                    continue
                print("   已识别：%s" % why)
                cap = {"id": info["captcha_id"], "solution": sol}

            # 每个组都要重新传图：图床按 ck 归属，上一条帖的 photo id 不能跨组复用
            ids, urls = [], []
            for label, path in charts:
                print("2/3 上传 %s（%d KB）…" % (label, os.path.getsize(path) // 1024))
                pid, url = upload_image(gid, ck, cookie, path, info.get("token", ""))
                print("     -> id=%s %s" % (pid, url))
                # image_ids 必须是数字，传字符串会被判 invalid_parameter
                ids.append(int(pid) if str(pid).isdigit() else pid)
                urls.append(url)

            content = build_content(lines, [{"id": p, "src": u} for p, u in zip(ids, urls)])
            print("3/3 发布…")
            text, final = submit(gid, ck, cookie, title, content, ids, captcha=cap)
            print("发布响应：", text[:300])
            if "accounts.douban.com" in final:
                if cap:
                    log_captcha(cap_ctx, "被踢回登录页", "Cookie 可能失效")
                print("!! 被重定向到登录页，Cookie 可能失效")
                failed.append(gid)
                continue
            tid = _topic_id(text)
            if cap:
                # 带着验证码答案提交的，成败都要记（2026-11-15 用户定）
                if tid:
                    log_captcha(cap_ctx, "验证码通过", "tid %s" % tid)
                elif "验证码" in (text or "") or "captcha" in (text or "").lower():
                    log_captcha(cap_ctx, "豆瓣判错（放弃）", (text or "").strip()[:120])
                    print("!! 验证码被判错，这个组跳过")
                    failed.append(gid)
                    continue
                else:
                    log_captcha(cap_ctx, "提交未确认", (text or "").strip()[:120])
            print("已发帖：%s%s" % (title, "（tid %s）" % tid if tid else ""))
            print("记录写到：", record_group(gid, tid, title, charts))
            ok.append((gid, tid))
        except Exception as e:
            if locals().get("cap"):
                log_captcha("手动发帖 %s" % gid, "提交异常",
                            "%s: %s" % (type(e).__name__, str(e)[:80]))
            print("!! %s 发帖失败：%s: %s" % (tag, type(e).__name__, e))
            failed.append(gid)

    print("\n===== 结果 =====")
    for gid, tid in ok:
        print("  成功  %s  tid=%s" % (gid, tid))
    for gid in failed:
        print("  失败  %s" % gid)
    if failed:
        # 只要有一个组没发成就返回非 0，工作流变红，好让人看见
        print("!! 有 %d 个组没发成（共 %d 个）" % (len(failed), len(gids)))
        return 1
    return 0


if __name__ == "__main__":
    # 命令行开关和 git 一样是随手加的，这里统一翻译成环境变量，免得 check_fresh
    # 到处去读 argv。放在 main() 之前，dry-run 也会认。
    if "--allow-stale" in sys.argv:
        os.environ["DOUBAN_ALLOW_STALE"] = "1"
    # --group：本次发帖覆盖小组列表（如 emoji乐子组 751504）。group_raw() 环境变量
    # 优先，所以这里只需设置环境变量。和 --allow-stale 一样必须在 main() 之前生效。
    if "--group" in sys.argv:
        i = sys.argv.index("--group")
        if i + 1 < len(sys.argv):
            os.environ["DOUBAN_GROUP"] = sys.argv[i + 1].strip()
    sys.exit(main())
