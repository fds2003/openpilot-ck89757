#!/usr/bin/env python3
"""轻量二轮车 / 行人 / 施工锥桶检测后处理（纯 numpy / 标准库，无 cv2 依赖）。"""
from dataclasses import dataclass
import functools

import numpy as np

TARGET_CLASSES = frozenset({"person", "bicycle", "motorcycle", "traffic_cone", "cone"})
# COCO 80-class generic model output ids (NanoDet-Plus trained on COCO).
# traffic_cone is NOT a COCO class; it only appears in Stage 3.5/4 fine-tuned models.
COCO_TARGET_IDS = {0: "person", 1: "bicycle", 2: "car", 3: "motorcycle"}
NANODET_STRIDES = (8, 16, 32, 64)
NANODET_MEAN = np.array([103.53, 116.28, 123.675], dtype=np.float32).reshape(1, 3, 1, 1)
NANODET_STD = np.array([57.375, 57.12, 58.395], dtype=np.float32).reshape(1, 3, 1, 1)
MIN_CONFIDENCE = 0.45
HORIZON_Y = 0.50
MAX_DIST_M = 25.0
LAT_MIN_M = -0.3
LAT_MAX_M = 1.8
# C3 front camera half-FOV tangent (calibrated to common/transformations camera baseline)
HALF_TAN_FOV = 0.364
NMS_IOU_THRESH = 0.45
REG_MAX = 7  # DFL bins 0..7
EXPECTED_LAST_DIM = 80 + 4 * (REG_MAX + 1)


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


def letterbox_params(h: int, w: int, input_size: int = 320):
  """Return (scale, pad_x, pad_y) for equal-ratio letterbox into input_size square."""
  scale = min(input_size / max(1, h), input_size / max(1, w))
  new_w = int(round(w * scale))
  new_h = int(round(h * scale))
  pad_x = (input_size - new_w) // 2
  pad_y = (input_size - new_h) // 2
  return scale, pad_x, pad_y


def to_nanodet_input(rgb: np.ndarray, input_size: int = 320) -> np.ndarray:
  """Equal-ratio letterbox + gray pad -> NanoDet BGR NCHW float32 input."""
  h, w, _ = rgb.shape
  scale, pad_x, pad_y = letterbox_params(h, w, input_size)
  new_w = int(round(w * scale))
  new_h = int(round(h * scale))
  ys = np.clip((np.arange(new_h) / scale).astype(np.int32), 0, h - 1)
  xs = np.clip((np.arange(new_w) / scale).astype(np.int32), 0, w - 1)
  resized = rgb[ys[:, None], xs[None, :], ::-1].astype(np.float32)  # RGB->BGR
  canvas = np.full((input_size, input_size, 3), 114.0, dtype=np.float32)
  canvas[pad_y:pad_y + new_h, pad_x:pad_x + new_w, :] = resized
  nchw = np.transpose(canvas, (2, 0, 1))[np.newaxis, ...]
  return (nchw - NANODET_MEAN) / NANODET_STD


def _iou(a, b):
  ax1, ay1, ax2, ay2 = a
  bx1, by1, bx2, by2 = b
  iw = max(0.0, min(ax2, bx2) - max(ax1, bx1))
  ih = max(0.0, min(ay2, by2) - max(ay1, by1))
  inter = iw * ih
  area_a = max(0.0, ax2 - ax1) * max(0.0, ay2 - ay1)
  area_b = max(0.0, bx2 - bx1) * max(0.0, by2 - by1)
  union = area_a + area_b - inter
  return inter / union if union > 0 else 0.0


