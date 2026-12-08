
from datetime import datetime, timezone
from uuid import uuid4

from backend.aws.dynamodb_client import (
    save_machine_event,
    get_inspection_events,
    get_node_events
)

# Use a fresh inspection ID for every test run
inspection_id = f"INS-FOUR-NODES-{uuid4().hex[:8].upper()}"

# Four Inspectra machine nodes
nodes = [
    {
        "node_id": "conveyor",
        "operation": "conveyor_started",
        "details": {"motor_state": "running"}
    },
    {
        "node_id": "camera",
        "operation": "image_capture_completed",
        "details": {"image_name": "pcb_test_001.jpg"}
    },
    {
        "node_id": "tray",
        "operation": "pass_tray_ready",
        "details": {"tray_status": "ready"}
    },
    {
        "node_id": "input",
        "operation": "pcb_data_received",
        "details": {"board_id": "PCB-TEST-001"}
    }
]

try:
    print("Inspection ID:", inspection_id)

    # Save one event for each node
    for node in nodes:
        event = {
            "inspection_id": inspection_id,
            "event_id": str(uuid4()),
            "node_id": node["node_id"],
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "operation": node["operation"],
            "status": "SUCCESS",
            "details": node["details"]
        }

        saved = save_machine_event(event)
        print(f'{node["node_id"]} event saved: {saved}')

    # Retrieve all events
    events = get_inspection_events(inspection_id)

    print("\nTotal events retrieved:", len(events))

    # Verify each node separately
    print("\nNode-wise verification:")

    for node in nodes:
        node_id = node["node_id"]
        node_events = get_node_events(inspection_id, node_id)

        print(f"{node_id}: {len(node_events)} event(s)")

    # Final validation
    if len(events) == 4 and all(
        len(get_node_events(inspection_id, node["node_id"])) == 1
        for node in nodes
    ):
        print("\nSUCCESS: All four nodes are working!")
    else:
        print("\nFAILED: Some node events are missing.")

except Exception as error:
    print("\nTEST FAILED:", error)
