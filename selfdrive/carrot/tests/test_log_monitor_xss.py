#!/usr/bin/env python3
"""P2-3: log_monitor 存储型 XSS 防护。

监控页 JS 将 /logs JSON 字段直插 innerHTML；swaglog 内容可含任意文本
（且服务绑 0.0.0.0:8089 局域网可达）。get_error_summary 必须对
daemon/file/message/exc_tail 做 HTML 转义。
"""
import json
import os
import tempfile

from openpilot.selfdrive.carrot.log_monitor import escape_html, get_error_summary


def test_escape_html_neutralizes_vectors():
  assert escape_html("<script>alert(1)</script>") == "&lt;script&gt;alert(1)&lt;/script&gt;"
  assert escape_html('<img src=x onerror="p(1)">') not in None.__class__ and '"' not in escape_html('"')
  assert "&amp;" in escape_html("a&b")
  assert escape_html(123) == "123"


def _write_log(tmp, obj):
  p = os.path.join(tmp, "swaglog.0000000001")
  with open(p, "w", encoding="utf-8") as f:
    f.write(json.dumps(obj) + "\n")
  return tmp


def test_error_summary_escapes_malicious_log_fields():
  payload = {
    "ctx": {"daemon": "<script>evil()</script>"},
    "levelnum": 40,
    "filename": 'x"><svg onload=alert(1)>',
    "lineno": 1,
    "created": 1000.0,
    "msg$s": "<script>alert(1)</script>",
    "exc_info": "boom\n<script>document.location='//evil'</script>",
  }
  with tempfile.TemporaryDirectory() as tmp:
    _write_log(tmp, payload)
    res = get_error_summary(log_dir=tmp)
  assert res["total_errors"] == 1
  err = res["errors"][0]
  for field in ("daemon", "message", "exc_tail"):
    assert "<script>" not in err[field], f"{field} 含未转义脚本"
    assert "&lt;script&gt;" in err[field], f"{field} 必须已转义"
  # file 字段同样不得含未转义引号/标签
  assert '"' not in err["file"]
  assert "svg" in err["file"] and "&lt;" in err["file"]
