"""Standard libraries: their "version" is the runtime's version, and their source comes with the runtime.

* Python  (json, re, pathlib ...): the module's source in the running interpreter's stdlib folder
          (located by `researcher._find_installed_python`); docs: docs.python.org/<major.minor>/library/<module>.
* Java    (java.util, java.time, java.net.http ...): the JDK's own `lib/src.zip`. Only the requested package's
          files are unpacked, into a temporary folder that is deleted after the research. Importance comes from
          the Javadoc and from how often the rest of the JDK uses each class (a proxy for "most used").
* Node.js (fs, path, events, http, node:crypto ...): the `@types/node` typings for the installed Node major
          version, downloaded from the npm registry (integrity checked), unpacked into a temporary folder and
          deleted after the research. Its JSDoc carries Node's documentation, including the examples, which are
          used as usage evidence.
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import zipfile
from pathlib import Path
from typing import Iterator, Optional

from ..net import HttpClient
from ..util import versions_equal

NODE_BUILTINS = frozenset("""assert assert/strict async_hooks buffer child_process cluster console constants crypto
dgram diagnostics_channel dns dns/promises domain events fs fs/promises http http2 https inspector inspector/promises
module net os path path/posix path/win32 perf_hooks process punycode querystring readline readline/promises repl
stream stream/consumers stream/promises stream/web string_decoder sys test timers timers/promises tls trace_events
tty url util util/types v8 vm wasi worker_threads zlib sqlite sea""".split())
JAVA_PREFIXES = ("java.", "javax.", "jdk.")
# C++ standard library headers (C++23) and the C headers it carries as <cxxx>. Not researchable yet: the plan is
# to read them from the learner's own compiler (libstdc++ / libc++ / MSVC STL), like Python's and the JDK's.
CPP_STD_HEADERS = frozenset("""algorithm any array atomic barrier bit bitset charconv chrono codecvt compare complex
concepts condition_variable coroutine deque exception execution expected filesystem flat_map flat_set format
forward_list fstream functional future generator initializer_list iomanip ios iosfwd iostream istream iterator latch
limits list locale map mdspan memory memory_resource mutex new numbers numeric optional ostream print queue random
ranges ratio regex scoped_allocator semaphore set shared_mutex source_location span spanstream sstream stack
stacktrace stdexcept stdfloat stop_token streambuf string string_view strstream syncstream system_error thread tuple
type_traits typeindex typeinfo unordered_map unordered_set utility valarray variant vector version cassert cctype
cerrno cfenv cfloat cinttypes climits clocale cmath csetjmp csignal cstdarg cstddef cstdint cstdio cstdlib cstring
ctime cuchar cwchar cwctype""".split())
MAX_UNPACKED = 80_000_000


class StdlibError(ValueError):
    pass


def cpp_std_header(library: str) -> Optional[str]:
    """`fstream`, `<fstream>`, `std::vector` -> the standard header name; anything else -> None."""
    name = library.strip().strip("<>").removeprefix("std::").removesuffix(".h")
    return name if name in CPP_STD_HEADERS else None


def kind(library: str, language: Optional[str]) -> Optional[str]:
    """"java" / "node" when `library` names a Java or Node.js standard module, else None (Python is detected by
    locating the module in the interpreter's stdlib)."""
    name = library.strip()
    if language in (None, "java") and (name.startswith(JAVA_PREFIXES) or name in ("java", "javax")):
        return "java"
    if language in (None, "javascript") and (name.removeprefix("node:") in NODE_BUILTINS):
        return "node"
    return None


# ---------------------------------------------------------------------------------------------- Java
def java_home() -> Optional[Path]:
    env = os.environ.get("JAVA_HOME")
    if env and (Path(env) / "lib" / "src.zip").is_file():
        return Path(env)
    for tool in (os.environ.get("SANDBOX_JAVAC"), os.environ.get("SANDBOX_JAVA"), shutil.which("javac"),
                 shutil.which("java")):
        if tool:
            home = Path(tool).resolve().parent.parent
            if (home / "lib" / "src.zip").is_file() or (home / "release").is_file():
                return home
    return None


def java_version(home: Path) -> str:
    """JAVA_VERSION from the JDK's `release` file (no process started)."""
    try:
        text = (home / "release").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r'JAVA_VERSION="([^"]+)"', text)
    return m.group(1) if m else ""


def java_major(version: str) -> str:
    parts = version.split(".")
    return parts[1] if parts[0] == "1" and len(parts) > 1 else parts[0]


def unpack_java_package(src_zip: Path, package: str, dest: Path) -> tuple[int, str]:
    """Unpack the .java files of exactly `package` (not its subpackages) into dest/<package path>.
    Returns (files, JDK module name)."""
    pkg_path = package.replace(".", "/") + "/"
    count, module, total = 0, "", 0
    with zipfile.ZipFile(src_zip) as z:
        for info in z.infolist():
            name = info.filename
            mod, _, rest = name.partition("/")
            if not rest.startswith(pkg_path) or "/" in rest[len(pkg_path):] or not rest.endswith(".java"):
                continue
            total += info.file_size
            if total > MAX_UNPACKED:
                raise StdlibError(f"{package} is too large to unpack")
            target = dest / rest
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(z.read(info))
            count += 1
            module = module or mod
    return count, module


