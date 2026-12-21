"""Signal a process by pidfd so a recycled pid is never hit."""

import os
import signal
from collections.abc import Callable


def pidfd_signal(pid: int, signum: int, verify: Callable[[], bool]) -> None:
    """Open a pidfd, confirm the pid is still ours, then signal through the fd."""
    try:
        fd = os.pidfd_open(pid)
    except OSError:
        return
    try:
        if verify():
            signal.pidfd_send_signal(fd, signum)
    except OSError:
        pass
    finally:
        os.close(fd)
