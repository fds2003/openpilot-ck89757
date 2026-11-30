#!/usr/bin/env python3
"""TDD unit tests for VCruiseCarrot button stability (aligned with custo-new)."""
import functools
import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np  # noqa: F401 - preload once before sys.modules patching


ROOT = Path(__file__).resolve().parents[3]
CRUISE_PATH = ROOT / "selfdrive" / "car" / "cruise.py"


class _FakeButtonType:
  unknown = 0
  accelCruise = 1
  decelCruise = 2
  gapAdjustCruise = 3
  cancel = 4
  lfaButton = 5
  paddleLeft = 6
  paddleRight = 7
  setCruise = 8
  resumeCruise = 9


@functools.lru_cache(maxsize=1)
def _load_cruise_module():
  fake_modules = {}
  if "cereal" not in sys.modules:
    cereal_mod = types.ModuleType("cereal")
    car_mod = types.ModuleType("cereal.car")
    btn_evt_cls = types.SimpleNamespace(Type=_FakeButtonType)
    car_mod.CarState = types.SimpleNamespace(ButtonEvent=btn_evt_cls)
    cereal_mod.car = car_mod
    fake_modules["cereal"] = cereal_mod
    fake_modules["cereal.car"] = car_mod

  if "openpilot.common.conversions" not in sys.modules:
    op_mod = sys.modules.get("openpilot") or types.ModuleType("openpilot")
    common_mod = types.ModuleType("openpilot.common")
    conv_mod = types.ModuleType("openpilot.common.conversions")
    conv_mod.Conversions = types.SimpleNamespace(KPH_TO_MS=1 / 3.6, MS_TO_KPH=3.6, MPH_TO_KPH=1.609344, MS_TO_MPH=2.236936)
    params_mod = types.ModuleType("openpilot.common.params")

    class _FakeParams:
      def __init__(self, *args, **kwargs):
        pass
      def get_int(self, key):
        return 0
      def get_bool(self, key):
        return False
      def get_float(self, key):
        return 0.0
      def put_int_nonblocking(self, key, val):
        pass
      def put_bool_nonblocking(self, key, val):
        pass

    params_mod.Params = _FakeParams
    op_mod.common = common_mod
    common_mod.conversions = conv_mod
    common_mod.params = params_mod
    fake_modules.update({
      "openpilot": op_mod,
      "openpilot.common": common_mod,
      "openpilot.common.conversions": conv_mod,
      "openpilot.common.params": params_mod,
    })

  if "opendbc" not in sys.modules:
    opendbc_mod = types.ModuleType("opendbc")
    od_car_mod = types.ModuleType("opendbc.car")
    structs_mod = types.ModuleType("opendbc.car.structs")
    structs_mod.CarState = types.SimpleNamespace(
      GearShifter=types.SimpleNamespace(drive=1, park=0)
    )
    od_car_mod.structs = structs_mod
    opendbc_mod.car = od_car_mod
    fake_modules.update({
      "opendbc": opendbc_mod,
      "opendbc.car": od_car_mod,
      "opendbc.car.structs": structs_mod,
    })

  with patch.dict(sys.modules, fake_modules):
    spec = importlib.util.spec_from_file_location("cruise_under_test", CRUISE_PATH)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


def _mk_vcruise(mod):
  vc = mod.VCruiseCarrot.__new__(mod.VCruiseCarrot)
  vc.CP = types.SimpleNamespace(pcmCruise=True)
  vc.frame = 0
  vc.v_cruise_kph = 70
  vc.v_cruise_cluster_kph = 70
  vc.v_cruise_kph_last = 70
  vc.long_pressed = False
  vc.button_cnt = 0
  vc.button_prev = mod.ButtonType.unknown
  vc.button_long_time = 50
  vc.is_metric = True
  vc._cruise_speed_unit = 10
  vc._cruise_speed_unit_basic = 1
  vc._cruise_button_mode = 0
  vc._cruise_speed_min = 5
  vc._cruise_speed_max = 161
  vc.carrot_cmd_index_last = 0
  vc.carrot_cmd_index = 0
  vc.carrot_cmd = ""
  vc.carrot_arg = ""
  vc._add_log = lambda *_a, **_k: None
  return vc


def _evt(mod, btype, pressed):
  return types.SimpleNamespace(type=btype, pressed=pressed)


