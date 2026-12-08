
import time
from pathlib import Path

import requests

from sim.config import DEFAULT_API_URL


class APIError(RuntimeError):
    """A failed backend call; status_code is None when it never got an
    answer (connection failed)."""

    def __init__(self, message, status_code=None):
        super().__init__(message)
        self.status_code = status_code


class InspectraAPI:

    def __init__(
        self,
        base_url=None,
        timeout=30
    ):
        self.base_url = (base_url or DEFAULT_API_URL).rstrip("/")
        self.timeout = timeout
        self.session = requests.Session()

    def request(self, method, endpoint, **kwargs):

        url = self.base_url + endpoint

        try:
            response = self.session.request(
                method,
                url,
                timeout=self.timeout,
                **kwargs
            )

        except requests.RequestException as exc:
            raise APIError(
                f"Backend connection failed: {exc}"
            ) from exc

        if not response.ok:
            raise APIError(
                f"{method} {endpoint} failed "
                f"({response.status_code}): "
                f"{response.text}",
                status_code=response.status_code,
            )

        return response.json()

    def health(self):
        return self.request("GET", "/health")

    def get_boards(self):
        return self.request("GET", "/boards")

    def register_board(
        self,
        board_id,
        board_name,
        width_mm,
        height_mm
    ):
        return self.request(
            "POST",
            "/boards",
            json={
                "board_id": board_id,
                "board_name": board_name,
                "width_mm": width_mm,
                "height_mm": height_mm,
                "reference_regions": []
            }
        )

    def get_scan_plan(self, board_id):
        return self.request(
            "GET",
            f"/boards/{board_id}/scan-plan"
        )

    def upload_image(
        self,
        endpoint,
        image_path,
        region_no,
        scan_x_mm
    ):
        image_path = Path(image_path)

        mime_types = {
            ".png": "image/png",
            ".jpg": "image/jpeg",
            ".jpeg": "image/jpeg",
            ".webp": "image/webp"
        }

        mime_type = mime_types.get(
            image_path.suffix.lower()
        )

        if mime_type is None:
            raise ValueError(
                f"Unsupported image: {image_path}"
            )

        with image_path.open("rb") as image_file:

            return self.request(
                "POST",
                endpoint,
                data={
                    "region_no": str(region_no),
                    "scan_x_mm": str(scan_x_mm)
                },
                files={
                    "file": (
                        image_path.name,
                        image_file,
                        mime_type
                    )
                }
            )

    def upload_reference(
        self,
        board_id,
        image_path,
        region_no,
        scan_x_mm
    ):
        return self.upload_image(
            f"/boards/{board_id}/references",
            image_path,
            region_no,
            scan_x_mm
        )

    def create_inspection(self, board_id=None, identification_id=None):

        body = {}

        if board_id is not None:
            body["board_id"] = board_id

        if identification_id is not None:
            body["identification_id"] = identification_id

        return self.request("POST", "/inspections", json=body)

    # Identification of unknown boards (overview sweep)

    def create_identification(self):
        return self.request("POST", "/identifications")

    def upload_overview_frame(self, identification_id, image_path, frame_no, camera_x_mm,
                              position_source=None):

        image_path = Path(image_path)

        data = {"frame_no": str(frame_no), "camera_x_mm": str(camera_x_mm)}
        # "simulated" from the simulator; "encoder" from a real axis.
        if position_source:
            data["position_source"] = position_source

        with image_path.open("rb") as image_file:

            return self.request(
                "POST",
                f"/identifications/{identification_id}/frames",
                data=data,
                files={"file": (image_path.name, image_file, "image/png")}
            )

    def run_identification(self, identification_id, sweep=None):
        """sweep: {"status", "reason", "attempts"} of the overview sweep
        behind the frames. The backend refuses (422) to identify a sweep
        that is not complete, whatever the machine reports."""

        if sweep is None:
            return self.request("POST", f"/identifications/{identification_id}/run")

        return self.request(
            "POST", f"/identifications/{identification_id}/run", json={"sweep": sweep}
        )

    def get_identification(self, identification_id):
        return self.request("GET", f"/identifications/{identification_id}")

    def upload_region(
        self,
        inspection_id,
        image_path,
        region_no,
        scan_x_mm
    ):
        return self.upload_image(
            f"/inspections/{inspection_id}/regions",
            image_path,
            region_no,
            scan_x_mm
        )

    def run_inspection(self, inspection_id):

        return self.request(
            "POST",
            f"/inspections/{inspection_id}/run"
        )

    def get_inspection(self, inspection_id):

        return self.request(
            "GET",
            f"/inspections/{inspection_id}"
        )

    def wait_for_result(
        self,
        inspection_id,
        poll_interval=0.5,
        timeout=120
    ):
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:

            result = self.get_inspection(
                inspection_id
            )

            status = result["status"]

            if status == "done":

                if result.get("decision") not in (
                    "PASS",
                    "FAIL",
                    "REVIEW"
                ):
                    raise APIError(
                        "Invalid inspection decision"
                    )

                return result

            if status == "error":

                raise APIError(
                    result.get("error")
                    or "Backend inspection failed"
                )

            time.sleep(poll_interval)

        raise APIError(
            f"Inspection {inspection_id} timed out"
        )

    def record_sorted(
        self,
        inspection_id,
        tray
    ):
        if tray not in ("PASS", "FAIL"):
            raise ValueError(
                "Tray must be PASS or FAIL"
            )

        return self.request(
            "POST",
            f"/inspections/{inspection_id}/sorted",
            json={"tray": tray}
        )

    def get_stats(self):

        return self.request("GET", "/stats")

    def close(self):

        self.session.close()
