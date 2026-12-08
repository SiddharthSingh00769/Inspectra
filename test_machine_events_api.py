
import requests

BASE_URL = "http://127.0.0.1:8000/machine-events"

inspection_id = "INS-FOUR-NODES-API-001"

events = [
    {
        "inspection_id": inspection_id,
        "node_id": "conveyor",
        "operation": "conveyor_started",
        "status": "STARTED",
        "details": {"motor_state": "running"}
    },
    {
        "inspection_id": inspection_id,
        "node_id": "camera",
        "operation": "image_captured",
        "status": "SUCCESS",
        "details": {"image": "pcb_001.jpg"}
    },
    {
        "inspection_id": inspection_id,
        "node_id": "tray",
        "operation": "pcb_sorted",
        "status": "SUCCESS",
        "details": {"result": "PASS"}
    },
    {
        "inspection_id": inspection_id,
        "node_id": "input",
        "operation": "pcb_detected",
        "status": "SUCCESS",
        "details": {"sensor": "IR"}
    }
]

# Send events to FastAPI
for event in events:
    response = requests.post(BASE_URL, json=event)

    print(
        event["node_id"],
        response.status_code,
        response.json()
    )

# Retrieve all events
response = requests.get(f"{BASE_URL}/{inspection_id}")

print("\nTotal events:", response.json()["total_events"])

for event in response.json()["events"]:
    print(event["node_id"], "-", event["operation"])
