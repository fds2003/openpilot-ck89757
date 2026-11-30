#!/usr/bin/env python3
"""lane_runner -> amap_navi (UDP 4213) 影子观测数据消费辅助函数（纯标准库）。"""
import time


SHADOW_LOG_INTERVAL_S = 2.0


def _to_int(value, default=0) -> int:
  if value is None:
    return default
  try:
    return int(value)
  except (TypeError, ValueError):
    return default


def _to_float(value, default=0.0) -> float:
  if value is None:
    return default
  try:
    return float(value)
  except (TypeError, ValueError):
    return default


def _parse_lane_flag(value) -> int:
  parsed = _to_int(value, 0)
  return 0 if parsed < 1 else parsed


def apply_lane_shadow_payload(shared_data, json_obj, now=None, log_fn=None) -> str | None:
  """更新车道线状态并记录视觉障碍物影子观测（仅日志，不触发控制）。

  All fields are parsed defensively so a ``null``/invalid value for one field
  never discards the rest of the same frame. Returns the throttled log line
  when emitted so callers can log outside locks if desired.
  """
  ts = time.monotonic() if now is None else now
  has_left = "left_lane" in json_obj
  has_right = "right_lane" in json_obj
  left_val = _parse_lane_flag(json_obj.get("left_lane")) if has_left else None
  right_val = _parse_lane_flag(json_obj.get("right_lane")) if has_right else None

  obs_right_raw = json_obj.get("obs_right", 0)
  obs_right = bool(_to_int(obs_right_raw, 0)) if obs_right_raw is not None else False
  obs_dist = _to_float(json_obj.get("obs_dist", 0.0), 0.0) if obs_right else 0.0
  obs_cls = str(json_obj.get("obs_cls", "") or "") if obs_right else ""

  if has_left:
    shared_data.left_lane = left_val
  if has_right:
    shared_data.right_lane = right_val
  shared_data.obs_right_shadow = obs_right
  shared_data.obs_dist_shadow = obs_dist
  shared_data.obs_cls_shadow = obs_cls
  shared_data.obs_shadow_ts = ts

  log_msg = None
  if obs_right:
    last_log = getattr(shared_data, "obs_shadow_log_ts", None)
    if last_log is None or (ts - last_log) >= SHADOW_LOG_INTERVAL_S:
      shared_data.obs_shadow_log_ts = ts
      log_msg = f"[vision-shadow] obs_right=1 cls={obs_cls} dist={obs_dist:.1f}m"
      if log_fn is not None:
        log_fn(log_msg)
  return log_msg


def reset_lane_shadow(shared_data) -> None:
  """超时或断流时重置车道线与影子障碍物观测状态。"""
  shared_data.left_lane = 0
  shared_data.right_lane = 0
  shared_data.obs_right_shadow = False
  shared_data.obs_dist_shadow = 0.0
  shared_data.obs_cls_shadow = ""
  shared_data.obs_shadow_ts = 0.0
  shared_data.obs_shadow_log_ts = None
