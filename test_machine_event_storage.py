
from backend.services.machine_event_storage import (
    generate_and_upload_machine_logs
)

INSPECTION_ID = "INS-FOUR-NODES-API-001"

try:
    result = generate_and_upload_machine_logs(INSPECTION_ID)

    print("\nS3 UPLOAD RESULTS\n")
    print("Inspection ID:", result["inspection_id"])
    print("Total uploaded files:", result["total_files"])

    for node_id, file_info in result["uploaded_files"].items():
        print(f"\n{node_id.upper()} NODE")
        print("S3 Key:", file_info["s3_key"])
        print("S3 URI:", file_info["s3_uri"])

    print("\nSUCCESS: All four CSV files uploaded to S3!")

except Exception as error:
    print("\nUPLOAD FAILED")
    print(type(error).__name__, "-", error)
