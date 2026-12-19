"""
Camera calibration for Inspectra (M3), from photos of a checkerboard.

Measures, for the stationary camera at its working distance:
- lens distortion (camera matrix + distortion coefficients), so frames
  can be undistorted before they are compared with the golden board;
- mm_per_px, the value camera.mm_per_px in config/machine.yaml needs.

How to calibrate:
1. Print a checkerboard with a known square size (e.g. 10 x 7 squares
   of 2.0 mm; measure the print with a ruler or calipers).
2. Use the final camera mount, resolution and focus. Take 10-20 photos
   with the pattern in different positions and tilted around both axes.
   Keep one flat, square-on view at PCB surface height for scale.
3. Run:
       python -m inspection.calibration frames --pattern 9x6 --square-mm 2.0 --scale-frame frames/flat.jpg
   (--pattern counts INNER corners: a 10 x 7 square board has 9 x 6.)
4. The backend uses config/camera_calibration.yaml automatically for raw
   uploads at the calibrated resolution. Use a single camera and capture
   mode. Do not pre-correct the images. Register new golden photos after
   changing lenses, focus or calibration.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Optional, Sequence

import cv2
import numpy as np
import yaml

ROOT_DIR = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT = ROOT_DIR / "config" / "camera_calibration.yaml"


class CalibrationError(ValueError):
    pass


@dataclass
class CameraCalibration:
    image_size: tuple[int, int]  # (width, height) in px
    camera_matrix: np.ndarray  # 3 x 3
    dist_coeffs: np.ndarray  # k1, k2, p1, p2, k3
    rms_error_px: float  # reprojection error
    mm_per_px: Optional[float]  # at the working distance, after undistortion
    frames_used: int

    def to_dict(self) -> dict:
        return {
            "image_size": list(self.image_size),
            "camera_matrix": np.round(self.camera_matrix, 6).tolist(),
            "dist_coeffs": np.round(self.dist_coeffs.ravel(), 8).tolist(),
            "rms_error_px": round(float(self.rms_error_px), 4),
            "mm_per_px": None if self.mm_per_px is None else round(self.mm_per_px, 6),
            "frames_used": self.frames_used,
        }

    @classmethod
    def from_dict(cls, data: dict) -> "CameraCalibration":
        return cls(
            image_size=tuple(data["image_size"]),
            camera_matrix=np.array(data["camera_matrix"], dtype=np.float64),
            dist_coeffs=np.array(data["dist_coeffs"], dtype=np.float64),
            rms_error_px=float(data["rms_error_px"]),
            mm_per_px=data.get("mm_per_px"),
            frames_used=int(data.get("frames_used", 0)),
        )


def find_corners(
    image: np.ndarray, pattern: tuple[int, int]
) -> Optional[np.ndarray]:
    """Sub-pixel inner-corner positions, or None if the board is not found."""

    gray = image if image.ndim == 2 else cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    found, corners = cv2.findChessboardCorners(
        gray,
        pattern,
        flags=cv2.CALIB_CB_ADAPTIVE_THRESH | cv2.CALIB_CB_NORMALIZE_IMAGE,
    )

    if not found:
        return None

    criteria = (cv2.TERM_CRITERIA_EPS + cv2.TERM_CRITERIA_MAX_ITER, 50, 1e-4)
    return cv2.cornerSubPix(gray, corners, (5, 5), (-1, -1), criteria)


def corner_spacing_px(corners: np.ndarray, pattern: tuple[int, int]) -> float:
    """Median distance between neighbouring corners, in px."""

    grid = corners.reshape(pattern[1], pattern[0], 2)
    steps = np.concatenate([
        np.linalg.norm(np.diff(grid, axis=1), axis=2).ravel(),
        np.linalg.norm(np.diff(grid, axis=0), axis=2).ravel(),
    ])
    return float(np.median(steps))


def calibrate(
    images: Sequence[np.ndarray],
    pattern: tuple[int, int],
    square_mm: float,
    scale_image: Optional[np.ndarray] = None,
) -> CameraCalibration:
    """
    Calibrates from checkerboard frames (all the same size).

    mm_per_px is measured on `scale_image` (default: the frame whose
    board looks most square-on, i.e. with the most even corner spacing)
    after undistortion: square_mm / corner spacing in px.
    """

    if not np.isfinite(square_mm) or square_mm <= 0:
        raise CalibrationError("square_mm must be positive")

    sizes = {image.shape[:2] for image in images}
    if len(sizes) != 1:
        raise CalibrationError("All calibration frames must have the same size")

    height, width = sizes.pop()
    if scale_image is not None and scale_image.shape[:2] != (height, width):
        raise CalibrationError("The scale photo must match the calibration resolution")
    object_grid = np.zeros((pattern[0] * pattern[1], 3), np.float32)
    object_grid[:, :2] = np.mgrid[0:pattern[0], 0:pattern[1]].T.reshape(-1, 2) * square_mm

    object_points, image_points, detected = [], [], []

    for image in images:
        corners = find_corners(image, pattern)
        if corners is not None:
            object_points.append(object_grid)
            image_points.append(corners)
            detected.append(image)

    if len(image_points) < 3:
        raise CalibrationError(
            f"The {pattern[0]}x{pattern[1]} checkerboard was found in only "
            f"{len(image_points)} frame(s); need at least 3 (10+ is better)"
        )

    rms, matrix, dist, rotations, _ = cv2.calibrateCamera(
        object_points, image_points, (width, height), None, None
    )
    # Repeated square-on views can have small pixel errors but cannot
    # reliably determine focal length. Check the pattern's plane normals.
    normals = np.array([cv2.Rodrigues(r)[0][:, 2] for r in rotations])
    if np.min(normals @ normals.T) > np.cos(np.deg2rad(10)):
        raise CalibrationError("Use a wider range of checkerboard tilts around both axes")

    calibration = CameraCalibration(
        image_size=(width, height),
        camera_matrix=matrix,
        dist_coeffs=dist.ravel(),
        rms_error_px=float(rms),
        mm_per_px=None,
        frames_used=len(image_points),
    )
    _validate_model(calibration)

    if scale_image is None:
        # The most square-on frame: least spread in corner spacing.
        def spread(points):
            grid = points.reshape(pattern[1], pattern[0], 2)
            steps = np.concatenate([np.linalg.norm(np.diff(grid, axis=i), axis=2).ravel()
                                    for i in (0, 1)])
            return float(steps.std() / steps.mean())

        scale_image = detected[int(np.argmin([spread(p) for p in image_points]))]

    corners = find_corners(scale_image, pattern)
    if corners is None:
        raise CalibrationError("Checkerboard missing from the scale photo")
    corrected = cv2.undistortPoints(corners, matrix, dist, P=matrix)
    calibration.mm_per_px = square_mm / corner_spacing_px(corrected, pattern)

    return calibration


@lru_cache(maxsize=1)
def _maps(size, matrix, distortion):
    # Key by values. A newly loaded profile may reuse an object's Python id.
    k = np.asarray(matrix).reshape(3, 3)
    return cv2.initUndistortRectifyMap(k, np.asarray(distortion), None, k, size, cv2.CV_16SC2)


def undistort(image: np.ndarray, calibration: CameraCalibration) -> np.ndarray:
    """
    The frame with lens distortion removed (same size, same camera
    matrix, so mm_per_px stays valid at the frame centre).
    """

    height, width = image.shape[:2]
    if (width, height) != tuple(calibration.image_size):
        raise CalibrationError(
            f"Frame is {width}x{height} px but the calibration was made at "
            f"{calibration.image_size[0]}x{calibration.image_size[1]} px"
        )

    map_x, map_y = _maps((width, height), tuple(calibration.camera_matrix.ravel()),
                         tuple(calibration.dist_coeffs.ravel()))
    return cv2.remap(image, map_x, map_y, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def save_calibration(calibration: CameraCalibration, path: Path = DEFAULT_OUTPUT) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as file:
        file.write(
            "# Generated by python -m inspection.calibration; do not edit.\n"
            "# Camera model for undistort(); mm_per_px goes in machine.yaml.\n"
        )
        yaml.safe_dump(calibration.to_dict(), file, sort_keys=False)
    return path


def load_calibration(path: Path = DEFAULT_OUTPUT) -> Optional[CameraCalibration]:
    """The saved calibration, or None if the camera was never calibrated."""

    path = Path(path)
    if not path.is_file():
        return None
    with path.open(encoding="utf-8") as file:
        try:
            model = CameraCalibration.from_dict(yaml.safe_load(file))
        except (KeyError, TypeError, ValueError, yaml.YAMLError) as exc:
            raise CalibrationError("Invalid camera calibration file") from exc
    _validate_model(model)
    model.dist_coeffs = model.dist_coeffs.ravel()
    return model


def _validate_model(model: CameraCalibration) -> None:
    k, d = model.camera_matrix, model.dist_coeffs
    if (len(model.image_size) != 2 or any(type(n) is not int or n <= 0 for n in model.image_size)
            or k.shape != (3, 3) or not np.isfinite(k).all() or min(k[0, 0], k[1, 1]) <= 0
            or not np.allclose(k[2], [0, 0, 1]) or d.size not in (4, 5, 8, 12, 14)
            or not np.isfinite(d).all() or not 0 <= model.rms_error_px <= 1.0):
        raise CalibrationError("Check camera calibration parameters and reprojection error (maximum 1 px)")


def parse_pattern(text: str) -> tuple[int, int]:
    try:
        columns, rows = (int(part) for part in text.lower().split("x"))
    except ValueError:
        raise argparse.ArgumentTypeError("pattern must look like 9x6") from None
    if columns < 2 or rows < 2:
        raise argparse.ArgumentTypeError("pattern needs at least 2x2 inner corners")
    return columns, rows


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Calibrate the camera from checkerboard frames.")
    parser.add_argument("frames", nargs="+", type=Path, help="Checkerboard photos or a folder of photos")
    parser.add_argument("--pattern", type=parse_pattern, required=True,
                        help="inner corners, columns x rows, e.g. 9x6")
    parser.add_argument("--square-mm", type=float, required=True,
                        help="measured size of one square, mm")
    parser.add_argument("--scale-frame", type=Path,
                        help="flat, square-on frame for mm_per_px (default: auto)")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args(argv)

    paths = []
    for path in args.frames:
        if path.is_dir():
            paths.extend(sorted(p for p in path.iterdir()
                                if p.is_file() and p.suffix.lower() in {".jpg", ".jpeg", ".png", ".webp"}))
        else:
            paths.append(path)
    if not paths:
        parser.error("No calibration photos found")
    images = []
    for path in paths:
        image = cv2.imread(str(path), cv2.IMREAD_GRAYSCALE)
        if image is None:
            parser.error(f"cannot read {path}")
        images.append(image)

    scale = cv2.imread(str(args.scale_frame), cv2.IMREAD_GRAYSCALE) if args.scale_frame else None
    if args.scale_frame and scale is None:
        parser.error(f"cannot read {args.scale_frame}")

    try:
        calibration = calibrate(images, args.pattern, args.square_mm, scale)
    except (CalibrationError, cv2.error) as exc:
        parser.error(str(exc))
    output = save_calibration(calibration, args.output)

    print(f"Frames used: {calibration.frames_used} of {len(images)}")
    print(f"Reprojection error: {calibration.rms_error_px:.3f} px "
          f"({'good' if calibration.rms_error_px < 0.5 else 'check the frames'}: < 0.5 is good)")
    print(f"Distortion k1, k2: {calibration.dist_coeffs[0]:.4f}, {calibration.dist_coeffs[1]:.4f}")
    if calibration.mm_per_px:
        width, height = calibration.image_size
        print(f"mm_per_px: {calibration.mm_per_px:.5f} "
              f"(field of view {width * calibration.mm_per_px:.2f} x "
              f"{height * calibration.mm_per_px:.2f} mm)")
        print(f"\nSet in config/machine.yaml:  camera.mm_per_px: {calibration.mm_per_px:.5f}")
    print(f"Camera model saved to {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
