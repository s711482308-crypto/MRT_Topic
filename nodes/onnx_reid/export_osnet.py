"""Reproduce the shipped ONNX from the author's pinned OSNet Re-ID weights.

Run explicitly with the project virtualenv; normal inference never imports this
module. The architecture is fetched from a fixed upstream commit and checked
before execution. Its MIT notice accompanies the model in this node package's resources directory.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import types
from pathlib import Path
from urllib.request import urlopen

ARCHITECTURE_COMMIT = "f8cd150fdf77e8d9e1ed143b7f308c2c609ded50"
ARCHITECTURE_URL = (
    "https://raw.githubusercontent.com/KaiyangZhou/deep-person-reid/"
    f"{ARCHITECTURE_COMMIT}/torchreid/models/osnet.py"
)
ARCHITECTURE_SHA256 = "c7c1c29187d6330f859c91da229271531920464c7011aec13842a086b2263cae"
WEIGHTS_REVISION = "a5c5cc037c24235cda3b21085b93ad77c9616224"
WEIGHTS_NAME = (
    "osnet_x0_25_msmt17_combineall_256x128_amsgrad_ep150_stp60_lr0.0015_"
    "b64_fb10_softmax_labelsmooth_flip_jitter.pth"
)
WEIGHTS_URL = f"https://huggingface.co/kaiyangzhou/osnet/resolve/{WEIGHTS_REVISION}/{WEIGHTS_NAME}"
WEIGHTS_SHA256 = "cf55163d78fc44c62c82f85ab62d39f10438679b5abe8c698ae08cfa84aa6e18"


def export(checkpoint_path: Path, output_path: Path) -> dict:
    """Export eval-only, unnormalized 512-D features with dynamic batch size."""
    import numpy as np
    import onnx
    import onnxruntime as ort
    import torch

    checkpoint_path, output_path = Path(checkpoint_path), Path(output_path)
    if hashlib.sha256(checkpoint_path.read_bytes()).hexdigest() != WEIGHTS_SHA256:
        raise ValueError("OSNet checkpoint hash does not match the pinned official weight")
    with urlopen(ARCHITECTURE_URL, timeout=30) as response:
        source = response.read()
    if hashlib.sha256(source).hexdigest() != ARCHITECTURE_SHA256:
        raise ValueError("OSNet architecture hash does not match the pinned upstream source")
    architecture = types.ModuleType("mrt_osnet_export")
    exec(compile(source, ARCHITECTURE_URL, "exec"), architecture.__dict__)
    state = torch.load(checkpoint_path, map_location="cpu", weights_only=True)
    model = architecture.osnet_x0_25(num_classes=state["classifier.weight"].shape[0], pretrained=False)
    model.load_state_dict(state, strict=True)
    model.eval()
    torch.set_num_threads(2)
    torch.manual_seed(0)
    sample = torch.randn(2, 3, 256, 128)
    with torch.inference_mode():
        reference = model(sample).numpy()
        torch.onnx.export(model, sample, str(output_path), opset_version=17, dynamo=False,
                          input_names=["images"], output_names=["embeddings"],
                          dynamic_axes={"images": {0: "batch"}, "embeddings": {0: "batch"}},
                          external_data=False)
    graph = onnx.load(str(output_path))
    onnx.helper.set_model_props(graph, {
        "architecture": "OSNet x0.25", "training_data": "MSMT17 combineall", "license": "MIT",
        "source_weights": WEIGHTS_URL, "source_sha256": WEIGHTS_SHA256,
        "input_contract": "float32 NCHW RGB 256x128; /255; ImageNet mean/std",
        "output_contract": "512-D eval feature; caller applies L2 normalization",
    })
    onnx.checker.check_model(graph)
    onnx.save(graph, str(output_path))
    options = ort.SessionOptions()
    options.intra_op_num_threads = 2
    session = ort.InferenceSession(str(output_path), sess_options=options, providers=["CPUExecutionProvider"])
    actual = session.run(["embeddings"], {"images": sample.numpy()})[0]
    np.testing.assert_allclose(actual, reference, rtol=1e-4, atol=1e-4)
    return {
        "schema_version": 1, "name": "OSNet x0.25 MSMT17 combineall", "license": "MIT",
        "model_file": output_path.name, "sha256": hashlib.sha256(output_path.read_bytes()).hexdigest(),
        "input": {"name": "images", "dtype": "float32", "layout": "NCHW", "color": "RGB",
                  "height": 256, "width": 128, "resize": "pil_bilinear", "pixel_scale": "1/255",
                  "mean": [.485, .456, .406], "std": [.229, .224, .225]},
        "output": {"name": "embeddings", "dimensions": 512, "normalization": "L2"},
        "source": {"weights_url": WEIGHTS_URL, "weights_sha256": WEIGHTS_SHA256,
                   "architecture_url": ARCHITECTURE_URL, "architecture_sha256": ARCHITECTURE_SHA256,
                   "model_card": "https://huggingface.co/kaiyangzhou/osnet",
                   "model_zoo": "https://kaiyangzhou.github.io/deep-person-reid/MODEL_ZOO",
                   "preprocessing": f"https://github.com/KaiyangZhou/deep-person-reid/blob/{ARCHITECTURE_COMMIT}/torchreid/utils/feature_extractor.py"},
        "export": {"opset": 17, "torch": torch.__version__, "onnx": onnx.__version__,
                   "dynamic_batch": True, "classifier_removed": True},
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--config", type=Path, required=True)
    arguments = parser.parse_args()
    configuration = export(arguments.checkpoint, arguments.output)
    arguments.config.write_text(json.dumps(configuration, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({"model": str(arguments.output), "sha256": configuration["sha256"]}))


if __name__ == "__main__":
    main()
