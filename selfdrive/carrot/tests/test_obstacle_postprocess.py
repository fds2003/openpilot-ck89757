#!/usr/bin/env python3
"""TDD unit tests for lightweight 2-wheeler/pedestrian/cone postprocessing."""
import unittest

from selfdrive.carrot.obstacle_postprocess import (
  Detection,
  ObstacleSummary,
  estimate_ground_distance_m,
  evaluate_right_near_obstacles,
)


class TestObstaclePostprocess(unittest.TestCase):

  def test_detects_right_near_motorcycle_and_returns_closest(self):
    dets = [
      # Far pedestrian on far right (ignore)
      Detection(cls_name="person", score=0.80, x1=0.80, y1=0.45, x2=0.85, y2=0.56),
      # Near right-side e-bike/motorcycle inside [-0.3, 1.8]m lateral, <25m
      Detection(cls_name="motorcycle", score=0.72, x1=0.54, y1=0.55, x2=0.66, y2=0.80),
      # Car in front (not a 2-wheeler/pedestrian/cone target)
      Detection(cls_name="car", score=0.95, x1=0.42, y1=0.50, x2=0.58, y2=0.75),
    ]
    summary = evaluate_right_near_obstacles(dets)
    self.assertIsInstance(summary, ObstacleSummary)
    self.assertTrue(summary.right_near)
    self.assertEqual(summary.cls_name, "motorcycle")
    self.assertEqual(summary.count, 1)
    self.assertLess(summary.min_dist_m, 25.0)
    self.assertGreater(summary.min_dist_m, 2.0)

  def test_ignores_low_confidence_and_sky_boxes(self):
    dets = [
      Detection(cls_name="person", score=0.25, x1=0.52, y1=0.55, x2=0.60, y2=0.80),
      Detection(cls_name="traffic_cone", score=0.90, x1=0.52, y1=0.20, x2=0.56, y2=0.35),
    ]
    summary = evaluate_right_near_obstacles(dets)
    self.assertFalse(summary.right_near)
    self.assertEqual(summary.count, 0)
    self.assertEqual(summary.min_dist_m, 0.0)

  def test_cone_and_bicycle_on_right_lane_edge_trigger(self):
    dets = [
      Detection(cls_name="traffic_cone", score=0.68, x1=0.56, y1=0.62, x2=0.62, y2=0.78),
      Detection(cls_name="bicycle", score=0.75, x1=0.51, y1=0.58, x2=0.61, y2=0.85),
    ]
    summary = evaluate_right_near_obstacles(dets)
    self.assertTrue(summary.right_near)
    self.assertEqual(summary.count, 2)
    # Closest one is bicycle (y2=0.85 > 0.78)
    self.assertEqual(summary.cls_name, "bicycle")
    self.assertAlmostEqual(summary.min_dist_m, estimate_ground_distance_m(0.85), places=2)


if __name__ == "__main__":
  unittest.main()
