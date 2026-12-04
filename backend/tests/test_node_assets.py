"""Schema-driven resource selection, immutable uploads and filesystem boundaries."""

import asyncio
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.parse import urlencode

from fastapi.testclient import TestClient
from filesystem_fixtures import directory_link
from server.app import create_app
from server.core.config import Settings
from server.core.errors import ServiceError
from server.nodes import AnalysisResult, FrameAnalysis, FrameInput, WorkflowNode


class RootNode(WorkflowNode):
    kind = "asset_test_root"
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}

    def execute(self, inputs):
        frame = inputs["frame"]
        return {"analysis": FrameAnalysis(frame, AnalysisResult([], [], "unknown", frame.timestamp))}


DROP_IN_NODE = '''from pydantic import Field
from server.nodes import FrameAnalysis, FrameInput, NodeConfig, WorkflowNode

class Resources(NodeConfig):
    weights: str | None = Field(default=None, json_schema_extra={"widget": "asset", "asset_kind": "model", "extensions": [".TENSORBLOB"]})
    deployment: str = Field(default="", json_schema_extra={"widget": "asset", "asset_kind": "config", "extensions": [".recipe"]})
    labels: str = Field(default="", json_schema_extra={"widget": "asset", "asset_kind": "labels", "extensions": [".names"]})

class Inputs(NodeConfig):
    resources: Resources | None = Field(default_factory=Resources)
    legacy: str | None = Field(default=None, json_schema_extra={"widget": "model"})
    ordinary: str = "not an asset"

class DropInNode(WorkflowNode):
    kind = "third_party_engine"
    config_type = Inputs
    input_ports = {"frame": FrameInput}
    output_ports = {"analysis": FrameAnalysis}

    def __init__(self, config, context):
        raise AssertionError("Selecting assets must never construct a model node")

    def execute(self, inputs):
        return {}
'''


class Upload:
    filename = "payload.tensorblob"

    def __init__(self, chunks):
        self.chunks = iter(chunks)
        self.closed = False

    async def read(self, _):
        value = next(self.chunks, b"")
        if isinstance(value, Exception):
            raise value
        return value

    async def close(self):
        self.closed = True


class NodeAssetTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.root = Path(self.temporary.name).resolve()
        self.config_path = self.root / "assets" / "backend" / "pipeline.json"
        self.config_path.parent.mkdir(parents=True)
        self.node_directory = self.root / "nodes"
        self.node_directory.mkdir()
        manifest = dict(input={"queue_capacity": 3}, defaults={"confidence": .35, "device": "cpu"},
                        node_providers=[f"{__name__}:RootNode"], node_paths=["nodes"],
                        workflow=dict(nodes=[dict(id="root", kind=RootNode.kind,
                                                  connections={"frame": dict(node_id=None, port="frame")})],
                                      outputs={"analysis": dict(node_id="root", port="analysis")}))
        self.config_path.write_text(json.dumps(manifest), encoding="utf-8")
        self.app = create_app(Settings(root=self.root, max_upload_mb=1))
        self.client = TestClient(self.app)
        self.client.__enter__()
        # This kind did not exist when the service's active workflow was built.
        self.plugin_directory = self.node_directory / "unrelated_package_name"
        self.plugin = self.create_package(self.plugin_directory, "third_party_engine")
        self.resource_root = self.plugin_directory / "resources"

    def tearDown(self):
        self.client.__exit__(None, None, None)
        self.temporary.cleanup()

    @staticmethod
    def url(field=("resources", "weights"), kind="third_party_engine"):
        return "/api/node-assets?" + urlencode([("node_kind", kind), *(("field", part) for part in field)])

    def create_asset(self, relative, payload=b"existing"):
        path = self.resource_root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
        return path

    @staticmethod
    def create_package(directory, kind):
        directory.mkdir(parents=True)
        (directory / "__init__.py").write_text("from .node import DropInNode\n__all__ = ['DropInNode']\n",
                                               encoding="utf-8")
        node = directory / "node.py"
        node.write_text(DROP_IN_NODE.replace('"third_party_engine"', repr(kind)), encoding="utf-8")
        return node

    def upload(self, name="person.tensorblob", payload=b"opaque weights", field=("resources", "weights"),
               kind="third_party_engine"):
        return self.client.post(self.url(field, kind), files={"file": (name, payload, "application/octet-stream")})

    def assert_no_partial_uploads(self):
        uploads = self.resource_root / "uploads"
        self.assertFalse(list(uploads.glob(".upload-*")) if uploads.exists() else [])

    def test_drop_in_nullable_nested_schema_lists_all_matching_deployed_assets(self):
        first = self.create_asset("original.tensorblob")
        second = self.create_asset("prior/v2.TENSORBLOB", b"v2")
        self.create_asset("unrelated.onnx")
        self.create_asset("uploads/.upload-incomplete/partial.tensorblob")
        self.assertNotIn("third_party_engine", self.app.state.service.components.registry.providers)
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers["cache-control"], "no-store")
        result = response.json()
        self.assertEqual(result["extensions"], [".tensorblob"])
        self.assertEqual(result["asset_kind"], "model")
        self.assertEqual(result["max_upload_mb"], 1)
        self.assertEqual({item["path"] for item in result["assets"]},
                         {value.relative_to(self.resource_root).as_posix() for value in (first, second)})
        self.assertEqual({item["size_bytes"] for item in result["assets"]}, {len(b"existing"), 2})

    def test_package_resource_roots_are_isolated_even_with_same_names_and_upload_ids(self):
        second_package = self.node_directory / "different_package_name"
        self.create_package(second_package, "other_engine_kind")
        second_root = second_package / "resources"
        second_root.mkdir()
        (second_root / "shared.tensorblob").write_bytes(b"second owner")
        self.create_asset("shared.tensorblob", b"first owner")
        central = self.root / "assets" / "model"
        central.mkdir()
        (central / "central.tensorblob").write_bytes(b"not owned by either package")
        for kind, expected_size in (("third_party_engine", len(b"first owner")),
                                    ("other_engine_kind", len(b"second owner"))):
            response = self.client.get(self.url(kind=kind))
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.json()["assets"], [dict(path="shared.tensorblob",
                                                              name="shared.tensorblob", size_bytes=expected_size)])
        with patch("server.services.node_assets.uuid4", return_value=SimpleNamespace(hex="b" * 32)):
            first = self.upload(payload=b"first upload")
            second = self.upload(payload=b"second upload", kind="other_engine_kind")
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertEqual(first.json()["path"], second.json()["path"])
        self.assertEqual((self.resource_root / first.json()["path"]).read_bytes(), b"first upload")
        self.assertEqual((second_root / second.json()["path"]).read_bytes(), b"second upload")
        self.assertNotEqual(self.plugin_directory.name, "third_party_engine")

    def test_moved_removed_and_replaced_packages_keep_resource_ownership_on_reload(self):
        uploaded = self.upload(payload=b"moves with its package")
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        moved = self.node_directory / "relocated_package"
        self.assertTrue(self.plugin_directory.resolve().is_relative_to(self.root))
        self.assertTrue(moved.resolve().is_relative_to(self.root))
        self.plugin_directory.rename(moved)
        reloaded = self.client.post("/api/pipeline/reload", json={})
        self.assertEqual(reloaded.status_code, 200, reloaded.text)
        listing = self.client.get(self.url())
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.json()["assets"], [uploaded.json()])
        self.assertEqual((moved / "resources" / uploaded.json()["path"]).read_bytes(), b"moves with its package")
        newer = self.upload("new.tensorblob", b"new location")
        self.assertEqual(newer.status_code, 201, newer.text)
        self.assertEqual((moved / "resources" / newer.json()["path"]).read_bytes(), b"new location")
        self.assertFalse(self.plugin_directory.exists())

        self.assertTrue(moved.resolve().is_relative_to(self.root))
        shutil.rmtree(moved)
        reloaded = self.client.post("/api/pipeline/reload", json={})
        self.assertEqual(reloaded.status_code, 200, reloaded.text)
        self.assertNotIn("third_party_engine", {entry["kind"] for entry in reloaded.json()["catalog"]})
        for response in (self.client.get(self.url()), self.upload()):
            self.assertEqual(response.status_code, 404, response.text)
            self.assertEqual(response.json()["detail"]["code"], "node_kind_not_found")
        self.assertFalse(moved.exists())
        replacement = self.node_directory / "replacement_bundle"
        self.create_package(replacement, "third_party_engine")
        resources = replacement / "resources"
        resources.mkdir()
        (resources / "replacement.tensorblob").write_bytes(b"replacement owner")
        reloaded = self.client.post("/api/pipeline/reload", json={})
        self.assertEqual(reloaded.status_code, 200, reloaded.text)
        self.assertEqual(self.client.get(self.url()).json()["assets"],
                         [dict(path="replacement.tensorblob", name="replacement.tensorblob",
                               size_bytes=len(b"replacement owner"))])

    def test_asset_requests_use_latest_saved_discovery_configuration(self):
        collection = self.root / "new_collection"
        package = collection / "separate_bundle"
        self.create_package(package, "latest_saved_engine")
        resources = package / "resources"
        resources.mkdir()
        (resources / "saved.tensorblob").write_bytes(b"latest")
        saved = json.loads(self.config_path.read_text(encoding="utf-8"))
        saved["node_paths"] = ["new_collection"]
        self.config_path.write_text(json.dumps(saved), encoding="utf-8")
        self.assertNotIn("latest_saved_engine", self.app.state.service.components.registry.providers)
        response = self.client.get(self.url(kind="latest_saved_engine"))
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["assets"], [dict(path="saved.tensorblob", name="saved.tensorblob",
                                                          size_bytes=6)])
        self.assertEqual(self.client.get(self.url()).status_code, 404)

    def test_empty_package_resources_are_created_only_when_uploading(self):
        self.assertFalse(self.resource_root.exists())
        listing = self.client.get(self.url())
        self.assertEqual(listing.status_code, 200, listing.text)
        self.assertEqual(listing.json()["assets"], [])
        self.assertFalse(self.resource_root.exists())
        uploaded = self.upload()
        self.assertEqual(uploaded.status_code, 201, uploaded.text)
        self.assertFalse(Path(uploaded.json()["path"]).is_absolute())
        self.assertTrue((self.resource_root / uploaded.json()["path"]).is_file())

    def test_standalone_node_has_no_implicit_kind_named_resource_directory(self):
        standalone = self.node_directory / "standalone.py"
        standalone.write_text(DROP_IN_NODE.replace('"third_party_engine"', '"standalone_engine"'), encoding="utf-8")
        for response in (self.client.get(self.url(kind="standalone_engine")), self.upload(kind="standalone_engine")):
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json()["detail"]["code"], "node_asset_path_invalid")
        self.assertFalse((self.node_directory / "standalone_engine").exists())

    def test_resource_root_outside_project_is_rejected_even_if_registry_returns_it(self):
        registry = self.app.state.service.pipeline.registry()
        with tempfile.TemporaryDirectory() as outside_directory:
            package = Path(outside_directory).resolve()
            resources = package / "resources"
            resources.mkdir()
            original = resources / "private.tensorblob"
            original.write_bytes(b"outside project")
            with patch.object(registry, "resource_root", return_value=resources), \
                    patch.object(self.app.state.node_assets, "registry_factory", return_value=registry):
                for response in (self.client.get(self.url()), self.upload()):
                    self.assertEqual(response.status_code, 422, response.text)
                    self.assertEqual(response.json()["detail"]["code"], "node_asset_path_invalid")
            self.assertEqual(list(resources.iterdir()), [original])
            self.assertEqual(original.read_bytes(), b"outside project")

    def test_unknown_kind_resource_types_and_legacy_widget_upload_opaque_bytes(self):
        cases = (("weights", "person.tensorblob", "model"), ("deployment", "deploy.recipe", "config"),
                 ("labels", "class.names", "labels"))
        payload = b"\x00opaque resource bytes; no deserialization\xff"
        for field, filename, expected_kind in cases:
            with self.subTest(field=field):
                uploaded = self.upload(filename, payload, ("resources", field))
                self.assertEqual(uploaded.status_code, 201, uploaded.text)
                result = uploaded.json()
                self.assertEqual(result["name"], filename)
                self.assertEqual(result["size_bytes"], len(payload))
                stored = self.resource_root / result["path"]
                self.assertTrue(stored.resolve().is_relative_to(self.resource_root / "uploads"))
                self.assertEqual(stored.read_bytes(), payload)
                listing = self.client.get(self.url(("resources", field))).json()
                self.assertEqual(listing["asset_kind"], expected_kind)
                self.assertIn(result, listing["assets"])
        legacy = self.upload("custom.serialized", payload, ("legacy",))
        self.assertEqual(legacy.status_code, 201, legacy.text)
        listing = self.client.get(self.url(("legacy",))).json()
        self.assertEqual(listing["extensions"], [])
        self.assertEqual(listing["asset_kind"], "model")
        self.assertIn(legacy.json(), listing["assets"])

    def test_same_filename_is_versioned_and_identifier_collision_does_not_overwrite(self):
        first, second = self.upload(payload=b"first"), self.upload(payload=b"second")
        self.assertEqual((first.status_code, second.status_code), (201, 201))
        self.assertNotEqual(first.json()["path"], second.json()["path"])
        self.assertEqual((self.resource_root / first.json()["path"]).read_bytes(), b"first")
        with patch("server.services.node_assets.uuid4", return_value=SimpleNamespace(hex="a" * 32)):
            original = self.upload(payload=b"immutable")
            collision = self.upload(payload=b"replacement")
        self.assertEqual(original.status_code, 201, original.text)
        self.assertEqual(collision.status_code, 500, collision.text)
        self.assertEqual(collision.json()["detail"]["code"], "node_asset_write_failed")
        self.assertEqual((self.resource_root / original.json()["path"]).read_bytes(), b"immutable")
        self.assert_no_partial_uploads()

    def test_invalid_fields_and_extensions_are_rejected_before_storing_files(self):
        for field, kind, expected, code in (
                (("resources", "weights"), "missing_node", 404, "node_kind_not_found"),
                (("ordinary",), "third_party_engine", 422, "node_asset_field_invalid"),
                (("resources", "missing"), "third_party_engine", 422, "node_asset_field_invalid"),
                (("..", "outside"), "third_party_engine", 422, "node_asset_field_invalid")):
            with self.subTest(field=field, kind=kind):
                response = self.client.get(self.url(field, kind))
                self.assertEqual(response.status_code, expected, response.text)
                self.assertEqual(response.json()["detail"]["code"], code)
        wrong = self.upload("wrong.onnx")
        self.assertEqual(wrong.status_code, 415, wrong.text)
        self.assertEqual(wrong.json()["detail"]["code"], "node_asset_extension_invalid")
        self.assertFalse(self.resource_root.exists())

    def test_malformed_asset_metadata_and_empty_names_are_rejected_without_writes(self):
        self.plugin.write_text(DROP_IN_NODE.replace('[".TENSORBLOB"]', '["../escape"]'), encoding="utf-8")
        response = self.client.get(self.url())
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"]["code"], "node_asset_field_invalid")
        self.assertFalse(self.resource_root.exists())
        self.plugin.write_text(DROP_IN_NODE, encoding="utf-8")
        response = self.upload("..")
        self.assertEqual(response.status_code, 422, response.text)
        self.assertEqual(response.json()["detail"]["code"], "node_asset_name_invalid")
        self.assertFalse(self.resource_root.exists())

    def test_filename_sanitization_preserves_declared_compound_extensions(self):
        self.plugin.write_text(DROP_IN_NODE.replace('[".TENSORBLOB"]', '[".tensor.blob"]'), encoding="utf-8")
        long_name = "a" * 250 + ".tensor.blob"
        response = self.upload(long_name)
        self.assertEqual(response.status_code, 201, response.text)
        self.assertTrue(response.json()["name"].endswith(".tensor.blob"))
        self.assertLessEqual(len(response.json()["name"]), 180)
        dot_name = self.upload(".tensor.blob")
        self.assertEqual(dot_name.status_code, 201, dot_name.text)
        self.assertEqual(dot_name.json()["name"], ".tensor.blob")

    def test_filename_traversal_is_reduced_to_a_safe_basename_inside_unique_directory(self):
        response = self.upload("../../escaped.tensorblob", b"inside only")
        self.assertEqual(response.status_code, 201, response.text)
        self.assertEqual(response.json()["name"], "escaped.tensorblob")
        stored = self.resource_root / response.json()["path"]
        self.assertTrue(stored.resolve().is_relative_to(self.resource_root / "uploads"))
        self.assertEqual(stored.read_bytes(), b"inside only")
        self.assertFalse((self.root / "escaped.tensorblob").exists())
        self.assert_no_partial_uploads()

    def test_size_limit_and_empty_upload_cleanup_leave_no_partial_files(self):
        for payload, expected, code in ((b"", 422, "node_asset_empty"),
                                         (b"x" * (1024 * 1024 + 1), 413, "upload_too_large")):
            with self.subTest(size=len(payload)):
                response = self.upload(payload=payload)
                self.assertEqual(response.status_code, expected, response.text)
                self.assertEqual(response.json()["detail"]["code"], code)
                self.assert_no_partial_uploads()
        boundary = self.upload(payload=b"x" * 1024 * 1024)
        self.assertEqual(boundary.status_code, 201, boundary.text)
        self.assertEqual(boundary.json()["size_bytes"], 1024 * 1024)

    def test_read_failure_closes_upload_and_removes_staging_files(self):
        upload = Upload([b"partial", OSError("fixture read failure")])
        with self.assertRaises(ServiceError) as error:
            asyncio.run(self.app.state.node_assets.upload("third_party_engine", ["resources", "weights"], upload))
        self.assertEqual(error.exception.code, "node_asset_write_failed")
        self.assertTrue(upload.closed)
        self.assert_no_partial_uploads()
        self.assertFalse(self.client.get(self.url()).json()["assets"])

    def test_cleanup_failure_does_not_mask_size_error_or_offer_incomplete_asset(self):
        upload = Upload([b"x" * (1024 * 1024 + 1)])
        with patch("server.services.node_assets.Path.unlink", side_effect=PermissionError("fixture cleanup failure")):
            with self.assertLogs("server.services.node_assets", level="WARNING"):
                with self.assertRaises(ServiceError) as error:
                    asyncio.run(self.app.state.node_assets.upload("third_party_engine", ["resources", "weights"], upload))
        self.assertEqual(error.exception.code, "upload_too_large")
        self.assertTrue(upload.closed)
        self.assertFalse(self.client.get(self.url()).json()["assets"])

    def test_write_failure_keeps_existing_assets_and_closes_upload(self):
        original = self.create_asset("existing.tensorblob", b"original")
        upload = Upload([b"new"])
        open_path = Path.open

        def fail_write(path, mode="r", *args, **kwargs):
            if mode == "xb":
                raise PermissionError("fixture write failure")
            return open_path(path, mode, *args, **kwargs)

        with patch("server.services.node_assets.Path.open", fail_write):
            with self.assertRaises(ServiceError) as error:
                asyncio.run(self.app.state.node_assets.upload("third_party_engine", ["resources", "weights"], upload))
        self.assertEqual(error.exception.code, "node_asset_write_failed")
        self.assertEqual(original.read_bytes(), b"original")
        self.assertTrue(upload.closed)
        self.assert_no_partial_uploads()

    def test_symlinked_resource_root_is_rejected_for_both_list_and_upload(self):
        outside = self.root / "outside"
        outside.mkdir()
        secret = outside / "private.tensorblob"
        secret.write_bytes(b"private")
        with directory_link(self.resource_root, outside):
            for response in (self.client.get(self.url()), self.upload()):
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual(response.json()["detail"]["code"], "node_asset_path_invalid")
            self.assertEqual(list(outside.iterdir()), [secret])

    def test_symlink_subdirectories_are_not_listed_or_used_as_upload_destinations(self):
        self.resource_root.mkdir(parents=True)
        outside = self.root / "outside"
        outside.mkdir()
        secret = outside / "private.tensorblob"
        secret.write_bytes(b"private")
        uploads = self.resource_root / "uploads"
        with directory_link(uploads, outside):
            listing = self.client.get(self.url())
            self.assertEqual(listing.status_code, 200, listing.text)
            self.assertEqual(listing.json()["assets"], [])
            response = self.upload()
            self.assertEqual(response.status_code, 422, response.text)
            self.assertEqual(response.json()["detail"]["code"], "node_asset_path_invalid")
            self.assertEqual(list(outside.iterdir()), [secret])


if __name__ == "__main__":
    unittest.main()
