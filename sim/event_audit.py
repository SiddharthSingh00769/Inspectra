"""
Read-only audit of a run's node event CSVs.

    python -m sim audit <run_dir> [--api http://127.0.0.1:8000] [--show PCB-001]

Checks the files against the common schema (backend/event_logger), then
rebuilds every board's lifecycle from its events and checks that it is
complete, in order, without duplicates, and consistent: inspection
decision -> sorting -> tray -> confirmation. With --api each inspection
is also compared with the backend's own record. Never writes to the
run. Exit code 1 when anything is found.
"""

import argparse
import csv
import json
import sys
import urllib.request
from collections import Counter, defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from backend.event_logger.event_schema import EVENT_FIELDS, SCHEMA_VERSION, STATUSES
from sim.config import OVERVIEW_MAX_ATTEMPTS

FILES = ("pcb_input.csv", "conveyor_node.csv", "camera_node.csv", "tray_node.csv")
NODE_OF_FILE = {"pcb_input.csv": "pcb_input", "conveyor_node.csv": "conveyor",
                "camera_node.csv": "camera", "tray_node.csv": "tray"}

ACTIONS = {
    "pcb_input": {"pcb_received"},
    "conveyor": {"board_loaded", "ir_sensor_triggered",
                 "conveyor_stopped_for_inspection", "board_released_from_station",
                 "board_at_sorter"},
    "camera": {"scan_started", "overview_completed", "overview_retry",
               "pcb_identification_completed",
               "pcb_identification_failed", "scan_completed", "scan_failed",
               "inspection_completed", "inspection_failed"},
    "tray": {"sorting_started", "servo_extended", "servo_returned",
             "sorting_confirmation_started", "sorting_confirmation_completed",
             "sorting_confirmation_failed", "pcb_sorting_completed"},
}

# (earlier, later): when both happened, earlier must not come after later.
ORDER = [
    ("pcb_received", "board_loaded"),
    ("board_loaded", "ir_sensor_triggered"),
    ("ir_sensor_triggered", "conveyor_stopped_for_inspection"),
    ("conveyor_stopped_for_inspection", "scan_started"),
    ("pcb_received", "scan_started"),
    ("scan_started", "overview_completed"),
    ("overview_completed", "overview_retry"),
    ("overview_retry", "pcb_identification_completed"),
    ("overview_completed", "pcb_identification_completed"),
    ("scan_started", "pcb_identification_completed"),
    ("pcb_identification_completed", "scan_completed"),
    ("pcb_identification_completed", "board_released_from_station"),
    ("scan_started", "scan_completed"),
    ("scan_completed", "board_released_from_station"),
    ("scan_completed", "inspection_completed"),
    ("board_released_from_station", "board_at_sorter"),
    ("board_at_sorter", "sorting_started"),
    ("inspection_completed", "sorting_started"),
    ("sorting_started", "servo_extended"),
    ("servo_extended", "servo_returned"),
    ("servo_returned", "sorting_confirmation_started"),
    ("sorting_started", "sorting_confirmation_started"),
    ("sorting_confirmation_started", "sorting_confirmation_completed"),
    ("sorting_confirmation_completed", "pcb_sorting_completed"),
    ("servo_returned", "pcb_sorting_completed"),
    ("sorting_started", "pcb_sorting_completed"),
]

CONVEYOR_ACTIONS = ["board_loaded", "ir_sensor_triggered",
                    "conveyor_stopped_for_inspection",
                    "board_released_from_station", "board_at_sorter"]

IST = timedelta(hours=5, minutes=30)


