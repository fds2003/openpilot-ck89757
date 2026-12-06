#!/usr/bin/env python3
"""C3 端车道线推理守护进程.

VisionIPC 前视帧 -> lane.onnx -> 后处理 -> 本地 UDP 4213 回传 amap_navi。

设计说明（重要）：
- `amapNavi` 的唯一发布者是 carrot_man 内嵌的 AmapNaviServ。
  本进程**不**创建 PubMaster(['amapNavi'])，避免 MultiplePublishersError。
- 结果通过 UDP 127.0.0.1:4213 交给 amap_navi._lane_recv_thread，
  再由唯一发布者写入 amapNavi.leftLine/rightLine 并随遥测回传车机。

依赖：
- onnxruntime（AGNOS 上可优先 onnxruntime-opencl，缺失时自动回退 CPU）
- numpy
- openpilot 自带 msgq / cereal
"""
import os
import socket
import time

import numpy as np

from openpilot.common.realtime import Ratekeeper
from openpilot.common.swaglog import cloudlog
from openpilot.selfdrive.carrot.lane_image import nv12_to_rgb, to_input_tensor
from openpilot.selfdrive.carrot.lane_postprocess import decode, select_lane_types
from openpilot.selfdrive.carrot.lane_protocol import (
  LANE_UDP_HOST,
  LANE_UDP_PORT,
  OBS_INPUT_SIZE,
  build_lane_payload,
)
from openpilot.selfdrive.carrot.lane_runtime import check_runtime, ensure_extra_site_packages
from openpilot.selfdrive.carrot.obstacle_postprocess import (
  ObstacleSummary,
  decode_nanodet_output,
  evaluate_right_near_obstacles,
  to_nanodet_input,
)

MODEL_PATH = os.environ.get("LANE_MODEL_PATH", "/data/openpilot/selfdrive/carrot/models/lane.onnx")
OBS_MODEL_PATH = os.environ.get(
  "OBS_MODEL_PATH",
  "/data/openpilot/selfdrive/carrot/models/nanodet-plus-m_320_clean.onnx",
)
INPUT_SIZE = 416
LANE_RUNNER_HZ = float(os.environ.get("LANE_RUNNER_HZ", "0.25"))
# lane.onnx 单次推理实测 CPU 约 610ms（单线程），加上 ORT 线程开销和转换，
# 0.5Hz 仍让一个核长期占用 ~58%，SoC 温度 84°C 以上导致风扇全速。主循环与
# 推理间隔都降到 0.25Hz，把平均负载降到 ~16%；盲区实线判断延迟 4s，
# 雷达/激光雷达盲区源不受影响。
LANE_INFER_INTERVAL_S = float(os.environ.get("LANE_INFER_INTERVAL_S", "4.0"))
OBS_SHADOW_ENABLED = os.environ.get("OBS_SHADOW_ENABLED", "0") == "1"


