# Inspectra sequential inspection simulator

This is a separate Python client that simulates PCB arrivals by sending local
images to an **existing Inspectra backend**. It does not inspect images itself,
use AWS credentials, publish MQTT messages, or require a local dashboard.
The backend still performs identification, comparison, decisions, storage and
any existing MQTT publishing.

The `sim/` directory elsewhere in the repository is an image-generation tool
for evaluation. It is not this HTTP client and is not required to run it.

## Folder layout

```text
simulator/
  simulator.py           # command-line client
  registration.example.csv      # golden-reference CSV template
  inspection_queue.example.csv  # inspection CSV template
  registration.csv              # local golden-reference input (ignored by Git)
  inspection_queue.csv          # local photo queue input (ignored by Git)
  .env.example           # optional settings template
  requirements.txt       # requests and Pillow
  golden_images/         # put reference images here
  inspection_images/     # put incoming PCB images here
  tests/                 # mocked and local fake-server tests
```

The two image directories are ignored by Git, except for their `.gitkeep`
files. The working `registration.csv` and `inspection_queue.csv` are also
ignored, so personal input lists are not accidentally committed. The example
CSV templates are versioned. Keep large datasets, secrets and private
configuration out of Git, including when using custom image or CSV paths.

## 1. Install on Windows

Python 3.10 or later is required. From PowerShell, starting in the repository:

```powershell
cd .\simulator
py -3.11 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

If the two working CSV files do not already exist, create them from the
templates. These commands do not overwrite existing input lists:

```powershell
if (-not (Test-Path .\registration.csv)) { Copy-Item .\registration.example.csv .\registration.csv }
if (-not (Test-Path .\inspection_queue.csv)) { Copy-Item .\inspection_queue.example.csv .\inspection_queue.csv }
```

If Python 3.11 is not installed, use another installed Python version 3.10 or
later, for example `py -3.12 -m venv .venv`. `requests` sends HTTP requests;
Pillow checks image contents and catches unreadable files before submission.
Neither the vision libraries nor AWS packages are needed on the simulator
laptop. The commands below assume the current directory is `simulator`.

## 2. Choose the backend

To use a backend running on the same computer, the default is
`http://localhost:8000`. To use an EC2-hosted Inspectra site, replace the
placeholder with the public site URL or hostname:

```powershell
$env:INSPECTRA_BASE_URL = "http://YOUR_EC2_PUBLIC_HOST"
```

Alternatively copy the template and edit `.env` in a text editor:

```powershell
Copy-Item .env.example .env
notepad .env
```

Environment variables override `.env`; command-line options override both.
The `.env` file is read from the simulator directory. It uses simple
`NAME=value` lines and does not need `python-dotenv`.

| Setting | Default | Meaning |
| --- | --- | --- |
| `INSPECTRA_BASE_URL` | `http://localhost:8000` | Backend base URL; the EC2 reverse proxy can serve the same API paths. |
| `REQUEST_TIMEOUT_SECONDS` | `120` | Timeout for each HTTP request. |
| `INSPECTION_TIMEOUT_SECONDS` | `300` | Overall time allowed for one submission and its subsequent status polling. |
| `POLL_INTERVAL_SECONDS` | `2` | Delay between safe status reads. |
| `DEFAULT_DELAY_SECONDS` | `3` | Delay used when an inspection row leaves `delay_seconds` blank. |

Use `--base-url` to override the configured URL for one run, for example:

```powershell
.\.venv\Scripts\python.exe simulator.py --inspect --base-url http://YOUR_EC2_PUBLIC_HOST
```

HTTPS is supported with normal certificate verification; verification is not
disabled. The simulator does not configure authentication or change the
existing deployment. Use only data appropriate for the target site's access
settings. No AWS keys are needed on the laptop.

## 3. Prepare and register golden references

Put each reference image in `golden_images/`, then edit `registration.csv`:

```csv
board_type,width_mm,height_mm,image,description
Control Board,60,40,control.png,Optional description
Sensor Board,40,30,sensor.png,
```

- `board_type` is the registered board name for a new design. Width and height
  are positive millimetres. `description` is optional, at most 500 characters.
