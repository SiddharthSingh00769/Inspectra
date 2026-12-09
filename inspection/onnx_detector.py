"""Run the bundled YOLO11 ONNX detector on a captured PCB region."""

from ast import literal_eval
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
import onnxruntime as ort


@lru_cache(maxsize=1)
def load_detector(model_path: Path) -> ort.InferenceSession:
    return ort.InferenceSession(str(model_path), providers=["CPUExecutionProvider"])


def detect_region(
    session: ort.InferenceSession,
    image: np.ndarray,
    region_no: int,
    *,
    min_confidence: float = 0.25,
    nms_iou: float = 0.45,
) -> list[dict]:
    """Return detections in pixels of the original region."""
    model_input = session.get_inputs()[0]
    _, _, input_h, input_w = model_input.shape
    names = literal_eval(session.get_modelmeta().custom_metadata_map["names"])

    height, width = image.shape[:2]
    scale = min(input_w / width, input_h / height)
    resized_w = max(1, round(width * scale))
    resized_h = max(1, round(height * scale))
    left = (input_w - resized_w) // 2
    top = (input_h - resized_h) // 2
    resized = cv2.resize(image, (resized_w, resized_h), interpolation=cv2.INTER_LINEAR)
    canvas = np.full((input_h, input_w, 3), 114, dtype=np.uint8)
    canvas[top:top + resized_h, left:left + resized_w] = resized
    rgb = cv2.cvtColor(canvas, cv2.COLOR_BGR2RGB)
    tensor = np.ascontiguousarray(rgb.transpose(2, 0, 1)[None], dtype=np.float32)
    tensor /= 255.0

    output, = session.run(None, {model_input.name: tensor})
    predictions = output[0].T
    scores_by_class = predictions[:, 4:]
    class_ids = scores_by_class.argmax(axis=1)
    scores = scores_by_class.max(axis=1)
    candidates = np.flatnonzero(scores > min_confidence)

    # YOLO exports center coordinates and box dimensions in model-input pixels.
    centers = predictions[candidates, :2]
    sizes = predictions[candidates, 2:4]
    boxes = np.column_stack((centers - sizes / 2, sizes))
    kept = cv2.dnn.NMSBoxesBatched(
        boxes.tolist(), scores[candidates].tolist(), class_ids[candidates].tolist(),
        min_confidence, nms_iou,
    )

    defects = []
    for index in kept:
        x, y, w, h = boxes[index]
        x1, x2 = np.clip((np.array([x, x + w]) - left) * width / resized_w, 0, width)
        y1, y2 = np.clip((np.array([y, y + h]) - top) * height / resized_h, 0, height)
        if x2 <= x1 or y2 <= y1:
            continue
        row = candidates[index]
        defects.append({
            "class": names[int(class_ids[row])],
            "bbox": [float(x1), float(y1), float(x2), float(y2)],
            "confidence": float(scores[row]),
            "source": "AI",
            "region_no": region_no,
        })
    return defects
