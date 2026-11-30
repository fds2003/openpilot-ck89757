#!/usr/bin/env python3
"""TDD: lane_runner 回传 amap_navi 的 UDP 载荷契约。"""
import importlib
import json

try:
  _mod = importlib.import_module("openpilot.selfdrive.carrot.lane_protocol")
except ModuleNotFoundError:
  _mod = importlib.import_module("selfdrive.carrot.lane_protocol")

LANE_UDP_HOST = _mod.LANE_UDP_HOST
LANE_UDP_PORT = _mod.LANE_UDP_PORT
build_lane_payload = _mod.build_lane_payload


def test_target_is_local_4213():
  # 不能发往 LAN 广播，否则会绕过 amap_navi 的唯一发布者路径
  assert LANE_UDP_HOST == "127.0.0.1"
  assert LANE_UDP_PORT == 4213


def test_payload_matches_amap_navi_lane_contract():
  payload = json.loads(build_lane_payload(left_solid=True, right_solid=False, valid=True))
  assert payload["resp"] == "lane"
  assert payload["port"] == 4212
  assert payload["left_lane"] == 1
  assert payload["right_lane"] == 0
  assert payload["lane_valid"] == 1
  assert payload["sup_lidar_l"] == 0
  assert payload["sup_lidar_r"] == 0


def test_invalid_when_no_line():
  payload = json.loads(build_lane_payload(left_solid=False, right_solid=False, valid=False))
  assert payload["lane_valid"] == 0


def test_optional_obstacle_fields_backward_compatible():
  payload = json.loads(build_lane_payload(
    left_solid=False, right_solid=True, valid=True,
    obs_right=True, obs_dist=8.46, obs_cls="motorcycle",
  ))
  assert payload["right_lane"] == 1
  assert payload["obs_right"] == 1
  assert payload["obs_dist"] == 8.5
  assert payload["obs_cls"] == "motorcycle"


def test_none_obs_dist_does_not_raise():
  payload = json.loads(build_lane_payload(
    left_solid=True, right_solid=False, valid=True,
    obs_right=False, obs_dist=None, obs_cls="",
  ))
  assert payload["left_lane"] == 1
  assert "obs_right" not in payload
