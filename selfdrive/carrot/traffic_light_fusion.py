#!/usr/bin/env python3
"""本地前视 ROI 红绿灯视觉 + 高德 4215 双源融合纯逻辑模块。

设计原则：
1. AmapNavi-Reborn 未开启或超时（amap_alive=False）时，本地视觉独立生效。
2. 本地视觉未启用或置信度不足时，无损回退高德信号。
3. 任一方明确报红灯时优先守红，仅高置信绿灯（>= 0.80）允许解除滞后高德红灯。
"""

LIGHT_OFF = 0
LIGHT_RED = 1
LIGHT_GREEN = 2

VISION_MIN_CONF = 0.65
VISION_OVERRIDE_RED_CONF = 0.80


def fuse_traffic_light(
  amap_state: int,
  amap_alive: bool,
  vision_state: int,
  vision_conf: float,
  vision_alive: bool,
) -> int:
  """融合高德 4215 与本地视觉红绿灯状态，返回最终状态码。"""
  vision_valid = vision_alive and vision_conf >= VISION_MIN_CONF and vision_state in (LIGHT_RED, LIGHT_GREEN)

  if not amap_alive:
    return vision_state if vision_valid else LIGHT_OFF

  if not vision_valid:
    return amap_state

  if vision_state == LIGHT_RED:
    return LIGHT_RED

  # vision_state == LIGHT_GREEN
  if amap_state == LIGHT_RED:
    return LIGHT_GREEN if vision_conf >= VISION_OVERRIDE_RED_CONF else LIGHT_RED

  if amap_state == LIGHT_OFF:
    return LIGHT_GREEN

  return amap_state
