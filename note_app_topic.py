#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""note平台主题「讨论量」精确采集 —— App 网关（登录态，精确到个位）

和 `note_topic_discuss.py` 的分工：
    · `note_topic_discuss.py` 是定时批量入口（每小时一轮，落盘
      xhs_topic_discuss.json）；2026-11-07 起 H5 兜底移除，只走本模块；
    · 本模块负责单主题取数与签名（App 网关
      `edith.xiaohongshu.com/api/sns/v5/topic/page/topic_info`），
      返回 `page_info.discuss_comment_num`，**精确到个位、不封顶**；
      代价是需要一份 App 登录会话。

为什么以前打不通、现在通了（2026-11-06 实测）：
    以前 -100「登录已过期」不是签名问题，是缺 **App 会话**。网页 cookie（web_session）
    和 App 的 sid 是两套令牌，互不通用。取到真 sid 后，只要把 App 自己生成的
    `xy-common-params` **原样复刻**（只换 t 时间戳）再签名，一次就返回 200。

凭据怎么来（都在 /data/data/com.xingin.xhs 下，需要 root 或已 root 的模拟器）：
    shared_prefs/s.xml        -> main_hmac
    shared_prefs/pre_device.xml.xml -> device_id（uuid）
    mmkv/com.xingin.xhs_preferences  -> 完整 xy-common-params（含 sid / id_token / did / gid）
    取法见 README「精确讨论量（App 口径）」。

用法：
    python note_app_topic.py --check                 # 只验证凭据能不能用
    python note_app_topic.py --probe <page_id>       # 抓一个，打印全部字段
    python note_app_topic.py --topics                # 抓 xhs_topics.json 里全部主题

凭据读取顺序（前者优先）：
    1. 环境变量 XHS_SID / XHS_HMAC / XHS_DEVICE_ID / XHS_GID / XHS_ID_TOKEN
    2. 本地文件 ~/.xhs_app_creds.json（同名字段，小写）
没有凭据时 `available()` 返回 False，调用方跳过本轮（H5 兜底已于 2026-11-07 移除）。
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "_shield"))

API = "https://edith.xiaohongshu.com/api/sns/v5/topic/page/topic_info"
BUILD = os.environ.get("XHS_BUILD", "9530807")
VERSION = os.environ.get("XHS_VERSION", "9.53.0")
LAUNCH_ID = os.environ.get("XHS_LAUNCH_ID", "1793977985")
CHANNEL = os.environ.get("XHS_CHANNEL", "Xiaomi")
MODEL = os.environ.get("XHS_MODEL", "22021211RC")
CREDS_FILE = os.path.join(os.path.expanduser("~"), ".xhs_app_creds.json")

UA = ("Dalvik/2.1.0 (Linux; U; Android 15; %s Build/AP3A.240905.015.A2) "
      "Resolution/1080*2400 Version/%s Build/%s Device/(Xiaomi;%s) "
      "discover/%s NetType/WIFI" % (MODEL, VERSION, BUILD, MODEL, VERSION))

# 抓包得到的真实参数顺序。顺序必须原样保留 —— 服务端会拿它去校验 shield 签名，
# 少一项、多一项、换顺序都会回到 406。
TPL = (
    "fid=&gid={gid}&device_model=phone&tz=Asia%2FShanghai&channel=" + CHANNEL +
    "&versionName=" + VERSION + "&deviceId={did}&platform=android&sid={sid}"
    "&identifier_flag=4&cpu_abi=&nqe_score=&project_id=ECFAAF"
    "&x_trace_page_current=&lang=zh-Hans&app_id=ECFAAF01&uis=light&teenager=0"
    "&active_ctry=CN&cpu_name=placeholder&dlang=zh&data_ctry=CN&SUE=1"
    "&launch_id=" + LAUNCH_ID + "&id_token={id_token}"
    "&device_level=&origin_channel=" + CHANNEL + "&overseas_channel=0"
    "&mlanguage=zh_cn&folder_type=none&auto_trans=0&t={ts}"
    "&build=" + BUILD + "&holder_ctry=CN&did={did}"
)


def _creds():
    d = {
        "sid": os.environ.get("XHS_SID", ""),
        "hmac": os.environ.get("XHS_HMAC", ""),
        "device_id": os.environ.get("XHS_DEVICE_ID", ""),
        "gid": os.environ.get("XHS_GID", ""),
        "id_token": os.environ.get("XHS_ID_TOKEN", ""),
    }
    if not all(d.values()) and os.path.isfile(CREDS_FILE):
        try:
            with open(CREDS_FILE, encoding="utf-8") as f:
                local = json.load(f)
            for k in d:
                if not d[k] and local.get(k):
                    d[k] = str(local[k])
        except (OSError, ValueError):
            pass
    return d


def available():
    """凭据齐不齐。sid / hmac / device_id / gid 四个是硬要求。"""
    c = _creds()
    return all(c[k] for k in ("sid", "hmac", "device_id", "gid"))


def _sign_input(path, common, platform, payload):
    return path + common + "0" + platform + "" + payload


