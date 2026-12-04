"""Detection-box geometry and optical flow, independent of inference scheduling."""

import math
from dataclasses import dataclass, replace

import cv2
import numpy as np

from .types import DetectionCompletion, MotionBox


@dataclass(frozen=True)
class MotionGeometry:
    """Project boxes without owning frame history, source clocks or workers."""

    feature_count: int
    min_features: int
    flow_error: float

    def seed(self, completion: DetectionCompletion) -> list[MotionBox]:
        source = completion.source
        height, width = source.source_shape
        gray_height, gray_width = source.gray.shape
        boxes = []
        for item in completion.detections:
            values = tuple(item.bbox)
            if len(values) != 4 or not all(math.isfinite(value) for value in (*values, item.confidence)):
                continue
            bbox = (max(0.0, values[0] * gray_width / width), max(0.0, values[1] * gray_height / height),
                    min(float(gray_width), values[2] * gray_width / width),
                    min(float(gray_height), values[3] * gray_height / height))
            if bbox[2] - bbox[0] < 2 or bbox[3] - bbox[1] < 2:
                continue
            points = self._features(source.gray, bbox)
            # Same-frame detections need no motion estimate. If propagation is
            # later required, warp rejects boxes without enough valid features.
            boxes.append(MotionBox(item.label, item.confidence, bbox, source.timestamp, points))
        return boxes

    def _features(self, gray, bbox):
        left, top = max(0, math.floor(bbox[0])), max(0, math.floor(bbox[1]))
        right, bottom = min(gray.shape[1], math.ceil(bbox[2])), min(gray.shape[0], math.ceil(bbox[3]))
        if right - left < 2 or bottom - top < 2:
            return None
        points = cv2.goodFeaturesToTrack(gray[top:bottom, left:right], maxCorners=self.feature_count,
                                        qualityLevel=0.01, minDistance=3, blockSize=3)
        if points is not None:
            points = points + np.array([[[left, top]]], dtype=np.float32)
        return points

    def warp(self, boxes: list[MotionBox], previous, current) -> list[MotionBox]:
        prepared = []
        for box in boxes:
            points = box.points
            if points is None or len(points) < max(self.min_features, self.feature_count // 2):
                points = self._features(previous, box.bbox)
            if points is not None and len(points) >= self.min_features:
                prepared.append(replace(box, points=points))
        if not prepared:
            return []
        points = np.concatenate([box.points for box in prepared]).astype(np.float32)
        options = dict(winSize=(15, 15), maxLevel=2,
                       criteria=(cv2.TERM_CRITERIA_EPS | cv2.TERM_CRITERIA_COUNT, 20, 0.03))
        try:
            following, valid, _ = cv2.calcOpticalFlowPyrLK(previous, current, points, None, **options)
            if following is None or valid is None:
                return []
            finite_forward = np.isfinite(following).all(axis=(1, 2))
            safe_following = following.copy()
            safe_following[~finite_forward] = points[~finite_forward]
            backward, reverse_valid, _ = cv2.calcOpticalFlowPyrLK(current, previous, safe_following, None, **options)
            if backward is None or reverse_valid is None:
                return []
        except cv2.error:
            return []
        good = (valid.ravel().astype(bool) & reverse_valid.ravel().astype(bool)
                & finite_forward
                & np.isfinite(backward).all(axis=(1, 2))
                & (np.linalg.norm((backward - points).reshape(-1, 2), axis=1) <= self.flow_error))
        height, width = current.shape
        locations = following.reshape(-1, 2)
        good &= ((locations[:, 0] >= 0) & (locations[:, 0] < width)
                 & (locations[:, 1] >= 0) & (locations[:, 1] < height))
        output, offset = [], 0
        for box in prepared:
            count = len(box.points)
            mask = good[offset:offset + count]
            old = points[offset:offset + count].reshape(-1, 2)[mask]
            new = locations[offset:offset + count][mask]
            offset += count
            if len(new) < self.min_features:
                continue
            displacement = new - old
            median = np.median(displacement, axis=0)
            consistent = np.linalg.norm(displacement - median, axis=1) <= max(1.0, self.flow_error * 2)
            if int(consistent.sum()) < self.min_features:
                continue
            movement = np.median(displacement[consistent], axis=0)
            bbox = (max(0.0, box.bbox[0] + float(movement[0])),
                    max(0.0, box.bbox[1] + float(movement[1])),
                    min(float(width), box.bbox[2] + float(movement[0])),
                    min(float(height), box.bbox[3] + float(movement[1])))
            if bbox[2] - bbox[0] >= 2 and bbox[3] - bbox[1] >= 2:
                output.append(replace(box, bbox=bbox, points=new[consistent].reshape(-1, 1, 2)))
        return output
