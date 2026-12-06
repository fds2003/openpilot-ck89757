#!/usr/bin/env python3
"""TDD: lane_runner 运行时前置条件检查、依赖契约与分频/异常隔离行为。"""
import ast
import importlib
import json
import os
import sys
import tempfile
import types

import numpy as np

try:
  lane_runtime = importlib.import_module("openpilot.selfdrive.carrot.lane_runtime")
except ModuleNotFoundError:
  lane_runtime = importlib.import_module("selfdrive.carrot.lane_runtime")

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))


def read(rel):
  with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
    return f.read()


def test_missing_onnxruntime(monkeypatch):
  monkeypatch.setattr(lane_runtime.importlib.util, "find_spec", lambda _: None)
  ok, msg = lane_runtime.check_runtime("/nonexistent/lane.onnx")
  assert not ok
  assert "onnxruntime" in msg


def test_missing_model(monkeypatch):
  monkeypatch.setattr(lane_runtime.importlib.util, "find_spec", lambda _: object())
  ok, msg = lane_runtime.check_runtime("/nonexistent/lane.onnx")
  assert not ok
  assert "/nonexistent/lane.onnx" in msg


def test_ready(monkeypatch):
  fd, path = tempfile.mkstemp()
  os.close(fd)
  try:
    monkeypatch.setattr(lane_runtime.importlib.util, "find_spec", lambda _: object())
    ok, msg = lane_runtime.check_runtime(path)
    assert ok
    assert msg == ""
  finally:
    os.remove(path)


def test_lane_requirements_declares_onnxruntime():
  text = read("selfdrive/carrot/requirements_lane.txt")
  assert "onnxruntime" in text


def test_lane_runner_disabled_for_thermal():
  """lane_runner 持续 ~57% 单核负载（SoC 84°C、风扇全速），已从 process_config 停用。

  视觉实线盲区检测不再提供；雷达/激光雷达盲区源不受影响。恢复方法：取消该行注释。
  """
  active = [l.strip() for l in read("system/manager/process_config.py").splitlines()
            if not l.strip().startswith("#") and 'PythonProcess("lane_runner"' in l]
  assert not active, "lane_runner must stay disabled while thermal mitigation is in effect"


def test_ensure_extra_site_packages_idempotent():
  with tempfile.TemporaryDirectory() as tmpdir:
    orig = list(sys.path)
    try:
      lane_runtime.ensure_extra_site_packages(tmpdir)
      lane_runtime.ensure_extra_site_packages(tmpdir)
      assert sys.path.count(tmpdir) == 1
    finally:
      sys.path[:] = orig


def test_lane_runner_limits_threads_conflate_and_rate():
  text = read("selfdrive/carrot/lane_runner.py")
  assert "ensure_extra_site_packages" in text
  assert "intra_op_num_threads = 1" in text, (
    "单线程推理 CPU 消耗最低（613ms vs 双线程 917ms）；多线程并行效率差，同步开销反而增加发热"
  )
  assert "inter_op_num_threads = 1" in text
  assert "VISION_STREAM_ROAD, True" in text
  assert "LANE_RUNNER_HZ" in text
  assert "rk.keep_time()" in text


