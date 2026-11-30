#!/usr/bin/env python3
"""TDD unit tests for dual-source traffic light fusion (Amap + local vision ROI)."""
import unittest

from selfdrive.carrot.traffic_light_fusion import (
  LIGHT_GREEN,
  LIGHT_OFF,
  LIGHT_RED,
  fuse_traffic_light,
)


class TestTrafficLightFusion(unittest.TestCase):

  def test_works_independently_when_amap_navi_reborn_is_off(self):
    self.assertEqual(
      fuse_traffic_light(amap_state=LIGHT_RED, amap_alive=False,
                         vision_state=LIGHT_GREEN, vision_conf=0.72, vision_alive=True),
      LIGHT_GREEN,
    )
    self.assertEqual(
      fuse_traffic_light(amap_state=LIGHT_OFF, amap_alive=False,
                         vision_state=LIGHT_RED, vision_conf=0.70, vision_alive=True),
      LIGHT_RED,
    )
    self.assertEqual(
      fuse_traffic_light(amap_state=LIGHT_OFF, amap_alive=False,
                         vision_state=LIGHT_GREEN, vision_conf=0.40, vision_alive=True),
      LIGHT_OFF,
    )

  def test_falls_back_to_amap_when_vision_disabled(self):
    self.assertEqual(
      fuse_traffic_light(amap_state=LIGHT_RED, amap_alive=True,
                         vision_state=LIGHT_GREEN, vision_conf=0.95, vision_alive=False),
      LIGHT_RED,
    )

  def test_red_safety_priority_prevents_running_red_light(self):
    # Vision says RED while Amap says GREEN -> RED wins
    self.assertEqual(
      fuse_traffic_light(amap_state=LIGHT_GREEN, amap_alive=True,
                         vision_state=LIGHT_RED, vision_conf=0.70, vision_alive=True),
      LIGHT_RED,
    )
    # Amap says RED while Vision has moderate-conf GREEN (< 0.80) -> stay RED
    self.assertEqual(
      fuse_traffic_light(amap_state=LIGHT_RED, amap_alive=True,
                         vision_state=LIGHT_GREEN, vision_conf=0.70, vision_alive=True),
      LIGHT_RED,
    )

  def test_vision_green_fills_missing_amap_data(self):
    self.assertEqual(
      fuse_traffic_light(amap_state=LIGHT_OFF, amap_alive=True,
                         vision_state=LIGHT_GREEN, vision_conf=0.70, vision_alive=True),
      LIGHT_GREEN,
    )

  def test_high_conf_vision_green_overrides_stale_amap_red(self):
    self.assertEqual(
      fuse_traffic_light(amap_state=LIGHT_RED, amap_alive=True,
                         vision_state=LIGHT_GREEN, vision_conf=0.85, vision_alive=True),
      LIGHT_GREEN,
    )


if __name__ == "__main__":
  unittest.main()
