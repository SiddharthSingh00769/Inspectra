"""Align once, then compare overlapping high-resolution patches."""
from dataclasses import dataclass
from math import ceil, floor

import cv2
import numpy as np

from inspection.defect_detection import difference_map
from inspection.local_comparison import _ssim_loss, coarse_support, structural_evidence
from inspection.preprocess import align, to_gray
from backend.photo_processing import noise_adjusted_difference, prepare_photos


def comparison_scale(reference, photo, canonical, *, jpeg=False):
    # Upsampling a low-detail JPEG also magnifies its blocks and ringing.
    # Use the common optical resolution when both native scales are known.
    if jpeg:
        return min(canonical, reference, photo)
    return min(canonical, max(reference, photo))


def scale_settings(settings, ratio):
    """Keep physical area and distance tolerances from growing at lower scales."""
    def kernel(size):
        return 1 + 2 * floor((size // 2) * ratio)

    return settings.replace(
        min_blob_area=settings.min_blob_area * ratio**2,
        edge_tolerance_px=floor(settings.edge_tolerance_px * ratio),
        local_alignment_px=settings.local_alignment_px * ratio,
        blur_kernel=kernel(settings.blur_kernel),
        morphology_kernel=kernel(settings.morphology_kernel),
    )


@dataclass(frozen=True)
class TileComparison:
    # Adjacent cores see 32 shared pixels. Each side covers the maximum
    # lab edge tolerance (10), SSIM radius (5) and edge filters (6).
    size: int = 1024
    padding: int = 16
    # The lab's baseline comparison leaves these corrections off.
    photo_jpeg: tuple[bool, bool] | None = None
    detail_ratio: float = 1.

    @property
    def preprocess_before_lighting(self):
        return any(self.photo_jpeg or ())

    def preprocess(self, reference, capture, mask):
        if self.photo_jpeg is None:
            return reference, capture
        return prepare_photos(reference, capture, mask, self.photo_jpeg, self.detail_ratio,
                              loss_fn=self.loss)

    def threshold_input(self, difference, valid, minimum):
        if self.photo_jpeg is None:
            return difference
        return noise_adjusted_difference(difference, valid, minimum)

    def grid(self, shape):
        h, w = shape[:2]
        return ceil(w / self.size), ceil(h / self.size)

    def patches(self, shape):
        h, w = shape[:2]
        for y in range(0, h, self.size):
            for x in range(0, w, self.size):
                top, left = max(0, y-self.padding), max(0, x-self.padding)
                bottom, right = min(h, y+self.size), min(w, x+self.size)
                patch = np.s_[top:bottom+self.padding, left:right+self.padding]
                core = np.s_[y-top:bottom-top, x-left:right-left]
                yield patch, core, np.s_[y:bottom, x:right]

    @staticmethod
    def prepare(image, image_px_per_mm, reference, canonical_px_per_mm):
        # board_at() has put both photos in the same physical coordinate system.
        if image_px_per_mm != canonical_px_per_mm or image.shape != reference.shape:
            raise ValueError("Comparison requires matching board grids")
        return align(image, reference)

    def difference(self, capture, reference, colour, tolerance):
        result = np.empty(capture.shape[:2], np.uint8)
        for patch, core, dst in self.patches(result.shape):
            result[dst] = difference_map(capture[patch], reference[patch], colour, tolerance)[core]
        return result

    def persistent_changes(self, left, right, detail, ppm, mask, defects, settings):
        """Rank low-detail previews only. Never replace the original mask or findings."""
        if not defects:
            return []
        # Approximate resampling blur on the sharper view only. A source
        # pixel spans ppm/detail pixels on the shared comparison grid.
        footprints = [max(1., ppm / d) for d in detail]
        sigma = min(2., .6 * abs(footprints[0]**2 - footprints[1]**2)**.5)
        if sigma > .2:
            if footprints[0] < footprints[1]:
                left = cv2.GaussianBlur(left, (0, 0), sigma)
            else:
                right = cv2.GaussianBlur(right, (0, 0), sigma)

        # Each independently rectified crop can move an edge by one pixel.
        radius = max(settings.edge_tolerance_px, min(3, 2 * round(max(footprints))))
        # Check both directions so missing details count as well as added ones.
        delta = self.difference(right, left, settings.colour_difference, radius)
        np.maximum(delta, self.difference(left, right, settings.colour_difference, radius), out=delta)
        supported = (delta >= settings.min_difference) & (mask > 0)
        persistent = []
        for defect in defects:
            x, y, x2, y2 = map(round, defect["bbox_px"])
            area = np.s_[y:y2, x:x2]
            changed = np.count_nonzero(mask[area])
            if changed and 2 * np.count_nonzero(supported[area]) >= changed:
                persistent.append(defect)
        return persistent

    def loss(self, a, b):
        result = np.empty(a.shape, np.float32)
        for patch, core, dst in self.patches(a.shape):
            result[dst] = _ssim_loss(a[patch], b[patch])[core]
        return result

    def similarity(self, left, right, mask):
        a, b = to_gray(left), to_gray(right)
        total = 0.
        for patch, core, dst in self.patches(mask.shape):
            loss = _ssim_loss(a[patch], b[patch])[core]
            total += loss[mask[dst] > 0].sum(dtype=np.float64)
        return 1 - total / cv2.countNonZero(mask)

    def evidence(self, capture, reference, difference, threshold, minimum, tolerance):
        # One global threshold and coarse grid, including odd-sized edges.
        # Stitch before connected components, morphology, area and grouping.
        a, b = to_gray(capture), to_gray(reference)
        support = coarse_support(a, b, minimum, self.loss)
        strong = np.empty(a.shape, bool)
        weak = np.empty_like(strong)
        for patch, core, dst in self.patches(a.shape):
            seeds, grow = structural_evidence(a[patch], b[patch], difference[patch],
                                              threshold, minimum, tolerance, support=support[patch])
            strong[dst], weak[dst] = seeds[core], grow[core]
        return strong, weak
