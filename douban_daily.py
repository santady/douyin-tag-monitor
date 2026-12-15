#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""每日自动发帖：0 点那轮的图一就绪，就把两个帖子发到 3 个指定小组。

**跑在 Gitee Go，不放 GitHub Actions**：采集和出图在 GitHub（0 点那轮
`combine_charts.py --auto`），镜像到 Gitee 后本脚本才动手。
一份 dbcl2 可以跨几个 IP 使用（2026-11-14 用户确认），不必锁死单一环境；
但同一时段别让两个 IP 交替发帖 —— 2026-11-02 就是「机房 IP + 家宽 IP 交替」
被判异地登录、整份登录态作废。所以本机真发默认仍拦着（`--allow-local` 放行）。

发什么（2026-11-09 用户定）：
    帖子一  「11.9 部分明星douyin/xhs增长」      图：女明星 + 男明星（女在前）
    帖子二  「11.9 后会友期嘉宾douyin/xhs增长」  图：后会友期
    日期 = **数据采集日期的前一天**（10 号 0 点采的数据显示 11.9），格式 MM.D

暂停（2026-11-15 用户要求）：**「后会友期」那帖（part2）暂时不发**，只发帖子一。
    开关就是下面的 PAUSED 集合，恢复时把 "part2" 删掉即可 —— 就绪判定、
    「我发布的」快路径、dry-run、tools/check_posts.py 读的都是过滤后的 PLAN，
    别的什么都不用动。

为什么要「等图就绪」而不是死等某个时刻：
    0 点那轮采集完成 → 出图 → 提交 → 镜像到 Gitee，这几个步骤的时间不固定
    （跑完 40 秒到 3 分钟都见过），00:01 准点开跑时图往往还没到。
    与其猜时间，不如轮询 `git fetch`：看到「今天的图」就立刻发（用户 2026-11-09 定：
    图片生成好就发）。

用法：
    python douban_daily.py --dry-run        # 只打印计划，不联网、不发（本地/CI 都能跑）
    python douban_daily.py                  # 云端：等图就绪 → 发两个帖子
    python douban_daily.py --no-wait        # 不等，图不是今天的就退出 5
    python douban_daily.py --wait-min 30    # 最多等 30 分钟（默认 auto：0 点那轮等 4 分钟，
                                            #   其余轮次不等——4 分钟是为了赶在下一轮之前收尾，
                                            #   避免两轮同时判「图到了」各发一遍）
    python douban_daily.py --ignore-posted  # 忽略「今天已发」检查（测试/重发用）
    python douban_daily.py --gate           # 云端用：这轮提交没动合并图、又过了 6 点 → 秒退

云端触发（Gitee Go）：镜像每轮 push 触发一次（图更新即跑），外加每 2 小时的 cron 兜底。

退出码：
    0  两个帖子的 3 个小组都发完（或今天早就发过，跳过）
    1  有小组没发成
    2  缺配置（Cookie / 小组 / 图片）
    4  Cookie 失效
    5  数据或图还没就绪（没等）
    6  等超时（数据还没到）

去重（重复发帖是这里最贵的错，宁可漏发）：
    · 发之前先读小组首页，**标题已经在页面上就跳过**——云端每轮都是干净检出，
      本地 state 文件靠不住（2026-11-08 踩过这个坑）；
    · 发之后响应里没 tid 也不直接判失败，回头再看一眼页面：标题出现了就算成功
      （豆瓣静默成功过几次，判失败会导致下一轮重复发）。