class Audit:

    def __init__(self, run_dir, api=None):
        self.run_dir = Path(run_dir)
        self.api = api.rstrip("/") if api else None
        self.findings = []
        self.rows = []
        self.counts = {}
        self.run = None
        self.boards = {}

    def find(self, kind, text):
        self.findings.append((kind, text))

    # ---------------------------------------------------------- files

    def load(self):
        run_json = self.run_dir / "run.json"
        if run_json.exists():
            self.run = json.loads(run_json.read_text(encoding="utf-8"))
        else:
            self.find("run-record", "no run.json")

        for name in FILES:
            path = self.run_dir / name
            if not path.exists():
                self.find("missing-file", name)
                self.counts[name] = None
                continue
            with path.open(newline="", encoding="utf-8") as f:
                rows = list(csv.reader(f))
            header, body = (rows[0], rows[1:]) if rows else ([], [])
            if header != EVENT_FIELDS:
                self.find("header", f"{name}: {header}")
            if EVENT_FIELDS in body:
                self.find("header", f"{name}: header repeated")
            self.counts[name] = Counter()
            for line, values in enumerate(body, start=2):
                if len(values) != len(EVENT_FIELDS):
                    self.find("row", f"{name}:{line} has {len(values)} fields")
                    continue
                row = dict(zip(EVENT_FIELDS, values))
                row["_file"], row["_line"] = name, line
                self.counts[name][row["action"]] += 1
                self.rows.append(row)

    def check_rows(self):
        ids = Counter(r["event_id"] for r in self.rows)
        for event_id, n in ids.items():
            if n > 1:
                self.find("event-id", f"{event_id} used {n} times")

        run_ids = {r["run_id"] for r in self.rows}
        if len(run_ids) > 1:
            self.find("run-id", f"several run ids: {sorted(run_ids)}")
        if self.run and run_ids and run_ids != {self.run["run_id"]}:
            self.find("run-id", f"events {sorted(run_ids)} vs run.json {self.run['run_id']}")

        for r in self.rows:
            where = f"{r['_file']}:{r['_line']} {r['action']}"
            node = NODE_OF_FILE[r["_file"]]
            if r["node_id"] != node:
                self.find("node", f"{where}: node_id {r['node_id']!r} in {r['_file']}")
            if r["action"] not in ACTIONS[node]:
                self.find("action", f"{where}: unknown action")
            for column in ("input_data", "output_data"):
                try:
                    value = json.loads(r[column])
                    r["_" + column] = value
                    if not isinstance(value, dict):
                        self.find("json", f"{where}: {column} is not an object")
                except json.JSONDecodeError:
                    self.find("json", f"{where}: {column} is not JSON")
                    r["_" + column] = {}
            try:
                stamp = datetime.fromisoformat(r["timestamp"])
                if stamp.utcoffset() != IST:
                    self.find("timezone", f"{where}: offset {stamp.utcoffset()}")
                r["_ts"] = stamp
            except ValueError:
                self.find("timestamp", f"{where}: {r['timestamp']!r}")
                r["_ts"] = None
            r["_sim"] = float(r["sim_time_s"]) if r["sim_time_s"] else None
            if r["status"] not in STATUSES:
                self.find("status", f"{where}: {r['status']!r}")
            if r["simulation"] not in ("True", "False"):
                self.find("simulation", f"{where}: {r['simulation']!r}")
            if self.run and str(self.run.get("simulation")) != r["simulation"]:
                self.find("simulation", f"{where}: simulation={r['simulation']} vs run.json")
            if r["schema_version"] != SCHEMA_VERSION:
                self.find("schema", f"{where}: schema_version {r['schema_version']!r}")
            if not r["sample_id"]:
                self.find("correlation", f"{where}: no sample_id")
            if not r["device_id"]:
                self.find("device", f"{where}: no device_id")

        # Each file is appended in order: its clocks never go back.
        for name in FILES:
            rows = [r for r in self.rows if r["_file"] == name]
            for a, b in zip(rows, rows[1:]):
                if a["_ts"] and b["_ts"] and b["_ts"] < a["_ts"]:
                    self.find("chronology", f"{name}:{b['_line']} timestamp goes back")
                if a["_sim"] is not None and b["_sim"] is not None and b["_sim"] < a["_sim"]:
                    self.find("chronology", f"{name}:{b['_line']} sim_time_s goes back")

    # ------------------------------------------------------ lifecycle

    def backend_record(self, inspection_id):
        try:
            with urllib.request.urlopen(f"{self.api}/inspections/{inspection_id}", timeout=10) as r:
                return json.load(r)
        except Exception as exc:  # noqa: BLE001 - an audit reports, it does not stop
            self.find("backend", f"{inspection_id}: {exc}")
            return None

    def check_board(self, sample, events):
        conveyor = not self.run or self.run.get("conveyor_modelled", True)
        identify = bool(self.run and self.run.get("identify"))
        visual = not self.run or self.run.get("mode") != "batch"

        actions = Counter(e["action"] for e in events)
        # A retried overview sweep completes (and is logged) once more.
        retries = actions.get("overview_retry", 0)
        for action, n in actions.items():
            allowed = 1 + retries if action == "overview_completed" else 1
            if n > allowed:
                self.find("duplicate", f"{sample}: {action} x{n}")
        if retries > OVERVIEW_MAX_ATTEMPTS - 1:
            self.find("retries", f"{sample}: {retries} overview retries "
                                 f"(at most {OVERVIEW_MAX_ATTEMPTS - 1})")

        first = {}
        for e in events:
            first.setdefault(e["action"], e)
        out = {a: e["_output_data"] for a, e in first.items()}
        inp = {a: e["_input_data"] for a, e in first.items()}

        # A failed overview sweep is an outcome, not a fault, when it was
        # retried or the board was then held for the operator; the last
        # sweep failing must end in a HELD identification.
        sweeps = [e for e in events if e["action"] == "overview_completed"]
        identified = first.get("pcb_identification_completed")
        accounted = set()
        if sweeps and sweeps[-1]["status"] == "FAILED":
            if identified and identified["status"] != "HELD":
                self.find("sweep", f"{sample}: last overview sweep failed but the "
                                   f"identification is {identified['status']}")
            accounted = {"overview_completed", "overview_retry"}
        elif retries:
            accounted = {"overview_completed", "overview_retry"}

        failed = [e["action"] for e in events
                  if e["status"] == "FAILED" and e["action"] not in accounted]
        for action in failed:
            self.find("failed-step", f"{sample}: {action} FAILED "
                                     f"({out.get(action, {}).get('error', '')})")

        final = first.get("pcb_sorting_completed")
        held = bool(final and out["pcb_sorting_completed"].get("board_held"))
        tray = out.get("sorting_started", {}).get("assigned_tray")

        if not failed:
            required = ["pcb_received", "scan_started", "sorting_started",
                        "pcb_sorting_completed"]
            if conveyor:
                required += CONVEYOR_ACTIONS
            if identify:
                required.append("pcb_identification_completed")
                if visual:
                    required.append("overview_completed")
            if not held:
                required += ["scan_completed", "inspection_completed",
                             "sorting_confirmation_started",
                             "sorting_confirmation_completed"]
            if visual and tray == "FAIL":
                required += ["servo_extended", "servo_returned"]
            for action in required:
                if action not in first:
                    self.find("missing", f"{sample}: no {action}")

        def when(event):
            return (event["_sim"] if event["_sim"] is not None else 0.0, event["_ts"])

        for earlier, later in ORDER:
            if earlier in first and later in first and when(first[later]) < when(first[earlier]):
                self.find("order", f"{sample}: {later} before {earlier}")

        # Decision -> sorting -> tray -> confirmation.
        decision = out.get("inspection_completed", {}).get("decision")
        sort_in = inp.get("sorting_started", {})
        told = sort_in.get("inspection_decision")
        if "inspection_completed" in out and told != decision:
            self.find("decision", f"{sample}: inspected {decision}, sorter told {told}")
        if "sorting_started" in first:
            expected_tray = "PASS" if (told == "PASS" and not held) else "FAIL"
            if tray != expected_tray:
                self.find("tray", f"{sample}: {told or 'held'} sorted to {tray}")
            if sort_in.get("servo_required") != (tray == "FAIL"):
                self.find("servo", f"{sample}: servo_required "
                                   f"{sort_in.get('servo_required')} for tray {tray}")
        if visual and tray == "PASS" and ("servo_extended" in first or "servo_returned" in first):
            self.find("servo", f"{sample}: servo moved for a PASS board")
        confirmed = out.get("sorting_confirmation_completed", {})
        if confirmed and confirmed.get("confirmed_tray") != tray:
            self.find("tray", f"{sample}: assigned {tray}, backend confirmed "
                              f"{confirmed.get('confirmed_tray')}")
        if final:
            result = out["pcb_sorting_completed"]
            if result.get("final_tray") != tray:
                self.find("tray", f"{sample}: final {result.get('final_tray')} vs assigned {tray}")
            if result.get("sorting_verified") != (not held):
                self.find("verification", f"{sample}: sorting_verified "
                                          f"{result.get('sorting_verified')} (held={held})")

        # A held board: never inspected, never given a decision.
        if held:
            for action in ("scan_completed", "inspection_completed",
                           "sorting_confirmation_started", "sorting_confirmation_completed"):
                if action in first:
                    self.find("held", f"{sample}: held but has {action}")
            if told is not None:
                self.find("held", f"{sample}: held but sorter told {told}")
            for e in events:
                if e["node_id"] != "pcb_input" and e["board_id"]:
                    self.find("board-id", f"{sample}: held but {e['action']} "
                                          f"has board_id {e['board_id']}")
                if e["inspection_id"]:
                    self.find("inspection-id", f"{sample}: held but {e['action']} "
                                               f"has inspection {e['inspection_id']}")
            if final and final["status"] != "HELD":
                self.find("status", f"{sample}: held but final status {final['status']}")

        # Identifiers: consistent, and present once known.
        inspection_ids = {e["inspection_id"] for e in events if e["inspection_id"]}
        if len(inspection_ids) > 1:
            self.find("inspection-id", f"{sample}: {sorted(inspection_ids)}")
        if not held:
            for e in events:
                if (e["action"] in ("inspection_completed", "sorting_started",
                                    "pcb_sorting_completed")
                        and not e["inspection_id"]):
                    self.find("inspection-id", f"{sample}: blank on {e['action']}")
        identification_ids = {e["identification_id"] for e in events if e["identification_id"]}
        if len(identification_ids) > 1:
            self.find("identification-id", f"{sample}: {sorted(identification_ids)}")
        if identify and final and not identification_ids:
            self.find("identification-id", f"{sample}: no identification_id")

        # With identification the design is unknown until identified.
        if identify:
            known = False
            for e in sorted(events, key=when):
                if e["action"] == "pcb_identification_completed":
                    known = e["status"] == "SUCCESS"
                    continue
                if e["node_id"] != "pcb_input" and not known and e["board_id"]:
                    self.find("board-id", f"{sample}: {e['action']} has board_id "
                                          f"{e['board_id']} before identification")

        record = None
        if self.api and inspection_ids:
            record = self.backend_record(next(iter(inspection_ids)))
        if record is not None:
            if record.get("decision") != decision:
                self.find("backend", f"{sample}: CSV {decision} vs backend {record.get('decision')}")
            if record.get("sorted_tray") != tray:
                self.find("backend", f"{sample}: CSV tray {tray} vs backend {record.get('sorted_tray')}")
            board_ids = {e["board_id"] for e in events
                         if e["node_id"] != "pcb_input" and e["board_id"]}
            if board_ids and board_ids != {record.get("board_id")}:
                self.find("backend", f"{sample}: inspected {record.get('board_id')}, CSV {board_ids}")

        self.boards[sample] = {
            "events": len(events), "held": held, "decision": decision,
            "tray": tray, "inspection_id": next(iter(inspection_ids), None),
            "backend": record.get("decision") if record else None,
            "complete": final is not None,
        }

    def check_lifecycles(self):
        by_sample = defaultdict(list)
        for row in self.rows:
            by_sample[row["sample_id"]].append(row)
        for sample, events in by_sample.items():
            self.check_board(sample, events)

        if self.run:
            fed = len(by_sample)
            done = sum(b["complete"] for b in self.boards.values())
            status = self.run.get("status")
            if status in ("COMPLETE", "COMPLETE_WITH_ERRORS"):
                expected = (self.run.get("results") or {}).get("completed", self.run.get("boards"))
                if expected is not None and done != expected:
                    self.find("run-record", f"run.json says {expected} completed, events show {done}")
            elif status:
                self.find("run-record", f"run status {status}: "
                                        f"{self.run.get('error') or ''} ({done}/{fed} boards complete)")

    def run_all(self):
        self.load()
        self.check_rows()
        self.check_lifecycles()
        return self.findings

    # ---------------------------------------------------------- report

    def lifecycle_lines(self, sample):
        events = sorted((r for r in self.rows if r["sample_id"] == sample),
                        key=lambda e: (e["_sim"] or 0.0, e["_ts"]))
        if not events:
            return [f"no events for {sample}"]
        t0 = events[0]["_ts"]
        lines = [f"Lifecycle of {sample}:"]
        for e in events:
            output = dict(e["_output_data"])
            output.pop("backend_result", None)
            output.pop("confirmation_response", None)
            output.pop("candidates", None)
            lines.append(
                f"  +{(e['_ts'] - t0).total_seconds():7.3f}s sim {e['sim_time_s'] or '-':>8} "
                f"{e['node_id']:9} {e['action']:31} {e['status']:7} "
                f"board={e['board_id'] or '-'} insp={e['inspection_id'] or '-'} "
                f"{json.dumps(output)[:120]}")
        return lines

    def report(self, show=None):
        lines = [f"RUN {self.run_dir}"]
        if self.run:
            lines.append(f"  run.json: mode={self.run.get('mode')} identify={self.run.get('identify')} "
                         f"status={self.run.get('status')}")
        for name in FILES:
            counts = self.counts.get(name)
            if counts is None:
                lines.append(f"  {name:20} MISSING")
            else:
                lines.append(f"  {name:20} {sum(counts.values()):4} rows  "
                             + ", ".join(f"{a}={n}" for a, n in counts.items()))
        lines.append(f"  events {len(self.rows)}, boards {len(self.boards)}")
        lines.append("  sample      decision backend  tray  held  events  inspection")
        for sample, b in sorted(self.boards.items()):
            lines.append(f"  {sample:11} {str(b['decision']):8} {str(b['backend']):8} "
                         f"{str(b['tray']):5} {str(b['held']):5} {b['events']:6}  "
                         f"{b['inspection_id'] or '-'}")
        if show:
            lines += [""] + self.lifecycle_lines(show)
        lines.append("")
        lines.append(f"  {len(self.findings)} finding(s)" + (":" if self.findings else ""))
        for kind, text in self.findings:
            lines.append(f"   [{kind}] {text}")
        return "\n".join(lines)


def validate_run(run_dir, api=None):
    """Findings for one run: a list of (kind, text); empty when clean."""

    return Audit(run_dir, api).run_all()


def main(argv=None):
    parser = argparse.ArgumentParser(prog="python -m sim audit", description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--api", help="also compare with the backend's records")
    parser.add_argument("--show", help="print this sample's lifecycle")
    args = parser.parse_args(argv)

    audit = Audit(args.run_dir, args.api)
    audit.run_all()
    print(audit.report(args.show))
    return 1 if audit.findings else 0


if __name__ == "__main__":
    sys.exit(main())
