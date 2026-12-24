"""Spoken output through macOS ``say``. Cancellable; ``cancel_all`` is wired to the stop path."""
from __future__ import annotations

import shutil
import subprocess
import threading
from pathlib import Path

from .base import SpeakHandle, SpeechOutput


class _ProcHandle(SpeakHandle):
    def __init__(self, proc: subprocess.Popen) -> None:
        self._proc = proc

    def cancel(self) -> None:
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=1.0)
            except subprocess.TimeoutExpired:
                self._proc.kill()

    def wait(self, timeout: float | None = None) -> bool:
        try:
            self._proc.wait(timeout=timeout)
            return True
        except subprocess.TimeoutExpired:
            return False

    @property
    def done(self) -> bool:
        return self._proc.poll() is not None

    @property
    def returncode(self) -> int | None:
        return self._proc.poll()


class SayOutput(SpeechOutput):
    """``say`` runs in its own process, so cancelling it never waits on the planner.

    ``output_file`` writes audio to a file instead of the speakers (tests, headless VM runs).
    """

    def __init__(self, voice: str = "", rate: int | None = None, output_file: Path | None = None) -> None:
        if shutil.which("say") is None:
            raise RuntimeError("macOS 'say' not found")
        self.voice = voice
        self.rate = rate
        self.output_file = output_file
        self._lock = threading.Lock()
        self._active: list[_ProcHandle] = []

    def speak(self, text: str) -> SpeakHandle:
        argv = ["say"]
        if self.voice:
            argv += ["-v", self.voice]
        if self.rate:
            argv += ["-r", str(self.rate)]
        if self.output_file is not None:
            argv += ["-o", str(self.output_file), "--data-format=LEI16@16000"]
        argv += ["--", text]
        handle = _ProcHandle(subprocess.Popen(argv, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL))
        with self._lock:
            self._active = [h for h in self._active if not h.done] + [handle]
        return handle

    def cancel_all(self) -> None:
        with self._lock:
            active, self._active = self._active, []
        for h in active:
            h.cancel()
