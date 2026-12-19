"""Storage primitive — persistent searchable storage."""

from __future__ import annotations

import importlib
import logging

# Always-available backend
import ultron.tools.storage.sqlite  # noqa: F401
from ultron.tools.storage._stubs import MemoryBackend, RetrievalResult
from ultron.tools.storage.chunking import Chunk, ChunkConfig, chunk_text
from ultron.tools.storage.context import ContextConfig, inject_context
from ultron.tools.storage.ingest import ingest_path, read_document

logger = logging.getLogger(__name__)

# Optional backends — imported lazily via ensure_backends(). Some (colbert,
# faiss, dense) pull torch/numpy, which must NOT load just because the CLI is
# imported (see tests/cli/test_cli.py::TestStartupResilience). Call sites that
# actually use a backend call ensure_backends() first.
_OPTIONAL_STORAGE_BACKENDS = (
    "bm25",
    "faiss_backend",
    "colbert_backend",
    "hybrid",
    "dense",
)

# Backend key (as used in config ``memory.default_backend`` / MemoryRegistry)
# -> module that registers it.
_BACKEND_MODULES: dict[str, str] = {
    "sqlite": "sqlite",
    "bm25": "bm25",
    "faiss": "faiss_backend",
    "colbert": "colbert_backend",
    "hybrid": "hybrid",
    "dense": "dense",
    "knowledge_graph": "knowledge_graph",
}

_backends_loaded = False
_loaded_backend_modules: set[str] = set()


def ensure_backend(key: str) -> bool:
    """Import only the module for the configured backend *key*.

    The default ``sqlite`` backend is already imported above, so booting the
    server with the default config imports none of the torch/faiss-heavy
    optional backends (previously ~9s on every start). Returns True when the
    backend's module was imported (or is importable).
    """
    module_name = _BACKEND_MODULES.get(key)
    if not module_name:
        return False
    if module_name in _loaded_backend_modules:
        return True
    try:
        importlib.import_module(f"ultron.tools.storage.{module_name}")
    except ImportError as _exc:
        logger.debug("Storage backend %s not loaded: %s", module_name, _exc)
        return False
    _loaded_backend_modules.add(module_name)
    return True


def ensure_backends() -> None:
    """Import all optional storage backends so they register themselves.

    Idempotent and lazy: the torch/numpy-heavy backends load here, on first
    real use, rather than at package (and therefore CLI) import time. Prefer
    :func:`ensure_backend` when only one configured backend is needed.
    """
    global _backends_loaded
    if _backends_loaded:
        return
    _backends_loaded = True
    for _backend in _OPTIONAL_STORAGE_BACKENDS:
        try:
            importlib.import_module(f"ultron.tools.storage.{_backend}")
            _loaded_backend_modules.add(_backend)
        except ImportError as _exc:
            logger.debug("Optional storage backend %s not loaded: %s", _backend, _exc)


__all__ = [
    "Chunk",
    "ChunkConfig",
    "ContextConfig",
    "MemoryBackend",
    "RetrievalResult",
    "chunk_text",
    "ensure_backend",
    "ensure_backends",
    "inject_context",
    "ingest_path",
    "read_document",
]
