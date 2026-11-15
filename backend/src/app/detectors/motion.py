"""Run heavy detection asynchronously and align its boxes to each current frame."""

from __future__ import annotations

import math
import time
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import cv2
import numpy as np
from server.types.components import BaseDetector
from server.types.contracts import Detection

from app.types.motion import (
    DetectionCompletion,
    DetectionJob,
    MotionBox,
    MotionFrame,
)


class MotionDetector(BaseDetector):
    """Complete every scheduled detection, or retain latest work when configured.

    Calls advancing the source timeline, including reset/close, belong to one
    caller thread. The worker only returns detections; it never mutates boxes
    or history. Source arrays remain read-only while an inference owns them.
    """

    def __init__(self, detector: BaseDetector, detection_stride: int = 2,
                 history_frames: int = 90, history_seconds: float = 1.5,
                 max_detection_age: float = 1.0, working_width: int = 320,
                 feature_count: int = 24, min_features: int = 4,
                 flow_error: float = 1.5, scene_change_threshold: float = 45,
                 execution_mode: str = "complete", executor=None):
        integer_options = (detection_stride, history_frames, working_width, feature_count, min_features)
        if any(type(value) is not int or value <= 0 for value in integer_options):
            raise ValueError("Motion detector sizes and strides must be positive integers")
        if feature_count < min_features or history_frames < 2:
            raise ValueError("Motion history and feature capacity are too small")
        if execution_mode not in {"complete", "latest"}:
            raise ValueError("Motion execution mode must be complete or latest")
        if any(not math.isfinite(value) or value <= 0 for value in (
                history_seconds, max_detection_age, flow_error, scene_change_threshold)):
            raise ValueError("Motion time and flow limits must be finite and positive")
        self.detector = detector
        self.execution_mode = execution_mode
        self.detection_stride = detection_stride
        self.history_seconds = history_seconds
        self.max_detection_age = max_detection_age
        self.working_width = working_width
        self.feature_count = feature_count
        self.min_features = min_features
        self.flow_error = flow_error
        self.scene_change_threshold = scene_change_threshold
        self._history = deque(maxlen=history_frames)
        self._boxes = []
        self._epoch = 0
        self._sequence = 0
        self._epoch_frames = 0
        self._future = None
        self._pending = None
        self._executor = executor if executor is not None else ThreadPoolExecutor(
            max_workers=1, thread_name_prefix="mrt-detection")
        self._owns_executor = executor is None
        self._closed = False
        self._prepared = False
        self._completed_count = 0
        self._last_milliseconds = None
        self._started = None

    def prepare(self):
        if not self._prepared:
            self.detector.prepare()
            self._prepared = True

    def needs_frame(self, timestamp: float) -> bool:
        return True

    def detect(self, frame) -> list[Detection]:
        return self.detect_at(frame, time.perf_counter())

    def detect_at(self, frame, timestamp: float) -> list[Detection]:
        if self._closed:
            raise RuntimeError("Motion detector is closed")
        if not math.isfinite(timestamp) or timestamp < 0:
            raise ValueError("Source timestamp must be finite and non-negative")
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        if gray.shape[1] > self.working_width:
            height = max(1, round(gray.shape[0] * self.working_width / gray.shape[1]))
            gray = cv2.resize(gray, (self.working_width, height), interpolation=cv2.INTER_AREA)
        shape = tuple(frame.shape[:2])
        previous = self._history[-1] if self._history else None
        if previous is not None and (
                previous.source_shape != shape or previous.gray.shape != gray.shape
                or timestamp <= previous.timestamp or timestamp - previous.timestamp > self.history_seconds
                or float(cv2.absdiff(previous.gray, gray).mean()) > self.scene_change_threshold):
            self.reset()
            previous = None
        self._sequence += 1
        self._epoch_frames += 1
        current = MotionFrame(self._sequence, self._epoch, timestamp, shape, gray)
        self._history.append(current)
        while self._history and timestamp - self._history[0].timestamp > self.history_seconds:
            self._history.popleft()
        if previous is not None:
            self._boxes = self._warp(self._boxes, previous.gray, gray)
        self._boxes = [box for box in self._boxes if timestamp - box.detected_at <= self.max_detection_age]
        self._drain(current)
        if (self._epoch_frames - 1) % self.detection_stride == 0:
            self._pending = DetectionJob(current, frame)
        if self._future is None and self._pending is not None:
            job, self._pending = self._pending, None
            if self._started is None:
                self._started = time.perf_counter()
            self._future = self._executor.submit(self._infer, job)
        self._drain(current, wait=self.execution_mode == "complete")
        height, width = shape
        scale_x, scale_y = width / gray.shape[1], height / gray.shape[0]
        return [Detection(box.label, (box.bbox[0] * scale_x, box.bbox[1] * scale_y,
                                      box.bbox[2] * scale_x, box.bbox[3] * scale_y), box.confidence)
                for box in self._boxes]

    def _infer(self, job: DetectionJob) -> DetectionCompletion:
        started = time.perf_counter()
        detections = tuple(self.detector.detect(job.frame))
        return DetectionCompletion(job.source, detections, (time.perf_counter() - started) * 1000)

    def _drain(self, current: MotionFrame, *, wait=False):
        if self._future is None or (not wait and not self._future.done()):
            return
        try:
            completion = self._future.result()
        finally:
            self._future = None
        self._completed_count += 1
        self._last_milliseconds = completion.milliseconds
        source = completion.source
        if (source.epoch != current.epoch or source.source_shape != current.source_shape
                or not 0 <= current.timestamp - source.timestamp <= self.max_detection_age):
            return
        history = list(self._history)
        position = next((index for index, item in enumerate(history) if item.sequence == source.sequence), None)
        if position is None:
            return
        boxes = self._seed(completion)
        for previous, following in zip(history[position:], history[position + 1:]):
            boxes = self._warp(boxes, previous.gray, following.gray)
            if not boxes:
                break
        self._boxes = boxes

    def _seed(self, completion: DetectionCompletion) -> list[MotionBox]:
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
            # later required, _warp rejects boxes without enough valid features.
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

    def _warp(self, boxes: list[MotionBox], previous, current) -> list[MotionBox]:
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

    def reset(self):
        """Invalidate old scene work without allowing a second inference worker."""
        self._epoch += 1
        self._epoch_frames = 0
        self._history.clear()
        self._boxes = []
        self._pending = None

    def metrics(self) -> dict[str, float | None]:
        elapsed = time.perf_counter() - self._started if self._started is not None else 0
        return {"detector_fps": self._completed_count / elapsed if elapsed > 0 else 0.0,
                "detector_ms": self._last_milliseconds}

    def close(self):
        if self._closed:
            return
        self._closed = True
        self._pending = None
        try:
            if self._future is not None:
                self._future.result()
        finally:
            self._future = None
            self._boxes = []
            self._history.clear()
            try:
                self.detector.close()
            finally:
                if self._owns_executor:
                    self._executor.shutdown(wait=True, cancel_futures=True)
