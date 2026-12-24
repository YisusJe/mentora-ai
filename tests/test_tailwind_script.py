import hashlib
import re
from pathlib import Path

import pytest

from scripts.tailwind import ASSETS, SHA256, asset_name, build_command, verify


def test_asset_name_per_platform():
    assert asset_name("Windows", "AMD64") == "tailwindcss-windows-x64.exe"
    assert asset_name("Darwin", "arm64") == "tailwindcss-macos-arm64"
    with pytest.raises(SystemExit, match="SunOS"):
        asset_name("SunOS", "sparc")


def test_every_asset_has_a_pinned_hash():
    assert set(SHA256) == set(ASSETS.values()) and all(re.fullmatch(r"[0-9a-f]{64}", h) for h in SHA256.values())


def test_verify_rejects_a_wrong_hash_and_deletes_the_file(tmp_path):
    f = tmp_path / "bin"; f.write_bytes(b"x")
    with pytest.raises(SystemExit):
        verify(f, "0" * 64)
    assert not f.exists()


def test_verify_keeps_a_file_with_the_right_hash(tmp_path):
    f = tmp_path / "bin"; f.write_bytes(b"x")
    verify(f, hashlib.sha256(b"x").hexdigest())
    assert f.read_bytes() == b"x"


def test_build_command():
    assert build_command(Path("t"), Path("out.css")) == ["t", "-i", "web/styles/app.css", "-o", "out.css", "--minify"]
