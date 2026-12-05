"""RTMDet input normalization and single-class box decoding."""

import cv2
import numpy as np
from server.nodes import Detection

INPUT_SIZE = 640
MEAN = np.array([103.53, 116.28, 123.675], dtype=np.float32)
STD = np.array([57.375, 57.12, 58.395], dtype=np.float32)


def preprocess(frame):
    if frame.dtype != np.uint8 or frame.ndim != 3 or frame.shape[2] != 3 or not frame.size:
        raise ValueError("RTMDet requires a nonempty BGR uint8 frame")
    height, width = frame.shape[:2]
    ratio = INPUT_SIZE / max(height, width)
    w = max(1, int(width * ratio + 0.5))
    h = max(1, int(height * ratio + 0.5))
    padded = np.full((INPUT_SIZE, INPUT_SIZE, 3), 114, dtype=np.uint8)
    padded[:h, :w] = cv2.resize(frame, (w, h), interpolation=cv2.INTER_LINEAR)
    normalized = (padded.astype(np.float32) - MEAN) / STD
    return np.ascontiguousarray(normalized.transpose(2, 0, 1)[None]), (w / width, h / height)


def decode(boxes, scores, scale, frame_shape, confidence):
    candidates = []
    start = 0
    for side in (80, 40, 20):
        end = start + side * side
        indices = np.flatnonzero(scores[start:end] > confidence) + start
        if indices.size > 1000:
            indices = indices[np.argsort(-scores[indices], kind="stable")[:1000]]
        candidates.extend(indices)
        start = end
    if not candidates:
        return []

    boxes = boxes[candidates].copy()
    scores = scores[candidates]
    boxes[:, 0::2] /= scale[0]
    boxes[:, 1::2] /= scale[1]
    xywh = np.column_stack((boxes[:, :2], boxes[:, 2:] - boxes[:, :2]))
    kept = cv2.dnn.NMSBoxes(xywh.tolist(), scores.tolist(), float(confidence), 0.6)
    height, width = frame_shape[:2]
    detections = []
    for index in np.asarray(kept, dtype=int).reshape(-1)[:100]:
        xyxy = boxes[index].clip(0, [width, height, width, height])
        if xyxy[2] > xyxy[0] and xyxy[3] > xyxy[1]:
            detections.append(Detection("person", tuple(float(v) for v in xyxy), float(scores[index])))
    return detections


def detect(session, frame, confidence):
    image, scale = preprocess(frame)
    boxes, scores = session.run(["boxes", "scores"], {"image": image})
    return decode(boxes[0], scores[0], scale, frame.shape, confidence)