- `image` is a file name or path relative to `golden_images/`; an absolute
  local file path also works. Use JPG/JPEG, PNG or WEBP, at most 15 MiB for the
  current default backend. The image must decode successfully. The backend
  performs its own board, dimensions, resolution and reference checks.
- The example CSV templates contain headers only. Add your own rows and images
  to the working CSVs before running; no board-image dataset is included.

Validate without any HTTP requests:

```powershell
.\.venv\Scripts\python.exe simulator.py --register --dry-run
```

Register using the configured backend:

```powershell
.\.venv\Scripts\python.exe simulator.py --register
```

The client reads cloud-backed registered boards and calls the existing golden
analysis endpoint before registration. It prints the actual backend-assigned
`PCB-...` ID. If the analysis reports a likely existing design, the client
stops that row rather than creating a likely duplicate. Inspect the registered
boards and their golden references in the dashboard before deciding what to do.

**Safe handling of existing names:** the backend does not expose a source-image
hash, so a matching name and dimensions cannot prove that the reference image
is the same. If the CSV contains an existing *name*, the default is to stop
that row with an explanation; it does not silently overwrite or create a
duplicate. After personally verifying that it is the intended board, use
`--reuse-existing` to reuse a uniquely named board with matching dimensions and
a whole-board golden reference. Alternatively put its exact existing backend
board ID in `board_type` to explicitly select that record. The image supplied
in the CSV is still checked locally; the backend does not compare its source
hash in either reuse case. Ambiguous names, different dimensions, missing
golden references and likely duplicate designs are not silently overridden.
The backend does not provide an atomic, image-based uniqueness guarantee, so
two registration clients running concurrently could still race. Avoid running
multiple registration batches at the same time, and review the results.

```powershell
.\.venv\Scripts\python.exe simulator.py --register --reuse-existing
```

## 4. Prepare the inspection queue

Put the incoming board photos in `inspection_images/` and edit
`inspection_queue.csv`:

```csv
pcb_id,image,board_type,delay_seconds
P001,board1.png,AUTO,3
P002,board2.png,Control Board,3
P003,board3.png,PCB-0001,5
```

- `pcb_id` is a unique simulator-side label. The backend has no field for this
  label in the photo endpoint, so it is printed by the simulator but is not
  stored as the backend's PCB, identification, or inspection ID. Record the
  printed mapping to `INS-...` if you need to find that result in History.
- `image` is relative to `inspection_images/`, or an absolute local path.
- `AUTO` sends no selected board ID, so the **existing backend** identifies
  the PCB. `UNKNOWN` or `UNCERTAIN` is reported without choosing a random
  board. An existing board name or exact board ID uses the existing manual
  selection field; names must be unique and have a whole-board golden image.
- `delay_seconds` is the non-negative time after this row reaches a terminal
  result and before the next valid PCB is submitted. Leave it blank to use
  `DEFAULT_DELAY_SECONDS`; use `--delay` to override all rows.

Validate local paths and CSV values without contacting the backend:

```powershell
.\.venv\Scripts\python.exe simulator.py --inspect --dry-run
```

Start the queue:

```powershell
.\.venv\Scripts\python.exe simulator.py --inspect
```

Register first and inspect only if the registration phase succeeds:

```powershell
.\.venv\Scripts\python.exe simulator.py --all
```

Useful options:

```powershell
# A different CSV; relative image names still use --inspection-dir.
.\.venv\Scripts\python.exe simulator.py --inspect --queue .\custom_queue.csv

# Images and CSVs can be kept elsewhere on the laptop.
.\.venv\Scripts\python.exe simulator.py --inspect --queue C:\Demo\queue.csv --inspection-dir C:\Demo\images
.\.venv\Scripts\python.exe simulator.py --register --registration C:\Demo\registration.csv --golden-dir C:\Demo\goldens

# Override all inter-PCB delays, or individual timeouts.
.\.venv\Scripts\python.exe simulator.py --inspect --delay 5 --poll-interval 1 --inspection-timeout 300

# Continue after known recoverable failures, not unknown operation states.
.\.venv\Scripts\python.exe simulator.py --inspect --continue-on-error
```

Run `python simulator.py --help` using the simulator's Python for all options.
Changes to CSVs or local images do not require an EC2 deployment. Use the
latest CSV on each new run; the simulator does not watch a CSV while running.

