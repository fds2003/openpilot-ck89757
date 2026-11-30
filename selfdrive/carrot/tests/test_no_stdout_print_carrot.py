#!/usr/bin/env python3
"""P2-8: amap_navi / carrot_man / carrot_serv 线程禁止 print 直写 stdout。

控制/遥测线程 print 为行缓冲阻塞调用，存在卡帧风险（AGENTS.md）；
结构化日志走 cloudlog（ZMQ 非阻塞）。契约：三文件非注释行不得出现 print(。
"""
import re
from pathlib import Path

C3_ROOT = Path(__file__).resolve().parents[3]
FILES = [
  C3_ROOT / "selfdrive" / "carrot" / "amap_navi.py",
  C3_ROOT / "selfdrive" / "carrot" / "carrot_man.py",
  C3_ROOT / "selfdrive" / "carrot" / "carrot_serv.py",
]


def _active_print_lines(path):
  bad = []
  for i, l in enumerate(path.read_text(encoding="utf-8").split("\n"), 1):
    if l.strip().startswith("#"):
      continue
    # 跳过字符串字面量里的 "print("（如文档字符串）——按行首非注释简单判定
    if re.search(r'(?<![\w#."])print\(', l):
      bad.append(f"{path.name}:L{i}: {l.strip()[:70]}")
  return bad


def test_no_stdout_print_in_carrot_threads():
  bad = []
  for f in FILES:
    assert f.exists(), f"missing: {f}"
    bad.extend(_active_print_lines(f))
  assert bad == [], "存在 stdout print（应改 cloudlog）:\n" + "\n".join(bad)


def test_cloudlog_imported_in_all_three():
  for f in FILES:
    src = f.read_text(encoding="utf-8")
    assert "from openpilot.common.swaglog import cloudlog" in src, f"{f.name} 缺 cloudlog 导入"


def test_zmq_request_log_does_not_leak_token():
  """S-1: 7710 请求日志不得打印含 _token 的原文。"""
  src = (C3_ROOT / "selfdrive" / "carrot" / "carrot_man.py").read_text(encoding="utf-8")
  assert "Received:7710 request: {msg_text}" not in src, "7710 日志不得打印原始报文（含 _token）"
