#!/usr/bin/env python3
"""P1-4 / P2-6: set_time 加固 + 删除可注入死代码 + 控制路径源信任。

1. carrot_serv._update_system_time（os.system 注入 timezone，死代码）必须删除；
2. set_time 必须校验时区（正则白名单 + zoneinfo 路径核查），拒绝路径穿越/注入；
3. update() 的 epochTime 同步必须受 control_trusted 门槛（回环/显式白名单）；
4. udp_trust.is_control_trusted 纯逻辑语义。

set_time 经 AST 从 carrot_serv.py 抽取并以 stub 执行（不触真实 subprocess）。
"""
import ast
import re
import types
from pathlib import Path

C3_ROOT = Path(__file__).resolve().parents[3]
CARROT_SERV = C3_ROOT / "selfdrive" / "carrot" / "carrot_serv.py"
UDP_TRUST = C3_ROOT / "selfdrive" / "carrot" / "udp_trust.py"


def _load_set_time():
  src = CARROT_SERV.read_text(encoding="utf-8")
  tree = ast.parse(src)
  ns = {}
  # 模块级常量一并带入（保持生产源码单一实现）
  for node in tree.body:
    if isinstance(node, ast.Assign) and any(
        isinstance(t, ast.Name) and t.id == "_VALID_TZ_RE" for t in node.targets):
      mod = ast.Module(body=[node], type_ignores=[])
      ns.setdefault("re", re)  # 常量定义依赖 re
      exec(compile(mod, str(CARROT_SERV), "exec"), ns)
  for node in tree.body:
    if isinstance(node, ast.ClassDef) and node.name == "CarrotServ":
      for item in node.body:
        if isinstance(item, ast.FunctionDef) and item.name == "set_time":
          mod = ast.Module(body=[item], type_ignores=[])
          exec(compile(mod, str(CARROT_SERV), "exec"), ns)
          return ns["set_time"]
  return None


def _stub_env(localtime_size=None, localtime_exists=False, localtime_islink=False):
  """构造 os/subprocess/cloudlog/print stub，捕获 subprocess.run 调用。"""
  calls = []

  def fake_run(cmd, **kwargs):
    calls.append(cmd)
    return types.SimpleNamespace(returncode=0)

  os_stub = types.SimpleNamespace(
    path=types.SimpleNamespace(
      getsize=lambda p: localtime_size if localtime_size is not None else 100,
      exists=lambda p: localtime_exists,
      islink=lambda p: localtime_islink,
      isfile=lambda p: True,  # set_time 的 zoneinfo 实体核查（P1-4）
    ),
  )
  cloudlog_stub = types.SimpleNamespace(warning=lambda *a, **k: None, info=lambda *a, **k: None)
  return calls, fake_run, os_stub, cloudlog_stub


def test_update_system_time_removed():
  src = CARROT_SERV.read_text(encoding="utf-8")
  assert "_update_system_time" not in src, "可注入死代码 _update_system_time 必须删除"
  assert "os.system(" not in src, "carrot_serv.py 不得使用 os.system（注入面）"


def test_set_time_rejects_invalid_timezone():
  set_time = _load_set_time()
  assert set_time is not None
  for bad in ("../../etc", "x; reboot", "Asia/Shanghai && reboot", "", None, 123):
    calls, fake_run, os_stub, cloudlog_stub = _stub_env()
    try:
      _exec_set_time(set_time, bad, 1700000000, calls, fake_run, os_stub, cloudlog_stub)
    except Exception:
      pass  # 拒绝路径允许抛异常，但绝不允许落到 subprocess
    assert calls == [], f"非法时区 {bad!r} 不得触发任何 subprocess 调用"


def test_set_time_accepts_valid_timezone():
  set_time = _load_set_time()
  calls, fake_run, os_stub, cloudlog_stub = _stub_env(localtime_size=0)
  _exec_set_time(set_time, "Asia/Shanghai", 1700000000, calls, fake_run, os_stub, cloudlog_stub)
  assert calls, "合法时区且时钟偏差大时应执行设置"
  ln_calls = [c for c in calls if isinstance(c, list) and "ln" in c]
  assert ln_calls, "应使用 list 形式 subprocess 建 localtime 链接"
  assert any("/usr/share/zoneinfo/Asia/Shanghai" in str(c) for c in ln_calls), \
    "zoneinfo 目标必须位于 /usr/share/zoneinfo 下"


def test_update_gates_epoch_time_with_control_trusted():
  src = CARROT_SERV.read_text(encoding="utf-8")
  assert re.search(r"def update\(self, json, control_trusted=False\)", src), \
    "update() 必须接受 control_trusted 门槛参数（默认 False，保守）"
  # epochTime 同步分支必须受 control_trusted 门控
  assert re.search(r'control_trusted and\s+"epochTime" in json', src) or \
         re.search(r'"epochTime" in json and control_trusted', src), \
    "epochTime 远程同步必须受 control_trusted 门控"


def test_is_control_trusted():
  tree = ast.parse(UDP_TRUST.read_text(encoding="utf-8"))
  ns = {}
  for node in tree.body:
    if isinstance(node, ast.FunctionDef) and node.name == "is_control_trusted":
      mod = ast.Module(body=[node], type_ignores=[])
      exec(compile(mod, str(UDP_TRUST), "exec"), ns)
  fn = ns.get("is_control_trusted")
  assert fn is not None, "udp_trust.py 必须提供 is_control_trusted(ip, allowed)"
  assert fn("127.0.0.1", set()) is True, "回环恒信任"
  assert fn("::1", set()) is True
  assert fn("192.168.43.50", {"192.168.43.50"}) is True, "显式白名单信任"
  assert fn("192.168.43.66", {"192.168.43.50"}) is False, "同网段学习源不受控制路径信任"
  assert fn("192.168.43.66", None) is False


def _exec_set_time(set_time, timezone, epoch, calls, fake_run, os_stub, cloudlog_stub):
  """在 stub 命名空间中执行 set_time（os/subprocess/print 均为捕获桩）。"""
  import datetime as _dt
  # set_time 内部 import datetime / 使用 os / subprocess / print —— 全部注入桩
  fake_subprocess = types.SimpleNamespace(run=fake_run, CalledProcessError=Exception)
  captured = {"print": []}
  import builtins
  real_print = builtins.print
  set_time.__globals__["os"] = os_stub
  set_time.__globals__["subprocess"] = fake_subprocess
  set_time.__globals__["cloudlog"] = cloudlog_stub
  set_time.__globals__["_calls"] = calls
  builtins_print_backup = builtins.print
  builtins.print = lambda *a, **k: captured["print"].append(a)
  try:
    set_time(None, epoch, timezone)  # AST 抽取的是未绑定函数，self 传 None
  finally:
    builtins.print = builtins_print_backup
