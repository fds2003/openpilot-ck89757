#!/usr/bin/env python3
"""P1-1: radard OP-01 位置键控在自车移动时必须仍能确认天桥。

场景：自车 20m/s 逼近静止龙门架（vLead≈0，居中，10~80m）。
雷达 50Hz，每帧 dRel 递减 0.4m。
- 现实现：0.1m 粒度键每帧变 → stable_count 恒 0 → confirmed 永不成立（RED）
- 修复：2m × 0.5m 分桶 + 相邻桶继承稳定计数（GREEN）

radard.py 依赖编译 .so（cereal/msgq），mac 不可导入 → AST 抽取
RadarD 相关方法挂到 stub 类执行生产源码（非抄写副本）。
"""
import ast
import types
from pathlib import Path

C3_ROOT = Path(__file__).resolve().parents[3]
RADARD = C3_ROOT / "selfdrive" / "controls" / "radard.py"

WANTED = ("_lead_position_key", "_prune_overpass_tracker",
          "_update_overpass_tracker", "_inherit_stable_count")


def _build_stub():
  tree = ast.parse(RADARD.read_text(encoding="utf-8"))
  funcs = []
  for node in tree.body:
    if isinstance(node, ast.ClassDef) and node.name == "RadarD":
      for item in node.body:
        if isinstance(item, ast.FunctionDef) and item.name in WANTED:
          funcs.append(item)
  assert funcs, "RadarD 天桥追踪方法缺失"
  ns = {}
  ns["cloudlog"] = types.SimpleNamespace(warning=lambda *a, **k: None)  # 确认日志桩
  mod = ast.Module(body=funcs, type_ignores=[])
  exec(compile(mod, str(RADARD), "exec"), ns)

  class RadarDStub:
    pass
  for name in WANTED:
    attr = ns[name]
    if name == "_lead_position_key":
      setattr(RadarDStub, name, staticmethod(attr))
    else:
      setattr(RadarDStub, name, attr)
  return RadarDStub()


def _track(drel, vlead=0.0, yrel=0.0, tid=99):
  return types.SimpleNamespace(dRel=drel, vLead=vlead, yRel=yrel, identifier=tid)


def _approach_frames(stub, n, speed_mps=20.0, dt=0.02, start=50.0, vlead=0.0, yrel=0.0):
  """自车以 speed_mps 逼近：每帧 dRel 减 speed*dt，返回每帧 confirmed 列表。"""
  confirmed = []
  for i in range(n):
    stub._overpass_frame += 1
    drel = start - speed_mps * dt * (i + 1)
    confirmed.append(stub._update_overpass_tracker(_track(drel, vlead=vlead, yrel=yrel)))
  return confirmed


def test_moving_ego_confirms_stationary_gantry():
  stub = _build_stub()
  stub._overpass_tracker = {}
  stub._overpass_frame = 0
  confirmed = _approach_frames(stub, 20, speed_mps=20.0)
  assert any(confirmed), (
    "自车移动时静止龙门架必须在连续特征帧内确认（现实现键随 dRel 每帧变化，永不确认）")
  assert confirmed.index(True) < 10, "确认应在 10 帧内达成（50Hz 下 ~0.2s）"


def test_highway_speed_confirms_gantry():
  stub = _build_stub()
  stub._overpass_tracker = {}
  stub._overpass_frame = 0
  confirmed = _approach_frames(stub, 15, speed_mps=30.0)
  assert any(confirmed), "30m/s 高速逼近同样必须确认"


def test_moving_lead_never_confirmed():
  stub = _build_stub()
  stub._overpass_tracker = {}
  stub._overpass_frame = 0
  # 真实前车 20m/s 同向（vLead≈20，绝对速度非 0）且 dRel 稳定
  confirmed = _approach_frames(stub, 20, speed_mps=0.0, start=40.0, vlead=20.0)
  assert not any(confirmed), "移动前车绝不能被误判为天桥"


def test_offcenter_never_confirmed():
  stub = _build_stub()
  stub._overpass_tracker = {}
  stub._overpass_frame = 0
  confirmed = _approach_frames(stub, 20, speed_mps=20.0, yrel=3.0)
  assert not any(confirmed), "横向偏离目标不满足居中特征，不得确认"


def test_tracker_prunes_stale_entries():
  stub = _build_stub()
  stub._overpass_tracker = {}
  stub._overpass_frame = 0
  _approach_frames(stub, 5, speed_mps=20.0)
  assert stub._overpass_tracker, "追踪器应有条目"
  stub._overpass_frame += 100  # 目标消失 100 帧
  stub._prune_overpass_tracker()
  assert stub._overpass_tracker == {}, "超龄条目必须被老化清理"


def test_position_key_is_coarse_bucket():
  stub = _build_stub()
  k1 = stub._lead_position_key(48.2, 0.3)
  k2 = stub._lead_position_key(49.8, 0.4)
  k3 = stub._lead_position_key(50.4, 0.3)
  assert k1 == k2, "同 2m 桶内相邻帧应同键（现 0.1m 粒度键不同）"
  assert k1 != k3, "跨 2m 桶应换键（靠继承保持连续）"


def test_yrel_zero_crossing_still_confirms():
  """yRel 在 0.0（或 0.5m 桶边界）附近轻微抖动时，跨桶继承仍须连续累计确认。"""
  stub = _build_stub()
  stub._overpass_tracker = {}
  stub._overpass_frame = 0
  results = []
  drel = 50.0
  for i in range(12):
    stub._overpass_frame += 1
    yrel = 0.02 if i % 2 == 0 else -0.02
    results.append(stub._update_overpass_tracker(_track(drel, vlead=0.0, yrel=yrel)))
    drel -= 20.0 * 0.02
  assert any(results), "yRel 跨越 0.0 桶边界时不能丢失稳定计数"
  assert results.index(True) < 10, "yRel 跨 0.0 抖动应在 10 帧内确认"
