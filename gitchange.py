#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""「这轮提交改了哪些文件」—— 云端判断「图到底更新了没有」的唯一可靠信号。

为什么需要它：
  GitHub 每轮采集后提交一次（数据 + 图一起），随后被强推到 Gitee；Gitee Go 收到的
  就是**一次 push**。所以「这次推送里有没有动这张图」就等于「图更新了没有」——
  既不需要本地状态文件（云端每轮都是干净检出，state 存不住），也不需要比对像素。

  比对像素这条路**实测走不通**（2026-11-09 量的）：同一张周图被豆瓣 JPEG 重压后
  缩略图距离 0.23，而真的多了一个 2 小时槽位只有 0.18 —— 噪声比信号还大，
  拿阈值判「没变」必然漏更新。所以判「变没变」只能看 git。

注意：只看**最后一次提交**。镜像每轮就是一次提交，够用；万一哪天镜像攒了多个
提交一起推，中间那些会被漏掉 —— 这种情况用各脚本的 `--force` / `--ignore-gate` 兜底。
"""
import os
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))


def _git(*args, timeout=60):
    try:
        r = subprocess.run(["git"] + list(args), cwd=HERE, timeout=timeout,
                           capture_output=True, text=True, encoding="utf-8",
                           errors="replace")
        return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()
    except Exception as e:                       # noqa: BLE001
        return 1, "", "%s: %s" % (type(e).__name__, e)


def _has_parent(ref="HEAD"):
    """HEAD 的父提交在不在（浅克隆里不在）"""
    rc, _, _ = _git("rev-parse", "--verify", "--quiet", "%s^" % ref)
    return rc == 0


# git 的 C 风格转义表（core.quotePath=true 时非 ASCII 会写成 \NNN 八进制）
_ESCAPES = {"a": 7, "b": 8, "t": 9, "n": 10, "v": 11, "f": 12, "r": 13,
            '"': 34, "\\": 92}


def _unquote_path(p):
    """`"week_\\344\\273\\212..."` → `week_今天是太阳雨.png`

    只处理带引号的那种（git 只在「有非 ASCII 或特殊字符」时才加引号）。
    八进制段先拼成字节再整体 UTF-8 解码 —— 一个汉字被拆成 3 个 \\NNN，
    逐个解码必然乱码。
    """
    p = p.strip()
    if len(p) < 2 or not (p.startswith('"') and p.endswith('"')):
        return p
    body = p[1:-1]
    buf = bytearray()
    i = 0
    while i < len(body):
        c = body[i]
        if c != "\\":
            buf.extend(c.encode("utf-8"))
            i += 1
            continue
        i += 1
        if i >= len(body):
            break
        n = body[i]
        if n in "01234567" and len(body[i:i + 3]) == 3:
            buf.append(int(body[i:i + 3], 8) & 0xFF)
            i += 3
        elif n in _ESCAPES:
            buf.append(_ESCAPES[n])
            i += 1
        else:                                    # 没见过的转义，原样保留
            buf.extend(n.encode("utf-8"))
            i += 1
    return buf.decode("utf-8", "replace")


def _files_from_msg(ref="HEAD"):
    """从提交信息里的 `FILES: a.png,b.md` 尾巴读变更清单（没有就 None）

    为什么要有这条路（2026-11-10 踩过）：Gitee 上补历史这条路根本走不通 ——
    检出不带凭据，`git fetch --deepen` 直接报
    `could not read Username for 'https://gitee.com'`，父提交永远补不上，
    于是每轮都判不出、每轮都当「图变了」跑一遍豆瓣请求，最后把 bid 送进
    `/misc/sorry` 风控。

    `git log -1 --format=%B` 在**单提交的浅克隆里也能用**，所以把清单写进
    commit message 是最省事的免网络方案：monitor.yml 提交时带上
    `FILES: <逗号分隔的文件名>`，这边直接读。

    **中文名会被 git 转义成 `"week_\\344\\273\\212..."`**（`core.quotePath`
    默认 true），必须还原再比：2026-11-10 02:02 那轮就是这样 —— 提交里明明有
    `week_今天是太阳雨.png`，比对时名字对不上，周报帖的图因此没换。
    """
    rc, out, _ = _git("log", "-1", "--format=%B", ref)
    if rc != 0:
        return None
    for line in out.splitlines():
        if line.startswith("FILES:"):
            items = [_unquote_path(x.strip())
                     for x in line[len("FILES:"):].split(",")]
            return [x for x in items if x]
    return None


def last_commit_files(ref="HEAD", deepen=20):
    """最近一次提交改动了哪些文件（相对路径列表）

    返回 None = 判断不了（不是 git 仓库 / git 出错 / 补了历史还是没有父提交）。
    **调用方要想清楚 None 该怎么办**：`--only-if-changed` 当「改过」是安全的
    （最多多传一次图），但发帖闸门不能这么算 —— 见下面的「浅克隆」注释。

    两条路，优先免网络的那条：
    1. 提交信息里的 `FILES:` 尾巴（GitHub 出图时写进去的，浅克隆也能读）；
    2. `git diff HEAD^ HEAD`，父提交不在就先 `fetch --deepen` 补历史。

    浅克隆兜底（2026-11-09 踩过）：Gitee Go 的检出只有**一个提交**（实测
    `git rev-list --count HEAD` = 1），`HEAD^` 不存在，diff 直接报错。以前这里
    返回 None，而两个闸门都把 None 当「改过」—— 结果任何一次 push（哪怕只改了
    几个 html）都会让 Gitee 完整跑一遍发帖流程，半夜也能发出去。
    2026-11-10 又发现 Gitee 的 deepen 也不行（无凭据），所以主线改走第 1 条。
    """
    files = _files_from_msg(ref)
    if files is not None:
        return files
    if not _has_parent(ref):
        for n in (deepen, deepen * 5):
            # 只补最近几十个提交的对象（几 MB），比误判「图变了」然后乱发帖便宜得多
            rc, _, err = _git("fetch", "--deepen=%d" % n, "origin", "main", timeout=180)
            if _has_parent(ref):
                break
            print("（gitchange：deepen=%d 没成，%s）" % (n, err[:120] or "没报错但父提交还是没有"))
    if not _has_parent(ref):
        return None
    # core.quotePath=false：文件名带中文，不加这个 git 会输出成 "\345\245\263" 这种转义
    rc, out, _ = _git("-c", "core.quotePath=false",
                      "diff", "--name-only", "%s^" % ref, ref)
    if rc != 0:
        return None
    return [line.strip() for line in out.splitlines() if line.strip()]


def diag():
    """一行诊断：提交号 / 历史深度 / 父提交在不在 —— 排查「判不出改了哪些文件」用。"""
    rc, out, _ = _git("rev-list", "--count", "HEAD")
    return "HEAD %s · 历史 %s 个提交 · 父提交%s" % (
        head_sha() or "?", out if rc == 0 else "?", "有" if _has_parent() else "无")


def head_sha(short=True):
    """当前提交号（日志里方便核对「这轮到底是哪个提交」）"""
    args = ["rev-parse"] + (["--short"] if short else []) + ["HEAD"]
    rc, out, _ = _git(*args)
    return out if rc == 0 else ""


if __name__ == "__main__":
    files = last_commit_files()
    print("HEAD %s" % head_sha())
    if files is None:
        print("判断不了（不是 git 仓库，或只有一次提交）")
    else:
        print("这次提交改了 %d 个文件：" % len(files))
        for f in files:
            print("  " + f)
