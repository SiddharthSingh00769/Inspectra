"""Standalone local lab. Run with python -m backend.opencv_lab. No backend.main import."""
import os

# Only this standalone process needs a low decoder allocation ceiling.
if __name__ == "__main__":
    os.environ["OPENCV_IO_MAX_IMAGE_PIXELS"] = "20000000"

import asyncio
import base64
from dataclasses import replace
from time import perf_counter
from pathlib import Path

import cv2
import numpy as np
import yaml
from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

from inspection.board_boundary import BoundaryEstimate
from inspection.board_identifier import DesignProfile, IdentificationSettings, score_candidate
from inspection.calibration import load_calibration
from inspection.defect_detection import DetectionSettings
from inspection.golden_reference import (
    GoldenImageError, _rectify, board_at, resolve_scale,
)
from backend.whole_board_cv import locate_photo, colour_limit, compare_grid, confirm_changes, check_colour
from backend.lab_tiles import TileComparison, comparison_scale, scale_settings
from backend.lab_refinement import background_hint
from inspection.overview_scanner import OverviewSettings
from inspection.scan_plan import CameraConfig, DEFAULT_CONFIG_PATH

path = Path(os.getenv("INSPECTRA_CONFIG", DEFAULT_CONFIG_PATH))
config = yaml.safe_load(path.read_text(encoding="utf-8"))
camera = CameraConfig.from_config(config)
settings = DetectionSettings.from_config(config)
identity = IdentificationSettings.from_config(config)
confidence = OverviewSettings.from_config(config).min_boundary_confidence
limit = 16 * 1024 * 1024
app = FastAPI()
comparison_lock = asyncio.Lock()
app.add_middleware(CORSMiddleware, allow_origin_regex=r"http://(localhost|127\.0\.0\.1):\d+",
                   allow_methods=["GET", "POST"], allow_headers=["Content-Type"])


class Options(BaseModel):
    enhanced: bool = True
    width: float = Field(40, ge=1, le=300)
    height: float = Field(27, ge=1, le=300)
    resolution: int = Field(0, ge=0, le=4096)
    min_difference: int = Field(settings.min_difference, ge=1, le=255)
    min_blob_area: float = Field(settings.min_blob_area, ge=1, le=10000)
    edge_tolerance_px: int = Field(settings.edge_tolerance_px, ge=0, le=10)
    match_lighting: bool = settings.match_lighting
    local_alignment_px: float = Field(settings.local_alignment_px, ge=0, le=5)


@app.get("/defaults")
def defaults():
    return Options()


def preview(image):
    if max(image.shape[:2]) > 1800:
        scale = 1800 / max(image.shape[:2])
        image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    ok, data = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 92])
    if not ok:
        raise ValueError("Preview encoding failed")
    return "data:image/jpeg;base64," + base64.b64encode(data).decode()


