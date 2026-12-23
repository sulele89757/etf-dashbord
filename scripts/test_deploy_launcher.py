#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""部署启动脚本专项回归：在隔离项目根运行原脚本，只由假 Docker 记录调用。

运行（Windows，需要 pwsh、docker compose 与 Git Bash）：
    python -X utf8 scripts/test_deploy_launcher.py
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


REPO = Path(__file__).resolve().parent.parent
ENTRY_SECRET = "Launcher-Entry-Only-8241"
WRITE_SECRET = "Launcher-Write-Only-8351"
PROXY_SECRET = "Launcher-Internal-Only-8461"
SECRETS = (ENTRY_SECRET, WRITE_SECRET, PROXY_SECRET)
POLICY = "LONGTERM_WRITE_POLICY=trusted_proxy\n"
ADDRESS = "ETF_TRUSTED_PROXY_IP=172.18.0.1\nLONGTERM_TRUSTED_PROXY_IPS=172.18.0.1\n"


class LauncherTests(unittest.TestCase):
    """覆盖默认与独立布局、成功/失败分支和实际传给 Compose 的环境文件。"""

    def setUp(self):
        """只准备临时夹具；Docker 查询的路径仅用于查找命令，不打开真实 env。"""
        self.pwsh = shutil.which("pwsh")
        self.docker = shutil.which("docker")
        self.bash = Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Git/bin/bash.exe"
        if not self.pwsh or not self.docker or not self.bash.is_file():
            self.skipTest("需要本机 pwsh、docker compose 与 Git Bash")
        self._temp = tempfile.TemporaryDirectory(prefix="etf-launcher-test-")
        self.addCleanup(self._temp.cleanup)
        # Windows 的 Git Bash 不能稳定读取系统临时目录的 POSIX 别名；仅将自动清理夹具放入项目 .playwright。
        self._temp.cleanup()
        self._temp = tempfile.TemporaryDirectory(prefix="deploy-launch-", dir=REPO / ".playwright")
        self.addCleanup(self._temp.cleanup)
        self.temp = Path(self._temp.name).resolve().as_posix()
        self.log = self.temp + "/docker-calls.jsonl"
        self.fake = Path(self.temp) / "bin/docker.py"
        self.fake.parent.mkdir(parents=True)
        self.fake.write_text(
            "# Synthetic stubbed Docker CLI: only records calls, never operates containers.\n"
            "import json, os, pathlib, subprocess, sys\n"
            "args = sys.argv[1:]\n"
            "with open(os.environ['ETF_TEST_CALL_LOG'], 'a', encoding='utf-8') as log:\n"
            "    log.write(json.dumps(args) + '\\n')\n"
            "if args and args[0] == 'compose' and 'config' in args:\n"
            "    p = subprocess.run([os.environ['ETF_TEST_REAL_DOCKER'], *args], check=False, capture_output=True, text=True)\n"
            "    sys.stdout.write(p.stdout or '')\n"
            "    sys.stderr.write(p.stderr or '')\n"
            "    raise SystemExit(p.returncode)\n"
            "if args and args[0] == 'compose':\n"
            "    raise SystemExit(int(os.environ.get('ETF_TEST_COMPOSE_EXIT', '0')))\n"
            "if args[:2] == ['inspect', '-f'] and len(args) == 4 and args[3] == 'etf-app':\n"
            "    probe = pathlib.Path(os.environ['ETF_TEST_PROBE_DIR']) / 'health.txt'\n"
            "    n = int(probe.read_text(encoding='utf-8')) if probe.exists() else 0\n"
            "    probe.write_text(str(n + 1), encoding='utf-8')\n"
             "    state = os.environ.get('ETF_TEST_HEALTH', 'healthy')\n"
             "    if state == 'unhealthy':\n"
             "        print(state)\n"
             "        raise SystemExit(int(os.environ.get('ETF_TEST_INSPECT_EXIT', '0')))\n"
             "    if state != 'healthy' and n == 0:\n"
             "        print(state)\n"
             "        raise SystemExit(int(os.environ.get('ETF_TEST_INSPECT_EXIT', '0')))\n"
             "    if state == 'healthy' and n == 0:\n"
            "        print(state)\n"
            "        raise SystemExit(int(os.environ.get('ETF_TEST_INSPECT_EXIT', '0')))\n"
             "    print('healthy')\n"
             "    raise SystemExit(0)\n"
            "raise SystemExit(93)\n", encoding="utf-8", newline="\n",
        )
        self.docker_win_shim = Path(self.temp) / "docker_win_shim.cmd"
        self.docker_win_shim.write_text(
            "@echo off\n"
            + "\"" + sys.executable + "\" \"" + str(self.fake) + "\" %*\n"
            + "exit /b %ERRORLEVEL%\n", encoding="utf-8")
        bash_posix = str(self.bash).replace("\\", "/")
        self.git_exe = str(self.bash.parent.parent / "usr/bin/bash.exe")
        # 只使用已核实的 Git Bash 工具链；不把宿主机的旧 MSYS 会话 PATH 混入测试 shell。
        unix_path = ":/usr/bin:/mingw64/bin:/usr/bin:/mingw64/bin"
        self.posix_path = self.temp + "/pythonbin" + unix_path
        Path(self.temp, "pythonbin").mkdir(exist_ok=True)
        py_posix = str(Path(sys.executable).resolve()).replace("\\", "/")
        self.posix_docker = Path(self.temp) / "my-docker"
        self.posix_docker.write_text(
            f"#!/bin/sh\nexec '{bash_posix}' -c 'exec \"$@\"' sh '{py_posix}' -X utf8 '{self.fake.as_posix()}' \"$@\"\n",
            encoding="utf-8", newline="\n")
        self.posix_docker.chmod(stat.S_IRWXU)
        self.bash_posix = self.git_exe.replace("\\", "/")
        shim = Path(self.temp) / "pythonbin" / "python3"
        shim.write_text(f"#!/bin/sh\nexec '{py_posix}' \"$@\"\n", encoding="utf-8", newline="\n")
        shim.chmod(stat.S_IRWXU)
        sleep_shim = Path(self.temp) / "pythonbin" / "sleep"
        sleep_shim.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
        sleep_shim.chmod(stat.S_IRWXU)

    @staticmethod
    def join_root(root: str, name: str) -> str:
        """按夹具根目录的路径风格拼出 Compose 与 env 的预期参数。"""
        return root.rstrip("/\\") + ("\\" if "\\" in root else "/") + name

    @staticmethod
    def arg_to_windows(value: str) -> str:
        """把 Git Bash 的 /c/... 路径还原为 Docker CLI 可解析的 C:/...。"""
        if len(value) > 2 and value[0] == "/" and value[2] == "/" and value[1].isalpha():
            return value[1].upper() + ":" + value[2:]
        return value

    def root_arg(self, root: Path, layout: str) -> str:
        """按 Windows PowerShell 或 Git Bash 返回可解析的夹具根目录。"""
        if layout == "windows":
            return str(root)
        return root.as_posix()

    def project(self, kind: str, *, layout: str = "installed", extra: str = "",
                compose_exit: int = 0, health: str = "healthy", inspect_exit: int = 0,
                create_env: bool = True, fast_sleep: bool = False, env_override: str | None = None):
        """建立每个用例独立的临时布局；原生 Windows 与 Git Bash 仅使用各自可解析的路径。"""
        win_root = tempfile.mkdtemp(prefix="case-", dir=self.temp)
        self.addCleanup(shutil.rmtree, win_root, True)
        work = win_root
        if layout == "installed":
            work = str(Path(win_root) / "checkout")
            (Path(work) / "deploy").mkdir(parents=True)
            if kind == "deploy":
                shutil.copyfile(REPO / "deploy/docker-compose.yml", Path(work) / "deploy/docker-compose.yml")
        Path(work).mkdir(exist_ok=True)
        (Path(work) / "deploy").mkdir(exist_ok=True)
        shutil.copyfile(REPO / "docker-compose.standalone.yml", Path(work) / "docker-compose.standalone.yml")
        (Path(work) / "data").mkdir()
        (Path(work) / "config").mkdir()
        shutil.copyfile(REPO / "deploy/Caddyfile", Path(work) / "deploy/Caddyfile")
        entry_dir = Path(work) / "deploy" if kind == "deploy" else Path(work)
        entry_dir.mkdir(exist_ok=True)
        entry = entry_dir / ("up.sh" if layout == "installed" else "up.ps1")
        source = REPO / "deploy" / entry.name
        if fast_sleep:
            text = source.read_text(encoding="utf-8-sig")
            old, new = (("Start-Sleep -Seconds 5", "Start-Sleep -Milliseconds 1")
                        if entry.name == "up.ps1" else ("sleep 5", "sleep 0.01"))
            entry.write_text(text.replace(old, new), encoding="utf-8")
        else:
            shutil.copyfile(source, entry)
        entry.chmod(0o755)
        env = entry_dir / ".env"
        other = Path(win_root) / "other-layout.env"
        if create_env and kind != "missing":
            other.write_bytes(f"BASIC_AUTH_PASSWORD={ENTRY_SECRET}\n".encode("utf-8"))
        valid = f"BASIC_AUTH_PASSWORD={ENTRY_SECRET}\n{POLICY}LONGTERM_WRITE_PASSWORD={WRITE_SECRET}\nLONGTERM_PROXY_TOKEN={PROXY_SECRET}\n{ADDRESS}"
        if env_override is not None:
            env.write_text(env_override, encoding="utf-8")
        elif create_env:
            env.write_text(valid + extra, encoding="utf-8")
        probe = entry_dir / "probe"
        probe.mkdir(exist_ok=True)
        start = Path(work) / ("config" if kind == "deploy" else "data" if kind == "standalone" else "fixture-probe")
        start.mkdir(exist_ok=True)
        # 仅临时夹具显式赋可访问位；Git Bash 在 Windows 的目录权限不能从创建模式推断。
        for d in (start, entry_dir, start.parent, entry_dir.parent, Path(work), Path(win_root)):
            d.chmod(0o755 if d in (entry_dir, entry_dir.parent) else 0o700)
        if env_override is not None or create_env:
            env.chmod(0o600)
        if not self.log:
            raise AssertionError("missing call log")
        Path(self.log).write_text("", encoding="utf-8")
        before = {str(p): (p.read_bytes(), p.stat().st_mtime_ns)
                  for p in (entry_dir, entry, Path(work) / "docker-compose.standalone.yml", other)
                  if p.is_file() and p != env}
        environment = {k: v for k, v in os.environ.items()
                       if k not in ("COMPOSE_FILE", "COMPOSE_ENV_FILES", "COMPOSE_PROFILE", "COMPOSE_DISABLE_ENV_FILE")}
        environment.update(PATH=self.posix_path,
                           ETF_TEST_CALL_LOG=str(Path(self.log)), ETF_TEST_PROBE_DIR=str(probe),
                           ETF_TEST_REAL_DOCKER=self.docker, ETF_TEST_COMPOSE_EXIT=str(compose_exit),
                           ETF_TEST_HEALTH=health, ETF_TEST_INSPECT_EXIT=str(inspect_exit),
                           ETF_TEST_DOCKER_WIN=str(self.docker_win_shim), ETF_TEST_DOCKER_POSIX=str(self.posix_docker))
        return {"work": work, "entry": entry, "env": env, "other": other, "before": before,
                "layout": layout, "kind": kind, "environment": environment, "probe": probe, "start": start,
                "compose": (Path(work) / "deploy/docker-compose.yml" if kind == "deploy"
                            else Path(work) / "docker-compose.standalone.yml")}

    def run_launcher(self, case):
        """运行原脚本的临时副本；以假 CLI 记录真实调用、返回码并核对夹具未被修改。"""
        env = case["environment"]
        root = Path(case["work"])
        root_arg = self.root_arg(root, case["layout"])
        case["root_arg"] = root_arg
        env["ETF_DEPLOY_TEST_ROOT"] = root_arg
        if case["layout"] == "windows":
            env["ETF_DEPLOY_TEST_DOCKER"] = env["ETF_TEST_DOCKER_WIN"]
            command = [self.pwsh, "-NoProfile", "-NonInteractive", "-File", str(case["entry"])]
        else:
            if sys.platform == "win32":
                env["PATH"] = env["PATH"].replace("\\", "/")
                env["ETF_DEPLOY_TEST_ROOT"] = root_arg.replace("\\", "/")
            # MSYSTEM 会让 Git 启动器对工作目录做路径转换；取消仅继承给测试子进程的此标记。
            env.pop("MSYSTEM", None)
            env["ETF_DEPLOY_TEST_DOCKER"] = env["ETF_TEST_DOCKER_POSIX"]
            bash = Path(self.bash).as_posix()
            script = Path(case["entry"]).as_posix().replace("C:/", "/c/", 1)
            syntax = subprocess.run([str(self.bash), "-n", Path(case["entry"]).as_posix()], env=env, capture_output=True, text=True, timeout=15)
            self.assertEqual(syntax.returncode, 0, syntax.stderr)
            posix_start = case["start"].as_posix().replace("C:/", "/c/", 1)
            posix_script = script
            # 外层只做 Git 路径转换，内层真实脚本解释器从临时副本读取；不拼接产品代码。
            command = [self.git_exe, posix_script]
        proc = subprocess.run(command, env=env, cwd=str(case["start"]), encoding="utf-8", errors="replace",
                              capture_output=True, timeout=50)
        calls = [json.loads(line) for line in Path(self.log).read_text(encoding="utf-8").splitlines() if line.strip()]
        case["calls"], case["output"], case["rc"] = calls, proc.stdout + proc.stderr, proc.returncode
        if case["other"].exists():
            self.assertEqual(case["other"].read_bytes(), f"BASIC_AUTH_PASSWORD={ENTRY_SECRET}\n".encode("utf-8"))
        for filename, (before, stamp) in case["before"].items():
            p = Path(filename)
            self.assertEqual((p.read_bytes(), p.stat().st_mtime_ns), (before, stamp), f"fixture changed: {p.name}")
        return case

    def assert_valid_case(self, case, kind, host, expected_policy: str = "trusted_proxy"):
        """核验实际配置在对应位置、端口提示/停止命令一致，并拒绝凭据回显。"""
        if case["rc"]:
            self.fail(f"{kind}: rc={case['rc']}；{case['output']}")
        self.assertFalse(any(secret in case["output"] for secret in SECRETS), "不得回显已有或生成凭据")
        compose_calls = [args for args in case["calls"] if args[:1] == ["compose"]]
        self.assertEqual(len(compose_calls), 1)
        args = compose_calls[0]
        if case["kind"] == "deploy":
            self.assertEqual(args, ["compose", "up", "-d", "--build"])
        else:
            compose_arg = self.join_root(case["root_arg"], "docker-compose.standalone.yml")
            env_arg = self.join_root(case["root_arg"], ".env")
            self.assertEqual(args, ["compose", "-f", compose_arg, "--env-file", env_arg, "up", "-d", "--build"])
            self.assertNotIn("--project-directory", args)
            if host == 18880:
                self.assertIn("独立 Compose 默认只映射宿主机 18880", case["output"])
                self.assertIn("请不要把独立 Compose 的手动 SITE_ADDRESS 改成 :18880", case["output"])
        if kind == "generate":
            env_rel = "deploy/.env" if case["kind"] == "deploy" else ".env"
            if case["layout"] == "windows":
                self.assertIn("新 .env", case["output"])
                self.assertIn(".env", case["output"])
            else:
                self.assertIn(self.join_root(case["root_arg"], env_rel), case["output"])
        else:
            self.assertIn(".env", case["output"])
        self.assertNotIn(str(case["other"]), case["output"])
        if not compose_calls:
            self.assertNotIn("构建并启动", case["output"])
        self.assertNotIn("SHIM-CALL", case["output"])
        # 将实际命令参数、实际 cwd 交给真实 Compose 的只读 config。显式 --env-file 由被测脚本提供，
        # deploy 不传时由 Compose 自己从 cwd 隐式发现，不用源码字样或固定文件位置替代验证。
        # 仅此探针子进程清除宿主同名变量，不改变被测脚本看到的环境。
        cfg_args = ["compose"]
        if case["kind"] == "standalone":
            cfg_args += ["-f", self.arg_to_windows(self.join_root(case["root_arg"], "docker-compose.standalone.yml")),
                         "--env-file", self.arg_to_windows(self.join_root(case["root_arg"], ".env"))]
        cfg_args += ["config", "--format", "json"]
        cfg = [sys.executable, "-X", "utf8", str(self.fake), *cfg_args]
        probe_env = {k: v for k, v in os.environ.items()
                     if not k.startswith("LONGTERM_") and k not in ("BASIC_AUTH_USER", "BASIC_AUTH_PASSWORD",
                                                                       "ETF_TRUSTED_PROXY_IP", "SITE_ADDRESS",
                                                                       "COMPOSE_FILE", "COMPOSE_ENV_FILES",
                                                                       "COMPOSE_PROFILE", "COMPOSE_DISABLE_ENV_FILE")}
        probe_env.update({"ETF_TEST_CALL_LOG": str(case["probe"] / "calls.jsonl"), "ETF_TEST_PROBE_DIR": str(case["probe"]), "ETF_TEST_REAL_DOCKER": str(self.docker)})
        compose_cwd = str(Path(case["work"]) / "deploy") if case["kind"] == "deploy" else case["work"]
        proc = subprocess.run(cfg, cwd=compose_cwd, env=probe_env, capture_output=True, text=True, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        try:
            doc = json.loads(proc.stdout)
        except json.JSONDecodeError:
            self.fail(f"compose config 未返回 JSON：rc={proc.returncode} stdout={proc.stdout!r} stderr={proc.stderr!r} cmd={cfg}")
        self.assertEqual(doc["services"]["caddy"]["ports"][0]["published"], str(host))
        self.assertEqual(doc["services"]["caddy"]["environment"]["SITE_ADDRESS"], ":8080")
        self.assertEqual(doc["services"]["caddy"]["networks"]["internal"]["ipv4_address"], "172.18.0.1")
        self.assertEqual(doc["services"]["app"]["environment"]["LONGTERM_WRITE_POLICY"], expected_policy)
        self.assertEqual(doc["services"]["app"]["environment"]["LONGTERM_TRUSTED_PROXY_IPS"], "172.18.0.1")
        if kind == "generate":
            self.assertTrue(case["env"].is_file())
            self.assertFalse(case["other"].exists())
            generated = case["env"].read_text(encoding="utf-8")
            values = [line.split("=", 1)[1] for line in generated.splitlines() if line.split("=", 1)[0] in ("BASIC_AUTH_PASSWORD", "LONGTERM_WRITE_PASSWORD", "LONGTERM_PROXY_TOKEN")]
            self.assertEqual(len(set(values)), 3)
            self.assertTrue(all(values) and len(values[0]) >= 12 and all(len(v) >= 40 for v in values[1:]))
            self.assertTrue(all(v not in case["output"] for v in values))
            if case["layout"] == "installed" and os.name != "nt":
                self.assertEqual(case["env"].stat().st_mode & 0o777, 0o600)
            self.assertIn(f"{case['env'].parent}/up.ps1" if case["layout"] == "windows" else "up.sh", generated)
            self.assertIn("SITE_ADDRESS=:8080", generated)
            self.assertIn("LONGTERM_WRITE_POLICY=trusted_proxy", generated)
            self.assertIn("ETF_TRUSTED_PROXY_IP=172.18.0.1", generated)
            self.assertIn("LONGTERM_TRUSTED_PROXY_IPS=172.18.0.1", generated)
            expected = (values[0], values[1], values[2], values[2])
        else:
            expected = (ENTRY_SECRET, WRITE_SECRET, PROXY_SECRET, PROXY_SECRET)
        self.assertEqual(doc["services"]["caddy"]["environment"]["BASIC_AUTH_PASSWORD"], expected[0])
        self.assertEqual(doc["services"]["app"]["environment"]["LONGTERM_WRITE_PASSWORD"], expected[1])
        self.assertEqual(doc["services"]["app"]["environment"]["LONGTERM_PROXY_TOKEN"], expected[2])
        self.assertEqual(doc["services"]["caddy"]["environment"]["LONGTERM_PROXY_TOKEN"], expected[3])
        self.assertIn(f"服务已就绪：http://127.0.0.1:{host}", case["output"])
        self.assertNotIn("健康检查未通过", case["output"])
        if host == 8080:
            self.assertNotIn("独立 Compose 默认只映射宿主机", case["output"])
        else:
            self.assertNotIn("127.0.0.1:8080", case["output"])
        self.assertTrue(any(args[:2] == ["inspect", "-f"] for args in case["calls"]))
        return doc

    def test_launchers(self):
        """对每个入口运行生成、已有配置、拒绝分支和远端检查的真实路径。"""
        for layout, kind, host in [("installed", "deploy", 8080), ("installed", "standalone", 18880), ("windows", "standalone", 18880)]:
            for variant, extra, expected in [
                ("generate", "", "新 .env"),
                ("valid", "", "服务已就绪"),
                ("missing", f"BASIC_AUTH_PASSWORD={ENTRY_SECRET}\n{POLICY}LONGTERM_WRITE_PASSWORD={WRITE_SECRET}\n", "LONGTERM_PROXY_TOKEN"),
                ("missing", f"BASIC_AUTH_PASSWORD={ENTRY_SECRET}\n{POLICY}LONGTERM_PROXY_TOKEN={PROXY_SECRET}\n", "LONGTERM_WRITE_PASSWORD"),
                ("missing", f"BASIC_AUTH_PASSWORD=\n", "BASIC_AUTH_PASSWORD"),
                ("missing", "BASIC_AUTH_PASSWORD=etf-dashboard\n", "BASIC_AUTH_PASSWORD"),
                ("missing", "BASIC_AUTH_PASSWORD=1234567\n", "BASIC_AUTH_PASSWORD"),
                ("valid", POLICY + "LONGTERM_WRITE_POLICY=local\n", "旧 .env 未指定代理写策略"),
                ("valid", POLICY + "LONGTERM_WRITE_POLICY=off\n", "服务已就绪"),
            ]:
                case = self.project(kind, layout=layout, extra=extra, create_env=(variant != "generate"),
                                    env_override=(extra if variant == "missing" else None))
                policy = ("local" if "LONGTERM_WRITE_POLICY=local" in extra
                          else "off" if "LONGTERM_WRITE_POLICY=off" in extra else "trusted_proxy")
                self.run_launcher(case)
                if variant == "generate":
                    self.assertEqual(case["rc"], 0, f"{layout}/{kind}/{variant}: {case['output']}")
                    self.assertIn(expected, case["output"])
                    if layout == "windows":
                        self.assertIn(".env", case["output"])
                    else:
                        self.assertIn(case["env"].as_posix(), case["output"])
                    self.assert_valid_case(case, variant, host)
                elif expected == "旧 .env 未指定代理写策略":
                    self.assertEqual(case["rc"], 0, f"{layout}/{kind}/{variant}: {case['output']}")
                    self.assertIn("服务已就绪", case["output"])
                    self.assertIn(expected, case["output"])
                    self.assert_valid_case(case, variant, host, expected_policy=policy)
                elif expected != "服务已就绪":
                    self.assertEqual(case["rc"], 1, f"{layout}/{kind}/{variant}: {case['output']}")
                    self.assertIn(expected, case["output"])
                    self.assertFalse(any(args[:1] == ["compose"] for args in case["calls"]))
                    self.assertNotIn("构建并启动", case["output"])
                    if variant == "missing":
                        self.assertEqual(case["env"].read_text(encoding="utf-8"), extra)
                    else:
                        self.assertFalse(any(s in case["output"] for s in SECRETS))
                else:
                    self.assert_valid_case(case, variant, host, expected_policy=policy)
        # 首次 inspect 未就绪、后续 healthy，检查轮询分支与继续运行的提示。
        for kind in ("deploy", "standalone"):
            case = self.project(kind, layout="installed", fast_sleep=True)
            case["environment"]["ETF_TEST_HEALTH"] = "starting"
            self.run_launcher(case)
            self.assert_valid_case(case, "valid", 8080 if kind == "deploy" else 18880)

    def test_failure_checks(self):
        """Compose 失败不等待；inspect 失败或健康超时仍给正确日志命令。"""
        for layout, kind, host in [("installed", "deploy", 8080), ("installed", "standalone", 18880), ("windows", "standalone", 18880)]:
            case = self.project(kind, layout=layout, compose_exit=1)
            self.run_launcher(case)
            self.assertNotEqual(case["rc"], 0)
            self.assertEqual(sum(args[:1] == ["compose"] for args in case["calls"]), 1)
            self.assertFalse(any(args[:1] == ["inspect"] for args in case["calls"]))
            self.assertNotIn("服务已就绪", case["output"])
            self.assertNotIn("SHIM-CALL", case["output"])
            self.assertFalse(any(s in case["output"] for s in SECRETS))
            if host == 8080:
                self.assertEqual(case["calls"][0], ["compose", "up", "-d", "--build"])
            else:
                self.assertEqual(case["calls"][0], ["compose", "-f",
                                                    self.join_root(case["root_arg"], "docker-compose.standalone.yml"),
                                                    "--env-file", self.join_root(case["root_arg"], ".env"), "up", "-d", "--build"])
            self.assertNotIn(str(case["other"]), case["output"])
        for layout, kind in [("installed", "deploy"), ("installed", "standalone"), ("windows", "standalone")]:
            case = self.project(kind, layout=layout, health="unhealthy", inspect_exit=1, fast_sleep=True)
            self.run_launcher(case)
            self.assertEqual(case["rc"], 0)
            self.assertIn("健康检查未通过", case["output"])
            self.assertIn("docker compose logs -f app", case["output"])
            self.assertNotIn("服务已就绪", case["output"])
            self.assertTrue(any(args[:2] == ["inspect", "-f"] for args in case["calls"]))


if __name__ == "__main__":
    unittest.main(verbosity=2)
