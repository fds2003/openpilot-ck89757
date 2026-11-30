#!/usr/bin/env python3
"""本地前视 ROI 红绿灯视觉 + 高德 4215 双源融合纯逻辑模块。

设计原则：
1. AmapNavi-Reborn 未开启或超时（amap_alive=False）时，本地视觉独立生效。
2. 本地视觉未启用或置信度不足时，无损回退高德信号。
3. 任一方明确报红灯时优先守红，仅高置信绿灯（>= 0.80）允许解除滞后高德红灯。
4. 高德处于明确左转专用绿灯窗口时，不受直行视觉红灯误覆盖。
"""
import importlib
import time

try:
  _tl = importlib.import_module("openpilot.selfdrive.carrot.traffic_light")
except ModuleNotFoundError:
  _tl = importlib.import_module("selfdrive.carrot.traffic_light")

LIGHT_OFF = _tl.TRAFFIC_NONE
LIGHT_RED = _tl.TRAFFIC_RED
LIGHT_GREEN = _tl.TRAFFIC_GREEN
LIGHT_YELLOW = 4  # 视觉黄灯（保守按红灯停车处理，避免与高德 state=3 冲突）

VISION_MIN_CONF = 0.65
VISION_OVERRIDE_RED_CONF = 0.80
VISION_TIMEOUT_S = 3.0


def fuse_traffic_light(
  amap_state: int,
  amap_alive: bool,
  vision_state: int,
  vision_conf: float,
  vision_alive: bool,
  vision_ts: float | None = None,
  now: float | None = None,
  amap_left_turn: bool = False,
  vision_timeout: float = VISION_TIMEOUT_S,
) -> int:
  """融合高德 4215 与本地视觉红绿灯状态，返回最终状态码。"""
  if now is None and vision_ts is not None:
    now = time.monotonic()

  vision_fresh = True
  if vision_ts is not None and now is not None:
    age = now - vision_ts
    vision_fresh = 0.0 <= age <= vision_timeout

  vision_valid = (
    vision_alive
    and vision_fresh
    and vision_conf >= VISION_MIN_CONF
    and vision_state in (LIGHT_RED, LIGHT_GREEN, LIGHT_YELLOW)
  )

  effective_vision = LIGHT_RED if vision_state == LIGHT_YELLOW else vision_state

  if not amap_alive:
    return effective_vision if vision_valid else LIGHT_OFF

  if not vision_valid:
    return amap_state

  # 高德明确为左转专用绿灯时，不让直行红灯视觉误覆盖左转放行
  if amap_left_turn and amap_state in (LIGHT_GREEN, 3):
    return amap_state

  if effective_vision == LIGHT_RED:
    return LIGHT_RED

  # effective_vision == LIGHT_GREEN
  if amap_state == LIGHT_RED:
    return LIGHT_GREEN if vision_conf >= VISION_OVERRIDE_RED_CONF else LIGHT_RED

  if amap_state == LIGHT_OFF:
    return LIGHT_GREEN

  return amap_state
