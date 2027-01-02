"""Build the engine sidecar for the desktop app, laid out for Tauri (docs/voice-engine-protocol.md, "Sidecar layout").

    cd planner && uv run --extra speech --extra engine python packaging/build_engine.py [--out dist/tauri] [--skip-llama]

Produces, for this machine's target triple (aarch64-apple-darwin, x86_64-pc-windows-msvc, ...):

    <out>/binaries/llama-server-<triple>[.exe]     llama.cpp b13368 (commit 7b923e60a), static, built from source
    <out>/binaries/tinyasr-helper-<triple>[.exe]   planner/speech/tinyasr_helper (pinned crate, sha256-checked)
    <out>/resources/engine/                          PyInstaller onedir: grounder-engine[.exe] + _internal/
    <out>/manifest.json                              versions and sha256 of every file above
    <out>/tauri.engine.json                          the externalBin / resources entries for tauri.conf.json

No model weights are bundled: the engine downloads them on first run (engine/setup.py). Nothing is signed or
published here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import shutil
import subprocess
import sys
from pathlib import Path

PLANNER = Path(__file__).resolve().parents[1]
LLAMA_REPO = "https://github.com/ggml-org/llama.cpp"
LLAMA_TAG = "b13368"
LLAMA_COMMIT = "7b923e60af99239b876f33c192b736623ab573cf"
PYINSTALLER = "pyinstaller==6.16.0"
WIN = sys.platform == "win32"


def triple() -> str:
    sys.path.insert(0, str(PLANNER / "src"))
    from grounder_planner.engine.paths import target_triple

    return target_triple()


def run(argv: list[str], cwd: Path | None = None, env: dict | None = None) -> None:
    print("+", " ".join(str(a) for a in argv), flush=True)
    subprocess.run([str(a) for a in argv], cwd=cwd, check=True, env=env)


def exe(name: str) -> str:
    return name + (".exe" if WIN else "")


def sha(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for block in iter(lambda: fh.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def cmake() -> list[str]:
    found = shutil.which("cmake")
    return [found] if found else ["uvx", "--from", "cmake==3.31.6", "cmake"]


def build_llama(work: Path) -> Path:
    src = work / "llama.cpp"
    if not (src / ".git").is_dir():
        src.mkdir(parents=True, exist_ok=True)
        run(["git", "init", "-q"], src)
        run(["git", "remote", "add", "origin", LLAMA_REPO], src)
    run(["git", "fetch", "-q", "--depth", "1", "origin", LLAMA_COMMIT], src)
    run(["git", "checkout", "-q", "FETCH_HEAD"], src)
    head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=src, capture_output=True, text=True, check=True).stdout.strip()
    if head != LLAMA_COMMIT:
        raise SystemExit(f"llama.cpp is at {head}, want {LLAMA_COMMIT}")
    build = src / "build"
    # no OpenSSL and no curl: the server only listens on loopback and never fetches models (the engine does, with
    # pinned sha256s), and a Homebrew OpenSSL would not exist on a user's machine
    flags = ["-DBUILD_SHARED_LIBS=OFF", "-DLLAMA_CURL=OFF", "-DLLAMA_OPENSSL=OFF", "-DLLAMA_BUILD_TESTS=OFF",
             "-DLLAMA_BUILD_EXAMPLES=OFF", f"-DLLAMA_BUILD_NUMBER={LLAMA_TAG[1:]}",
             "-DLLAMA_BUILD_SERVER=ON", "-DCMAKE_BUILD_TYPE=Release", "-DGGML_NATIVE=OFF"]
    if sys.platform == "darwin":
        flags += ["-DGGML_METAL=ON", "-DGGML_METAL_EMBED_LIBRARY=ON", "-DCMAKE_OSX_DEPLOYMENT_TARGET=13.3"]
    elif WIN:
        flags += ["-DGGML_AVX2=ON", "-DGGML_FMA=ON", "-DGGML_F16C=ON"]  # a portable x64 baseline (CPU)
    run([*cmake(), "-S", src, "-B", build, *flags])
    run([*cmake(), "--build", build, "--config", "Release", "--target", "llama-server", "-j", str(os.cpu_count() or 4)])
    for cand in (build / "bin" / exe("llama-server"), build / "bin" / "Release" / exe("llama-server")):
        if cand.is_file():
            return cand
    raise SystemExit("llama-server was not built")


def bash() -> str:
    """Git Bash on Windows (``bash`` on PATH there is usually WSL's System32 launcher), else bash."""
    if WIN:
        git = shutil.which("git")
        for cand in ([Path(git).resolve().parents[1] / "bin" / "bash.exe"] if git else []) + \
                [Path(r"C:\Program Files\Git\bin\bash.exe")]:
            if cand.is_file():
                return str(cand)
        raise SystemExit("Git Bash not found (fetch.sh needs it)")
    return "bash"


def build_tinyasr() -> Path:
    helper = PLANNER / "speech" / "tinyasr_helper"
    env = {**os.environ, "SKIP_WEIGHTS": "1"}
    if WIN:  # Git Bash would rewrite fetch.sh's "/src/"-style sparse patterns into Windows paths
        env.update({"MSYS_NO_PATHCONV": "1", "MSYS2_ARG_CONV_EXCL": "*"})
    run([bash(), str(helper / "fetch.sh")], helper, env)
    out = helper / "target" / "release" / exe("tinyasr-helper")
    if not out.is_file():
        raise SystemExit(f"{out} was not built")
    return out


def build_engine(work: Path, dest: Path) -> Path:
    from_dir = work / "pyinstaller"
    datas = [f"{PLANNER / 'configs'}{os.pathsep}configs"]
    # the planner's own locked environment (speech + engine extras) plus PyInstaller for this one command
    args = ["uv", "run", "--project", str(PLANNER), "--extra", "speech", "--extra", "engine", "--with", PYINSTALLER,
            "pyinstaller",
            "--noconfirm", "--clean", "--onedir", "--name", "grounder-engine", "--console",
            "--distpath", str(from_dir / "dist"), "--workpath", str(from_dir / "build"), "--specpath", str(from_dir),
            "--collect-submodules", "grounder_planner", "--collect-data", "grounder_planner",
            "--collect-binaries", "onnxruntime", "--collect-data", "sounddevice", "--collect-binaries", "sounddevice",
            "--hidden-import", "_sounddevice_data",
            "--exclude-module", "onnx_asr", "--exclude-module", "livekit", "--exclude-module", "tkinter",
            "--exclude-module", "matplotlib", "--exclude-module", "PIL", "--exclude-module", "tokenizers",
            "--exclude-module", "pytest"]
    for d in datas:
        args += ["--add-data", d]
    run([*args, str(PLANNER / "packaging" / "engine_main.py")])
    built = from_dir / "dist" / "grounder-engine"
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(built, dest, symlinks=True)
    return dest


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--out", default=str(PLANNER / "dist" / "tauri"))
    p.add_argument("--work", default=str(PLANNER / "dist" / "work"))
    p.add_argument("--skip-llama", action="store_true", help="use a llama-server already on PATH (development)")
    args = p.parse_args(argv)
    out, work = Path(args.out), Path(args.work)
    tri = triple()
    (out / "binaries").mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    files: dict[str, dict] = {}

    helper = build_tinyasr()
    dst = out / "binaries" / exe(f"tinyasr-helper-{tri}")
    shutil.copy2(helper, dst)
    files[str(dst.relative_to(out))] = {"sha256": sha(dst)}

    if args.skip_llama:
        llama = Path(shutil.which("llama-server") or "")
        if not llama.is_file():
            raise SystemExit("--skip-llama: no llama-server on PATH")
    else:
        llama = build_llama(work)
    dst = out / "binaries" / exe(f"llama-server-{tri}")
    shutil.copy2(llama, dst)
    if sys.platform == "darwin" and not args.skip_llama:
        libs = subprocess.run(["otool", "-L", str(dst)], capture_output=True, text=True, check=True).stdout.split("\n")[1:]
        foreign = [l.split()[0] for l in libs if l.strip() and not l.strip().startswith(("/System/", "/usr/lib/"))]
        if foreign:
            raise SystemExit(f"llama-server links non-system libraries: {foreign}")
    files[str(dst.relative_to(out))] = {"sha256": sha(dst), "llama_cpp": f"{LLAMA_TAG} {LLAMA_COMMIT}",
                                        "static": not args.skip_llama}

    engine = build_engine(work, out / "resources" / "engine")
    main_exe = engine / exe("grounder-engine")
    files[str(main_exe.relative_to(out))] = {"sha256": sha(main_exe)}

    sys.path.insert(0, str(PLANNER / "src"))
    from grounder_planner.engine import ENGINE_VERSION, PROTOCOL

    manifest = {"engine_version": ENGINE_VERSION, "protocol": PROTOCOL, "target": tri, "python": platform.python_version(),
                "files": files}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    tauri = {"bundle": {"externalBin": ["binaries/llama-server", "binaries/tinyasr-helper"],
                        "resources": {"resources/engine/": "engine/"}}}
    (out / "tauri.engine.json").write_text(json.dumps(tauri, indent=2) + "\n")
    print(json.dumps(manifest, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