## How sequencing and errors work

The entire selected CSV is checked locally before submissions. Explicit board
types are checked against the cloud-backed board list before photo submissions.
By default, an input or recoverable execution error stops the run; with
`--continue-on-error`, valid independent rows may continue. In `--all`, any
failed registration stops the inspection phase. Registrations that already
succeeded are not rolled back by the simulator.

For each inspection, the client sends one photo, prints the returned
identification and inspection IDs, then polls the actual inspection ID. It
waits for `done` with an annotated-image upload outcome (`uploaded` or
`failed`), or for inspection `error`, before moving on. A failed image upload
is reported separately, causes a nonzero exit, and stops the queue by default;
`--continue-on-error` allows the next row after this known terminal failure.
The existing backend may retry the upload. `PASS`, `FAIL` and
`REVIEW` are completed inspection decisions, not simulator crashes; a defective
board does not by itself stop the queue. The backend can emit its normal MQTT
message; the client does not emit another one.

If a photo POST times out, the server may already have accepted it. The client
**does not retry it** and stops the queue even with `--continue-on-error`.
The same conservative rule applies to ambiguous registration outcomes, missing
required response IDs, unknown states and an inspection timeout. Check the
dashboard and backend before starting another run. The photo POST includes a
printed-on-error progress token that can sometimes be checked using
`GET /photo-progress/{token}`; a missing token or ID does not prove the server
did nothing. Status GETs are safe to retry within the inspection deadline.

Press **Ctrl+C** to stop. A previously submitted operation may continue on the
backend; inspect its ID and status before rerunning. The client never deletes
records, cancels a physical machine, or claims a timeout is a cancellation.
The terminal summary distinguishes completed PASS/FAIL/REVIEW, unidentified,
execution errors, image-upload failures and rows not processed. Backend timing is printed only when
the API supplies it; total client time also includes uploads and delays.
The process returns zero when all requested work succeeds without unidentified
rows, execution errors or failed image uploads; these conditions return nonzero.
Ctrl+C returns 130. A PCB decision of FAIL alone does not make the run fail.

The inspection deadline is checked between HTTP calls. The HTTP timeout limits
connection and read inactivity; it is not a guaranteed hard wall-clock limit
for every network failure, such as a server that keeps sending data slowly.

The shared Live Monitoring batch counter is best-effort and temporary. The
client uses the existing batch API when available; failure to create the
counter does not submit a PCB or block the inspection workflow. A backend
restart clears this counter. It does not store the simulator's waiting photos
or automatically resume a queue.

## Check results and MQTT

Open the existing dashboard, go to **History**, and search for the `INS-...`
ID printed in the terminal. Open the result for its normal decision and image.
Overview and analytics use their existing refresh behavior. The shared count
may appear in Live Monitoring when the existing batch API was available; the
individual local simulator queue is not copied to other browsers. Legacy
region views or hardware event screens only show data that the normal backend
actually creates; no simulator-only dashboard records are fabricated.

When the existing backend MQTT integration is enabled and connected, inspect
the existing IoT Core MQTT test client or backend's `/iot/messages` endpoint
for the corresponding inspection ID. An inspection completing does not prove
a subscriber received or physically acted on a message. The simulator neither
publishes MQTT messages nor waits for a physical subscriber.

## Development tests

The simulator tests mock backend responses and include a local fake HTTP
server; they do not contact AWS. To run them from the repository root, install
the simulator requirements and `pytest` in the selected test environment, then:

```powershell
python -m pytest simulator/tests -q
python -m pytest backend/tests -q
```

The client has not itself been verified against a real EC2 registration or
inspection as part of its automated tests. Test against a deliberately safe
local backend or obtain appropriate approval before submitting real cloud
records. The actual backend remains responsible for scan plans, storage,
annotation, identification, model inference, MQTT and their existing limits.

This client alone does not provide durable queue recovery, server-side
idempotency or coordination between multiple simulator instances. An uncertain
submission therefore requires an operator to check the backend before retrying.
Before production use, verify the end-to-end workflow with the actual backend
and hardware, use appropriate authentication and HTTPS for the deployment,
and validate the physical sorting and recovery procedures.
