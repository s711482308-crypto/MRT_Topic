"""Backport aioice 0.11's completed-transaction guard for Python 3.10.

aioice 0.11 requires Python 3.11, so 3.10 environments use the tested 0.10.2
implementation. Install its upstream retry guard at the peer boundary until
those environments can use the fixed release:
https://aioice.readthedocs.io/en/latest/changelog.html
"""

from functools import wraps
from importlib.metadata import version

from aioice import stun


def install_stun_retry_guard():
    if version("aioice") != "0.10.2":
        return
    retry = stun.Transaction._Transaction__retry
    if getattr(retry, "_mrt_completed_guard", False):
        return

    @wraps(retry)
    def guarded_retry(transaction):
        if not transaction._Transaction__future.done():
            retry(transaction)

    guarded_retry._mrt_completed_guard = True
    stun.Transaction._Transaction__retry = guarded_retry
