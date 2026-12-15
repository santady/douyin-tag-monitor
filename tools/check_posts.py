#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""匿名核对「某天的豆瓣帖子到底发没发」—— 不碰 Cookie、不登录。

用法：
    python tools/check_posts.py                 # 今天（北京时间）
    python tools/check_posts.py --label 11.9    # 指定日期标签
    python tools/check_posts.py --groups 664827 # 只看某个小组

为什么要单独一个工具：查发没发不需要动 Cookie —— 豆瓣 Cookie 虽然能跨几个 IP 用
（2026-11-14 用户确认），但 2026-11-02 有过「机房 IP + 家宽 IP 交替」被判异地登录、
登录态作废的先例，为了「看看发没发」去跑一次登录请求不值当。小组页面匿名可见
（751504 除外，它疑仅组员可见，匿名恒为 0），直接数标题就行。

注意 group_has_title 的翻页坑：小组首页按「最后回复」排序，帖没人回复会下沉，
25 分钟就能掉出前 20，所以这里也翻 3 页再下结论。
"""
import argparse
import html
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import douban as db                      # noqa: E402
import douban_daily as dd                # noqa: E402

STARTS = (0, 25, 50)


class Gated(RuntimeError):
    """落到了 sec.douban.com 验证页 —— 本机 IP 被风控，数出来的 0 全是假的"""


def fetch_group(gid):
    """返回小组列表页拼起来的整段 HTML（匿名）。被拦直接抛异常。"""
    pages = []
    for start in STARTS:
        url = ("%s/group/%s/" % (db.BASE, gid) if start == 0
               else "%s/group/%s/discussion?start=%d" % (db.BASE, gid, start))
        with db._req(url) as r:
            landed = r.geturl() or ""
            body = html.unescape(r.read().decode("utf-8", "replace"))
        # 2026-11-10 01:00 实测：本机匿名请求会被弹到 sec.douban.com 的验证页，
        # 返回 200 + 3KB 空壳。不认这条会数出「全是 0」，把「没发」当成结论。
        if "sec.douban.com" in landed or len(body) < 8000:
            raise Gated("被 sec.douban.com 验证页拦住（%s，%d 字节）—— "
                        "本机匿名核对已失效，用手机 PWA 看，或等几小时再试" % (landed[:60], len(body)))
        pages.append(body)
    return "\n".join(pages)


def main(argv=None):
    ap = argparse.ArgumentParser(description="匿名核对豆瓣每日帖是否发出")
    ap.add_argument("--label", default=None,
                    help="日期标签，形如 11.9；默认今天（北京时间）")
    ap.add_argument("--groups", default=dd.GROUPS_DEFAULT,
                    help="小组 ID，逗号分隔；默认 %s" % dd.GROUPS_DEFAULT)
    args = ap.parse_args(argv)

    label = args.label or dd.fmt_label(db.cst_now().timestamp())
    gids = db.parse_groups(args.groups)
    titles = [tpl.format(md=label) for _, tpl, _ in dd.PLAN]

    print("日期标签: %s" % label)
    print("小组    : %s" % "、".join(gids))
    print("标题    : %s" % " | ".join(titles))
    print("-" * 60)

    bad = 0
    for gid in gids:
        try:
            page = fetch_group(gid)
        except db.Blocked as e:
            print("%s  被拦（%s）—— 立刻停手，别再问了" % (gid, e))
            return 2
        except Gated as e:
            print("%s  %s" % (gid, e))
            print("!! 读不到页面时**不要**把 0 当成「没发」—— 这一轮结论作废，改看手机。")
            return 2
        except Exception as e:
            print("%s  读不到：%s: %s" % (gid, type(e).__name__, str(e)[:70]))
            bad += 1
            continue
        counts = [page.count(t) for t in titles]
        flag = "OK" if all(c >= 1 for c in counts) else "缺"
        if flag != "OK":
            bad += 1
        print("%s  %s  %s" % (gid, "  ".join("%s ×%d" % (key, c)
                                             for (key, _, _), c in zip(dd.PLAN, counts)),
                              flag))

    print("-" * 60)
    print("结论：%s" % ("全部小组都能查到帖子" if bad == 0
                        else "%d 个小组没查全（751504 匿名本来就看不到，属正常）" % bad))
    return 0


if __name__ == "__main__":
    sys.exit(main())
