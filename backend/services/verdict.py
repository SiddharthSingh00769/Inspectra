"""Read historical inspection decisions without rewriting the stored records."""


def normalize_verdict(record: dict) -> dict:
    if record.get("decision") != "REVIEW" and "review_reasons" not in record:
        return record

    result = record.copy()
    notes = result.pop("review_reasons", None) or []
    reasons = [reason.replace("Board should be sent for REVIEW.", "Check the board orientation and framing.")
               for reason in result.get("failure_reasons") or notes if reason]
    if result.get("decision") == "REVIEW":
        result["decision"] = "FAIL"
        result["failure_stage"] = result.get("failure_stage") or "comparison"
        result["failure_reason"] = result.get("failure_reason") or (
            reasons[0] if reasons else "The earlier inspection could not confirm a pass."
        )
        if not reasons:
            reasons = [result["failure_reason"]]
    result["failure_reasons"] = reasons
    return result
