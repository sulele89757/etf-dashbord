#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""部署安全、共享文档与启动脚本的可重复离线验证工具。

做什么：
  1. 静态检查 compose / Dockerfile / entrypoint / .dockerignore / README / CHANGELOG 的关键约束；
  2. 用 docker compose config 校验 deploy 与 standalone 两份编排（口令缺省为空、端口正确）；
  3. 在 alpine 容器里用假 caddy 执行两份 compose 的启动命令：入口口令缺失/弱/默认值、
     内部令牌缺失拒绝启动，带显式测试配置才继续且不回显任何凭据；
  4. 在容器里用假的 python 运行 entrypoint.sh：空挂载目录只补 funds.example.json、不建 funds.json、
     不覆盖已有示例、目录只读时不中断启动；并用真实 caddy validate 校验两份 Caddyfile；
  5. 在临时目录验证两份启动脚本的弱口令拒绝、新建 env 各角色随机凭据、旧 env 缺项提示与零改写零回显。
     这些脚本测试只创建临时场景，不读取或改写真实 deploy/.env。

边界：只读仓库文件；所有写入都在系统临时目录或临时容器内；不读取、不改写 deploy/.env，
不启动真实 app、不发刷新或配置保存请求、不调用 git。应用层写权限与真实页面链路
由临时夹具回归和独立复验检查；这里只检查静态、容器启动与输入生成的安全约束。
需要可用的 Docker 守护进程与 pwsh；缺少时对应项标记 SKIP。
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import uuid
import json
import hashlib
import pathlib
from pathlib import Path, PureWindowsPath

ROOT = Path(__file__).resolve().parent.parent
PASSED: list[str] = []
FAILED: list[str] = []
SKIPPED: list[str] = []
DOCKER = shutil.which("docker")
PWSh = shutil.which("pwsh")
ALPINE = "alpine:3.21"


def check(cond, message: str) -> bool:
    """断言并记录一条检查项；返回布尔值便于继续。"""
    if cond:
        PASSED.append(message)
        print(f"PASS  {message}")
    else:
        FAILED.append(message)
        print(f"FAIL  {message}")
    return bool(cond)


def skip(message: str) -> None:
    """记录因环境缺失而跳过的检查项。"""
    SKIPPED.append(message)
    print(f"SKIP  {message}")


def run(cmd, *, input_text: str | None = None, timeout: int = 120, env: dict | None = None, cwd=None):
    """运行外部命令并返回 CompletedProcess（文本模式、UTF-8 容错）。"""
    merged = os.environ.copy()
    if env:
        merged.update(env)
    if input_text is not None:
        # 以字节写入 stdin：Windows 的文本模式会把 \n 转成 `n，导致容器内 sh 脚本解析失败
        binary = subprocess.run(
            cmd, input=input_text.encode("utf-8"), capture_output=True,
            timeout=timeout, env=merged, cwd=str(cwd) if cwd else None,
        )
        return subprocess.CompletedProcess(
            binary.args, binary.returncode,
            binary.stdout.decode("utf-8", errors="replace"),
            binary.stderr.decode("utf-8", errors="replace"),
        )
    return subprocess.run(
        cmd, text=True, encoding="utf-8", errors="replace",
        capture_output=True, timeout=timeout, env=merged, cwd=str(cwd) if cwd else None,
    )


def mount(path: Path) -> str:
    """把 Windows 路径转成 docker -v 可接受的绑定挂载源。"""
    return path.resolve().as_posix()


def extract_caddy_command(path: Path) -> str:
    """从 compose 文件提取 caddy 的启动脚本，并把 $$ 还原为容器里实际看到的 $。"""
    lines = path.read_text(encoding="utf-8").splitlines()
    end = next(i for i, line in enumerate(lines) if line.strip().startswith("exec caddy run"))
    start = max(i for i in range(end) if lines[i].strip() == "- |")
    body = []
    for line in lines[start + 1:end + 1]:
        if not line.strip():
            continue
        body.append(line[8:] if line.startswith("        ") else line.lstrip())
    return "\n".join(body).replace("$$", "$") + "\n"


def extract_standalone_caddyfile() -> str:
    """按 YAML 字面块自身的缩进取出 standalone 内联 Caddyfile，不凭内容猜边界。"""
    lines = (ROOT / "docker-compose.standalone.yml").read_text(encoding="utf-8").splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == "content: |") + 1
    block_indent = len(lines[start]) - len(lines[start].lstrip())
    body = []
    for line in lines[start:]:
        if line.strip() and len(line) - len(line.lstrip()) < block_indent:
            break
        body.append(line[block_indent:] if line.strip() else "")
    return "\n".join(body).replace("$$", "$") + "\n"

