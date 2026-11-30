#!/usr/bin/env python3
"""
selfdrive/carrot/tests/test_s1_red_light_lock_zero.py
=====================================================================
TDD 单元测试：S1 红灯停稳锁零（carrot_functions.py e2eStopped 分支）
=====================================================================

设计意图（archive/21 §4.3）：红灯停稳后 actual_stop_distance 必须归零，
杜绝停稳态残留 5.0m 假巡航距离导致的蠕动/溜车。

历史 bug：actual_stop_distance 只在 e2ePrepare(5.0)/e2eStop(>10m) 赋值，
停稳态(e2eStopped)未清零，导致锁零失效（archive/21 审计标注「条件相反，未实现」）。

本测试镜像 e2eStopped 分支的锁零条件（stopping_count>0 且非绿灯 → 归零），
并直接 grep 源码断言修复行存在，防止回退。
"""
import os
import re

HERE = os.path.dirname(__file__)
SRC = os.path.join(HERE, "..", "carrot_functions.py")


def simulate_e2e_stopped_lock_zero(stopping_count, traffic_state, actual_stop_distance):
  """镜像 carrot_functions.py e2eStopped 分支的 S1 锁零逻辑。

  traffic_state: 1=red 2=green 3=left 0=off（与 carrot_serv.traffic_state 一致）
  返回停稳态下处理后的 actual_stop_distance。
  """
  if stopping_count > 0 and traffic_state != 2:  # 非绿灯且已停稳持续若干帧
    actual_stop_distance = 0.0
  return actual_stop_distance


class TestS1RedLightLockZero:

  def test_stopped_red_light_zeroes_stop_distance(self):
    """停稳 + 红灯：残留 5.0m 假巡航距离必须被清零"""
    d = simulate_e2e_stopped_lock_zero(
        stopping_count=1, traffic_state=1, actual_stop_distance=5.0)
    assert d == 0.0, "红灯停稳态 actual_stop_distance 未归零，蠕动锁零失效！"

  def test_stopped_no_light_zeroes_stop_distance(self):
    """停稳 + 无信号（off）：同样应锁零防蠕动"""
    d = simulate_e2e_stopped_lock_zero(
        stopping_count=3, traffic_state=0, actual_stop_distance=5.0)
    assert d == 0.0

  def test_green_light_does_not_force_zero(self):
    """绿灯起步（stop 态尚未切到 cruise）：不强制清零，保留起步缓冲"""
    d = simulate_e2e_stopped_lock_zero(
        stopping_count=1, traffic_state=2, actual_stop_distance=5.0)
    assert d == 5.0, "绿灯起步不应被 S1 锁零干扰"

  def test_stopping_count_zero_no_debounce_trigger(self):
    """stopping_count==0（刚进入停稳，未持续）：防抖门控，不触发锁零"""
    d = simulate_e2e_stopped_lock_zero(
        stopping_count=0, traffic_state=1, actual_stop_distance=5.0)
    assert d == 5.0, "stopping_count==0 时防抖未就绪，不应锁零"

  def test_source_contains_s1_lock_zero_line(self):
    """源码 e2eStopped 分支确实含 S1 锁零行（防回退）"""
    with open(SRC, encoding="utf-8", errors="replace") as f:
      src = f.read()
    assert re.search(r"if self\.stopping_count > 0 and self\.trafficState != TrafficState\.green:\s*\n\s*self\.actual_stop_distance = 0\.0",
                  src), "carrot_functions.py e2eStopped 分支缺少 S1 红灯停稳锁零修复行"


import ast
from enum import Enum


def _load_carrot_release_gate():
  src_text = open(SRC, encoding="utf-8").read()
  tree = ast.parse(src_text, filename=SRC)
  ts_node = None
  planner_funcs = []
  wanted = {"_is_lead_pulling_away_eligible", "_should_release_e2e_stopped_for_lead"}
  for node in tree.body:
    if isinstance(node, ast.ClassDef) and node.name == "TrafficState":
      ts_node = node
    elif isinstance(node, ast.ClassDef) and node.name == "CarrotPlanner":
      for item in node.body:
        if isinstance(item, ast.FunctionDef) and item.name in wanted:
          planner_funcs.append(item)
  assert ts_node is not None and len(planner_funcs) == 2, (
    "Missing TrafficState or release gate helpers in carrot_functions.py"
  )
  ns = {"Enum": Enum}
  exec(compile(ast.Module(body=[ts_node, *planner_funcs], type_ignores=[]), SRC, "exec"), ns)

  class CarrotPlanner:
    pass

  for fn_name in wanted:
    setattr(CarrotPlanner, fn_name, staticmethod(ns[fn_name]))
  ns["CarrotPlanner"] = CarrotPlanner
  return ns["TrafficState"], CarrotPlanner._should_release_e2e_stopped_for_lead


