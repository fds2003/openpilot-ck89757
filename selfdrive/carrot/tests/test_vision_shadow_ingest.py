#!/usr/bin/env python3
"""TDD unit tests for amap_navi UDP 4213 shadow obstacle ingest and rate-limited logging."""
import importlib
from pathlib import Path
import types

try:
  _mod = importlib.import_module("openpilot.selfdrive.carrot.vision_shadow")
except ModuleNotFoundError:
  _mod = importlib.import_module("selfdrive.carrot.vision_shadow")

apply_lane_shadow_payload = _mod.apply_lane_shadow_payload
reset_lane_shadow = _mod.reset_lane_shadow

ROOT = Path(__file__).resolve().parents[3]
AMAP_NAVI = ROOT / "selfdrive" / "carrot" / "amap_navi.py"


def _make_shared_data():
  return types.SimpleNamespace(
    left_lane=0,
    right_lane=0,
    obs_right_shadow=False,
    obs_dist_shadow=0.0,
    obs_cls_shadow="",
    obs_shadow_ts=0.0,
    obs_shadow_log_ts=None,
  )


def test_apply_lane_shadow_payload_records_state_and_rate_limits_logs():
  sd = _make_shared_data()
  logs = []

  # First observation shortly after boot (<2s) must still log immediately
  apply_lane_shadow_payload(
    sd,
    {"left_lane": 1, "right_lane": 0, "obs_right": 1, "obs_dist": 7.4, "obs_cls": "motorcycle"},
    now=0.8,
    log_fn=logs.append,
  )
  assert sd.left_lane == 1
  assert sd.right_lane == 0
  assert sd.obs_right_shadow is True
  assert sd.obs_dist_shadow == 7.4
  assert sd.obs_cls_shadow == "motorcycle"
  assert sd.obs_shadow_ts == 0.8
  assert len(logs) == 1
  assert "[vision-shadow]" in logs[0]
  assert "motorcycle" in logs[0]
  assert "7.4" in logs[0]

  # Second observation within 2s window should update state but suppress duplicate log
  apply_lane_shadow_payload(
    sd,
    {"left_lane": 1, "right_lane": 1, "obs_right": 1, "obs_dist": 6.2, "obs_cls": "bicycle"},
    now=1.5,
    log_fn=logs.append,
  )
  assert sd.obs_dist_shadow == 6.2
  assert sd.obs_cls_shadow == "bicycle"
  assert len(logs) == 1

  # Third observation after 2s window emits a new log
  apply_lane_shadow_payload(
    sd,
    {"left_lane": 1, "right_lane": 1, "obs_right": 1, "obs_dist": 5.1, "obs_cls": "person"},
    now=3.0,
    log_fn=logs.append,
  )
  assert len(logs) == 2

  # Reset clears all shadow fields including timestamp
  reset_lane_shadow(sd)
  assert sd.left_lane == 0
  assert sd.right_lane == 0
  assert sd.obs_right_shadow is False
  assert sd.obs_dist_shadow == 0.0
  assert sd.obs_cls_shadow == ""
  assert sd.obs_shadow_ts == 0.0
  assert sd.obs_shadow_log_ts is None


def test_null_obs_fields_do_not_drop_lane_update():
  sd = _make_shared_data()
  apply_lane_shadow_payload(
    sd,
    {"left_lane": 2, "right_lane": None, "obs_right": None, "obs_dist": None, "obs_cls": None},
    now=10.0,
  )
  assert sd.left_lane == 2
  assert sd.right_lane == 0
  assert sd.obs_right_shadow is False
  assert sd.obs_dist_shadow == 0.0
  assert sd.obs_cls_shadow == ""


def test_amap_navi_wires_shadow_helper_under_lock():
  text = AMAP_NAVI.read_text(encoding="utf-8")
  assert "apply_lane_shadow_payload" in text
  assert "reset_lane_shadow" in text
  assert "with self._lock:\n                  shadow_log = apply_lane_shadow_payload" in text
  assert "with self._lock:\n            reset_lane_shadow" in text
