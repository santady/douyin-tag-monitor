#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""note平台主题「讨论数」（App 口径，参与人数）定期采集 —— App 网关，精确到个位。

数据源只有一个：App 网关（单主题取数见 note_app_topic.py）——

    POST https://edith.xiaohongshu.com/api/sns/v5/topic/page/topic_info
    → data.page_info.discuss_comment_num      精确到个位、不封顶

它和网页端 `web_api/sns/v3/page/topic` 的 `discuss_num`（笔记数）是两个口径：
  · 网页 discuss_num      = 笔记数，含义不同
  · App  discuss_comment  = 参与讨论人数，本脚本抓的就是它

**H5 兜底已移除（2026-11-07）**：早先走过「主题分享 H5 页」的万精度方案，
App 网关稳定后它就没有存在价值了——匿名配额、封顶沿用、跟随跳转校验那一整套
都是为它服务的。现在 App 网关是唯一数据源：凭据缺失/过期/出错 = 本轮断流，
写 `xhs_discuss_status.json` 告警，**绝不降级、绝不拿笔记数冒充**。
断流时还会通过主采集那套推送渠道（企业微信 / PushPlus / Telegram / webhook）
主动发一条消息，且只在**状态翻转**时发，不会每小时刷屏。

用法：
    python note_topic_discuss.py                    # 抓一轮（距上轮 <45 分钟自动跳过）
    python note_topic_discuss.py --force           # 忽略间隔，立即抓
    python note_topic_discuss.py --probe <page_id> # 只抓一个，打印解析结果
    python note_topic_discuss.py --limit 5         # 只抓前 5 个（联调用）

产物：xhs_topic_discuss.json.gz = { "<unix_ts>": [ {name, page_id, discuss,
       discuss_text, precision, capped, official, source, at}, ... ], ... }