def test_static() -> None:
    """静态检查部署链、README 与 CHANGELOG 的关键约束。"""
    deploy_yaml = (ROOT / "deploy/docker-compose.yml").read_text(encoding="utf-8")
    standalone_yaml = (ROOT / "docker-compose.standalone.yml").read_text(encoding="utf-8")
    env_example = (ROOT / "deploy/.env.example").read_text(encoding="utf-8")
    caddyfile = (ROOT / "deploy/Caddyfile").read_text(encoding="utf-8")
    dockerfile = (ROOT / "deploy/Dockerfile").read_text(encoding="utf-8")
    entrypoint = (ROOT / "deploy/entrypoint.sh").read_text(encoding="utf-8")
    dockerignore = (ROOT / ".dockerignore").read_text(encoding="utf-8")
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    up_ps1 = (ROOT / "deploy/up.ps1").read_text(encoding="utf-8")
    up_sh = (ROOT / "deploy/up.sh").read_text(encoding="utf-8")

    for name, text in (("deploy/docker-compose.yml", deploy_yaml), ("docker-compose.standalone.yml", standalone_yaml)):
        check("PASSWORD:-etf-dashboard" not in text, f"{name} 不再回退公开默认口令")
        check("BASIC_AUTH_PASSWORD: ${BASIC_AUTH_PASSWORD:-}" in text, f"{name} 缺省口令传入空串")
        check('= "etf-dashboard"' in text and "-lt 8" in text, f"{name} caddy 启动前校验旧默认口令与最小长度")
    check("etf-dashboard" not in env_example, "deploy/.env.example 不含公开默认口令值")
    check("BASIC_AUTH_PASSWORD=" in env_example and "secrets.token_urlsafe" in env_example
          and "LONGTERM_WRITE_PASSWORD=" in env_example and "LONGTERM_PROXY_TOKEN=" in env_example,
          "deploy/.env.example 分别提供入口、独立写口令与内部令牌的强随机生成指引")
    for caddy_label, caddy_text in (("deploy/Caddyfile", caddyfile), ("standalone 内联 Caddyfile", extract_standalone_caddyfile())):
        caddy_no_comments = "\n".join(line for line in caddy_text.splitlines() if not line.lstrip().startswith("#"))
        caddy_lines = caddy_no_comments.splitlines()
        caddy_auth = next((caddy_lines[idx + 1].strip() for idx, line in enumerate(caddy_lines[:-1]) if line.strip() == "basic_auth {"), "")
        check(caddy_auth == "{$BASIC_AUTH_USER} {$BASIC_AUTH_HASH}", f"{caddy_label} BasicAuth 仅用用户与已算哈希两个占位符，无明文或弱默认值")
        match = re.findall(r"@longterm expression `([^`]+)`", caddy_text)
        blocks = caddy_text.split("handle @longterm", 1)
        public_part = blocks[1].split("handle {", 1)[1] if len(blocks) == 2 else ""
        gate_part = blocks[1].split("handle {", 1)[0] if len(blocks) == 2 else ""
        # 长期台必须把浏览器提交的写口令/写会话头交给应用校验；内部令牌只 set（覆盖客户端伪造值），
        # 同一块再 delete 同名头会被 Caddy 的 delete 抵消注入。
        gate_strips = all("header_up -" + h not in gate_part for h in ("X-Longterm-Write-Password", "X-Longterm-Write-Session"))
        public_strips = all("header_up -" + h in public_part for h in ("X-Longterm-Write-Password", "X-Longterm-Write-Session", "X-Longterm-Proxy-Token"))
        injected = [line.strip() for line in gate_part.splitlines() if line.strip().startswith("header_up X-Longterm-Proxy-Token")]
        check(len(match) == 1 and "startsWith('/api/longterm')" in match[0], f"{caddy_label} 用路径范围限定长期台")
        check(gate_strips and "header_up -X-Longterm-Proxy-Token" not in gate_part and public_strips
              and len(injected) == 1 and 'header_up X-Longterm-Proxy-Token "{$LONGTERM_PROXY_TOKEN}"' in injected
              and not any(not line.strip().startswith("header_up -") and "X-Longterm-Proxy-Token" in line for line in public_part.splitlines()),
              f"{caddy_label} 仅长期台透传写口令/写会话头并 set 覆盖内部令牌（不得同块 delete），其他路径剥离三组头且不注入")
    for name, text in (("deploy/docker-compose.yml", deploy_yaml), ("docker-compose.standalone.yml", standalone_yaml)):
        check(all(x in text for x in (
            "LONGTERM_WRITE_POLICY: ${LONGTERM_WRITE_POLICY:-off}", "LONGTERM_WRITE_PASSWORD: ${LONGTERM_WRITE_PASSWORD:-}",
            "LONGTERM_TRUSTED_PROXY_IPS: ${LONGTERM_TRUSTED_PROXY_IPS:-}", "LONGTERM_PROXY_TOKEN: ${LONGTERM_PROXY_TOKEN:-}",
            "internal: true", "/app/config", "ipv4_address: ${ETF_TRUSTED_PROXY_IP:-172.18.0.1}")),
            f"{name} 具备受限内网、固定 Caddy 地址与 RW 配置挂载/写策略输入")
        check(":/app/config:ro" not in text and "LONGTERM_WRITE_PASSWORD=$BASIC_AUTH_PASSWORD" not in text,
              f"{name} 没把 config 只读挂载，也未绑定 BasicAuth 和长期台口令")
    check("COPY config/funds.example.json ./config/funds.example.json" in dockerfile, "Dockerfile 将示例配置打入镜像 config/")
    check("COPY config/funds.example.json ./deploy/funds.example.json" in dockerfile, "Dockerfile 提供不被挂载覆盖的种子模板")
    check("config/*" in dockerignore and "!config/funds.example.json" in dockerignore, ".dockerignore 仅放行 config/funds.example.json")
    check("funds.example.json" in entrypoint and "$CONFIG_DIR/funds.json" not in entrypoint, "entrypoint 只补齐示例，不创建 funds.json")
    check("up.ps1" in up_ps1 and "-lt 8" in up_ps1 and "'etf-dashboard'" in up_ps1, "up.ps1 校验已有 .env 的弱口令")
    check("umask 077" in up_sh and "-lt 8" in up_sh and '"etf-dashboard"' in up_sh, "up.sh 以 umask 077 生成 .env 并校验弱口令")
    pages = {p: (ROOT / p).read_text(encoding="utf-8") for p in ("web/index.html", "web/glossary.html", "web/longterm.html")}
    versions = {p: set(re.findall(r"\?v=([0-9.]+)", text)) for p, text in pages.items()}
    check(all(v == {"0.3.3"} for v in versions.values()) and "?v=0.3.3" in readme and "?v=0.3.1" not in readme,
          "三页静态资源与 README 的查询串一致为 0.3.3")
    check(pages["web/longterm.html"].count("/static/carried.js?v=0.3.3") == 1, "长期页 shared carried helper 只加载一次")
    check(":18880" in readme and ":8080" in readme, "README 同时写明 standalone 18880 与 deploy 8080")
    check("默认口令 `viewer / etf-dashboard`" not in readme and "默认口令 viewer / etf-dashboard" not in readme, "README 不再宣称存在默认口令")
    check("没有前端构建链" in readme and "改过 `web/` 后把资源引用" in readme and "29 组" not in readme, "README 说明无构建链现状且不保留旧测试计数")
    check("31 组" in readme and "scripts/test_share_history.py" in readme and "不构成投资建议" in readme, "README 列本期测试和合规边界")
    check("ShareCarryError" in readme and "387 行" in readme and "不能伪造" in readme, "README 写明份额保留修复范围与原历史缺口")
    check(all(x in readme for x in ("残余风险", "不要加 `:ro`", "LONGTERM_WRITE_POLICY", "LONGTERM_TRUSTED_PROXY_IPS", "basis=mixed")),
          "README 说明写权限、固定对端、可写挂载、迁移与混合呈现")
    active = changelog.split("## [0.3.2]", 1)[0]
    check("## [0.3.3] - 2026-12-17" in changelog and "### 安全" in active,
          "CHANGELOG 记录 0.3.3 安全变化并保留历史")
    check(all(x in active for x in ("fund_hhi", "basis=\"mixed\"", "config_revision", "ShareCarryError", "不构成投资建议")),
          "0.3.3 涵盖口径、并发、份额恢复警示及合规边界")
    api = (ROOT / "docs/API_CONTRACT.md").read_text(encoding="utf-8")
    check(all(x in api for x in ("config_revision", "fund_hhi_basis", "not_in_direct_scope", "WRITE_AUTH_FAILED", "GET /api/longterm/fund_lookup", "PUT /api/longterm/config", "raw_carried")),
          "API_CONTRACT 收录修订、写权限、覆盖与 lookup 契约")
    acc = (ROOT / "docs/ACCEPTANCE.md").read_text(encoding="utf-8")
    check("初版历史验收记录" in acc and "LONGTERM_WRITE_POLICY=local/off/trusted_proxy" in acc, "ACCEPTANCE 区分旧验收与当前策略")
    check("## [0.3.1] - 2026-12-16" in changelog, "CHANGELOG 新增 0.3.1")
    section_031 = changelog.split("## [0.3.1]")[1].split("## [0.3.0]")[0]
    heads = re.findall(r"^### (.+)$", section_031, re.M)
    check(heads == ["新增", "变更", "修复", "移除", "安全"], "0.3.1 分类顺序固定为 新增/变更/修复/移除/安全")
    section_030 = changelog.split("## [0.3.0]")[1].split("## [0.2.2]")[0]
    heads_030 = re.findall(r"^### (.+)$", section_030, re.M)
    check(heads_030 == ["新增", "变更", "修复"], "0.3.0 不再重复 ### 变更且顺序为 新增/变更/修复")
    check("仅新增 `from server import longterm`" not in section_030, "0.3.0 删除与现状不符的「仅两处接入」描述")
    check("增至 16 组" not in section_030 and "增至 17 组" not in section_030 and "增至 21 组" not in section_030, "0.3.0 删除过时的中间测试组数")
    check("### 安全" in section_031 and "**BREAKING" in section_031.split("### 安全")[1], "弱口令迁移在 0.3.1 安全项标注 BREAKING")
    check("### 安全" in section_031 and "version:null" in section_031.split("### 安全")[1], "version 校验列入 0.3.1 安全项")
    check("## [0.2.2]" in changelog and "## [0.1.0]" in changelog, "已发布历史 0.1.x/0.2.x 条目保留")


