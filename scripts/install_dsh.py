"""Install the sshlab-mcp DSH plugin from npm using the fastest reachable registry."""

import argparse
import http.client
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor

PROFILE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*")
PACKAGE = "sshlab-mcp-dsh"
REGISTRY_OFFICIAL = "https://registry.npmjs.org/"
REGISTRY_MIRRORS = ("https://registry.npmmirror.com/",)
PROBE_TIMEOUT_SECONDS = 4.0
PROBE_MAX_BYTES = 262144


def registry_probe_url(registry, package=PACKAGE):
    return registry.rstrip("/") + "/" + package


def probe_registry(
    url,
    opener=None,
    timeout=PROBE_TIMEOUT_SECONDS,
    max_bytes=PROBE_MAX_BYTES,
    clock=time.perf_counter,
):
    """Measure how quickly one npm registry answers and streams package metadata."""
    opener = opener or urllib.request.urlopen
    started = clock()
    try:
        with opener(url, timeout=timeout) as response:
            status = getattr(response, "status", None)
            if status not in (None, 200):
                return None
            data = response.read(max_bytes)
        if not data:
            return None
        elapsed = max(clock() - started, 1e-6)
        return {
            "url": url,
            "bytes": len(data),
            "elapsed_seconds": elapsed,
            "bytes_per_second": len(data) / elapsed,
        }
    except (OSError, ValueError, http.client.HTTPException):
        return None


def select_registry(env=None, prober=None, package=PACKAGE):
    """Pick the fastest reachable npm registry while honoring explicit configuration."""
    env = os.environ if env is None else env
    explicit = str(env.get("SSHLAB_MCP_NPM_REGISTRY") or "").strip()
    if explicit:
        return {
            "registry": explicit,
            "source": "explicit",
            "candidates": [explicit],
            "probes": [],
        }
    configured = str(
        env.get("npm_config_registry") or env.get("NPM_CONFIG_REGISTRY") or ""
    ).strip()
    if configured:
        return {"registry": None, "source": "env", "candidates": [], "probes": []}
    official = str(env.get("SSHLAB_MCP_NPM_OFFICIAL") or REGISTRY_OFFICIAL).strip()
    mirrors = env.get("SSHLAB_MCP_NPM_MIRRORS")
    mirror_urls = (
        [item.strip() for item in str(mirrors).split(",") if item.strip()]
        if mirrors is not None
        else list(REGISTRY_MIRRORS)
    )
    candidates = [official, *mirror_urls]
    prober = prober or probe_registry

    def measure(registry):
        try:
            return registry, prober(registry_probe_url(registry, package))
        except (OSError, ValueError, http.client.HTTPException):
            return registry, None

    with ThreadPoolExecutor(max_workers=max(1, len(candidates))) as pool:
        measured = list(pool.map(measure, candidates))
    probes = [{"registry": registry, "probe": probe} for registry, probe in measured]
    reachable = [
        (registry, probe)
        for registry, probe in measured
        if isinstance(probe, dict) and probe.get("bytes_per_second", 0) > 0
    ]
    reachable.sort(key=lambda item: item[1]["bytes_per_second"], reverse=True)
    if not reachable:
        return {
            "registry": None,
            "source": "default",
            "candidates": [],
            "probes": probes,
        }
    ordered = [registry for registry, _ in reachable]
    source = "official" if ordered[0] == official else "mirror"
    return {
        "registry": ordered[0],
        "source": source,
        "candidates": ordered,
        "probes": probes,
    }


def install(
    profile,
    package=PACKAGE,
    dsh=None,
    registry=None,
    env=None,
    prober=None,
    runner=None,
):
    """Install the package through DSH, retrying other reachable registries on failure."""
    if not PROFILE.fullmatch(profile or ""):
        raise ValueError("请指定合法的 DSH profile 名称。")
    executable = dsh or shutil.which("dsh")
    if not executable:
        raise ValueError("找不到 dsh 命令，请先安装 DSH CLI 或使用 --dsh 指定路径。")
    base_env = dict(os.environ if env is None else env)
    if registry:
        selection = {
            "registry": registry,
            "source": "argument",
            "candidates": [registry],
            "probes": [],
        }
    else:
        selection = select_registry(env=base_env, prober=prober, package=package)
    attempts = list(dict.fromkeys(selection["candidates"]))
    if not attempts:
        attempts = [None]
    run = runner or subprocess.run
    failures = []
    for candidate in attempts:
        child_env = dict(base_env)
        if candidate:
            child_env["npm_config_registry"] = candidate
        command = [executable, "plugin", "--profile", profile, "add", package]
        result = run(command, check=False, env=child_env)
        code = getattr(result, "returncode", 0)
        if code == 0:
            return {
                "registry": candidate,
                "source": selection["source"],
                "attempts": attempts[: len(failures) + 1],
                "command": command,
            }
        failures.append((candidate, code))
    tried = "、".join(name or "默认配置" for name, _ in failures)
    raise ValueError(
        f"dsh plugin add 退出码为 {failures[-1][1]}，已尝试源：{tried}，未完成安装。"
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--profile", help="DSH profile 名称，默认读取 DSH_PROFILE。")
    parser.add_argument("--package", default=PACKAGE, help="要安装的 npm 包名。")
    parser.add_argument("--dsh", help="dsh 可执行文件路径，默认从 PATH 查找。")
    parser.add_argument("--registry", help="强制使用指定的 npm registry。")
    parser.add_argument("--dry-run", action="store_true", help="只探测并打印选择结果。")
    args = parser.parse_args()
    try:
        profile = args.profile or os.getenv("DSH_PROFILE")
        if args.dry_run:
            selection = select_registry(package=args.package)
            if args.registry:
                selection = {
                    "registry": args.registry,
                    "source": "argument",
                    "candidates": [args.registry],
                    "probes": [],
                }
            source = selection["registry"] or "现有 npm 配置"
            print(f"将使用 npm 源：{source}（{selection['source']}）")
            for item in selection.get("probes", []):
                probe = item["probe"]
                status = (
                    f"{probe['bytes_per_second']:.0f} B/s"
                    if isinstance(probe, dict)
                    else "不可达"
                )
                print(f"  {item['registry']}: {status}")
            return
        if not profile:
            raise ValueError("请用 --profile 指定 DSH profile。")
        result = install(
            profile,
            package=args.package,
            dsh=args.dsh,
            registry=args.registry,
        )
        source = result["registry"] or "现有 npm 配置"
        print(f"已通过 npm 源 {source} 安装 {args.package} 到 DSH profile {profile}。")
        print("重启 DSH 或重新加载配置后确认 mcp__sshlab_mcp__* 工具。")
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))


if __name__ == "__main__":
    main()
