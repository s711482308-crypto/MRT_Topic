"""Image transforms, ONNX session compatibility and action clip computation."""

from pathlib import Path
from typing import Callable

import cv2
import numpy as np
from server.utils.geometry import area, intersection

from .types import ActionClip, ActionPrediction, ActionRoI

RECENT_ROI_SAMPLES = 3
MOVED_ROI_MAX_IOU = .5
NEAR_ACTOR_WIDTHS = 1.5
MIN_CONTACT_OVERLAP = .15


def prepare_frame(frame, prep: dict):
    """Return a normalized CHW sample and its matching RoI geometry."""
    height, width = frame.shape[:2]
    if prep["resize_mode"] == "short_side":
        ratio = prep["resize_size"] / min(width, height)
        new_width, new_height = round(width * ratio), round(height * ratio)
    else:
        new_width, new_height = prep["resize_size"]
    image = cv2.resize(frame, (new_width, new_height), interpolation=cv2.INTER_LINEAR)
    left = top = 0
    crop = prep.get("center_crop_size")
    if crop:
        crop_width, crop_height = crop
        if crop_width > new_width or crop_height > new_height:
            raise ValueError("crop_exceeds_resized_frame")
        left, top = (new_width - crop_width) // 2, (new_height - crop_height) // 2
        image = image[top:top + crop_height, left:left + crop_width]
    if prep["color_order"] == "RGB":
        image = image[:, :, ::-1]
    image = image.transpose(2, 0, 1).astype(np.float32, order="C") * prep["input_scale"]
    image -= np.asarray(prep["mean"], dtype=np.float32)[:, None, None]
    image /= np.asarray(prep["std"], dtype=np.float32)[:, None, None]
    return image, (new_width / width, new_height / height, left, top)


def create_session(model_path: Path, execution: dict, factory: Callable | None):
    """Create the CPU session only when the owning analyzer requests it."""
    if factory:
        return factory(str(model_path))
    import onnxruntime as ort

    options = ort.SessionOptions()
    options.intra_op_num_threads = execution.get("intra_op_num_threads", 1)
    options.inter_op_num_threads = execution.get("inter_op_num_threads", 1)
    spinning = "1" if execution.get("allow_spinning", False) else "0"
    options.add_session_config_entry("session.intra_op.allow_spinning", spinning)
    options.add_session_config_entry("session.inter_op.allow_spinning", spinning)
    if block_base := execution.get("dynamic_block_base", 0):
        options.add_session_config_entry("session.dynamic_block_base", str(block_base))
    return ort.InferenceSession(str(model_path), options, providers=["CPUExecutionProvider"])


def validate_session(session, contract: dict) -> None:
    """Reject incompatible model tensors before exposing an initialized analyzer."""
    inputs = {item.name: item for item in session.get_inputs()}
    image = inputs[contract["input_name"]]
    rois = inputs[contract["roi_input_name"]]
    output = next(item for item in session.get_outputs() if item.name == contract["output_name"])
    if (image.type != "tensor(float)" or len(image.shape) != 5
            or image.shape[1:3] != [3, contract["clip_frames"]]
            or rois.type != "tensor(float)" or len(rois.shape) != 2 or rois.shape[1] != 5
            or len(output.shape) != 2 or output.shape[1] != contract["output_classes"]):
        raise ValueError("action_model_signature_mismatch")


def reference_rois(frames, reference_index, visible_ids=None, *, recover_missing=False) -> tuple[ActionRoI, ...]:
    """Keep the reference observations and recover visible tracks from real samples."""
    reference_time, _, people, transform = frames[reference_index]
    rois = [ActionRoI(p["id"], reference_time, tuple(p["bbox"]), transform)
            for p in people if visible_ids is None or p["id"] in visible_ids]
    if visible_ids is None or not recover_missing:
        return tuple(rois)

    for track_id in sorted(visible_ids - {roi.track_id for roi in rois}):
        observations = {}
        for timestamp, _, people, transform in reversed(frames):
            person = next((p for p in people if p["id"] == track_id), None)
            if person is None:
                break
            observations[timestamp] = ActionRoI(track_id, timestamp, tuple(person["bbox"]), transform)
        if len(observations) >= 2:
            rois.append(min(observations.values(), key=lambda roi: abs(roi.timestamp - reference_time)))
    return tuple(rois)


