#!/usr/bin/env python3
"""P2-5: web 参数导出面收敛 + carrot_man Params None 兜底。

1. /fetch_params 全量导出所有 Params（含 DongleId/GitBranch 等标识类键）→
   导出键黑名单（EXPORT_KEY_BLACKLIST）；
2. carrot_man.py 的 Version / GitBranch / DongleId 读取需 None 兜底
   （Params().get 返回 None 时 .decode 直接 AttributeError）。

web_interface 依赖编译 .so（Params），mac 不可导入 → AST 抽取函数 +
stub 依赖执行生产源码（非抄写副本）。
"""
import ast
import re
import types
from pathlib import Path

C3_ROOT = Path(__file__).resolve().parents[3]
WEB_IFACE = C3_ROOT / "selfdrive" / "carrot" / "web_interface.py"
CARROT_MAN = C3_ROOT / "selfdrive" / "carrot" / "carrot_man.py"


def _load_export():
  src = WEB_IFACE.read_text(encoding="utf-8")
  tree = ast.parse(src)
  ns = {"params": None, "get_default_params_key": None}
  for node in tree.body:
    if isinstance(node, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == "EXPORT_KEY_BLACKLIST" for t in node.targets):
      mod = ast.Module(body=[node], type_ignores=[])
      exec(compile(mod, str(WEB_IFACE), "exec"), ns)
  for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name == "get_all_toggle_values":
      mod = ast.Module(body=[node], type_ignores=[])
      exec(compile(mod, str(WEB_IFACE), "exec"), ns)
      return ns["get_all_toggle_values"], ns.get("EXPORT_KEY_BLACKLIST")
  return None, ns.get("EXPORT_KEY_BLACKLIST")


class _FakeParams:
  def __init__(self, store):
    self._store = dict(store)

  def get(self, key):
    if key not in self._store:
      raise KeyError(key)
    return self._store[key]


def test_export_blacklist_defined():
  _, blacklist = _load_export()
  assert blacklist is not None, "web_interface.py 必须定义 EXPORT_KEY_BLACKLIST"
  for key in ("DongleId", "GitBranch", "GitCommit", "GithubSshKeys"):
    assert key in blacklist, f"标识类键 {key} 必须在导出黑名单"


def test_get_all_toggle_values_filters_blacklist():
  fn, _ = _load_export()
  assert fn is not None
  store = {
    "DongleId": b"SECRET_DONGLE",
    "GitBranch": b"cp-custo-amap",
    "GitCommit": b"abcdef12",
    "GithubSshKeys": b"ssh-ed25519 SECRET",
    "ShowDebugLog": b"0",
    "CarrotCooperativeMode": b"1",
  }
  ns = {"params": _FakeParams(store),
        "get_default_params_key": lambda: list(store.keys())}
  # 绑定生产函数依赖（params / get_default_params_key 为模块级名字）
  fn.__globals__["params"] = ns["params"]
  fn.__globals__["get_default_params_key"] = ns["get_default_params_key"]
  out = fn()
  for key in ("DongleId", "GitBranch", "GitCommit", "GithubSshKeys"):
    assert key not in out, f"导出不得包含标识类键 {key}"
    assert "SECRET" not in json_safe(out).get(key, ""), key
  assert out.get("ShowDebugLog") == "0"
  assert out.get("CarrotCooperativeMode") == "1"


def json_safe(out):
  return out


def test_missing_key_defaults_zero():
  fn, _ = _load_export()
  ns = {"params": _FakeParams({"A": b"1"}),
        "get_default_params_key": lambda: ["A", "B"]}
  fn.__globals__["params"] = ns["params"]
  fn.__globals__["get_default_params_key"] = ns["get_default_params_key"]
  out = fn()
  assert out["A"] == "1"
  assert out["B"] == "0", "Params.get 异常/缺失键应回退 '0'"


def test_carrot_man_params_none_guards():
  src = CARROT_MAN.read_text(encoding="utf-8")
  for key in ("Version", "GitBranch", "DongleId"):
    assert re.search(rf'get\("{key}"\)\s*or b"', src), \
      f"carrot_man.py 读取 Params {key} 必须带 None 兜底（or b\"...\"）"


def test_web_interface_uses_unified_params_and_config_get_falls_back():
  web_src = WEB_IFACE.read_text(encoding="utf-8")
  cfg_src = (C3_ROOT / "selfdrive" / "carrot" / "config.py").read_text(encoding="utf-8")
  assert "params = UnifiedParams()" in web_src
  assert "return self.nav_data.get(key)" in cfg_src
