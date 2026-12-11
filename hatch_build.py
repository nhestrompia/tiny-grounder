"""Hatch hook that builds and packages the native macOS helper executables."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

HELPER_NAMES = ("axdump", "ocrlines", "mouseclick")
MACOS_DEPLOYMENT_TARGET = "12.0"
CODESIGN_IDENTIFIER_PREFIX = "com.github.nhestrompia.tiny-grounder"


class CustomBuildHook(BuildHookInterface):
    """Build universal macOS helpers for wheel builds; every other target stays pure Python."""

    PLUGIN_NAME = "custom"

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if self.target_name != "wheel" or sys.platform != "darwin" or os.environ.get("TINY_GROUNDER_PURE_WHEEL") == "1":
            return

        package_dir = Path(self.root) / "grounder" / "extract" / "macos"
        subprocess.run(
            ["swift", "build", "-c", "release", "--arch", "arm64", "--arch", "x86_64"],
            cwd=package_dir,
            check=True,
        )

        release_dir = package_dir / ".build" / "release"
        force_include = build_data.setdefault("force_include", {})
        for name in HELPER_NAMES:
            binary = release_dir / name
            if not binary.is_file():
                raise RuntimeError(f"Swift build did not produce {binary}")
            architectures = subprocess.run(
                ["lipo", "-archs", str(binary)], capture_output=True, text=True, check=True,
            ).stdout.split()
            if not {"arm64", "x86_64"}.issubset(architectures):
                raise RuntimeError(f"{binary} is not a universal arm64/x86_64 binary")
            subprocess.run(
                [
                    "codesign", "--force", "--sign", "-", "--identifier",
                    f"{CODESIGN_IDENTIFIER_PREFIX}.{name}", str(binary),
                ],
                check=True,
            )
            force_include[str(binary)] = f"grounder/extract/macos/bin/{name}"

        macos_tag = MACOS_DEPLOYMENT_TARGET.replace(".", "_")
        build_data["tag"] = f"py3-none-macosx_{macos_tag}_universal2"
        build_data["pure_python"] = False