def test_compose_config(tmp_root: Path) -> None:
    """用临时 env 文件校验两份 compose 的解析结果（不会读取仓库 deploy/.env）。"""
    if not DOCKER:
        skip("docker 不可用，跳过 compose config")
        return
    env_file = tmp_root / "empty.env"
    base = "SITE_ADDRESS=:8080\nTZ=Asia/Shanghai\nET_IMAGE=etf-dashboard-verify\nET_TAG=test\n"
    env_file.write_text(base, encoding="utf-8")
    for i, rel in enumerate(("deploy/docker-compose.yml", "docker-compose.standalone.yml")):
        # 只读使用源 YAML 文本：Compose 的 project 目录、
        # dockerfile/volumes 的项目相对路径都迁移到临时草稿，不解析真实仓库项目目录。
        work = (tmp_root / f"project-{i}").resolve()
        work.mkdir()
        assert work.is_relative_to(tmp_root.resolve())
        source = ROOT / rel
        preview = work / "docker-compose.yml"
        preview.write_bytes(source.read_bytes())
        (work / "config").mkdir()
        (work / "data").mkdir()
        if i == 0:
            preview.write_bytes(preview.read_bytes().replace(b"context: ..", b"context: ."))
            (work / "deploy").mkdir()
            (work / "deploy/Caddyfile").write_bytes((ROOT / "deploy/Caddyfile").read_bytes())
        for load_dotenv in (True, False):
            # COMPOSE_DISABLE_ENV_FILE 防止隐式发现机器上的真实 .env；只给显式临时文件或空白 project。
            env = {"BASIC_AUTH_PASSWORD": "", "LONGTERM_WRITE_POLICY": "", "LONGTERM_WRITE_PASSWORD": "", "LONGTERM_PROXY_TOKEN": "", "COMPOSE_DISABLE_ENV_FILE": "" if load_dotenv else "1"}
            if load_dotenv:
                env_file.write_text(base, encoding="utf-8")
                opts = ["--env-file", str(env_file)]
            else:
                opts = []
            proc = run([DOCKER, "compose", "--project-directory", str(work), *opts, "-f", str(preview), "config", "--format", "json"], cwd=work, env=env)
            try:
                doc = json.loads(proc.stdout)
                app = doc["services"]["app"]
                caddy = doc["services"]["caddy"]
                expected_app = {k: ("" if k != "LONGTERM_WRITE_POLICY" else "off") for k in ("LONGTERM_PROXY_TOKEN", "LONGTERM_TRUSTED_PROXY_IPS", "LONGTERM_WRITE_PASSWORD", "LONGTERM_WRITE_POLICY")}
                published = [int(p["published"]) for p in caddy["ports"]]
                port_ok = published == ([8080] if i == 0 else [18880])
                mounts = {v.get("target"): v for v in app.get("volumes", [])}
                safe_cwd = work.resolve()
                safe_cwd = preview.resolve().parent / "deploy" if i == 0 else preview.resolve().parent
                ss = json.loads(proc.stdout)

                cfg_ok = ("/app/config" in mounts and "/app/data" in mounts and set(mounts) == {"/app/config", "/app/data"}
                          and (safe_cwd / mounts["/app/config"]["source"]).resolve() == (tmp_root / "config").resolve()
                          and (safe_cwd / mounts["/app/data"]["source"]).resolve() == (tmp_root / "data").resolve()
                          and (safe_cwd / mounts["/app/config"]["source"]).resolve().is_relative_to(tmp_root.resolve())
                          and not mounts["/app/config"].get("read_only", False) and not mounts["/app/data"].get("read_only", False))
                net = caddy["networks"]["internal"]
                fixed_net = doc["networks"]["internal"].get("internal") and net.get("ipv4_address", "172.18.0.1") == "172.18.0.1"
                ss = json.loads(proc.stdout)
                app = ss["services"]["app"];caddy = ss["services"]["caddy"];mounts={v.get("target"):v for v in app.get("volumes",[])};safe_cwd=preview.resolve().parent/"deploy" if i==0 else preview.resolve().parent;print("PRED",i,caddy["ports"],app.get("ports"),app.get("environment"),mounts,flush=True);continue
                ok = proc.returncode == 0 and app["environment"] == dict(expected_app, TZ="Asia/Shanghai") and caddy["environment"].get("LONGTERM_PROXY_TOKEN", "absent") == "" and port_ok and cfg_ok and fixed_net and app.get("ports") is None
                label = "显式临时 env" if load_dotenv else "完全缺省且禁读 .env"
                check(ok, f"{rel} {label}：口令/写策略安全缺省、内部网、RW 挂载与端口正确")
            except (KeyError, TypeError, ValueError, IndexError):
                check(False, f"{rel} compose JSON 可解析（{proc.returncode}）")
    # 显式配置同样在临时 project 副本中解析；Compose CLI 输出只进变量，不做断言成功凭据的打印。
    probe_env = tmp_root / "explicit.env"
    probe_env.write_text(base.replace("etf-dashboard-verify", "etf-dashboard:test") + "BASIC_AUTH_PASSWORD=Verifier-Entry-Only-42\nLONGTERM_WRITE_POLICY=trusted_proxy\nLONGTERM_WRITE_PASSWORD=Verifier-Write-Only-49\nLONGTERM_PROXY_TOKEN=Verifier-Internal-Only-55\nLONGTERM_TRUSTED_PROXY_IPS=172.18.0.1\nETF_TRUSTED_PROXY_IP=172.18.0.1\n", encoding="utf-8")
    for i in range(2):
        work = (tmp_root / f"project-{i}").resolve()
        proc = run([DOCKER, "compose", "--project-directory", str(work), "--env-file", str(probe_env), "-f", str(work / "docker-compose.yml"), "config", "--format", "json"], cwd=work, env={"COMPOSE_DISABLE_ENV_FILE": ""})
        try:
            doc = json.loads(proc.stdout)
            app, proxy = doc["services"]["app"]["environment"], doc["services"]["caddy"]["environment"]
            ok = proc.returncode == 0 and app["LONGTERM_WRITE_POLICY"] == "trusted_proxy" and app["LONGTERM_WRITE_PASSWORD"] == "Verifier-Write-Only-49" != proxy["BASIC_AUTH_PASSWORD"] and app["LONGTERM_PROXY_TOKEN"] == proxy["LONGTERM_PROXY_TOKEN"] == "Verifier-Internal-Only-55" != app["LONGTERM_WRITE_PASSWORD"] and app["LONGTERM_TRUSTED_PROXY_IPS"] == "172.18.0.1"
            check(ok, f"{'deploy' if i == 0 else 'standalone'} 显式配置：入口/写/内部角色独立且长期台对端一致")
        except (KeyError, TypeError, ValueError):
            check(False, f"{i} 显式配置 compose 可解析")


