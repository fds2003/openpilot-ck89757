#!/usr/bin/env python3
"""P1-2: amap_navi standstill 缺失帧兜底判定。

背景：update_navi_carstate 的 standstill 缺失分支直接比较
`self.shared_data.v_ego_m < 0.1`，v_ego_m 初始为 None → TypeError，
炸掉 _data_deal_thread 一轮迭代（盲区数据断流 1s）。

生产实现经 AST 从 amap_navi.py 抽取执行（非抄写副本，杜绝语义漂移；
mac 无编译 .so 环境亦可验证）。
"""
import ast
from pathlib import Path

C3_ROOT = Path(__file__).resolve().parents[3]
AMAP_NAVI = C3_ROOT / "selfdrive" / "carrot" / "amap_navi.py"


def _load_module_function(func_name):
  tree = ast.parse(AMAP_NAVI.read_text(encoding="utf-8"))
  for node in tree.body:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == func_name:
      mod = ast.Module(body=[node], type_ignores=[])
      ns = {}
      exec(compile(mod, str(AMAP_NAVI), "exec"), ns)
      return ns[func_name]
  return None


def test_resolve_standstill_exists_in_production():
  resolve = _load_module_function("resolve_standstill")
  assert resolve is not None, (
    "amap_navi.py 必须抽出模块级 resolve_standstill(cs_standstill, v_ego_m) 纯函数"
    "（standstill 缺失帧兜底，P1-2）")


def test_resolve_standstill_semantics():
  resolve = _load_module_function("resolve_standstill")
  assert resolve is not None, "resolve_standstill 缺失，先完成抽取再测语义"
  # capnp standstill 存在时直通
  assert resolve(True, 5.0) is True
  assert resolve(False, 0.0) is False
  # standstill 缺失：按 v_ego_m 推断
  assert resolve(None, 0.05) is True, "v_ego < 0.1 应判静止"
  assert resolve(None, 1.0) is False, "v_ego >= 0.1 应判非静止"
  # v_ego_m 未知(None)：fail-safe 按静止（抑制侧向盲区，不放行）
  assert resolve(None, None) is True, "v_ego_m 未知必须 fail-safe 判静止（原实现此处 TypeError）"
