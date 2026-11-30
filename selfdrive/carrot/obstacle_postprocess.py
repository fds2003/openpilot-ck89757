#!/usr/bin/env python3
"""轻量二轮车 / 行人 / 施工锥桶检测后处理（纯标准库，无重依赖）。"""
from dataclasses import dataclass

TARGET_CLASSES = frozenset({"person", "bicycle", "motorcycle", "traffic_cone", "cone"})
MIN_CONFIDENCE = 0.45
HORIZON_Y = 0.50
MAX_DIST_M = 25.0
LAT_MIN_M = -0.3
LAT_MAX_M = 1.8
HALF_TAN_FOV = 0.45


@dataclass(frozen=True)
class Detection:
  cls_name: str
  score: float
  x1: float
  y1: float
  x2: float
  y2: float


@dataclass(frozen=True)
class ObstacleSummary:
  right_near: bool
  min_dist_m: float
  cls_name: str
  count: int


def estimate_ground_distance_m(y2: float) -> float:
  """由归一化接地点 y2 估算纵向距离（米），限定在 [1.5, 40.0]。"""
  dy = max(0.03, y2 - HORIZON_Y)
  dist = 1.35 / dy
  return round(min(40.0, max(1.5, dist)), 2)


def estimate_lateral_offset_m(x_center: float, dist_m: float) -> float:
  """由归一化水平中心估算横向偏移（米，右偏为正）。"""
  return (x_center - 0.5) * 2.0 * HALF_TAN_FOV * dist_m


def evaluate_right_near_obstacles(detections: list[Detection]) -> ObstacleSummary:
  """筛选右前方近距高危目标（二轮车/行人/锥桶），返回最近目标摘要。"""
  best_dist = None
  best_cls = ""
  count = 0

  for det in detections:
    if det.cls_name not in TARGET_CLASSES or det.score < MIN_CONFIDENCE:
      continue
    if det.y2 <= HORIZON_Y + 0.02:
      continue
    dist_m = estimate_ground_distance_m(det.y2)
    if dist_m > MAX_DIST_M:
      continue
    y_rel = estimate_lateral_offset_m((det.x1 + det.x2) * 0.5, dist_m)
    if not (LAT_MIN_M <= y_rel <= LAT_MAX_M):
      continue
    count += 1
    if best_dist is None or dist_m < best_dist:
      best_dist = dist_m
      best_cls = det.cls_name

  if best_dist is None:
    return ObstacleSummary(right_near=False, min_dist_m=0.0, cls_name="", count=0)
  return ObstacleSummary(right_near=True, min_dist_m=best_dist, cls_name=best_cls, count=count)