def fetch(page_id, timeout=15):
    """抓一个主题 -> (dict, None) 或 (None, 失败原因)。"""
    c = _creds()
    if not available():
        return None, "无凭据"
    try:
        from shield_sdk import GlobalData, get_shield
    except Exception as e:
        return None, "shield 不可用(%s: %s)" % (type(e).__name__, str(e)[:40])

    path = API.split("edith.xiaohongshu.com", 1)[1]
    body = {"page_id": str(page_id)}
    payload = json.dumps(body, separators=(",", ":"), ensure_ascii=False)
    common = TPL.format(gid=c["gid"], did=c["device_id"], sid=c["sid"],
                        id_token=c["id_token"], ts=int(time.time()))
    platform = "platform=android&build=%s&deviceId=%s" % (BUILD, c["device_id"])

    GlobalData.build_id = BUILD
    GlobalData.device_id = c["device_id"]
    GlobalData.hmac = c["hmac"]
    try:
        shield = str(get_shield(_sign_input(path, common, platform, payload)))
    except Exception as e:
        return None, "签名失败(%s)" % type(e).__name__

    headers = {
        "User-Agent": UA,
        "shield": shield,
        "xy-common-params": common,
        "xy-platform-info": platform,
        "xy-direction": "0",
        "x-device-id": c["device_id"],
        "x-app-version": VERSION,
        "x-legacy-did": c["device_id"],
        "x-mini-gid": c["gid"],
        "Content-Type": "application/json;charset=UTF-8",
        "referer": "https://app.xhs.cn/",
    }
    req = urllib.request.Request(API, data=payload.encode("utf-8"),
                                 headers=headers, method="POST")
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=timeout) as r:
            status, text = r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return None, "HTTP %d" % e.code
    except Exception as e:
        return None, type(e).__name__

    if status != 200:
        return None, "HTTP %d" % status
    try:
        d = json.loads(text)
    except ValueError:
        return None, "非 JSON"
    if d.get("code") == -100:
        # 会话过期：这不是「抓取失败」，要让人一眼看到该换 sid 了
        return None, "会话过期(-100)"
    if not d.get("success"):
        return None, "code=%s" % d.get("code")
    pi = ((d.get("data") or {}).get("page_info")) or {}
    v = pi.get("discuss_comment_num")
    if not isinstance(v, int) or v <= 0:
        return None, "无 discuss_comment_num"
    return {
        "discuss": v,
        "discuss_num": pi.get("discussNum"),      # 笔记数
        "view_num": pi.get("viewNum"),            # 浏览量
        "official": pi.get("name") or "",
    }, None


def human(n):
    """27291760 -> '2729万'；137451869 -> '1.37亿'。只用于展示。"""
    if n >= 100000000:
        return "%.2f亿" % (n / 100000000.0)
    if n >= 10000:
        return "%d万" % (n // 10000)
    return str(n)


def load_topics():
    path = os.path.join(HERE, "xhs_topics.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    out, seen = [], set()
    for t in data:
        pid = str(t.get("page_id") or "").strip()
        if pid and pid not in seen:
            seen.add(pid)
            out.append((str(t.get("name") or pid), pid))
    return out


def main():
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true", help="验证凭据是否可用")
    ap.add_argument("--probe", help="只抓一个 page_id")
    ap.add_argument("--topics", action="store_true", help="抓全部主题")
    ap.add_argument("--out", default="xhs_topic_discuss_app.json")
    args = ap.parse_args()

    c = _creds()
    print("凭据：sid=%s hmac=%s device=%s gid=%s id_token=%s" % (
        "有" if c["sid"] else "无", "有" if c["hmac"] else "无",
        "有" if c["device_id"] else "无", "有" if c["gid"] else "无",
        "有" if c["id_token"] else "无"))
    if not available():
        print("凭据不全，无法走 App 网关（H5 兜底已于 2026-11-07 移除）")
        return 1

    if args.check or args.probe:
        pid = args.probe or (load_topics() or [("", "")])[0][1]
        if not pid:
            print("没有 page_id 可测")
            return 1
        got, err = fetch(pid)
        if got is None:
            print("失败：%s" % err)
            return 1
        print("成功：discuss=%s (%s) 笔记=%s 浏览=%s 官方名=%s" % (
            "{:,}".format(got["discuss"]), human(got["discuss"]),
            got["discuss_num"], got["view_num"], got["official"]))
        return 0

    if not args.topics:
        print("用法：--check / --probe <page_id> / --topics")
        return 0

    topics = load_topics()
    now, rows, fails = int(time.time()), [], []
    t0 = time.time()
    for i, (name, pid) in enumerate(topics, 1):
        got, err = fetch(pid)
        if got is None:
            fails.append((name, err))
            print("[%d/%d] %-10s -> 失败(%s)" % (i, len(topics), name, err))
            if err and "会话过期" in err:
                print("★ 会话已过期，需要重新登录并 re-dump 凭据（见 README）")
                break
        else:
            rows.append({"name": name, "page_id": pid, "discuss": got["discuss"],
                         "discuss_text": human(got["discuss"]), "precision": 1,
                         "capped": False, "official": got["official"],
                         "discuss_num": got["discuss_num"], "view_num": got["view_num"],
                         "source": "自建·App 网关（登录态，精确到个位）", "at": now})
            print("[%d/%d] %-10s -> %14s" % (i, len(topics), name,
                                             "{:,}".format(got["discuss"])))
        time.sleep(0.45)

    print("\n成功 %d/%d，耗时 %ds" % (len(rows), len(topics), int(time.time() - t0)))
    if rows:
        with open(os.path.join(HERE, args.out), "w", encoding="utf-8", newline="\n") as f:
            json.dump({"when": now, "source": "app_topic_info", "rows": rows},
                      f, ensure_ascii=False, indent=1)
        print("写入 %s" % args.out)
    return 0 if not fails else 2


if __name__ == "__main__":
    sys.exit(main())
