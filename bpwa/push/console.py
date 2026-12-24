"""Print pushes instead of sending them.

The default, so a fresh project runs with no VAPID keys and no account
anywhere. Mirrors django.core.mail's console backend: the same code path
runs, the payload is built and rendered, and only the network call is
replaced.

It still reads VAPID_PUBLIC_KEY, because subscribing in the browser needs one
even when nothing is delivered -- without it the permission flow cannot be
exercised locally at all.
"""

import json
import sys
import threading

from .base import BaseBackend


class ConsoleBackend(BaseBackend):
    #: Writes from several threads interleave into unreadable JSON otherwise.
    _lock = threading.Lock()

    def __init__(self, **config):
        super().__init__(**config)
        self.stream = config.get("STREAM") or sys.stdout

    def send(self, subscription, payload):
        with self._lock:
            self.stream.write(
                f"\n--- push to {subscription.user} "
                f"via {subscription.service} ---\n"
            )
            self.stream.write(json.dumps(payload, indent=2, default=str))
            self.stream.write("\n---\n")
            self.stream.flush()
