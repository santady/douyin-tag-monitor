#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""采集健康告警：**状态翻转才推送**，避免每小时刷屏。

设计（2026-11-09 用户定）：
  · 推送渠道直接复用 monitor.send（企业微信 / PushPlus / Telegram / webhook），
    不另造一套；note_topic_discuss._alert 也是这么借的
  · 状态存 alert_state.json，**只在 ok<->fail 翻转时写文件并推送**——
    一直失败不重复推，恢复时推一条「已恢复」；文件不每小时变化，提交也没噪音
  · 键按平台/用途分开：douyin_collect / xhs_collect / douyin_fresh / xhs_fresh
  · dsp平台与note平台**并行**采集（2026-11-09），两个进程会同时改这个文件，
    所以改之前先拿 alert_state.json.lock 的独占锁（见 _locked）
  · 本模块只管「状态 + 文案 + 节流」，网络请求全在 monitor.send 里

用法（代码内）：
    import alert
    alert.flip("douyin_collect", ok=False, text="本轮仅成功 3/76（4%）")
    alert.flip("douyin_collect", ok=True,  text="本轮成功 76/76")

用法（命令行，workflow 里用）：
    python alert.py status          # 打印全部告警状态
    python alert.py test            # 发一条测试消息，验证推送渠道是否真的通
    python alert.py workflow-fail   # 流程失败告警（采集类告警已在生效就跳过，避免重复）
