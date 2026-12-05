"""Export the released RTMDet-m person checkpoint using upstream MMDetection."""

import argparse
import hashlib
from pathlib import Path


def export(checkpoint: Path, output: Path):
    import torch
    from mmdet.models import RTMDet  # noqa: F401 - registers the upstream detector.
    from mmdet.registry import MODELS
    from mmengine.config import Config
    from mmengine.registry import init_default_scope
    from torch import nn

    expected = "235e820939cb2ff33c505441e71f7e9532958c281636a963c6829d100867aed9"
    if hashlib.sha256(checkpoint.read_bytes()).hexdigest() != expected:
        raise ValueError("Checkpoint does not match the upstream RTMDet-m person release")
    weights = torch.load(checkpoint, map_location="cpu", weights_only=True)
    init_default_scope("mmdet")
    config = Config.fromstring(weights["meta"]["cfg"], ".py")
    config.model.backbone.init_cfg = None
    model = MODELS.build(config.model)
    model.load_state_dict(weights["state_dict"], strict=True)

    class DensePersonBoxes(nn.Module):
        def __init__(self, detector):
            super().__init__()
            self.model = detector
            points = detector.bbox_head.prior_generator.grid_priors([(80, 80), (40, 40), (20, 20)], device="cpu")
            self.register_buffer("points", torch.cat(points).unsqueeze(0))

        def forward(self, image):
            logits, distances = self.model.bbox_head(self.model.extract_feat(image))
            scores = torch.cat([x.flatten(2) for x in logits], dim=2).squeeze(1).sigmoid()
            distances = torch.cat([x.flatten(2).transpose(1, 2) for x in distances], dim=1)
            boxes = torch.cat([self.points - distances[:, :, :2], self.points + distances[:, :, 2:]], dim=2)
            return boxes.clamp(0, 640), scores

    with torch.inference_mode():
        torch.onnx.export(DensePersonBoxes(model).eval(), (torch.zeros(1, 3, 640, 640),), str(output),
                          input_names=["image"], output_names=["boxes", "scores"], opset_version=17, dynamo=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    export(args.checkpoint, args.output)