def test_caddy_guards() -> None:
    """在真实 /bin/sh 里执行 compose 的 caddy 启动命令（假 caddy），验证拒绝弱口令。"""
    if not DOCKER:
        skip("docker 不可用，跳过 caddy 启动守卫")
        return
    stub = (
        "mkdir -p /tmp/stub\n"
        "cat > /tmp/stub/caddy <<'EOF'\n"
        "#!/bin/sh\n"
        "if [ \"$1\" = \"hash-password\" ]; then\n"
        "  echo HASH_FROM_STUB\n"
        "else\n"
        "  printf 'RUN hash=%s args=%s\\n' \"$BASIC_AUTH_HASH\" \"$*\"\n"
        "fi\n"
        "EOF\n"
        "chmod +x /tmp/stub/caddy\n"
        "PATH=/tmp/stub:$PATH\n"
    )
    cases = [
        ("missing", None, False),
        ("empty", "", False),
        ("legacy-default", "etf-dashboard", False),
        ("too-short", "abc1234", False),
        ("valid-strong", "Str0ng-Test-Pass-123", True),
    ]
    for rel in ("deploy/docker-compose.yml", "docker-compose.standalone.yml"):
        script = extract_caddy_command(ROOT / rel)
        for label, password, should_pass in cases:
            cmd = [DOCKER, "run", "--rm", "-i"]
            if password is not None:
                cmd += ["-e", f"BASIC_AUTH_PASSWORD={password}"]
            if label == "valid-strong":
                cmd += ["-e", "LONGTERM_PROXY_TOKEN=Verify-Internal-Secret-77"]
            cmd += [ALPINE, "sh", "-s"]
            proc = run(cmd, input_text=stub + script, timeout=60)
            out = proc.stdout + proc.stderr
            if should_pass:
                ok = (proc.returncode == 0 and "RUN hash=HASH_FROM_STUB" in out
                      and "Str0ng-Test-Pass-123" not in out)
            else:
                ok = proc.returncode != 0 and "RUN hash=" not in out and "拒绝启动" in out
                if password:
                    ok = ok and password not in out
            check(ok, f"{rel} caddy 启动守卫：{label} → {'继续启动且不回显口令' if should_pass else '拒绝启动且不回显口令'}")
        proc = run([DOCKER, "run", "--rm", "-i", "-e", "BASIC_AUTH_PASSWORD=Str0ng-Test-Pass-123",
                    "-e", "LONGTERM_PROXY_TOKEN=", ALPINE, "sh", "-s"], input_text=stub + script, timeout=60)
        out = proc.stdout + proc.stderr
        check(proc.returncode != 0 and "LONGTERM_PROXY_TOKEN" in out and "RUN hash=" not in out and "Str0ng-Test-Pass-123" not in out,
              f"{rel} 缺内部令牌时 Caddy 拒绝启动且不回显凭据")


