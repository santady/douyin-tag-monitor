#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每周一自动发豆瓣：上周一 0 点 → 本周一 0 点的女明星/男明星周分类图。

跑在 Gitee Go（.workflow/douban-weekly.yml，每周一 00:10 定时触发）：
GitHub 那边 0 点轮只出 24 小时口径的图，周图（窗口 = 上周一 0 点 → 本周一 0 点）
没人出 —— 所以这条流水线自己在 Gitee 上现画现发：

    1. 代码从代码仓干净检出（流水线就挂在 yosomite/douyin-tag-monitor 上）；
       快照由 GitHub 的 gitee-data.yml 每小时推到**同仓 data 分支**，本脚本
       WEEK_DATA_REF=data 时从那儿取（约 1MB，一次 fetch）——同仓免密，
       不依赖跨仓权限；快照没到就轮询，最多等 --wait-min 分钟；
    2. combine_charts 按整周窗口现画两张分类图；
    3. 发到 3 个小组（帖子 = 女明星 + 男明星，女在前，女明星图先传）。

为什么不沿用 douban_daily.py 的就绪判定：那边认的是「今天 0 点后提交的
combined_女明星.png」（24 小时口径的图），周图的文件名带窗口标记、提交时间
也永远对不上 —— 口径完全不同，硬套只会互相绊脚。发帖部分的机械（判重、
风控即停、验证码、上传间隔）全部复用 douban_daily 的实现，这里只决定「发什么」。

时间口径（2026-11-30 用户定）：
    窗口 = 最近一个周一 00:00（终点）往前 7 天。周一 0 点后的任何时刻跑，
    终点都是本周一 00:00，也就是刚结束的那一周 —— 周二补跑、周日补跑算出来
    还是同一周（手动补发不用挑日子）。

判重与安全（与每日版同一套纪律，2026-11-10 踩出来的）：
    · 发之前读「我发布的」+ 小组页，标题已在页面上就跳过；
    · Blocked / Captcha / 403 一律立即停手，越撞越脏；
    · 本机默认拒发（douban_cookie.txt 刹车，--allow-local 放行）；
    · 只在周一真跑（cron 也是周一），其他日子秒退，--force 才放行。

退出码：
    0  发完（或早就发过，跳过）
    1  有小组没发成
    2  缺配置 / 周图没画出来
    4  Cookie 失效
    6  数据等到超时（0 点轮没来）

用法：
    python douban_weekly.py --dry-run     # 只打印计划，不联网（本地/CI 都能跑）
    python douban_weekly.py               # 云端：等数据 → 现画周图 → 发 3 个小组
    python douban_weekly.py --force       # 非周一补跑刚结束的那一周
