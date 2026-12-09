# Persistence: manual test against the real AWS account

The automated tests (`backend/tests/test_persistence.py` and others) use in-memory fakes for DynamoDB and S3 and never call AWS. This procedure checks the same behaviour against the real `Boards` and `Inspections` tables and the `inspectra-pcb-storage-2026` bucket. It **writes test data** to them; use a board name you can recognise (e.g. `MANUAL-TEST`) so the items can be found and removed afterwards.

Region `ap-south-1`, AWS CLI profile `inspectra`. Commands are for Git Bash or PowerShell from the project root.

## 0. Configuration

The backend reads these (defaults in brackets); nothing else is needed:

| Variable | Default |
|---|---|
| `AWS_PROFILE` (or `AWS_ACCESS_KEY_ID` / `AWS_SECRET_ACCESS_KEY`) | – |
| `INSPECTRA_AWS_REGION` | `AWS_REGION`, then `ap-south-1` |
| `INSPECTRA_S3_BUCKET` | `inspectra-pcb-storage-2026` |
| `INSPECTRA_BOARDS_TABLE` | `Boards` |
| `INSPECTRA_INSPECTIONS_TABLE` | `Inspections` |
| `INSPECTRA_MACHINE_EVENTS_TABLE` | `InspectraMachineEvents` |
| `INSPECTRA_IDENTIFICATIONS_TABLE` | `InspectraIdentifications` (optional; memory-only while missing) |
| `INSPECTRA_STORAGE_DIR` | `storage/` (local cache) |
| `INSPECTRA_CORS_ORIGINS` | – (deployed dashboard origin) |

Never put credentials in code or in the repository.

## 1. Start

```bash
export AWS_PROFILE=inspectra
.venv/Scripts/python -m uvicorn backend.main:app --port 8000      # backend
cd dashboard && npm run dev                                      # dashboard, http://localhost:3000
```

Check `GET http://127.0.0.1:8000/health`: `storage.records_loaded` is `true` and `storage.error` is `null`. `storage.memory_only` lists `identification` until `InspectraIdentifications` exists.

## 2. Register a golden PCB

On the dashboard's **PCB Registration** page, register a golden image named `MANUAL-TEST` with its width and height. Note the board ID (e.g. `PCB-0003`).

```bash
aws dynamodb get-item --profile inspectra --region ap-south-1 \
  --table-name Boards --key '{"board_id": {"S": "PCB-0003"}}' \
  --query 'Item.[board_name.S, status.S, registered_from.S, total_regions]'
aws s3 ls --profile inspectra s3://inspectra-pcb-storage-2026/boards/PCB-0003/ --recursive
```

Expect the record, and in S3 `golden/golden.<ext>`, `golden/golden_board.png` and one `references/region_<n>.png` per region.

## 3. Inspect a board

On **Inspect Photos**, inspect a photo of the same design. Note the inspection ID.

```bash
aws dynamodb get-item --profile inspectra --region ap-south-1 \
  --table-name Inspections --key '{"inspection_id": {"S": "INS-XXXXXXXX"}}' \
  --query 'Item.[status.S, decision.S, board_id.S]'
aws s3 ls --profile inspectra s3://inspectra-pcb-storage-2026/inspections/INS-XXXXXXXX/ --recursive
```

Expect `done` and the decision; in S3 the region images (`regions/`), annotated images (`annotated/`), `stitched.png` and the four `*_log.csv` files.

## 4. Restart

Stop the backend completely (Ctrl+C) and start it again. On the dashboard: the board is on the Registration page, the inspection is in History, its result page shows its images.

## 5. Inspect again without re-registering

Inspect another photo of the same design. It must be identified as the board registered in step 2 and inspected against its references.

## 6. Images from S3 when the local copy is gone

Stop the backend, move the local cache away, start it again:

```bash
mv storage storage.bak        # or: Rename-Item storage storage.bak
```

Open the inspection from step 3: its images load (downloaded from S3 into a new `storage/`). Inspect another photo: it works (golden references downloaded on demand). Afterwards `storage/boards/PCB-0003/` exists again. Restore with `rm -rf storage && mv storage.bak storage` if wanted.

## 7. Interrupted inspection

Start an inspection and stop the backend while it shows *inspecting* (only practical with a slow run). After restarting, it is `error` with "Interrupted: the backend stopped while this inspection was being processed…" as its error and is **not** marked done; `POST /inspections/{id}/run` runs it again.

## 8. Clean up

Delete the test data when finished (it is real data in the account):

```bash
aws dynamodb delete-item --profile inspectra --region ap-south-1 --table-name Boards --key '{"board_id": {"S": "PCB-0003"}}'
aws dynamodb delete-item --profile inspectra --region ap-south-1 --table-name Inspections --key '{"inspection_id": {"S": "INS-XXXXXXXX"}}'
aws s3 rm --profile inspectra s3://inspectra-pcb-storage-2026/boards/PCB-0003/ --recursive
aws s3 rm --profile inspectra s3://inspectra-pcb-storage-2026/inspections/INS-XXXXXXXX/ --recursive
```

## Optional: the identifications table

To keep identifications across restarts, create (with approval) a table:

```bash
aws dynamodb create-table --profile inspectra --region ap-south-1 \
  --table-name InspectraIdentifications \
  --attribute-definitions AttributeName=identification_id,AttributeType=S \
  --key-schema AttributeName=identification_id,KeyType=HASH \
  --billing-mode PAY_PER_REQUEST
```

then restart the backend: `GET /health` no longer lists `memory_only`.
