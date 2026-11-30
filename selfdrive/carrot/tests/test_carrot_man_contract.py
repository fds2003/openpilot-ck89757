#!/usr/bin/env python3
"""P2-1 / P2-2: carrot_man.py 契约测试。

1. 全文不得引用未定义的 debug_print（曾致 /radar_data 异常路径 NameError）；
2. `import traceback` 必须位于文件头 import 区（曾在文件末尾，侥幸可用）。
"""
from pathlib import Path

C3_ROOT = Path(__file__).resolve().parents[3]
CARROT_MAN = C3_ROOT / "selfdrive" / "carrot" / "carrot_man.py"


def _lines():
  return CARROT_MAN.read_text(encoding="utf-8").split("\n")


def test_no_undefined_debug_print():
  bad = [i for i, l in enumerate(_lines(), 1) if "debug_print" in l]
  assert bad == [], f"carrot_man.py 不得引用 debug_print（未定义名）: 行 {bad}"


def test_traceback_import_in_header():
  lines = _lines()
  header = "\n".join(lines[:50])
  assert "\nimport traceback" in "\n" + header, (
    "import traceback 必须位于文件头 import 区（前 50 行）")
  tail_imports = [i for i, l in enumerate(lines, 1)
                  if l.strip() == "import traceback" and i > 50]
  assert tail_imports == [], f"文件尾不得残留 import traceback: 行 {tail_imports}"
