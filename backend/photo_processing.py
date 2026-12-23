"""Optical corrections for aligned whole-board inspection photos."""
import cv2
import numpy as np

from backend.lab_refinement import jpeg_cleanup, match_focus, refine
from inspection.local_comparison import _ssim_loss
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


def chroma_spread(left, right, mask):
    """Measure distributed colour fringes without following isolated defects."""
    stride = max(1, max(mask.shape) // 600)
    sample = np.s_[::stride, ::stride]
    valid = mask[sample] > 0
    if valid.sum() < 1024:
        return 0.
    a, b = (cv2.cvtColor(x[sample], cv2.COLOR_BGR2YCrCb)[:, :, 1:] for x in (left, right))
    difference = a[valid].astype(np.int16) - b[valid]
    # A global colour cast should still be checked by the lighting model.
    deviation = np.abs(difference - np.median(difference, axis=0))
    return float(np.percentile(deviation.max(axis=1), 90))


def smooth_chroma(image, spread=0.):
    """Reduce JPEG colour fringes while leaving luminance edges in place."""
    channels = cv2.cvtColor(image, cv2.COLOR_BGR2YCrCb)
    sigma = 1.2 + np.clip((spread - 10) / 20, 0., .5)
    size = 7 if sigma > 1.2 else 5
    channels[:, :, 1:] = cv2.GaussianBlur(channels[:, :, 1:], (size, size), sigma)
    return cv2.cvtColor(channels, cv2.COLOR_YCrCb2BGR)


def match_sampling(left, right, mask, ratio, spread, loss_fn):
    """Suppress resampling fringes where the two views share the same structure."""
    # Area resampling and camera/JPEG filtering have different point spreads.
    # Bound the additional anti-aliasing to less than one comparison pixel.
    mismatch = 1 - min(ratio, 1 / ratio)
    if spread >= 8:
        mismatch = max(mismatch, .5)
    if mismatch < .2:
        return left, right
    sigma = .4 + .3 * mismatch
    # Compare structure at a common bandwidth. Pixel-scale JPEG ringing
    # around an otherwise identical edge should not protect the ringing.
    a, b = (cv2.GaussianBlur(to_gray(x), (5, 5), .75) for x in (left, right))
    # Keep the original detail around new and missing features.
    protected = (loss_fn(a, b) > .35) | (mask == 0)
    protected = cv2.dilate(protected.astype(np.uint8), np.ones((3, 3), np.uint8)) > 0

    def filter_view(image, sharper):
        blurred = cv2.GaussianBlur(image, (5, 5), sigma + (.1 if sharper else 0.))
        blurred[protected] = image[protected]
        return blurred

    return filter_view(left, ratio > 1.25), filter_view(right, ratio < .8)


def prepare_photos(left, right, mask, jpeg, detail_ratio=1., *, loss_fn=_ssim_loss):
    """Work on comparison copies only. Keep original pixels for AI and display."""
    def clean_image(image, compressed):
        filtered = denoise(image, mask)
        return jpeg_cleanup(filtered) if compressed else filtered

    colour_jpeg = any(jpeg) and left.ndim == 3
    spread = chroma_spread(left, right, mask) if colour_jpeg else 0.
    if colour_jpeg and (spread >= 8 or detail_ratio < .8 or detail_ratio > 1.25):
        left, _ = refine(left, right, mask)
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
    if colour_jpeg:
        left, right = smooth_chroma(left, spread), smooth_chroma(right, spread)
        left, right = match_sampling(left, right, mask, detail_ratio, spread, loss_fn)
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
