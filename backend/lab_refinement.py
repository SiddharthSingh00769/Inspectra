"""Second pass on whole-board candidates. Never modifies the detector inputs."""
from collections import Counter

import cv2
import numpy as np

from inspection.preprocess import to_gray, warp


def background_hint(frame, analysis):
    """Sample the belt just outside the measured outline, before drawing on it."""
    if analysis.located_by != "detected":
        return None
    inside = np.zeros(frame.shape[:2], np.uint8)
    cv2.fillConvexPoly(inside, np.int32(analysis.corners_px), 255)
    ring = cv2.dilate(inside, np.ones((25, 25), np.uint8)) - cv2.dilate(
        inside, np.ones((7, 7), np.uint8))
    samples = frame[ring > 0]
    if len(samples) < 100:
        return None
    colour = np.median(samples, axis=0)
    deviation = np.max(np.abs(samples - colour), axis=1)
    if np.median(deviation) > 20:
        return None
    return colour, np.clip(np.percentile(deviation, 65) * 2, 8, 30)


def exterior(image, hint):
    """Only trust small border-connected intrusions on contrasting boards."""
    h, w = image.shape[:2]
    empty = np.zeros((h, w), bool)
    if hint is None:
        return empty
    colour, radius = hint
    colour = np.asarray(colour, dtype=np.float64)
    similar = cv2.inRange(image, colour - radius, colour + radius)
    if cv2.countNonZero(similar) > .12 * h * w:
        return empty
    # Flood from an added rim. Reject regions reaching well into the board.
    rim = cv2.copyMakeBorder(similar, 1, 1, 1, 1, cv2.BORDER_CONSTANT, value=255)
    cv2.floodFill(rim, None, (0, 0), 128)
    outside = rim[1:-1, 1:-1] == 128
    depth = max(3, round(min(h, w) * .05))
    if outside[depth:-depth, depth:-depth].any() or outside.mean() > .04:
        return empty
    return outside


def refine(left, right, valid):
    """Fit a small residual affine shift on a bounded grid and validate the fit."""
    h, w = valid.shape
    scale = min(1., 1200 / max(h, w))
    size = round(w*scale), round(h*scale)
    if min(size) < 40:
        return left, 0.
    a, b = (cv2.resize(to_gray(x), size, interpolation=cv2.INTER_AREA) for x in (left, right))
    use = cv2.resize(valid, size, interpolation=cv2.INTER_NEAREST)
    before = cv2.mean(cv2.absdiff(a, b), mask=use)[0]
    if before < .1:
        return left, 0.
    try:
        _, matrix = cv2.findTransformECC(b, a, np.eye(2, 3, dtype=np.float32),
                                         cv2.MOTION_AFFINE, (3, 30, 1e-5), use, 5)
    except cv2.error:
        return left, 0.
    corners = np.float32([[0, 0], [0, size[1]], [size[0], 0], size])
    offset = np.linalg.norm(cv2.transform(corners[None], matrix)[0] - corners, axis=1).max() / scale
    if not .03 < offset <= 2:
        return left, 0.
    def apply(image, dims):
        return cv2.warpAffine(image, matrix, dims, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                              borderMode=cv2.BORDER_REPLICATE)
    if cv2.mean(cv2.absdiff(apply(a, size), b), mask=use)[0] >= before * .99:
        return left, 0.
    matrix[:, 2] /= scale
    return apply(left, (w, h)), float(offset)


