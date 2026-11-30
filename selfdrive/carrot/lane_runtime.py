#!/usr/bin/env python3
"""lane_runner 运行时前置条件（纯标准库，便于测试与启动自检）。"""
import importlib.util
import os
import sys

EXTRA_SITE_PACKAGES = os.environ.get("CARROT_EXTRA_PYTHONPATH", "/data/python_pkgs")


def ensure_extra_site_packages(extra_dir=EXTRA_SITE_PACKAGES):
  """将持久化扩展依赖目录加入 sys.path（适配 AGNOS 只读系统分区）。"""
  if extra_dir and os.path.isdir(extra_dir) and extra_dir not in sys.path:
    sys.path.append(extra_dir)


def check_runtime(model_path):
  """返回 (ok, message)。不导入 onnxruntime，避免在缺少依赖时崩溃。"""
  ensure_extra_site_packages()
  if importlib.util.find_spec("onnxruntime") is None:
    return False, "onnxruntime not installed: pip install -r selfdrive/carrot/requirements_lane.txt"
  if not os.path.exists(model_path):
    return False, f"lane model not found: {model_path}"
  return True, ""
