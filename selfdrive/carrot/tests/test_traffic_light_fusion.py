#!/usr/bin/env python3
"""TDD unit tests for dual-source traffic light fusion (local vision ROI + AmapNavi-Reborn)."""
import importlib

try:
  _mod = importlib.import_module("openpilot.selfdrive.carrot.traffic_light_fusion")
except ModuleNotFoundError:
  _mod = importlib.import_module("selfdrive.carrot.traffic_light_fusion")

LIGHT_GREEN = _mod.LIGHT_GREEN
LIGHT_OFF = _mod.LIGHT_OFF
LIGHT_RED = _mod.LIGHT_RED
LIGHT_YELLOW = _mod.LIGHT_YELLOW
fuse_traffic_light = _mod.fuse_traffic_light


def test_vision_works_independently_when_amap_disabled_or_offline():
  assert fuse_traffic_light(
    amap_state=LIGHT_OFF, amap_alive=False,
    vision_state=LIGHT_RED, vision_conf=0.82, vision_alive=True,
  ) == LIGHT_RED
  assert fuse_traffic_light(
    amap_state=LIGHT_OFF, amap_alive=False,
    vision_state=LIGHT_GREEN, vision_conf=0.76, vision_alive=True,
  ) == LIGHT_GREEN
  assert fuse_traffic_light(
    amap_state=LIGHT_OFF, amap_alive=False,
    vision_state=LIGHT_RED, vision_conf=0.40, vision_alive=True,
  ) == LIGHT_OFF


def test_amap_fallback_when_vision_disabled_or_low_confidence():
  assert fuse_traffic_light(
    amap_state=LIGHT_RED, amap_alive=True,
    vision_state=LIGHT_OFF, vision_conf=0.0, vision_alive=False,
  ) == LIGHT_RED
  assert fuse_traffic_light(
    amap_state=LIGHT_GREEN, amap_alive=True,
    vision_state=LIGHT_RED, vision_conf=0.45, vision_alive=True,
  ) == LIGHT_GREEN


def test_red_safety_priority_when_both_sources_active():
  assert fuse_traffic_light(
    amap_state=LIGHT_GREEN, amap_alive=True,
    vision_state=LIGHT_RED, vision_conf=0.72, vision_alive=True,
  ) == LIGHT_RED


def test_high_confidence_vision_green_clears_stale_amap_red():
  assert fuse_traffic_light(
    amap_state=LIGHT_RED, amap_alive=True,
    vision_state=LIGHT_GREEN, vision_conf=0.70, vision_alive=True,
  ) == LIGHT_RED
  assert fuse_traffic_light(
    amap_state=LIGHT_RED, amap_alive=True,
    vision_state=LIGHT_GREEN, vision_conf=0.88, vision_alive=True,
  ) == LIGHT_GREEN


def test_amap_off_and_vision_green_uses_vision():
  assert fuse_traffic_light(
    amap_state=LIGHT_OFF, amap_alive=True,
    vision_state=LIGHT_GREEN, vision_conf=0.75, vision_alive=True,
  ) == LIGHT_GREEN


def test_yellow_light_treated_conservatively_as_red():
  assert fuse_traffic_light(
    amap_state=LIGHT_GREEN, amap_alive=True,
    vision_state=LIGHT_YELLOW, vision_conf=0.85, vision_alive=True,
  ) == LIGHT_RED


def test_amap_left_turn_green_not_overridden_by_straight_vision_red():
  assert fuse_traffic_light(
    amap_state=3, amap_alive=True,
    vision_state=LIGHT_RED, vision_conf=0.90, vision_alive=True,
    amap_left_turn=True,
  ) == 3


def test_stale_vision_timestamp_falls_back_to_amap():
  assert fuse_traffic_light(
    amap_state=LIGHT_GREEN, amap_alive=True,
    vision_state=LIGHT_RED, vision_conf=0.95, vision_alive=True,
    vision_ts=10.0, now=15.0, vision_timeout=3.0,
  ) == LIGHT_GREEN