@functools.lru_cache(maxsize=4)
def _nanodet_priors(input_size, strides_tuple):
  centers_x = []
  centers_y = []
  strides = []
  for s in strides_tuple:
    grid = input_size // s
    gy, gx = np.meshgrid(np.arange(grid), np.arange(grid), indexing="ij")
    centers_x.append((gx.ravel() * s) / input_size)
    centers_y.append((gy.ravel() * s) / input_size)
    strides.append(np.full(grid * grid, s / input_size, dtype=np.float32))
  cx_all = np.concatenate(centers_x).astype(np.float64)
  cy_all = np.concatenate(centers_y).astype(np.float64)
  s_all = np.concatenate(strides).astype(np.float64)
  bins = np.arange(REG_MAX + 1, dtype=np.float64)
  return cx_all, cy_all, s_all, bins


def decode_nanodet_output(
  raw_output: np.ndarray,
  input_size: int = 320,
  score_thresh: float = MIN_CONFIDENCE,
  orig_shape=None,
) -> list[Detection]:
  """解码 NanoDet-Plus [1, 2125, 112] 输出为归一化 Detection 列表（仅目标类别）。"""
  preds = np.asarray(raw_output, dtype=np.float32)
  if preds.ndim == 3:
    preds = preds[0]
  if preds.ndim != 2 or preds.shape[-1] != EXPECTED_LAST_DIM:
    return []

  cls_scores = preds[:, :80]
  reg_preds = preds[:, 80:]
  target_cols = tuple(COCO_TARGET_IDS.keys())
  target_scores = cls_scores[:, target_cols]
  best_scores = target_scores.max(axis=1)
  keep_idxs = np.flatnonzero(best_scores >= score_thresh)
  if len(keep_idxs) == 0:
    return []

  cx_all, cy_all, s_all, bins = _nanodet_priors(input_size, NANODET_STRIDES)

  if orig_shape is not None:
    oh, ow = orig_shape[:2]
    scale, pad_x, pad_y = letterbox_params(oh, ow, input_size)
  else:
    scale, pad_x, pad_y = 1.0, 0, 0
    oh, ow = input_size, input_size

  dets: list[Detection] = []
  for idx in keep_idxs:
    col_pos = int(np.argmax(cls_scores[idx, target_cols]))
    cls_id = target_cols[col_pos]
    score = float(cls_scores[idx, cls_id])
    dfl = reg_preds[idx].reshape(4, REG_MAX + 1)
    dfl = dfl - dfl.max(axis=1, keepdims=True)
    probs = np.exp(dfl)
    probs /= probs.sum(axis=1, keepdims=True)
    l_off, t_off, r_off, b_off = (probs @ bins) * s_all[idx]
    cx = float(cx_all[idx])
    cy = float(cy_all[idx])
    if orig_shape is not None:
      cx = (cx * input_size - pad_x) / (ow * scale)
      cy = (cy * input_size - pad_y) / (oh * scale)
      l_off = l_off * input_size / (ow * scale)
      r_off = r_off * input_size / (ow * scale)
      t_off = t_off * input_size / (oh * scale)
      b_off = b_off * input_size / (oh * scale)
    x1 = max(0.0, cx - float(l_off))
    y1 = max(0.0, cy - float(t_off))
    x2 = min(1.0, cx + float(r_off))
    y2 = min(1.0, cy + float(b_off))
    dets.append(Detection(
      cls_name=COCO_TARGET_IDS[cls_id],
      score=score,
      x1=x1, y1=y1, x2=x2, y2=y2,
    ))

  if not dets:
    return []
  order = sorted(range(len(dets)), key=lambda i: dets[i].score, reverse=True)
  kept = []
  suppressed = set()
  for pos_i, i in enumerate(order):
    if i in suppressed:
      continue
    kept.append(dets[i])
    for j in order[pos_i + 1:]:
      if j in suppressed:
        continue
      if dets[i].cls_name != dets[j].cls_name:
        continue
      if _iou((dets[i].x1, dets[i].y1, dets[i].x2, dets[i].y2),
              (dets[j].x1, dets[j].y1, dets[j].x2, dets[j].y2)) >= NMS_IOU_THRESH:
        suppressed.add(j)
  return kept
