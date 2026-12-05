"""Process-wide PyTorch settings shared across model provider snapshots."""

from contextlib import contextmanager
from threading import Lock

PYTORCH_CPU_THREADS = 4
_PREDICTOR_SETUP_LOCK = Lock()


@contextmanager
def pytorch_predictor_setup():
    """Keep predictor initialization from changing the process CPU budget."""
    with _PREDICTOR_SETUP_LOCK:
        import torch

        if torch.get_num_threads() != PYTORCH_CPU_THREADS:
            torch.set_num_threads(PYTORCH_CPU_THREADS)
        try:
            yield
        finally:
            if torch.get_num_threads() != PYTORCH_CPU_THREADS:
                torch.set_num_threads(PYTORCH_CPU_THREADS)
