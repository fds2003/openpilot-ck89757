#!/usr/bin/env python3
"""TDD unit tests for Stage 3/4 vision shadow ingest (vision_shadow + amap_navi)."""
from pathlib import Path
import types
import unittest

from selfdrive.carrot.vision_shadow import apply_lane_shadow_payload, reset_lane_shadow


ROOT = Path(__file__).resolve().parents[3]
AMAP_NAVI = ROOT / "selfdrive" / "carrot" / "amap_navi.py"


class TestVisionShadowIngest(unittest.TestCase):

  def test_apply_lane_shadow_payload_records_and_rate_limits(self):
    sd = types.SimpleNamespace(
      left_lane=0,
      right_lane=0,
      obs_right_shadow=False,
      obs_dist_shadow=0.0,
      obs_cls_shadow="",
      obs_shadow_ts=0.0,
      obs_shadow_log_ts=0.0,
    )
    logged = []
    apply_lane_shadow_payload(
      sd,
      {"resp": "lane", "left_lane": 1, "right_lane": 0, "obs_right": 1, "obs_dist": 7.5, "obs_cls": "motorcycle"},
      now=100.0,
      log_fn=logged.append,
    )
    self.assertEqual(sd.left_lane, 1)
    self.assertTrue(sd.obs_right_shadow)
    self.assertAlmostEqual(sd.obs_dist_shadow, 7.5)
    self.assertEqual(sd.obs_cls_shadow, "motorcycle")
    self.assertEqual(len(logged), 1)
    self.assertIn("motorcycle", logged[0])

    # Within 2s window: updates distance but does not spam log
    apply_lane_shadow_payload(
      sd,
      {"resp": "lane", "left_lane": 1, "right_lane": 0, "obs_right": 1, "obs_dist": 7.1, "obs_cls": "motorcycle"},
      now=100.5,
      log_fn=logged.append,
    )
    self.assertAlmostEqual(sd.obs_dist_shadow, 7.1)
    self.assertEqual(len(logged), 1)

    # Legacy packet without obs_* resets shadow fields cleanly
    apply_lane_shadow_payload(
      sd,
      {"resp": "lane", "left_lane": 0, "right_lane": 1},
      now=103.0,
      log_fn=logged.append,
    )
    self.assertEqual(sd.left_lane, 0)
    self.assertEqual(sd.right_lane, 1)
    self.assertFalse(sd.obs_right_shadow)
    self.assertEqual(sd.obs_dist_shadow, 0.0)
    self.assertEqual(sd.obs_cls_shadow, "")

    reset_lane_shadow(sd)
    self.assertEqual(sd.left_lane, 0)
    self.assertFalse(sd.obs_right_shadow)

  def test_amap_navi_integrates_vision_shadow(self):
    text = AMAP_NAVI.read_text(encoding="utf-8")
    self.assertIn("apply_lane_shadow_payload", text)
    self.assertIn("reset_lane_shadow", text)


if __name__ == "__main__":
  unittest.main()