class TestCruiseButtonStability(unittest.TestCase):

  def setUp(self):
    self.mod = _load_cruise_module()

  def test_long_press_threshold_is_50_frames_not_40(self):
    """Align with custo-new CRUISE_LONG_PRESS=50 (0.5s) to prevent accidental +10 jumps."""
    vc = _mk_vcruise(self.mod)
    bt = self.mod.ButtonType.accelCruise
    # Press on frame 1
    kph, out_bt, long_p = vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt, True)]), 70)
    self.assertFalse(long_p)
    # Hold up to 45 frames (0.45s): MUST NOT trigger long_pressed yet
    for _ in range(44):
      kph, out_bt, long_p = vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[]), kph)
    self.assertFalse(long_p, "45 frames (0.45s) must not trigger long press jump")
    self.assertEqual(kph, 70)
    # Hold past 50 frames (frame 51): triggers long press +10 on that frame
    for _ in range(6):
      kph, out_bt, long_p = vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[]), kph)
    self.assertTrue(long_p)
    self.assertEqual(out_bt, bt)
    self.assertEqual(kph, 80)

  def test_short_press_no_float_jitter_double_jump(self):
    """Floating-point drift like 69.999 must not jump +2 when unit=1 (or +10 when unit=5)."""
    vc = _mk_vcruise(self.mod)
    bt = self.mod.ButtonType.accelCruise
    vc._cruise_speed_unit_basic = 1
    # Press and release within 5 frames
    vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt, True)]), 69.999)
    for _ in range(3):
      vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[]), 69.999)
    kph, out_bt, long_p = vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt, False)]), 69.999)
    self.assertFalse(long_p)
    self.assertEqual(out_bt, bt)
    self.assertEqual(kph, 71, "69.999 (~70) + 1 step must land on 71, not double-jump to 72")

  def test_short_press_unit_5_on_exact_multiple(self):
    vc = _mk_vcruise(self.mod)
    bt_up = self.mod.ButtonType.accelCruise
    bt_dn = self.mod.ButtonType.decelCruise
    vc._cruise_speed_unit_basic = 5

    vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt_up, True)]), 70)
    kph, _, _ = vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt_up, False)]), 70)
    self.assertEqual(kph, 75)

    vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt_dn, True)]), 70)
    kph, _, _ = vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt_dn, False)]), 70)
    self.assertEqual(kph, 65)

  def test_long_press_float_drift_does_not_stall_at_boundary(self):
    """Float drift (e.g. 69.999 or 70.001) during long press must step cleanly by 10."""
    vc = _mk_vcruise(self.mod)
    bt_up = self.mod.ButtonType.accelCruise
    vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt_up, True)]), 69.999)
    kph = 69.999
    for _ in range(51):
      kph, out_bt, long_p = vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[]), kph)
    self.assertTrue(long_p)
    self.assertEqual(kph, 80, "69.999 (~70) long-press accel should step to 80, not stall at 70")

  def test_imperial_short_press_does_not_round_to_tenth_kph(self):
    """When is_metric=False (mph), _round_base_kph must preserve exact MPH_TO_KPH multiple."""
    vc = _mk_vcruise(self.mod)
    vc.is_metric = False
    vc._cruise_speed_unit_basic = 1
    mph_to_kph = self.mod.CV.MPH_TO_KPH
    base_50mph_kph = 50.0 * mph_to_kph
    self.assertEqual(vc._round_base_kph(base_50mph_kph, False), base_50mph_kph)
    bt_up = self.mod.ButtonType.accelCruise
    vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt_up, True)]), base_50mph_kph)
    kph, _, long_p = vc._prepare_buttons(types.SimpleNamespace(buttonEvents=[_evt(self.mod, bt_up, False)]), base_50mph_kph)
    self.assertFalse(long_p)
    self.assertAlmostEqual(kph, 51.0 * mph_to_kph, places=3)

  def test_carrot_speed_limit_command_updates_v_cruise_and_ignores_invalid(self):
    """SPEED_LIMIT from AmapNavi-Reborn (e.g. +-5 step or ramp decel) must update v_cruise_kph."""
    vc = _mk_vcruise(self.mod)
    vc.carrot_cmd_index = 1
    vc.carrot_cmd = "SPEED_LIMIT"
    vc.carrot_arg = "85"
    kph, _, _ = vc._carrot_command(70, 0, False)
    self.assertEqual(kph, 85)

    # Zero or out-of-range/non-numeric must not corrupt v_cruise_kph
    for bad_arg in ("0", "-5", "200", "bad"):
      vc.carrot_cmd_index += 1
      vc.carrot_arg = bad_arg
      kph_after, _, _ = vc._carrot_command(85, 0, False)
      self.assertEqual(kph_after, 85, f"bad_arg={bad_arg!r} should leave v_cruise_kph unchanged")
