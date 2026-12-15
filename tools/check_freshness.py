#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""数据新鲜度巡检：最新快照距今超过阈值就告警（状态翻转才推）。

由 monitor.yml 每轮末尾用 `if: ${{ !cancelled() }}` 调用 —— 前面步骤失败也要跑，
因为「workflow 没被触发 / 提交被 merge 冲突放弃 / 镜像失败」正是这里要抓的静默故障。
只读 history，不写任何数据；告警状态与采集自查共用 alert_state.json。

用法：
    python tools/check_freshness.py               # 默认阈值 3 小时，读工作区文件（CI 用这条）
    python tools/check_freshness.py --fetch       # 本地跑时加它：按数据仓库 mirror 的文件核对
    python tools/check_freshness.py --max-age 5   # 放宽到 5 小时（排障时手工跑）

⚠️ 本地跑务必加 `--fetch`：工作区里的 history.json.gz 只有 tools/sync_data.py（或
   控制台「拉取」）才更新，直接读会把「云端刚提交的两轮」当成断档误报（2026-11-09 踩过）。
   2026-11-28：数据文件不再进代码仓库，--fetch 改为直接读数据仓库
   pulse-atlas-data#mirror 的 data/，不再 git show origin/main（那条路已失效）。
   CI 里是全新检出 + 云端同步过数据，本地文件就是最新的，不需要 --fetch。
"""
import argparse
import gzip
import io
import json
import os
import sys
import time
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)

import alert                                    # noqa: E402

FILES = (("douyin", "history.json.gz", "dsp平台"),
         ("xhs", "xhs_history.json.gz", "note平台"))


def _max_ts(hist):
    best = 0
    for snaps in (hist or {}).values():
        if not snaps:
            continue
        try:
            best = max(best, max(s[0] for s in snaps))
        except (TypeError, IndexError):
            continue
    return best or None


def latest_ts_local(path):
    """工作区文件里最新的快照时间戳；读不出来返回 None。"""
    try:
        if path.endswith(".gz"):
            with gzip.open(path, "rt", encoding="utf-8") as f:
                hist = json.load(f)
        else:
            with open(path, encoding="utf-8") as f:
                hist = json.load(f)
    except Exception as e:                      # noqa: BLE001
        print("!! 读 %s 失败：%r" % (os.path.basename(path), e))
        return None
    return _max_ts(hist)


def latest_ts_remote(fname):
    """直接读数据仓库（pulse-atlas-data#mirror 的 data/），不受本地是否同步过影响。"""
    url = ("https://raw.githubusercontent.com/santady/pulse-atlas-data"
           "/mirror/data/" + fname)
    try:
        with urllib.request.urlopen(url, timeout=30) as r:
            raw = r.read()
    except Exception as e:                      # noqa: BLE001
        print("!! 拉取 %s 失败：%r" % (url, e))
        return None
    try:
        if fname.endswith(".gz"):
            hist = json.load(gzip.GzipFile(fileobj=io.BytesIO(raw)))
        else:
            hist = json.loads(raw)
    except Exception as e:                      # noqa: BLE001
        print("!! 解析 %s 失败：%r" % (fname, e))
        return None
    return _max_ts(hist)


def main():
    ap = argparse.ArgumentParser(description="数据新鲜度巡检")
    ap.add_argument("--max-age", type=float, default=2.0,
                    help="允许的最大滞后小时数（默认 2：每小时一轮，正常滞后 0.1~1.1h，"
                         "超过 2h 说明至少漏了一轮）")
    ap.add_argument("--fetch", action="store_true",
                    help="按数据仓库（pulse-atlas-data#mirror）的文件核对（本地跑用；CI 不需要）")
    args = ap.parse_args()

    if not args.fetch and not os.environ.get("GITHUB_ACTIONS"):
        print("（提示：本地跑读的是工作区文件，云端新数据不会自动进来；"
              "要按数据仓库核对请加 --fetch）")

    now = int(time.time())
    lagging = 0
    st = alert._load()
    for key, fname, label in FILES:
        if args.fetch:
            ts = latest_ts_remote(fname)
        else:
            ts = latest_ts_local(os.path.join(ROOT, fname))
        if ts is None:
            alert.flip("%s_fresh" % key, False,
                       text="%s历史文件缺失或读取失败（%s）。"
                            "可能原因：检出不全 / 文件损坏，本轮数据无法核对。" % (label, fname))
            lagging += 1
            continue
        age = (now - ts) / 3600.0
        ok = age <= args.max_age
        text = ("%s最新快照 %s，已滞后 %.1f 小时（阈值 %.0f 小时）"
                % (label, time.strftime("%m-%d %H:%M", time.localtime(ts)),
                   age, args.max_age))
        print(("OK   " if ok else "滞后 ") + text)
        if not ok:
            lagging += 1
            # 采集告警（成功率过低/全失败）已生效时不再重复报断档——同一故障通知一次就够
            if (st.get("%s_collect" % key) or {}).get("ok") is False:
                print("     采集告警已生效，跳过断档告警（避免重复推送）")
                continue
            text += ("\n可能原因：Actions 未触发 / 采集失败 / 提交被 merge 冲突放弃。"
                     "\n排查：cron-job.org 派发记录 + Actions 最近几轮日志。")
        alert.flip("%s_fresh" % key, ok, text=text)

    print("巡检完成：%d 项滞后" % lagging)
    # 不 fail workflow：这是巡检，告警已经发出去了；再让 job 变红只会误导（数据本身没坏）
    return 0


if __name__ == "__main__":
    sys.exit(main())
