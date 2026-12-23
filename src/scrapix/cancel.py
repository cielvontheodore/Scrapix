from __future__ import annotations

import subprocess
import time
from typing import Callable


class JobCancelled(Exception):
    """Raised by cooperative workers when a job is cancelled by the user."""


def check_cancel(cancel: Callable[[], bool] | None) -> None:
    if cancel is not None and cancel():
        raise JobCancelled()


def run_process(
    cmd: list[str],
    *,
    cancel: Callable[[], bool] | None = None,
    timeout: float | None = None,
) -> subprocess.CompletedProcess:
    """Run a subprocess while polling a cooperative cancellation flag."""
    check_cancel(cancel)
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
    except OSError:
        raise
    start = time.monotonic()
    try:
        while True:
            try:
                out, err = proc.communicate(timeout=0.15)
                return subprocess.CompletedProcess(cmd, proc.returncode, out, err)
            except subprocess.TimeoutExpired:
                if cancel is not None and cancel():
                    raise JobCancelled()
                if timeout is not None and time.monotonic() - start > timeout:
                    proc.kill()
                    try:
                        proc.communicate(timeout=2)
                    except Exception:
                        pass
                    raise subprocess.TimeoutExpired(cmd, timeout)
    except JobCancelled:
        try:
            proc.kill()
        except Exception:
            pass
        try:
            proc.communicate(timeout=2)
        except Exception:
            pass
        raise