"""
import argparse
import gzip
import html
import json
import os
import random
import subprocess
import sys
import time
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import alert                                     # noqa: E402  推送渠道复用 monitor.send
import captcha_ocr                               # noqa: E402  验证码本地打码（懒加载，平时零成本）
import douban as db                              # noqa: E402  发帖/上传/登录态全在那边
import gitchange                                 # noqa: E402  「这轮提交动了哪些图」

# douban_group.txt 里就是这三个（几个小组按顺序发，先写的先发）
GROUPS_DEFAULT = "735864,664827,751504"

# (帖子键, 标题模板, [(图标签, 文件名)])：顺序即帖内图片顺序
PLAN_ALL = [
    ("part1", "{md} 部分明星douyin/xhs增长",
     [("女明星", "combined_女明星.png"), ("男明星", "combined_男明星.png")]),
    ("part2", "{md} 会后友期嘉宾douyin/xhs增长",
     [("后会友期", "combined_后会友期.png")]),
]

# **暂时停发的帖子键**（2026-11-15 用户：后会友期豆瓣发帖暂停）。
# 恢复 = 把对应键从这里删掉，一行的事；PLAN / ALL_CHARTS 都是从这里过滤出来的，
# 所以暂停期间就绪判定不会再去等 combined_后会友期.png，part1 照点照发。
PAUSED = {"part2"}

PLAN = [p for p in PLAN_ALL if p[0] not in PAUSED]
ALL_CHARTS = [name for _, _, cs in PLAN for _, name in cs]
HISTORY = "history.json.gz"          # dsp平台快照（判断「今天这轮采到没有」）
HISTORY_XHS = "xhs_history.json.gz"  # note平台快照（只做日志诊断，不作为门槛）
STATE = os.path.join(HERE, "douban_daily_state.json")


# ---------------------------------------------------------------- 环境

def cst_start(now=None):
    """北京时间今天 0 点的 unix 时间戳 —— 「今天的数据/图」都以它为界"""
    now = now or db.cst_now()
    return int(now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp())


def _git(*args, timeout=180):
    """跑一条 git 命令，返回 (returncode, stdout, stderr)"""
    try:
        r = subprocess.run(["git"] + list(args), cwd=HERE, timeout=timeout,
                           capture_output=True, text=True)
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:                       # noqa: BLE001
        return 1, "", "%s: %s" % (type(e).__name__, e)


def git_sync():
    """把工作区刷到远端最新（Gitee 上的仓库每轮采集后被强推覆盖，图就在里面）

    每轮都是干净检出，本地不会有自己的改动要保护，所以 --hard 是安全的；
    真有人在这里改了东西，那也该被覆盖——这里只负责「拿到今天的图」。
    """
    rc, _, err = _git("fetch", "--quiet", "origin", "main")
    if rc != 0:
        return False, "git fetch 失败：%s" % (err[:160] or "未知原因")
    rc, _, err = _git("reset", "--hard", "origin/main")
    if rc != 0:
        return False, "git reset 失败：%s" % (err[:160] or "未知原因")
    return True, ""


def last_commit_ts(name):
    """某个文件最后一次被提交的 unix 时间（0 = 查不到/没提交过）

    为什么不用文件 mtime：云端 `git reset --hard` 会把 mtime 刷成「检出的那一刻」，
    三天前的图也会显示成刚刚更新——这正是 douban.py 里 check_fresh 注释说的坑。
    提交时间才是图本身的年龄。
    """
    rc, out, _ = _git("log", "-1", "--format=%ct", "--", name)
    return int(out) if rc == 0 and out.isdigit() else 0


def newest_snapshot(*names):
    """这些快照文件里最新的一个时间戳；读不到返回 0"""
    best = 0
    for name in names:
        path = os.path.join(HERE, name)
        if not os.path.isfile(path):
            continue
        try:
            if name.endswith(".gz"):
                with gzip.open(path, "rt", encoding="utf-8") as f:
                    hist = json.load(f)
            else:
                with open(path, encoding="utf-8") as f:
                    hist = json.load(f)
        except (OSError, ValueError):
            continue
        for points in (hist or {}).values():
            if not isinstance(points, list):
                continue
            for p in points:
                if (isinstance(p, (list, tuple)) and p
                        and isinstance(p[0], (int, float)) and p[0] > best):
                    best = p[0]
    return best


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, db.CST).strftime("%m-%d %H:%M") if ts else "—"


def fmt_label(ts):
    """标题里的日期 = 采集日期的前一天，11 月 10 日采的写成 11.9

    格式用户 2026-11-09 定：xx.x，月/日都不补零（11.9 而不是 11.09）。
    """
    d = datetime.fromtimestamp(ts, db.CST) - timedelta(days=1)
    return "%d.%d" % (d.month, d.day)


# ---------------------------------------------------------------- 就绪判定

def charts_of_today(start):
    """今天出的图才发。返回 (是否就绪, 还没更新的图名列表)"""
    stale = []
    for name in ALL_CHARTS:
        if not os.path.isfile(os.path.join(HERE, name)):
            stale.append(name)
        elif last_commit_ts(name) < start:
            stale.append(name)
    return (not stale), stale


def regen_charts():
    """数据和图对不上时自己画一遍（「抓取成功后先生成数据图片」的兜底）

    正常情况用不上：0 点那轮 GitHub 已经出过图并提交了。但那一轮的出图步骤
    要是失败（Pillow/字体/超时），今天的图就永远不会自己出现——本脚本干等到超时，
    然后一整天都不发帖。宁可在 Gitee 上重画一遍（需要 pillow，流水线里装了）。
    """
    print("   数据已经是今天的了，图还没更新：本地重出一遍…")
    try:
        import combine_charts
        paths = combine_charts.build()
    except Exception as e:                       # noqa: BLE001
        print("   !! 重出图失败：%s: %s" % (type(e).__name__, str(e)[:160]))
        return False
    print("   已重出 %d 张：%s" % (len(paths),
                                 "、".join(os.path.basename(p) for p in paths)))
    return bool(paths)


def readiness(allow_regen=True):
    """现在能发了吗？返回 (就绪?, 说明, 数据时间戳)

    门槛只有一条：**今天的图**。图的提交时间在今天 0 点之后，说明 0 点那轮
    采集 + 出图 + 提交都走完了，两个平台的数据自然也是今天的。
    """
    start = cst_start()
    ts = newest_snapshot(HISTORY, HISTORY_XHS)
    ok_charts, stale = charts_of_today(start)
    if ok_charts:
        return True, "图是今天的", ts or start
    if ts < start:
        # 什么都没到（0 点那轮还没跑完 / 镜像还没过来），等就行，别自己乱画
        return False, "0 点那轮的数据还没到（最新 %s）" % fmt_ts(ts), ts
    # 数据是今天的、图却没更新：自己画（0 点那轮出图步骤失败了）
    if allow_regen:
        if regen_charts():
            return True, "图由本脚本重出", ts
        return False, "图重出失败（缺 pillow / 字体？）：%s" % "、".join(stale), ts
    return False, "图还没更新：%s" % "、".join(stale), ts


def wait_ready(wait_min):
    """轮询等图就绪。返回 (就绪?, 说明, 数据时间戳)"""
    deadline = time.time() + max(0.0, wait_min) * 60
    attempt = 0
    while True:
        attempt += 1
        ok, err = git_sync()
        if not ok:
            print("   %s" % err)
        ok, why, ts = readiness(allow_regen=True)
        if ok:
            print("   就绪（第 %d 次检查）：%s，数据到 %s" % (attempt, why, fmt_ts(ts)))
            return True, why, ts
        if time.time() >= deadline:
            return False, why, ts
        left = (deadline - time.time()) / 60.0
        print("   第 %d 次检查：%s —— 60 秒后再看（还剩 %.0f 分钟）" % (attempt, why, left))
        time.sleep(60)


# ---------------------------------------------------------------- 发帖

class Captcha(RuntimeError):
    """豆瓣要验证码：说明已经进风控了，继续硬发只会更糟"""


class Expired(RuntimeError):
    """Cookie 失效"""


GROUP_PAGE_STARTS = (0, 25, 50)   # discussion 列表分页，约 25 条一页


def published_counts(cookie, titles):
    """「我发布的」列表里，这些标题各出现了几次（**1 次请求覆盖所有小组**）

    手机 App 路径：小组 → 管理 →「我发表的」；Web 是
    `https://www.douban.com/group/people/<uid>/publish`（有翻页，我们刚发的在最前面，
    第一页就够）。uid 从 Cookie 的 talionusr 直接解，不用额外请求。

    2026-11-10 用户提示后加的：比逐个小组翻页判重省 6 次请求，而且**不受帖子下沉影响**
    （小组首页按最后回复排序，我们的帖没人回复会一路沉下去）。

    **只能当「正面信号」用**：命中就说明发过；没命中**不能**据此判断「没发」——
    那是 group_has_title 的活。页面读不到（未登录 / 改版）时返回 None，调用方退回逐组判重。
    """
    uid, _ = db.cookie_user(cookie)
    if not uid:
        return None
    try:
        with db._req("https://www.douban.com/group/people/%s/publish" % uid,
                     headers={"Cookie": cookie}) as r:
            page = html.unescape(r.read().decode("utf-8", "replace"))
    except db.Blocked:
        raise
    except Exception as e:                       # noqa: BLE001
        print("   （「我发布的」读不到，退回逐组判重：%s: %s）"
              % (type(e).__name__, str(e)[:70]))
        return None
    return {t: page.count(html.unescape(t)) for t in titles}


def group_has_title(gid, title, cookie):
    """这个小组的前几页主题里有没有这个标题（用来判重 / 复核是否发成功）

    小组成员的讨论列表是公开的，带上 Cookie 只是为了少踩未登录的坑。读不到就当作
    「没发过」——这类失败下一轮还会重试，比误判「已发」漏掉一整天强。

    **为什么要翻页（2026-11-10 加）**：小组首页按「最后回复」排序，我们的帖没人回复
    就会一路下沉。实测 664827 组首页 60 条、发出去 25 分钟就掉到第 18/22 位，等到
    2、3 点的补发轮次很可能已经掉出首页 —— 那时只看首页就会误判「没发过」，**再发一遍
    重复帖**。所以首页没命中时再翻两页 discussion（`?start=25` / `?start=50`），
    覆盖 100 多条。命中就说明发过，0 额外请求；只有「真的没有」才多花 2 次请求/组。
    注意 `/group/<gid>/?start=25` 是无效的（返回的还是第一页），必须走 /discussion。
    """
    want = html.unescape(title)
    for i, start in enumerate(GROUP_PAGE_STARTS):
        url = ("%s/group/%s/" % (db.BASE, gid) if start == 0
               else "%s/group/%s/discussion?start=%d" % (db.BASE, gid, start))
        try:
            with db._req(url, headers={"Cookie": cookie}) as r:
                page = html.unescape(r.read().decode("utf-8", "replace"))
        except db.Blocked:
            # 拦截页不是「读不到」，是「被盯上了」—— 不能当「没发过」继续发，
            # 那会对着同一台机器连刷，把 bid 越推越脏（2026-11-10 00:16）
            raise
        except Exception as e:                   # noqa: BLE001
            print("   !! 读小组 %s 第 %d 页失败（当作没发过）：%s: %s"
                  % (gid, i + 1, type(e).__name__, str(e)[:80]))
            return False
        if want in page:
            if i:
                print("   （在第 %d 页找到，已发过）" % (i + 1))
            return True
    return False


CAPTCHA_TRIES = 2        # 验证码最多认几次（认错一次换张图再试）


def _captcha_rejected(raw):
    """豆瓣的响应像不像「验证码没通过」"""
    return "验证码" in (raw or "") or "captcha" in (raw or "").lower()


def post_one(gid, title, charts, cookie, tries=CAPTCHA_TRIES):
    """发一条帖子到一个小组，返回 (tid, 原始响应)

    验证码（2026-11-10 加）：页面要求验证码时先试本地打码（`captcha_ocr` → ddddocr）。
      - 认出来 → 带答案提交；豆瓣说「验证码错误」就换一张图再认一次（最多 tries 次）
      - 认不出来 / 打码被关掉 → 照旧抛 Captcha，`do_posts` 接到就停手并告警

    能走到这里的验证码，说明账号已经在风控里了，所以宁可少试：两次不成就交给人，
    别把「自动打码」变成「拿账号去撞验证码」。
    """
    last_err = ""
    cap_ctx = "每日发帖 %s" % gid
    for attempt in range(1, tries + 1):
        info = db.new_topic_page(gid, cookie)
        cap = None
        if info["captcha_id"]:
            if not captcha_ocr.enabled():
                db.log_captcha(cap_ctx, "打码已关", "CAPTCHA_OCR=0，豆瓣要求验证码")
                raise Captcha("小组 %s 要求验证码（%s），打码已关（CAPTCHA_OCR=0）"
                              % (gid, info["captcha_img"] or "无图片地址"))
            sol, why = db.solve_captcha({"id": info["captcha_id"],
                                         "img": info["captcha_img"]}, cookie,
                                        ctx=cap_ctx)
            if not sol:
                db.log_captcha(cap_ctx, "识别失败放弃", why)
                raise Captcha("小组 %s 要求验证码，自动识别失败（%s）"
                              % (gid, why))
            print("   验证码：%s（第 %d 次）" % (why, attempt))
            cap = {"id": info["captcha_id"], "solution": sol}

        # 图床按 ck 归属，每个组都得重传一份，photo id 不能跨组复用
        ids, urls = [], []
        for label, path in charts:
            if ids:
                time.sleep(GAP_UPLOAD)   # 两张图之间隔一下，别背靠背撞上传频控
            pid, url = db.upload_image(gid, info["ck"], cookie, path,
                                       info.get("token") or "")
            pid = int(pid) if str(pid).isdigit() else pid
            ids.append(pid)
            urls.append(url)
            print("   已上传 %s（%d KB）-> photo %s"
                  % (os.path.basename(path), os.path.getsize(path) // 1024, pid))

        content = db.build_content([], [{"id": p, "src": u} for p, u in zip(ids, urls)])
        text, final = db.submit(gid, info["ck"], cookie, title, content, ids,
                                captcha=cap)
        if "accounts.douban.com" in final:
            raise Expired("发帖被重定向到登录页，Cookie 可能失效")
        if cap and _captcha_rejected(text):
            last_err = (text or "").strip()[:120]
            db.log_captcha(cap_ctx, "豆瓣判错（换图重试）",
                           "第 %d 次：%s" % (attempt, last_err or "无说明"))
            print("   !! 验证码被判错（%s），换一张图再试" % (last_err or "无说明"))
            continue
        if cap:
            db.log_captcha(cap_ctx, "验证码通过", "第 %d 次提交成功" % attempt)
        return db._topic_id(text), (text or "").strip()

    db.log_captcha(cap_ctx, "放弃", "%d 次验证码都没过：%s" % (tries, last_err))
    raise Captcha("小组 %s 连着 %d 次验证码都没过：%s" % (gid, tries, last_err))


def load_state():
    try:
        with open(STATE, encoding="utf-8") as f:
            obj = json.load(f)
        return obj if isinstance(obj, dict) else {}
    except (OSError, ValueError):
        return {}


def save_state(state):
    """记一笔（尽力而为）。云端每轮干净检出会丢，判重以页面为准"""
    try:
        with open(STATE, "w", encoding="utf-8", newline="\n") as f:
            json.dump(state, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def mark(state, key, gid, tid, title, label):
    state["label"] = label
    state["date"] = db.cst_now().strftime("%Y-%m-%d")
    state["at"] = db.cst_now().strftime("%Y-%m-%d %H:%M")
    posts = state.setdefault("posts", {})
    one = posts.setdefault(key, {"title": title, "groups": {}})
    one["title"] = title
    one["groups"][str(gid)] = {"tid": tid, "at": state["at"]}
    save_state(state)


# 发帖节奏（2026-11-11 00:04 踩坑后加）：2 分钟里连传 5 张图没事，第 6 张起上传
# 接口直接回 403「禁止访问」页 —— 典型的短时高频拦截。两个间隔一起拉长：
#   GAP_UPLOAD  = 同一个帖子的两张图之间（原先 0 秒背靠背）
#   GAP_POST_LO = 两次发帖尝试之间（原 15 秒起，太小）
# 副作用心里有数：6 次尝试 × 间隔 ≈ 每天多花 4 分钟构建时长（~120 分/月），
# Gitee Go 免费额度里留得下。
GAP_UPLOAD = 10
GAP_POST_LO = 30


def do_posts(gids, cookie, label, ignore_posted=False, plan=None):
    """按 PLAN 顺序发（先帖子一 3 个组；暂停中的帖子不在 PLAN 里，不会发）

    plan 不给就用每日版 PLAN；周帖（douban_weekly.py）传自己的
    「周图 + 周标题」进来，判重、风控即停、上传间隔这套机械原样复用。

    返回 (发成功数, 跳过数, [(帖子键, 小组, 原因)])。跳过的是「页面上已经有这个标题」。
    """
    st = load_state()
    ok, skipped, failed = 0, 0, []
    gap_lo = GAP_POST_LO
    for key, tpl, charts in (plan if plan is not None else PLAN):
        title = tpl.format(md=label)
        print("\n===== 帖子：%s =====" % title)
        for i, gid in enumerate(gids, 1):
            print("\n-- 小组 %s（%d/%d）" % (gid, i, len(gids)))
            try:
                already = (not ignore_posted) and group_has_title(gid, title, cookie)
            except db.Blocked as e:
                print("   !! 连读小组页都被拦了：%s" % e)
                print("   !! 豆瓣在拦这台机器，本次运行立即停止，下一轮再试")
                failed.append((key, gid, str(e)[:120]))
                return ok, skipped, failed
            if already:
                print("   页面上已有这个标题，跳过（不重复发）")
                skipped += 1
                continue
            # 两个帖子之间、组与组之间都隔一下，别让豆瓣觉得是机器在连刷
            if ok or failed:
                nap = random.uniform(gap_lo, gap_lo + 15)
                print("   等 %.0f 秒再发，避免被当成连发" % nap)
                time.sleep(nap)
            try:
                tid, raw = post_one(gid, title, charts, cookie)
                if not tid:
                    # 豆瓣偶尔返回空/不带 tid —— 回头看一眼页面再下结论，
                    # 免得「其实发了」被判失败、下一轮又发一遍
                    if group_has_title(gid, title, cookie):
                        print("   响应里没有 tid，但页面上已经能看到，按成功算")
                    else:
                        print("   !! 提交后页面上找不到这个标题，判为失败：%s"
                              % (raw[:160] or "(空响应)"))
                        failed.append((key, gid, "提交无 tid 且页面找不到"))
                        continue
                print("   已发：%s%s" % (title, "（tid %s）" % tid if tid else ""))
                mark(st, key, gid, tid, title, label)
                ok += 1
            except db.Blocked as e:
                # 2026-11-10 00:16 踩过：豆瓣已经把 bid 判脏了，以前这里落到通用
                # except 里「记一条失败、继续下一个组」—— 等于对着拦截页连刷，
                # 越刷越脏。撞上就停，剩下的交给下一小时的轮次。
                print("   !! %s" % e)
                print("   !! 豆瓣在拦这台机器，本次运行立即停止（不再请求剩下的组），"
                      "下一轮触发再试")
                failed.append((key, gid, str(e)[:120]))
                return ok, skipped, failed
            except Captcha as e:
                print("   !! %s" % e)
                print("   !! 已经进风控了，本次运行立即停止，剩下的等人工在浏览器发一次")
                failed.append((key, gid, str(e)))
                return ok, skipped, failed
            except Expired as e:
                print("   !! %s" % e)
                failed.append((key, gid, str(e)))
                return ok, skipped, failed
            except Exception as e:               # noqa: BLE001
                print("   !! 发帖失败：%s: %s" % (type(e).__name__, str(e)[:200]))
                failed.append((key, gid, "%s: %s" % (type(e).__name__, str(e)[:120])))
                # 2026-11-11 00:04 踩坑：上传接口回 403「禁止访问」时落进这个通用
                # except，记一条失败继续下一个组 —— 等于对着风控页再刷，越刷越脏。
                # 和上面的 Blocked/Captcha 一样：撞上就停。
                if "禁止访问" in str(e):
                    print("   !! 豆瓣上传接口开始 403（频控/风控），本次运行立即停止，"
                          "剩下的等人工补发或明天 0 点")
                    return ok, skipped, failed
    return ok, skipped, failed


# ---------------------------------------------------------------- 入口

def dry_run():
    """不联网：把今天会发什么算出来给人看（本地、CI 都能跑）"""
    start = cst_start()
    ts = newest_snapshot(HISTORY, HISTORY_XHS)
    label = fmt_label(ts or start)
    ok_charts, stale = charts_of_today(start)
    print("现在      :", db.cst_now().strftime("%Y-%m-%d %H:%M"), "（北京时间）")
    print("今天 0 点 :", fmt_ts(start))
    print("最新数据  :", fmt_ts(ts), "（dsp平台 %s / note平台 %s）"
          % (fmt_ts(newest_snapshot(HISTORY)), fmt_ts(newest_snapshot(HISTORY_XHS))))
    print("今天出图  :", "是" if ok_charts else "否（%s）" % "、".join(stale))
    gids = db.parse_groups(db.group_raw() or GROUPS_DEFAULT)
    print("小组      :", "、".join(gids) if gids else "（未配置）")
    print("Cookie    :", "已配置（%d 字符）" % len(db._cookie()) if db._cookie() else "未配置")
    print("标题日期  :", label, "（= 采集日期 %s 的前一天）"
          % datetime.fromtimestamp(ts or start, db.CST).strftime("%m-%d"))
    for key, tpl, charts in PLAN:
        print("\n[%s] %s" % (key, tpl.format(md=label)))
        for c_label, name in charts:
            p = os.path.join(HERE, name)
            exist = os.path.isfile(p)
            print("   %-6s %-24s %s" % (c_label, name,
                                        "%.1f KB（提交于 %s）"
                                        % (os.path.getsize(p) / 1024,
                                           fmt_ts(last_commit_ts(name)))
                                        if exist else "!! 不存在"))
    for key, tpl, _ in PLAN_ALL:
        if key in PAUSED:
            print("\n[%s] %s —— 已暂停，不发" % (key, tpl.format(md=label)))
    print("\n（dry-run：没有联网，也没有发帖）")
    return 0


def main():
    ap = argparse.ArgumentParser(description="每日自动发帖（Gitee Go）")
    ap.add_argument("--dry-run", action="store_true", help="只打印计划，不联网")
    ap.add_argument("--wait-min", default="auto",
                    help="最多等多少分钟图就绪（auto = 0 点那轮等 12 分钟，其余不等）")
    ap.add_argument("--no-wait", action="store_true", help="不等，没就绪直接退出 5")
    ap.add_argument("--ignore-posted", action="store_true",
                    help="忽略「页面上已有同标题」的判重（测试/重发用）")
    ap.add_argument("--allow-local", action="store_true",
                    help="允许在本机真发（默认拒绝：避免本机与 Gitee 同一时段各发一轮）")
    ap.add_argument("--gate", action="store_true",
                    help="干活前先打印「这轮提交动没动合并图」，方便看日志"
                         "（真正的拦截靠「只发 0 点那一轮」的时间窗口，见下）")
    ap.add_argument("--force", action="store_true",
                    help="忽略「只发 0 点」的窗口（手动补发用，别配进流水线）")
    args = ap.parse_args()

    if args.dry_run or os.environ.get("DOUBAN_DRY") == "1":
        return dry_run()

    # ---- 发帖时间窗口（2026-11-09 定；2026-11-10 收紧成「只发 0 点这一轮」）----
    # 合并图只在 0 点更新，帖子只在 0 点那轮发。**每轮只尝试一次，不跨小时重试**：
    # 1 点以后的轮次一律秒退（用户 2026-11-10 明确要求，别再改回去）。
    #
    # 演进：0–6 点（2026-11-09）→ 0–3 点（2026-11-10 00:45）→ 只 0 点（00:55）。
    # 收紧的原因：窗口内即使什么都不用发，也要真去读豆瓣才能确认「今天发过了」
    # （云端存不住 state），每轮 7 个请求；而补发几次基本没用 —— 真发不出去通常是
    # 被豆瓣风控，越重试越脏（2026-11-10 00:16 /misc/sorry）。
    #
    # **代价（明确知道）**：0 点这轮要是没触发或发失败，当天就不发了。
    # 补救只能手动：Gitee 网页「运行流水线」并给命令加 --force（窗口外的唯一出口）。
    #
    # 为什么放在这里、而不是只靠 --gate：闸门有没有传进来取决于 Gitee 流水线怎么配，
    # 而「半夜不要发帖」这件事不该依赖调用方把参数写对 —— 2026-11-09 23 点就是这么
    # 发出去的（加功能的那几次 push 各自触发了流水线，判重发现「今天这批还没发」就发了）。
    hour = db.cst_now().hour
    if not args.force and hour != 0:
        print("现在 %d 点（北京时间），不在 0 点的发帖窗口 —— 秒退。"
              "（合并图只在 0 点更新；真要现在补发，加 --force）" % hour)
        return 0

    if args.gate:
        files = gitchange.last_commit_files()
        if files is None:
            # 判不出来也不能挡：窗口内正是该发的时候，放行；诊断打出来方便排查
            print("闸门：判不出这轮改了哪些文件（%s）—— 窗口内按「可能动过」放行"
                  % gitchange.diag())
        else:
            hit = [n for n in ALL_CHARTS if n in files]
            print("闸门：%s" % ("这轮动过 " + "、".join(hit) if hit
                              else "这轮没动合并图（改了 %d 个文件）—— 继续看哪组还没发"
                                   % len(files)))

    # 本机误跑的刹车：douban_cookie.txt 只在本机存在（不进仓库），Gitee 工作区没有。
    # 注意这**不是**「Cookie 只能一个 IP」：2026-11-14 用户确认可以跨几个 IP 使用。
    # 这道闸只是 2026-11-02（机房 IP + 家宽 IP 交替被判异地登录、登录态作废）之后的
    # 保守默认，避免本机与 Gitee 在同一时段各发一轮。
    if os.path.isfile(os.path.join(HERE, "douban_cookie.txt")) and not args.allow_local:
        print("!! 检测到本机的 douban_cookie.txt，默认不在本机真发。")
        print("   一份 Cookie 可以跨几个 IP 使用，但同一时段让本机（家宽 IP）和")
        print("   Gitee（机房 IP）各发一轮，容易触发异地登录风控（2026-11-02 作废过一次）。")
        print("   只想看会发什么：python douban_daily.py --dry-run")
        print("   确实要本机发（比如 Gitee 那边已经停用）：加 --allow-local")
        return 2

    cookie = db._cookie()
    gids = db.parse_groups(db.group_raw() or GROUPS_DEFAULT)
    if not cookie:
        print("!! 缺少 DOUBAN_COOKIE（本地放 douban_cookie.txt，Gitee 流水线里配环境变量）")
        return 2
    if not gids:
        print("!! 缺少小组 ID（DOUBAN_GROUP 或 douban_group.txt）")
        return 2

    if args.no_wait:
        wait_min = 0.0
    elif str(args.wait_min).strip().lower() == "auto":
        # 0 点那轮：镜像推送 ≈ 00:03~00:05 落地，图通常跟着这一起来的，等 4 分钟
        # 是给「图比推送晚一步」留的余量（历史上 00:16 才上齐过）。
        # 2026-11-10 起 Gitee 侧只有 push 触发、没有定时兜底了 —— 所以 **0 点这轮就是
        # 当天唯一一次机会**：这里返回 6（图没上齐）就等于今天不发了，1 点那轮会秒退。
        # 这是用户明确要的口径（「只尝试一次，不要尝试到 3 点」），别再改成跨小时重试。
        wait_min = 4.0 if hour == 0 else 0.0
    else:
        try:
            wait_min = float(args.wait_min)
        except ValueError:
            wait_min = 0.0

    print("==== 豆瓣每日自动发帖 %s ====" % db.cst_now().strftime("%Y-%m-%d %H:%M"))
    print("小组：%s | 最多等 %.0f 分钟" % ("、".join(gids), wait_min))
    if PAUSED:
        print("暂停中的帖子：%s（本轮只发 %s）"
              % ("、".join(sorted(PAUSED)),
                 "、".join(k for k, _, _ in PLAN) or "无"))

    # 登录态先探一次：Cookie 死了就别再去开发帖页，白送请求只会把 IP 送进风控
    logged, who = db.whoami(cookie)
    if logged is False:
        msg = ("【豆瓣自动发帖失败】Cookie 已失效（未登录），今天该发的帖子都没发。\n"
               "处理：浏览器重新登录豆瓣 → 复制完整 Cookie → 更新 Gitee 流水线里的 "
               "DOUBAN_COOKIE。")
        print("!! " + msg)
        alert.notify(msg, "豆瓣自动发帖失败")
        return 4
    if logged is None:
        print("   登录态查不到（%s），继续往下试" % who)
    else:
        print("登录态：已登录 %s" % (who or "(未取到昵称)"))

    ok, why, ts = wait_ready(wait_min)
    if not ok:
        print("\n!! 还没到能发的时候：%s" % why)
        print("   这一轮不发了。0 点那轮要是采集/出图失败，GitHub 那边本来就会告警；"
              "这里再推一条只是重复。下一轮触发（镜像推送约 1 小时后）会自动重试。")
        return 6 if wait_min else 5

    label = fmt_label(ts)

    # ---- 快路径：1 次请求看「我发布的」，今天的帖齐了就直接收工 ----
    # 比逐组翻页判重（2 帖 × 3 组 = 6 次）省 5 次请求，也不受帖子下沉影响。
    # 只在「每个标题的份数都 ≥ 小组数」时短路；份数不够仍然逐组去看，
    # 因为这份列表不告诉我们缺的是哪个组。
    if not args.ignore_posted:
        titles = [tpl.format(md=label) for _, tpl, _ in PLAN]
        counts = published_counts(cookie, titles)
        if counts:
            short = [t for t in titles if counts.get(t, 0) < len(gids)]
            if not short:
                print("「我发布的」里 %s 的 %d 个标题各有 %d 份 —— 今天 %d 条都发过了，跳过。"
                      % (label, len(titles), len(gids), len(gids) * len(PLAN)))
                return 0
            print("「我发布的」份数：%s（不够 %d 份的逐组再确认）"
                  % ("、".join("%s ×%d" % (t, counts.get(t, 0)) for t in titles), len(gids)))

    ok_n, skipped, failed = do_posts(gids, cookie, label, args.ignore_posted)

    total = len(gids) * len(PLAN)
    print("\n===== 结果 =====")
    print("新发 %d 条，跳过 %d 条（页面上已有），失败 %d 条；共 %d 组 × %d 帖，标题日期 %s"
          % (ok_n, skipped, len(failed), len(gids), len(PLAN), label))
    for key, gid, err in failed:
        print("  失败 %s 小组 %s：%s" % (key, gid, err))
    if failed:
        lines = "\n".join("· %s / 小组 %s：%s" % (k, g, e) for k, g, e in failed)
        alert.notify("【豆瓣自动发帖失败】%s 的帖子有 %d 个小组没发成（共 %d 个）：\n%s\n"
                     "日志：Gitee Go → douban-record 流水线。下一轮会自动重试缺的那些。"
                     % (label, len(failed), total, lines),
                     "豆瓣自动发帖失败")
        return 1
    if skipped and not ok_n:
        print("今天这两个帖子早就发过了，什么也没做。")
    else:
        print("全部发完。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