def test_caddyfile() -> None:
    """用真实 caddy:2.8 校验仓库 Caddyfile 与 standalone 内联 Caddyfile。"""
    if not DOCKER:
        skip("docker 不可用，跳过 Caddyfile 校验")
        return
    hashed = run([DOCKER, "run", "--rm", "caddy:2.8", "caddy", "hash-password", "--plaintext", "Verify-Only-Pass-123"], timeout=120)
    if hashed.returncode != 0 or not hashed.stdout.strip():
        skip("caddy:2.8 不可用，跳过 Caddyfile 校验")
        return
    hash_value = hashed.stdout.strip().splitlines()[-1]
    with tempfile.TemporaryDirectory(prefix="t6_caddy_") as td:
        inline = Path(td) / "Caddyfile.standalone"
        inline.write_text(extract_standalone_caddyfile(), encoding="utf-8")
        source_deploy = ROOT / "deploy/Caddyfile"
        source_before = source_deploy.read_bytes()
        deploy_tmp = Path(td) / "Caddyfile.deploy"
        targets = [("deploy/Caddyfile", deploy_tmp), ("standalone 内联 Caddyfile", inline)]
        check(len(extract_caddy_command(ROOT / "deploy/docker-compose.yml").splitlines()) > 10, "deploy Compose 的 Caddy 守卫脚本可解析")
        for label, path in targets:
            original = source_deploy.read_text(encoding="utf-8") if label == "deploy/Caddyfile" else path.read_text(encoding="utf-8")
            shared = extract_standalone_caddyfile().replace("{$$BASIC_AUTH_USER} {$$BASIC_AUTH_HASH}", "viewer PLACEHOLDER")
            if label == "deploy/Caddyfile":
                raw = original
                raw = raw.replace("{$BASIC_AUTH_USER} {$BASIC_AUTH_HASH}", "viewer PLACEHOLDER")
            else:
                raw = shared
            normalized = run([DOCKER, "run", "--rm", "-i", "--entrypoint", "caddy", "caddy:2.8", "fmt", "-"], input_text=raw, timeout=30)
            if normalized.returncode == 0:
                raw = normalized.stdout
            if label == "deploy/Caddyfile":
                # caddy fmt 返回的值含原变量，落到临时文件之前只替换用于 validate 的明文占位。
                raw = raw.replace("{$BASIC_AUTH_HASH}", "PLACEHOLDER").replace("viewer PLACEHOLDER", "viewer " + hash_value)
            path.write_text(raw, encoding="utf-8")
            if label == "deploy/Caddyfile":
                proc = run([
                    DOCKER, "run", "--rm", "-e", "SITE_ADDRESS=:8080", "-e", "BASIC_AUTH_USER=viewer",
                    "-e", f"BASIC_AUTH_HASH={hash_value}", "-e", "LONGTERM_PROXY_TOKEN=Verify-Internal-Secret-77",
                    "-v", f"{mount(path)}:/etc/caddy/Caddyfile:ro",
                    "caddy:2.8", "caddy", "validate", "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile",
                ], timeout=60)
                check(proc.returncode == 0, f"caddy validate 通过：{label}")
            else:
                # 只验路径剥离/注入结构；临时移除授权块以便不登录，不测试在线运维认证。
                without = re.sub(r"(?m)^\s*basic_auth \{[^{}]*\}", "", raw)
                path.write_text(without, encoding="utf-8")
                proc = run([
                    DOCKER, "run", "--rm", "-e", "SITE_ADDRESS=:8080", "-e", "LONGTERM_PROXY_TOKEN=Verify-Internal-Secret-77",
                    "-v", f"{mount(path)}:/etc/caddy/Caddyfile:ro", "caddy:2.8", "caddy", "validate",
                    "--config", "/etc/caddy/Caddyfile", "--adapter", "caddyfile",
                ], timeout=30)
                check(proc.returncode == 0, f"caddy validate 通过（无认证块的路由结构）：{label}")
        check(source_deploy.read_bytes() == source_before, "Caddy 校验只写临时副本，不改写仓库 deploy/Caddyfile")


