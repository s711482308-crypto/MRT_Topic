"""Load external node packages from immutable, content-addressed source snapshots."""

import hashlib
import importlib.abc
import importlib.util
import os
import sys
import threading
from pathlib import Path


class _SnapshotLoader(importlib.abc.Loader):
    """Load every module of one package from the same immutable source snapshot."""

    def __init__(self, namespace, root, sources):
        self.namespace, self.root, self.sources = namespace, root, sources

    def specification(self, fullname):
        relative = fullname[len(self.namespace):].lstrip(".").replace(".", "/")
        package = f"{relative}/__init__.py" if relative else "__init__.py"
        filename = package if package in self.sources else f"{relative}.py"
        if filename not in self.sources:
            raise ModuleNotFoundError(f"Module was not present in the node snapshot: {fullname}")
        path = self.root / filename
        return importlib.util.spec_from_file_location(
            fullname, path, loader=self,
            submodule_search_locations=[str(path.parent)] if filename == package else None)

    def create_module(self, spec):
        return None

    def exec_module(self, module):
        relative = Path(module.__file__).relative_to(self.root).as_posix()
        exec(compile(self.sources[relative], module.__file__, "exec"), module.__dict__)


class _SnapshotFinder(importlib.abc.MetaPathFinder):
    def __init__(self):
        self.loaders = {}

    def find_spec(self, fullname, path=None, target=None):
        loader = self.loaders.get(fullname.split(".")[0])
        return loader.specification(fullname) if loader is not None else None


_snapshot_finder = None
_snapshot_lock = threading.RLock()



def load_node_module(path: Path):
    # A stable module identity lets sibling modules share SDK data types;
    # content changes create a fresh module for the next registry snapshot.
    files = [path]
    if path.name == "__init__.py":
        files = []
        for directory, children, names in os.walk(path.parent):
            children[:] = sorted(name for name in children if name != "resources")
            files.extend(Path(directory) / name for name in names
                         if name.endswith(".py") or name == "locales.json")
        files.sort()
    sources = {source.relative_to(path.parent).as_posix(): source.read_bytes() for source in files}
    fingerprint = hashlib.sha256(str(path).encode())
    for filename, content in sources.items():
        fingerprint.update(filename.encode())
        fingerprint.update(b"\0")
        fingerprint.update(content)
    digest = fingerprint.hexdigest()[:24]
    name = f"mrt_external_{digest}"
    # Concurrent catalog requests must not observe a partially initialized
    # package or create two classes for the same captured source snapshot.
    with _snapshot_lock:
        module = sys.modules.get(name)
        if module is None:
            if path.name == "__init__.py":
                global _snapshot_finder
                if _snapshot_finder is None:
                    _snapshot_finder = _SnapshotFinder()
                    sys.meta_path.insert(0, _snapshot_finder)
                loader = _SnapshotLoader(name, path.parent, sources)
                _snapshot_finder.loaders[name] = loader
                spec = loader.specification(name)
            else:
                spec = importlib.util.spec_from_file_location(name, path)
            if spec is None or spec.loader is None:
                raise ValueError(f"Cannot load node collection: {path}")
            module = importlib.util.module_from_spec(spec)
            sys.modules[name] = module
            try:
                if path.name == "__init__.py":
                    spec.loader.exec_module(module)
                else:
                    exec(compile(sources[path.name], str(path), "exec"), module.__dict__)
            except BaseException:
                for imported in tuple(sys.modules):
                    if imported == name or imported.startswith(name + "."):
                        sys.modules.pop(imported, None)
                if _snapshot_finder is not None:
                    _snapshot_finder.loaders.pop(name, None)
                raise
    return module