class LaneRunner:
  def __init__(self, model_path=MODEL_PATH, obs_model_path=OBS_MODEL_PATH, host=LANE_UDP_HOST, port=LANE_UDP_PORT):
    ensure_extra_site_packages()
    try:
      import onnxruntime as ort
    except ImportError as e:
      raise RuntimeError(
        "lane_runner requires onnxruntime: pip install onnxruntime-opencl (or onnxruntime)"
      ) from e

    if not os.path.exists(model_path):
      raise FileNotFoundError(f"lane model not found: {model_path}")

    so = ort.SessionOptions()
    # 单线程的 CPU 总消耗最低（实测 613ms vs 双线程 917ms）：多线程并行效率差，
    # 线程同步开销反而让 SoC 更热（C3 上风扇由温度驱动）。
    so.intra_op_num_threads = 1
    so.inter_op_num_threads = 1
    so.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    available = ort.get_available_providers()
    providers = [p for p in ("OpenCLExecutionProvider", "CPUExecutionProvider") if p in available]
    if not providers:
      providers = ["CPUExecutionProvider"]

    self.session = ort.InferenceSession(model_path, sess_options=so, providers=providers)
    self.input_name = self.session.get_inputs()[0].name
    self.output_names = [o.name for o in self.session.get_outputs()]

    self.obs_session = None
    self.obs_input_name = None
    if OBS_SHADOW_ENABLED and obs_model_path and os.path.exists(obs_model_path):
      try:
        self.obs_session = ort.InferenceSession(obs_model_path, sess_options=so, providers=providers)
        self.obs_input_name = self.obs_session.get_inputs()[0].name
      except Exception as e:
        cloudlog.warning(f"lane_runner: obs model init failed: {e}")
        self.obs_session = None
        self.obs_input_name = None

    self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    self.addr = (host, port)
    self.last_frame_ms = 0
    self._last_lanes = None
    self._last_lane_ts = 0.0

  def _split_outputs(self, outputs):
    by_name = dict(zip(self.output_names, outputs))
    preds = by_name.get("output0")
    proto = by_name.get("output1")
    if preds is None or proto is None:
      preds = proto = None
      for out in outputs:
        arr = np.asarray(out)
        if arr.ndim >= 3 and arr.shape[-1] == 104:
          proto = out
        else:
          preds = out
    return preds, proto

  def process_frame(self, rgb, now=None):
    ts = time.monotonic() if now is None else now
    last_lanes = getattr(self, "_last_lanes", None)
    last_lane_ts = getattr(self, "_last_lane_ts", 0.0)
    if rgb is not None and (last_lanes is None or (ts - last_lane_ts) >= LANE_INFER_INTERVAL_S):
      tensor = to_input_tensor(rgb, INPUT_SIZE)
      outputs = self.session.run(None, {self.input_name: tensor})
      preds, proto = self._split_outputs(outputs)
      detections = decode(preds, proto)
      lanes = select_lane_types(detections)
      self._last_lanes = lanes
      self._last_lane_ts = ts
      # 诊断：确认实际推理间隔（0.25Hz 目标 = 4s）
      if hasattr(self, "_last_infer_ts"):
        self._infer_dt = ts - self._last_infer_ts
      self._last_infer_ts = ts
      self._infer_count = getattr(self, "_infer_count", 0) + 1
      if self._infer_count % 20 == 0:
        cloudlog.info(f"lane_runner inference: count={self._infer_count} last_interval={getattr(self, '_infer_dt', 0.0):.2f}s")
    else:
      lanes = last_lanes

    if lanes is None:
      return

    valid = lanes.left_found or lanes.right_found
    obs = ObstacleSummary(right_near=False, min_dist_m=0.0, cls_name="", count=0)
    if rgb is not None and self.obs_session is not None and self.obs_input_name is not None:
      try:
        obs_tensor = to_nanodet_input(rgb, OBS_INPUT_SIZE)
        obs_out = self.obs_session.run(None, {self.obs_input_name: obs_tensor})[0]
        obs = evaluate_right_near_obstacles(decode_nanodet_output(obs_out, input_size=OBS_INPUT_SIZE, orig_shape=rgb.shape))
      except Exception as e:
        cloudlog.warning(f"lane_runner: obs inference failed: {e}")
        obs = ObstacleSummary(right_near=False, min_dist_m=0.0, cls_name="", count=0)
    payload = build_lane_payload(
      lanes.left_solid, lanes.right_solid, valid,
      obs_right=obs.right_near, obs_dist=obs.min_dist_m, obs_cls=obs.cls_name,
    )
    self.sock.sendto(payload.encode("utf-8"), self.addr)
    return lanes

  def process_buffer(self, buf):
    """单帧处理：NV12 转换 + 推理 + UDP 上报（P2-4）。

    转换与推理共用 try：畸形 NV12 buffer / 单帧推理异常只告警不外抛，
    守护进程保持存活（原先 nv12_to_rgb 在 try 外，畸形帧直接杀进程）。
    推理间隔未到时复用上次车道线结果，跳过约 165ms 的全分辨率 NV12 转换。
    """
    now = time.monotonic()
    last_lanes = getattr(self, "_last_lanes", None)
    last_lane_ts = getattr(self, "_last_lane_ts", 0.0)
    try:
      if last_lanes is not None and (now - last_lane_ts) < LANE_INFER_INTERVAL_S:
        self.process_frame(None)
      else:
        rgb = nv12_to_rgb(buf.data, buf.width, buf.height, buf.stride, target=INPUT_SIZE)
        self.process_frame(rgb)
    except Exception as e:
      cloudlog.warning(f"lane_runner frame error: {e}")
    self.last_frame_ms = int(time.time() * 1000)

  def run(self):
    from msgq.visionipc.visionipc_pyx import VisionIpcClient, VisionStreamType

    client = VisionIpcClient("camerad", VisionStreamType.VISION_STREAM_ROAD, True)
    while not client.connect(False):
      time.sleep(0.5)

    rk = Ratekeeper(max(0.1, LANE_RUNNER_HZ), print_delay_threshold=None)
    try:
      while True:
        buf = client.recv()
        if buf is None:
          rk.keep_time()
          continue
        self.process_buffer(buf)
        rk.keep_time()
    finally:
      try:
        self.sock.close()
      except Exception:
        pass


def main():
  while True:
    ok, msg = check_runtime(MODEL_PATH)
    if ok:
      break
    cloudlog.warning(f"lane_runner disabled: {msg} (resident, retry after 30s)")
    time.sleep(30)
  LaneRunner().run()


if __name__ == "__main__":
  main()