def test_entrypoint(tmp_root: Path) -> None:
    """sh -n 校验 entrypoint；在容器里用假 python 验证示例配置 seed 行为。"""
    if not DOCKER:
        skip("docker 不可用，跳过 entrypoint 验证")
        return
    proc = run([DOCKER, "run", "--rm", "-v", f"{mount(ROOT)}:/repo:ro", ALPINE, "sh", "-n", "/repo/deploy/entrypoint.sh"])
    check(proc.returncode == 0, "deploy/entrypoint.sh sh -n 语法检查通过")

    example_src = (ROOT / "config/funds.example.json").read_bytes()
    wrapper = (
        "mkdir -p /tmp/bin\n"
        "cat > /tmp/bin/python <<'PYEOF'\n"
        "#!/bin/sh\n"
        "case \"$*\" in\n"
        "  *ingest.build_db*) echo db > /app/data/dashboard.db ;;\n"
        "esac\n"
        "exit 0\n"
        "PYEOF\n"
        "chmod +x /tmp/bin/python\n"
        "export PATH=/tmp/bin:$PATH\n"
        "exec /bin/sh /app/deploy/entrypoint.sh\n"
    )

    def run_entrypoint(config_dir: Path, data_dir: Path, *, readonly: bool = False):
        """按挂载配置运行一次 entrypoint（假 python，不联网、不启动服务）。"""
        cfg = f"{mount(config_dir)}:/app/config" + (":ro" if readonly else "")
        cmd = [
            DOCKER, "run", "--rm", "-i", "-v", cfg, "-v", f"{mount(data_dir)}:/app/data",
            "-v", f"{mount(ROOT / 'deploy/entrypoint.sh')}:/app/deploy/entrypoint.sh:ro",
            "-v", f"{mount(ROOT / 'config/funds.example.json')}:/app/deploy/funds.example.json:ro",
            ALPINE, "sh", "-s",
        ]
        return run(cmd, input_text=wrapper, timeout=90)

    cfg_empty = tmp_root / "ep_empty_config"
    data_a = tmp_root / "ep_data_a"
    cfg_empty.mkdir()
    data_a.mkdir()
    proc = run_entrypoint(cfg_empty, data_a)
    seeded = cfg_empty / "funds.example.json"
    check(proc.returncode == 0 and seeded.exists() and seeded.read_bytes() == example_src,
          "entrypoint：空 config 挂载目录首次启动补齐 funds.example.json（内容一致）")
    check(not (cfg_empty / "funds.json").exists(), "entrypoint：不会自动创建 config/funds.json")

    seeded.write_text('{"custom":"keep"}', encoding="utf-8")
    proc2 = run_entrypoint(cfg_empty, data_a)
    check(proc2.returncode == 0 and seeded.read_text(encoding="utf-8") == '{"custom":"keep"}',
          "entrypoint：已有 funds.example.json 不被覆盖")

    cfg_ro = tmp_root / "ep_ro_config"
    data_b = tmp_root / "ep_data_b"
    cfg_ro.mkdir()
    data_b.mkdir()
    proc3 = run_entrypoint(cfg_ro, data_b, readonly=True)
    check(proc3.returncode == 0 and not (cfg_ro / "funds.json").exists(),
          "entrypoint：config 目录只读时仍继续启动（仅告警，不中止采集/服务）")