def local_exposure(left, right, clean):
    """Estimate a smooth luminance field using only unaffected pixels."""
    h, w = clean.shape
    size = (max(2, min(16, w//48)), max(2, min(16, h//48)))
    delta = cv2.subtract(to_gray(right), to_gray(left), dtype=cv2.CV_32F)
    use = clean & (np.abs(delta) <= 20)
    def shrink(x):
        return cv2.resize(x, size, interpolation=cv2.INTER_AREA)
    weight = shrink(use.astype(np.float32))
    delta[~use] = 0
    field = shrink(delta) / np.maximum(weight, .3)
    field[weight < .3] = 0
    field = cv2.GaussianBlur(field, (3, 3), .7).clip(-12, 12)
    peak = float(np.max(np.abs(field)))
    if peak < 1.5:
        return left, 0.
    shift = np.rint(cv2.resize(field, (w, h))).astype(np.int16)
    return np.clip(left.astype(np.int16) + shift[:, :, None], 0, 255).astype(np.uint8), peak


def match_focus(left, right, clean):
    """Match edge sharpness on shared detail, keeping the original evidence intact."""
    h, w = clean.shape
    step = max(1, round(max(h, w)/1000))
    a, b = (to_gray(x) for x in (left, right))
    def strength(gray):
        return cv2.convertScaleAbs(cv2.Laplacian(gray, cv2.CV_16S))[::step, ::step]
    x, y = strength(a), strength(b)
    use = clean[::step, ::step] & (np.maximum(x, y) > 12)
    if use.sum() < 150:
        return left, right, 0.
    sx, sy = (np.percentile(v[use], 75) for v in (x, y))
    if min(sx, sy) < 3 or max(sx, sy) < 1.2 * min(sx, sy):
        return left, right, 0.
    target = min(sx, sy)
    source = a if sx > sy else b
    best = max(sx, sy) - target
    sigma = 0.
    for s in (.45, .7, 1.):
        value = np.percentile(strength(cv2.GaussianBlur(source, (0, 0), s))[use], 75)
        if abs(value - target) < best:
            sigma, best = s, abs(value - target)
    if not sigma:
        return left, right, 0.
    if sx > sy:
        left = cv2.GaussianBlur(left, (0, 0), sigma)
    else:
        right = cv2.GaussianBlur(right, (0, 0), sigma)
    return left, right, sigma


def jpeg_cleanup(image):
    """Estimate weak ringing in flat areas, away from pad and trace edges."""
    gray = to_gray(image)
    gradient = cv2.morphologyEx(gray, cv2.MORPH_GRADIENT, np.ones((3, 3), np.uint8))
    flat = gradient < 24
    samples = cv2.absdiff(gray, cv2.medianBlur(gray, 3))[flat]
    noise = float(np.percentile(samples, 90)) if samples.size else 0.
    smooth = cv2.bilateralFilter(image, 5, min(20., 10 + 2 * noise), 2)
    limit = min(6, 3 + round(noise))
    corrected = cv2.max(cv2.subtract(image, (limit,) * 4),
                        cv2.min(smooth, cv2.add(image, (limit,) * 4)))
    corrected[~flat] = image[~flat]
    return corrected


def highlights(image):
    low = np.min(image, axis=2)
    return (low >= 235) & (np.max(image, axis=2) - low < 20)


def describe_change(reference, capture, pixels, glare):
    """Geometric hints, not component identification or an AI diagnosis."""
    points = cv2.findNonZero(pixels)
    if points is None:
        return "Uncertain"
    (_, _), (u, v), _ = cv2.minAreaRect(points)
    elongation = (max(u, v)+1) / (min(u, v)+1)
    area = len(points)
    if area <= 4:
        return "Speck"
    if elongation >= 4:
        return "Line or scratch"
    x, y, w, h = cv2.boundingRect(points)
    rectangular = area >= .82 * w * h and min(w, h) >= 4
    if not rectangular and np.count_nonzero(glare & (pixels > 0)) > area * .5:
        return "Possible glare"
    if rectangular:
        # Check whether a rectangular footprint lost its contrast against
        # the surrounding board, even when the component itself is flat.
        def contrast(gray):
            patch = gray[y:y+h, x:x+w]
            rim = np.concatenate([gray[0], gray[-1], gray[:, 0], gray[:, -1]])
            return abs(float(np.median(patch)) - float(np.median(rim)))
        if contrast(reference) - contrast(capture) > 25:
            return "Possible missing part"
        if np.median(reference[pixels > 0]) >= 165:
            return "Bright pad change"
        return "Component-like change"
    return "Surface change"


def assess(processed, region, tiles, settings, exteriors, jpeg, metrics, record):
    """Cross-check baseline candidates without turning an uncertain result into a pass."""
    left, right = processed["left"], processed["right"]
    valid = processed["mask"]
    mask = region["threshold_image"]
    h, w = mask.shape
    background = exteriors[0] & (warp(exteriors[1].astype(np.uint8), region["alignment_transform"],
                                      (w, h), cv2.INTER_NEAREST) > 0)
    active = (valid > 0) & ~background
    clean = active & (cv2.dilate(mask, np.ones((5, 5), np.uint8)) == 0)
    left, shift = refine(left, right, active.astype(np.uint8)*255)
    if settings.match_lighting and region["lighting_matched"]:
        left, exposure = local_exposure(left, right, clean)
    else:
        exposure = 0.
    # Production has already corrected the images before candidate detection.
    # The lab still offers its original baseline and optional second pass.
    if tiles.photo_jpeg is None:
        if jpeg[0]:
            left = jpeg_cleanup(left)
        if jpeg[1]:
            right = jpeg_cleanup(right)
        left, right, sigma = match_focus(left, right, clean)
        metrics["Focus blur"] = f"{sigma:.2f} px"
    metrics["Refinement"] = f"{shift:.2f} px"
    metrics["Exposure correction"] = f"{exposure:.1f} levels"
    metrics["JPEG correction"] = ("Both" if all(jpeg) else "Golden" if jpeg[0]
                                  else "Inspection" if jpeg[1] else "Off")
    metrics["Excluded background"] = f"{background.mean():.2%}"
    if record:
        record("Matched detail", left, right, ("Adjusted golden", "Adjusted inspection"))
    glare = (highlights(left) ^ highlights(right)) & active
    if record:
        overlay = right.copy()
        overlay[~active] = (75, 75, 75)
        overlay[glare] = (255, 190, 0)
        record("Exclusions", active.astype(np.uint8)*255, overlay,
               ("White · compared area", "Blue · possible reflections"))
    # On a matched JPEG grid, two pixels can cover an entire drill hole.
    # Keep a one-pixel allowance for rounding after subpixel refinement.
    radius = max(1 if any(jpeg) else 2, settings.edge_tolerance_px)
    delta = tiles.difference(left, right, settings.colour_difference, radius)
    np.maximum(delta, tiles.difference(right, left, settings.colour_difference, radius), out=delta)
    support = (delta >= settings.min_difference) & active
    a, b = to_gray(left), to_gray(right)
    selected, types = [], Counter()
    for defect in region["defects"]:
        x, y, u, v = map(round, defect["bbox_px"])
        bounds = np.s_[max(0,y-4):v+4, max(0,x-4):u+4]
        box = np.s_[y:v, x:u]
        changed = (mask[box] > 0) & active[box]
        count = np.count_nonzero(changed)
        if not count:
            continue
        pixels = np.zeros(mask[bounds].shape, np.uint8)
        dy, dx = min(4,y), min(4,x)
        pixels[dy:dy+v-y, dx:dx+u-x] = changed
        kind = describe_change(a[bounds], b[bounds], pixels, glare[bounds])
        votes = np.count_nonzero(changed & support[box])
        # Specular variation alone cannot confirm a missing pad. Protect
        # thin cuts and rectangular footprints from area-based voting.
        if kind == "Possible glare":
            types[kind] += 1
            continue
        if kind == "Surface change" and defect.get("area_px", count) < 1:
            # A subpixel contour without a coherent line is ambiguous.
            # Keep it in All candidates; alone it requires manual review.
            types["Subpixel fragment"] += 1
            continue
        if kind == "Line or scratch":
            keep = votes >= max(3, .35 * count)
        elif kind == "Possible missing part":
            keep = True
        elif kind == "Bright pad change":
            # A dark gap in a bright rectangular pad needs inspection even
            # when the original pad was saturated.
            keep = votes >= .5 * count and np.any(changed & support[box] & (b[box] < 215))
        else:
            keep = kind != "Speck" and votes >= .5 * count
        if not keep and any(jpeg) and count >= 5 and kind != "Bright pad change":
            # A two-pixel neighbourhood can span both sides of a thin cut.
            # Verify its local structure directly before dropping the finding.
            # Require a coherent added or missing feature; JPEG ringing tends
            # to alternate in sign along edges that still have similar SSIM.
            loss = tiles.loss(a[bounds], b[bounds])
            delta_y = b[bounds].astype(np.int16) - a[bounds]
            structural = (pixels > 0) & (loss > .35) & ~glare[bounds]
            contrast = settings.min_difference * .5
            support_count = max(np.count_nonzero(structural & (delta_y >= contrast)),
                                np.count_nonzero(structural & (delta_y <= -contrast)))
            keep = support_count >= max(5, .35 * count)
        if keep:
            types[kind] += 1
            selected.append(defect)
    metrics["Shape hints"] = ", ".join(f"{k} × {v}" for k,v in types.items()) or "None"
    return selected
