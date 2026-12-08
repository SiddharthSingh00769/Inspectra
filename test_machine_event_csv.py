
import csv
from pathlib import Path

from backend.services.machine_event_csv import generate_node_csvs


INSPECTION_ID = "INS-FOUR-NODES-API-001"

# Generate the four CSV files
generated_files = generate_node_csvs(INSPECTION_ID)

print("\nCSV GENERATION RESULTS\n")

for node_id, file_path in generated_files.items():

    path = Path(file_path)

    print(f"{node_id.upper()} NODE")
    print("File:", path)

    # Read CSV and count saved events
    with open(path, "r", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))

    print("Events:", len(rows))
    print("File exists:", path.exists())
    print("-" * 40)

print("\nAll four CSV files generated successfully!")
