
import csv
from pathlib import Path

from backend.aws.s3_client import download_file

INSPECTION_ID = "INS-FOUR-NODES-API-001"

NODE_IDS = ["conveyor", "camera", "tray", "input"]

download_dir = Path("storage/s3_download_test")
download_dir.mkdir(parents=True, exist_ok=True)

for node_id in NODE_IDS:

    filename = f"{node_id}_log.csv"

    s3_key = (
        f"inspections/{INSPECTION_ID}/{filename}"
    )

    local_path = download_dir / filename

    try:
        downloaded_path = download_file(
            s3_key,
            str(local_path)
        )

        with open(downloaded_path, "r", encoding="utf-8") as file:
            rows = list(csv.DictReader(file))

        print(f"\n{node_id.upper()} NODE")
        print("Downloaded:", Path(downloaded_path).exists())
        print("Events:", len(rows))
        print("S3 retrieval: SUCCESS")

    except Exception as error:
        print(f"\n{node_id.upper()} NODE FAILED")
        print(type(error).__name__, error)

print("\nS3 DOWNLOAD VERIFICATION COMPLETED")
