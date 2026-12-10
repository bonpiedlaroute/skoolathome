"""Wait for the network before the first call, without calling anyone.

After the night, the laptop wakes up and the collection timer fires at once (Persistent=true: the
7:15 run was missed while asleep), a few seconds before the Wi-Fi is back. Resolving a name asks
nothing of École Directe: waiting this way is not a retry of the login, which stays one attempt.
"""

from __future__ import annotations

import socket
import time
from collections.abc import Callable

WAIT_SECONDS = 180
EVERY_SECONDS = 5


def wait_for(host: str, timeout: float = WAIT_SECONDS, every: float = EVERY_SECONDS,
             resolve: Callable = socket.getaddrinfo, sleep: Callable[[float], None] = time.sleep,
             clock: Callable[[], float] = time.monotonic) -> bool:
    """True as soon as `host` resolves; False after `timeout` seconds without network."""
    deadline = clock() + timeout
    while True:
        try:
            resolve(host, 443)
            return True
        except OSError:
            if clock() >= deadline:
                return False
            sleep(every)
