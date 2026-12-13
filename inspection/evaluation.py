"""
Detection metrics for Inspectra (M3): per-class precision and recall,
a confusion matrix, and board-level rates.

Works for any detector that reports boxes on the board in mm:
- OpenCV, whose candidates are all class "visual_difference";
- the AI model, whose detections carry one of the six defect classes.

A prediction matches a ground-truth defect when their boxes touch,
allowing `tolerance_mm` of slack (camera repeatability and box
rounding). Used by sim/batch_runner.py and inspection/evaluate.py.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

DEFECT_CLASSES = [
    "open",
    "short",
    "mousebite",
    "spur",
    "spurious_copper",
    "missing_hole",
    "pin_hole",
]

CV_CLASS = "visual_difference"

# Row / column names for what has no counterpart.
BACKGROUND = "background"  # a prediction where there is no defect
MISSED = "missed"  # a defect no prediction landed on

MATCH_TOLERANCE_MM = 0.3


def boxes_touch(a, b, tolerance: float = MATCH_TOLERANCE_MM) -> bool:
    """[x1, y1, x2, y2] boxes overlap, or are within `tolerance` of it."""

    return not (
        a[2] + tolerance < b[0]
        or b[2] + tolerance < a[0]
        or a[3] + tolerance < b[1]
        or b[3] + tolerance < a[1]
    )


def _overlap_area(a, b) -> float:
    width = min(a[2], b[2]) - max(a[0], b[0])
    height = min(a[3], b[3]) - max(a[1], b[1])
    return max(0.0, width) * max(0.0, height)


@dataclass
class BoardMatch:
    """How one board's predictions line up with its ground truth."""

    # For each ground-truth defect: the predicted class that covers it,
    # or MISSED.
    truth_to_prediction: list[tuple[str, str]] = field(default_factory=list)
    # Classes of predictions that touch no ground-truth defect.
    false_positives: list[str] = field(default_factory=list)
    # Number of predictions that touch at least one defect.
    true_positive_predictions: int = 0


def match_board(
    ground_truth: list[dict],
    predictions: list[dict],
    tolerance: float = MATCH_TOLERANCE_MM,
) -> BoardMatch:
    """
    Matches predictions to ground-truth defects on one board.

    Each item needs "class" and "bbox_mm". A defect is credited to the
    touching prediction with the largest overlap (any touching one when
    none overlaps). A prediction may cover several defects, and several
    predictions may cover one defect: counting is per defect for recall
    and per prediction for precision, as for a reviewer.
    """

    result = BoardMatch()

    for truth in ground_truth:
        touching = [
            prediction
            for prediction in predictions
            if boxes_touch(truth["bbox_mm"], prediction["bbox_mm"], tolerance)
        ]

        if touching:
            best = max(
                touching,
                key=lambda p: _overlap_area(truth["bbox_mm"], p["bbox_mm"]),
            )
            result.truth_to_prediction.append((truth["class"], best["class"]))
        else:
            result.truth_to_prediction.append((truth["class"], MISSED))

    for prediction in predictions:
        if any(
            boxes_touch(truth["bbox_mm"], prediction["bbox_mm"], tolerance)
            for truth in ground_truth
        ):
            result.true_positive_predictions += 1
        else:
            result.false_positives.append(prediction["class"])

    return result


def _rate(numerator: int, denominator: int) -> float | None:
    return round(numerator / denominator * 100, 2) if denominator else None


