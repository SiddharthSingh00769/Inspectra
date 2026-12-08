
from typing import Literal, Optional

from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field

from backend.aws.dynamodb_client import (
    save_machine_event,
    get_inspection_events,
    get_node_events
)
from backend.services.machine_event_recorder import build_event

router = APIRouter(
    prefix="/machine-events",
    tags=["Machine Events"]
)


# Request format for incoming machine events
class MachineEventCreate(BaseModel):
    inspection_id: str = Field(min_length=1, max_length=128)
    node_id: Literal["conveyor", "camera", "tray", "input"]
    operation: str = Field(min_length=1, max_length=100)
    status: Literal["STARTED", "SUCCESS", "FAILED"]
    details: dict = Field(default_factory=dict)


# POST: Receive and save a machine event
@router.post("", status_code=201)
def create_machine_event(event: MachineEventCreate):
    """
    Saves an event sent by a machine node or tool. The backend records its
    own workflow events itself; this endpoint is for anything else. The
    event_id and timestamp (UTC) are set here, as for backend events.
    """

    event_data = build_event(
        event.inspection_id,
        event.node_id,
        event.operation,
        event.status,
        event.details
    )

    try:
        saved = save_machine_event(event_data)

    except ValueError as error:
        raise HTTPException(status_code=422, detail=str(error))

    except RuntimeError as error:
        # DynamoDB unreachable or refused the write: the caller may retry.
        raise HTTPException(status_code=503, detail=str(error))

    if not saved:
        raise HTTPException(
            status_code=409,
            detail="Duplicate machine event"
        )

    return {
        "message": "Machine event saved successfully",
        "event": event_data
    }


# GET: Retrieve all events for an inspection
@router.get("/{inspection_id}")
def get_machine_events(
    inspection_id: str,
    node_id: Optional[
        Literal["conveyor", "camera", "tray", "input"]
    ] = Query(default=None)
):

    try:
        if node_id:
            events = get_node_events(inspection_id, node_id)
        else:
            events = get_inspection_events(inspection_id)

    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error))

    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error))

    return {
        "inspection_id": inspection_id,
        "node_id": node_id,
        "total_events": len(events),
        "events": events
    }
