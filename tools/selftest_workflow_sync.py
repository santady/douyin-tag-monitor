#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线执行 monitor.yml 的同步 Bash：仅标准库 + Bash，不联网、不采集、不推送。

从实际工作流提取脚本和条件；假 git 模拟本地/远端 SHA、冲突和传输失败。
所有副作用限于临时目录，清空命令搜索路径，python/git/sleep 均由函数替身接管。
运行：python tools/selftest_workflow_sync.py（Windows 需要 Git Bash）。

2026-12-19 起提交步骤不再 `git pull --rebase`（讨论数快照是 gzip 二进制，两边都改
必然冲突）：改为 fetch（带重试）→ python 并集合并 → 分支落后时 reset --soft 到
origin/main → 用并集后的工作区重新落提交 → push（带重试）→ 再 fetch 确认。
"""
import ast
import itertools
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest


WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/monitor.yml"
OLD, REMOTE, LOCAL, REBASED, ADVANCED = (c * 40 for c in "abcde")
REWRITTEN = "f" * 40


def load_steps():
    """只解析本工作流的 step/scalar/run: |，不引入 PyYAML 的 YAML 1.1 on 陷阱。"""
    text = WORKFLOW.read_text(encoding="utf-8")
    steps = []
    for block in re.split(r"^      - name: ", text, flags=re.M)[1:]:
        lines = block.splitlines()
        step = {"name": lines[0]}
        for index, line in enumerate(lines[1:], 1):
            match = re.fullmatch(r"        ([\w-]+): (.*)", line)
            if not match:
                continue
            key, value = match.groups()
            if key == "run" and value == "|":
                script = []
                for body in lines[index + 1:]:
                    if body and not body.startswith("          "):
                        break
                    script.append(body[10:])
                value = "\n".join(script) + "\n"
            step[key] = value
        step["env"] = dict(re.findall(r"^          (\w+): (.+)$", block, re.M))
        steps.append(step)
    return steps


def condition(expression, *, failed=False, cancelled=False, **values):
    """执行用到的 Actions 布尔表达式子集；不支持的语法直接失败。"""
    expression = expression.strip()
    if expression.startswith("${{") and expression.endswith("}}"):
        expression = expression[3:-2].strip()
    has_status = bool(re.search(r"\b(?:failure|cancelled|success|always)\(\)", expression))
    if not has_status and (failed or cancelled):
        return False  # Actions 默认的 success() 门槛
    for name, value in {"failure": failed, "cancelled": cancelled,
                        "success": not failed and not cancelled, "always": True}.items():
        expression = expression.replace(name + "()", repr(value))
    bindings = {}

    def bind(match):
        key = "value_" + str(len(bindings))
        bindings[key] = values[match.group()]
        return key

    expression = re.sub(r"steps\.\w+\.(?:outputs\.\w+|outcome|conclusion)", bind, expression)
    expression = expression.replace("&&", " and ").replace("||", " or ")
    expression = re.sub(r"!(?!=)", " not ", expression).strip()
    tree = ast.parse(expression, mode="eval")
    allowed = (ast.Expression, ast.BoolOp, ast.And, ast.Or, ast.UnaryOp, ast.Not,
               ast.Compare, ast.Eq, ast.NotEq, ast.Name, ast.Load, ast.Constant)
    if any(not isinstance(node, allowed) for node in ast.walk(tree)):
        raise ValueError("Unsupported Actions condition: " + expression)
    return bool(eval(compile(tree, "<workflow condition>", "eval"), {"__builtins__": {}}, bindings))


FAKE_SHELL = r'''
# 不继承真实命令搜索路径，即使脚本误加采集/推送命令也不能落到真实程序。
PATH=/__workflow_sync_offline_no_commands__
OLD_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
HEAD_SHA=$OLD_SHA
REMOTE_SHA=bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb
if [[ "${TEST_SAME_BASE:-0}" == "1" ]]; then REMOTE_SHA=$HEAD_SHA; fi
TRACKING_SHA=$HEAD_SHA
FETCH_COUNT=0
PUSH_COUNT=0
COMMITTED=0
PUSHED=0
PUSHED_SHA=
MIRROR_ATTEMPTS=0
trace() {
  { printf '%s' "$1"; shift; printf '\t%s' "$@"; printf '\n'; } >> "$TEST_LOG"
}
git() {
  if [[ "${1:-}" == -c ]]; then shift 2; fi
  trace git "$@"
  case "$1" in
    config|add|remote) return 0 ;;
    fetch)
      [[ "$*" == 'fetch origin main' ]] || return 97
      FETCH_COUNT=$((FETCH_COUNT + 1))
      # TEST_FAIL_FETCH=N：前 N 次 fetch 全部失败（模拟网络瞬断）。
      if [[ "$FETCH_COUNT" -le "${TEST_FAIL_FETCH:-0}" ]]; then return 41; fi
      # TEST_FAIL_CONFIRM_FETCH=1：推送后的确认 fetch 全部失败。
      if [[ "${TEST_FAIL_CONFIRM_FETCH:-0}" == 1 && "$PUSHED" == 1 ]]; then return 41; fi
      if [[ "$FETCH_COUNT" -ge 2 ]]; then
        case "${TEST_CONFIRM:-same}" in
          advanced) REMOTE_SHA=eeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeeee ;;
          rewritten) REMOTE_SHA=ffffffffffffffffffffffffffffffffffffffff ;;
          malformed) REMOTE_SHA=invalid ;;
        esac
      fi
      TRACKING_SHA=$REMOTE_SHA
      ;;
    reset)
      [[ "$*" == 'reset --soft origin/main' ]] || return 97
      # --soft：工作区/暂存区保留，只把分支挪到 origin/main 顶端。
      # 若此时尚未 commit（重放上一轮已提交的内容），HEAD 就是 origin/main 的 SHA。
      HEAD_SHA=$TRACKING_SHA
      ;;
    diff)
      case "$*" in
        'diff --staged --quiet') return "${TEST_CHANGED:-1}" ;;
        'diff --cached --name-only') printf 'history.json.gz\nreport.md\n' ;;
        *) return 97 ;;
      esac
      ;;
    commit)
      if [[ "${TEST_FAIL_COMMIT:-0}" == 1 ]]; then return 42; fi
      COMMITTED=1
      HEAD_SHA=cccccccccccccccccccccccccccccccccccccccc
      ;;
    push)
      if [[ "$*" == 'push origin HEAD:main' ]]; then
        PUSH_COUNT=$((PUSH_COUNT + 1))
        if [[ "$PUSH_COUNT" -le "${TEST_FAIL_PUSH:-0}" ]]; then return 44; fi
        REMOTE_SHA=$HEAD_SHA
        PUSHED=1
        PUSHED_SHA=$HEAD_SHA
      elif [[ "${2:-} ${3:-} ${4:-}" == '--progress --force gitee' && "$#" == 5 ]]; then
        MIRROR_ATTEMPTS=$((MIRROR_ATTEMPTS + 1))
        if [[ "$MIRROR_ATTEMPTS" -le "${TEST_MIRROR_FAILURES:-0}" ]]; then return 45; fi
      else
        return 97
      fi
      ;;
    rev-parse)
      [[ "$*" == 'rev-parse --verify refs/remotes/origin/main^{commit}' ]] || return 97
      printf '%s\n' "$TRACKING_SHA"
      ;;
    merge-base)
      case "$*" in
        'merge-base --is-ancestor origin/main HEAD')
          # 分支顶端是否已经包含 origin/main：相同 SHA 才算包含，否则要走 reset。
          [[ "$TRACKING_SHA" == "$HEAD_SHA" ]] || return 1
          ;;
        "merge-base --is-ancestor HEAD $TRACKING_SHA")
          # 只认「本轮确实把 HEAD 推上去过」且远端仍指向它（或只是继续前进）。
          [[ "$PUSHED" == 1 ]] || return 1
          [[ "$PUSHED_SHA" == "$TRACKING_SHA" || "${TEST_CONFIRM:-same}" == advanced ]] || return 1
          ;;
        *) return 97 ;;
      esac
      ;;
    *) printf 'Unexpected fake git command\n' >&2; return 97 ;;
  esac
  return 0
}
python() {
  trace python "$@"
  [[ "$*" == 'tools/merge_history.py origin/main' ]] || return 97
  return "${TEST_MERGE_RC:-0}"
}
sleep() { trace sleep "$@"; }
install() {
  trace install "$@"
  # 离线替身：只模拟 `install -m 700 -d <dir>` 的建目录副作用。
  if [[ "${1:-}" == "-m" && "${3:-}" == "-d" ]]; then
    /usr/bin/mkdir -p "${4:-}"
  fi
  return 0
}
chmod() { trace chmod "$@"; return 0; }
date() { printf '2026-11-12 00:00 UTC\n'; }
paste() {
  local names='' line
  while IFS= read -r line; do names+="${names:+,}$line"; done
  printf '%s\n' "$names"
}
'''


class WorkflowSyncTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bash = shutil.which("bash")
        if not cls.bash:
            raise RuntimeError("Bash is required (use Git Bash on Windows)")
        cls.steps = load_steps()
        cls.commit = cls.by_id("commit_data")
        cls.mirror = cls.by_id("sync_gitee")
        cls.alert = next(s for s in cls.steps if s["name"] == "流程失败告警")

    @classmethod
    def by_id(cls, step_id):
        matches = [s for s in cls.steps if s.get("id") == step_id]
        if len(matches) != 1:
            raise AssertionError("Expected unique workflow step id: " + step_id)
        return matches[0]

    def run_script(self, step, **overrides):
        with tempfile.TemporaryDirectory(prefix="workflow-sync-") as directory:
            root = Path(directory)
            log, output = root / "calls", root / "output"
            # 不把真实 token/cookie、BASH_ENV、导出函数或 git 配置传给子进程。
            env = {k: v for k, v in os.environ.items()
                   if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
            env.update({"HOME": root.as_posix(), "PATH": "", "LC_ALL": "C.UTF-8",
                        "TEST_LOG": log.as_posix(), "GITHUB_OUTPUT": output.as_posix(),
                        "GITEE_SSH_KEY": "offline-placeholder", "SYNCED_SHA": REBASED,
                        "SYNC_GITEE_CODE": "true"})
            env.update({k: str(v) for k, v in overrides.items()})
            result = subprocess.run(
                [self.bash, "--noprofile", "--norc", "-e", "-o", "pipefail", "-s"],
                input=FAKE_SHELL + "\n" + step["run"], cwd=root, env=env,
                text=True, encoding="utf-8", capture_output=True, timeout=10)
            calls = [line.split("\t") for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []
            outputs = dict(line.split("=", 1) for line in output.read_text(encoding="utf-8").splitlines()) if output.exists() else {}
            return result, calls, outputs

    def mirror_allowed(self, outcome, sha, **status):
        return condition(self.mirror["if"], **status, **{
            "steps.commit_data.outcome": outcome,
            "steps.commit_data.conclusion": outcome,
            "steps.commit_data.outputs.synced_sha": sha})

    def alert_allowed(self, outcome, **status):
        return condition(self.alert["if"], **status, **{
            "steps.sync_gitee.outcome": outcome,
            # continue-on-error: true 的实际 conclusion，即使原始 outcome 失败。
            "steps.sync_gitee.conclusion": "success" if outcome == "failure" else outcome})

    def test_success_resets_onto_latest_remote_and_confirms_sha(self):
        # 检出的是旧 SHA（aaa），远端已前进到 bbb：合并并集后 reset --soft，重新落提交。
        result, calls, outputs = self.run_script(self.commit)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(outputs, {"synced_sha": LOCAL})
        self.assertNotIn(outputs["synced_sha"], (OLD, REMOTE))
        self.assertIn(["git", "reset", "--soft", "origin/main"], calls)
        self.assertIn(["python", "tools/merge_history.py", "origin/main"], calls)
        self.assertNotIn(["git", "pull", "--rebase", "origin", "main"], calls)
        self.assertLess(calls.index(["python", "tools/merge_history.py", "origin/main"]),
                        calls.index(["git", "reset", "--soft", "origin/main"]))
        self.assertLess(calls.index(["git", "reset", "--soft", "origin/main"]),
                        calls.index(["git", "commit", "-m", "数据更新 2026-11-12 00:00 UTC",
                                     "-m", "FILES: history.json.gz,report.md"]))
        self.assertLess(calls.index(["git", "push", "origin", "HEAD:main"]),
                        calls.index(["git", "merge-base", "--is-ancestor", "HEAD", LOCAL]))
        self.assertEqual([c for c in calls if c[:2] == ["git", "fetch"]],
                         [["git", "fetch", "origin", "main"], ["git", "fetch", "origin", "main"]])
        self.assertTrue(self.mirror_allowed("success", outputs["synced_sha"]))
        mirrored, mirror_calls, _ = self.run_script(self.mirror, SYNCED_SHA=outputs["synced_sha"])
        self.assertEqual(mirrored.returncode, 0, mirrored.stderr)
        self.assertEqual([c for c in mirror_calls if c[:2] == ["git", "push"]],
                         [["git", "push", "--progress", "--force", "gitee", LOCAL + ":refs/heads/main"]])

    def test_no_changes_still_syncs_ahead_remote(self):
        result, calls, outputs = self.run_script(self.commit, TEST_CHANGED=0)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(outputs, {"synced_sha": REMOTE})
        self.assertFalse(any(c[:2] == ["git", "commit"] for c in calls))
        self.assertIn(["git", "reset", "--soft", "origin/main"], calls)
        self.assertIn(["git", "push", "origin", "HEAD:main"], calls)
        mirrored, mirror_calls, _ = self.run_script(self.mirror, SYNCED_SHA=outputs["synced_sha"])
        self.assertEqual(mirrored.returncode, 0, mirrored.stderr)
        self.assertIn(["git", "push", "--progress", "--force", "gitee", REMOTE + ":refs/heads/main"], mirror_calls)

    def test_same_base_skips_reset(self):
        # 检出的就是远端最新（aaa == origin/main）：不需要 reset，合并不改历史。
        result, calls, outputs = self.run_script(self.commit, TEST_SAME_BASE=1)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(outputs, {"synced_sha": LOCAL})
        self.assertNotIn(["git", "reset", "--soft", "origin/main"], calls)
        self.assertIn(["git", "commit", "-m", "数据更新 2026-11-12 00:00 UTC",
                       "-m", "FILES: history.json.gz,report.md"], calls)

    def test_transient_network_failures_are_retried(self):
        # fetch 第 1 次瞬断 → 15 秒后重试成功。
        result, calls, outputs = self.run_script(self.commit, TEST_FAIL_FETCH=1)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(outputs, {"synced_sha": LOCAL})
        self.assertEqual([c for c in calls if c[0] == "sleep"], [["sleep", "15"]])
        # push 第 1 次瞬断 → 15 秒后重试成功。
        result, calls, outputs = self.run_script(self.commit, TEST_FAIL_PUSH=1)
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(outputs, {"synced_sha": LOCAL})
        self.assertEqual([c for c in calls if c[:2] == ["git", "push"]],
                         [["git", "push", "origin", "HEAD:main"], ["git", "push", "origin", "HEAD:main"]])
        self.assertEqual([c for c in calls if c[0] == "sleep"], [["sleep", "15"]])

    def test_remote_advances_after_push(self):
        result, calls, outputs = self.run_script(self.commit, TEST_CONFIRM="advanced")
        self.assertEqual(result.returncode, 0, result.stderr + result.stdout)
        self.assertEqual(outputs, {"synced_sha": ADVANCED})
        self.assertIn(["git", "merge-base", "--is-ancestor", "HEAD", ADVANCED], calls)

    def test_commit_and_sync_failures_never_export_sha(self):
        cases = [
            {"TEST_FAIL_FETCH": 3}, {"TEST_FAIL_CONFIRM_FETCH": 1},
            {"TEST_MERGE_RC": 1}, {"TEST_FAIL_COMMIT": 1},
            {"TEST_FAIL_PUSH": 3}, {"TEST_CONFIRM": "rewritten"},
            {"TEST_CONFIRM": "malformed"},
        ]
        for case in cases:
            with self.subTest(case=case):
                result, calls, outputs = self.run_script(self.commit, **case)
                self.assertNotEqual(result.returncode, 0, result.stdout)
                self.assertEqual(outputs, {})
                self.assertFalse(self.mirror_allowed("failure", outputs.get("synced_sha", ""), failed=True))
                self.assertTrue(self.alert_allowed("skipped", failed=True))
                pushes = [c for c in calls if c[:2] == ["git", "push"]]
                if case.get("TEST_FAIL_FETCH"):
                    # 3 次 fetch 全挂：不合并、不提交、不推送。
                    self.assertEqual(pushes, [])
                    self.assertFalse(any(c[:2] == ["git", "commit"] for c in calls))
                    self.assertEqual([c for c in calls if c[0] == "sleep"], [["sleep", "15"], ["sleep", "15"]])
                elif case.get("TEST_FAIL_CONFIRM_FETCH"):
                    # 推送后确认 fetch 3 次全挂：不能导出 SHA，禁止镜像。
                    self.assertEqual(len(pushes), 1)
                    self.assertIn("::error::", result.stdout)
                    self.assertEqual([c for c in calls if c[0] == "sleep"], [["sleep", "15"], ["sleep", "15"]])
                elif case.get("TEST_MERGE_RC"):
                    # 并集合并失败必须中止，不能把本地版本直接提交。
                    self.assertEqual(pushes, [])
                    self.assertFalse(any(c[:2] == ["git", "reset"] for c in calls))
                elif case.get("TEST_FAIL_COMMIT"):
                    self.assertEqual(pushes, [])
                elif case.get("TEST_FAIL_PUSH"):
                    # 3 次推送全挂：报错退出，不导出 SHA。
                    self.assertEqual(len(pushes), 3)
                    self.assertIn("::error::", result.stdout)
                    self.assertEqual([c for c in calls if c[0] == "sleep"], [["sleep", "15"], ["sleep", "15"]])
                else:
                    # 远端被改写（rewritten）或返回非法 SHA（malformed）：禁止镜像。
                    self.assertEqual(len(pushes), 1)
                    self.assertIn("::error::", result.stdout)

    def test_mirror_bounded_retries_and_failure_alert(self):
        for failures in (0, 1, 2, 3):
            with self.subTest(failures=failures):
                result, calls, _ = self.run_script(self.mirror, TEST_MIRROR_FAILURES=failures)
                expected = []
                for attempt in range(min(failures + 1, 3)):
                    if attempt:
                        expected.append(["sleep", "20"])
                    expected.append(["git", "push", "--progress", "--force", "gitee", REBASED + ":refs/heads/main"])
                self.assertEqual([c for c in calls if c[:2] == ["git", "push"] or c[0] == "sleep"], expected)
                self.assertEqual(result.returncode == 0, failures < 3, result.stdout + result.stderr)
                outcome = "failure" if result.returncode else "success"
                self.assertEqual(self.alert_allowed(outcome, failed=False), failures == 3)
                if failures == 3:
                    self.assertIn("::error::", result.stdout)

    def test_invalid_mirror_sha_never_pushes(self):
        for sha in ("", "HEAD", "a" * 39, "a" * 41, "g" * 40, REBASED + ":other", "$(git push origin HEAD)"):
            with self.subTest(sha=sha):
                result, calls, _ = self.run_script(self.mirror, SYNCED_SHA=sha)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(calls, [])
                self.assertIn("::error::", result.stdout)

    def test_missing_mirror_ssh_key_keeps_existing_skip(self):
        result, calls, _ = self.run_script(self.mirror, GITEE_SSH_KEY="")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(calls, [])
        self.assertIn("::warning::", result.stdout)

    def test_workflow_gates_and_wiring(self):
        self.assertEqual(self.mirror["continue-on-error"], "true")
        self.assertNotEqual(self.commit.get("continue-on-error"), "true")
        self.assertEqual(self.mirror["env"]["SYNCED_SHA"], "${{ steps.commit_data.outputs.synced_sha }}")
        self.assertLess(self.steps.index(self.commit), self.steps.index(self.mirror))
        self.assertLess(self.steps.index(self.mirror), self.steps.index(self.alert))
        self.assertTrue(any(s.get("run") == "python tools/selftest_workflow_sync.py" for s in self.steps))
        for outcome, sha, cancelled, failed in itertools.product(
                ("success", "failure", "skipped", "cancelled"), ("", REBASED), (False, True), (False, True)):
            with self.subTest(outcome=outcome, sha=sha, cancelled=cancelled, failed=failed):
                self.assertEqual(self.mirror_allowed(outcome, sha, cancelled=cancelled, failed=failed),
                                 not cancelled and outcome == "success" and bool(sha))
                self.assertEqual(self.alert_allowed(outcome, failed=failed), failed or outcome == "failure")
        self.assertTrue(condition(self.commit["if"], failed=True))
        self.assertFalse(condition(self.commit["if"], cancelled=True))


if __name__ == "__main__":
    unittest.main(verbosity=2)