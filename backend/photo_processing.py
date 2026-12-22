"""Optical corrections for aligned whole-board inspection photos."""
import cv2
import numpy as np

from backend.lab_refinement import jpeg_cleanup, match_focus
from inspection.preprocess import to_gray


def denoise(image, mask):
    """Estimate grain from sensor-scale variation, then filter similar colours only."""
    gray = to_gray(image)
    high = cv2.absdiff(gray, cv2.medianBlur(gray, 3))
    step = max(1, max(gray.shape) // 800)
    samples = high[::step, ::step][mask[::step, ::step] > 0]
    if not samples.size:
        return image
    # JPEG often leaves many completely flat pixels. The upper quartile
    # measures the remaining grain without following isolated sharp edges.
    noise = float(np.percentile(samples, 75))
    if noise < 2:
        return image
    return cv2.bilateralFilter(image, 5, min(32., 6 * noise), 2)


def paired_clahe(left, right, mask):
    """Use a common local histogram so the two colour images stay comparable."""
    a, b = to_gray(left), to_gray(right)
    h, w = a.shape
    # Interleave neighbouring samples from the two views into the same tiles.
    # Outside the overlap, substitute the reference for the black warp border.
    pair = np.empty((h, 2 * w), np.uint8)
    pair[:, ::2] = a
    pair[:, 1::2] = np.where(mask > 0, b, a)
    grid = (max(1, min(32, w // 64)), max(1, min(32, h // 64)))
    enhanced = cv2.createCLAHE(clipLimit=1.5, tileGridSize=grid).apply(pair)
    # CLAHE interpolates between tiles. Adjacent samples with identical
    # luminance must receive exactly the same correction despite rounding.
    np.copyto(enhanced[:, 1::2], enhanced[:, ::2], where=a == b)

    def adjust(image, gray, equalized):
        # Bound luminance shifts and preserve chroma, including coloured traces.
        mixed = cv2.addWeighted(gray, .75, equalized, .25, 0)
        shift = cv2.subtract(mixed, gray, dtype=cv2.CV_16S).clip(-8, 8)
        if image.ndim == 3:
            shift = cv2.merge([shift] * 3)
        return cv2.add(image, shift, dtype=cv2.CV_8U)

    return adjust(left, a, enhanced[:, ::2]), adjust(right, b, enhanced[:, 1::2])


def smooth_chroma(image):
    """Reduce JPEG colour fringes while leaving luminance edges in place."""
    channels = cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb)
    channels[:, :, 1:] = cv2.GaussianBlur(channels[:, :, 1:], (5, 5), 1.2)
    return cv2.cvtColor(channels, cv2.COLOR_YCrCb2BGR)


def prepare_photos(left, right, mask, jpeg):
    """Work on comparison copies only. Keep original pixels for AI and display."""
    def clean_image(image, compressed):
        filtered = denoise(image, mask)
        return jpeg_cleanup(filtered) if compressed else filtered

    left, right = clean_image(left, jpeg[0]), clean_image(right, jpeg[1])
    # Estimate focus only on edges present in both views. Noise on flat
    # areas and a missing component must not determine the blur strength.
    a, b = to_gray(left), to_gray(right)

    def edges(gray):
        smooth = cv2.GaussianBlur(gray, (3, 3), .8)
        return cv2.morphologyEx(smooth, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))

    clean = (mask > 0) & (cv2.absdiff(a, b) < 32) & (cv2.min(edges(a), edges(b)) > 18)
    left, right, _ = match_focus(left, right, clean)
    left, right = paired_clahe(left, right, mask)
    # Match chroma bandwidth even when only one input was JPEG encoded.
    if any(jpeg) and left.ndim == 3:
        left, right = smooth_chroma(left), smooth_chroma(right)
    return left, right


def noise_adjusted_difference(difference, valid, minimum):
    """Raise both seed and growth thresholds locally, leaving the heatmap intact."""
    # Estimate scattered noise, not the magnitude of a coherent missing trace.
    scatter = cv2.absdiff(difference, cv2.medianBlur(difference, 5))
    scatter[valid == 0] = 0
    # Bound individual outliers before averaging across tile boundaries.
    mean = cv2.boxFilter(cv2.min(scatter, 16), cv2.CV_32F, (25, 25))
    penalty = np.rint(np.clip(3 * (mean - 1), 0, minimum / 3)).astype(np.uint8)
    # d - penalty >= threshold is equivalent to d >= threshold + penalty.
    return cv2.subtract(difference, penalty)
