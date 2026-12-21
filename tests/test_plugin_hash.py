"""Plugin hashes stay compatible with trust recorded before streamed reads."""

import hashlib
from pathlib import Path

from code_puppy.plugins.trust import compute_plugin_hash


def test_hash_matches_existing_trust_format(tmp_path: Path) -> None:
    data = bytes(range(256)) * 1024 + b"tail"
    (tmp_path / "nested").mkdir()
    (tmp_path / "nested" / "asset.bin").write_bytes(data)
    (tmp_path / "empty").touch()
    expected = hashlib.sha256(b"empty\0\0nested/asset.bin\0" + data + b"\0")
    assert compute_plugin_hash(tmp_path) == expected.hexdigest()
