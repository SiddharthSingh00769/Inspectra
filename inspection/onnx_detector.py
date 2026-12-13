"""Run the supplied YOLO11 ONNX model on a complete PCB image."""

from ast import literal_eval
from functools import lru_cache
from hashlib import sha256
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort


# Model class names and the project's existing canonical names. A missing
# drilled hole is not the same defect as the historical pin-hole class.
CLASS_NAMES = {
    "mouse_bite": "mousebite",
    "spur": "spur",
    "missing_hole": "missing_hole",
    "short": "short",
    "open_circuit": "open",
    "spurious_copper": "spurious_copper",
}


@lru_cache(maxsize=1)
def load_detector(model_path: str):
    """Load and validate the model once; a restart loads a replaced file."""
    path = Path(model_path)
    if not path.is_file():
        raise RuntimeError(f"AI model not found: {path}")

    session = ort.InferenceSession(str(path), providers=["CPUExecutionProvider"])
    inputs, outputs = session.get_inputs(), session.get_outputs()
    if len(inputs) != 1 or inputs[0].shape != [1, 3, 640, 640] or inputs[0].type != "tensor(float)":
        raise RuntimeError("AI model must accept one float32 image with shape [1, 3, 640, 640]")
    if len(outputs) != 1 or outputs[0].shape != [1, 10, 8400]:
        raise RuntimeError("AI model must return raw YOLO11 detections with shape [1, 10, 8400]")

    try:
        names = literal_eval(session.get_modelmeta().custom_metadata_map["names"])
        classes = [CLASS_NAMES[names[index]] for index in range(6)]
    except (KeyError, ValueError, SyntaxError, TypeError) as exc:
        raise RuntimeError("AI model class metadata is missing or contains unsupported classes") from exc
    if len(set(classes)) != 6:
        raise RuntimeError("AI model must contain six distinct supported classes")

    digest = sha256(path.read_bytes()).hexdigest()[:12]
    return session, classes, f"{path.name} (sha256:{digest})"


def detect_board(session, classes: list[str], image: np.ndarray, region_no: int,
                 confidence: float = 0.65, nms_iou: float = 0.45) -> list[dict]:
    """Letterbox once, run inference, suppress duplicates and restore image coordinates."""
    if image is None or image.ndim != 3 or image.shape[2] != 3 or not image.size:
        raise ValueError("AI inspection requires a non-empty colour PCB image")
    if not 0 <= confidence <= 1 or not 0 <= nms_iou <= 1:
        raise ValueError("AI confidence and NMS thresholds must be between 0 and 1")

    height, width = image.shape[:2]
    scale = min(640 / width, 640 / height)
    resized_w = max(1, round(width * scale))
    resized_h = max(1, round(height * scale))
    left, top = (640 - resized_w) // 2, (640 - resized_h) // 2
    canvas = np.full((640, 640, 3), 114, dtype=np.uint8)
    canvas[top:top + resized_h, left:left + resized_w] = cv2.resize(image, (resized_w, resized_h))
    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32) / 255.0

    output = session.run(None, {session.get_inputs()[0].name: tensor})
    if len(output) != 1 or output[0].shape != (1, 10, 8400):
        raise RuntimeError("AI model returned an unexpected detection shape")
    predictions = output[0][0].T
    class_ids = np.argmax(predictions[:, 4:], axis=1)
    scores = predictions[np.arange(len(predictions)), class_ids + 4]
    valid = np.isfinite(predictions).all(axis=1) & (scores >= confidence) & (scores <= 1)
    predictions, class_ids, scores = predictions[valid], class_ids[valid], scores[valid]
    if not len(predictions):
        return []

    x1 = np.clip((predictions[:, 0] - predictions[:, 2] / 2 - left) * width / resized_w, 0, width)
    y1 = np.clip((predictions[:, 1] - predictions[:, 3] / 2 - top) * height / resized_h, 0, height)
    x2 = np.clip((predictions[:, 0] + predictions[:, 2] / 2 - left) * width / resized_w, 0, width)
    y2 = np.clip((predictions[:, 1] + predictions[:, 3] / 2 - top) * height / resized_h, 0, height)
    valid_box = (x2 > x1) & (y2 > y1)
    x1, y1, x2, y2 = x1[valid_box], y1[valid_box], x2[valid_box], y2[valid_box]
    class_ids, scores = class_ids[valid_box], scores[valid_box]
    if not len(scores):
        return []

    boxes = np.column_stack((x1, y1, x2 - x1, y2 - y1))
    kept = cv2.dnn.NMSBoxesBatched(
        boxes.tolist(), scores.tolist(), class_ids.tolist(), 0.0, nms_iou,
    )
    return [
        {"class": classes[int(class_ids[i])], "bbox": [float(x1[i]), float(y1[i]), float(x2[i]), float(y2[i])],
         "confidence": round(float(scores[i]), 6), "source": "AI", "region_no": region_no}
        for i in np.asarray(kept).reshape(-1)
    ]
