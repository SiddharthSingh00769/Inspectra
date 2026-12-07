# Inspectra node events (schema 1.1)

Every machine node records what it does as events in one common format.
The simulator writes them today. Physical nodes (Arduino conveyor,
Raspberry Pi camera, servo tray) are meant to write the same events,
setting only `simulation=False` and their own `device_id`.

- Code: `backend/event_logger/event_schema.py` (`create_event`) and
  `event_service.py` (`EventLogger`, `RunEvents`)
- Audit: `python -m sim audit <run_dir> [--api URL] [--show PCB-001]`

## Run folder

```text
sim/output/runs/<run_id>/       visual simulator (2D, headless, 3D)
sim/output/batches/<run_id>/    batch runner (no conveyor model)
  run.json                      settings and outcome (status RUNNING | COMPLETE |
                                COMPLETE_WITH_ERRORS | ERROR | STOPPED)
  pcb_input.csv                 what was fed in (includes ground truth)
  conveyor_node.csv             conveyor and IR sensor
  camera_node.csv               camera, identification, inspection
  tray_node.csv                 sorter, servo, sorting confirmation
  inspections/  references/  boards/  <sample>/captures  <sample>/overview
```

All four CSVs are created with their header when the run starts. A node
with no events has an empty file, never a missing one.

## Columns

| Column | Meaning |
|---|---|
| `timestamp` | ISO-8601 in IST (`+05:30`), to the millisecond: when the event was recorded |
| `event_id` | UUID4 |
| `run_id` | Same for every event of a run; equals the folder name |
| `inspection_id` | Backend inspection, once one exists |
| `sample_id` | The physical board |
| `board_id` | The design *as the machine knows it at that moment*. Blank before identification, and on every event of a held board. Only `pcb_input` records the source design |
| `node_id` | `pcb_input`, `conveyor`, `camera`, `tray` |
| `action` | See the lifecycle below |
| `input_data`, `output_data` | JSON objects |
| `status` | `SUCCESS`, `FAILED` (attempted and failed, or a wrong result) or `HELD` (not identified, held for the operator) |
| `simulation` | `True` / `False`; `create_event` requires it |
| `identification_id` | Backend identification (overview sweep), if any |
| `device_id` | Node instance, e.g. `conveyor-sim-01` |
| `sim_time_s` | Simulated machine clock. Blank on hardware and in batch runs |
| `schema_version` | `1.1` |

The first twelve columns are the original schema, in the original order.

## Lifecycle of one board

Steps in square brackets happen only in some runs:

| Node | Action | When |
|---|---|---|
| pcb_input | `pcb_received` | Fed in |
| conveyor | `board_loaded` | Put on the belt |
| conveyor | `ir_sensor_triggered` | Leading edge passes the IR sensor; target stop planned |
| conveyor | `conveyor_stopped_for_inspection` | Stopped at the scan station |
| camera | `scan_started` | `scan_stage` is `overview` (identify) or `regions` |
| camera | [`overview_completed`] | Identification on: sweep frames taken |
| camera | [`pcb_identification_completed`] | `SUCCESS` (MATCH: inspection opened) or `HELD` |
| camera | [`scan_completed`] | Inspected boards only: regions captured |
| conveyor | `board_released_from_station` | `HELD` for a held board |
| camera | [`inspection_completed`] | The backend's decision and result, as returned |
| conveyor | `board_at_sorter` | Reached the sorter |
| tray | `sorting_started` | Assigned tray. `inspection_decision` is `null` for a held board (`sort_reason: UNIDENTIFIED`) |
| tray | [`servo_extended`], [`servo_returned`] | FAIL tray only: FAIL, REVIEW or held |
| tray | [`sorting_confirmation_started`] | Inspected boards only |
| tray | [`sorting_confirmation_completed`] | `FAILED` if the backend recorded a different tray |
| tray | `pcb_sorting_completed` | After the tray is verified and the report saved. `HELD` with `sorting_verified: false` for a held board |

A failed step writes a `FAILED` event and then stops the run, and
`run.json` records the error. The failure events are
`pcb_identification_failed`, `scan_failed`, `inspection_failed` and
`sorting_confirmation_failed`.

`inspection_completed` can come before or after `board_at_sorter`,
because the backend works while the board travels. The batch runner has
no conveyor and no servo model, so its runs contain no conveyor or
servo events.

## Notes

- Decisions always come from the backend. Ground truth
  (`expected_decision`, source design) appears only in `pcb_input`.
- Event timestamps record when the node learned of an outcome. The
  backend's own times are in the payload (`backend_completed_at`,
  `backend_sorted_at`, UTC).
- Several writers can append to one run folder: appends are serialised
  across threads and processes.