def java_usage_corpus(src_zip: Path, package: str, max_files: int = 1200) -> Iterator[tuple[str, str]]:
    """(path, text) of JDK sources outside `package`, evenly sampled: how much the platform itself uses each API."""
    pkg_path = package.replace(".", "/") + "/"
    with zipfile.ZipFile(src_zip) as z:
        names = [i.filename for i in z.infolist() if i.filename.endswith(".java") and
                 not i.filename.partition("/")[2].startswith(pkg_path) and i.file_size < 300_000]
        names = [n for n in names if n.startswith(("java.base/", "java.net.http/", "java.sql/", "java.logging/",
                                                   "java.xml/", "java.desktop/java/"))] or names
        step = max(1, len(names) // max_files)
        for n in names[::step][:max_files]:
            yield n, z.read(n).decode("utf-8", "replace")


# ---------------------------------------------------------------------------------------------- Node.js
def node_version() -> str:
    node = os.environ.get("SANDBOX_NODE") or shutil.which("node")
    if not node:
        return ""
    try:
        out = subprocess.run([node, "--version"], capture_output=True, text=True, timeout=20,
                             creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout.strip()
    except (OSError, subprocess.TimeoutExpired):
        return ""
    return out.lstrip("v")


def _version_key(v: str) -> tuple:
    return tuple(int(x) if x.isdigit() else 0 for x in re.split(r"[.\-]", v)[:3])


def latest_node_typings(client: HttpClient, major: str) -> dict:
    """{"version", "tarball", "integrity"} of the newest @types/node release for Node `major` (one small request)."""
    raw = client.get("https://registry.npmjs.org/@types%2fnode", "application/vnd.npm.install-v1+json")
    meta = json.loads(raw.decode("utf-8"))
    versions = [v for v in meta.get("versions", {}) if v.split(".")[0] == str(major) and "-" not in v]
    if not versions:
        raise StdlibError(f"No @types/node release for Node {major}.")
    best = max(versions, key=_version_key)
    dist = meta["versions"][best].get("dist", {})
    return {"version": best, "tarball": dist.get("tarball", ""), "integrity": dist.get("integrity", "")}


def download_node_typings(client: HttpClient, release: dict, dest: Path) -> None:
    """Unpack that release into dest (the package's files land in dest/node), after checking its sha512."""
    tarball, integrity = release.get("tarball", ""), release.get("integrity", "")
    if not tarball.startswith("https://registry.npmjs.org/"):
        raise StdlibError(f"Unexpected tarball location {tarball!r}")
    if not integrity.startswith("sha512-"):
        raise StdlibError("The registry gave no sha512 integrity for @types/node; refusing to unpack it.")
    data = client.get(tarball, "application/octet-stream")
    if base64.b64encode(hashlib.sha512(data).digest()).decode() != integrity[7:]:
        raise StdlibError("@types/node tarball failed its integrity check")
    _safe_untar(data, dest)


def fetch_node_typings(client: HttpClient, major: str, dest: Path) -> str:
    """Download @types/node for Node `major` into dest. Returns the @types/node version."""
    release = latest_node_typings(client, major)
    download_node_typings(client, release, dest)
    return release["version"]


def _safe_untar(data: bytes, dest: Path) -> None:
    """Regular files only, no absolute paths, no `..`, size-capped."""
    dest = dest.resolve()
    total = 0
    with tarfile.open(fileobj=io.BytesIO(data), mode="r:gz") as tar:
        for m in tar.getmembers():
            if not m.isfile():
                continue
            parts = Path(m.name).parts
            if m.name.startswith(("/", "\\")) or ".." in parts:
                continue
            total += m.size
            if total > MAX_UNPACKED:
                raise StdlibError("archive too large")
            target = (dest / Path(*parts)).resolve()
            if dest not in target.parents:
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            f = tar.extractfile(m)
            if f is not None:
                target.write_bytes(f.read())


def node_module_names(library: str) -> set[str]:
    """fs -> {fs, fs/promises}: the module and its sub-modules learners import alongside it."""
    base = library.strip().removeprefix("node:")
    return {base} | {m for m in NODE_BUILTINS if m.startswith(base + "/")}


def python_doc_url(module: str, interpreter_version: str) -> str:
    mm = ".".join(interpreter_version.split(".")[:2])
    return f"https://docs.python.org/{mm}/library/{module.split('.')[0]}.html"


def check_runtime_version(kind_: str, runtime: str, wanted: Optional[str]) -> None:
    """A standard library's version is its runtime's: 21 matches Java 21.0.5; 22 matches Node 22.11.0."""
    if not wanted or not runtime:
        return
    if versions_equal(runtime, wanted) or runtime.startswith(wanted.rstrip(".") + "."):
        return
    if kind_ == "java" and java_major(runtime) == wanted.split(".")[0]:
        return
    raise StdlibError(f"The {kind_} standard library here comes from {kind_} {runtime}, but {wanted} was requested; "
                      f"install that version (or request {runtime.split('.')[0]}).")


class TempDir:
    """A folder deleted on exit (also after errors)."""
    def __init__(self, base: Optional[str] = None, prefix: str = "libresearch_std_"):
        self.base, self.prefix = base, prefix
        self.path: Optional[Path] = None

    def __enter__(self) -> Path:
        if self.base:
            Path(self.base).mkdir(parents=True, exist_ok=True)
        self.path = Path(tempfile.mkdtemp(prefix=self.prefix, dir=self.base)).resolve()
        return self.path

    def __exit__(self, *exc) -> bool:
        if self.path is not None:
            shutil.rmtree(self.path, ignore_errors=True)
        return False