def _build_process_frame_runner():
  src_path = os.path.join(ROOT, "selfdrive/carrot/lane_runner.py")
  with open(src_path, encoding="utf-8") as f:
    src_text = f.read()
  tree = ast.parse(src_text, filename=src_path)
  cls_node = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "LaneRunner")
  fn_node = next(n for n in cls_node.body if isinstance(n, ast.FunctionDef) and n.name == "process_frame")
  try:
    proto_mod = importlib.import_module("openpilot.selfdrive.carrot.lane_protocol")
    obs_mod = importlib.import_module("openpilot.selfdrive.carrot.obstacle_postprocess")
  except ModuleNotFoundError:
    proto_mod = importlib.import_module("selfdrive.carrot.lane_protocol")
    obs_mod = importlib.import_module("selfdrive.carrot.obstacle_postprocess")

  lane_calls = []
  sent = []

  class FakeSock:
    def sendto(self, data, addr):
      sent.append((json.loads(data.decode("utf-8")), addr))

  class FakeLaneSession:
    def run(self, *_a, **_k):
      lane_calls.append(1)
      return [np.zeros((1,), dtype=np.float32)]

  class FakeObsSession:
    def run(self, *_a, **_k):
      raise RuntimeError("obs inference boom")

  fake_lanes = types.SimpleNamespace(left_solid=True, right_solid=False, left_found=True, right_found=False)
  ns = {
    "time": types.SimpleNamespace(monotonic=lambda: 10.0),
    "INPUT_SIZE": 416,
    "LANE_INFER_INTERVAL_S": 0.5,
    "OBS_INPUT_SIZE": 320,
    "to_input_tensor": lambda rgb, sz: np.zeros((1, 3, sz, sz), dtype=np.float32),
    "decode": lambda preds, proto: [],
    "select_lane_types": lambda dets: fake_lanes,
    "ObstacleSummary": obs_mod.ObstacleSummary,
    "to_nanodet_input": obs_mod.to_nanodet_input,
    "decode_nanodet_output": obs_mod.decode_nanodet_output,
    "evaluate_right_near_obstacles": obs_mod.evaluate_right_near_obstacles,
    "build_lane_payload": proto_mod.build_lane_payload,
    "cloudlog": types.SimpleNamespace(warning=lambda *a, **k: None),
  }
  exec(compile(ast.Module(body=[fn_node], type_ignores=[]), src_path, "exec"), ns)

  runner = types.SimpleNamespace(
    session=FakeLaneSession(),
    input_name="images",
    _split_outputs=lambda outs: (outs[0], outs[0]),
    obs_session=FakeObsSession(),
    obs_input_name="data",
    sock=FakeSock(),
    addr=("127.0.0.1", 4213),
    _last_lanes=None,
    _last_lane_ts=0.0,
  )
  return ns["process_frame"], runner, lane_calls, sent


def test_lane_runner_isolates_obs_failure_and_throttles_lane_model():
  process_frame, runner, lane_calls, sent = _build_process_frame_runner()
  rgb = np.zeros((120, 160, 3), dtype=np.uint8)

  # First frame at t=10.0 runs lane model even though obs_session throws
  process_frame(runner, rgb, now=10.0)
  assert len(lane_calls) == 1
  assert len(sent) == 1
  assert sent[0][0]["left_lane"] == 1

  # Second frame at t=10.1 (< 0.5s interval) reuses _last_lanes without re-running lane.onnx
  process_frame(runner, rgb, now=10.1)
  assert len(lane_calls) == 1
  assert len(sent) == 2

  # Third frame at t=10.6 (>= 0.5s interval) triggers lane.onnx again
  process_frame(runner, rgb, now=10.6)
  assert len(lane_calls) == 2
  assert len(sent) == 3


def test_thermal_mitigation_no_redundant_lane_and_throttled_runner():
  """Avoid running redundant legacy lane streamer alongside lane_runner and prevent 100% CPU duty cycle."""
  pc_lines = [l.strip() for l in read("system/manager/process_config.py").splitlines() if not l.strip().startswith("#")]
  assert not any('PythonProcess("lane", "selfdrive.carrot.lane"' in l for l in pc_lines), (
    "Legacy lane HTTP streamer must not run onroad alongside lane_runner"
  )
  lr_src = read("selfdrive/carrot/lane_runner.py")
  assert 'os.environ.get("LANE_RUNNER_HZ", "0.25")' in lr_src
  assert 'os.environ.get("LANE_INFER_INTERVAL_S", "4.0")' in lr_src, (
    "lane.onnx costs ~610ms CPU per inference and drives the SoC to 84C+; 0.25Hz keeps fan noise down."
  )
  assert 'OBS_SHADOW_ENABLED' in lr_src