"""
import contextlib
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "alert_state.json")
LOCK = STATE + ".lock"

TITLES = {
    "douyin_collect": "dsp平台采集告警",
    "xhs_collect": "note平台采集告警",
    "xhs_discuss": "note平台讨论数断流",
    "douyin_fresh": "dsp平台数据断档",
    "xhs_fresh": "note平台数据断档",
}

# 采集类键：workflow-fail 时若这些已在告警中，说明失败原因已经通知过了
COLLECT_KEYS = ("douyin_collect", "xhs_collect", "douyin_fresh", "xhs_fresh")


def _load():
    try:
        with open(STATE, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save(state):
    # 与 monitor.py / note_monitor.py 一样 .tmp + os.replace：进程被杀时不留半截 JSON
    tmp = STATE + ".tmp"
    with open(tmp, "w", encoding="utf-8", newline="\n") as f:
        json.dump(state, f, ensure_ascii=False, indent=1, sort_keys=True)
    os.replace(tmp, STATE)


@contextlib.contextmanager
def _locked(timeout=60.0):
    """独占锁，保护 alert_state.json 的「读→改→写」。

    2026-11-09 起dsp平台与note平台**并行**采集，两个进程会同时改这个文件；而 flip 是
    「读整个文件 → 改一个键 → 写整个文件」。不加锁就是后写的赢：对方刚记下的
    `fail_since` / `alerted` 会被覆盖回旧值——延迟告警重新计时（1 小时内永远不推），
    或者已通知过的失败被当成「刚发生」再推一遍。文件本身是原子的，丢的是整键。

    POSIX（Actions 是 Linux）用 fcntl.flock；Windows 没有 fcntl（本地调试用），
    退化成 msvcrt.locking。等锁超时就直接往下走——宁可有一次竞态，别把告警卡死。
    """
    try:
        import fcntl
    except ImportError:
        fcntl = None
    f = open(LOCK, "a+")
    held = False
    try:
        deadline = time.time() + timeout
        if fcntl is not None:
            while True:
                try:
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    held = True
                    break
                except OSError:
                    if time.time() >= deadline:
                        print("!! alert_state 锁等待超时，直接写入（可能有一次竞态）")
                        break
                    time.sleep(0.05)
        else:                              # Windows
            import msvcrt
            f.seek(0, os.SEEK_END)
            if f.tell() == 0:
                f.write("\0")
                f.flush()
            while True:
                try:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                    held = True
                    break
                except OSError:
                    if time.time() >= deadline:
                        print("!! alert_state 锁等待超时，直接写入（可能有一次竞态）")
                        break
                    time.sleep(0.05)
        yield
    finally:
        if held:
            try:
                if fcntl is not None:
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
                else:
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            except OSError:
                pass
        f.close()


def _send(text, title):
    try:
        import monitor                 # 渠道与重试都在那边，别在这里再写一份
        got = monitor.send(text, title=title)
        print("告警推送 ->", "；".join(got) if got else "（未配置推送渠道，只留在日志里）")
    except Exception as e:             # noqa: BLE001
        print("!! 告警推送失败：%s: %s" % (type(e).__name__, e))


def flip(key, ok, text="", title=None, min_fail_hours=0.0):
    """记录一次健康状态，**状态翻转才推送**。返回是否推送了。

    min_fail_hours > 0：失败要**持续**这么久才推（2026-11-09 用户定，抓取失败用 1 小时）。
      · 首轮失败只记 `fail_since`，不推——单轮抖动不该吵人
      · 之后每轮检查累计时长，到阈值推一次（`alerted` 防重复）
      · 没到阈值就恢复：不发「已恢复」（本来也没报过失败）

    min_fail_hours = 0：立即推（讨论数凭据失败走这条——凭据过期不会自愈，要马上处理）。

    这里只管加跨进程锁，逻辑在 _flip 里。
    """
    with _locked():
        return _flip(key, ok, text=text, title=title,
                     min_fail_hours=min_fail_hours)


def _flip(key, ok, text="", title=None, min_fail_hours=0.0):
    st = _load()
    prev = st.get(key) or {}
    now = int(time.time())
    t = title or TITLES.get(key, "采集告警")

    if ok:
        if prev.get("ok") is not False:
            return False                   # 一直正常：不写文件、不推送
        st[key] = {"ok": True, "why": "", "at": now, "last_ok_at": now,
                   "fail_since": None, "alerted": False}
        _save(st)
        if prev.get("alerted"):
            _send("【已恢复】%s\n%s" % (t, text or "本轮恢复正常。"), t)
            return True
        return False                       # 失败没到阈值就恢复了：静默

    # ---- 失败 ----
    same_run = prev.get("ok") is False
    fail_since = prev.get("fail_since") if same_run and prev.get("fail_since") else now
    alerted = bool(prev.get("alerted")) if same_run else False
    hours = (now - fail_since) / 3600.0
    send_now = (hours >= min_fail_hours) and not alerted

    # 只有「进入失败」或「发出告警」才写文件，中途重复失败不落盘（免得每小时提交噪音）
    if not same_run or send_now:
        st[key] = {
            "ok": False,
            "why": (text or "")[:400],
            "at": now,
            "last_ok_at": prev.get("last_ok_at"),
            "fail_since": fail_since,
            "alerted": alerted or send_now,
        }
        _save(st)

    if send_now:
        extra = ("\n已连续失败 %.1f 小时。" % hours) if hours >= 1 else ""
        _send("【%s】%s%s" % (t, text or "状态异常", extra), t)
        return True
    if not same_run:
        print("【%s】记录失败起点，累计 %.1f 小时未到阈值 %.1f 小时，暂不推送"
              % (t, hours, min_fail_hours))
    return False


def notify(text, title="监控提醒"):
    """直接推一条，不走状态机、不改 alert_state.json

    给「一天只跑一次、只在真出事时推」的场景用（如豆瓣每日自动发帖）。
    这类任务没有「恢复」的概念，用 flip 的方式反而会被 min_fail_hours 吞掉。
    """
    _send(text, title)
    return True


def _fmt_ts(ts):
    return time.strftime("%m-%d %H:%M", time.localtime(ts)) if ts else "—"


def workflow_fail(text=""):
    """流程失败告警。采集类告警已在生效时不重复发（那种失败已经通知过）。"""
    st = _load()
    active = [k for k in COLLECT_KEYS if (st.get(k) or {}).get("ok") is False]
    if active:
        print("采集类告警已生效（%s），不重复发流程失败告警" % "、".join(active))
        return False
    _send(text or ("【流程失败】本轮 Actions 有步骤失败（自检 / 提交 / 镜像等），"
                   "采集健康检查未报异常。\n日志：https://github.com/santady/pulse-atlas/actions"),
          "监控流程失败")
    return True


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    st = _load()
    if cmd == "status":
        if not st:
            print("（还没有告警状态记录）")
            return
        for k in sorted(st):
            v = st[k]
            extra = ""
            if v.get("ok") is False:
                extra = "  fail_since=%s  已告警=%s" % (_fmt_ts(v.get("fail_since")),
                                                        "是" if v.get("alerted") else "否")
            print("%-16s %-4s at=%s  last_ok_at=%s%s  %s"
                  % (k, "OK" if v.get("ok") else "FAIL", _fmt_ts(v.get("at")),
                     _fmt_ts(v.get("last_ok_at")), extra, (v.get("why") or "")[:70]))
        return
    if cmd == "workflow-fail":
        workflow_fail(" ".join(sys.argv[2:]).strip())
        return
    if cmd == "test":
        # 通道自检：正常轮次成功时不发消息，所以「能不能收到」只能靠这条来验证。
        # 走的是和真正告警完全相同的一套渠道，不经过状态、不改 alert_state.json。
        _send("【告警通道自检】如果你收到这条，说明采集失败/断档时能正常通知到你。\n"
              "发送时间：%s\n本仓库：pulse-atlas" % time.strftime("%Y-%m-%d %H:%M"),
              "告警通道自检")
        print("若上面出现「未配置推送渠道」，说明这套 Secrets 一个都没配，"
              "告警只会留在 Actions 日志里。")
        return
    raise SystemExit("用法：python alert.py [status|test|workflow-fail]")


if __name__ == "__main__":
    main()