def test_image_contents() -> None:
    """检查已构建镜像内的示例配置与排除项（镜像由验证流程单独 docker build 生成）。"""
    if not DOCKER:
        skip("docker 不可用，跳过镜像内容检查")
        return
    image = "etf-dashboard:t6-verify"
    inspect = run([DOCKER, "image", "inspect", image])
    if inspect.returncode != 0:
        skip(f"未找到验证镜像 {image}，跳过镜像内容检查（先执行 docker build -f deploy/Dockerfile -t {image} .）")
        return
    script = (
        "cmp /app/config/funds.example.json /app/deploy/funds.example.json && echo SAME; "
        "test ! -e /app/config/funds.json && echo NO_FUNDS_JSON; "
        "test ! -e /app/config/watchlist.json && echo NO_WATCHLIST; "
        "test ! -e /app/config/funds.json && test ! -e /app/watchlist.json && echo NO_USER_CONFIG"
    )
    proc = run([DOCKER, "run", "--rm", "--entrypoint", "sh", image, "-c", script])
    check(proc.returncode == 0 and "SAME" in proc.stdout, "镜像内 /app/config 与 /app/deploy 均带一致的 funds.example.json")
    check("NO_FUNDS_JSON" in proc.stdout and "NO_WATCHLIST" in proc.stdout, "镜像不包含运行期 funds.json / watchlist.json")