def _nearby_actor_ids(track_id, bbox, people):
    x1, y1, x2, y2 = bbox
    for other in people:
        if other["id"] == track_id:
            continue
        left, top, right, bottom = other["bbox"]
        dx = abs(x1 + x2 - left - right) / 2
        dy = abs(y1 + y2 - top - bottom) / 2
        if (dx <= NEAR_ACTOR_WIDTHS * max(x2 - x1, right - left)
                and dy <= .5 * max(y2 - y1, bottom - top)):
            yield other["id"]


def _has_moved(reference, bbox):
    overlap = intersection(reference, bbox)
    union = area(reference) + area(bbox) - overlap
    return union > 0 and overlap < MOVED_ROI_MAX_IOU * union


def _is_low_partner(actor, partner):
    x1, y1, x2, y2 = actor
    left, top, right, bottom = partner
    horizontal_gap = max(x1 - right, left - x2, 0)
    return (horizontal_gap <= .25 * (x2 - x1) and bottom - top <= .65 * (y2 - y1)
            and y1 + .3 * (y2 - y1) <= top <= y2)


def reappeared_low_partner(frames, roi):
    """Check for a newly visible low or partial person next to a relocated track."""
    _, _, people, _ = frames[-1]
    previous_ids = {person["id"] for person in frames[-2][2]}
    actor = next((person for person in people if person["id"] == roi.track_id), None)
    if actor is None or not _has_moved(roi.bbox, actor["bbox"]):
        return False
    return any(person["id"] != roi.track_id and person["id"] not in previous_ids
               and _is_low_partner(actor["bbox"], person["bbox"]) for person in people)


def _recent_rois(frames, source_rois):
    """Compare recent boxes of moving tracks with a nearby interaction partner."""
    candidates = []
    for roi in source_rois:
        recent = {}
        nearby = {}
        for timestamp, _, people, transform in reversed(frames[-RECENT_ROI_SAMPLES:]):
            person = next((person for person in people if person["id"] == roi.track_id), None)
            if timestamp <= roi.timestamp or person is None:
                break
            bbox = tuple(person["bbox"])
            for partner in _nearby_actor_ids(roi.track_id, bbox, people):
                nearby[partner] = nearby.get(partner, 0) + 1
            if _has_moved(roi.bbox, bbox):
                recent.setdefault(bbox, ActionRoI(roi.track_id, timestamp, bbox, transform))
        if len(recent) >= 2 and any(count >= 2 for count in nearby.values()):
            candidates.extend(recent.values())
    return tuple(candidates)


def _contact_partners(track_id, bbox, people):
    for person in people:
        if person["id"] == track_id:
            continue
        other = person["bbox"]
        overlap = intersection(bbox, other)
        if overlap > 0 and overlap >= MIN_CONTACT_OVERLAP * min(area(bbox), area(other)):
            yield person["id"], other, overlap


def early_startup_pairs(frames):
    """Confirm a visible low interaction in two real boxes of a continuous track."""
    recent = list(frames)[-3:]
    boxes = [{p["id"]: tuple(p["bbox"]) for p in row[2] if not p.get("detection_recovered")} for row in recent]
    earlier, newest = recent[-2:]
    people = [p for p in newest[2] if not p.get("detection_recovered")]
    for track_id, current in boxes[-1].items():
        if track_id not in boxes[0] or track_id not in boxes[1] or current == boxes[1][track_id]:
            continue
        if any(_is_low_partner(current, partner) for _, partner, _ in _contact_partners(track_id, current, people)):
            yield (ActionRoI(track_id, newest[0], current, newest[3]),
                   ActionRoI(track_id, earlier[0], boxes[1][track_id], earlier[3]))


def _pair_box(first, second):
    x1, y1, x2, y2 = first
    left, top, right, bottom = second
    return min(x1, left), min(y1, top), max(x2, right), max(y2, bottom)


