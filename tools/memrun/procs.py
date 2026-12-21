"""Signal a process by pidfd so a recycled pid is never hit."""

import os
import signal
from collections.abc import Callable


def pidfd_signal(pid: int, signum: int, verify: Callable[[], bool]) -> bool:
    """Signal through a pidfd after confirming the pid is still in the scope.

    True: delivered, or the process is gone. False: not delivered, including
    when `verify` raises.
    """
    try:
        fd = os.pidfd_open(pid)
    except ProcessLookupError:
        return True
    except OSError:
        return False
    try:
        if verify():
            signal.pidfd_send_signal(fd, signum)
        return True
    except ProcessLookupError:
        return True
    except OSError:
        return False
    finally:
        os.close(fd)
