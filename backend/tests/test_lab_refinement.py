"""Controlled optical nuisances and known changes, independent of cloud services."""
import cv2
import numpy as np

from backend import lab_refinement as enhanced
from backend import opencv_lab as lab


def test_geometry_sharpness_and_exposure():
    rng = np.random.default_rng(3)
    left = rng.integers(45, 200, (240, 320, 3), dtype=np.uint8)
    left = cv2.GaussianBlur(left, (5, 5), .9)
    valid = np.full(left.shape[:2], 255, np.uint8)
    right = cv2.warpAffine(left, np.float32([[1, 0, .65], [0, 1, -.43]]),
                           (320, 240), borderMode=cv2.BORDER_REPLICATE)
    adjusted, shift = enhanced.refine(left, right, valid)
    assert .2 < shift < 2
    assert cv2.norm(adjusted, right) < cv2.norm(left, right)
    blurry = cv2.GaussianBlur(left, (0, 0), .9)
    a, b, sigma = enhanced.match_focus(left, blurry, valid > 0)
    assert sigma > 0 and cv2.norm(a, b) < cv2.norm(left, blurry)
    shaded = left + np.linspace(0, 12, 320, dtype=np.uint8)[None, :, None]
    corrected, peak = enhanced.local_exposure(left, shaded, valid > 0)
    assert 0 < peak <= 12 and cv2.norm(corrected, shaded) < cv2.norm(left, shaded)


def test_background_and_jpeg():
    a = np.full((200, 300, 3), 50, np.uint8)
    a[:6, :20] = 200
    a[80:90, 150:160] = 200
    mask = enhanced.exterior(a, (np.float64([200]*3), 10))
    assert mask[:6, :20].all() and not mask[85, 155]
    assert not enhanced.exterior(a, (np.float64([50]*3), 10)).any()
    a[120, 100] = 56
    corrected = enhanced.jpeg_cleanup(a)
    assert cv2.absdiff(a, corrected).max() <= 5
    assert corrected[120, 100, 0] < 56
    assert corrected[85, 155, 0] == 200


def test_added_line_missing_part_pad_glare_and_background():
    a = np.full((160, 220, 3), 120, np.uint8)
    a[20:42, 30:64] = 20
    a[90:120, 15:42] = 240
    b = a.copy()
    b[20:42, 30:64] = 120
    b[98:104, 25:34] = 30
    b[80:121, 135:137] = 20
    cv2.circle(b, (165, 35), 11, (255, 255, 255), -1)
    b[:6, :6] = 30
    bg = np.zeros(a.shape[:2], bool)
    bg[:6, :6] = True
    boxes = [(30,20,64,42), (25,98,34,104), (135,80,137,121), (154,24,177,47), (0,0,6,6)]
    region = dict(threshold_image=cv2.absdiff(a,b)[:,:,0], lighting_matched=True,
                  alignment_transform=np.eye(2,3), defects=[dict(bbox_px=x) for x in boxes])
    processed = dict(left=a, right=b, mask=np.full(a.shape[:2], 255, np.uint8))
    metrics = {}
    kept = enhanced.assess(processed, region, lab.TileComparison(), lab.settings,
                           [bg,bg], [False,False], metrics, lambda *args: None)
    assert [item["bbox_px"] for item in kept] == boxes[:3]
    for kind in ("Possible missing part", "Bright pad change", "Line or scratch", "Possible glare"):
        assert kind in metrics["Shape hints"]
