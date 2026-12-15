#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按主题名批量反查 page_id —— 一次把几十个主题补齐。

**正路是创作平台的主题联想接口**，一次 POST 就同时给出主题 ID、主题页 ID 和浏览量：

    POST https://creator.xiaohongshu.com/api/galaxy/v2/creator/servicegw/v2/search/topics
    {"keyword": "白鹿"}
    → data.topics[].topic_info_dto
        .name      官方名
        .id        主题 ID（笔记 tag_list 里那个）
        .link      xhsdiscover://topic/v2/<主题页 ID>   ← 免登录取数要的就是它
        .view_num  浏览量（未格式化，可直接对账）

这条接口要登录态 + 签名（裸请求回 406）。签名借 xhshow，所以：

    python -m pip install xhshow

备用的几条老路（`web_api/sns/v1/topic/search` 等）都已停用，只留着做交叉验证。

cookie 给一次就够，之后几十个名字一次跑完，不用一条条粘链接。怎么拿：
    1. 浏览器打开note平台任意页面，F12
    2. Network 面板按 F5，点一条 `web_api` 或 `api/sns` 请求
    3. 右键 → Copy → Copy as cURL (bash)
    4. 整段粘给 AI（或存进 %USERPROFILE%\\.xhs_cookie）

本脚本能吃：copy as cURL 的整段命令、单行 `Cookie: a=b; c=d`、纯 `a=b; c=d`。

用法：
    python tools_note/resolve_names.py --probe                 # 先验 cookie、签名、接口通不通
    python tools_note/resolve_names.py --missing              # 补齐dsp平台主题库里note平台还缺的
    python tools_note/resolve_names.py 白鹿 赵露思 --category 女明星
    python tools_note/resolve_names.py --missing --dry-run     # 只报告不落盘

