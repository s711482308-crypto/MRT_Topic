"""Data contracts for schema-declared, opaque node resource files."""

from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel

AssetKind = Literal["model", "config", "labels"]


@dataclass(frozen=True)
class AssetField:
    asset_kind: AssetKind
    extensions: tuple[str, ...]


class NodeAsset(BaseModel):
    path: str
    name: str
    size_bytes: int


class NodeAssetListing(BaseModel):
    assets: list[NodeAsset]
    extensions: list[str]
    asset_kind: AssetKind
    max_upload_mb: int
