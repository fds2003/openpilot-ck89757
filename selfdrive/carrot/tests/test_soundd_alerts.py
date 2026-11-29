#!/usr/bin/env python3
"""TDD contract test for selfdrive/ui/soundd.py alert loop counts."""
import ast
from pathlib import Path
import unittest


SOUNDD_PATH = Path(__file__).resolve().parents[3] / "selfdrive" / "ui" / "soundd.py"

SINGLE_PLAY_CARROT_ALERTS = {
  "longEngaged", "longDisengaged", "trafficSignGreen", "trafficSignChanged",
  "trafficError", "bsdWarning", "laneChange", "preLaneChange",
  "atcCancel", "atcResume", "preLaneChangeLeft", "preLaneChangeRight",
  "laneChangeOk", "lastLane", "newLane", "laneChangeEnd",
  "stopStop", "stopping", "autoHold", "engage2", "disengage2",
  "speedDown", "audioTurn", "reverseGear",
  *(f"audio{i}" for i in range(1, 11)),
}

INFINITE_SAFETY_ALERTS = {
  "promptRepeat",
  "promptDistracted",
  "warningSoft",
  "warningImmediate",
}


def _extract_sound_loop_counts() -> dict[str, int | None]:
  tree = ast.parse(SOUNDD_PATH.read_text(encoding="utf-8"), filename=str(SOUNDD_PATH))
  for node in tree.body:
    if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.target.id == "sound_list":
      assert isinstance(node.value, ast.Dict)
      loops: dict[str, int | None] = {}
      for key_node, val_node in zip(node.value.keys, node.value.values, strict=True):
        assert isinstance(key_node, ast.Attribute)
        assert isinstance(val_node, ast.Tuple) and len(val_node.elts) == 3
        loops[key_node.attr] = ast.literal_eval(val_node.elts[1])
      return loops
  raise AssertionError("sound_list assignment not found in soundd.py")


class TestSounddAlertLoops(unittest.TestCase):

  def test_carrot_alerts_play_once_only(self):
    loops = _extract_sound_loop_counts()
    for name in sorted(SINGLE_PLAY_CARROT_ALERTS):
      self.assertIn(name, loops, f"Missing alert in sound_list: {name}")
      self.assertEqual(loops[name], 1, f"{name} must play once (1), got {loops[name]!r}")

  def test_safety_alerts_remain_infinite(self):
    loops = _extract_sound_loop_counts()
    for name in sorted(INFINITE_SAFETY_ALERTS):
      self.assertIn(name, loops, f"Missing safety alert in sound_list: {name}")
      self.assertIsNone(loops[name], f"{name} must remain infinite (None)")


if __name__ == "__main__":
  unittest.main()