def decode(data, resolution):
    image = cv2.imdecode(np.frombuffer(data, np.uint8), cv2.IMREAD_COLOR)
    if image is None or image.shape[0] * image.shape[1] > 20_000_000:
        raise ValueError("Choose a readable photograph up to 20 megapixels.")
    if resolution:
        if resolution not in (640, 800, 1024, 1600, 2048):
            raise ValueError("Unsupported camera preset")
        h, w = image.shape[:2]
        # Fit the entire photo, keeping portrait orientation and aspect ratio.
        scale = min(1, resolution / max(w, h), resolution * .75 / min(w, h))
        if scale < 1:
            image = cv2.resize(image, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    return image


def analyse_photo(image, data, options, camera_config, calibration, allow_turns):
    def locate(frame):
        return locate_photo(frame, camera_config, options.width, options.height, confidence,
                            calibration, allow_turns)

    try:
        return locate(image)
    except GoldenImageError as exc:
        if exc.code != "size_mismatch" or not options.resolution or calibration is not None:
            raise
        original = decode(data, 0)
        if original.shape == image.shape:
            raise
        # A simulated small frame can lose the outline. Recover geometry only,
        # and still sample every comparison pixel from the simulated frame.
        source = locate(original)
        ratio = np.array(image.shape[1::-1]) / original.shape[1::-1]
        corners = (np.array(source.corners_px) + .5) * ratio - .5
        crop = _rectify(image, corners, source.angle_deg, source.rectangularity)
        board = crop["board_image"]
        size = board.shape[1::-1]
        scale = resolve_scale(size, source.width_mm, source.height_mm)
        scale["warnings"].append("The preset lost the outline. Used the original photo for corners only.")
        return replace(source, board_image=board, board_px=size, image_px=image.shape[1::-1],
                       corners_px=crop["corners_px"], **scale)


def compare(golden, inspection, options):
    width, height = options.width, options.height
    calibration = load_calibration(path.with_name("camera_calibration.yaml"))
    tuning = settings.replace(**options.model_dump(exclude={"width", "height", "resolution", "enhanced"}))
    stages, warnings, metrics = [], [], {}
    start = tick = perf_counter()
    phase = "Input"

    def record(name, left, right, labels=("Golden", "Inspection")):
        nonlocal tick
        now = perf_counter()
        stages.append(dict(name=name, ms=round((now-tick)*1000, 1), labels=labels,
                           images=[preview(left), preview(right)]))
        tick = perf_counter()

    def result(status, message=""):
        return dict(status=status, message=message, stages=stages, warnings=warnings,
                    metrics=metrics, elapsed=round((perf_counter()-start)*1000))

    try:
        uploads = (golden, inspection)
        images = [decode(data, options.resolution) for data in uploads]
        record("Input", *images, labels=[f"{n} · {im.shape[1]} × {im.shape[0]}"
               for n, im in zip(("Golden", "Inspection"), images)])
        boards, outlines, backgrounds = [], [], []
        for index, image in enumerate(images):
            name = ("Golden", "Inspection")[index]
            phase = name + " outline"
            analysis = analyse_photo(image, uploads[index], options, camera,
                                     calibration, allow_turns=bool(index))
            boards.append(analysis)
            if options.enhanced:
                backgrounds.append(background_hint(image, analysis))
            outlines.append(cv2.polylines(image, [np.int32(analysis.corners_px)], True,
                                          (80, 245, 20), max(2, max(image.shape)//400)))
            warnings.extend(f"{name} · {w}" for w in analysis.warnings)
        record("Boundary & rectification", *outlines, labels=[
            f"{n} · {a.located_by} · {a.angle_deg:.2f}°" for n, a in zip(("Golden","Inspection"), boards)])
        ref, photo = boards
        # The production locator crops and corrects perspective in one operation.
        stages.append(dict(name="Crops", ms=None, images=[preview(a.board_image) for a in boards],
                           labels=[f"{n} · {a.board_px[0]} × {a.board_px[1]} · {a.px_per_mm:.1f} px/mm"
                                   for n, a in zip(("Golden","Inspection"), boards)]))
        del images, outlines, image
        jpeg = tuple(bytes(data[:2]) == b"\xff\xd8" for data in uploads)
        use_jpeg = options.enhanced and any(jpeg)
        ppm = comparison_scale(ref.px_per_mm, photo.px_per_mm, camera.canonical_px_per_mm,
                               jpeg=use_jpeg)
        tuning = scale_settings(tuning, ppm / camera.canonical_px_per_mm)
        tiles = TileComparison(photo_jpeg=jpeg if use_jpeg else None,
                               detail_ratio=ref.px_per_mm / photo.px_per_mm)
        shape = round(height * ppm), round(width * ppm)
        columns, rows = tiles.grid(shape)
        metrics["Scale"] = f"{ppm:.2f} px/mm"
        metrics["Comparison grid"] = f"{shape[1]} × {shape[0]}"
        metrics["Tiles"] = (f"{columns} × {rows} · {2*tiles.padding} px overlap"
                            if columns * rows > 1 else "1 · full board")
        phase = "Orientation"
        tick = perf_counter()
        reference = board_at(ref, ppm)
        profile = DesignProfile.from_image("lab", width, height, ref.board_image, identity)
        w, h = photo.provisional_size()
        boundary = BoundaryEstimate("ok", width_mm=w, height_mm=h, width_uncertainty_mm=.25,
                                    height_uncertainty_mm=.25, confidence=1., board_image=photo.board_image)
        match = score_candidate(photo.board_image, photo.board_px[0]/w, boundary, profile,
                                identity, boundary_size_known=True, allow_turns=True)
        metrics["Rotation"] = f"{match.rotation_deg}° CW"
        if match.rotation_margin < identity.min_margin or match.score < identity.unknown_score:
            return result("FAIL", "Orientation is uncertain. Check the board, lighting and focus.")
        rotated = np.ascontiguousarray(np.rot90(photo.board_image, -(match.rotation_deg//90)))
        mapped = replace(photo, board_image=rotated, board_px=rotated.shape[1::-1],
                         width_mm=width, height_mm=height, px_per_mm_x=rotated.shape[1]/width,
                         px_per_mm_y=rotated.shape[0]/height, warnings=[])
        capture = board_at(mapped, ppm)
        record("Orientation", reference, capture)
        phase = "Alignment"
        def trace(name, left, right, mask):
            nonlocal phase
            record(name, left, right)
            phase = "Comparison" if name == "Pre-processing" else "Pre-processing"

        output, processed = compare_grid(reference, capture, ppm, tuning, tiles, trace)
        region = output["regions"][0]
        if not region["aligned"]:
            return result("FAIL", region["error"])
        mask = region["threshold_image"]
        diff = region["difference_image"]
        record("Difference", cv2.applyColorMap(diff, cv2.COLORMAP_INFERNO), mask,
               ("Difference strength · brighter is larger", "Threshold mask · white is changed"))
        method, score = region["alignment_method"], region["alignment_score"]
        similarity = tiles.similarity(**processed)
        metrics["Alignment"] = f"ECC {score:.3f}" if method == "ecc" else f"{method.upper()} · {score:.0f} inliers"
        metrics["Similarity (SSIM)"] = f"{similarity:.4f}"
        metrics["Changed pixels"] = f"{100*cv2.countNonZero(mask)/mask.size:.3f}%"
        metrics["Threshold"] = f"{region['otsu_threshold']:.1f}"
        metrics["Candidates"] = region["defect_count"]
        def show(name, candidates, label):
            marked = region["aligned_image"].copy()
            for defect in candidates:
                x, y, x2, y2 = map(round, defect["bbox_px"])
                cv2.rectangle(marked, (x, y), (x2, y2), (0, 215, 255), max(2, marked.shape[1]//500))
            record(name, reference, marked, ("Golden", label))

        raw = region["defects"]
        detail = ref.px_per_mm, mapped.px_per_mm
        selected = raw
        if raw and (options.enhanced or min(detail) < camera.min_px_per_mm):
            if options.enhanced:
                phase = "Enhanced comparison"
                selected = confirm_changes(reference, capture, backgrounds, jpeg, processed, region,
                                           tiles, tuning, metrics, record)
            else:
                selected = tiles.persistent_changes(processed["left"], processed["right"],
                                                     detail, ppm, mask, raw, tuning)
            metrics["Persistent changes"] = len(selected)
            if len(selected) < len(raw):
                show("All candidates", raw, f"All {len(raw)} original candidates")
            show("Result", selected, f"Persistent changes · {len(selected)} of {len(raw)} candidates")
        else:
            show("Result", raw, "Aligned inspection · yellow marks candidates")
        baseline = tuning.max_reference_residual
        review_limit = colour_limit(region, processed, baseline, jpeg=use_jpeg)
        residual = max(region["reference_residual"])
        metrics["Colour difference (90th percentile)"] = f"{residual:g}"
        metrics["Colour review limit"] = f"{review_limit:g} (base {baseline:g})"
        check_colour(output, baseline, review_limit)
        if output["reference_mismatches"]:
            return result("FAIL", output["reference_mismatches"][0]["reason"])
        if options.enhanced and raw and not selected:
            return result("FAIL", "The second comparison could not confirm the original changes. Check All candidates before accepting this board.")
        return result("Differences found" if region["defects"] else "No differences found")
    except (ValueError, cv2.error) as exc:
        return result("Stopped", f"{phase} · {exc}")


# A binary pair avoids multipart spooling large images to disk.
@app.post("/compare")
async def run(request: Request, split: int, options: str):
    try:
        params = Options.model_validate_json(options)
    except ValueError:
        raise HTTPException(422, "Invalid lab settings")
    if request.headers.get("content-type") != "application/octet-stream":
        raise HTTPException(415, "Expected binary photos")
    data = bytearray()
    async for chunk in request.stream():
        if len(data) + len(chunk) > limit * 2:
            raise HTTPException(413, "Photos exceed the size limit")
        data.extend(chunk)
    if not (0 < split <= limit and 0 < len(data)-split <= limit):
        raise HTTPException(422, "Select two photos up to 16 MiB each")
    try:
        pair = memoryview(data)
        if comparison_lock.locked():
            raise HTTPException(409, "Another comparison is running. Retry when it finishes.")
        async with comparison_lock:
            report = await run_in_threadpool(compare, pair[:split], pair[split:], params)
    except ValueError as exc:
        raise HTTPException(422, str(exc))
    return JSONResponse(report, headers={"Cache-Control": "no-store"})


if __name__ == "__main__":
    import uvicorn
    cv2.setNumThreads(2)
    uvicorn.run(app, host="127.0.0.1", port=8011)
