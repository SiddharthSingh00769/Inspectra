"""Small residual geometry and structural evidence in the globally aligned frame."""

import cv2
import numpy as np

from inspection.preprocess import to_gray


def local_reference(capture, reference, mask, limit):
    """Move only the reference, using motion shared by neighbouring features.

    Forward/backward checks reject disappearing features. An isolated displaced
    part must not be able to drag its own reference into place.
    """
    h, w = mask.shape
    if min(h, w) < 128 or limit <= 0:
        return reference
    a, b = to_gray(capture), to_gray(reference)
    corners = cv2.goodFeaturesToTrack(a, 1600, .015, 9, mask=mask, blockSize=5)
    if corners is None or len(corners) < 24:
        return reference
    params = dict(winSize=(25, 25), maxLevel=1,
                  criteria=(cv2.TERM_CRITERIA_COUNT | cv2.TERM_CRITERIA_EPS, 15, .03))
    dst, forward, err = cv2.calcOpticalFlowPyrLK(a, b, corners, None, **params)
    back, reverse, _ = cv2.calcOpticalFlowPyrLK(b, a, dst, None, **params)
    delta = (dst - corners).reshape(-1, 2)
    ok = ((forward & reverse).ravel() > 0) & (err.ravel() < 18)
    ok &= np.linalg.norm((back-corners).reshape(-1, 2), axis=1) < .45
    ok &= np.linalg.norm(delta, axis=1) <= limit
    if ok.sum() < 24 or np.percentile(np.linalg.norm(delta[ok], axis=1), 90) < .35:
        return reference
    rows, cols = max(3, round(h/128)), max(3, round(w/128))
    xy = (corners[ok, 0] * [cols/w, rows/h]).astype(int)
    ids = xy[:, 1] * cols + xy[:, 0]
    flow = np.zeros((rows, cols, 2), np.float32)
    weights = np.zeros((rows, cols), np.float32)
    moves = delta[ok]
    for index in np.unique(ids):
        group = moves[ids == index]
        if len(group) < 4:
            continue
        median = np.median(group, axis=0)
        if np.median(np.linalg.norm(group - median, axis=1)) > .65:
            continue
        row, col = divmod(index, cols)
        flow[row, col] = median
        weights[row, col] = 1
    # Require neighbouring support. Fade to zero in unsampled areas.
    window = np.ones((3, 3), np.float32)
    window[1, 1] = 0
    count = cv2.filter2D(weights, -1, window, borderType=cv2.BORDER_CONSTANT)
    avg = cv2.filter2D(flow, -1, window, borderType=cv2.BORDER_CONSTANT) / np.maximum(1, count[..., None])
    supported = (count >= 2) & (weights > 0) & (np.linalg.norm(flow-avg, axis=2) < 1.1)
    if supported.sum() < 3:
        return reference
    flow[~supported] = 0
    coords = cv2.resize(flow, (w, h))
    coords[:, :, 0] += np.arange(w, dtype=np.float32)
    coords[:, :, 1] += np.arange(h, dtype=np.float32)[:, None]
    return cv2.remap(reference, coords, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _ssim_loss(a, b):
    """1 - SSIM for 8-bit luminance, using local means and covariances."""
    def mean(x):
        return cv2.GaussianBlur(x, (11, 11), 1.5)

    x, y = a.astype(np.float32), b.astype(np.float32)
    u, v = mean(x), mean(y)
    contrast = (2*(mean(x*y) - u*v) + 7.65**2) / (
        np.maximum(mean(x*x) - u*u, 0) + np.maximum(mean(y*y) - v*v, 0) + 7.65**2)
    return np.clip(1 - contrast * (2*u*v + 2.55**2) / (u*u + v*v + 2.55**2), 0, 1)


def _edges(gray):
    return cv2.magnitude(cv2.Sobel(gray, cv2.CV_32F, 1, 0, scale=.25),
                         cv2.Sobel(gray, cv2.CV_32F, 0, 1, scale=.25))


def coarse_support(a, b, minimum, loss_fn=_ssim_loss):
    """Keep the half-resolution sampling grid anchored to the whole board."""
    h, w = a.shape
    small = (max(1, w//2), max(1, h//2))
    x, y = (cv2.resize(img, small, interpolation=cv2.INTER_AREA) for img in (a, b))
    coarse = loss_fn(x, y)
    broad = (coarse > .22) & (cv2.absdiff(x, y) >= minimum * .65)
    return cv2.resize(broad.astype(np.uint8), (w, h), interpolation=cv2.INTER_NEAREST) > 0


def structural_evidence(capture, reference, difference, threshold, minimum, tolerance,
                        *, support=None):
    """Combine two scales before labelling, so both scales produce one box.

    A weak change needs intensity, altered structure and a new or missing
    edge. Never let SSIM alone report a change in a flat or noisy patch.
    """
    a, b = to_gray(capture), to_gray(reference)
    if support is None:
        support = coarse_support(a, b, minimum)
    # Large smooth changes can have strong structural evidence only at
    # their perimeter. Grow into them through the lower pixel threshold.
    fine = _ssim_loss(a, b)
    first, second = _edges(a), _edges(b)
    radius = max(1, min(3, tolerance))
    kernel = cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2*radius+1, 2*radius+1))
    changed = np.maximum(first - cv2.dilate(second, kernel), second - cv2.dilate(first, kernel))
    edge = cv2.dilate(changed, np.ones((5, 5), np.uint8)) > 12
    # A single golden photo provides a spatial prior, not measured variance.
    # Raise the seed threshold slightly at highlights and high-gradient
    # contours if the local structure still agrees.
    reflective = (b >= 215) | (second > 35)
    uncertainty = cv2.blur(reflective.astype(np.float32), (7, 7))
    extra = 8 * uncertainty * np.clip(1 - 4*fine, 0, 1)
    seeds = difference >= threshold + extra
    weak = difference >= minimum
    lower = (difference >= .65 * minimum) & (fine > .18)
    seeds |= lower & edge & ((fine > .40) | support)
    weak |= lower & (edge | support)
    return seeds, weak