def summarize(
    boards: list[dict],
    tolerance: float = MATCH_TOLERANCE_MM,
) -> dict:
    """
    Metrics over many boards. Each board is
        {"ground_truth": [...], "predictions": [...]}
    with "class" and "bbox_mm" on every item.

    Returns:
        recall_by_class      found / total per true class
        precision_by_class   correct / total per predicted class
                             (a prediction is "correct" when it lands on
                             a defect; for the AI the class must match too)
        confusion_matrix     rows: true class or "background",
                             columns: predicted class or "missed"
        overall              recall, precision, F1, board rates
    """

    matches = [
        match_board(board["ground_truth"], board["predictions"], tolerance)
        for board in boards
    ]

    confusion: Counter[tuple[str, str]] = Counter()

    for match in matches:
        confusion.update(match.truth_to_prediction)
        confusion.update((BACKGROUND, cls) for cls in match.false_positives)

    true_classes = sorted({truth for truth, _ in confusion if truth != BACKGROUND},
                          key=_class_order) + [BACKGROUND]
    predicted_classes = sorted({pred for _, pred in confusion if pred != MISSED},
                               key=_class_order) + [MISSED]

    recall_by_class = {}

    for name in true_classes[:-1]:
        total = sum(confusion[(name, pred)] for pred in predicted_classes)
        # CV has no class: landing on the defect is enough.
        found = sum(
            count
            for (truth, pred), count in confusion.items()
            if truth == name and pred in (name, CV_CLASS)
        )
        recall_by_class[name] = {
            "found": found,
            "total": total,
            "recall_percent": _rate(found, total),
            # Found but given another class (AI only).
            "wrong_class": sum(
                count
                for (truth, pred), count in confusion.items()
                if truth == name and pred not in (name, CV_CLASS, MISSED)
            ),
        }

    total_predictions = sum(
        len(board["predictions"]) for board in boards
    )
    correct_predictions = sum(m.true_positive_predictions for m in matches)

    precision_by_class = {}

    for name in predicted_classes[:-1]:
        predicted = sum(
            len([p for p in board["predictions"] if p["class"] == name])
            for board in boards
        )
        false_alarms = confusion[(BACKGROUND, name)]
        # For AI classes, landing on a defect of another class is wrong too.
        wrong_class = (
            0 if name == CV_CLASS
            else sum(
                count
                for (truth, pred), count in confusion.items()
                if pred == name and truth not in (name, BACKGROUND)
            )
        )
        correct = max(0, predicted - false_alarms - wrong_class)
        precision_by_class[name] = {
            "correct": correct,
            "predicted": predicted,
            "false_alarms": false_alarms,
            "precision_percent": _rate(correct, predicted),
        }

    total_defects = sum(len(board["ground_truth"]) for board in boards)
    found_defects = sum(item["found"] for item in recall_by_class.values())

    recall = found_defects / total_defects if total_defects else None
    precision = (
        correct_predictions / total_predictions if total_predictions else None
    )
    f1 = (
        2 * precision * recall / (precision + recall)
        if recall and precision
        else None
    )

    defective = [b for b in boards if b["ground_truth"]]
    clean = [b for b in boards if not b["ground_truth"]]

    return {
        "overall": {
            "boards": len(boards),
            "defective_boards": len(defective),
            "clean_boards": len(clean),
            "defects": total_defects,
            "predictions": total_predictions,
            "recall_percent": None if recall is None else round(recall * 100, 2),
            "precision_percent": None if precision is None else round(precision * 100, 2),
            "f1_percent": None if f1 is None else round(f1 * 100, 2),
            # A defective board where at least one defect was found.
            "board_detection_rate_percent": _rate(
                sum(
                    any(pred != MISSED for _, pred in m.truth_to_prediction)
                    for m, b in zip(matches, boards)
                    if b["ground_truth"]
                ),
                len(defective),
            ),
            # A clean board with any prediction on it.
            "board_false_alarm_rate_percent": _rate(
                sum(bool(b["predictions"]) for b in clean), len(clean)
            ),
            "false_alarms_per_board": (
                round(sum(len(m.false_positives) for m in matches) / len(boards), 3)
                if boards else None
            ),
        },
        "recall_by_class": recall_by_class,
        "precision_by_class": precision_by_class,
        "confusion_matrix": {
            "rows": true_classes,
            "columns": predicted_classes,
            "counts": [
                [confusion[(truth, pred)] for pred in predicted_classes]
                for truth in true_classes
            ],
        },
    }


def _class_order(name: str) -> tuple[int, str]:
    order = DEFECT_CLASSES + [CV_CLASS]
    return (order.index(name) if name in order else len(order), name)


def format_confusion_matrix(matrix: dict) -> str:
    """The confusion matrix as a plain-text table."""

    columns = matrix["columns"]
    width = max(10, *(len(c) for c in columns)) + 1
    label_width = max(len(r) for r in matrix["rows"]) + 2

    lines = [
        "true \\ predicted".ljust(label_width)
        + "".join(c.rjust(width) for c in columns)
    ]

    for row, counts in zip(matrix["rows"], matrix["counts"]):
        lines.append(
            row.ljust(label_width) + "".join(str(n).rjust(width) for n in counts)
        )

    return "\n".join(lines)