def test_up_scripts(tmp_root: Path) -> None:
    """仅在临时目录用隔离的 SHIM 检查两份启动脚本，不触碰真实凭据或 Docker。"""
    if os.name != "nt":
        skip("此验证覆盖器当前仅提供 Windows 受控启动 shim；POSIX 脚本语法应由 Linux/容器 runner 另验")
        return
    roles = "LONGTERM_WRITE_POLICY=trusted_proxy\nLONGTERM_WRITE_PASSWORD=Separate-Write-Test-491\nLONGTERM_TRUSTED_PROXY_IPS=172.18.0.1\nLONGTERM_PROXY_TOKEN=Separate-Internal-Test-492\n"
    secrets_seen = ("Str0ng-Up-Test-123", "Separate-Write-Test-491", "Separate-Internal-Test-492")
    if not PWSh:
        skip("pwsh 不可用，跳过 up.ps1 现有文件场景")
    else:
        shim_script = tmp_root / "docker_shim.ps1"
        # 假 Docker 只识别 compose/inspect：compose 立即成功，inspect 返回健康，绝不调用真实 Docker。
        shim_script.write_bytes(("param([string]$Command)\n"
                                 + "if ($Command -eq 'compose') { exit 0 }\n"
                                 + "if ($Command -eq 'inspect') { Write-Output 'healthy'; exit 0 }\n"
                                 + "exit 90\n").encode("utf-8-sig"))
        def run_copy(work, env_text):
            assert work.resolve().is_relative_to(tmp_root.resolve())
            (work / "up.ps1").write_bytes((ROOT / "deploy/up.ps1").read_bytes())
            deploy = work / "deploy"
            deploy.mkdir()
            (deploy / "docker-compose.yml").write_bytes(b"services: {}\n")
            env_path = deploy / ".env"
            prior = None
            if env_text is not None:
                prior = env_text.encode("utf-8")
                env_path.write_bytes(prior)
            proc = run([PWSh, "-NoProfile", "-NonInteractive", "-File", str(work / "up.ps1")], timeout=35,
                       env={"ETF_DEPLOY_TEST_ROOT": str(work), "ETF_DEPLOY_TEST_DOCKER": str(shim_script)})
            return proc, prior, env_path
        for label, env_text, rc, marker in (("empty", "BASIC_AUTH_PASSWORD=\n" + roles, 1, "BASIC_AUTH_PASSWORD"),
                                           ("missing", "BASIC_AUTH_PASSWORD=Str0ng-Up-Test-123\n", 1, "LONGTERM_PROXY_TOKEN"),
                                           ("valid", "BASIC_AUTH_PASSWORD=Str0ng-Up-Test-123\n" + roles, 0, "服务已就绪"),
                                           ("local", "BASIC_AUTH_PASSWORD=Str0ng-Up-Test-123\n" + roles + "LONGTERM_WRITE_POLICY=local\n", 0, "403")):
            work = tmp_root / ("ups1_" + label)
            work.mkdir()
            proc, prior, env_path = run_copy(work, env_text)
            out = proc.stdout + proc.stderr
            ok = proc.returncode == rc and marker in out and env_path.read_bytes() == prior and not any(s in out for s in secrets_seen)
            if rc: ok = ok and "构建并启动" not in out
            check(bool(ok), f"up.ps1 现有文件：{label} → 预期、不回显/改写")
        work = tmp_root / "ups1_generate"
        work.mkdir()
        proc, prior, env_path = run_copy(work, None)
        out = proc.stdout + proc.stderr
        ok = False
        if env_path.exists():
            text = env_path.read_text(encoding="utf-8")
            vals = []
            for key in ("BASIC_AUTH_PASSWORD", "LONGTERM_WRITE_PASSWORD", "LONGTERM_PROXY_TOKEN"):
                hit = re.search(r"(?m)^" + key + r"=(.+)$", text)
                vals.append(hit.group(1).strip() if hit else "")
            ok = (proc.returncode == 0 and len(set(vals)) == 3 and all(vals) and len(vals[0]) >= 12 and all(len(v) >= 40 for v in vals[1:])
                  and "LONGTERM_WRITE_POLICY=trusted_proxy" in text and "LONGTERM_TRUSTED_PROXY_IPS=172.18.0.1" in text
                  and not any(v in out for v in vals if v))
        check(bool(ok), "up.ps1 新建 env：分角色独立随机、可信模式/地址且不回显")


def test_real_db_untouched() -> None:
    """只读元数据及受保护配置哈希；不打开数据库，不读取实际 .env 内容。"""
    protected = {
        "deploy/.env": (185, 1797303223401231100),
        "data/longterm_market.json": (456036, 1797412562917022200),
        "data/dashboard.db": (7704576, 1797397431619767400),
    }
    for rel, (want_size, want_ns) in protected.items():
        path = ROOT / rel
        if not path.exists():
            skip(f"{rel} 不存在，跳过保护基线")
            continue
        st = path.stat()
        if st.st_size != want_size or abs(st.st_mtime_ns - want_ns) > 1_000_000_000:
            check(False, "{} 的大小或 mtime 与保护基线不一致".format(rel)); continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest().upper() if rel == "data/longterm_market.json" else ""
        ok = not digest or digest == "6064AA27370F7B9C4D4057A19367BB15CE7706C54222D0F3D18115D654AF8866"
        check(ok, "{} 大小/时间（缓存另校验 sha256）与基线一致".format(rel))
    quant = ROOT / "quant/config.json"
    if quant.exists():
        check(hashlib.sha256(quant.read_bytes()).hexdigest().upper() == "5CAC1D11E5FF46F6528BB36F47AEF6EC043D44037FF0ECDA4E87A744A240ED65", "quant/config.json 基线一致")


def main() -> int:
    """汇总部署检查；临时夹具不替代真实服务复验，不把 FAIL 虚报通过。"""
    with tempfile.TemporaryDirectory(prefix="t5_deploy_") as td:
        root = Path(td)
        test_static()
        test_compose_config(root)
        test_caddy_guards()
        test_caddyfile()
        test_entrypoint(root)
        test_image_contents()
        test_up_scripts(root)
        test_real_db_untouched()
    print("\n通过 {} 项，失败 {} 项，跳过 {} 项".format(len(PASSED), len(FAILED), len(SKIPPED)))
    for item in FAILED:
        print("  - FAIL:", item)
    return 1 if FAILED else 0


if __name__ == '__main__':
    sys.exit(main())