def early_startup_contact_pairs(frames):
    """Confirm moving contact with early actor and pair observations."""
    first, second, *_, newest = frames
    positions = [{p["id"]: tuple(p["bbox"]) for p in row[2] if not p.get("detection_recovered")} for row in frames]
    continuous = set.intersection(*(set(boxes) for boxes in positions))
    origin, next_boxes, current = positions[0], positions[1], positions[-1]
    for track_id in sorted(continuous):
        box = origin[track_id]
        if not _has_moved(box, current[track_id]):
            continue
        ongoing = {partner_id for partner_id, _, _ in _contact_partners(track_id, current[track_id], newest[2])}
        for partner_id, partner, _ in _contact_partners(track_id, box, first[2]):
            if partner_id not in continuous or partner_id not in ongoing or not _has_moved(partner, current[partner_id]):
                continue
            if not any(identifier == partner_id for identifier, _, _ in
                       _contact_partners(track_id, next_boxes[track_id], second[2])):
                continue
            x1, y1, x2, y2 = box
            width, height = x2 - x1, y2 - y1
            lower = (x1 - .12 * width, y1 + .22 * height, x2 + .12 * width, y2 + .14 * height)
            pair = _pair_box(next_boxes[track_id], next_boxes[partner_id])
            yield ActionRoI(track_id, first[0], lower, first[3]), ActionRoI(track_id, second[0], pair, second[3])
            break


def _upper_body_box(box):
    x1, y1, x2, y2 = box
    width, height = x2 - x1, y2 - y1
    return x1 + .1 * width, y1 + .05 * height, x2 - .1 * width, y1 + .72 * height


def _recovered_pose_rois(frames, source_rois):
    """Restrict scoring of overlapping recovered boxes to repeated actor observations."""
    for roi in source_rois:
        recovered = {}
        for timestamp, _, people, transform in reversed(frames[-RECENT_ROI_SAMPLES:]):
            person = next((p for p in people if p["id"] == roi.track_id and p.get("detection_recovered")), None)
            if person is None:
                break
            bbox = _upper_body_box(person["bbox"])
            recovered.setdefault(bbox, ActionRoI(roi.track_id, timestamp, bbox, transform))
        if len(recovered) >= 2:
            yield from recovered.values()


def fall_recovery_pairs(samples, returning_ids):
    """Use separated observations of the same track before and during a fall."""
    recent = tuple(samples)[-3:]
    previous_time, _, _, transform = recent[0]
    current_time = recent[-1][0]
    boxes = [{p["id"]: tuple(p["bbox"]) for p in sample[2]} for sample in recent]
    for track_id in sorted(returning_ids.intersection(*boxes)):
        earlier, intermediate, current = (by_id[track_id] for by_id in boxes)
        old_width, old_height = earlier[2] - earlier[0], earlier[3] - earlier[1]
        width, height = current[2] - current[0], current[3] - current[1]
        if (old_width > 1.1 * old_height or width < 1.3 * height or height > .8 * old_height
                or intersection(earlier, intermediate) <= 0 or intersection(intermediate, current) <= 0):
            continue
        swept = _pair_box(_pair_box(earlier, intermediate), current)
        if swept == earlier:
            continue
        yield (ActionRoI(track_id, previous_time, earlier, transform),
               ActionRoI(track_id, current_time, swept, transform))


def interaction_fall_pairs(samples, returning_ids):
    """Recheck a recovered fall only after repeated contact with the same partner."""
    for pair in fall_recovery_pairs(samples, returning_ids):
        actor = pair[0].track_id
        previous_partners = set()
        for _, _, people, _ in reversed(tuple(samples)[:-3]):
            box = next((p["bbox"] for p in people if p["id"] == actor and not p.get("detection_recovered")), None)
            if box is None:
                break
            partners = {key for key, _, _ in _contact_partners(actor, box, people)}
            if previous_partners & partners:
                yield pair
                break
            previous_partners.update(partners)


