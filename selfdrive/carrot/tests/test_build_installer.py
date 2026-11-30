#!/usr/bin/env python3
"""TDD tests for patching AGNOS installer binaries with GitHub URL and branch."""
import importlib.util
import os
from pathlib import Path
import pytest

ROOT = Path(__file__).resolve().parents[3]
SCRIPT_PATH = ROOT / "scripts" / "build_installer.py"
TEMPLATE_ENV = os.environ.get("INSTALLER_TEMPLATE_PATH", "")
TEMPLATE_PATH = Path(TEMPLATE_ENV) if TEMPLATE_ENV else None


def _load_module():
  spec = importlib.util.spec_from_file_location("build_installer", SCRIPT_PATH)
  mod = importlib.util.module_from_spec(spec)
  assert spec.loader is not None
  spec.loader.exec_module(mod)
  return mod


def test_patch_installer_bytes_preserves_size_and_replaces_url_and_branch():
  assert SCRIPT_PATH.exists(), f"Missing {SCRIPT_PATH}"
  mod = _load_module()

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

  assert len(out) == len(fake_bin)
  assert out.startswith(b"\x7fELF")
  assert b"kain-git.iepose.cn" not in out
  assert target_url.encode("utf-8") + b"\x00" in out
  assert b"Installing cp-custo-amap" + b" " * 22 + b"\x00" in out
  assert b"git remote set-branches --add origin cp-custo-amap\x00" in out
  assert b"git checkout cp-custo-amap\x00" in out
  assert b"git reset --hard origin/cp-custo-amap\x00" in out


def test_patch_installer_rejects_whitespace_or_nul():
  mod = _load_module()
  fake_bin = b"\x7fELF" + b"\x00" * 32
  with pytest.raises(ValueError, match="branch"):
    mod.patch_installer_bytes(fake_bin, "https://github.com/a/b.git", "cp; rm -rf /")
  with pytest.raises(ValueError, match="repo_url"):
    mod.patch_installer_bytes(fake_bin, "https://github.com/a/b.git\x00evil", "cp")


@pytest.mark.skipif(not (TEMPLATE_PATH and TEMPLATE_PATH.exists()), reason="INSTALLER_TEMPLATE_PATH not set or missing")
def test_real_template_patch_cp_custo_amap_and_custo_new():
  mod = _load_module()
  raw = TEMPLATE_PATH.read_bytes()
  target_url = "https://github.com/fds2003/openpilot-ck89757.git"

  for branch in ("cp-custo-amap", "custo-new"):
    out = mod.patch_installer_bytes(raw, target_url, branch)
    assert len(out) == len(raw)
    assert b"kain-git.iepose.cn" not in out
    assert target_url.encode("utf-8") + b"\x00" in out
    assert f"git checkout {branch}\x00".encode("utf-8") in out
    assert f"git reset --hard origin/{branch}\x00".encode("utf-8") in out
