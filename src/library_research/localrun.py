"""Run the examples of supplied documents on this machine, when LibLearn's sandbox is not available
(library_research used on its own).

    from library_research.localrun import LocalRunner
    result = LibraryResearcher().run(request, runner_factory=LocalRunner().factory)

What it prepares, once per package version (kept under `folder` and reused):
    Python      a venv with `pip install <package>==<version>`; the standard library runs on this interpreter
    JavaScript  a folder with `npm install <package>@<version> --ignore-scripts`; Node built-ins need only node
    Java        JDK standard library only (javac + java); Java libraries need LibLearn's sandbox (Maven)
    C++         not supported here (the library must be built from source): LibLearn's sandbox does that

Every example runs in a fresh temporary folder, with a time limit, a capped output and a minimal environment
(no proxy or token variables are passed on). This is NOT isolation: the code runs as you, on your machine.
Run only documents you trust, or use LibLearn's sandbox.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import uuid
from pathlib import Path
from typing import Optional

from .docfiles.verify import RunOutcome, Runner
from .models import SandboxSpec, SourceSet

MAX_OUTPUT = 20_000
INSTALL_TIMEOUT = 900
_SAFE = re.compile(r"[^A-Za-z0-9_.@-]")
_ESM = re.compile(r"(?m)^\s*(import\s[^(]|export\s)|^\s*await\s")


class LocalRunError(RuntimeError):
    """The environment for the examples could not be prepared on this machine."""


def default_folder() -> Path:
    from .cache import default_cache_dir
    return default_cache_dir().parent / "library_research_envs"


def _env(tmp: str) -> dict[str, str]:
    """A small environment: what interpreters need to start, nothing that carries credentials."""
    keep = ("PATH", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "PATHEXT", "LANG", "LC_ALL", "HOME",
            "USERPROFILE", "APPDATA", "LOCALAPPDATA", "JAVA_HOME")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env.update(TMP=tmp, TEMP=tmp, TMPDIR=tmp, PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1",
               NODE_NO_WARNINGS="1")
    return env


def _call(cmd: list[str], cwd: Path, timeout: int, what: str) -> None:
    try:
        done = subprocess.run(cmd, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, stdin=subprocess.DEVNULL,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        raise LocalRunError(f"{what}: took longer than {timeout} s")
    except OSError as exc:
        raise LocalRunError(f"{what}: {exc}")
    if done.returncode != 0:
        tail = "\n".join((done.stderr or done.stdout).strip().splitlines()[-8:])
        raise LocalRunError(f"{what} failed:\n{tail}")


class LocalRunner:
    def __init__(self, folder: Optional[Path] = None, timeout: int = 20, python: str = ""):
        """folder: where package environments are kept (reused); timeout: seconds per example;
        python: interpreter for package venvs (default: the one running this code)."""
        self.folder = Path(folder or default_folder())
        self.timeout = timeout
        self.python = python or sys.executable
        self._locks: dict[str, threading.Lock] = {}
        self._guard = threading.Lock()

    # ---- the RunnerFactory the researcher calls once it knows the exact package -----------------
    def factory(self, spec: SandboxSpec, src: SourceSet) -> Runner:
        lang = spec.language
        if lang == "python":
            return self._python(spec)
        if lang == "javascript":
            return self._javascript(spec)
        if lang == "java":
            if not spec.is_stdlib:
                raise LocalRunError("Java libraries need their jars from Maven: run the examples in LibLearn's "
                                    "sandbox. The documents were still checked statically.")
            return self._java()
        raise LocalRunError(f"{lang} examples need LibLearn's sandbox (the library is built from source there). "
                            "The documents were still checked statically.")

    # ---- Python ------------------------------------------------------------------------------------------
    def _python(self, spec: SandboxSpec) -> Runner:
        if spec.is_stdlib:
            python = sys.executable                   # the interpreter whose standard library was researched
        else:
            if not spec.package:
                raise LocalRunError("The package name is unknown, so it cannot be installed.")
            pin = f"{spec.package}=={spec.version}" if spec.version else spec.package
            folder = self._folder(f"py{sys.version_info[0]}{sys.version_info[1]}-{pin}")
            python = self._venv_python(folder)
            with self._lock(folder.name):
                if not (folder / "ready.json").is_file():
                    if not Path(python).is_file():
                        _call([self.python, "-m", "venv", str(folder)], self.folder, 300, "creating a venv")
                    _call([python, "-m", "pip", "install", "--disable-pip-version-check", "-q", pin], folder,
                          INSTALL_TIMEOUT, f"pip install {pin}")
                    (folder / "ready.json").write_text(json.dumps({"install": pin}), encoding="utf-8")

        def run(language: str, program: str) -> RunOutcome:
            if language != "python":
                return RunOutcome(False, skipped=f"prepared for python, not {language}")
            return self._run([python, "-I", "-X", "utf8", "main.py"], {"main.py": program})
        return run

    @staticmethod
    def _venv_python(folder: Path) -> str:
        return str(folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))

    # ---- JavaScript ------------------------------------------------------------------------------------------
    def _javascript(self, spec: SandboxSpec) -> Runner:
        node = shutil.which("node")
        if not node:
            raise LocalRunError("Node.js is not installed (node not found on PATH).")
        if spec.is_stdlib:
            folder = self._folder("node-only")
        else:
            npm = shutil.which("npm")
            if not npm:
                raise LocalRunError("npm is not installed (npm not found on PATH).")
            pin = f"{spec.package}@{spec.version}" if spec.version else spec.package
            folder = self._folder(f"js-{pin}")
            with self._lock(folder.name):
                if not (folder / "ready.json").is_file():
                    (folder / "package.json").write_text('{"name": "library-research-examples", "private": true}\n',
                                                         encoding="utf-8")
                    _call([npm, "install", "--no-audit", "--no-fund", "--ignore-scripts", "--omit=dev",
                           "--loglevel=error", pin], folder, INSTALL_TIMEOUT, f"npm install {pin}")
                    (folder / "ready.json").write_text(json.dumps({"install": pin}), encoding="utf-8")
        if not (folder / "package.json").is_file():
            (folder / "package.json").write_text('{"name": "library-research-examples", "private": true}\n',
                                                 encoding="utf-8")

        def run(language: str, program: str) -> RunOutcome:
            if language != "javascript":
                return RunOutcome(False, skipped=f"prepared for javascript, not {language}")
            name = "main.mjs" if _ESM.search(program) else "main.cjs"
            return self._run([node, name], {name: program}, base=folder / "runs")   # node_modules found upward
        return run

    # ---- Java (standard library only) ---------------------------------------------------------------------
    def _java(self) -> Runner:
        javac, java = shutil.which("javac"), shutil.which("java")
        if not (javac and java):
            raise LocalRunError("A JDK is needed to run Java examples (javac/java not found on PATH).")

        def run(language: str, program: str) -> RunOutcome:
            if language != "java":
                return RunOutcome(False, skipped=f"prepared for java, not {language}")
            return self._run([javac, "-encoding", "UTF-8", "-nowarn", "-d", "out", "Main.java"], {"Main.java": program},
                             then=[java, "-Xmx512m", "-Dfile.encoding=UTF-8", "-cp", "out", "Main"])
        return run

    # ---- running ----------------------------------------------------------------------------------------------
    def _run(self, cmd: list[str], files: dict[str, str], base: Optional[Path] = None,
             then: Optional[list[str]] = None) -> RunOutcome:
        if base is not None:
            base.mkdir(parents=True, exist_ok=True)
            tmp = base / uuid.uuid4().hex[:12]
            tmp.mkdir()
        else:
            tmp = Path(tempfile.mkdtemp(prefix="library_research_run_"))
        try:
            for name, text in files.items():
                (tmp / name).write_text(text, encoding="utf-8")
            for step in [cmd] + ([then] if then else []):
                limit = self.timeout * 4 if then and step is cmd else self.timeout    # compiling takes longer
                try:
                    done = subprocess.run(step, cwd=str(tmp), env=_env(str(tmp)), capture_output=True, text=True,
                                          encoding="utf-8", errors="replace", timeout=limit, stdin=subprocess.DEVNULL,
                                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except subprocess.TimeoutExpired:
                    return RunOutcome(False, skipped="timed out (a server, a prompt for input or a long job)")
                except OSError as exc:
                    return RunOutcome(False, skipped=f"could not start {Path(step[0]).name}: {exc}")
                out, err = done.stdout[:MAX_OUTPUT], done.stderr[:MAX_OUTPUT].replace(str(tmp), ".")
                if done.returncode != 0:
                    return RunOutcome(False, out, err)
            return RunOutcome(True, out, err)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _folder(self, key: str) -> Path:
        folder = self.folder / _SAFE.sub("_", key).lower()
        folder.mkdir(parents=True, exist_ok=True)
        return folder

    def _lock(self, key: str) -> threading.Lock:
        with self._guard:
            return self._locks.setdefault(key, threading.Lock())