def _contact_rois(frames, source_rois):
    """Use the latest actor box and the pair's box when they still overlap."""
    timestamp, _, people, transform = frames[-1]
    current_boxes = {person["id"]: tuple(person["bbox"]) for person in people}
    samples = {sample_time: actors for sample_time, _, actors, _ in frames}
    for roi in source_rois:
        current = current_boxes.get(roi.track_id)
        if current is None or timestamp <= roi.timestamp or not _has_moved(roi.bbox, current):
            continue
        earlier_partners = {track_id for track_id, _, _ in
                            _contact_partners(roi.track_id, roi.bbox, samples.get(roi.timestamp, ()))}
        partner = max((entry for entry in _contact_partners(roi.track_id, current, people)
                       if entry[0] in earlier_partners), key=lambda entry: entry[2], default=None)
        if partner is None:
            continue
        combined = _pair_box(current, partner[1])
        if combined != current:
            yield (ActionRoI(roi.track_id, timestamp, current, transform),
                   ActionRoI(roi.track_id, timestamp, combined, transform))


def _bootstrap_contact_rois(frames, source_rois):
    """Check real contact just after a repeated first frame shifts the actor."""
    start = frames[0][0]
    latest = frames[-1][2]
    for roi in source_rois:
        actor = next((p for p in latest if p["id"] == roi.track_id), None)
        if roi.timestamp != start or actor is None or not _has_moved(roi.bbox, actor["bbox"]):
            continue
        partners = {track_id for track_id, _, _ in _contact_partners(roi.track_id, actor["bbox"], latest)}
        if not partners:
            continue
        first_contacts = {}
        for timestamp, _, people, transform in frames:
            if timestamp <= start:
                continue
            observed = next((p for p in people if p["id"] == roi.track_id), None)
            if observed is None:
                continue
            box = observed["bbox"]
            for partner_id, partner, _ in _contact_partners(roi.track_id, box, people):
                if partner_id not in partners:
                    continue
                first = first_contacts.get(partner_id)
                if first is not None and timestamp > first.timestamp:
                    torso = _upper_body_box(box)
                    yield ActionRoI(roi.track_id, timestamp, torso, transform), first
                    break
                combined = _pair_box(box, partner)
                if combined != tuple(box):
                    first_contacts[partner_id] = ActionRoI(roi.track_id, timestamp, combined, transform)
            else:
                continue
            break


