"""Typed person crop/batch policy consuming an explicit embedding model."""

from server.nodes import (
    EmbeddingModel,
    FunctionNode,
    ModelWorker,
    PersonFeatures,
    PersonTracks,
)

from .compat import normalize_legacy
from .config import OnnxReIDConfig
from .encoder import PersonFeatureEncoder


class OnnxReIDNode(FunctionNode):
    kind = "onnx_reid"
    title_key = "nodes.onnx_reid.title"
    category_key = "nodes.onnx_reid.category"
    category = "tracking"
    config_type = OnnxReIDConfig
    output_port = "features"
    capabilities = ("reid",)
    normalize_spec = staticmethod(normalize_legacy)

    def __init__(self, config, context):
        super().__init__(config, context)
        self.worker = ModelWorker(lambda model: PersonFeatureEncoder(model, **config.model_dump()))

    def detect(self, tracks: PersonTracks, model: EmbeddingModel) -> PersonFeatures:
        # Torso evidence corroborates cross-source candidates. Retain the
        # configured behavior for jobs whose source count is unknown.
        return self.worker.get(model).encode_tracks(tracks, include_torso=self.context.source_count != 1)

    def close(self):
        self.worker.close()
