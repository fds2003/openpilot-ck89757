#!/usr/bin/env python3
"""P0-1 / V2 §5: py3.11 编译冒烟 —— 控制链路生产文件必须可编译。

背景：desire_helper.py 曾因 f-string 复用引号（PEP 701，Python 3.12+）在
设备 Python 3.11.4 上 SyntaxError，controlsd 导入即崩。文本契约测试抓不到
语法错误，本测试以解释器编译器为准。

运行要求：必须在 Python 3.11 解释器下执行（设备运行时版本；本地可用
`uv venv --python 3.11`）。其它版本跳过，由设备侧 c3_update.sh §4 的
py_compile 清单兜底。
"""
import sys
from pathlib import Path

import pytest

C3_ROOT = Path(__file__).resolve().parents[3]

# 控制链路 + 遥测生产文件（相对仓库根）
PY311_TARGET_FILES = [
  "selfdrive/controls/lib/desire_helper.py",
  "selfdrive/controls/radard.py",
  "selfdrive/controls/lib/longcontrol.py",
  "selfdrive/controls/lib/longitudinal_planner.py",
  "selfdrive/controls/lib/lane_planner_2.py",
  "selfdrive/controls/lib/rear_gate.py",
  "selfdrive/carrot/amap_navi.py",
  "selfdrive/carrot/carrot_man.py",
  "selfdrive/carrot/carrot_serv.py",
  "selfdrive/carrot/lane_runner.py",
  "selfdrive/carrot/log_monitor.py",
  "selfdrive/carrot/web_interface.py",
  "selfdrive/carrot/echo_cmd_gate.py",
  "selfdrive/carrot/udp_trust.py",
  "selfdrive/carrot/vision_shadow.py",
  "selfdrive/carrot/traffic_light.py",
  "selfdrive/carrot/traffic_light_fusion.py",
  "selfdrive/carrot/lane_postprocess.py",
  "selfdrive/carrot/lane_image.py",
  "selfdrive/carrot/lane_protocol.py",
  "selfdrive/carrot/lane_runtime.py",
  "selfdrive/carrot/obstacle_postprocess.py",
  "selfdrive/carrot/cooperative_mode.py",
]


@pytest.mark.skipif(sys.version_info[:2] != (3, 11), reason="py3.11 编译语义冒烟，须在 3.11 下运行")
def test_py311_compile_smoke():
  errors = []
  for rel in PY311_TARGET_FILES:
    path = C3_ROOT / rel
    assert path.exists(), f"missing: {rel}"
    try:
      # compile() 内建函数遵循当前解释器语法语义，且不写 __pycache__
      compile(path.read_text(encoding="utf-8"), str(path), "exec")
    except SyntaxError as e:
      errors.append(f"{rel}:{e.lineno}: {e.msg}")
  assert errors == [], "py3.11 语法错误（设备上将 import 即崩）:\n" + "\n".join(errors)
