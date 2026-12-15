#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用本机 git 凭据触发 Gitee Go 流水线并等待结果。

为什么有这个脚本：Gitee Go 的「运行流水线」按钮在网页上，而本机 Chrome 没有
gitee.com 登录态；但 git 推送用的凭据（Windows 凭据管理器，git credential fill）
就是 Gitee 个人令牌，go-api.gitee.com 接受同一个令牌（gitee-cli 的 GoAPIClient
就是这么用的：Bearer + base = https://go-api.gitee.com/<owner>/<repo>/gitee-go）。
于是手动补跑流水线（周帖 --force 场景、日常验证）不用开浏览器：

    python tools/gitee_pipeline_run.py --owner santady --repo douyin-tag-monitor \
        --file douban-weekly.yml --ref main

凭据来源：git credential fill（不落盘、不进仓库、不打印）。
终态判定与 gitee-cli 一致：SUCCESS / FAILED / CANCELLED / SKIPPED / TIMEOUT。
"""
import argparse
import json
import subprocess
import sys
import time
import urllib.error
import urllib.request

GO_API = "https://go-api.gitee.com/{repo_path}/gitee-go/ipipe/rest/v5"

TERMINAL_OK = {"SUCCESS"}
TERMINAL_BAD = {"FAILED", "CANCELLED", "SKIPPED", "TIMEOUT"}


def gitee_token():
    """从 git 凭据助手拿 gitee.com 的令牌（与 git push 同源，只留在内存里）"""
    p = subprocess.run(["git", "credential", "fill"],
                       input="protocol=https\nhost=gitee.com\n\n",
                       capture_output=True, text=True)
    if p.returncode != 0:
        raise SystemExit("!! git credential fill 失败：%s" % (p.stderr or "").strip()[:200])
    for line in p.stdout.splitlines():
        if line.startswith("password=") and line.split("=", 1)[1].strip():
            return line.split("=", 1)[1].strip()
    raise SystemExit("!! git 凭据助手里没有 gitee.com 的令牌（先手动 git push 一次 gitee 远端）")


def call(url, token, method="GET", body=None):
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + token)
    req.add_header("Content-Type", "application/json")
    req.add_header("Accept", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read().decode("utf-8", "replace") or "{}")
    except urllib.error.HTTPError as e:
        raise SystemExit("!! HTTP %d：%s"
                         % (e.code, e.read().decode("utf-8", "replace")[:300]))


def main():
    ap = argparse.ArgumentParser(description="触发 Gitee Go 流水线并等待结果")
    ap.add_argument("--owner", required=True)
    ap.add_argument("--repo", required=True)
    ap.add_argument("--file", required=True, help="流水线 yml 文件名（.workflow/ 下的）")
    ap.add_argument("--ref", default="main")
    ap.add_argument("--timeout-min", type=float, default=15.0, help="构建最长等多久")
    ap.add_argument("--no-wait", action="store_true", help="只触发不等待")
    args = ap.parse_args()

    base = GO_API.format(repo_path="%s/%s" % (args.owner, args.repo))
    token = gitee_token()

    pipes = call(base + "/pipelines?ref=" + args.ref, token)
    names = [p.get("fileName") for p in (pipes.get("data") or [])]
    print("仓库流水线文件：%s" % "、".join(names))
    if args.file not in names:
        raise SystemExit("!! %s 不在列表里（检查 yml 是否已推到 %s 分支）"
                         % (args.file, args.ref))

    out = call(base + "/pipelines/builds", token, "POST",
               {"fileName": args.file, "ref": args.ref})
    build = out.get("data") or {}
    bid = build.get("id")
    if not bid:
        raise SystemExit("!! 触发响应里没有构建 id：%s" % json.dumps(out, ensure_ascii=False)[:300])
    print("已触发构建 #%s（%s @ %s）" % (bid, args.file, args.ref))
    if args.no_wait:
        return 0

    deadline = time.time() + args.timeout_min * 60
    while True:
        time.sleep(15)
        d = (call(base + "/pipelines/builds/%s" % bid, token).get("data") or {})
        status = str(d.get("status") or "").upper()
        print("   状态：%s" % (status or "(未知)"))
        if status in TERMINAL_OK:
            print("构建成功 #%s" % bid)
            return 0
        if status in TERMINAL_BAD:
            print("构建失败 #%s（%s）——日志：Gitee Go 网页" % (bid, status))
            return 1
        if time.time() > deadline:
            print("等待超时（%.0f 分钟），构建可能还在跑：#%s" % (args.timeout_min, bid))
            return 2


if __name__ == "__main__":
    sys.exit(main())
