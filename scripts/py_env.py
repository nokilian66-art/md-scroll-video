#!/usr/bin/env python3
"""Cross-Agent Python interpreter auto-discovery & transparent re-exec (stdlib only).

Solves the common issue where an Agent runtime (e.g. WorkBuddy, Antigravity run_workflow,
Claude Code, Codex) launches scripts with a minimal embedded Python missing project deps
like `playwright`, `PIL`, `numpy`, or `requests`, even though another Python on the machine
(project `.venv`, `/usr/bin/python3`, Homebrew Python, etc.) already has them installed.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Iterable


ROOT = Path(__file__).resolve().parents[2]

PACKAGE_PIP_NAMES = {
    "PIL": "pillow",
    "playwright": "playwright",
    "numpy": "numpy",
    "requests": "requests",
}


def has_modules_in_current_python(required_modules: Iterable[str]) -> bool:
    for mod in required_modules:
        if importlib.util.find_spec(mod) is None:
            return False
    return True


def _candidate_pythons(root: Path = ROOT) -> list[str]:
    env_py = (os.environ.get("XHS_PYTHON") or "").strip()
    candidates: list[str] = []
    if env_py:
        candidates.append(env_py)
    candidates.extend([
        str(root / ".venv" / "bin" / "python3"),
        str(root / ".venv" / "Scripts" / "python.exe"),
        str(root / "venv" / "bin" / "python3"),
        str(root / "venv" / "Scripts" / "python.exe"),
        sys.executable,
        "/opt/homebrew/bin/python3",
        "/usr/local/bin/python3",
        "/usr/bin/python3",
        "/Library/Frameworks/Python.framework/Versions/Current/bin/python3",
        shutil.which("python3") or "",
        shutil.which("python") or "",
    ])
    seen: set[str] = set()
    unique: list[str] = []
    for cand in candidates:
        if not cand:
            continue
        p = Path(cand)
        if not p.exists():
            continue
        try:
            real = str(p.resolve())
        except OSError:
            real = str(p)
        if real in seen:
            continue
        seen.add(real)
        unique.append(str(p))
    return unique


def find_python_for(required_modules: Iterable[str], root: Path = ROOT) -> str | None:
    """Return the first Python executable on this machine that can import all required_modules."""
    mods = tuple(required_modules)
    if not mods or has_modules_in_current_python(mods):
        return sys.executable

    probe_code = "; ".join(f"import {m}" for m in mods)
    for cand in _candidate_pythons(root):
        try:
            proc = subprocess.run(
                [cand, "-c", probe_code],
                capture_output=True,
                timeout=8,
            )
            if proc.returncode == 0:
                return cand
        except Exception:
            continue
    return None


def ensure_python_modules(required_modules: Iterable[str], script_label: str = "") -> None:
    """Ensure required_modules are importable; if missing, transparently re-exec with a working Python."""
    mods = tuple(required_modules)
    if not mods or has_modules_in_current_python(mods):
        return

    missing = [m for m in mods if importlib.util.find_spec(m) is None]
    if os.environ.get("_XHS_PY_REEXEC") != "1":
        good_py = find_python_for(mods)
        if good_py:
            try:
                same = Path(good_py).resolve() == Path(sys.executable).resolve()
            except OSError:
                same = good_py == sys.executable
            if not same:
                os.environ["_XHS_PY_REEXEC"] = "1"
                tag = f"[{script_label}] " if script_label else ""
                print(
                    f"{tag}当前解释器({sys.executable})缺少 {', '.join(missing)}，自动切换至 {good_py}",
                    file=sys.stderr,
                )
                if sys.platform == "win32":
                    raise SystemExit(subprocess.call([good_py, *sys.argv]))
                os.execv(good_py, [good_py, *sys.argv])

    pip_pkgs = " ".join(PACKAGE_PIP_NAMES.get(m, m) for m in missing)
    tag = script_label or Path(sys.argv[0]).name
    print(
        f"ERROR ({tag}): 缺少 Python 依赖 {', '.join(missing)}，且未在本机其他解释器中同时找到 {', '.join(mods)}。\n"
        f"当前解释器：{sys.executable}\n"
        f"可安装依赖：{sys.executable} -m pip install {pip_pkgs}\n"
        f"或通过环境变量指定已有依赖的解释器：XHS_PYTHON=/usr/bin/python3 ...",
        file=sys.stderr,
    )
    raise SystemExit(1)
