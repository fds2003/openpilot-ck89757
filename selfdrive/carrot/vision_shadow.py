#!/usr/bin/env python3
"""lane_runner -> amap_navi (UDP 4213) 影子观测数据消费辅助函数（纯标准库）。"""
import time


SHADOW_LOG_INTERVAL_S = 2.0


def apply_lane_shadow_payload(shared_data, json_obj, now=None, log_fn=None) -> None:
  """更新车道线状态并记录视觉障碍物影子观测（仅日志，不触发控制）。"""
  ts = time.time() if now is None else now
  if "left_lane" in json_obj:
    left_lane = int(json_obj.get("left_lane"))
    shared_data.left_lane = 0 if left_lane < 1 else left_lane
  if "right_lane" in json_obj:
    right_lane = int(json_obj.get("right_lane"))
    shared_data.right_lane = 0 if right_lane < 1 else right_lane

  obs_right = bool(int(json_obj.get("obs_right", 0)))
  obs_dist = float(json_obj.get("obs_dist", 0.0)) if obs_right else 0.0
  obs_cls = str(json_obj.get("obs_cls", "")) if obs_right else ""

  shared_data.obs_right_shadow = obs_right
  shared_data.obs_dist_shadow = obs_dist
  shared_data.obs_cls_shadow = obs_cls
  shared_data.obs_shadow_ts = ts

  if obs_right and log_fn is not None:
    last_log = getattr(shared_data, "obs_shadow_log_ts", 0.0)
    if (ts - last_log) >= SHADOW_LOG_INTERVAL_S:
      shared_data.obs_shadow_log_ts = ts
      log_fn(f"[vision-shadow] obs_right=1 cls={obs_cls} dist={obs_dist:.1f}m")


def reset_lane_shadow(shared_data) -> None:
  """超时或断流时重置车道线与影子障碍物观测状态。"""
  shared_data.left_lane = 0
  shared_data.right_lane = 0
  shared_data.obs_right_shadow = False
  shared_data.obs_dist_shadow = 0.0
  shared_data.obs_cls_shadow = ""
