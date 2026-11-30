#!/usr/bin/env python3
"""P1-3: RadarSpeedEstimator 对缺失 dist_time / dist 帧的容错。

背景：设备 blindspot 帧缺 dist_time 时 update(None, None) 走
`t_ms - self.last_t_ms` TypeError，被 _update_sensors 外层捕获后每次
print(json_obj) 刷屏，速度估计断流。

生产实现经 AST 从 amap_navi.py 抽取执行（非抄写副本）。
"""
import ast
import collections
import time
from pathlib import Path

C3_ROOT = Path(__file__).resolve().parents[3]
AMAP_NAVI = C3_ROOT / "selfdrive" / "carrot" / "amap_navi.py"


def _load_class(cls_name):
  tree = ast.parse(AMAP_NAVI.read_text(encoding="utf-8"))
  for node in tree.body:
    if isinstance(node, ast.ClassDef) and node.name == cls_name:
      mod = ast.Module(body=[node], type_ignores=[])
      ns = {"collections": collections, "time": time}
      exec(compile(mod, str(AMAP_NAVI), "exec"), ns)
      return ns[cls_name]
  return None


def test_radar_speed_estimator_exists():
  assert _load_class("RadarSpeedEstimator") is not None, (
    "amap_navi.py 必须含 RadarSpeedEstimator 类（生产单一实现）")


def test_update_both_none_no_raise():
  est = _load_class("RadarSpeedEstimator")()
  # 空状态直接双 None：返回 None 不抛异常
  assert est.update(None, None) is None
  # 有历史后双 None（帧缺 dist_time 的常见形态）：不得 TypeError
  est.update(10000.0, 1000.0)
  est.update(10050.0, 1100.0)
  assert est.update(None, None) is None, "dist/t_ms 双缺失应返回 None（原实现 TypeError）"


def test_update_dist_without_timestamp_no_raise():
  est = _load_class("RadarSpeedEstimator")()
  est.update(10000.0, 1000.0)
  # 有距离无时间戳：无法计算 dt，丢弃该帧返回 None，不得 TypeError
  assert est.update(10100.0, None) is None


def test_update_sensors_has_timestamp_fallback():
  """_update_sensors 必须对缺失/非法 dist_time 用本地时钟兜底（保持滤波器连续）。"""
  src = AMAP_NAVI.read_text(encoding="utf-8")
  assert "dist_timems is None" in src, "_update_sensors 缺 dist_timems 兜底分支"
  assert "int(time.time() * 1000)" in src, "_update_sensors 兜底应使用本地时钟毫秒"
