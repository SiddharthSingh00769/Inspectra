"""
Decision-threshold calibration for Inspectra (M3).

Given scored detections and whether each was a real defect, suggests
the two confidence thresholds in the "decision" section of
config/machine.yaml:

    fail_confidence   at or above: the board FAILs automatically.
                      Chosen as the lowest score whose detections are
                      at least `target_precision` correct, so an
                      automatic reject is almost always right.
    min_confidence    below: the detection is ignored as noise.
                      Chosen as the highest score that still keeps
                      `target_recall` of the real defects, because an
                      ignored real defect is an escape.

Detections between the two fail as suspected defects. Scores
come from `python -m inspection.evaluate --calibrate` today, and from
operator-reviewed boards once those are recorded.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ScoredDetection:
    confidence: float
    is_defect: bool
    defect_class: str = "any"


def curve(
    detections: list[ScoredDetection], steps: int = 20
) -> list[dict]:
    """Precision and recall when only detections >= t are kept."""

    total_defects = sum(d.is_defect for d in detections)
    rows = []

    for index in range(steps + 1):
        threshold = round(index / steps, 4)
        kept = [d for d in detections if d.confidence >= threshold]
        correct = sum(d.is_defect for d in kept)

        rows.append({
            "threshold": threshold,
            "kept": len(kept),
            "precision": round(correct / len(kept), 4) if kept else None,
            "recall": round(correct / total_defects, 4) if total_defects else None,
        })

    return rows


def suggest_thresholds(
    detections: list[ScoredDetection],
    target_precision: float = 0.95,
    target_recall: float = 0.99,
    min_support: int = 5,
    steps: int = 100,
) -> dict:
    """
    Suggested fail_confidence and min_confidence, with the precision and
    recall they give on `detections`. A value is None when no threshold
    reaches its target with at least `min_support` detections kept.
    """

    rows = curve(detections, steps)

    fail = next(
        (
            row for row in rows
            if row["kept"] >= min_support
            and row["precision"] is not None
            and row["precision"] >= target_precision
        ),
        None,
    )

    keep = next(
        (
            row for row in reversed(rows)
            if row["recall"] is not None and row["recall"] >= target_recall
        ),
        None,
    )

    fail_confidence = fail["threshold"] if fail else None
    min_confidence = keep["threshold"] if keep else None

    # The minimum score cannot exceed the confirmation threshold.
    if (
        fail_confidence is not None
        and min_confidence is not None
        and min_confidence > fail_confidence
    ):
        min_confidence = fail_confidence

    return {
        "detections": len(detections),
        "real_defects": sum(d.is_defect for d in detections),
        "target_precision": target_precision,
        "target_recall": target_recall,
        "fail_confidence": fail_confidence,
        "fail_precision": fail["precision"] if fail else None,
        "fail_recall": fail["recall"] if fail else None,
        "min_confidence": min_confidence,
        "min_recall": keep["recall"] if keep else None,
    }


def suggest_by_class(
    detections: list[ScoredDetection], **kwargs
) -> dict[str, dict]:
    """suggest_thresholds() for each defect class separately."""

    classes = sorted({d.defect_class for d in detections})

    return {
        name: suggest_thresholds(
            [d for d in detections if d.defect_class == name], **kwargs
        )
        for name in classes
    }
