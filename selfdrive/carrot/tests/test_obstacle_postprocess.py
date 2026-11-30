#!/usr/bin/env python3
"""TDD unit tests for lightweight 2-wheeler/pedestrian/cone postprocessing."""
import importlib
import numpy as np
import pytest

try:
  _mod = importlib.import_module("openpilot.selfdrive.carrot.obstacle_postprocess")
except ModuleNotFoundError:
  _mod = importlib.import_module("selfdrive.carrot.obstacle_postprocess")

Detection = _mod.Detection
ObstacleSummary = _mod.ObstacleSummary
decode_nanodet_output = _mod.decode_nanodet_output
estimate_ground_distance_m = _mod.estimate_ground_distance_m
evaluate_right_near_obstacles = _mod.evaluate_right_near_obstacles
letterbox_params = _mod.letterbox_params
to_nanodet_input = _mod.to_nanodet_input


def test_detects_right_near_motorcycle_and_returns_closest():
  dets = [
    # Far pedestrian on far right (ignore)
    Detection(cls_name="person", score=0.80, x1=0.80, y1=0.45, x2=0.85, y2=0.56),
    # Near right-side e-bike/motorcycle inside [-0.3, 1.8]m lateral, <25m
    Detection(cls_name="motorcycle", score=0.72, x1=0.54, y1=0.55, x2=0.66, y2=0.80),
    # Car in front (not a 2-wheeler/pedestrian/cone target)
    Detection(cls_name="car", score=0.95, x1=0.42, y1=0.50, x2=0.58, y2=0.75),
  ]
  summary = evaluate_right_near_obstacles(dets)
  assert isinstance(summary, ObstacleSummary)
  assert summary.right_near is True
  assert summary.cls_name == "motorcycle"
  assert summary.count == 1
  assert summary.min_dist_m < 25.0
  assert summary.min_dist_m > 2.0


def test_ignores_low_confidence_and_sky_boxes():
  dets = [
    Detection(cls_name="person", score=0.25, x1=0.52, y1=0.55, x2=0.60, y2=0.80),
    Detection(cls_name="traffic_cone", score=0.90, x1=0.52, y1=0.20, x2=0.56, y2=0.35),
  ]
  summary = evaluate_right_near_obstacles(dets)
  assert summary.right_near is False
  assert summary.count == 0
  assert summary.min_dist_m == 0.0


def test_cone_and_bicycle_on_right_lane_edge_trigger():
  dets = [
    Detection(cls_name="traffic_cone", score=0.68, x1=0.56, y1=0.62, x2=0.62, y2=0.78),
    Detection(cls_name="bicycle", score=0.75, x1=0.51, y1=0.58, x2=0.61, y2=0.85),
  ]
  summary = evaluate_right_near_obstacles(dets)
  assert summary.right_near is True
  assert summary.count == 2
  # Closest one is bicycle (y2=0.85 > 0.78)
  assert summary.cls_name == "bicycle"
  assert summary.min_dist_m == pytest.approx(estimate_ground_distance_m(0.85), abs=1e-2)


def test_decode_nanodet_output_extracts_motorcycle_detection():
  # 2125 anchors: 40x40 (s=8) + 20x20 (s=16) + 10x10 (s=32) + 5x5 (s=64)
  raw = np.zeros((1, 2125, 112), dtype=np.float32)
  # Anchor at stride=16, row=12, col=12 -> idx = 1600 + 12*20 + 12 = 1852
  # Center = (12*16/320, 12*16/320) = (0.6, 0.6)
  idx = 1600 + 12 * 20 + 12
  raw[0, idx, 3] = 0.85  # COCO class 3 = motorcycle
  # Set DFL bin 2 high for all 4 sides -> distance = 2 * 16 = 32 px = 0.10 normalized
  for side in range(4):
    raw[0, idx, 80 + side * 8 + 2] = 10.0

  dets = decode_nanodet_output(raw, score_thresh=0.45)
  assert len(dets) == 1
  d = dets[0]
  assert d.cls_name == "motorcycle"
  assert d.score == pytest.approx(0.85, abs=1e-2)
  assert d.x1 == pytest.approx(0.5, abs=1e-2)
  assert d.x2 == pytest.approx(0.7, abs=1e-2)
  assert d.y2 == pytest.approx(0.7, abs=1e-2)


def test_decode_nanodet_nms_suppresses_lower_score_regardless_of_anchor_order():
  raw = np.zeros((1, 2125, 112), dtype=np.float32)
  idx_low = 1600 + 12 * 20 + 11
  idx_high = 1600 + 12 * 20 + 12
  raw[0, idx_low, 3] = 0.60
  raw[0, idx_high, 3] = 0.90
  for idx in (idx_low, idx_high):
    for side in range(4):
      raw[0, idx, 80 + side * 8 + 4] = 10.0

  dets = decode_nanodet_output(raw, score_thresh=0.45)
  assert len(dets) == 1
  assert dets[0].score == pytest.approx(0.90, abs=1e-2)


def test_decode_nanodet_rejects_invalid_shape_and_supports_car_and_letterbox():
  assert decode_nanodet_output(np.zeros((1, 10, 50), dtype=np.float32)) == []

  rgb = np.zeros((1208, 1928, 3), dtype=np.uint8)
  inp = to_nanodet_input(rgb, input_size=320)
  assert inp.shape == (1, 3, 320, 320)

  scale, pad_x, pad_y = letterbox_params(1208, 1928, 320)
  assert pad_x == 0
  assert pad_y > 0
  assert scale == pytest.approx(320.0 / 1928.0, rel=1e-4)

  raw = np.zeros((1, 2125, 112), dtype=np.float32)
  idx = 1600 + 10 * 20 + 10
  raw[0, idx, 2] = 0.80  # COCO class 2 = car
  for side in range(4):
    raw[0, idx, 80 + side * 8 + 1] = 10.0
  dets = decode_nanodet_output(raw, score_thresh=0.45, orig_shape=(1208, 1928))
  assert len(dets) == 1
  assert dets[0].cls_name == "car"
