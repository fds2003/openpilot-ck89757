#!/usr/bin/env python3
"""Patch an AGNOS installer ELF template with a target Git URL and branch."""
import argparse
from pathlib import Path


ORIG_URL = b"https://kain-git.iepose.cn/ck89757/openpilot.git"
ORIG_BRANCH = "cp"


def _replace_nul_slot(buf: bytearray, prefix: bytes, new_text: bytes) -> None:
  idx = buf.find(prefix)
  if idx < 0:
    raise ValueError(f"Slot prefix not found: {prefix!r}")
  end = idx + len(prefix)
  while end < len(buf) and buf[end] == 0:
    end += 1
  # Keep at least 1 trailing NUL byte so C-string termination is preserved
  slot_len = end - idx - 1
  if len(new_text) > slot_len:
    raise ValueError(f"Replacement ({len(new_text)}B) exceeds slot capacity ({slot_len}B) for {prefix!r}")
  buf[idx:end] = new_text + b"\x00" * (end - idx - len(new_text))


def _replace_banner_slot(buf: bytearray, branch: str) -> None:
  old_prefix = f"Installing {ORIG_BRANCH}".encode("utf-8")
  idx = buf.find(old_prefix)
  if idx < 0:
    raise ValueError("Banner slot 'Installing cp' not found")
  end = buf.find(b"\x00", idx)
  if end < 0:
    raise ValueError("Banner slot missing NUL terminator")
  slot_len = end - idx
  banner = f"Installing {branch}".encode("utf-8")
  if len(banner) > slot_len:
    raise ValueError(f"Banner ({len(banner)}B) exceeds slot capacity ({slot_len}B)")
  buf[idx:end] = banner.ljust(slot_len, b" ")


def patch_installer_bytes(raw: bytes, repo_url: str, branch: str) -> bytes:
  """Return a patched copy of raw with repo_url and branch written in-place."""
  if not raw.startswith(b"\x7fELF"):
    raise ValueError("Template is not a valid ELF binary")
  for label, text in (("repo_url", repo_url), ("branch", branch)):
    if "\x00" in text or any(c.isspace() for c in text):
      raise ValueError(f"Invalid {label}: contains NUL or whitespace")
  buf = bytearray(raw)
  _replace_banner_slot(buf, branch)
  _replace_nul_slot(buf, ORIG_URL, repo_url.encode("utf-8"))
  for fmt in (
    "git remote set-branches --add origin {branch}",
    "git checkout {branch}",
    "git reset --hard origin/{branch}",
  ):
    _replace_nul_slot(
      buf,
      fmt.format(branch=ORIG_BRANCH).encode("utf-8"),
      fmt.format(branch=branch).encode("utf-8"),
    )
  return bytes(buf)


def main() -> None:
  parser = argparse.ArgumentParser(description="Build patched AGNOS installer binaries")
  parser.add_argument("--template", type=Path, required=True)
  parser.add_argument("--url", default="https://github.com/fds2003/openpilot-ck89757.git")
  parser.add_argument("--branch", required=True)
  parser.add_argument("--out", type=Path, required=True)
  args = parser.parse_args()

  patched = patch_installer_bytes(args.template.read_bytes(), args.url, args.branch)
  args.out.parent.mkdir(parents=True, exist_ok=True)
  args.out.write_bytes(patched)
  try:
    args.out.chmod(0o755)
  except OSError:
    pass
  print(f"Wrote {args.out} ({len(patched)} bytes) -> {args.url} [{args.branch}]")


if __name__ == "__main__":
  main()