"""
import argparse
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import alert                                     # noqa: E402  失败推企业微信
import douban as db                              # noqa: E402  Cookie/登录态/常量
import douban_daily as daily                     # noqa: E402  发帖机械全在那边
from douban_daily import (do_posts, fmt_ts, git_sync, newest_snapshot,  # noqa: E402
                          published_counts, HISTORY, HISTORY_XHS)

# 周帖标题：日期区间 + 「部分明星dsp平台 / note平台增长」（2026-11-30 用户定，
# 斜杠两边留空格；图上的标题只写「11.23-11.29 增长」）。要改口径就动这一行。
WEEK_TPL = "{md} 部分明星dsp平台 / note平台增长"

# 0 点轮的快照打在 00:00–00:01；万一哪天漂到周日 23:5x，拿它当终点差一小时，
# 比整周干等强 —— 所以终点比对留 30 分钟余量。
END_SLACK = 1800

# 流水线跑在代码仓（yosomite/douyin-tag-monitor）上，快照不在代码仓 main 里：
# GitHub 的 gitee-data.yml 每小时把两份快照推到**同仓的 data 分支**（与数据仓
# 同源、但构建机免密可取）。设 WEEK_DATA_REF=data 即走这条；不设则沿用
# git_sync（旧路径：快照就在 main 里）。
DATA_REF = os.environ.get("WEEK_DATA_REF", "").strip()

# 2026-11-30 补的路：Gitee 构建镜像里没有 git（fetch 一直失败、白等 40 分钟），
# 改成直接用 URL 下载 —— GitHub 公开镜像 santady/pulse-atlas-data#mirror 的
# 快照，免密、不依赖构建机的 git 和任何仓权限。按 DATA_FILES 的顺序给地址。
#
# 2026-11-30 二期：补上 xhs_topic_discuss.json.gz（App 讨论轮次）。缺了它，
# note_metric.app_series() 是空的 → 周图note平台列整列退回「笔记」（11-30 首发
# 周帖就是这么错的：本机预览是讨论数，CI 里画出来全是笔记数）。
DATA_URL = os.environ.get("WEEK_DATA_URL", "").strip()
DATA_FILES = ("history.json.gz", "xhs_history.json.gz", "xhs_topic_discuss.json.gz")


def _jsdelivr(url):
    """raw.githubusercontent.com/<owner>/<repo>/<ref>/<path> → jsDelivr 镜像。

    2026-12-07：Gitee 构建机连 raw.githubusercontent.com 常常超时，一旦
    xhs_topic_discuss.json.gz 没下来，周图note平台整列就退回「笔记」——用户
    看到的就是「豆瓣帖图里note平台显示笔记数」。给同一份公开仓配个国内 CDN
    兜底，两个地址都试，谁先下到用谁。
    """
    m = re.match(r"https?://raw\.githubusercontent\.com/([^/]+)/([^/]+)/([^/]+)/(.+)$",
                 (url or "").strip())
    if not m:
        return None
    owner, repo, ref, path = m.groups()
    return "https://cdn.jsdelivr.net/gh/%s/%s@%s/%s" % (owner, repo, ref, path)


def pull_data_url(urls=None):
    """按 URL 直接下两份快照（公开镜像，免密）。返回 (ok, err)"""
    import gzip
    import urllib.request

    raw = (urls or DATA_URL).strip()
    if not raw:
        return False, "没设 WEEK_DATA_URL"
    parts = [u.strip() for u in raw.split(",") if u.strip()]
    if len(parts) != len(DATA_FILES):
        return False, "WEEK_DATA_URL 要 %d 个地址，实际 %d 个" % (len(DATA_FILES), len(parts))
    for name, part in zip(DATA_FILES, parts):
        cands = [u.strip() for u in part.split("|") if u.strip()]
        for u in list(cands):
            mirror = _jsdelivr(u)
            if mirror and mirror not in cands:
                cands.append(mirror)
        data = None
        errs = []
        for url in cands:
            try:
                req = urllib.request.Request(url, headers={"User-Agent": "douban-weekly/1.0"})
                with urllib.request.urlopen(req, timeout=90) as resp:
                    data = resp.read()
            except Exception as exc:              # noqa: BLE001  换下一个地址再试
                errs.append("%s: %s" % (url.split("/")[2], str(exc)[:80]))
                data = None
                continue
            if len(data) < 10000:
                errs.append("%s: 只有 %d 字节" % (url.split("/")[2], len(data)))
                data = None
                continue
            try:
                gzip.decompress(data)
            except Exception as exc:              # noqa: BLE001  坏包也换下一个
                errs.append("%s: 坏 gzip %s" % (url.split("/")[2], str(exc)[:60]))
                data = None
                continue
            break
        if data is None:
            return False, "下载 %s 失败（%s）" % (name, "；".join(errs)[:240])
        with open(os.path.join(HERE, name), "wb") as fh:
            fh.write(data)
    return True, ""


def pull_data_branch(ref=None):
    """从同仓数据分支取两份快照（约 1MB，一次 fetch 就够）

    为什么不用 git_sync：代码仓的 main 早已不放数据（2026-11-27 拆到数据仓），
    reset --hard origin/main 永远刷不出新快照；data 分支是本仓的，构建机的
    git 凭据天然可用，不用给流水线配任何跨仓密钥。
    """
    ref = (ref or DATA_REF).strip()
    if not ref:
        return False, "没设 WEEK_DATA_REF"
    r = subprocess.run(["git", "fetch", "--depth", "1", "origin", ref],
                       cwd=HERE, capture_output=True, text=True, timeout=180)
    if r.returncode != 0:
        return False, "git fetch origin %s 失败：%s" % (ref, (r.stderr or "").strip()[:160])
    for name in DATA_FILES:
        out_path = os.path.join(HERE, name)
        with open(out_path, "wb") as fh:
            r = subprocess.run(["git", "show", "FETCH_HEAD:%s" % name],
                               cwd=HERE, stdout=fh, stderr=subprocess.PIPE, timeout=180)
        if r.returncode != 0 or os.path.getsize(out_path) == 0:
            return False, "取 %s 失败：%s" % (
                name, (r.stderr or b"").decode("utf-8", "replace").strip()[:160])
    return True, ""


def sync_week_data():
    """刷一次快照来源：URL 直下 > 同仓 data 分支 > 旧 git_sync

    2026-11-30：Gitee 构建镜像里没有 git，data 分支那一路在云端必失败，
    URL 才是主路；data 分支留给有 git 的环境（比如本机手动补发）。
    """
    errs = []
    if DATA_URL:
        ok, err = pull_data_url()
        if ok:
            return True, ""
        errs.append(err)
    if DATA_REF:
        ok, err = pull_data_branch()
        if ok:
            return True, ""
        errs.append(err)
    if not errs:
        return git_sync()
    return False, "；".join(errs)


def week_window(now=None):
    """（起点 ts, 终点 ts, 「11.23-11.29」标签）：终点 = 最近一个周一 00:00

    周一当天终点就是今天 0 点（窗口 = 上一整周）；周二以后终点还是刚过去的
    那个周一 0 点 —— 任何一天补跑，算的都是同一周。
    """
    now = now or db.cst_now()
    d = now.replace(hour=0, minute=0, second=0, microsecond=0)
    end = d - timedelta(days=d.weekday())        # Monday=0 → 本周一 00:00
    start = end - timedelta(days=7)
    span = "%s-%s" % (start.strftime("%m.%d"),
                      (end - timedelta(seconds=1)).strftime("%m.%d"))
    return int(start.timestamp()), int(end.timestamp()), span


def newest_discuss_round():
    """xhs_topic_discuss.json.gz 里最新的 App 讨论轮时间戳（没有就 0）"""
    path = os.path.join(HERE, "xhs_topic_discuss.json.gz")
    if not os.path.isfile(path):
        return 0
    try:
        import gzip
        import json
        with gzip.open(path, "rb") as fh:
            data = json.loads(fh.read().decode("utf-8"))
        return max((int(k) for k in data if str(k).isdigit()), default=0)
    except Exception:                             # noqa: BLE001
        return 0


def week_ready(end_ts):
    """0 点那轮的数据到齐了吗？返回 (是否, dsp平台最新 ts, note平台最新 ts)

    2026-12-07：除了dsp平台 / note平台 history，还要求 App 讨论轮次也到终点——
    少了 note_topic_discuss，周图的note平台列会整列退回「笔记」，与其发出一张
    口径错的图，不如继续等（超时走 exit 6 告警）。
    """
    floor = end_ts - END_SLACK
    dy = newest_snapshot(HISTORY)
    xhs = newest_snapshot(HISTORY_XHS)
    dis = newest_discuss_round()
    return (dy >= floor and xhs >= floor and dis >= floor), dy, xhs


def wait_week_data(end_ts, wait_min):
    """轮询等快照更新（同仓 data 分支或 git 镜像）。返回 (就绪?, dsp平台最新 ts, note平台最新 ts)"""
    deadline = time.time() + max(0.0, wait_min) * 60
    attempt = 0
    while True:
        attempt += 1
        ok, err = sync_week_data()
        if not ok:
            print("   %s" % err)
        ready, dy, xhs = week_ready(end_ts)
        if ready:
            print("   数据到齐（第 %d 次检查）：dsp平台 %s / note平台 %s"
                  % (attempt, fmt_ts(dy), fmt_ts(xhs)))
            return True, dy, xhs
        if time.time() >= deadline:
            return False, dy, xhs
        left = (deadline - time.time()) / 60.0
        print("   第 %d 次检查：0 点轮数据还没到（dsp平台 %s / note平台 %s）"
              "—— 60 秒后再看（还剩 %.0f 分钟）" % (attempt, fmt_ts(dy), fmt_ts(xhs), left))
        time.sleep(60)


def make_week_charts(start_ts, end_ts):
    """按整周窗口现画两张分类图（GitHub 0 点轮只出 24 小时口径的图）

    只画这两个分类：豆瓣周帖就发这两张；别把其他分类也画了，白占构建时长。
    """
    import combine_charts
    import note_metric
    # 2026-12-07：讨论轮次没下到就别画——否则整列静默退回「笔记」，发出去
    # 就是一张口径错的图（用户看到的是「note平台讨论量变成笔记数」）。
    if not note_metric.app_series():
        raise RuntimeError("App 讨论轮次为空（xhs_topic_discuss.json.gz 没下到），"
                           "拒绝画成全是「笔记」的周图")
    fmt = "%Y-%m-%d %H:%M"
    s = datetime.fromtimestamp(start_ts, db.CST).strftime(fmt)
    e = datetime.fromtimestamp(end_ts, db.CST).strftime(fmt)
    paths = []
    for cat in ("女明星", "男明星"):
        got = combine_charts.build(only=cat, start=s, end=e)
        if not got:
            raise RuntimeError("%s 周图没画出来（快照缺失 / 字体 / note平台模块？）" % cat)
        paths.append(got[0])
        print("   已画 %s" % os.path.basename(got[0]))
    return paths


def dry_run():
    """不联网：把这次会发什么算出来给人看"""
    start_ts, end_ts, span = week_window()
    ready, dy, xhs = week_ready(end_ts)
    print("现在        :", db.cst_now().strftime("%Y-%m-%d %H:%M"), "（北京时间）")
    print("窗口        :", span,
          "（%s → %s）" % (fmt_ts(start_ts), fmt_ts(end_ts)))
    print("0 点轮数据  :", "已到（dsp平台 %s / note平台 %s）" % (fmt_ts(dy), fmt_ts(xhs))
          if ready else "未到（dsp平台 %s / note平台 %s）" % (fmt_ts(dy), fmt_ts(xhs)))
    print("周图        : 流水线内现画（女明星 + 男明星，文件名带窗口标记）")
    gids = db.parse_groups(db.group_raw() or daily.GROUPS_DEFAULT)
    print("小组        :", "、".join(gids) if gids else "（未配置）")
    print("Cookie      :", "已配置（%d 字符）" % len(db._cookie()) if db._cookie()
          else "未配置")
    print("\n[%s] %s" % ("part1", WEEK_TPL.format(md=span)))
    print("\n（dry-run：没有联网，也没有发帖）")
    return 0


def main():
    ap = argparse.ArgumentParser(description="每周一自动发豆瓣（Gitee Go）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不联网")
    ap.add_argument("--wait-min", type=float, default=40.0,
                    help="最多等多少分钟数据镜像过来（默认 40：cron 00:10 起跑，"
                         "0 点轮镜像一般 00:01 就落地，留足晚点余量）")
    ap.add_argument("--ignore-posted", action="store_true",
                    help="忽略「页面上已有同标题」的判重（测试/重发用）")
    ap.add_argument("--allow-local", action="store_true",
                    help="允许在本机真发（默认拒绝，理由同每日版：2026-11-02 异地登录）")
    ap.add_argument("--force", action="store_true",
                    help="跳过「只在周一」的闸（非周一补发刚结束的那一周）")
    args = ap.parse_args()

    if args.dry_run or os.environ.get("DOUBAN_DRY") == "1":
        return dry_run()

    start_ts, end_ts, span = week_window()
    now = db.cst_now()

    # 只在周一真跑（与每日版「只发 0 点那一轮」同一个思路：半夜窗口之外
    # 别去豆瓣读页面白送请求；补发走 --force，且窗口还是刚结束的那周）
    if not args.force and now.weekday() != 0:
        print("今天不是周一（%s），不是周帖的日子 —— 秒退。（补发加 --force）"
              % now.strftime("%Y-%m-%d %A"))
        return 0

    if os.path.isfile(os.path.join(HERE, "douban_cookie.txt")) and not args.allow_local:
        print("!! 检测到本机的 douban_cookie.txt，默认不在本机真发。")
        print("   只想看会发什么：python douban_weekly.py --dry-run")
        print("   确实要本机发（比如 Gitee 那边停用）：加 --allow-local")
        return 2

    cookie = db._cookie()
    gids = db.parse_groups(db.group_raw() or daily.GROUPS_DEFAULT)
    if not cookie:
        print("!! 缺少 DOUBAN_COOKIE（本地放 douban_cookie.txt，Gitee 流水线里配环境变量）")
        return 2
    if not gids:
        print("!! 缺少小组 ID（DOUBAN_GROUP 或 douban_group.txt）")
        return 2

    print("==== 豆瓣周帖自动发帖 %s ====" % db.cst_now().strftime("%Y-%m-%d %H:%M"))
    print("窗口：%s（%s → %s）" % (span, fmt_ts(start_ts), fmt_ts(end_ts)))
    print("小组：%s | 数据最多等 %.0f 分钟" % ("、".join(gids), args.wait_min))

    # 登录态先探一次（与每日版同理由：Cookie 死了别再去开发帖页）
    logged, who = db.whoami(cookie)
    if logged is False:
        msg = ("【豆瓣周帖失败】Cookie 已失效（未登录），%s 的周帖没发。\n"
               "处理：浏览器重新登录豆瓣 → 复制完整 Cookie → 更新 Gitee 流水线里的 "
               "DOUBAN_COOKIE。" % span)
        print("!! " + msg)
        alert.notify(msg, "豆瓣周帖失败")
        return 4
    if logged is None:
        print("   登录态查不到（%s），继续往下试" % who)
    else:
        print("登录态：已登录 %s" % (who or "(未取到昵称)"))

    ok_data, dy, xhs = wait_week_data(end_ts, args.wait_min)
    if not ok_data:
        print("\n!! 0 点那轮的数据等到超时还没镜像过来（dsp平台 %s / note平台 %s）"
              % (fmt_ts(dy), fmt_ts(xhs)))
        alert.notify("【豆瓣周帖失败】%s 的数据等到超时还没到（dsp平台最新 %s / note平台最新 %s），"
                     "本周周帖没发。检查 GitHub 0 点轮采集与镜像。"
                     % (span, fmt_ts(dy), fmt_ts(xhs)), "豆瓣周帖失败")
        return 6

    try:
        charts = make_week_charts(start_ts, end_ts)
    except Exception as e:                       # noqa: BLE001
        print("!! %s: %s" % (type(e).__name__, str(e)[:200]))
        alert.notify("【豆瓣周帖失败】%s 的周图没画出来：%s: %s"
                     % (span, type(e).__name__, str(e)[:160]), "豆瓣周帖失败")
        return 2

    plan = [("part1", WEEK_TPL,
             [("女明星", charts[0]), ("男明星", charts[1])])]
    titles = [tpl.format(md=span) for _, tpl, _ in plan]

    # 快路径（与每日版同源）：1 次请求看「我发布的」，这周的帖齐了就收工
    if not args.ignore_posted:
        counts = published_counts(cookie, titles)
        if counts:
            short = [t for t in titles if counts.get(t, 0) < len(gids)]
            if not short:
                print("「我发布的」里 %s 的标题各有 %d 份 —— 本周已发过，跳过。"
                      % (span, len(gids)))
                return 0
            print("「我发布的」份数：%s（不够 %d 份的逐组再确认）"
                  % ("、".join("%s ×%d" % (t, counts.get(t, 0)) for t in titles),
                     len(gids)))

    ok_n, skipped, failed = do_posts(gids, cookie, span, args.ignore_posted,
                                     plan=plan)

    total = len(gids) * len(plan)
    print("\n===== 结果 =====")
    print("新发 %d 条，跳过 %d 条（页面上已有），失败 %d 条；共 %d 组 × %d 帖，窗口 %s"
          % (ok_n, skipped, len(failed), len(gids), len(plan), span))
    for key, gid, err in failed:
        print("  失败 %s 小组 %s：%s" % (key, gid, err))
    if failed:
        lines = "\n".join("· %s / 小组 %s：%s" % (k, g, e) for k, g, e in failed)
        alert.notify("【豆瓣周帖失败】%s 的周帖有 %d 个小组没发成（共 %d 个）：\n%s\n"
                     "日志：Gitee Go → douban-weekly 流水线。手动补跑：网页「运行流水线」"
                     "或本机 --allow-local --force。"
                     % (span, len(failed), total, lines), "豆瓣周帖失败")
        return 1
    if skipped and not ok_n:
        print("本周这个帖子早就发过了，什么也没做。")
    else:
        print("发完。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