cookie 存放优先级：--cookie > --cookie-file > 环境变量 XHS_COOKIE > ~/.xhs_cookie
"""

import argparse
import io
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)

import note_monitor as monitor  # noqa: E402

COOKIE_FILE = os.path.join(os.path.expanduser("~"), ".xhs_cookie")
DEFAULT_DOUYIN = os.path.normpath(os.path.join(HERE, "..", "douyin-tag-push", "topics.json"))

UA = monitor.UA
HEX24 = r"[0-9a-f]{24}"

# 创作平台的主题联想：发布笔记时输 `#` 弹出来的那个列表，一次请求拿到全部 ID
CREATOR_TOPICS = ("https://creator.xiaohongshu.com"
                  "/api/galaxy/v2/creator/servicegw/v2/search/topics")
CREATOR_REFERER = "https://creator.xiaohongshu.com/publish/publish?source=official"
CREATOR_ORIGIN = "https://creator.xiaohongshu.com"

# 依次尝试的「按名字搜主题」入口；第一个能解析出 24 位 ID 的就算通。
# 前三批（含 topic/search）已确认停用，留着是为了在换会话时做交叉验证。
STRATEGIES = (
    ("web_api/sns/v1/topic/search",
     "https://www.xiaohongshu.com/web_api/sns/v1/topic/search?keyword={kw}"),
    ("web_api/sns/v1/search/topic",
     "https://www.xiaohongshu.com/web_api/sns/v1/search/topic?keyword={kw}"),
    ("search_result(html)",
     "https://www.xiaohongshu.com/search_result?keyword={kw}&type=54"),
)


# ---------------------------------------------------------------- cookie

def parse_cookie(blob):
    """从各种粘贴形态里抽出 cookie 串，统一成 `a=b; c=d`。"""
    s = (blob or "").strip()
    if not s:
        return ""
    # copy as cURL：-H 'cookie: ...' / --header "Cookie: ..." / -b '...'
    for pat in (r"-H\s+'[Cc]ookie:\s*([^']+)'", r'-H\s+"[Cc]ookie:\s*([^"]+)"',
                r"--header\s+'[Cc]ookie:\s*([^']+)'", r"--header\s+\"[Cc]ookie:\s*([^\"]+)\"",
                r"(?:^|\s)-b\s+'([^']+)'", r'(?:^|\s)-b\s+"([^"]+)"',
                r"--cookie\s+'([^']+)'", r'"cookie"\s*:\s*"([^"]+)"'):
        m = re.search(pat, s, re.I)
        if m:
            s = m.group(1)
            break
    else:
        m = re.search(r"^\s*cookie:\s*(.+)$", s, re.I | re.M)
        if m:
            s = m.group(1)
    # 去掉 cURL 的续行反斜杠与多余空白
    s = re.sub(r"\\\s*\n", "", s)
    s = re.sub(r"\s+", " ", s.replace("\r", " ").replace("\n", " ")).strip().strip("'\"")
    # 只留 k=v 段，别把后面的 header 混进来
    parts = []
    for seg in s.split(";"):
        seg = seg.strip()
        if "=" in seg and " " not in seg.split("=", 1)[0]:
            parts.append(seg)
    return "; ".join(parts)


def load_cookie(args):
    for val in (args.cookie,
                io.open(args.cookie_file, encoding="utf-8").read() if args.cookie_file else "",
                os.environ.get("XHS_COOKIE", ""),
                io.open(COOKIE_FILE, encoding="utf-8").read() if os.path.isfile(COOKIE_FILE) else ""):
        c = parse_cookie(val)
        if c:
            return c
    return ""


# ---------------------------------------------------------------- 请求

def fetch(url, cookie, timeout=20):
    req = urllib.request.Request(url, headers={
        "User-Agent": UA,
        "Accept": "application/json, text/plain, text/html, */*",
        "Accept-Language": "zh-CN,zh;q=0.9",
        "Referer": "https://www.xiaohongshu.com/",
        "Cookie": cookie,
    })
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read().decode("utf-8", "ignore")
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode("utf-8", "ignore")
    except Exception as e:
        return 0, "ERR %s" % e


def ids_near(text, name):
    """在一段文本里找「离 name 不远的 24 位 ID」。

    优先吃结构化字段（"id"/"pageId"/"page_id" + "name"），退而求其次按窗口扫。
    """
    out = []
    for m in re.finditer(r'"(?:id|pageId|page_id|topicId)"\s*:\s*"(' + HEX24 + r')"', text):
        start = max(0, m.start() - 400)
        window = text[start:m.end() + 400]
        if name in window:
            out.append(m.group(1))
    # 兜底：name 出现的位置前后各 300 字符里有没有 24 位串
    for m in re.finditer(re.escape(name), text):
        window = text[max(0, m.start() - 300):m.end() + 300]
        out.extend(re.findall(HEX24, window))
    # 去掉笔记 ID：笔记 URL 形如 /explore/<id> 或 /discovery/item/<id>
    notes = set(re.findall(r"/(?:explore|discovery/item|search_result)/(" + HEX24 + r")", text))
    seen, uniq = set(), []
    for i in out:
        if i in seen or i in notes:
            continue
        seen.add(i)
        uniq.append(i)
    return uniq


def page_id_of(link):
    """从 `xhsdiscover://topic/v2/<page_id>` 里取主题页 ID。"""
    m = re.search(r"topic/v2/(" + HEX24 + r")", link or "")
    return m.group(1) if m else None


def creator_search(signed, keyword):
    """走创作平台主题联想，返回 [(官方名, 主题ID, 主题页ID, 浏览量)]。"""
    st, data = signed.json_post(
        CREATOR_TOPICS, {"keyword": keyword, "page": 1, "page_size": 50},
        referer=CREATOR_REFERER, origin=CREATOR_ORIGIN)
    if st != 200 or not isinstance(data, dict) or not data.get("success"):
        return [], "HTTP %s %s" % (st, (data or {}).get("code") if isinstance(data, dict) else "?")
    out = []
    for item in (data.get("data") or {}).get("topics") or []:
        dto = item.get("topic_info_dto") or {}
        pid = page_id_of(dto.get("link"))
        if not pid:
            continue
        out.append((dto.get("name"), dto.get("id"), pid, dto.get("view_num")))
    return out, ""


def lookup(name, cookie, probe=False, signed=None):
    """返回 (page_id, 官方名, 浏览量, 讨论数, 走的哪条路)，失败返回 (None,...)。"""
    kw = urllib.parse.quote(name)

    # 0) 正路：创作平台联想，一次请求给出 page_id
    if signed is not None:
        cands, err = creator_search(signed, name)
        if probe:
            print("\n--- 创作平台 search/topics  %s" % (err or "OK"))
            for c in cands[:5]:
                print("    %-12s topic=%s page=%s %s" % (c[0], c[1], c[2], monitor.fmt_wan(c[3])))
        # 同名优先；没有同名的就按返回顺序试，最后靠 fetch_topic 的官方名兜底
        pool = [c for c in cands if c[0] == name] or cands
        best = None
        for c in pool[:6]:
            views, official, discusses = monitor.fetch_topic(c[2])
            if not official:
                continue
            if official == name:
                return c[2], official, views, discusses, "创作平台联想"
            if best is None:
                best = (c[2], official, views, discusses, "创作平台联想")
        if best:
            return best

    for label, tpl in STRATEGIES:
        url = tpl.format(kw=kw)
        status, body = fetch(url, cookie)
        if probe:
            print("\n--- %s  [%s]" % (label, status))
            print(body[:400])
        if status != 200 or not body:
            continue
        if "登录" in body and len(body) < 300:
            continue
        cands = ids_near(body, name)
        # 逐个核实：接口会告诉我们官方名与量级，正好用来挑最像的那个
        best = None
        for pid in cands[:6]:
            views, official, discusses = monitor.fetch_topic(pid)
            if not official:
                continue
            if official == name:
                return pid, official, views, discusses, label
            if best is None:
                best = (pid, official, views, discusses, label)
        if best:
            return best
    return None, None, None, None, None


# ---------------------------------------------------------------- 主流程

def douyin_names(path):
    try:
        with io.open(path, encoding="utf-8") as f:
            data = json.load(f)
    except Exception:
        return [], {}
    return ([str(t.get("name") or "").strip() for t in data if t.get("name")],
            {str(t.get("name") or "").strip(): t.get("category") or "未分类" for t in data})


def main():
    ap = argparse.ArgumentParser(description="按主题名批量反查 page_id（需要登录态）")
    ap.add_argument("names", nargs="*", help="主题名，空格分隔")
    ap.add_argument("--missing", action="store_true", help="补齐dsp平台主题库里note平台还缺的")
    ap.add_argument("--category", help="统一指定分类（默认按dsp平台主题库套）")
    ap.add_argument("--cookie", help="直接给 cookie 串或 copy as cURL 的整段")
    ap.add_argument("--cookie-file", help="cookie 文件路径")
    ap.add_argument("--douyin", default=DEFAULT_DOUYIN, help="dsp平台 topics.json 路径")
    ap.add_argument("--probe", action="store_true", help="只探测各接口能不能通，不改数据")
    ap.add_argument("--dry-run", action="store_true", help="只报告，不写 topics.json")
    args = ap.parse_args()

    cookie = load_cookie(args)
    if not cookie:
        print("没找到登录态。给一份 cookie 就能批量跑：\n"
              "  F12 → Network → F5 → 点一条 web_api 请求 → 右键 Copy as cURL (bash) → 粘过来\n"
              "然后：python tools_note/resolve_names.py --cookie \"<粘贴的内容>\" --missing\n"
              "或把它存进 %s 之后直接 --missing。" % COOKIE_FILE)
        return 2

    print("cookie 长度 %d，关键项：%s" % (
        len(cookie),
        "、".join(k for k in ("web_session", "a1", "webId", "gid") if k + "=" in cookie) or "（没认出常见字段）"))

    topics = monitor.load_topics()
    dnames, dmap = douyin_names(args.douyin)

    # 能签名就先摸一遍会话，免得对着一个坏 cookie 白跑 60 次
    signed = None
    try:
        import note_signed
        if note_signed.available():
            signed = note_signed.Signed(cookie)
            print("签名：xhshow 可用，会话体检 → %s" % signed.probe())
        else:
            print("签名：没装 xhshow（python -m pip install xhshow），主题联想走不了，只能试已停用的三条老路")
    except SystemExit as e:
        print("签名：%s" % e)
    except Exception as e:
        print("签名：初始化失败（%s），只能试已停用的三条老路" % e)

    if args.probe:
        kw = (args.names or ["白鹿"])[0]
        print("\n=== 探测：%s ===" % kw)
        lookup(kw, cookie, probe=True, signed=signed)
        print("\n（--probe 不改数据）")
        return 0

    have = {str(t.get("name") or "").strip() for t in topics}
    if args.missing:
        names = [n for n in dnames if n not in have]
    else:
        names = [n for n in args.names if n not in have]
    if not names:
        print("没有要查的名字（都已在 topics.json 里）。")
        return 0

    print("\n要查 %d 个：%s\n" % (len(names), "、".join(names)))

    added, miss = [], []
    for i, name in enumerate(names, 1):
        pid, official, views, discusses, how = lookup(name, cookie, signed=signed)
        if not pid:
            print("  %2d/%d  %-10s  ✗ 没查到" % (i, len(names), name))
            miss.append(name)
            continue
        cat = args.category or dmap.get(official) or dmap.get(name) or "未分类"
        # categories 必须带上：xhs_topics.json 里 76 条老数据全是四字段，
        # 少了它前端/图表按 categories 分组时会漏这个主题（2026-11-09 踩过）
        added.append({"name": official, "page_id": pid, "category": cat,
                      "categories": [cat]})
        print("  %2d/%d  %-10s  %s  [%s]  %s / %s   (%s)"
              % (i, len(names), name, pid, cat, monitor.fmt_wan(views),
                 "{:,}".format(discusses) if discusses else "—", how))

    print("\n查到 %d 个，没查到 %d 个" % (len(added), len(miss)))
    if miss:
        print("没查到：%s" % "、".join(miss))

    if added and not args.dry_run:
        topics.extend(added)
        monitor.save_topics(topics)
        print("已写入 topics.json（共 %d 个主题）。" % len(topics))
    elif added:
        print("（--dry-run：未写入）")

    print("\n还缺 %d 个。" % len([n for n in dnames if n not in
                                  {str(t.get("name") or "").strip() for t in topics}]))
    return 0 if not miss else 1


if __name__ == "__main__":
    sys.exit(main())
