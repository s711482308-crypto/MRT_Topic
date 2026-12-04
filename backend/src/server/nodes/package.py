"""Resolve package resources and translations from the provider's source snapshot."""

import json
import sys
from dataclasses import dataclass
from pathlib import Path

from .loader import _SnapshotLoader


@dataclass(frozen=True)
class NodePackage:
    root: Path | None
    locales: dict

    @classmethod
    def for_provider(cls, provider, locale_cache):
        module = sys.modules.get(provider.__module__)
        filename = getattr(module, "__file__", None)
        if filename is None:
            return cls(None, {})
        directory = Path(filename).resolve().parent
        loader = getattr(module, "__loader__", None)
        root = (loader.root if isinstance(loader, _SnapshotLoader) else directory
                if (directory / "__init__.py").is_file() else None)
        return cls(root, _locales(directory, loader, locale_cache))


def _locales(directory, loader, cache):
    """Find the defining package's table without inheriting unrelated text."""
    while True:
        if isinstance(loader, _SnapshotLoader):
            if not directory.is_relative_to(loader.root):
                return {}
            relative = directory.relative_to(loader.root)
            if (relative / "__init__.py").as_posix() not in loader.sources:
                return {}
            content = loader.sources.get((relative / "locales.json").as_posix())
        else:
            if not (directory / "__init__.py").is_file():
                return {}
            content = None
        path = directory / "locales.json"
        if path in cache:
            return cache[path]
        if not isinstance(loader, _SnapshotLoader) and path.is_file():
            content = path.read_bytes()
        if content is not None:
            cache[path] = _parse_locales(content, path)
            return cache[path]
        directory = directory.parent


def _parse_locales(content, path):
    def unique_object(pairs):
        result = {}
        for key, value in pairs:
            if key in result:
                raise ValueError(f"Duplicate translation key {key!r}")
            result[key] = value
        return result

    try:
        locales = json.loads(content.decode("utf-8"), object_pairs_hook=unique_object)
        if not isinstance(locales, dict):
            raise ValueError("locales must map locale names to translation tables")
        for locale, translations in locales.items():
            if not locale.strip() or not isinstance(translations, dict):
                raise ValueError("each locale must have a translation table")
            if any(not key.strip() or not isinstance(value, str)
                   for key, value in translations.items()):
                raise ValueError("translation keys must be non-empty and values must be strings")
        return locales
    except (UnicodeError, ValueError, TypeError) as exc:
        raise ValueError(f"Invalid node locales {path}: {exc}") from exc
