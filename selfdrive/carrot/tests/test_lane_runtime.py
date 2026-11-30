#!/usr/bin/env python3
"""TDD: lane_runner 运行时前置条件检查与依赖声明契约。"""
import os
import sys
import tempfile
from unittest import mock

from selfdrive.carrot import lane_runtime

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "../../.."))


def read(rel):
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


class TestCheckRuntime:

    def test_missing_onnxruntime(self):
        with mock.patch.object(lane_runtime.importlib.util, "find_spec", return_value=None):
            ok, msg = lane_runtime.check_runtime("/nonexistent/lane.onnx")
        assert not ok
        assert "onnxruntime" in msg

    def test_missing_model(self):
        with mock.patch.object(lane_runtime.importlib.util, "find_spec", return_value=object()):
            ok, msg = lane_runtime.check_runtime("/nonexistent/lane.onnx")
        assert not ok
        assert "/nonexistent/lane.onnx" in msg

    def test_ready(self):
        fd, path = tempfile.mkstemp()
        os.close(fd)
        try:
            with mock.patch.object(lane_runtime.importlib.util, "find_spec", return_value=object()):
                ok, msg = lane_runtime.check_runtime(path)
            assert ok
            assert msg == ""
        finally:
            os.remove(path)


class TestDependencyContract:

    def test_lane_requirements_declares_onnxruntime(self):
        # 不写入 pyproject/uv.lock：避免镜像源改写全局锁文件；C3 用独立 requirements 安装
        text = read("selfdrive/carrot/requirements_lane.txt")
        assert "onnxruntime" in text

    def test_process_config_includes_lane_runner(self):
        text = read("system/manager/process_config.py")
        assert 'PythonProcess("lane_runner", "selfdrive.carrot.lane_runner"' in text

    def test_ensure_extra_site_packages_idempotent(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            orig = list(sys.path)
            try:
                lane_runtime.ensure_extra_site_packages(tmpdir)
                lane_runtime.ensure_extra_site_packages(tmpdir)
                assert sys.path.count(tmpdir) == 1
            finally:
                sys.path[:] = orig

    def test_lane_runner_limits_threads_conflate_and_rate(self):
        text = read("selfdrive/carrot/lane_runner.py")
        assert "ensure_extra_site_packages" in text
        assert "intra_op_num_threads = 2" in text
        assert "inter_op_num_threads = 1" in text
        assert "VISION_STREAM_ROAD, True" in text
        assert "LANE_RUNNER_HZ" in text


if __name__ == "__main__":
    unittest.main()
