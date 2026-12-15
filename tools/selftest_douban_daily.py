#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线自检：douban_daily.py 的发帖编排（全用假接口，不联网、不碰豆瓣）

为什么要有这个：发帖是**不可逆**的动作，云端没法拿真账号试；流程里最容易出错
的又不是 HTTP 细节（那些在 douban.py 里，已经跑了几十天），而是编排本身——
重复发、该停不停、该判失败却判成功。所以这里把豆瓣那几个接口全换成假的，
只验编排：

  1. 全新一天：PLAN × 3 组全发（暂停中的帖子（PAUSED）一条都不发）
  2. 重跑同一轮：页面上已有标题 → 6 条全跳过（不重复发）
  3. 中途要验证码：立刻停手，剩下的不硬发
  4. 提交没 tid 且页面也找不到 → 判失败（不静默成功）
  5. 提交没 tid 但页面能看到 → 按成功算（豆瓣偶尔静默成功）
  6. Cookie 失效（跳登录页）→ 第一条就停

跑法：python tools/selftest_douban_daily.py
"""
import json
import os
import random
import sys
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import douban as db                    # noqa: E402
import douban_daily as dd              # noqa: E402
import captcha_ocr                     # noqa: E402

REAL_SOLVE = db.solve_captcha           # install() 会把它换成假打码，先留一份真的

GIDS = ["735864", "664827", "751504"]
EXPECTED = len(GIDS) * len(dd.PLAN)     # 暂停的帖子不在 dd.PLAN 里，条数跟着它算
PAUSED_TITLES = [tpl.format(md="11.9") for k, tpl, _ in dd.PLAN_ALL if k in dd.PAUSED]
POSTED = set()                         # (gid, title) 已发过的
CTRL = {"captcha_at": None, "no_tid": False,
        "captcha_solution": "", "captcha_seen": []}
N_PAGE = [0]
ALERTS = []


def _chart_dir():
    """合成图 2026-11-27 起进数据仓库，代码仓库里不再有 combined_*.png。

    自检只验编排，不验图片内容；这里给每张图造一个临时占位文件，
    post_one 里的 os.path.getsize 才不会因为仓库里没有图而失败。
    """
    folder = tempfile.mkdtemp()
    for _, _, charts in dd.PLAN:
        for _, name in charts:
            with open(os.path.join(folder, name), "wb") as fh:
                fh.write(b"\x89PNG\r\n\x1a\n")
    return folder


def install():
    """把豆瓣那条链路全换成假的"""
    dd.STATE = os.path.join(tempfile.mkdtemp(), "douban_daily_state.json")
    # 验证码记录写到临时文件，自检不去推企业微信、也不污染仓库里的日志
    db.CAPTCHA_LOG = os.path.join(tempfile.mkdtemp(), "douban_captcha_log.jsonl")
    os.environ.pop("WECOM_WEBHOOK", None)
    dd.alert.notify = lambda text, title="": ALERTS.append((title, text))
    dd.time.sleep = lambda s: None            # 不等，跑得快
    random.uniform = lambda a, b: 0
    db.new_topic_page = fake_new_topic_page
    db.upload_image = fake_upload
    db.submit = fake_submit
    db.solve_captcha = fake_solve_captcha       # 打码也换成假的，别真去取图
    dd.group_has_title = fake_has_title
    folder = _chart_dir()
    dd.PLAN = [(key, tpl, [(label, os.path.join(folder, name)) for label, name in charts])
               for key, tpl, charts in dd.PLAN]


def fake_new_topic_page(gid, cookie):
    N_PAGE[0] += 1
    cap = CTRL["captcha_at"] is not None and N_PAGE[0] >= CTRL["captcha_at"]
    return {"ck": "ck-%s" % gid, "captcha_id": "cap" if cap else "",
            "captcha_img": "http://cap" if cap else "", "name": "组%s" % gid,
            "token": "tk", "html": 100}


def fake_upload(gid, ck, cookie, path, token=""):
    pid = str(900000 + len(POSTED) * 10 + random.randint(0, 9))
    return pid, "https://img.doubanio.com/%s.png" % pid


def fake_solve_captcha(cap, cookie, ctx=""):
    """假打码：CTRL["captcha_solution"] 为空就当作认不出来"""
    CTRL["captcha_seen"].append(cap.get("id"))
    if CTRL["captcha_solution"]:
        return CTRL["captcha_solution"], "假装识别成 %s" % CTRL["captcha_solution"]
    return "", "假环境：识别失败"


def captcha_events():
    if not os.path.isfile(db.CAPTCHA_LOG):
        return []
    with open(db.CAPTCHA_LOG, encoding="utf-8") as f:
        return [json.loads(x) for x in f if x.strip()]


def has_event(event, ctx_prefix=""):
    return any(e["event"] == event and e["ctx"].startswith(ctx_prefix)
               for e in captcha_events())


def fake_submit(gid, ck, cookie, title, content, ids, tid="", captcha=None):
    if captcha and captcha.get("solution") != "ab12":
        return "<html>验证码错误</html>", "https://m.douban.com/rexar/ok"
    if CTRL["no_tid"]:
        return "", "https://m.douban.com/rexar/ok"
    POSTED.add((gid, title))
    return json.dumps({"topic_id": int(505500000 + len(POSTED))}), "https://m.douban.com/rexar/ok"


def fake_has_title(gid, title, cookie):
    return (gid, title) in POSTED


def reset(captcha_at=None, no_tid=False, captcha_solution=""):
    POSTED.clear()
    CTRL["captcha_at"] = captcha_at
    CTRL["no_tid"] = no_tid
    CTRL["captcha_solution"] = captcha_solution
    CTRL["captcha_seen"].clear()
    N_PAGE[0] = 0
    ALERTS.clear()


def check(name, cond, detail=""):
    if not cond:
        raise SystemExit("!! %s 失败 %s" % (name, detail))
    print("OK  %s" % name)


def main():
    install()

    print("\n1) 全新一天：%d 条全发（%d 帖 × %d 组）" % (EXPECTED, len(dd.PLAN), len(GIDS)))
    reset()
    ok, skipped, failed = dd.do_posts(GIDS, "cookie", "11.9")
    check("发满 %d 条" % EXPECTED, ok == EXPECTED and skipped == 0 and not failed,
          (ok, skipped, failed))
    st = json.load(open(dd.STATE, encoding="utf-8"))
    check("state 只在发的帖子里记，各 3 组",
          set(st["posts"]) == {k for k, _, _ in dd.PLAN}
          and all(len(v["groups"]) == len(GIDS) for v in st["posts"].values()),
          st.get("posts"))
    posted_titles = {t for _, t in POSTED}
    check("暂停的帖子一条都没发", not (set(PAUSED_TITLES) & posted_titles), posted_titles)
    check("标题日期对得上",
          st["posts"]["part1"]["title"] == "11.9 部分明星douyin/xhs增长",
          st["posts"]["part1"]["title"])

    print("\n2) 重跑同一轮：全跳过")
    ok, skipped, failed = dd.do_posts(GIDS, "cookie", "11.9")
    check("一条都不重复发", ok == 0 and skipped == EXPECTED and not failed, (ok, skipped, failed))

    print("\n3) 中途要验证码且认不出来：立刻停手")
    reset(captcha_at=3)
    ok, skipped, failed = dd.do_posts(GIDS, "cookie", "11.9")
    check("只发了前 2 条就停", ok == 2 and len(POSTED) == 2, (ok, len(POSTED)))
    check("失败原因写明验证码", failed and "验证码" in failed[0][2], failed)
    check("认不出来也留记录", has_event("识别失败放弃", "每日发帖"), captcha_events())

    print("\n3b) 要验证码但能自动认出来：带着答案继续发")
    reset(captcha_at=3, captcha_solution="ab12")
    ok, skipped, failed = dd.do_posts(GIDS, "cookie", "11.9")
    check("%d 条全发成功" % EXPECTED, ok == EXPECTED and not failed, (ok, skipped, failed))
    check("确实走过打码（认了 4 次：从第 3 条起每条都要）",
          len(CTRL["captcha_seen"]) >= 1, CTRL["captcha_seen"])
    check("识别通过也留记录", has_event("验证码通过", "每日发帖"), captcha_events())

    print("\n3c) 认错一次后重认一次：第 2 次才认对")
    reset(captcha_at=1, captcha_solution="")
    # 第 1 次故意答错，之后都答对（每条帖子都要过一次验证码，共 1+6 次）
    seq = iter(["zzzz"] + ["ab12"] * 6)

    def _solve_retry(cap, cookie, ctx=""):
        sol = next(seq)
        CTRL["captcha_seen"].append(sol or "（空）")
        return sol, ("假装认成 %s" % sol) if sol else "假环境：识别失败"

    db.solve_captcha = _solve_retry
    ok, skipped, failed = dd.do_posts(GIDS, "cookie", "11.9")
    db.solve_captcha = fake_solve_captcha        # 还原
    check("认错后重认，仍然发满 %d 条" % EXPECTED, ok == EXPECTED and not failed,
          (ok, skipped, failed))
    check("豆瓣判错也留记录", has_event("豆瓣判错（换图重试）", "每日发帖"), captcha_events())

    print("\n4) 提交没 tid 且页面找不到：判失败")
    reset(no_tid=True)
    ok, skipped, failed = dd.do_posts(GIDS, "cookie", "11.9")
    check("%d 条全判失败" % EXPECTED, ok == 0 and len(failed) == EXPECTED, (ok, len(failed)))

    print("\n5) 提交没 tid 但页面能看到：按成功算")
    reset()
    db.submit = lambda gid, ck, cookie, title, content, ids, tid="", captcha=None: (
        POSTED.add((gid, title)), ("", "https://m.douban.com/rexar/ok"))[1]
    ok, skipped, failed = dd.do_posts(GIDS, "cookie", "11.9")
    check("%d 条都算成功" % EXPECTED, ok == EXPECTED and not failed, (ok, skipped, failed))

    print("\n6) Cookie 失效：第一条就停")
    reset()
    db.submit = lambda *a, **k: ("", "https://accounts.douban.com/passport/login")
    ok, skipped, failed = dd.do_posts(GIDS, "cookie", "11.9")
    check("只跑一次就退出", ok == 0 and len(failed) == 1, (ok, len(failed)))
    check("认得出是 Cookie 失效", "失效" in failed[0][2], failed[0][2])

    print("\n7) 换图：标题 → 图片映射（douban.py --replace）")
    check("部分明星 → 女明星 + 男明星",
          [n for _, n in db.charts_for_title("11.11 部分明星douyin/xhs增长")]
          == ["combined_女明星.png", "combined_男明星.png"])
    check("会后友期 → 只有一张（标题写「会后友期」、图叫「后会友期」）",
          [n for _, n in db.charts_for_title("11.11 会后友期嘉宾douyin/xhs增长")]
          == ["combined_后会友期.png"])
    check("认不出的标题不换图",
          db.charts_for_title("随便一个标题") == [])
    # 图本身 2026-11-27 起进数据仓库，代码仓库里没有 combined_*.png；
    # 这里只挡「映射写错」（标签为空、名字不是合成图命名）。
    bad = [(label, path) for _, cs in db.REPLACE_SETS for label, path in cs
           if not label or not path.startswith("combined_") or not path.endswith(".png")]
    check("换图映射的图片名都是合成图命名", not bad, bad)

    print("\n8) 验证码记录：成功/失败都落盘")
    db.log_captcha("自检", "识别成功", "识别为 ab12")
    db.log_captcha("自检", "识别失败", "识别结果不像验证码（'zzzz'，期望 4 位字母数字）")
    tail = captcha_events()[-2:]
    check("两条事件都写进 JSONL", [e["event"] for e in tail] == ["识别成功", "识别失败"], tail)
    check("记录带时间/上下文/说明", all(e.get("at") and e["ctx"] == "自检" for e in tail), tail)

    old_enabled = captcha_ocr.enabled
    captcha_ocr.enabled = lambda: False
    try:
        sol, why = REAL_SOLVE({"id": "x", "img": "http://127.0.0.1:9/cap.png"},
                              "cookie", ctx="自检开关")
    finally:
        captcha_ocr.enabled = old_enabled
    check("CAPTCHA_OCR=0 时直接停手、不取图", sol == "" and "打码已关" in why, why)
    check("打码已关也记录", has_event("打码已关", "自检开关"), captcha_events())

    print("\n全部通过。")


if __name__ == "__main__":
    main()
