#!/usr/bin/env python3
"""P2-4: lane_runner 畸形帧不得杀死守护进程。

原 run() 循环中 nv12_to_rgb 位于 try 块外，畸形 NV12 buffer 抛 ValueError
直接退出进程 → manager 反复拉起。修复：单帧处理收敛为 process_buffer，
转换与推理共用 try，异常仅 cloudlog 告警。
"""
import sys
import types
from pathlib import Path

# lane_runner 顶层 import 链含 openpilot.common.realtime（依赖编译 .so，mac 不可用）。
# 仅为本测试 stub Ratekeeper；被测逻辑 process_buffer 不经 Ratekeeper。
_Ratekeeper = types.new_class("Ratekeeper")
_stub = types.ModuleType("openpilot.common.realtime")
_stub.Ratekeeper = _Ratekeeper
sys.modules.setdefault("openpilot.common.realtime", _stub)
_swaglog = types.ModuleType("openpilot.common.swaglog")
_swaglog.cloudlog = types.SimpleNamespace(warning=lambda *a, **k: None)
sys.modules.setdefault("openpilot.common.swaglog", _swaglog)

from openpilot.selfdrive.carrot import lane_runner as lr  # noqa: E402


def _runner():
  r = lr.LaneRunner.__new__(lr.LaneRunner)  # 跳过 __init__（onnxruntime 依赖）
  r.last_frame_ms = 0
  return r


def _buf(data=b"tiny"):
  return types.SimpleNamespace(data=data, width=4, height=4, stride=4)


def test_process_buffer_exists():
  r = _runner()
  assert hasattr(lr.LaneRunner, "process_buffer"), (
    "LaneRunner 必须提供 process_buffer(buf)（单帧处理收敛，异常不外抛）")
  r.process_buffer(_buf())  # 畸形 buffer 不得抛异常


def test_malformed_nv12_does_not_raise():
  r = _runner()
  r.process_buffer(_buf(data=b"tiny"))  # 触发 ValueError("NV12 buffer too small")
  assert r.last_frame_ms > 0, "异常帧后仍应更新 last_frame_ms 心跳"


def test_process_frame_exception_does_not_raise(monkeypatch):
  r = _runner()
  monkeypatch.setattr(lr, "nv12_to_rgb", lambda *a, **k: [[1, 2, 3]])

  def boom(rgb):
    raise RuntimeError("inference failed")

  r.process_frame = boom
  r.process_buffer(_buf(data=b"\x00" * 64))  # buffer 足够大进入推理路径
  assert r.last_frame_ms > 0


def test_happy_path_calls_process_frame(monkeypatch):
  r = _runner()
  monkeypatch.setattr(lr, "nv12_to_rgb", lambda *a, **k: [[1, 2, 3]])
  called = []
  r.process_frame = lambda rgb: called.append(rgb)
  r.process_buffer(_buf(data=b"\x00" * 64))
  assert called == [[[1, 2, 3]]]


def test_recent_inference_skips_nv12_conversion(monkeypatch):
  """推理间隔未到时复用上次结果，跳过约 165ms 的全分辨率 NV12 转换。"""
  import time as _time

  r = _runner()
  r._last_lanes = types.SimpleNamespace(left_solid=False, right_solid=False, left_found=False, right_found=False)
  r._last_lane_ts = _time.monotonic()
  converted = []
  monkeypatch.setattr(lr, "nv12_to_rgb", lambda *a, **k: converted.append(1) or [[1, 2, 3]])
  called = []
  r.process_frame = lambda rgb: called.append(rgb)
  r.process_buffer(_buf(data=b"\x00" * 64))
  assert converted == [], "推理间隔未到时不得做 NV12 -> RGB 转换"
  assert called == [None], "应复用上次车道线结果直接发送"
  assert r.last_frame_ms > 0


def test_main_stays_resident_when_deps_missing():
  """P3-6: 依赖/模型缺失时驻留（30s 轮询），避免 manager 重启风暴刷日志。"""
  src = Path(lr.__file__).read_text(encoding="utf-8")
  assert "time.sleep(30)" in src, "main() 缺依赖路径必须驻留而非 return"
  assert 'cloudlog.warning(f"lane_runner disabled' in src, "禁用原因应走 cloudlog（非 stdout print）"
