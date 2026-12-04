# Person Re-ID model

The shipped `reid-osnet-x0_25-msmt17.onnx` is **OSNet x0.25 trained on MSMT17 combineall**, published by Kaiyang Zhou. The [author's model card](https://huggingface.co/kaiyangzhou/osnet) identifies the Re-ID checkpoint and declares MIT; the [upstream license notice](reid.LICENSE.txt) is included. Dataset images are not distributed here.

The original checkpoint is retained as `reid-osnet-x0_25-msmt17.pth`. The [deployment manifest](reid-osnet-x0_25-msmt17.json) is the maintained source for asset fingerprints, pinned upstream revisions, export versions and tensor/preprocessing settings.

## Deployment

The [official model zoo](https://kaiyangzhou.github.io/deep-person-reid/MODEL_ZOO) and pinned [official feature extractor](https://github.com/KaiyangZhou/deep-person-reid/blob/f8cd150fdf77e8d9e1ed143b7f308c2c609ded50/torchreid/utils/feature_extractor.py) are the upstream deployment references. Tensor dimensions, resize, color and normalization settings are maintained in the deployment manifest rather than repeated here.

[OnnxEmbeddingModel](../model.py), owned by the `reid_model` node, validates the manifest and tensors and owns preprocessing and the CPU ONNX Runtime session. [PersonFeatureEncoder](../encoder.py) implements the `onnx_reid` logic's crop selection and batching; invalid crops or output rows produce no embedding.

Source/group state and model ownership follow the [runtime contract](../../../docs/skills/mrt-development/references/runtime-lifecycle.md). The model signature includes weights and preprocessing, so galleries cannot mix incompatible feature spaces.

## Reproducing the export

Run from the project root with the service's project virtualenv:

```powershell
backend/.venv/Scripts/python.exe -m nodes.onnx_reid.export_osnet --checkpoint nodes/onnx_reid/resources/reid-osnet-x0_25-msmt17.pth --output nodes/onnx_reid/resources/reid-osnet-x0_25-msmt17.onnx --config nodes/onnx_reid/resources/reid-osnet-x0_25-msmt17.json
```

The [exporter](../export_osnet.py) verifies the checkpoint and architecture fingerprints, loads tensors strictly, exports an eval-mode ONNX graph with dynamic batch size, and compares ONNX Runtime against PyTorch. It requires `torch` and `onnx` in the same project virtualenv. Normal Re-ID inference uses `numpy`, `Pillow` and `onnxruntime`; it does not import Torchreid or PyTorch.

Numerical/model operation is covered by tests; cross-camera matching accuracy and domain transfer to MRT footage remain unvalidated. Similar clothing, occlusion, lighting and camera color differences can cause false or missed matches. Embeddings do not confirm a person's real identity. Data retention follows the runtime contract.
