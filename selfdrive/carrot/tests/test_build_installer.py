#!/usr/bin/env python3
"""TDD tests for patching AGNOS installer binaries with GitHub URL and branch."""
import importlib.util
from pathlib import Path
import unittest


ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = ROOT / "scripts" / "build_installer.py"
TEMPLATE_PATH = Path(r"E:\汽车\库斯途升级破解\cp")


def _load_module():
  spec = importlib.util.spec_from_file_location("build_installer", SCRIPT_PATH)
  mod = importlib.util.module_from_spec(spec)
  assert spec.loader is not None
  spec.loader.exec_module(mod)
  return mod


class TestBuildInstaller(unittest.TestCase):

  def test_patch_installer_bytes_preserves_size_and_replaces_url_and_branch(self):
    self.assertTrue(SCRIPT_PATH.exists(), f"Missing {SCRIPT_PATH}")
    mod = _load_module()

    # Build minimal synthetic installer layout matching the binary slots
    fake_bin = (
      b"\x7fELF" + b"\x00" * 100
      + b"Installing cp" + b" " * 33 + b"\x00"
      + b"https://kain-git.iepose.cn/ck89757/openpilot.git" + b"\x00" * 25
      + b"git remote set-branches --add origin cp" + b"\x00" * 40
      + b"git checkout cp" + b"\x00" * 40
      + b"git reset --hard origin/cp" + b"\x00" * 40
    )
    target_url = "https://github.com/fds2003/openpilot-ck89757.git"
    out = mod.patch_installer_bytes(fake_bin, target_url, "cp-custo-amap")

    self.assertEqual(len(out), len(fake_bin))
    self.assertTrue(out.startswith(b"\x7fELF"))
    self.assertNotIn(b"kain-git.iepose.cn", out)
    self.assertIn(target_url.encode("utf-8") + b"\x00", out)
    self.assertIn(b"Installing cp-custo-amap" + b" " * 22 + b"\x00", out)
    self.assertIn(b"git remote set-branches --add origin cp-custo-amap\x00", out)
    self.assertIn(b"git checkout cp-custo-amap\x00", out)
    self.assertIn(b"git reset --hard origin/cp-custo-amap\x00", out)

  @unittest.skipUnless(TEMPLATE_PATH.exists(), "Local installer template not present")
  def test_real_template_patch_cp_custo_amap_and_custo_new(self):
    mod = _load_module()
    raw = TEMPLATE_PATH.read_bytes()
    target_url = "https://github.com/fds2003/openpilot-ck89757.git"

    for branch in ("cp-custo-amap", "custo-new"):
      out = mod.patch_installer_bytes(raw, target_url, branch)
      self.assertEqual(len(out), len(raw))
      self.assertNotIn(b"kain-git.iepose.cn", out)
      self.assertIn(target_url.encode("utf-8") + b"\x00", out)
      self.assertIn(f"git checkout {branch}\x00".encode("utf-8"), out)
      self.assertIn(f"git reset --hard origin/{branch}\x00".encode("utf-8"), out)


if __name__ == "__main__":
  unittest.main()
