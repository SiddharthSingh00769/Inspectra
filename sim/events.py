"""
Event payloads shared by the visual simulator (sim/integrated.py) and
the batch runner (InspectionRunner.inspect_board), so both write the
same records. The envelope itself is backend/event_logger.
"""


def pcb_input_data(meta, identify):
    """
    (input_data, output_data) of a pcb_received event: what was fed in,
    including its source design. With identification on, that design is
    ground truth the machine does not see; only pcb_input carries it.
    """

    registered = meta.get("registered", True)

    input_data = {
        "dataset": meta.get("dataset"),
        "image_path": meta.get("image_path"),
        "source_design_path": meta.get("golden_path"),
        # Only a registered design has a golden reference.
        "golden_path": meta.get("golden_path") if registered else None,
        "width_mm": meta["width_mm"],
        "height_mm": meta["height_mm"],
        "width_px": meta.get("width_px"),
        "height_px": meta.get("height_px"),
    }

    output_data = {
        "sample_id": meta["sample_id"],
        "source_board_id": meta["board_id"],
        "registered": registered,
        "design_told_to_machine": not identify,
        "ground_truth": {
            "expected_decision": meta.get("expected_decision"),
            "is_defective": meta.get("is_defective"),
            "defect_count": meta.get("defect_count"),
        },
    }

    return input_data, output_data


def identification_output(identification, inspection_created):
    """output_data of a pcb_identification_completed event."""

    outcome = identification.get("result") or {}
    boundary = (identification.get("overview") or {}).get("boundary") or {}

    return {
        "identification_status": identification.get("status"),
        "result": outcome.get("result"),
        "identified_board_id": identification.get("board_id"),
        "confidence": outcome.get("confidence"),
        "reasons": outcome.get("reasons") or [],
        "candidates": outcome.get("candidates") or [],
        "measured_width_mm": boundary.get("width_mm"),
        "measured_height_mm": boundary.get("height_mm"),
        "measured_x_start_mm": boundary.get("x_start_mm"),
        "boundary_confidence": boundary.get("confidence"),
        "inspection_created": inspection_created,
        # The overview sweep behind it; a failed sweep is never identified.
        "sweep_status": (identification.get("sweep") or {}).get("status"),
        "sweep_reason": (identification.get("sweep") or {}).get("reason"),
        "sweep_attempts": (identification.get("sweep") or {}).get("attempts"),
        "error": identification.get("error"),
    }


def inspection_output(result):
    """output_data of an inspection_completed event: the backend's own
    result, as returned."""

    return {
        "decision": result["decision"],
        "backend_status": result.get("status"),
        "backend_completed_at": result.get("completed_at"),
        "model_version": result.get("model_version"),
        "ai_defect_count": len(result.get("defects") or []),
        "cv_candidate_count": len(result.get("cv_candidates") or []),
        "review_reasons": result.get("review_reasons") or [],
        "backend_result": result,
    }


def confirmation_output(response, assigned_tray):
    """output_data of a sorting_confirmation_completed event."""

    confirmed = response.get("sorted_tray")

    return {
        "confirmed_tray": confirmed,
        "matches_assigned_tray": confirmed == assigned_tray,
        "backend_decision": response.get("decision"),
        "backend_sorted_at": response.get("sorted_at"),
        "confirmation_response": response,
    }


def error_output(exc, **extra):
    return {"error": str(exc), "error_type": type(exc).__name__, **extra}
