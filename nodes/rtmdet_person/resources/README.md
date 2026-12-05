# RTMDet-m person

The bundled ONNX graph was exported from OpenMMLab’s 640 × 640, single-class RTMDet-m person detector. The released checkpoint contains the model architecture, all learned parameters and the class `person`. [Upstream model table](https://github.com/open-mmlab/mmpose/tree/main/projects/rtmpose#-pipeline-performance-) · [Original checkpoint](https://download.openmmlab.com/mmpose/v1/projects/rtmpose/rtmdet_m_8xb32-100e_coco-obj365-person-235e8209.pth) · [Upstream person deployment configuration](https://github.com/open-mmlab/mmpose/blob/main/projects/rtmpose/rtmdet/person/rtmdet_m_640-8xb32_coco-person.py)

| Asset | SHA-256 |
| --- | --- |
| Official `rtmdet_m_8xb32-100e_coco-obj365-person-235e8209.pth` | `235e820939cb2ff33c505441e71f7e9532958c281636a963c6829d100867aed9` |
| Shipped `rtmdet-m-person.onnx` | `133502b18617bcfdb8b8e3a2074b592351e9ac31a666a33a36ad2ba21c36641f` |

The graph uses ONNX opset 17. Input `image` is float32 NCHW, shape `[1,3,640,640]`. The provider resizes a BGR image with bilinear interpolation, pads its right and bottom edges with 114 and applies the checkpoint’s channel mean and standard deviation. The exported graph decodes the three feature levels into `boxes` (pixel XYXY on the padded image) and `scores` (person probabilities). The provider applies the configured confidence, the upstream per-level top 1,000 and NMS IoU 0.6, then returns up to 100 boxes in source coordinates.

`device` inherits the workbench device when omitted. Use `cpu`, `cuda`, or `cuda:N` to select a particular device. CUDA requires an ONNX Runtime installation with a working CUDA execution provider.

## Reproducing the conversion

Use a separate export environment with MMDetection 3.3.0, MMEngine 0.10.7 and MMCV 2.1.0. The shipped file was exported using PyTorch 2.14.1 CPU and ONNX 1.23.2. The script verifies the source digest and loads every checkpoint parameter with strict matching. It uses the upstream backbone, neck, head and prior generator. The only added network operations flatten the outputs, apply sigmoid, and convert distances around each prior to input-space box corners.

```powershell
python nodes/rtmdet_person/export_onnx.py --checkpoint rtmdet_m_8xb32-100e_coco-obj365-person-235e8209.pth --output rtmdet-m-person.onnx
```

OpenMMLab publishes the MMDetection and MMPose projects under Apache 2.0. [MMDetection license](https://github.com/open-mmlab/mmdetection/blob/v3.3.0/LICENSE) · [MMPose license](https://github.com/open-mmlab/mmpose/blob/main/LICENSE) · [Included license](OpenMMLab-LICENSE.txt)