TrafficState, _PROD_RELEASE_GATE = _load_carrot_release_gate()


def should_release_e2e_stopped_for_lead(lead_detected, d_rel, stop_model_x, v_lead, carrot_stay_stop,
                                       traffic_state=0, traffic_light_detect_mode=2,
                                       stopping_count=0, lead_release_count=3):
  """Delegate to production CarrotPlanner._should_release_e2e_stopped_for_lead via AST extraction."""
  ts = traffic_state
  if isinstance(traffic_state, int):
    try:
      ts = TrafficState(traffic_state if traffic_state in (0, 1, 2) else 0)
    except Exception:
      ts = TrafficState.off
  return _PROD_RELEASE_GATE(
    lead_detected=lead_detected,
    d_rel=d_rel,
    stop_model_x=stop_model_x,
    v_lead=v_lead,
    carrot_stay_stop=carrot_stay_stop,
    traffic_state=ts,
    traffic_light_detect_mode=traffic_light_detect_mode,
    stopping_count=stopping_count,
    lead_release_count=lead_release_count,
  )


class TestLeadStartReleaseFromE2eStopped:

  def test_lead_pulls_away_beyond_stop_line_releases_e2e_stopped(self):
    assert should_release_e2e_stopped_for_lead(
      lead_detected=True, d_rel=8.5, stop_model_x=4.0, v_lead=1.5, carrot_stay_stop=False)

  def test_stationary_lead_keeps_e2e_stopped(self):
    assert not should_release_e2e_stopped_for_lead(
      lead_detected=True, d_rel=8.5, stop_model_x=4.0, v_lead=0.1, carrot_stay_stop=False)

  def test_stay_stop_blocks_auto_release(self):
    assert not should_release_e2e_stopped_for_lead(
      lead_detected=True, d_rel=8.5, stop_model_x=4.0, v_lead=2.0, carrot_stay_stop=True)

  def test_source_e2e_stopped_checks_moving_lead(self):
    with open(SRC, encoding="utf-8", errors="replace") as f:
      src = f.read()
    assert "_should_release_e2e_stopped_for_lead" in src, (
      "carrot_functions.py e2eStopped must use the lead release gate!"
    )

  def test_red_light_far_lead_does_not_release(self):
    assert not should_release_e2e_stopped_for_lead(
      lead_detected=True, d_rel=35.0, stop_model_x=4.0, v_lead=5.0,
      carrot_stay_stop=False, traffic_state=1, traffic_light_detect_mode=2,
      stopping_count=0, lead_release_count=3)

  def test_single_frame_vlead_spike_does_not_release(self):
    assert not should_release_e2e_stopped_for_lead(
      lead_detected=True, d_rel=8.5, stop_model_x=4.0, v_lead=1.5,
      carrot_stay_stop=False, traffic_state=0, traffic_light_detect_mode=2,
      stopping_count=0, lead_release_count=1)

  def test_mode1_red_light_does_not_release(self):
    assert not should_release_e2e_stopped_for_lead(
      lead_detected=True, d_rel=8.5, stop_model_x=4.0, v_lead=1.5,
      carrot_stay_stop=False, traffic_state=1, traffic_light_detect_mode=1,
      stopping_count=0, lead_release_count=3)

  def test_green_near_lead_releases_after_debounce(self):
    assert should_release_e2e_stopped_for_lead(
      lead_detected=True, d_rel=8.5, stop_model_x=4.0, v_lead=1.5,
      carrot_stay_stop=False, traffic_state=2, traffic_light_detect_mode=2,
      stopping_count=0, lead_release_count=3)
