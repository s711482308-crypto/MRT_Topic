"""STUN completion must win over an already-due retry without changing live retries."""

import asyncio
import gc
import importlib
import inspect
import unittest
import weakref
from contextlib import asynccontextmanager, contextmanager
from unittest.mock import patch

from aioice import stun
from aioice.ice import Connection, StunProtocol
from server.media import aioice_compat
from server.media.aioice_compat import install_stun_retry_guard
from server.media.peers import PeerManager


class MemoryDatagramTransport:
    def __init__(self):
        self.sent = []

    def sendto(self, data, address):
        self.sent.append((data, address))


@contextmanager
def immediate_retry_clock(loop):
    """Make real STUN timer handles due next turn, recording their requested backoff."""
    schedule = loop.call_later
    delays, handles = [], []

    def call_later(delay, callback, *args, context=None):
        if isinstance(getattr(callback, "__self__", None), stun.Transaction):
            delays.append(delay)
            handle = schedule(0, callback, *args, context=context)
            handles.append(handle)
            return handle
        return schedule(delay, callback, *args, context=context)

    try:
        with patch.object(loop, "call_later", side_effect=call_later):
            yield delays, handles
    finally:
        # Release this observer's bound callbacks before checking collection.
        for handle in handles:
            handle.cancel()
        handles.clear()


@contextmanager
def callback_errors(loop):
    errors = []
    original = loop.get_exception_handler()

    def record(active_loop, context):
        errors.append(type(context.get("exception")).__name__)
        if original is None:
            active_loop.default_exception_handler(context)
        else:
            original(active_loop, context)

    loop.set_exception_handler(record)
    try:
        yield errors
    finally:
        loop.set_exception_handler(original)


class StunTransactionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        # Exercise the production installation boundary without allocating peers.
        self.manager = PeerManager(None)
        self.connection = Connection(ice_controlling=True)
        self.protocol = StunProtocol(self.connection)
        self.protocol.transport = MemoryDatagramTransport()
        self.loop = asyncio.get_running_loop()

    async def asyncTearDown(self):
        await self.manager.close()
        await self.connection.close()

    @asynccontextmanager
    async def request(self, retransmissions):
        message = stun.Message(message_method=stun.Method.BINDING, message_class=stun.Class.REQUEST)
        task = asyncio.create_task(self.protocol.request(message, ("127.0.0.1", 9),
                                                        retransmissions=retransmissions))
        try:
            # The request runs before this continuation. Its timer is created
            # during that turn and cannot enter the ready queue until the next.
            await asyncio.sleep(0)
            transaction = self.protocol.transactions[message.transaction_id]
            yield message, task, transaction
        finally:
            if not task.done():
                task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    @staticmethod
    def response(request, message_class=stun.Class.RESPONSE):
        return stun.Message(message_method=request.message_method, message_class=message_class,
                            transaction_id=request.transaction_id)

    async def test_completion_before_due_retry_neither_raises_nor_sends_again(self):
        for completion in ("response", "error", "cancel"):
            for budget in (0, 2):
                with self.subTest(completion=completion, retransmissions=budget):
                    await self.assert_completion_race(completion, budget)

    async def assert_completion_race(self, completion, budget):
        with callback_errors(self.loop) as errors, immediate_retry_clock(self.loop) as (delays, handles):
            before = len(self.protocol.transport.sent)
            async with self.request(budget) as (request, task, transaction):
                future = transaction._Transaction__future
                response = self.response(request, stun.Class.ERROR if completion == "error"
                                         else stun.Class.RESPONSE)
                if completion == "cancel":
                    self.loop.call_soon(task.cancel)
                else:
                    self.loop.call_soon(transaction.response_received, response, ("127.0.0.1", 9))
                # Completion is already ready when the loop collects the due
                # retry, so it settles the Future before retry runs; the
                # request's finally cannot cancel that callback yet.
                outcome = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1)
                self.assertEqual(errors, [])
                self.assertEqual(len(self.protocol.transport.sent) - before, 1)
                self.assertEqual(delays, [stun.RETRY_RTO])
                self.assertTrue(handles[-1].cancelled())
                self.assertEqual(self.protocol.transactions, {})
                if completion == "cancel":
                    self.assertTrue(task.cancelled())
                    self.assertTrue(future.cancelled())
                elif completion == "error":
                    self.assertIsInstance(outcome[0], stun.TransactionFailed)
                    self.assertIs(outcome[0].response, response)
                else:
                    self.assertEqual(outcome[0], (response, ("127.0.0.1", 9)))

                # Late packets cannot overwrite success, error or cancel.
                state = None if future.cancelled() else future.exception() or future.result()
                for message_class in (stun.Class.ERROR, stun.Class.RESPONSE):
                    transaction.response_received(self.response(request, message_class), ("127.0.0.1", 9))
                if completion == "cancel":
                    self.assertTrue(future.cancelled())
                else:
                    self.assertIs(future.exception() or future.result(), state)
                reference = weakref.ref(transaction)
            del request, task, transaction, future, response, outcome, state
        await asyncio.sleep(0)
        gc.collect()
        self.assertIsNone(reference())

    async def test_live_transaction_preserves_retry_backoff_and_timeout(self):
        with callback_errors(self.loop) as errors, immediate_retry_clock(self.loop) as (delays, handles):
            async with self.request(2) as (request, task, transaction):
                outcome = await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1)
                self.assertIsInstance(outcome[0], stun.TransactionTimeout)
                self.assertEqual(delays, [stun.RETRY_RTO, stun.RETRY_RTO * 2, stun.RETRY_RTO * 4])
                self.assertEqual(len(self.protocol.transport.sent), 3)
                self.assertTrue(handles[-1].cancelled())
                self.assertEqual(self.protocol.transactions, {})
                future = transaction._Transaction__future
                error = future.exception()
                for message_class in (stun.Class.RESPONSE, stun.Class.ERROR):
                    transaction.response_received(self.response(request, message_class), ("127.0.0.1", 9))
                self.assertIs(future.exception(), error)
                self.assertEqual(errors, [])
                reference = weakref.ref(transaction)
            del request, task, transaction, future, outcome, error
        await asyncio.sleep(0)
        gc.collect()
        self.assertIsNone(reference())

    async def test_completion_cancels_the_original_undispatched_timer(self):
        with callback_errors(self.loop) as errors:
            async with self.request(2) as (request, task, transaction):
                handle = transaction._Transaction__timeout_handle
                response = self.response(request)
                transaction.response_received(response, ("127.0.0.1", 9))
                self.assertEqual(await asyncio.wait_for(task, 1), (response, ("127.0.0.1", 9)))
                self.assertTrue(handle.cancelled())
                self.assertEqual(len(self.protocol.transport.sent), 1)
                self.assertEqual(self.protocol.transactions, {})
                self.assertEqual(errors, [])

    async def test_multiple_managers_install_the_guard_only_once(self):
        installed = stun.Transaction._Transaction__retry
        original = inspect.unwrap(installed)
        with patch.object(stun.Transaction, "_Transaction__retry", original):
            importlib.reload(aioice_compat)
            self.assertIs(stun.Transaction._Transaction__retry, original, "Import must not install a global guard")
        install_stun_retry_guard()
        other = PeerManager(None)
        try:
            self.assertIs(stun.Transaction._Transaction__retry, installed)
            self.assertEqual(inspect.signature(installed), inspect.signature(original))
            self.assertEqual(installed.__name__, original.__name__)
            self.assertEqual(installed.__module__, original.__module__)
        finally:
            await other.close()

    async def test_other_versions_never_access_or_replace_private_retry(self):
        class PublicApiOnly(type):
            def __getattribute__(cls, name):
                if name.startswith("_Transaction__"):
                    raise AssertionError("An excluded aioice version must not access private transaction methods")
                return super().__getattribute__(name)

        class OfficialTransaction(metaclass=PublicApiOnly):
            pass

        installed = stun.Transaction._Transaction__retry
        for version in ("0.10.1", "0.10.2.post1", "0.11.0", "0.12.0", "0.13.0"):
            with self.subTest(version=version), \
                    patch.object(aioice_compat, "version", return_value=version), \
                    patch.object(aioice_compat.stun, "Transaction", OfficialTransaction):
                install_stun_retry_guard()
                other = PeerManager(None)
                try:
                    self.assertNotIn("_Transaction__retry", vars(OfficialTransaction))
                finally:
                    await other.close()
        self.assertIs(stun.Transaction._Transaction__retry, installed)


if __name__ == "__main__":
    unittest.main()