def infer_clip(clip: ActionClip, config: dict, labels: dict[int, str], run_model: Callable) -> ActionPrediction:
    """Join one immutable clip to model scores through a lazily supplied runner."""
    contract, prep = config["model_contract"], config["preprocessing"]
    reference_index = prep["roi_frame_index"]
    reference_time, image, _, _ = clip.frames[reference_index]
    channels, height, width = image.shape
    patch = contract.get("spatial_patch_size")
    tokens = contract.get("spatial_tokens")
    if patch and tokens and (height // patch) * (width // patch) != tokens:
        raise ValueError("action_spatial_tokens_mismatch")
    inference = config["inference"]
    if clip.recovery_pairs:
        source_rois, contact_rois = zip(*clip.recovery_pairs)
        recent_rois = ()
    else:
        source_rois = clip.rois if clip.rois is not None else reference_rois(clip.frames, reference_index)
        use_contact = inference.get("recent_roi_support") and contract.get("temporal_roi_pool")
        recent_rois = ()
        if use_contact and not clip.edge_padded:
            recovered_rois = tuple(_recovered_pose_rois(clip.frames, source_rois))
            recovered_ids = {roi.track_id for roi in recovered_rois}
            ordinary_rois = _recent_rois(clip.frames, (roi for roi in source_rois if roi.track_id not in recovered_ids))
            recent_rois = (*ordinary_rois, *recovered_rois)
        contact_pairs = _bootstrap_contact_rois if clip.edge_padded else _contact_rois
        contact_rois = (tuple(roi for pair in contact_pairs(clip.frames, source_rois) for roi in pair)
                        if use_contact else ())
    contact_start = len(source_rois) + len(recent_rois)
    confirmation_start = contact_start + len(contact_rois)
    confirmations = tuple(roi for pair in clip.confirmation_pairs for roi in pair)
    rois, observations = [], []
    primary, recent, contact, confirmation = {}, {}, {}, {}
    for index, roi in enumerate((*source_rois, *recent_rois, *contact_rois, *confirmations)):
        sx, sy, left, top = roi.transform
        box = np.asarray(roi.bbox, dtype=np.float32)
        box = box * np.array([sx, sy, sx, sy], dtype=np.float32)
        box -= np.array([left, top, left, top], dtype=np.float32)
        box[0::2] = np.clip(box[0::2], 0, width)
        box[1::2] = np.clip(box[1::2], 0, height)
        if box[2] <= box[0] or box[3] <= box[1]:
            continue
        if index < len(source_rois):
            primary[roi.track_id] = len(observations)
        elif index < contact_start:
            recent.setdefault(roi.track_id, []).append(len(observations))
        elif index < confirmation_start:
            contact.setdefault(roi.track_id, []).append(len(observations))
        else:
            confirmation.setdefault(roi.track_id, []).append(len(observations))
        observations.append(roi)
        rois.append([0, *box.tolist()])
    if not rois:
        return ActionPrediction(reference_time, {})
    images = np.empty((1, channels, len(clip.frames), height, width), dtype=np.float32)
    np.stack([row[1] for row in clip.frames], axis=1, out=images[0])
    logits = np.asarray(run_model([contract["output_name"]], {
        contract["input_name"]: images,
        contract["roi_input_name"]: np.asarray(rois, dtype=np.float32),
    })[0], dtype=np.float32)
    if logits.shape != (len(observations), contract["output_classes"]) or not np.isfinite(logits).all():
        raise ValueError("invalid_action_model_output")
    if inference["activation"] == "sigmoid":
        scores = 1 / (1 + np.exp(-np.clip(logits, -80, 80)))
    else:
        values = np.exp(logits - logits.max(axis=1, keepdims=True))
        scores = values / values.sum(axis=1, keepdims=True)
    predictions = {}
    violence_ids = config["violence_label_ids"]
    threshold = inference["threshold"]
    violence_scores = scores[:, violence_ids].max(axis=1)

    def confirmed_label(first, second):
        # Identical projected boxes pool exactly the same spatiotemporal features.
        if rois[first] == rois[second]:
            return None
        label = max(violence_ids, key=lambda key: min(scores[first, key], scores[second, key]))
        return label if min(scores[first, label], scores[second, label]) >= threshold else None

    for track_id, index in primary.items():
        if clip.recovery_pairs:
            supporting = contact.get(track_id)
            if not supporting:
                continue
            violence_id = confirmed_label(index, supporting[0])
            if violence_id is None:
                continue
        elif float(violence_scores[index]) < threshold:
            supporting = [other for other in recent.get(track_id, ()) if float(violence_scores[other]) >= threshold]
            if len(supporting) >= 2:
                # Rows were collected newest first. Use the latest corroborated observation.
                index = supporting[0]
            elif len(contact.get(track_id, ())) == 2:
                actor, interaction = contact[track_id]
                if any(min(scores[actor, label], scores[interaction, label]) >= threshold
                       for label in violence_ids):
                    index = actor
        if not clip.recovery_pairs:
            violence_id = max(violence_ids, key=lambda key: float(scores[index, key]))
            pair = confirmation.get(track_id, ())
            if scores[index, violence_id] < threshold and len(pair) == 2:
                label = confirmed_label(*pair)
                if label is not None:
                    index, violence_id = pair[0], label
        roi = observations[index]
        violence_score = float(scores[index, violence_id])
        violent = violence_score >= threshold
        # Multilabel heads may score Normal above a triggered Fight. The
        # displayed/event label must still describe the alert we emit.
        selected = violence_id if violent else max(
            labels, key=lambda key: float(scores[index, key]))
        score = float(scores[index, selected])
        predictions[track_id] = dict(
            action_label=labels[selected] if score >= threshold else None,
            action_score=score, violence=violent,
            violence_score=violence_score, action_timestamp=roi.timestamp,
            action_updated_at=clip.timestamp,
        )
    if (clip.early_startup or (clip.recovery_pairs and not clip.edge_padded)) and predictions:
        reference_time = max(person["action_timestamp"] for person in predictions.values())
    return ActionPrediction(reference_time, predictions)
