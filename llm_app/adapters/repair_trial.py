"""在只读项目副本和隔离网络中运行固定的回归与重放检查。"""

import ast
import asyncio
import json
import os
import shutil
import subprocess
from pathlib import Path

from .source_history import digest


def snapshot(project, dest):
    project = Path(project).resolve()
    revisions = {}
    for root in ("llm_app", "tests"):
        for src in (project / root).rglob("*.py"):
            if src != src.resolve() or not src.is_file() or src.stat().st_size > 512_000:
                continue
            out = dest / src.relative_to(project)
            out.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(src, out)
            revisions[src.relative_to(project).as_posix()] = digest(out.read_bytes())
    for name in ("config.py", "assistant.py", "chat.py", "qq_bot.py"):
        src = project / name
        if src.is_file() and src == src.resolve():
            shutil.copyfile(src, dest / name)
            revisions[name] = digest((dest / name).read_bytes())
    shutil.copyfile(Path(__file__).parents[1] / "repair_probe.py", dest / "_cgent_probe.py")
    return revisions


def same_inputs(project, revisions):
    for name, revision in revisions.items():
        path = project / name
        if path != path.resolve() or not path.is_file() or digest(path.read_bytes()) != revision:
            return False
    return True


def checkout_revision(project):
    if not (project / ".git").exists():
        return None
    try:
        p = subprocess.run(
            ["git", "--no-optional-locks", "-C", str(project), "rev-parse", "--verify", "HEAD"],
            capture_output=True,
            check=False,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        return p.stdout.decode("ascii").strip() if p.returncode == 0 else None
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        return None


def related_tests(copy, relative):
    module = relative[:-3].replace("/", ".")
    parent, _, leaf = module.rpartition(".")
    result = []
    for file in sorted((copy / "tests").glob("test_*.py")):
        tree = ast.parse(file.read_text(encoding="utf-8-sig"))
        for n in ast.walk(tree):
            if (
                isinstance(n, ast.ImportFrom)
                and (n.module == module or n.module == parent and any(a.name == leaf for a in n.names))
            ) or (isinstance(n, ast.Import) and any(a.name == module for a in n.names)):
                result.append(file.stem)
                break
    return result


def replay_inputs(args):
    if args is None:
        return []
    cases = [args]
    for key, value in args.items():
        variants = []
        if type(value) in (int, float):
            variants = [1, 2, 0, -1]
        elif isinstance(value, list):
            variants = [[1], [2, 4], []]
        elif isinstance(value, str):
            variants = ["", "sample", "12"]
        for sample in variants:
            case = {**args, key: sample}
            if case not in cases:
                cases.append(case)
        if len(cases) >= 8:
            break
    return cases[:9]


async def process(argv, payload=b"", timeout=40):
    proc = await asyncio.create_subprocess_exec(
        *argv,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    try:
        stdout, stderr = await asyncio.wait_for(proc.communicate(payload), timeout)
    finally:
        if proc.returncode is None:
            try:
                proc.kill()
            except ProcessLookupError:
                pass
            await proc.wait()
    if proc.returncode:
        last = stderr.decode("utf-8", "replace").replace("\x00", "").strip().splitlines()
        raise RuntimeError("隔离验证器未能运行 · " + (last[-1][:180] if last else str(proc.returncode)))
    return stdout


async def verify(copy, spec):
    prefix = []
    path = str(copy.resolve())
    if os.name == "nt":
        wsl = Path(os.environ.get("SystemRoot", "C:/Windows")) / "System32" / "wsl.exe"
        prefix = [str(wsl), "-d", "Ubuntu", "--exec"]
        path = (await process([*prefix, "/usr/bin/wslpath", "-a", "-u", path])).decode("utf-8").strip()
    # 不向沙箱挂载用户目录、项目原件、Windows 盘或真实配置。测试只能写临时文件。
    argv = [
        *prefix,
        "/usr/bin/timeout",
        "-k",
        "1",
        "32",
        "/usr/bin/bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--cap-drop",
        "ALL",
        "--ro-bind",
        "/usr",
        "/usr",
        "--symlink",
        "usr/lib",
        "/lib",
        "--symlink",
        "usr/lib64",
        "/lib64",
        "--symlink",
        "usr/bin",
        "/bin",
        "--proc",
        "/proc",
        "--dev",
        "/dev",
        "--tmpfs",
        "/tmp",
        "--ro-bind",
        path,
        "/case",
        "--chdir",
        "/case",
        "--clearenv",
        "--setenv",
        "HOME",
        "/tmp",
        "--setenv",
        "LANG",
        "C.UTF-8",
        "--setenv",
        "PATH",
        "/usr/bin",
        "--",
        "/usr/bin/prlimit",
        "--as=805306368",
        "--cpu=25",
        "--fsize=8388608",
        "--nproc=64",
        "--",
        "/usr/bin/python3",
        "-I",
        "-B",
        "/case/_cgent_probe.py",
    ]
    data = json.loads((await process(argv, json.dumps(spec).encode())).decode())
    if not isinstance(data, dict) or "unavailable" in data:
        raise ValueError("验证器无法加载出错模块或重放数据 · " + str(data.get("unavailable", "")))
    return data


def reproduced(base, error):
    probes = base["probes"]
    return (
        bool(probes and probes[0].get("error") == error)
        or (error == "ServiceError" and any(f["covered"] for f in base["failures"]))
        or any(f["target"] and f["error"] == error for f in base["failures"])
    )


def passed(base, new, error):
    if not reproduced(base, error):
        return False, "原副本未复现相同故障。"
    if new["failures"] or new["skipped"] != base["skipped"] or new["tests"] != base["tests"]:
        return False, "候选源码未通过原有测试。"
    if len(new["probes"]) != len(base["probes"]) or (new["probes"] and not new["probes"][0]["ok"]):
        return False, "候选源码未通过原故障输入。"
    if new["probes"] and new["probes"][0].get("matches_expected") is False:
        return False, "候选源码虽能返回，但结果不符合原输入的期望值。"
    controls = [(a, b) for a, b in zip(base["probes"], new["probes"]) if a["ok"]]
    if any(a != b for a, b in controls):
        return False, "候选源码改变了原本正常输入的结果。"
    if not (new["covered"] and new["tests"] > new["skipped"]) and len(controls) < 2:
        return False, "缺少覆盖目标函数的回归测试或两个可比较的正常输入。"
    return True, "已复现原故障，候选通过原输入和回归核验。"
