#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""dsp平台主题监控 · 本地控制台

功能
  1. 搜索并添加主题（搜dsp平台主题库 → 选一个 → 写入 topics.json）
  2. 一键把改动同步到 GitHub（新主题下个时段由云端 Actions 采集）
  3. 从 GitHub 拉取云端写入的历史，查看任意主题的趋势曲线
     （2026-11-10 起可叠对照组：勾「对比昨天」叠同色虚线，下拉选「对比主题」叠别人）
  4. 双平台统一控制台：同一个 8899 端口同时提供dsp平台 /api/* 与note平台 /noteapi/*

用法
  python server.py           # http://127.0.0.1:8899
  python server.py 9000      # 指定端口

只依赖标准库 + monitor.py 已有的能力。
"""
import gzip
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anomaly_core
import common
import monitor
import topic_math
import note_server as xhs_srv   # note平台：业务函数复用，一个端口全家桶

HERE = os.path.dirname(os.path.abspath(__file__))
FRONTEND = os.path.join(HERE, "frontend", "dist")
API_SEARCH = "https://www.douyin.com/aweme/v1/web/challenge/search/"
CST = monitor.CST               # 北京时间，与云端用同一套
DAY = 86400

def default_cats():
    """分类清单从 topics.json 现场归纳：新加分类自动出现。
    写死必漂移——「影视/综艺/其他」就是烂掉的例子（库里从来没有过）。"""
    cats = []
    for t in load_topics():
        c = (t.get("category") or "").strip() or "未分类"
        if c not in cats:
            cats.append(c)
    return cats or ["男明星", "女明星"]

# API 状态中的构建标识。Python 不热重载，改完后端需重启本地服务。
BUILD = "2026-11-15.4"

_git_lock = threading.Lock()
_hist_lock = threading.Lock()
_douban_lock = threading.Lock()
_topics_lock = threading.Lock()
_overview_lock = threading.Lock()
_overview_cache = {"key": None, "rows": None, "cats": None, "last_ts": 0}
_hist_cache = {"mtime": None, "data": {}}
# git 可执行文件缓存 + 记住路径的小文件（从快捷方式启动时 PATH 里常常没有 git）
_GIT = {"path": None, "tried": False}
GIT_HINT = os.path.join(HERE, "git_path.txt")

# 搜索结果缓存：challenge/search 有隐性配额（连搜十几次就开始返回空列表），
# 同一个名字没必要每次都去撞，落盘存 7 天，重复搜立刻命中。
SEARCH_CACHE = os.path.join(HERE, "search_cache.json")
SEARCH_TTL = 7 * 86400
SEARCH_TTL_EMPTY = 6 * 3600      # 搜空的结果别记太久：万一是限流误判，几小时后还能重来
_search_lock = threading.Lock()
_search_cache = {"mtime": None, "data": {}}


class RateLimited(RuntimeError):
    """接口配额用完了。dsp平台不报错，只返回空列表，和「真没这个主题」一模一样，
    只能拿一个必定有主题的词去探一下来区分。"""


# ---------------------------------------------------------------- 基础读写

# 与 note_server 原来各有一份逐行相同的实现；收在 common.parse_cats。
parse_cats = common.parse_cats


def load_topics():
    with open(monitor.TOPICS_FILE, encoding="utf-8") as f:
        return json.load(f)


def invalidate_overview():
    """主题或历史变了以后让下一次 overview 重新计算。"""
    with _overview_lock:
        _overview_cache.update(key=None, rows=None, cats=None, last_ts=0)


def _save_topics_unlocked(topics):
    """临时文件 + os.replace：进程中断不会留下半截 JSON。"""
    path = monitor.TOPICS_FILE
    tmp = "%s.tmp.%d.%d" % (path, os.getpid(), threading.get_ident())
    try:
        with open(tmp, "w", encoding="utf-8", newline="\n") as f:
            json.dump(topics, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)
    finally:
        try:
            if os.path.exists(tmp):
                os.remove(tmp)
        except OSError:
            pass


def save_topics(topics):
    with _topics_lock:
        _save_topics_unlocked(topics)
    invalidate_overview()


def _mtime(path):
    try:
        return os.path.getmtime(path)
    except OSError:
        return 0


def history():
    """带 mtime 缓存的历史快照 {ch_id: [[ts, value], ...]}"""
    m = _mtime(monitor.HISTORY_GZ)
    with _hist_lock:
        if _hist_cache["mtime"] != m:
            _hist_cache.update(mtime=m, data=monitor.load_history())
        return _hist_cache["data"]


def invalidate_history():
    with _hist_lock:
        _hist_cache["mtime"] = None


def stamp(ts=None):
    return monitor.ts_label(ts, full=True) if ts else monitor.now_label()


# ---------------------------------------------------------------- git

def _find_git():
    """定位 git.exe。从桌面快捷方式启动时 PATH 往往没有 git（终端里有、图形界面没有），
    直接 subprocess 会抛 FileNotFoundError，把整个 /api/state 打成 500，页面直接白屏。
    顺序：PATH → 上次记下的路径 → WorkBuddy 自带 PortableGit → 常见安装位置。
    找到就写进 git_path.txt，下次从快捷方式启动也能认出来。"""
    if _GIT["tried"]:
        return _GIT["path"]
    _GIT["tried"] = True
    cands = [shutil.which("git")]
    try:
        with open(GIT_HINT, encoding="utf-8") as f:
            cands.append((f.read() or "").strip() or None)
    except OSError:
        pass
    res = os.environ.get("WORKBUDDY_RESOURCES_PATH")
    if res:
        cands.append(os.path.join(res, "vendor", "PortableGit", "mingw64", "bin", "git.exe"))
    for root in (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)"),
                 os.path.join(os.environ.get("LOCALAPPDATA") or "", "Programs")):
        if root:
            cands += [os.path.join(root, "Git", "cmd", "git.exe"),
                      os.path.join(root, "Git", "bin", "git.exe")]
    for c in cands:
        if not c:
            continue
        try:
            p = subprocess.run([c, "--version"], capture_output=True, text=True, timeout=10)
        except (OSError, subprocess.SubprocessError):
            continue
        if p.returncode == 0:
            _GIT["path"] = c
            try:
                with open(GIT_HINT, "w", encoding="utf-8") as f:
                    f.write(c)
            except OSError:
                pass
            return c
    return None


def git(*args, timeout=120):
    exe = _find_git()
    if not exe:
        return 127, "", ("找不到 git.exe（命令行里没有，常见安装位置也没有）。"
                         "把 git.exe 的完整路径写进项目下的 git_path.txt 就能恢复推送/拉取")
    try:
        p = subprocess.run([exe] + list(args), cwd=HERE,
                           capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as e:
        return 1, "", "%s: %s" % (type(e).__name__, e)
    return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()


_GIT_STATE = {"t": 0.0, "data": None}
GIT_TTL = 20.0           # 秒；这是给人看的状态，不必实时。点「同步/拉取」后会强制重算
_state_lock = threading.Lock()


def git_state(force=False):
    """仓库状态：改动文件、分支、ahead/behind、最后一次提交。

    两个要点：
    1) 改动用**内容比对**（git diff），不用 status 的状态位 ——
       Windows + core.autocrlf 下 status 会把内容完全相同的文件标成 M，一直显示「本地有改动」。
    2) 每算一次要起 4 个 git 子进程（Windows 上约 130ms），而 /api/state 是打开页面的
       第一个请求，直接算就是「点一下等 0.13 秒」。所以加 20 秒缓存，并在启动时预热一次；
       push/pull 后传 force=True 立刻重算，所以同步完看到的一定是新状态。
       git diff HEAD 一条就覆盖了「已暂存 + 未暂存」，比原来的 diff + diff --cached
       少一个进程。
    """
    if not force:
        with _state_lock:
            if _GIT_STATE["data"] is not None and time.time() - _GIT_STATE["t"] < GIT_TTL:
                return _GIT_STATE["data"]

    changed = []
    for args in (("diff", "--name-only", "HEAD"), ("ls-files", "--others", "--exclude-standard")):
        rc, out, _ = git(*args, timeout=30)
        if rc == 0:
            changed += [l for l in out.splitlines() if l.strip()]
    changed = [c for c in dict.fromkeys(changed)
               if not c.startswith("_") and c not in ("dy_cookie.txt",)]

    branch, ahead, behind = "main", 0, 0
    rc, sb, _ = git("status", "-sb", "-uno", timeout=30)   # 分支 + ahead/behind 一次拿到
    if rc == 0 and sb:
        first = sb.splitlines()[0]
        if first.startswith("## "):
            branch = first[3:].split("...")[0].strip() or "main"
        m = re.search(r"\[([^\]]+)\]", first)
        if m:
            for part in m.group(1).split(","):
                if "ahead" in part:
                    ahead = int(re.sub(r"\D", "", part) or 0)
                if "behind" in part:
                    behind = int(re.sub(r"\D", "", part) or 0)
    rc, last, _ = git("log", "-1", "--format=%h %ad %s", "--date=format:%m-%d %H:%M", timeout=30)
    snap = {"branch": branch, "changed": changed[:40], "dirty": len(changed),
            "ahead": ahead, "behind": behind, "last_commit": last if rc == 0 else "",
            "git_ok": bool(_find_git())}
    with _state_lock:
        _GIT_STATE.update(t=time.time(), data=snap)
    return snap


def sync_data_files():
    """从公开数据仓库（pulse-atlas-data#mirror）拉 15 天数据 + 全量归档。

    2026-11-27 起数据文件不再进代码仓库，git pull 拿不到 history 等文件；
    主题名单（topics.json / xhs_topics.json）仍归代码仓库管，这里不覆盖 ——
    名单刚在本机增删并推送过，数据仓库那份要等下一轮云端回写才追上。
    """
    tools_dir = os.path.join(HERE, "tools")
    if tools_dir not in sys.path:
        sys.path.insert(0, tools_dir)
    try:
        import sync_data
        sync_data.sync(HERE, git_exe=_find_git() or "git",
                       exclude=("topics.json", "xhs_topics.json"))
    except Exception as e:                      # noqa: BLE001
        return False, "数据仓库同步失败（检查网络后重试）：%s" % e
    return True, "数据文件已从数据仓库同步。"


MIRROR_DATA_BASE = "https://raw.githubusercontent.com/santady/pulse-atlas-data/mirror/data/"
# raw.githubusercontent 在国内常被 RST，jsDelivr 节点直连更稳；同一个文件按「谁新用谁」挑源。
MIRROR_BASES = (
    MIRROR_DATA_BASE,
    "https://fastly.jsdelivr.net/gh/santady/pulse-atlas-data@mirror/data/",
    "https://gcore.jsdelivr.net/gh/santady/pulse-atlas-data@mirror/data/",
    "https://cdn.jsdelivr.net/gh/santady/pulse-atlas-data@mirror/data/",
)
MIRROR_FILES = (
    "history.json.gz", "xhs_history.json.gz", "xhs_topic_discuss.json.gz",
    "report.md", "xhs_report.md", "alert_state.json",
    "xhs_discuss_status.json", "week_archive.json",
)
DATA_SYNC_MAX_AGE = 900            # 本地快照超过 15 分钟才去云端拉，避免每轮空转
_data_sync_lock = threading.Lock()
_last_data_sync = {"at": 0.0, "msg": ""}
_MIRROR_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/158.0.0.0 Safari/537.36")


def _mirror_opener():
    """urllib 默认不读 Windows 系统代理：直连 raw.githubusercontent 会被 RST。
    这里按注册表的 ProxyEnable/ProxyServer 建一个走系统代理的 opener。"""
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Internet Settings") as key:
            enabled = winreg.QueryValueEx(key, "ProxyEnable")[0]
            server = winreg.QueryValueEx(key, "ProxyServer")[0]
        if enabled and server:
            if "=" in server:
                pairs = dict(p.split("=", 1) for p in server.split(";") if "=" in p)
                server = pairs.get("https") or pairs.get("http") or ""
            if server:
                proxy = server if "://" in server else "http://" + server
                return urllib.request.build_opener(
                    urllib.request.ProxyHandler({"http": proxy, "https": proxy}))
    except Exception:                          # noqa: BLE001
        pass
    return urllib.request.build_opener()


def _mirror_get(base, name, opener, timeout=45):
    url = "%s%s?t=%d" % (base, name, int(time.time()))   # 破掉 CDN 的分钟级缓存
    req = urllib.request.Request(url, headers={
        "User-Agent": _MIRROR_UA, "Cache-Control": "no-cache", "Pragma": "no-cache"})
    with opener.open(req, timeout=timeout) as resp:
        return resp.read()


def _mirror_order(opener):
    """按各源 meta.json 的 updated 从新到旧排；一个都读不到就按默认顺序。"""
    scored = []
    for idx, base in enumerate(MIRROR_BASES):
        try:
            meta = json.loads(_mirror_get(base, "meta.json", opener, timeout=12).decode("utf-8"))
            scored.append((str(meta.get("updated") or ""), -idx, base))
        except Exception:                      # noqa: BLE001  单个源不通不影响排序
            continue
    if not scored:
        return list(MIRROR_BASES)
    scored.sort(reverse=True)
    return [base for _, _, base in scored]


def _history_latest_ts():
    try:
        hist = monitor.load_history()
    except Exception:                          # noqa: BLE001  文件坏掉时按「无数据」处理
        return 0
    latest = 0
    for snaps in hist.values():
        for s in snaps or ():
            try:
                latest = max(latest, int(s[0]))
            except Exception:                  # noqa: BLE001
                pass
    return latest


def sync_mirror_data(force=False, max_age=DATA_SYNC_MAX_AGE):
    """用 HTTP 从公开镜像直接拉数据文件，不依赖 git。

    为什么不用 tools/sync_data.py：那套要 git clone github.com:443，本机这条线时通时不通，
    失败就整轮白跑。这里改走多条 HTTP 源：先读各源 meta.json 看谁最新，再从最新的那份
    取数据；某个源被 RST（国内访问 raw 很常见）就自动换 jsDelivr 节点。
    逐个文件原子替换，任何一个失败都不会把本地数据写坏。
    """
    with _data_sync_lock:
        now = time.time()
        latest = _history_latest_ts()
        if not force and latest and now - latest < max_age:
            return False, "本地数据已是最新（%s）" % time.strftime("%H:%M", time.localtime(latest))
        opener = _mirror_opener()
        bases = _mirror_order(opener)
        got, errors = 0, []
        for name in MIRROR_FILES:
            blob = None
            for base in bases:
                try:
                    data = _mirror_get(base, name, opener)
                    if data:
                        blob = data
                        break
                except Exception as exc:       # noqa: BLE001  换下一个源
                    errors.append("%s@%s: %s" % (
                        name, urllib.parse.urlparse(base).netloc, str(exc)[:50]))
            if not blob:
                continue
            try:
                tmp = os.path.join(HERE, name + ".download")
                with open(tmp, "wb") as fh:
                    fh.write(blob)
                os.replace(tmp, os.path.join(HERE, name))
                got += 1
            except Exception as exc:           # noqa: BLE001
                errors.append("%s: 写入失败 %s" % (name, str(exc)[:60]))
        if got:
            invalidate_history()
            stamp = _history_latest_ts()
            _last_data_sync["at"] = now
            _last_data_sync["msg"] = "已同步 %d 个数据文件（%s）" % (
                got, urllib.parse.urlparse(bases[0]).netloc)
            note = ""
            if stamp and now - stamp > 3600:
                note = "；镜像可能还在缓存旧快照"
            return True, "已从云端镜像同步数据（最新快照 %s）%s" % (
                time.strftime("%m-%d %H:%M", time.localtime(stamp)) if stamp else "未知", note)
        return False, "云端镜像不可达：%s" % ("；".join(errors[:2]) or "无响应")


def _data_sync_loop():
    """后台每 5 分钟看一眼：本地快照落后就自动从镜像拉，控制台不用手动点「拉取」。"""
    while True:
        try:
            ok, msg = sync_mirror_data()
            if ok:
                print("[数据] " + msg, flush=True)
        except Exception as exc:               # noqa: BLE001
            print("!! 数据自动同步失败：%r" % (exc,), flush=True)
        time.sleep(300)


def git_pull():
    with _git_lock:
        steps = []
        # 数据文件以云端为准，先丢掉本地改动，免得 rebase 卡在二进制冲突上
        rc, dirty, _ = git("diff", "--name-only", timeout=60)
        data = [f for f in (dirty or "").splitlines() if _cloud_owned(f)]
        if data:
            git("checkout", "--", *data, timeout=60)
        # 代码与主题名单以 GitHub origin 为准（2026-11-26）：
        #   旧 Gitee 镜像已明显落后（本地 gitee/main 停在 11-25 的提交），
        #   继续从它 pull 会让控制台停在旧提交。写操作（git_push、立即采集）
        #   同样走 origin 的 fetch + push，所以本地历史不会被 rebase 到镜像分支再推回 GitHub。
        # 数据文件 2026-11-27 起只存数据仓库，代码仓库里没有 history 等文件，
        # 所以 pull 之后还要 sync_data_files() 从数据仓库补数据（2026-11-28 修复：
        # 只拉 origin 的话控制台「拉取」永远刷不出新数据）。
        # 最坏情况是网络失败：自动 stash 会保留本地改动，再点一次「拉取」即可。
        rc, out, err = git("fetch", "origin", "main", "--prune", timeout=60)
        if rc != 0:
            return False, "GitHub 拉取失败（检查网络后重试）：" + (err or out)
        rc, out, err = git("pull", "--rebase", "--autostash", "origin", "main", timeout=180)
        steps.append(out or err)
        if rc != 0:
            # 本地改动与远端冲突时先恢复，避免仓库卡在 rebase 中间态
            git("rebase", "--abort", timeout=60)
            return False, "拉取失败（本地有未提交的改动冲突）：\n" + (err or out)
        msg = "已从 GitHub 同步最新代码与主题名单。"
        if data:
            msg += "\n本地改动的 %s 已按云端版本覆盖。" % "、".join(data)
        ok2, msg2 = sync_data_files()
        msg += "\n" + msg2
        if not ok2:
            return False, msg + "\n" + "\n".join(s for s in steps if s)
        return True, msg + "\n" + "\n".join(s for s in steps if s)


DATA_FILES = ("history.json.gz", "history.json", "report.md",
              "xhs_history.json.gz", "xhs_report.md",
              "xhs_topic_discuss.json.gz", "xhs_discuss_status.json",
              "alert_state.json", "week_archive.json")


def _cloud_owned(f):
    """这些文件由云端 Actions 生成并提交，本地不要参与提交：
    二进制/报表跟 Actions 的版本必然冲突，一旦 commit 进去，rebase 就过不去。
    2026-11-07 修正：单平台 chart_*.png 已停产，现役是 combined_*.png（0 点轮
    云端重画），本地 /api/combine 出的图也不该推上去跟云端撞车。
    2026-11-11：note平台的历史、报表、讨论数轮次和告警状态也归云端——本机note平台
    采集会写这些文件，以前「同步到 GitHub」会把它们推上去，和并行采集互相覆盖。"""
    return (f in DATA_FILES
            or (f.endswith(".png")
                and (f.startswith("chart_") or f.startswith("xhs_chart_")
                     or f.startswith("combined_"))))


def git_push(message=None):
    with _git_lock:
        git("add", "-A")
        rc, staged, _ = git("diff", "--cached", "--name-only", timeout=60)
        data = [f for f in (staged or "").splitlines() if _cloud_owned(f)]
        notes = []
        if data:
            git("reset", "-q", "HEAD", "--", *data, timeout=60)   # 退出暂存
            git("checkout", "--", *data, timeout=60)              # 本地改动丢弃，以云端为准
            notes.append("数据文件（%s）归云端生成，未提交" % "、".join(data))
        rc, _, _ = git("diff", "--staged", "--quiet", timeout=60)
        if rc != 0:                                  # 有暂存改动
            if not message:
                # 信息别写死「更新主题」：git add -A 会把改到一半的代码一起收进来，
                # 用错信息回看就废了。看暂存里有没有 topics.json 再决定怎么说
                rc3, staged2, _ = git("diff", "--cached", "--name-only", timeout=60)
                touched = (staged2 or "").splitlines()
                if "topics.json" in touched:
                    message = "控制台：更新主题 %s" % datetime.now(CST).strftime("%m-%d %H:%M")
                else:
                    message = "控制台：同步本地改动 %s" % datetime.now(CST).strftime("%m-%d %H:%M")
            rc2, out2, err2 = git("commit", "-m", message, timeout=60)
            if rc2 != 0:
                return False, "提交失败：\n" + (err2 or out2)
            notes.append("已提交本地改动")
        rc, out, err = git("fetch", "origin", "main", "--prune", timeout=180)
        if rc != 0:
            return False, "git fetch 失败：" + (err or out)
        rc, o1, e1 = git("pull", "--rebase", timeout=180)
        if rc != 0:
            git("rebase", "--abort", timeout=60)
            return False, "与远端冲突，已回滚本次拉取：\n" + (e1 or o1)
        rc, out, err = git("push", timeout=180)
        if rc != 0:
            return False, "推送失败：\n" + (err or out)
        notes.append("已推送到 GitHub")
        return True, "；".join(notes) + "。"


# ---------------------------------------------------------------- 主题名单自动同步

def sync_topic_files(message=None):
    """增删主题后立刻把名单推到 GitHub（2026-11-15 用户要求，对齐 App 的直写主库）。

    只 `git add -- topics.json xhs_topics.json`，不碰工作区里改到一半的代码/文档；
    pull 用 --autostash，本机常有别的未提交改动，普通 rebase 会被「unstaged changes」卡住。
    返回 (ok, 说明)：失败时本地删/加已经生效，提交可能留在本地，点顶栏「同步到 GitHub」能补推。
    """
    with _git_lock:
        files = [n for n in ("topics.json", "xhs_topics.json")
                 if os.path.isfile(os.path.join(HERE, n))]
        if not files:
            return False, "找不到主题名单文件"
        rc, out, err = git("add", "--", *files, timeout=60)
        if rc != 0:
            return False, "名单已改，但 git add 失败：%s" % (err or out)
        rc, staged, _ = git("diff", "--cached", "--name-only", timeout=60)
        if not (staged or "").strip():
            return True, "名单没有变化，未产生新提交"
        if not message:
            message = "控制台：主题名单更新 %s" % datetime.now(CST).strftime("%m-%d %H:%M")
        rc, out, err = git("commit", "-m", message, timeout=60)
        if rc != 0:
            return False, "名单已改，但提交失败：%s" % (err or out)
        rc, out, err = git("fetch", "origin", "main", "--prune", timeout=120)
        if rc != 0:
            return False, "已提交，但拉取远端失败（点「同步到 GitHub」重试）：%s" % (err or out)
        rc, o1, e1 = git("pull", "--rebase", "--autostash", timeout=180)
        if rc != 0:
            git("rebase", "--abort", timeout=60)
            return False, "已提交，但与远端同步失败（点「同步到 GitHub」重试）：%s" % (e1 or o1)
        rc, out, err = git("push", timeout=180)
        _GIT_STATE["t"] = 0.0      # 顶栏的 ahead/behind 立刻重算，别让徽标显示「领先 1」
        if rc != 0:
            return False, "已提交，但推送失败（点「同步到 GitHub」重试）：%s" % (err or out)
        return True, "已推送 GitHub，云端下一轮按新名单采"


def after_topic_change(res, message=None):
    """给接口返回挂上 sync 结果，并把结果拼进 msg —— 前端 toast 直接就能看见成功/失败。"""
    ok, detail = sync_topic_files(message)
    res["sync"] = {"ok": ok, "msg": detail}
    res["msg"] = ((res.get("msg") or "") + "；" + detail).strip("；")
    return res


# ---------------------------------------------------------------- 云端采集

# 「立即采集」派发的是 GitHub Actions 的 monitor.yml（workflow_dispatch）。
# 为什么不在本机跑：history.json.gz / report.md / chart_*.png 这几个文件归云端生成，
# git_push() 特意把它们踢出提交范围（见 _cloud_owned），本机一旦开始提交就会跟
# Actions 抢同一个文件，rebase 必然冲突。所以采集留在云端，控制台只负责三件事：
# 先把本地改动推上去 → 派发一次 → 跑完把数据拉回来。
#
# 凭据不额外存：一直用 git credential helper 里那份（gho_ OAuth，scope 含 workflow）。

_RUN = {"since": None}        # 本控制台最近一次派发的时刻；None = 还没派过


def gh_creds():
    """取 (仓库 slug, 令牌)。从 git remote 与 git credential 里现读，不落盘。"""
    slug = None
    rc, out, _ = git("remote", "get-url", "origin", timeout=30)
    if rc == 0 and out:
        m = re.search(r"github\.com[:/]([^/\s]+/[^/\s]+?)(?:\.git)?\s*$", out.strip())
        if m:
            slug = m.group(1)
    token = None
    exe = _find_git()
    if exe:
        try:
            p = subprocess.run([exe, "credential", "fill"], cwd=HERE,
                               input="protocol=https\nhost=github.com\n\n",
                               capture_output=True, text=True, timeout=25)
            for line in (p.stdout or "").splitlines():
                if line.startswith("password="):
                    token = line[len("password="):].strip()
        except (OSError, subprocess.SubprocessError):
            pass
    return slug, token


def gh_api(path, payload=None):
    slug, token = gh_creds()
    if not slug:
        raise RuntimeError("读不到 git remote，认不出仓库是哪个")
    if not token:
        raise RuntimeError("git credential 里没有 GitHub 凭据。先在命令行里 git push 登录一次")
    url = "https://api.github.com/repos/%s%s" % (slug, path)
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET")
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Accept", "application/vnd.github+json")
    req.add_header("X-GitHub-Api-Version", "2022-11-28")
    if data:
        req.add_header("Content-Type", "application/json; charset=utf-8")
    try:
        with urllib.request.urlopen(req, timeout=40) as r:
            return r.status, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        body = ""
        try:
            body = e.read().decode("utf-8", "replace")
        except OSError:
            pass
        return e.code, body
    except Exception as e:
        raise RuntimeError("连不上 GitHub：%s" % e)


def gh_hint(code, body):
    try:
        msg = json.loads(body or "{}").get("message", "")
    except (ValueError, AttributeError):
        msg = (body or "")[:160]
    if code == 401:
        return "GitHub 不认本机的凭据（git credential 里那份过期了？）"
    if code == 403:
        if "Resource not accessible" in (body or "") or "workflow" in msg.lower():
            return "本机令牌没有 workflow 权限，派发不了采集"
        return "GitHub 拒绝了（HTTP 403）：" + msg
    if code == 404:
        return "找不到 monitor.yml，或仓库名不对"
    return "GitHub 返回 HTTP %d：%s" % (code, msg)


def dispatch_collect():
    """派发一次云端采集。返回 (ok, msg)。"""
    st, body = gh_api("/actions/workflows/monitor.yml/dispatches", {"ref": "main"})
    if st not in (200, 201, 204):
        return False, gh_hint(st, body)
    _RUN["since"] = time.time()
    return True, "已派发给云端 Actions，跑完会自动把数据提交到仓库"


def run_status():
    """最近一次云端采集跑到哪了。

    两种情形分开看，别混：
      · 本控制台派过（since 有值）→ 只认派发时刻之后创建的 run，那才是这一轮
      · 没派过 → 只认「还在跑」的那轮（接上刷新前那一次）。
        已经跑完的旧轮次不能认，否则一刷新页面就自动去拉一次。
    """
    st, body = gh_api("/actions/workflows/monitor.yml/runs?per_page=5&event=workflow_dispatch")
    if st != 200:
        return {"ok": False, "found": False, "msg": gh_hint(st, body)}
    try:
        runs = json.loads(body or "{}").get("workflow_runs") or []
    except ValueError:
        runs = []
    since = _RUN["since"]
    best = None
    for r in runs:                      # 列表按创建时间倒序，先命中就是最新的那个
        created = r.get("created_at") or ""
        # GitHub 回的是 UTC 的 ISO 串（…Z），要按 UTC 解再换时间戳，
        # 拿本地时区解会差 8 小时，结果是「派发了却一直说没找到」
        try:
            ts = datetime.strptime(created[:19], "%Y-%m-%dT%H:%M:%S").replace(
                tzinfo=timezone.utc).timestamp()
        except (ValueError, TypeError):
            continue
        if since is not None:
            if ts < since - 5:
                continue
            best = r
            break
        if (r.get("status") or "") != "completed" and time.time() - ts < 30 * 60:
            best = r
            break
    if not best:
        return {"ok": True, "found": False, "dispatched": since is not None}
    return {
        "ok": True,
        "found": True,
        "dispatched": since is not None,
        "run_id": best.get("id"),
        "run_url": best.get("html_url") or "",
        "status": best.get("status") or "",
        "conclusion": best.get("conclusion") or "",
        "created_at": best.get("created_at") or "",
    }


# ---------------------------------------------------------------- dsp平台

def _search_raw(keyword, limit=12):
    """直接打dsp平台搜索接口，不读写缓存"""
    q = urllib.parse.urlencode({
        "keyword": keyword, "aid": "6383", "device_platform": "webapp",
        "channel": "channel_pc_web", "pc_client_type": 1,
        "version_code": "170400", "count": str(limit),
    })
    raw = monitor._get(API_SEARCH + "?" + q, monitor.COOKIE or None, tries=1)
    d = json.loads(raw)
    code = d.get("status_code")
    if code not in (0, None):
        if code == 2483:
            raise RuntimeError("搜索接口要求登录：请确认项目目录下的 dy_cookie.txt 是有效 Cookie")
        raise RuntimeError("搜索接口返回 status_code=%s" % code)
    out = []
    for it in d.get("challenge_list") or []:
        ci = it.get("challenge_info") or {}
        cid = str(ci.get("cid") or "")
        if not cid or not ci.get("cha_name"):
            continue
        out.append({
            "ch_id": cid,
            "name": ci.get("cha_name"),
            "value": int(ci.get("view_count") or 0),
            "users": int(ci.get("user_count") or 0),
        })
    return out


def _load_search_cache_unlocked():
    """调用方必须已持有 _search_lock。"""
    m = _mtime(SEARCH_CACHE)
    if _search_cache["mtime"] != m:
        try:
            with open(SEARCH_CACHE, encoding="utf-8") as f:
                data = json.load(f)
        except Exception:
            data = {}
        _search_cache.update(mtime=m, data=data)
    return _search_cache["data"]


def _load_search_cache():
    with _search_lock:
        return _load_search_cache_unlocked()


def _save_search_cache_unlocked(d):
    """调用方必须已持有 _search_lock。"""
    try:
        tmp = SEARCH_CACHE + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
        os.replace(tmp, SEARCH_CACHE)
        _search_cache["mtime"] = os.path.getmtime(SEARCH_CACHE)
        _search_cache["data"] = d
    except Exception:
        pass


def search_cache_put(kw, items):
    # 读改写必须在同一把锁里：两个并发搜索同时落盘时，后写的不能把先写的结果盖掉。
    with _search_lock:
        d = dict(_load_search_cache_unlocked())
        d[kw] = {"ts": int(time.time()), "items": items}
        if len(d) > 3000:                      # 别让它无限长
            for k in sorted(d, key=lambda k: d[k].get("ts", 0))[:len(d) - 3000]:
                d.pop(k, None)
        _save_search_cache_unlocked(d)


def api_search(keyword, limit=12, use_cache=True):
    kw = (keyword or "").strip()
    if not kw:
        return []
    if use_cache:
        hit = _load_search_cache().get(kw)
        ttl = SEARCH_TTL if (hit or {}).get("items") else SEARCH_TTL_EMPTY
        if hit and time.time() - hit.get("ts", 0) < ttl:
            return list(hit.get("items") or [])

    items = _search_raw(kw, limit)
    if not items:
        # 空列表可能是「真没这个主题」，也可能是配额用完了。拿一个必定有主题的词探一下：
        # 探针也空 → 是限流，抛出去让前端提示重试，别把它当成「没搜到」骗用户。
        time.sleep(1.0)
        if not _search_raw("肖战", 3):
            raise RateLimited("dsp平台主题搜索接口正在限流")
    search_cache_put(kw, items)
    return items


def topic_lookup(keyword, use_cache=True):
    """新增主题的跨平台候选：dsp平台 + note平台一次搜完。

    返回结构固定为 {ok, query, rows:[{platform,id,name,value,added,source}], errors:{dy,xhs}}。
    单个平台失败不拖垮另一边：前端可以只选成功的平台，或退回贴链接。
    """
    kw = (keyword or "").strip()
    if not kw:
        raise ValueError("请输入主题名称")
    qkey = kw.casefold()
    rows, seen = [], set()

    def push(platform, tid, name, value, source, added):
        tid = str(tid or "").strip()
        name = str(name or "").strip()
        if not tid or not name:
            return
        key = platform + ":" + tid
        if key in seen:
            return
        seen.add(key)
        rows.append({"platform": platform, "id": tid, "name": name,
                     "value": int(value or 0), "source": source,
                     "added": bool(added)})

    # 本地名单先出：搜索接口限流/xhs cookie 失效时，至少能看见已在监控的
    for t in load_topics():
        if qkey in (t.get("name") or "").casefold():
            push("dy", t.get("ch_id"), t.get("name"), 0, "本地名单", True)
    for t in xhs_srv.load_topics():
        if qkey in (t.get("name") or "").casefold():
            push("xhs", t.get("page_id"), t.get("name"), 0, "本地名单", True)

    dy_ids = {str(t.get("ch_id")) for t in load_topics()}
    xhs_ids = {str(t.get("page_id")) for t in xhs_srv.load_topics()}
    errors = {}

    def dy_search():
        try:
            return api_search(kw, use_cache=use_cache)
        except Exception as e:
            errors["dy"] = str(e)
            return []

    def xhs_search():
        try:
            return list((xhs_srv.search_topics(kw) or {}).get("rows") or [])
        except Exception as e:
            errors["xhs"] = str(e)
            return []

    with ThreadPoolExecutor(max_workers=2) as pool:
        dy_f = pool.submit(dy_search)
        xhs_f = pool.submit(xhs_search)
        dy_items = dy_f.result()
        xhs_items = xhs_f.result()

    for it in dy_items:
        push("dy", it.get("ch_id"), it.get("name"), it.get("value"),
             "dsp平台搜索", str(it.get("ch_id")) in dy_ids)
    for it in xhs_items:
        push("xhs", it.get("page_id"), it.get("name"), it.get("views"),
             "note平台搜索", str(it.get("page_id")) in xhs_ids)

    def rank(row):
        name = row["name"].casefold()
        exact = 0 if name == qkey else 1
        return (exact, -row["value"], row["platform"])

    rows.sort(key=rank)
    return {"ok": True, "query": kw, "rows": rows, "errors": errors}


def parse_ch_id(raw):
    """从「纯 ID / 主题链接 / 分享文案」里抠出 ch_id"""
    s = str(raw or "").strip()
    if not s:
        return ""
    m = re.search(r"/hashtag/(\d{6,25})", s)
    if m:
        return m.group(1)
    if re.fullmatch(r"\d{6,25}", s):
        return s
    m = re.search(r"(?<!\d)(\d{15,25})(?!\d)", s)   # 主题 ID 都是 16–19 位
    return m.group(1) if m else ""


# note平台那套（page_id 解析 / 搜狗反查）暂时**隔离在 xhs.py** 里，这边一行都没有 ——
# 后续合并note平台时再把它接进来。


def expand_short_link(raw):
    """v.douyin.com 短链 → 跟一次跳转，看最终地址里有没有 hashtag/<id>"""
    s = str(raw or "").strip()
    m = re.search(r"https?://v\.douyin\.com/\S+", s)
    if not m:
        return ""
    try:
        req = urllib.request.Request(m.group(0), headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=8) as r:
            return parse_ch_id(r.geturl())
    except Exception:
        return ""


def verify_topic(ch_id, platform="douyin"):
    """用详情接口（失败退主题页）确认主题 ID 有效并取官方名"""
    val, name = monitor.fetch_view(ch_id, platform)
    return val, (name or "").strip()


# ---------------------------------------------------------------- 数据组装

# 与 note_server 原来各有一份逐行相同的实现；收在 common.thin（列表迷你曲线采样）。
_thin = common.thin


def _overview_key(include_spark):
    return (_mtime(monitor.TOPICS_FILE), _mtime(monitor.HISTORY_GZ),
            bool(include_spark))


def _build_overview(include_spark):
    """按当前 topics/history 计算整张表；只在缓存未命中时执行。"""
    topics = load_topics()
    hist = history()
    rows = []
    last_ts = 0
    for t in topics:
        ch = str(t.get("ch_id") or "")
        snaps = sorted(hist.get(ch) or [], key=lambda s: s[0])
        if snaps:
            last_ts = max(last_ts, snaps[-1][0])
        # 列表小字与统计卡都是「近 24 小时」；只有中间的趋势曲线看每 2 小时增量
        # （那条线是前端拿相邻快照自己算的，这里不提供）。
        # strict=False：页面口径。「24 小时以上」的数据（跨度超 30 小时、基准退到
        # 好几天前）在这里不作废，只把真实跨度带出去让页面标注出来；
        # 出图/报表那条路仍然严格丢弃。其余路径不受出图规则影响。
        #
        # 同一个主题的所有 delta_* 共用一份自动采集快照，避免每个窗口都重新
        # 扫一遍 is_auto_ts（79 个主题 × 8 个窗口，原来重复过滤很多次）。
        auto = monitor.auto_snaps(snaps)
        auto_filter = lambda _snaps: auto
        d1, s1, base1 = monitor.delta_window(
            snaps, DAY, 0, 30, strict=False, auto_filter=auto_filter)
        # 列表页环比：以今天 24h 窗口的基准快照为终点，再往前取昨天那一段
        d1p, s1p = monitor.prev_day_delta(snaps, base1, auto_filter=auto_filter)
        qoq, qoq_delta = monitor.qoq_of(d1, s1, d1p, s1p)
        d12, s12, base12 = monitor.delta_window(
            snaps, 12 * 3600, 0, 15, strict=False, auto_filter=auto_filter)
        # 12h 环比：今天 12h 窗口 vs 紧接着的上一段 12h 窗口
        d12p, s12p = monitor.prev_window_delta(snaps, base12, 12 * 3600, 9, 15,
                                                strict=False, auto_filter=auto_filter)
        d12qoq, d12qoq_delta = monitor.qoq_of(d12, s12, d12p, s12p,
                                               span_lo=9, span_hi=15,
                                               min_prev=10000)
        # 1 小时增量：按最近一档整点快照算；跨度明显偏离 1 小时就留空，别拿 2 小时充数
        h1, s1h, base1h = monitor.delta_window(
            snaps, 3600, 0.75, 1.5, strict=True, auto_filter=auto_filter)
        # 1h 环比：这一小时 vs 上一小时；上一小时增量 ≥1000 才给百分比
        h1p, s1hp = monitor.prev_window_delta(snaps, base1h, 3600, 0.75, 1.5,
                                              strict=True, auto_filter=auto_filter)
        h1qoq, h1qoq_delta = monitor.qoq_of(h1, s1h, h1p, s1hp,
                                             span_lo=0.75, span_hi=1.5,
                                             min_prev=1000)
        d7, s7, base7 = monitor.delta_window(
            snaps, 7 * DAY, 144, 216, strict=False, auto_filter=auto_filter)
        # 7d 环比：当前 7 天窗口 vs 紧挨着的上一段 7 天窗口
        d7p, s7p = monitor.prev_window_delta(snaps, base7, 7 * DAY, 144, 216,
                                            strict=False, auto_filter=auto_filter)
        d7qoq, d7qoq_delta = monitor.qoq_of(d7, s7, d7p, s7p,
                                             span_lo=144, span_hi=216,
                                             min_prev=10000)
        d30, _, _ = monitor.delta_window(
            snaps, 30 * DAY, 600, 800, strict=False, auto_filter=auto_filter)
        users_metrics = None
        if snaps and len(snaps[-1]) > 2 and snaps[-1][2] is not None:
            user_snaps = [(s[0], s[2]) for s in auto
                          if len(s) > 2 and s[2] is not None]
            users_metrics = monitor.metric_windows(user_snaps)
        # 参与人数的新增单独算：第三列可能是 null（网页兜底那轮），不能套播放量那套
        du1, us1, _ = monitor.delta_users(
            snaps, 24, 0, 30, strict=False, auto_filter=auto_filter)
        row = {
            "name": t.get("name") or ch,
            "ch_id": ch,
            "cat": t.get("category") or "未分类",
            "cats": list(t.get("categories") or [t.get("category") or "未分类"]),
            "platform": monitor.platform_of(t),
            "value": snaps[-1][1] if snaps else None,
            "ts": snaps[-1][0] if snaps else None,
            # 参与人数是快照第三列；老快照只有两列，读出来是 None（不知道，不是 0）
            "users": snaps[-1][2] if snaps and len(snaps[-1]) > 2 else None,
            "users_metrics": users_metrics,
            "du1": du1, "uspan1": round(us1, 1) if us1 else None,
            "d1": d1, "span1": round(s1, 1) if s1 else None,
            # 环比（今天 24h vs 昨天 24h）：算不出来就是 None，页面写「—」
            "d1_prev": d1p, "span_prev": round(s1p, 1) if s1p else None,
            "qoq": round(qoq, 1) if qoq is not None else None,
            "qoq_delta": qoq_delta,
            "d12": d12, "span12": round(s12, 1) if s12 else None,
            "d12_prev": d12p, "span12_prev": round(s12p, 1) if s12p else None,
            "d12qoq": round(d12qoq, 1) if d12qoq is not None else None,
            "d12qoq_delta": d12qoq_delta,
            "h1": h1, "span1h": round(s1h, 1) if s1h else None,
            "h1_prev": h1p, "span1h_prev": round(s1hp, 1) if s1hp else None,
            "h1qoq": round(h1qoq, 1) if h1qoq is not None else None,
            "h1qoq_delta": h1qoq_delta,
            "d7": d7, "span7": round(s7, 1) if s7 else None,
            "d7_prev": d7p, "span7_prev": round(s7p, 1) if s7p else None,
            "d7qoq": round(d7qoq, 1) if d7qoq is not None else None,
            "d7qoq_delta": d7qoq_delta,
            "d30": d30,
            "n": len(snaps),
        }
        # 2026-11-08 起桌面端左侧列表不再画迷你曲线；新页面请求 ?spark=0，
        # 旧页面不传时仍返回，避免接口契约突然少字段。
        if include_spark:
            row["spark"] = _thin([[s[0], s[1]] for s in snaps[-120:]])
        rows.append(row)
    cats = []
    for r in rows:
        for c in (r.get("cats") or [r["cat"]]):
            if c not in cats:
                cats.append(c)
    for c in default_cats():
        if c not in cats:
            cats.append(c)
    return rows, cats, last_ts


def overview(include_spark=True):
    key = _overview_key(include_spark)
    with _overview_lock:
        if _overview_cache["key"] == key and _overview_cache["rows"] is not None:
            rows = _overview_cache["rows"]
            cats = _overview_cache["cats"]
            last_ts = _overview_cache["last_ts"]
        else:
            rows, cats, last_ts = _build_overview(include_spark)
            _overview_cache.update(key=key, rows=rows, cats=cats, last_ts=last_ts)
    # 单平台 chart_*.png 2026-11-05 起停用，发帖/画廊现在只看双平台合成图。
    # 结构与note平台端一致：{f, t}，前端画廊可直接复用。
    pngs = [{"f": f, "t": stamp(os.path.getmtime(os.path.join(HERE, f)))}
            for f in sorted(os.listdir(HERE))
            if f.startswith("combined_") and f.endswith(".png")]
    report_mtime = None
    try:
        report_mtime = stamp(os.path.getmtime(monitor.REPORT_FILE))
    except OSError:
        pass
    return {
        "topics": rows,
        "cats": cats,
        "meta": {
            "last_ts": last_ts,
            "last_time": stamp(last_ts) if last_ts else "—",
            "report_time": report_mtime or "—",
            "count": len(rows),
            "pngs": pngs,
            "git": git_state(),
            "cookie": "已配置" if monitor.COOKIE else "未配置",
        },
    }


def _xhs_points_for_name(name, t0, t1):
    """同名note平台主题在 [t0, t1] 的浏览量序列（趋势图「叠加note平台」用）。

    量级和播放量不同，同轴看的是**走势形状**，不是绝对值比大小；
    区间内不足两个点就没有对照意义，返回 None。
    """
    name = (name or "").strip()
    if not name:
        return None
    t = next((x for x in xhs_srv.load_topics()
              if (x.get("name") or "").strip() == name and x.get("page_id")), None)
    if not t:
        return None
    snaps = sorted(xhs_srv.history().get(str(t["page_id"])) or [], key=lambda s: s[0])
    pts = [[s[0], s[1]] for s in snaps
           if t0 <= s[0] <= t1 and len(s) > 1 and s[1] is not None]
    if len(pts) < 2:
        return None
    return {
        "ch_id": "xhs:" + str(t["page_id"]),
        "name": name,
        "cat": t.get("category") or "",
        "cats": list(t.get("categories") or [t.get("category") or "未分类"]),
        "platform": "xhs",
        "du1": None, "uspan1": None,
        "points": pts,
    }


def series(ch_ids, days, from_ts=None, to_ts=None, with_xhs=False):
    hist = history()
    topics = {str(t.get("ch_id")): t for t in load_topics()}
    out = []
    seen_xhs = set()
    for ch in ch_ids:
        snaps = sorted(hist.get(ch) or [], key=lambda s: s[0])
        if snaps:
            if from_ts is not None:
                # 自定义起止：按真实时间裁剪，不再用「最新一条往前推 N 天」。
                end = to_ts if to_ts is not None else snaps[-1][0]
                snaps = [s for s in snaps if from_ts <= s[0] <= end]
            else:
                cutoff = snaps[-1][0] - days * DAY
                snaps = [s for s in snaps if s[0] >= cutoff - 3600]
        t = topics.get(ch) or {}
        # 统计卡要「参与人数近 24 小时新增」，跟前端自己算播放量增量不同：
        # 第三列可能是 null，判定逻辑必须和 monitor 保持一致，所以放后端算
        du1, us1, _ = monitor.delta_users(snaps, 24, 0, 30, strict=False)
        out.append({
            "ch_id": ch,
            "name": t.get("name") or ch,
            "cat": t.get("category") or "",
            "cats": list(t.get("categories") or [t.get("category") or "未分类"]),
            "platform": monitor.platform_of(t),
            "du1": du1, "uspan1": round(us1, 1) if us1 else None,
            "points": snaps,
        })
        # 双平台同图（2026-11-14）：同名note平台主题作为对照序列跟在主序列后面，
        # 前端画成同色虚线。同名多条dsp平台主题（黄景瑜有两个页）只带一条note平台，不重复。
        if with_xhs and snaps:
            if from_ts is not None:
                w0, w1 = from_ts, to_ts if to_ts is not None else snaps[-1][0]
            else:
                w0, w1 = snaps[-1][0] - days * DAY - 3600, snaps[-1][0]
            xs = _xhs_points_for_name(t.get("name"), w0, w1)
            if xs and xs["ch_id"] not in seen_xhs:
                seen_xhs.add(xs["ch_id"])
                out.append(xs)
    return out


# ---------------------------------------------------------------- 异常分析

# 异常判定阈值（2026-11-04 下调）。
# 原来是 z≥4、倍数≥3、绝对量≥800 万，实测近 24 小时 574 个区间里**一段都命中不了** ——
# 阈值高到等于没开这个功能。现在放到 z≥2.5、2 倍、300 万，同一份数据能挑出 4 段
# （许飞 +6,547万/2.27×、厉娜 +5,574万/2.14×、张元英 +1,211万/2.25×、檀健次 +330万/2.88×），
# 都是「明显超出自己常态」的量级，几十万的小抖动仍然进不来（绝对量门槛挡着）。
ANOMALY_Z = 2.5
ANOMALY_MULT = 2.0
ANOMALY_MIN_DELTA = 3e6
# 回落（累计播放量变少）现在也算异常，不再只塞进 drops 当噪声、并进下一段一起算。
# 幅度门槛 100 万：再小的多半是接口返回旧值，或者网页兜底只精确到 0.1 亿的取整误差。
ANOMALY_DROP_MIN = 1e6
# 短时异动：最近一小时的「脉冲」单独抓，不要求当天已经攒够 6 个区间。
# 2026-11-13 用户要求：8-9 点这种 1h 环比 +652% 不能再被「区间不够」直接漏掉。
# 仍卡绝对量 100 万和上一小时 1 万，避免小基数把百分比放大成噪声。
SHORT_QOQ = 300.0
SHORT_MIN_DELTA = 1e6
SHORT_MIN_PREV = 10000


def _day_start():
    """「当天」的起点：北京时间（东八区）0 点。异常分析只看今天。"""
    return int((time.time() + 8 * 3600) // 86400 * 86400 - 8 * 3600)


def analyze(z=ANOMALY_Z, mult=ANOMALY_MULT,
            min_delta=ANOMALY_MIN_DELTA, drop_min=ANOMALY_DROP_MIN,
            short_qoq=SHORT_QOQ, short_min_delta=SHORT_MIN_DELTA,
            short_min_prev=SHORT_MIN_PREV):
    """找「疑似注水」与「数据倒扣」的时段。只做统计判断，不下结论。

    **只分析当天**（北京时间 0 点起，2026-11-09 定）。沿革：原来默认 7 天，
    界面上要的是「最近有没有异常」—— 7 天的窗口会把几天前的旧账一直翻出来，
    看的人还得自己去认日期；先收窄成 24 小时，再收窄成「当天」，
    列表时段全是今天的日期，连昨天深夜的旧账也不再翻出来。
    当天窗口内样本仍够：两小时一轮，白天通常 6~12 个点、5~11 个区间
    （门槛是 6 个区间；凌晨刚过时部分主题会进「未判定」，界面上的
    「分析 53/53 个主题」能直接看出差多少）。

    口径：
      1) 相邻快照折成「每小时增速」，间隔 <0.5h（本地连点）或 >6h（跨断档）的跳过——
         跨度不知道就别把中间的增长都算到一段上
      2) 基线取该主题自身增速的**中位数**，离散度用 **MAD** 折稳健标准差。
         均值和标准差会被尖峰自己带偏（一个 10 倍的尖峰能把标准差拉大 3 倍），真尖峰反而检不出来
      3) 连续几个区间同时远超基线，合并成一段，免得一个尖峰报成好几条
      4) **增长率为负的回落也算异常**（kind="drop"）：从高点掉到最低点合成一段，
         幅度过 drop_min 就单列。累计播放量只增不减，掉了要么是接口返旧值/取整误差，
         要么是真被删了，哪一种都该看一眼，不该像以前那样并进下一段藏起来
      5) 同时段很多主题一起涨，更像平台口径变化或采集抖动，单独标出来
      6) **短时异动另列**（short_rule / shorts）：最近一小时增量相对上一小时
         环比 ≥300%，且本小时增量 ≥100 万；它不要求当天攒够 6 个区间，
         专门抓上午样本少时被「未判定」漏掉的脉冲，不等同于持续注水

    阈值默认取模块常量，参数留着只为工具里扫参用（tools/ 下没有正式入口，别在调用处乱传）。
    """
    hist = history()
    topics = {str(t.get("ch_id")): t for t in load_topics()}
    segs, drops, shorts = [], [], []
    judged = scanned = stale_total = 0
    for ch, snaps in hist.items():
        t = topics.get(ch)
        if not t:
            continue                                   # 已从列表移除的主题不参与
        snaps = sorted(snaps, key=lambda s: s[0])
        # 短时异动先算：它不依赖当天 6 个区间，空腹的上午也能抓最近一小时脉冲。
        sm = monitor.short_move(snaps, qoq=short_qoq,
                                min_delta=short_min_delta,
                                min_prev=short_min_prev)
        if sm:
            sm.update({"ch_id": ch, "name": t.get("name") or ch,
                       "cat": t.get("category") or "未分类",
                       "cats": list(t.get("categories")
                                    or [t.get("category") or "未分类"])})
            shorts.append(sm)
        if len(snaps) < 8:
            continue
        pts = [s for s in snaps if s[0] >= _day_start()]
        if len(pts) < 2:
            continue                               # 今天还没采到两个点，无从判定

        # 区间折算 / 基线 / 分段在 anomaly_core（与note平台端共用一份，2026-11-14 抽取）
        res = anomaly_core.analyze_snaps(
            pts, id_key="ch_id", id_val=ch,
            name=t.get("name") or ch, cat=t.get("category") or "未分类",
            cats=list(t.get("categories") or [t.get("category") or "未分类"]),
            z=z, mult=mult, min_delta=min_delta, drop_min=drop_min)
        # 回落总账：攒够 6 个区间前发生的回落也记账（界面拿 drop_count 与
        # 列表里 drop 段数相减，提示「另有 N 处回落不足 100 万」）
        for (t1, t2, dd) in res["raw_drops"]:
            drops.append({"ch_id": ch, "name": t.get("name") or ch,
                          "cat": t.get("category") or "未分类",
                          "cats": list(t.get("categories")
                                       or [t.get("category") or "未分类"]),
                          "ts": t2, "delta": dd})
        if not res["judged"]:
            continue
        judged += 1
        scanned += res["n_iv"]
        stale_total += res["stale"]
        segs.extend(res["drops"])
        segs.extend(res["spikes"])

    # 同一时段有多少别的主题也在涨（回落不参与：几处同时掉更像是采集抖动，另说）
    for s in segs:
        if s.get("kind") == "drop":
            s["coincide"], s["globalish"] = 0, False
            continue
        s["coincide"] = sum(1 for o in segs
                            if o.get("kind") != "drop" and o["ch_id"] != s["ch_id"]
                            and o["start"] < s["end"] and s["start"] < o["end"])
        s["globalish"] = s["coincide"] >= max(3, judged * 0.3)
    segs.sort(key=lambda x: -x["excess"])
    shorts.sort(key=lambda x: (-x["qoq"], -x["delta"]))

    return {
        "ok": True, "days": 1, "judged": judged, "intervals": scanned,
        "topics_total": len(topics),
        "items": segs[:30], "segments": len(segs),
        "shorts": shorts[:20], "short_count": len(shorts),
        "drops": sorted(drops, key=lambda x: x["delta"])[:10],
        "drop_count": len(drops),
        "drop_listed": sum(1 for s in segs if s.get("kind") == "drop"),
        "stale": stale_total,
        "rule": {"z": z, "mult": mult, "min_delta": int(min_delta), "drop_min": int(drop_min)},
        "short_rule": {"qoq": short_qoq, "min_delta": int(short_min_delta),
                       "min_prev": int(short_min_prev)},
    }


# ---------------------------------------------------------------- 豆瓣发帖（本机）

def douban_state():
    """今天的发帖进度与本地配置，供控制台显示

    故意把 import 写在函数里：douban.py 只在真正发帖时才用到，
    万一它哪天坏了，也不该拖累整个控制台起不来。
    """
    import douban as db
    gids = db.parse_groups(db.group_raw())
    st = db.load_state()
    today = db.cst_now().strftime("%Y-%m-%d")
    done = db.posted_groups(st, today, gids)
    posted = st.get("groups") if isinstance(st.get("groups"), dict) else {}
    cookie = db._cookie() or ""
    return {
        "today": today,
        "title": db.title_text(),
        "has_cookie": bool(cookie),
        "cookie_len": len(cookie),
        "groups": [{"gid": g, "posted": g in done,
                    "tid": (posted.get(g) or {}).get("tid", "")} for g in gids],
        "last": {"date": st.get("date", ""), "at": st.get("at", ""),
                 "title": st.get("title", "")},
    }


def douban_run(mode="", title="", charts="", group=""):
    """在本机跑 douban.py —— 用家里的 IP，不经过 GitHub 的海外机房
    title 非空时用 --title 覆盖默认标题模板（发帖前在监控台确认/修改）

    慢是正常的：两个组各自要打开发帖页、各传两张图、再提交，
    组间还故意隔 20 秒（DOUBAN_GAP）。一轮大约 60–120 秒。
    """
    import douban as db
    if not db.parse_groups(db.group_raw()):
        raise ValueError("本地没配小组：把小组链接或 ID 写进 douban_group.txt（多个用逗号隔开）")
    if not db._cookie():
        raise ValueError("本地没配 Cookie：把整行 Cookie 存进 douban_cookie.txt 再来")
    if not _douban_lock.acquire(blocking=False):
        raise ValueError("上一轮还在发，等它跑完再点")

    cmd = [sys.executable, os.path.join(HERE, "douban.py")]
    arg = {"probe": "--probe", "force": "--force", "edit": "--edit"}.get(mode)
    if arg:
        cmd.append(arg)
    if title:
        cmd += ["--title", title]
    if charts:
        cmd += ["--charts", charts]

    # 子进程的输出编码跟着系统区域走（中文 Windows 是 cp936），
    # 不强制成 utf-8 的话，回来解码就是一堆乱码
    env = dict(os.environ)
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUTF8", "1")
    if group:
        env["DOUBAN_GROUP"] = group       # 子进程 group_raw() 优先读它

    # 发帖前记住每组当前的 tid：跑完比对「tid 是否变了」，才知道这次到底发了没有。
    # 不能比对「组 ID 集合」——同组重复发帖时 ID 不变，差集永远为空（曾因此误报未发出）
    before = {}
    try:
        with open(os.path.join(HERE, "douban_last.json"), encoding="utf-8") as f:
            for k, v in (json.load(f).get("groups") or {}).items():
                before[str(k)] = (v or {}).get("tid") if isinstance(v, dict) else None
    except Exception:
        pass

    t0 = time.time()
    try:
        p = subprocess.run(cmd, cwd=HERE, env=env, timeout=300,
                           stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        out = (p.stdout or b"").decode("utf-8", "replace")
        err = (p.stderr or b"").decode("utf-8", "replace").strip()
        if err:
            out += "\n[stderr]\n" + err
        ok = p.returncode == 0
        res = {"ok": ok, "code": p.returncode,
               "mode": mode or "normal", "out": out.strip(),
               "elapsed": round(time.time() - t0, 1),
               "state": douban_state()}
        if not ok:
            # 前端 api() 见到 ok:false 会抛异常，只显示 error 字段；
            # 日志在 out 里，前端要自己取，不然用户只能看到「请求失败」
            res["error"] = "没发成功（退出码 %d），详细过程见日志" % p.returncode
        # 只认真实发帖记录：比对 douban_last.json 里本次「新出现」的 tid。
        # 脚本返回码 0 也可能是跳过/失败，前端不能再凭 ok 就报「已发帖」
        try:
            with open(os.path.join(HERE, "douban_last.json"), encoding="utf-8") as f:
                after = {}
                for k, v in (json.load(f).get("groups") or {}).items():
                    after[str(k)] = (v or {}).get("tid") if isinstance(v, dict) else None
            targets = [str(g) for g in (db.parse_groups(group) if group else [])]
            fresh = [g for g in targets
                     if after.get(g) and after.get(g) != before.get(g)]
            res["posted_gids"] = fresh
            res["posted_detail"] = [{"gid": g, "tid": after[g]} for g in fresh]
            res["target_posted"] = bool(targets) and all(g in fresh for g in targets)
        except Exception:
            res["target_posted"] = False
        # 每次发帖的完整结果落盘：报错时不用猜，直接看日志
        try:
            with open(os.path.join(HERE, "_douban_runs.log"), "a", encoding="utf-8") as f:
                f.write(json.dumps({"at": time.strftime("%Y-%m-%d %H:%M:%S"),
                                    "mode": mode, "group": group, "charts": charts,
                                    "ok": res.get("ok"), "code": res.get("code"),
                                    "posted_gids": res.get("posted_gids"),
                                    "out": res.get("out")}, ensure_ascii=False) + "\n")
        except Exception:
            pass
        return res
    except subprocess.TimeoutExpired:
        raise RuntimeError("跑了 5 分钟还没结束，已中止。可能卡在验证码，去浏览器看看")
    finally:
        _douban_lock.release()


# ---------------------------------------------------------------- HTTP

class Handler(BaseHTTPRequestHandler):
    server_version = "DouyinConsole/1.0"

    def log_message(self, fmt, *args):
        sys.stdout.write("  %s %s\n" % (self.command, self.path.split("?")[0]))

    def handle_one_request(self):
        # 客户端随时可能关掉页面（切标签页、刷新、截图工具跑完就退）。
        # 那是正常现象，不该在服务日志里刷一屏 ConnectionResetError 堆栈。
        try:
            BaseHTTPRequestHandler.handle_one_request(self)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    # ---------- 输出工具
    def _send(self, code, body, ctype="application/json; charset=utf-8", cache="no-cache"):
        if isinstance(body, str):
            body = body.encode("utf-8")
        etag = '"%s"' % hashlib.sha1(body).hexdigest()
        if self.headers.get("If-None-Match") == etag:
            self.send_response(304)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache)
            self.send_header("Access-Control-Allow-Origin", "*")
            try:
                self.end_headers()
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        # 文本类响应能压到 1/4 左右；图片/PNG 不压，避免 CPU 白花。
        compressible = ctype.startswith(("text/", "application/json",
                                         "application/javascript",
                                         "application/xml"))
        accept = (self.headers.get("Accept-Encoding") or "").lower()
        use_gzip = compressible and len(body) >= 1024 and "gzip" in accept
        payload = gzip.compress(body, 6, mtime=0) if use_gzip else body
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", cache)
        self.send_header("ETag", etag)
        if use_gzip:
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Vary", "Accept-Encoding")
        # 允许读接口跨域（本地调试脚本 / 外部工具）。服务只监听 127.0.0.1，
        # 跨源来源本就限于本机；写接口没有独立鉴权，放开 CORS 不等于写接口已安全。
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        try:
            # end_headers() 会把响应头刷进 socket，客户端这时已经走了的话
            # 抛的是 ConnectionResetError —— 它在 wfile.write 之前，
            # 所以必须和 write 放在同一个 try 里，否则每次都刷一屏堆栈。
            self.end_headers()
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _json(self, obj, code=200):
        self._send(code, json.dumps(obj, ensure_ascii=False))

    def _err(self, msg, code=400):
        self._json({"ok": False, "error": str(msg)}, code)

    def _fail(self, e):
        """业务校验错误只回原文案，程序错误带上类型便于排查"""
        if isinstance(e, ValueError):
            return self._err(str(e), 400)
        return self._err("%s: %s" % (type(e).__name__, str(e)[:300]), 500)

    def _body(self):
        n = int(self.headers.get("Content-Length") or 0)
        if not n:
            return {}
        raw = self.rfile.read(n).decode("utf-8", "replace")
        try:
            return json.loads(raw)
        except Exception:
            return {}

    def _query(self):
        raw = urllib.parse.urlparse(self.path).query
        return urllib.parse.parse_qs(raw)

    # ---------- 路由
    def do_OPTIONS(self):
        """跨域预检：外部工具/本地脚本 POST JSON 前会先发 OPTIONS（App 出图页 2026-11-14 已移除）。
        这里只回 CORS 能力，不做写操作鉴权；服务只监听 127.0.0.1。"""
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, DELETE, OPTIONS")
        self.send_header("Access-Control-Max-Age", "86400")
        self.send_header("Content-Length", "0")
        try:
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def do_GET(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            # 前端未构建时不阻断 API，方便数据自检和采集任务独立运行。
            if path in ("/", "/index.html", "/dy", "/dy/", "/xhs", "/xhs/", "/chart", "/chart/") \
                    or path.startswith("/assets/") or path in (
                        "/icon.svg", "/manifest.webmanifest", "/sw.js",
                        "/icon-192.png", "/icon-512.png",
                        "/icon-maskable-192.png", "/icon-maskable-512.png",
                        "/apple-touch-icon.png",
                    ):
                frontend_ready = os.path.isfile(os.path.join(FRONTEND, "index.html"))
                if not frontend_ready:
                    return self._err("前端尚未构建：请先运行 npm ci && npm run build", 503)
            if path in ("/", "/index.html"):
                return self._frontend_file("index.html")
            if path in ("/dy", "/dy/"):
                return self._redirect("/#/overview?platform=dy")
            if path in ("/xhs", "/xhs/"):
                return self._redirect("/#/overview?platform=xhs")
            if path in ("/chart", "/chart/"):
                return self._redirect("/#/studio")
            if path.startswith("/assets/") or path in (
                "/icon.svg", "/manifest.webmanifest", "/sw.js",
                "/icon-192.png", "/icon-512.png",
                "/icon-maskable-192.png", "/icon-maskable-512.png",
                "/apple-touch-icon.png",
            ):
                return self._frontend_file(path.lstrip("/"))
            if path == "/api/chart/options":
                import chart_studio
                return self._json(chart_studio.options())
            if path == "/api/state":
                q = self._query()
                include_spark = (q.get("spark", ["1"])[0] or "1").strip().lower() \
                    not in ("0", "false", "no", "off")
                return self._json({"ok": True, "build": BUILD,
                                   **overview(include_spark=include_spark)})
            if path == "/api/imglist":
                # 可供发帖的合成图清单：只列当前主题分类对应的图，避免把
                # 已经停产的历史产物（自选/未分类）当成可用素材。
                import douban as _db
                cats = set()
                for t in load_topics():
                    cats.add(str(t.get("category") or "").strip())
                    cats.update(str(c or "").strip() for c in (t.get("categories") or []))
                valid = {re.sub(r'[\\/:*?"<>|\s]+', "_", c).strip("_") or "未分类"
                         for c in cats if c}
                valid -= {"未分类", "自选"}
                files = sorted(f for f in os.listdir(HERE)
                               if f.startswith("combined_") and f.endswith(".png")
                               and f[len("combined_"):-len(".png")] in valid)
                ts, _ = _db.data_freshness()
                stale = [f for f in files if ts
                         and os.path.getmtime(os.path.join(HERE, f)) + 600 < ts]
                return self._json({"ok": True, "files": files, "stale": stale})
            if path == "/noteapi/api/anomaly":
                return self._json(xhs_srv.anomaly())
            if path == "/noteapi/api/search":
                kw = (self._query().get("kw", [""])[0] or "").strip()
                return self._json(xhs_srv.search_topics(kw))
            if path == "/api/douban":
                import douban as _db
                return self._json({"ok": True, "state": douban_state(),
                                   "default_title": _db.title_text()})
            if path == "/api/run":
                return self._json(run_status())
            if path == "/api/history":
                q = self._query()
                ids = [x for x in (q.get("ch_id", [""])[0] or "").split(",") if x]
                if not ids:
                    return self._err("缺少 ch_id")
                days = float(q.get("days", ["7"])[0])
                from_ts = float(q.get("from", [""])[0]) if q.get("from") and q.get("from")[0] else None
                to_ts = float(q.get("to", [""])[0]) if q.get("to") and q.get("to")[0] else None
                with_xhs = q.get("xhs", ["0"])[0] not in ("0", "", "false")
                return self._json({"ok": True,
                                   "series": series(ids, days, from_ts, to_ts, with_xhs=with_xhs)})
            if path == "/api/anomaly":
                # 2026-11-09 起只看「当天」（北京时间 0 点起），days 参数废弃；
                # 旧前端还会带上 ?days=1，直接忽略
                return self._json(analyze())
            if path == "/api/topics/lookup":
                q = (self._query().get("q", [""])[0] or "").strip()
                return self._json(topic_lookup(q))
            if path.startswith("/file/"):
                return self._file(path[6:])
            # ---------- note平台（业务逻辑全部复用 note_server 的函数） ----------
            if path == "/noteapi/api/state":
                q = self._query()
                include_spark = (q.get("spark", ["1"])[0] or "1").strip().lower() \
                    not in ("0", "false", "no", "off")
                return self._json({"ok": True, "build": xhs_srv.BUILD,
                                   **xhs_srv.overview(include_spark=include_spark)})
            if path == "/noteapi/api/series":
                q = self._query()
                ids = [x for x in (q.get("page_id", [""])[0] or "").split(",") if x]
                if not ids:
                    return self._err("缺少 page_id")
                days = float(q.get("days", ["7"])[0])
                from_ts = float(q.get("from", [""])[0]) if q.get("from") and q.get("from")[0] else None
                to_ts = float(q.get("to", [""])[0]) if q.get("to") and q.get("to")[0] else None
                return self._json({"ok": True, "series": xhs_srv.series(ids, days, from_ts, to_ts)})
            if path == "/noteapi/api/report":
                if not os.path.isfile(xhs_srv.monitor.REPORT_FILE):
                    return self._send(200, "# 还没有报表\n\n跑一轮采集就会生成。",
                                      "text/markdown; charset=utf-8")
                with open(xhs_srv.monitor.REPORT_FILE, encoding="utf-8") as f:
                    return self._send(200, f.read(), "text/markdown; charset=utf-8")
            if path == "/noteapi/png":
                name = (self._query().get("f", [""])[0] or "").strip()
                if not name.startswith("xhs_chart_") or not name.endswith(".png") \
                        or "/" in name or "\\" in name or ".." in name:
                    return self._err("bad file", 400)
                fp = os.path.join(HERE, name)
                if not os.path.isfile(fp):
                    return self._err("not found", 404)
                with open(fp, "rb") as f:
                    return self._send(200, f.read(), "image/png")
            return self._err("not found", 404)
        except Exception as e:
            return self._fail(e)

    def do_POST(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/topics/both":
                d = self._add_both(self._body())
                # 只有真加进去了才值得为名单推一次；两边本来就都在时什么都不用做
                added = [k for k in ("dy", "xhs") if (d.get(k) or {}).get("status") == "added"]
                if added:
                    nm = d.get("name") or ""
                    d = after_topic_change(d, "控制台：新增主题%s %s"
                                           % (("「%s」" % nm) if nm else "",
                                              datetime.now(CST).strftime("%m-%d %H:%M")))
                return self._json(d)
            if path == "/api/topics":
                d = self._add(self._body())
                nm = d.get("name") or d.get("ch_id") or ""
                return self._json(after_topic_change(
                    d, "控制台：新增主题「%s」%s" % (nm, datetime.now(CST).strftime("%m-%d %H:%M"))))
            if path == "/api/collect":
                return self._json(self._collect(self._body()))
            if path == "/api/chart/render":
                # 可视化出图：对比 / 分时共用；返回保存状态、路径和 base64 预览。
                import chart_studio
                return self._json(chart_studio.generate(self._body()))
            if path == "/api/chart/category":
                # 分类图（已合并多主题对比）：按分类或自选主题出 combined_*.png，出图工作台用。
                import chart_studio
                return self._json(chart_studio.generate_category(self._body()))
            # 自选主题合成图：勾选主题名 → 单张扁平榜 combined_自选.png
            # （2026-11-07 从 do_GET 挪过来：前端发 POST，注册在 GET 上永远 404）
            if path == "/api/charts":
                # 重出全部分类的双平台合成图（监控台「出图」按钮，对齐note平台端）
                import combine_charts
                ps = combine_charts.build()
                if not ps:
                    return self._err("没有可出的图：等一轮采集后再试")
                return self._json({"ok": True, "pngs": [os.path.basename(x) for x in ps],
                                   "msg": "已生成 %d 张合成图" % len(ps)})
            if path == "/api/combine":
                p = self._body()
                names = p.get("names")
                if not isinstance(names, list):
                    return self._err("请先勾选主题")
                names = [str(n).strip() for n in names if str(n).strip()][:30]
                if not names:
                    return self._err("请先勾选主题")
                import combine_charts
                ps = combine_charts.build(names=names)
                if not ps:
                    return self._err("生成失败：勾选的主题都没有数据（先等一轮采集）")
                return self._json({"ok": True, "file": os.path.basename(ps[0]),
                                   "count": len(names)})
            # ---------- note平台动作（写操作必须 POST：挂 GET 上会被
            # <img src=...> 一类的跨站请求无提示触发，而且 GET 没有 body）----------
            if path == "/noteapi/api/topics":
                d = xhs_srv.add_topic(self._body())
                nm = d.get("name") or d.get("page_id") or ""
                return self._json(after_topic_change(
                    d, "控制台：新增note平台主题「%s」%s" % (nm, datetime.now(CST).strftime("%m-%d %H:%M"))))
            if path == "/noteapi/api/topics/update":
                return self._json(xhs_srv.update_topic(self._body()))
            if path == "/noteapi/api/collect":
                p = self._body()
                pid = (p.get("page_id") or "").strip()
                return self._json(xhs_srv.collect_one(pid) if pid else xhs_srv.collect_now())
            if path == "/noteapi/api/charts":
                p = self._body()
                return self._json(xhs_srv.charts_now((p.get("cat") or "").strip() or None))
            if path == "/api/git":
                return self._json(self._git_action(self._body()))
            if path == "/api/run":
                p = self._body()
                if (p.get("action") or "dispatch") != "dispatch":
                    return self._json(run_status())
                # 先把本地改动推上去：云端采集读的是仓库里的 topics.json，
                # 不推的话刚在控制台加的主题这一轮还是采不到
                ok1, msg1 = git_push()
                if not ok1:
                    return self._json({"ok": False, "error": "推送本地改动失败，已停下：\n" + msg1})
                ok2, msg2 = dispatch_collect()
                if not ok2:
                    return self._json({"ok": False, "error": msg2})
                return self._json({"ok": True, "msg": msg1 + "\n" + msg2})
            if path == "/api/douban":
                p = self._body()
                return self._json(douban_run((p.get("mode") or "").strip(),
                                             (p.get("title") or "").strip(),
                                             (p.get("charts") or "").strip(),
                                             (p.get("group") or "").strip()))
            return self._err("not found", 404)
        except Exception as e:
            return self._fail(e)

    def do_DELETE(self):
        path = urllib.parse.urlparse(self.path).path
        try:
            if path == "/api/topics":
                q = self._query()
                ch = (q.get("ch_id", [""])[0] or "").strip()
                # 2026-11-15 用户定：名单两边同步，删就两边一起删（both=0 退回单边）。
                if (q.get("both", ["1"])[0] or "1").strip() != "0":
                    d = self._remove_both(ch=ch)
                else:
                    d = self._remove(ch)
                return self._json(after_topic_change(
                    d, "控制台：删除主题「%s」%s"
                       % (d.get("name") or ch, datetime.now(CST).strftime("%m-%d %H:%M"))))
            if path == "/noteapi/api/topics":
                q = self._query()
                pid = (q.get("page_id", [""])[0] or "").strip()
                if (q.get("both", ["1"])[0] or "1").strip() != "0":
                    d = self._remove_both(pid=pid)
                else:
                    d = xhs_srv.remove_topic(pid)
                return self._json(after_topic_change(
                    d, "控制台：删除主题「%s」%s"
                       % (d.get("name") or pid, datetime.now(CST).strftime("%m-%d %H:%M"))))
            return self._err("not found", 404)
        except Exception as e:
            return self._fail(e)

    # ---------- 业务动作
    def _add(self, p):
        name = (p.get("name") or "").strip()
        raw = str(p.get("ch_id") or "").strip()
        cat = (p.get("category") or "未分类").strip() or "未分类"
        force = bool(p.get("force"))
        plat_raw = (p.get("platform") or "").strip() or "douyin"
        if plat_raw not in monitor.PLATFORMS:
            raise ValueError("未知平台「%s」。目前支持：%s"
                             % (plat_raw, "、".join(monitor.PLATFORMS)))
        plat = plat_raw
        if not raw:
            raise ValueError("缺少主题 ID")
        ch = parse_ch_id(raw)
        if not ch:
            ch = expand_short_link(raw)     # v.douyin.com 短链，跟一次跳转再看
        if not ch:
            raise ValueError("认不出主题 ID。可以粘主题页链接（…/hashtag/数字）或直接填那串数字")
        topics = load_topics()
        if any(str(t.get("ch_id")) == ch for t in topics):
            raise ValueError("「%s」已经在监控列表里了" % (name or ch))
        val, official = verify_topic(ch, plat)
        if official:
            if name and name != official and not force:
                raise ValueError("名称不一致：填的是「%s」，%s返回「%s」。确认是同一个人物/事物再勾选强制添加"
                                 % (name, monitor.platform_label(plat), official))
            name = official
        if not name:
            raise ValueError("拿不到该主题的官方名称，ID 可能有误")
        if val is None:
            raise ValueError("接口与主题页都取不到%s，先不添加（可能是 ID 失效或网络问题）"
                             % monitor.PLATFORM_METRIC.get(plat, "播放量"))
        if any(t.get("name") == name for t in topics) and not force:
            # dsp平台上确实存在多个同名主题（比如「黄景瑜」有 603 亿和 295 亿两个主题页），
            # 它们是各自独立的主题页，各有各的播放量和参与人数，值得一起监控。
            # force 时放行：名字仍取平台官方名，靠 ch_id 区分。
            raise ValueError("同名主题「%s」已存在。同一个平台上确实可能有多个同名主题页，"
                             "确认要一起监控就点「仍要强制添加」" % name)
        entry = {"name": name, "ch_id": ch, "category": cat,
                 "categories": parse_cats(p.get("categories"), cat)}
        if plat != "douyin":
            entry["platform"] = plat        # dsp平台的条目不写这个字段，跟以前一模一样
        # 网络校验可能耗时几十秒；重新在锁内读一次，避免两个并发添加各自
        # 基于旧列表追加，后写的把先写的覆盖掉。
        with _topics_lock:
            topics = load_topics()
            if any(str(t.get("ch_id")) == ch for t in topics):
                raise ValueError("「%s」已经在监控列表里了" % (name or ch))
            if any(t.get("name") == name for t in topics) and not force:
                raise ValueError("同名主题「%s」已存在。同一个平台上确实可能有多个同名主题页，"
                                 "确认要一起监控就点「仍要强制添加」" % name)
            topics.append(entry)
            _save_topics_unlocked(topics)
        invalidate_overview()
        return {"ok": True, "name": name, "ch_id": ch, "category": cat,
                "platform": plat, "value": val, "total": len(topics),
                "msg": "已加入监控：%s（%s）" % (name, cat)}

    def _add_both(self, p):
        """一次提交，默认给dsp平台和note平台同时加同一个人物/事物。

        只写缺失的一边；两边都是新的才做「后写失败 → 回滚先写」，
        避免只加进一个平台却提示成功。允许只传一个平台，但页面默认两个都选。
        """
        name = (p.get("name") or "").strip()
        dy_name = (p.get("dy_name") or "").strip()
        xhs_name = (p.get("xhs_name") or "").strip()
        if dy_name and xhs_name and dy_name != xhs_name:
            raise ValueError("两个平台选中的主题名称不一致：「%s」/「%s」，请重新选择"
                             % (dy_name, xhs_name))
        name = name or dy_name or xhs_name
        cat = (p.get("category") or "未分类").strip() or "未分类"
        cats = parse_cats(p.get("categories"), cat)
        force = bool(p.get("force"))
        dy_raw = str(p.get("dy") or p.get("ch_id") or "").strip()
        xhs_raw = str(p.get("xhs") or p.get("page_id") or "").strip()
        if not dy_raw and not xhs_raw:
            raise ValueError("请至少选择一个平台的主题")
        if dy_raw and xhs_raw and not name:
            raise ValueError("两个平台一起添加时，请先填写或选中主题名称")
        dy_ch = ""
        if dy_raw:
            dy_ch = parse_ch_id(dy_raw) or expand_short_link(dy_raw)
            if not dy_ch:
                raise ValueError("认不出dsp平台主题 ID：请粘 …/hashtag/数字 或纯数字 ID")
        xhs_pid = ""
        if xhs_raw:
            xhs_pid = xhs_srv.monitor.parse_page_id(xhs_raw)
            if not xhs_pid:
                raise ValueError("认不出note平台 page_id：请粘主题页链接或 24 位 ID")
        dy_exists = bool(dy_ch) and any(str(t.get("ch_id")) == dy_ch for t in load_topics())
        xhs_exists = bool(xhs_pid) and any(
            str(t.get("page_id")) == xhs_pid for t in xhs_srv.load_topics())
        dy_info = {"status": "skipped", "id": dy_ch, "name": ""}
        xhs_info = {"status": "skipped", "id": xhs_pid, "name": ""}
        dy_added = xhs_added = False
        try:
            if dy_ch and not dy_exists:
                r = self._add({"ch_id": dy_ch, "name": name, "category": cat,
                               "categories": cats, "force": force})
                dy_added = True
                dy_info = {"status": "added", "id": r.get("ch_id"), "name": r.get("name"),
                           "value": r.get("value")}
            elif dy_ch:
                dy_info = {"status": "exists", "id": dy_ch, "name": name}
            if xhs_pid and not xhs_exists:
                # dsp平台先校验过官方名，用它补齐note平台条目；两边都选过则名称已经对齐。
                r = xhs_srv.add_topic({"page_id": xhs_pid, "name": name,
                                       "category": cat, "categories": cats})
                xhs_added = True
                xhs_info = {"status": "added", "id": r.get("page_id"), "name": r.get("name"),
                            "value": r.get("views")}
            elif xhs_pid:
                xhs_info = {"status": "exists", "id": xhs_pid, "name": name}
        except Exception as e:
            rolled = []
            failed = []
            if xhs_added:
                try:
                    xhs_srv.remove_topic(xhs_pid)
                    rolled.append("note平台")
                except Exception as re:
                    failed.append("note平台回滚失败：%s" % re)
            if dy_added:
                try:
                    self._remove(dy_ch)
                    rolled.append("dsp平台")
                except Exception as re:
                    failed.append("dsp平台回滚失败：%s" % re)
            msg = str(e)
            if rolled:
                msg += "；已回滚 " + "、".join(rolled)
            if failed:
                msg += "；" + "；".join(failed)
            raise ValueError(msg)
        final_name = name or dy_info.get("name") or xhs_info.get("name") or ""
        added = [label for info, label in ((dy_info, "dsp平台"), (xhs_info, "note平台"))
                 if info.get("status") == "added"]
        msg = ("已添加：" + "、".join(added) if added
               else "两个平台原本都已在监控列表里")
        return {"ok": True, "name": final_name, "dy": dy_info, "xhs": xhs_info, "msg": msg}


    def _remove(self, ch):
        if not ch:
            raise ValueError("缺少 ch_id")
        with _topics_lock:
            topics = load_topics()
            keep = [t for t in topics if str(t.get("ch_id")) != ch]
            if len(keep) == len(topics):
                raise ValueError("列表里没有这个主题")
            gone = [t for t in topics if str(t.get("ch_id")) == ch][0]
            _save_topics_unlocked(keep)
        invalidate_overview()
        return {"ok": True, "name": gone.get("name") or ch,
                "msg": "已移除「%s」，历史数据仍保留在 history.json.gz 里" % gone.get("name"),
                "total": len(keep)}

    def _remove_both(self, ch=None, pid=None):
        """一次移除dsp平台 + note平台两边的同名主题（2026-11-15 用户定）。

        两个平台没有共同 ID，配对只能靠名字——跨平台添加（/api/topics/both）
        本来就是同名入库，所以给哪边的 ID 就从哪边定位主题名，另一边按同名清理。
        另一边没有同名条目时只删选中的那侧，返回的 msg 里说明删了哪些。
        同一平台内同名的其它主题页（force 加的重名）不动；历史快照都不删。
        """
        if ch:
            with _topics_lock:
                topics = load_topics()
                keep = [t for t in topics if str(t.get("ch_id")) != ch]
                if len(keep) == len(topics):
                    raise ValueError("dsp平台列表里没有这个主题")
                gone = [t for t in topics if str(t.get("ch_id")) == ch][0]
                _save_topics_unlocked(keep)
            invalidate_overview()
            name = gone.get("name") or ch
            parts = ["dsp平台 1 条"]
        elif pid:
            gone = xhs_srv.remove_topic(pid)     # 自带 _TOPIC_LOCK 与「列表里没有」报错
            name = gone.get("name") or pid
            parts = ["note平台 1 条"]
        else:
            raise ValueError("缺少主题 ID")
        # 另一边按名字清理。两边各自有锁，顺序做；失败不回滚已删的一侧，
        # 报错让用户重试（删除是幂等的）。
        try:
            if ch:
                xt = xhs_srv.load_topics()
                hit = [t for t in xt if (t.get("name") or "") == name]
                if hit:
                    xhs_srv.save_topics([t for t in xt if (t.get("name") or "") != name])
                    parts.append("note平台 %d 条" % len(hit))
            else:
                with _topics_lock:
                    topics = load_topics()
                    hit = [t for t in topics if (t.get("name") or "") == name]
                    if hit:
                        _save_topics_unlocked(
                            [t for t in topics if (t.get("name") or "") != name])
                        parts.append("dsp平台 %d 条" % len(hit))
                invalidate_overview()
        except Exception as e:
            return {"ok": True, "name": name,
                    "msg": "已移除「%s」（%s）；⚠️ 另一边清理失败：%s（可重试）"
                           % (name, " + ".join(parts), e)}
        if len(parts) == 1:
            tail = "另一边本来就没有同名主题"
        else:
            tail = "历史数据两边都保留，重新添加即可恢复"
        return {"ok": True, "name": name,
                "msg": "已移除「%s」（%s）；%s" % (name, " + ".join(parts), tail)}

    def _collect(self, p):
        ch = str(p.get("ch_id") or "").strip()
        if not ch:
            raise ValueError("缺少 ch_id")
        plat = monitor.platform_of({"platform": (p.get("platform") or "").strip()})
        val, nm, users, via = monitor.fetch_stats(ch, plat)
        if val is None:
            # 把「哪条路没走通」说清楚，别让用户只看到一句笼统的「Cookie 失效」
            raise ValueError(
                "抓取失败：接口与主题页两条通路都没取到数值（通路=%s）。"
                "常见原因：DOUYIN_COOKIE/dy_cookie.txt 过期、主题页 ID 无效、"
                "出口网络被dsp平台风控，或服务进程出网代理不通" % (via or "无"))
        hist = monitor.load_history()
        snaps = sorted(hist.get(ch) or [], key=lambda s: s[0])
        now = int(time.time())
        # 手动采集写来源标记 0（分钟位随机，不进自动口径）；30 秒内连点只覆盖自己
        # 刚写的上一条，云端基准点绝不顶掉。裁剪与主路一致：按时间截断，不是按条数。
        topic_math.append_snapshot(snaps, now, val, users, 30, False)
        hist[ch] = [s for s in snaps if s[0] >= now - monitor.KEEP_DAYS * monitor.DAY]
        monitor.save_history(hist)
        invalidate_history()
        return {"ok": True, "value": val, "ts": now, "name": nm or "",
                "platform": plat, "via": via,
                "msg": "已取到最新值 %s" % monitor.fmt(val)}

    def _git_action(self, p):
        action = p.get("action") or "status"
        if action == "pull":
            ok, msg = git_pull()
            invalidate_history()
            return {"ok": ok, "msg": msg, "git": git_state(force=True)}
        if action == "sync-data":
            ok, msg = sync_mirror_data()
            return {"ok": ok, "msg": msg, "git": git_state(force=True)}
        if action == "push":
            ok, msg = git_push(p.get("message"))
            return {"ok": ok, "msg": msg, "git": git_state(force=True)}
        return {"ok": True, "git": git_state(force=True)}

    # ---------- 静态文件
    def _redirect(self, target):
        self.send_response(302)
        self.send_header("Location", target)
        self.send_header("Content-Length", "0")
        self.send_header("Cache-Control", "no-cache")
        try:
            self.end_headers()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _frontend_file(self, name):
        """只暴露 Vite 构建目录中的入口、公开资源与单层 hashed assets。"""
        decoded = urllib.parse.unquote(name).replace("\\", "/")
        if "\x00" in decoded or ":" in decoded or ".." in decoded.split("/"):
            return self._err("bad name", 400)
        if decoded.startswith("assets/"):
            if decoded.count("/") != 1:
                return self._err("not allowed", 403)
        elif "/" in decoded:
            return self._err("not allowed", 403)
        root = os.path.realpath(FRONTEND)
        path = os.path.realpath(os.path.join(root, decoded))
        if os.path.commonpath([root, path]) != root or not os.path.isfile(path):
            return self._err("not found", 404)
        ext = os.path.splitext(decoded)[1].lower()
        ctype = {
            ".html": "text/html; charset=utf-8",
            ".js": "application/javascript; charset=utf-8",
            ".css": "text/css; charset=utf-8",
            ".svg": "image/svg+xml",
            ".png": "image/png",
            ".webmanifest": "application/manifest+json; charset=utf-8",
            ".json": "application/json; charset=utf-8",
        }.get(ext, "application/octet-stream")
        with open(path, "rb") as f:
            body = f.read()
        cache = "public, max-age=31536000, immutable" if decoded.startswith("assets/") else "no-cache"
        self._send(200, body, ctype, cache=cache)

    def _file(self, name):
        """白名单：图表 PNG/JPG/WebP 与报表，防止路径穿越。
        出图工作台默认把文件放在 charts/ 子目录，因此单独放行一层 charts/。"""
        name = urllib.parse.unquote(name).replace("\\", "/")
        if ".." in name:
            return self._err("bad name", 400)
        ext = os.path.splitext(name)[1].lower()
        image_exts = (".png", ".jpg", ".jpeg", ".webp")
        if name.startswith("charts/"):
            if "/" in name[len("charts/"):] or ext not in image_exts:
                return self._err("not allowed", 403)
        else:
            if "/" in name:
                return self._err("bad name", 400)
            if not (name.startswith(("chart_", "combined_")) and ext in image_exts) \
                    and name != "report.md":
                return self._err("not allowed", 403)
        path = os.path.join(HERE, name)
        if not os.path.isfile(path):
            return self._err("not found", 404)
        ctype = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                 ".webp": "image/webp"}.get(ext, "text/plain; charset=utf-8")
        with open(path, "rb") as f:
            self._send(200, f.read(), ctype)


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("-")]
    port = int(args[0]) if args else 8899
    # 只绑本机：控制台能读主题、能推仓库，不该给局域网看。
    # 2026-11-14 用户定「局域网手机直连不再需要」，--lan 与 App 出图远程入口一并移除。
    host = "127.0.0.1"
    # 预热 git 状态：第一次 /api/state 就能命中缓存，不用等 4 个 git 子进程
    threading.Thread(target=git_state, daemon=True, name="git-warmup").start()
    # 数据也交给后台：本地快照落后（云端每小时 :01 有新快照）就自动从镜像拉，
    # 免得控制台开着却一直显示几小时前的数。
    threading.Thread(target=_data_sync_loop, daemon=True, name="data-sync").start()
    srv = ThreadingHTTPServer((host, port), Handler)
    url = "http://127.0.0.1:%d" % port
    print("监控台 -> " + url)
    print("  主题 %d 个 | Cookie %s | 数据目录 %s"
          % (len(load_topics()), "已配置" if monitor.COOKIE else "未配置", HERE))
    print("  Ctrl+C 停止")
    if "--no-open" not in sys.argv:
        try:
            threading.Timer(0.6, lambda: webbrowser.open(url)).start()
        except Exception:
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n已停止")
        srv.server_close()


if __name__ == "__main__":
    main()
