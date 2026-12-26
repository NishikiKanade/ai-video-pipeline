"""Cross-process resource gate and render-frame stall watchdog."""
from __future__ import annotations

import fcntl
import os
import time
from pathlib import Path

from ..prod_config import CFG


class ResourceGate:
    """Cross-process file-lock gate limiting concurrent CPU/IO rendering jobs.

    A lock file per slot (``<lock_dir>/<resource>.0`` ... ``.N-1``) is acquired
    with ``LOCK_EX | LOCK_NB`` so mutually exclusive ownership is enforced by the
    kernel even across processes; release closes the fd, automatically freeing it.
    """

    def __init__(self, max_cpu_jobs: int = 2, lock_dir: str = "/tmp/wb_resource_locks"):
        self.max_cpu_jobs = max(1, int(max_cpu_jobs))
        self.lock_dir = Path(lock_dir)
        self.lock_dir.mkdir(parents=True, exist_ok=True)
        self._held: dict[str, list] = []

    def _slots(self, resource: str) -> int:
        return self.max_cpu_jobs if resource == "cpu" else max(1, self.max_cpu_jobs)

    def acquire(self, resource: str = "cpu", timeout: float = 5.0) -> bool:
        deadline = time.monotonic() + max(0.0, float(timeout))
        while True:
            for idx in range(self._slots(resource)):
                path = self.lock_dir / f"{resource}.{idx}.lock"
                try:
                    fd = os.open(str(path), os.O_CREAT | os.O_RDWR, 0o600)
                except OSError:
                    continue
                try:
                    fcntl.lockf(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    os.close(fd)
                    continue
                os.ftruncate(fd, 0)
                os.lseek(fd, 0, os.SEEK_SET)
                os.write(fd, f"{os.getpid()}\n".encode())
                self._held.append((resource, fd))
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(min(0.05, max(0.005, deadline - time.monotonic())))

    def release(self, resource: str = "cpu"):
        kept = []
        for res, fd in self._held:
            if resource is None or res == resource:
                try:
                    fcntl.lockf(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
            else:
                kept.append((res, fd))
        self._held = kept

    def __del__(self):
        try:
            self.release(None)
        except Exception:
            pass


class FrameWatchdog:
    """Detect stalled frame production and decide continue / kill_retry / done."""

    def __init__(self, frames_dir: str, stall_sec: int = CFG.watchdog_stall_sec):
        self.frames_dir = Path(frames_dir)
        self.stall_sec = max(1, int(stall_sec))
        self._last_count = 0
        self._last_change = time.time()
        self._last_action = "continue"

    def check(self, expected_frames: int) -> dict:
        frame_paths = list(self.frames_dir.glob("*.png")) if self.frames_dir.exists() else []
        frames = len(frame_paths)
        now = time.time()
        if frames != self._last_count:
            self._last_count = frames
            self._last_change = now
        idle_sec = round(max(0.0, now - self._last_change), 3)
        if frames >= expected_frames and expected_frames > 0:
            action = "done"
        elif frames > 0 and idle_sec >= self.stall_sec:
            action = "kill_retry"
        else:
            action = "continue"
        self._last_action = action
        return {"stalled": action == "kill_retry", "frames": frames,
                "idle_sec": idle_sec, "action": action}
