"""Application shutdown must stop service workers even if media cleanup fails."""

import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from fastapi.testclient import TestClient
from server.app import create_app


class ApplicationLifecycleTests(unittest.TestCase):
    def test_media_close_failure_still_closes_and_joins_the_service_worker(self):
        cancelled, exited = threading.Event(), threading.Event()

        def work():
            cancelled.wait()
            exited.set()

        worker = threading.Thread(target=work)
        worker.start()

        def close_service():
            cancelled.set()
            worker.join(timeout=1)
            if worker.is_alive():
                raise TimeoutError("Service worker was not joined")

        service = SimpleNamespace(sources=object(), runs=object(), close=Mock(side_effect=close_service))
        peers = SimpleNamespace(close=AsyncMock(side_effect=RuntimeError("decoder cleanup failed")))
        try:
            with tempfile.TemporaryDirectory() as temporary, \
                    patch("server.app.WorkbenchService", return_value=service), \
                    patch("server.app.PeerManager", return_value=peers):
                app = create_app(SimpleNamespace(root=Path(temporary)))
                with self.assertRaisesRegex(RuntimeError, "decoder cleanup failed"):
                    with TestClient(app):
                        pass
            peers.close.assert_awaited_once()
            service.close.assert_called_once()
            self.assertTrue(exited.is_set())
            self.assertFalse(worker.is_alive())
        finally:
            cancelled.set()
            worker.join(timeout=1)
