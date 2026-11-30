#!/usr/bin/env python3
"""轻量二轮车 / 行人 / 施工锥桶检测后处理（纯 numpy / 标准库，无 cv2 依赖）。"""

from dataclasses import dataclass
import numpy as np

TARGET_CLASSES = frozenset({"person", "bicycle", "motorcycle", "traffic_cone", "cone"})
COCO_TARGET_IDS = {0: "person", 1: "bicycle", 3: "motorcycle"}
NANODET_STRIDES = (8, 16, 32, 64)
NANODET_MEAN = np.array([103.53, 116.28, 123.675], dtype=np.float32).reshape(1, 3, 1, 1)
NANODET_STD = np.array([57.375, 57.12, 58.395], dtype=np.float32).reshape(1, 3, 1, 1)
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


def to_nanodet_input(rgb: np.ndarray, input_size: int = 320) -> np.ndarray:
  """将 HWC uint8 RGB 图像缩放并归一化为 NanoDet BGR NCHW float32 输入。"""
  h, w, _ = rgb.shape
  ys = (np.arange(input_size, dtype=np.int32) * h) // input_size
  xs = (np.arange(input_size, dtype=np.int32) * w) // input_size
  resized = rgb[ys[:, None], xs[None, :], ::-1].astype(np.float32)
  nchw = np.transpose(resized, (2, 0, 1))[np.newaxis, ...]
  return (nchw - NANODET_MEAN) / NANODET_STD


GRID_CACHE: dict[int, tuple] = {}


def _nanodet_grid(input_size: int = 320):
  """P3-2: 按 input_size 缓存网格中心与 stride（避免每帧重建 meshgrid）。"""
  grids = GRID_CACHE.get(input_size)
  if grids is None:
    centers_x = []
    centers_y = []
    strides = []
    for s in NANODET_STRIDES:
      grid = input_size // s
      gy, gx = np.meshgrid(np.arange(grid), np.arange(grid), indexing="ij")
      centers_x.append(((gx.ravel() + 0.5) * s) / input_size)
      centers_y.append(((gy.ravel() + 0.5) * s) / input_size)
      strides.append(np.full(grid * grid, s / input_size, dtype=np.float32))
    grids = (np.concatenate(centers_x), np.concatenate(centers_y), np.concatenate(strides))
    GRID_CACHE[input_size] = grids
  return grids


def decode_nanodet_output(
  raw_output: np.ndarray,
  input_size: int = 320,
  score_thresh: float = MIN_CONFIDENCE,
) -> list[Detection]:
  """解码 NanoDet-Plus [1, 2125, 112] 输出为归一化 Detection 列表（仅目标类别）。"""
  preds = np.asarray(raw_output, dtype=np.float32)
  if preds.ndim == 3:
    preds = preds[0]

  cls_scores = preds[:, :80]
  reg_preds = preds[:, 80:]
  target_cols = tuple(COCO_TARGET_IDS.keys())
  best_scores = cls_scores[:, target_cols].max(axis=1)
  keep_idxs = np.flatnonzero(best_scores >= score_thresh)
  if len(keep_idxs) == 0:
    return []

  # 预构建 stride 与网格中心坐标映射（P3-2: 缓存复用）
  cx_all, cy_all, s_all = _nanodet_grid(input_size)
  bins = np.arange(8, dtype=np.float32)

  dets: list[Detection] = []
  for idx in keep_idxs:
    col_pos = int(np.argmax(cls_scores[idx, target_cols]))
    cls_id = target_cols[col_pos]
    score = float(cls_scores[idx, cls_id])
    dfl = reg_preds[idx].reshape(4, 8)
    dfl = dfl - dfl.max(axis=1, keepdims=True)
    probs = np.exp(dfl)
    probs /= probs.sum(axis=1, keepdims=True)
    l_off, t_off, r_off, b_off = (probs @ bins) * s_all[idx]
    cx, cy = float(cx_all[idx]), float(cy_all[idx])
    dets.append(
      Detection(
        cls_name=COCO_TARGET_IDS[cls_id],
        score=score,
        x1=max(0.0, cx - float(l_off)),
        y1=max(0.0, cy - float(t_off)),
        x2=min(1.0, cx + float(r_off)),
        y2=min(1.0, cy + float(b_off)),
      )
    )
  return dets