（历史里可能还有 H5 时代的旧行：precision=10000 / capped=True，下游
note_metric 一律跳过，15 天后自然滚出 KEEP_ROUNDS 窗口。）
"""
import argparse
import gzip
import json
import os
import sys
import time

import note_metric

HERE = os.path.dirname(os.path.abspath(__file__))
# 2026-11-09 起改 gzip：明文 1.7MB 且每小时增长（保留 720 轮），压缩后约 1/10。
# 旧明文文件仍可读（迁移期兼容），首次成功写入后就不会再产生明文。
OUT = os.path.join(HERE, "xhs_topic_discuss.json.gz")
LEGACY = os.path.join(HERE, "xhs_topic_discuss.json")
TOPICS = os.path.join(HERE, "xhs_topics.json")
STATUS = os.path.join(HERE, "xhs_discuss_status.json")

# App 网关数据源。模块加载失败（缺 _shield/shield_sdk.py 或依赖）= 没有数据源，
# 直接告警退出 —— 不存在降级路径。
try:
    import note_app_topic as app_topic
except Exception:                                    # noqa: BLE001
    app_topic = None

# 单轮墙钟预算（秒）：workflow 的 job 是 15 分钟硬超时，超时会连**数据提交步骤**
# 一起砍掉 —— 主采集刚写好的快照也一起丢。App 网关正常一轮 40~90 秒用不满，
# 这是网关大面积卡死（风控/网络抖动）时的保险丝。
ROUND_BUDGET = 300
MIN_GAP = 45 * 60     # 2026-11-07 起与主采集同频：每小时一轮。45 分钟只是防抖闸，
                      # 容忍单轮几分钟的耗时抖动（App 网关一轮约 40~90 秒，绰绰有余）
KEEP_ROUNDS = 360     # 每小时一轮 → 360 轮 = 15 天历史；7d 增量与 7d 环比都要够


def load_topics():
    """xhs_topics.json → [(name, page_id)]，按 page_id 去重"""
    try:
        with open(TOPICS, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    out, seen = [], set()
    for t in data:
        pid = str(t.get("page_id") or "").strip()
        if not pid or pid in seen:
            continue
        seen.add(pid)
        out.append((str(t.get("name") or pid), pid))
    return out


def _load_file(path):
    """按扩展名读明文或 gzip；返回 dict。"""
    if path.endswith(".gz"):
        with gzip.open(path, "rt", encoding="utf-8") as f:
            return json.load(f)
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def read_history():
    """读历史（优先 gz，兼容旧明文）。损坏时改名 .bad 并中止 —— 拿空 dict 往下走
    会把历史覆盖成只剩本轮，讨论数断流的同时连历史一起清零。"""
    for path in (OUT, LEGACY):
        if not os.path.isfile(path):
            continue
        try:
            d = _load_file(path)
            if isinstance(d, dict):
                return d
            raise ValueError("顶层不是对象")
        except (OSError, ValueError, EOFError) as e:
            bad = path + ".bad-%d" % int(time.time())
            try:
                os.rename(path, bad)
            except OSError:
                bad = path + "（改名失败）"
            raise SystemExit("!! %s 损坏（%r），已改名 %s；本轮中止以保护历史" % (path, e, bad))
    return {}


def last_round_ts(hist):
    try:
        return max(int(k) for k in hist)
    except (ValueError, TypeError):
        return 0


# 与 note_metric.read_status 原来各有一份相同实现，STATUS 指向同一个文件；
# 收在 note_metric（报表与控制台也用它），这里只留名字给 _write_status 用。
_read_status = note_metric.read_status


def _write_status(ok, source, reason, at):
    """记录本轮讨论数数据源是否可用，返回**上一轮**的状态（用来判断要不要告警）。
    App 网关是唯一数据源，source 只有 app / app_failed 两种；ok=False 就是断流，
    报表抬头与控制台都会标出来。"""
    prev = _read_status()
    try:
        with open(STATUS, "w", encoding="utf-8", newline="\n") as f:
            json.dump({"ok": bool(ok), "source": source, "reason": reason, "at": at},
                      f, ensure_ascii=False, indent=1)
    except OSError:
        pass
    return prev


def _fail(why, now):
    """本轮断流的统一出口：写状态 + 推送一次。

    讨论数凭据是唯一数据源、**不会自愈**，所以**立即推送**（min_fail_hours=0），
    不套用主采集那套「持续 1 小时才报」的延迟——凭据过期越早知道越好。
    重复推送由 alert.flip 的翻转去重负责（断流会每轮都失败，不重复刷屏）。"""
    _write_status(False, "app_failed", why, now)
    import alert
    alert.flip("xhs_discuss", False,
               "%s\n处理：重新登录后 re-dump 凭据并更新 GitHub Secrets（见 README）。" % why,
               min_fail_hours=0)


def _collect_app(topics, now, verbose=False, deadline=None):
    """走 App 网关抓一轮，返回 (rows, 失败名列表, 错误统计, 是否会话过期)。

    会话过期会单独提示 —— 那不是抓取失败，是凭据该换了，混淆在一起
    会让人以为是网络问题。
    """
    rows, failed, errors = [], [], {}
    expired = False
    for i, (name, pid) in enumerate(topics, 1):
        if deadline and time.time() > deadline:
            print("App 网关预算用完，剩余 %d 个主题本轮放弃" % (len(topics) - i + 1))
            break
        got, err = app_topic.fetch(pid)
        if got is None:
            failed.append(name)
            errors[err] = errors.get(err, 0) + 1
            if verbose or i <= 3:
                print("[%d/%d] %-10s -> 失败(%s)" % (i, len(topics), name, err))
            if err and "会话过期" in err:
                print("★ App 会话已过期：需要重新登录并 re-dump 凭据（见 README），"
                      "余下主题本轮放弃")
                expired = True
                break
        else:
            rows.append({
                "name": name, "page_id": pid,
                "discuss": got["discuss"],
                "discuss_text": app_topic.human(got["discuss"]),
                "precision": 1,
                "capped": False,
                "official": got["official"],
                "discuss_num": got["discuss_num"],
                "view_num": got["view_num"],
                "source": "自建·App 网关（登录态，精确到个位）",
                "at": now,
            })
            if verbose:
                print("[%d/%d] %-10s -> %14s" % (i, len(topics), name,
                                                 "{:,}".format(got["discuss"])))
        time.sleep(0.45)
    return rows, failed, errors, expired


def _fail_block(why):
    print("=" * 62)
    print("★ 警告：讨论数断流（App 网关是唯一数据源，H5 兜底已于 2026-11-07 移除）")
    print("  原因：%s" % why)
    print("  处理：重新登录后 re-dump 凭据并更新 GitHub Secrets（见 README）")
    print("=" * 62)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--probe", help="只抓一个 page_id，打印解析结果")
    ap.add_argument("--limit", type=int, default=0, help="只抓前 N 个主题")
    ap.add_argument("--force", action="store_true", help="忽略间隔，立即抓")
    ap.add_argument("--verbose", action="store_true", help="逐个打印失败原因")
    ap.add_argument("--out", default=OUT)
    args = ap.parse_args()

    topics = load_topics()
    if not topics:
        print("没有主题（xhs_topics.json 为空）")
        return 0
    if args.probe:
        topics = [(args.probe, args.probe)]
    elif args.limit:
        topics = topics[:args.limit]

    hist = {} if (args.probe or args.limit) else read_history()
    if not args.force and not (args.probe or args.limit):
        prev = last_round_ts(hist)
        if prev and time.time() - prev < MIN_GAP:
            print("距上轮 %.0f 分钟 < %d 分钟，跳过（--force 可强制）"
                  % ((time.time() - prev) / 60, MIN_GAP / 60))
            return 0

    now = int(time.time())

    if app_topic is None:
        _fail_block("note_app_topic 模块不可用（缺 _shield/shield_sdk.py 或依赖）")
        _fail("note_app_topic 模块不可用（缺 _shield/shield_sdk.py 或依赖）", now)
        return 1
    if not app_topic.available():
        _fail_block("凭据不全（XHS_SID / XHS_HMAC / XHS_DEVICE_ID / XHS_GID "
                    "或 ~/.xhs_app_creds.json）")
        _fail("App 网关凭据不全（XHS_SID / XHS_HMAC / XHS_DEVICE_ID / XHS_GID）", now)
        return 1

    app_rows, _fail_names, app_errs, expired = _collect_app(
        topics, now, args.verbose, time.time() + ROUND_BUDGET)

    if args.probe or args.limit:
        if app_rows:
            print("联调模式，不写文件（App 网关取到 %d/%d）" % (len(app_rows), len(topics)))
            return 0
        why = "；".join("%s×%d" % kv for kv in sorted(
            app_errs.items(), key=lambda kv: -kv[1])[:3]) or "未知"
        print("联调模式：App 网关没取到数据（%s）" % why)
        return 1

    # 会话过期 / 预算截断会造成「部分轮」：条数太少就整轮作废（上一轮完整数据
    # 还在），别让下游拿 4/71 条冒充最新轮、其余主题静默吃旧值。
    coverage = len(app_rows) / max(len(topics), 1)
    if app_rows and coverage >= 0.95:
        hist[str(now)] = app_rows
        for k in sorted(hist, key=lambda x: int(x))[:-KEEP_ROUNDS]:
            hist.pop(k, None)
        # 和 monitor.py / note_monitor.py 一样走 .tmp + os.replace：这个文件比两个
        # gzip 更大（800KB+ 纯文本）、写得更慢，进程被超时/取消杀掉留下半截 JSON
        # 时，下一轮 read_history 会把它改名 .bad 并中止，白断一轮。
        tmp = args.out + ".tmp"
        with gzip.open(tmp, "wt", encoding="utf-8", newline="\n") as f:
            json.dump(hist, f, ensure_ascii=False, separators=(",", ":"))
        os.replace(tmp, args.out)
        print("数据源：App 网关（精确到个位）")
        print("写入 %s：本轮 %d 条，累计 %d 轮" % (args.out, len(app_rows), len(hist)))
        _write_status(True, "app", "", now)
        import alert
        alert.flip("xhs_discuss", True,
                   "App 网关本轮取到 %d/%d 条。" % (len(app_rows), len(topics)))
        return 0

    if app_rows:
        why = ("会话中途过期/预算截断，仅 %d/%d 条（%.0f%%），整轮作废不落盘"
               % (len(app_rows), len(topics), coverage * 100))
    else:
        why = "；".join("%s×%d" % kv for kv in sorted(
            app_errs.items(), key=lambda kv: -kv[1])[:3]) or "未知"
    if expired:
        # 用户 2026-11-09 明确要求：凭据失败要一眼看出来，别混在「抓取失败」里
        why = "App 登录态已过期（-100），需要重新抓取凭据 —— %s" % why
    _fail_block(why)
    _fail(why, now)
    return 1


if __name__ == "__main__":
    sys.exit(main())
