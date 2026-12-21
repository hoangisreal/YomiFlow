"""Release checksums and the updater manifest built by the desktop workflow."""

import base64
import hashlib
import importlib.util
import json
from pathlib import Path
from types import ModuleType

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from support.paths import REPO_ROOT

pytestmark = pytest.mark.contract
ROOT = REPO_ROOT
KEY = Ed25519PrivateKey.generate()
KEY_ID = bytes(range(1, 9))


def _module() -> ModuleType:
    spec = importlib.util.spec_from_file_location(
        "release_manifest", ROOT / "desktop/scripts/release_manifest.py"
    )
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _pubkey(key: Ed25519PrivateKey = KEY, key_id: bytes = KEY_ID) -> str:
    """UPDATER_PUBKEY as `tauri signer generate` prints it: base64 of a minisign public key."""
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return _b64(f"untrusted comment: minisign public key\n{_b64(b'Ed' + key_id + raw)}\n".encode())


def _sig(
    data: bytes,
    version: str | None = "0.2.0",
    key: Ed25519PrivateKey = KEY,
    key_id: bytes = KEY_ID,
) -> str:
    """A Tauri .sig file: base64 of the minisign text (prehashed "ED" signature of the file,
    version in the trusted comment, global signature over both)."""
    trusted = "timestamp:1\tfile:x" + (f"\tversion:{version}" if version else "")
    sig = key.sign(hashlib.blake2b(data, digest_size=64).digest())
    glob = key.sign(sig + trusted.encode())
    text = (
        "untrusted comment: signature from tauri secret key\n"
        f"{_b64(b'ED' + key_id + sig)}\ntrusted comment: {trusted}\n{_b64(glob)}\n"
    )
    return _b64(text.encode())


def _dist(tmp_path: Path, names: list[str], version: str | None = "0.2.0") -> Path:
    """Artifacts whose content is their name; each NAME.sig signs NAME's content."""
    dist = tmp_path / "dist"
    dist.mkdir(parents=True)
    for name in names:
        content = (
            _sig(name.removesuffix(".sig").encode(), version) if name.endswith(".sig") else name
        )
        (dist / name).write_text(content)
    return dist


@pytest.fixture(autouse=True)
def _updater_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("UPDATER_PUBKEY", _pubkey())


def test_manifest_maps_signed_artifacts_to_updater_platform_keys(tmp_path: Path) -> None:
    v = "YomiFlow_v0.2.0"
    dist = _dist(
        tmp_path,
        [
            f"{v}_Windows_x64_Setup.exe",
            f"{v}_Windows_x64_Setup.exe.sig",
            f"{v}_Windows_x64_Portable.zip",  # cannot update itself: not in the manifest
            f"{v}_macOS_arm64.dmg",
            f"{v}_macOS_arm64.app.tar.gz",
            f"{v}_macOS_arm64.app.tar.gz.sig",
            f"{v}_Linux_arm64.AppImage",
            f"{v}_Linux_arm64.AppImage.sig",
            f"{v}_Linux_arm64.deb",
            f"{v}_Linux_arm64.deb.sig",
        ],
    )
    assert _module().main([str(dist), "v0.2.0", "v0.2.0", "o/r"]) == 0
    data = json.loads((dist / "latest.json").read_text())
    assert data["version"] == "0.2.0"
    platforms = data["platforms"]
    # No "-deb" entry: the app updates only the AppImage on Linux; a .deb install checks
    # linux-<arch> (the AppImage) for the version and sends the user to the releases page.
    assert set(platforms) == {
        "windows-x86_64",
        "windows-x86_64-nsis",
        "darwin-aarch64",
        "darwin-aarch64-app",
        "linux-aarch64",
        "linux-aarch64-appimage",
    }
    assert platforms["linux-aarch64"]["url"].endswith(
        f"/o/r/releases/download/v0.2.0/{v}_Linux_arm64.AppImage"
    )
    exe_sig = (dist / f"{v}_Windows_x64_Setup.exe.sig").read_text()
    assert platforms["windows-x86_64"]["signature"] == exe_sig

    sums = (dist / "SHA256SUMS.txt").read_text().splitlines()
    assert len(sums) == 6 and not any(".sig" in s for s in sums)
    zip_line = next(s for s in sums if s.endswith("Portable.zip"))
    zip_name = f"{v}_Windows_x64_Portable.zip"
    assert zip_line == f"{hashlib.sha256(zip_name.encode()).hexdigest()}  {zip_name}"


def test_unsigned_builds_get_checksums_but_no_manifest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UPDATER_PUBKEY")  # no key and nothing signed: nothing to check
    dist = _dist(tmp_path, ["YomiFlow_v0.2.0_Linux_x64.AppImage"])
    assert _module().main([str(dist), "0.2.0", "v0.2.0", "o/r"]) == 0
    assert not (dist / "latest.json").exists() and (dist / "SHA256SUMS.txt").is_file()


def test_release_fails_on_a_tag_or_signature_the_app_would_refuse(tmp_path: Path) -> None:
    # requireSignedVersion: an update signed for another version (or none) fails for every
    # user, so it must stop the release instead.
    files = ["YomiFlow_v0.2.0_Linux_x64.AppImage", "YomiFlow_v0.2.0_Linux_x64.AppImage.sig"]
    mod = _module()
    assert mod.main([str(_dist(tmp_path / "a", files)), "0.2.0", "v0.3.0", "o/r"]) == 1
    old = _dist(tmp_path / "b", files, version=None)
    assert mod.main([str(old), "0.2.0", "v0.2.0", "o/r"]) == 1
    other = _dist(tmp_path / "c", files, version="0.1.9")
    assert mod.main([str(other), "0.2.0", "v0.2.0", "o/r"]) == 1
    assert not (other / "latest.json").exists()


FILES = ["YomiFlow_v0.2.0_Linux_x64.AppImage", "YomiFlow_v0.2.0_Linux_x64.AppImage.sig"]


def test_signatures_are_checked_against_the_updater_key(tmp_path: Path) -> None:
    mod = _module()
    good = _dist(tmp_path / "good", FILES)
    assert mod.main([str(good), "0.2.0", "v0.2.0", "o/r"]) == 0

    # Signed with a key the app does not carry: every user's update would fail verification.
    stranger = _dist(tmp_path / "stranger", FILES[:1])
    other = Ed25519PrivateKey.generate()
    (stranger / FILES[1]).write_text(_sig(FILES[0].encode(), key=other, key_id=b"\x09" * 8))
    assert mod.main([str(stranger), "0.2.0", "v0.2.0", "o/r"]) == 1
    # Same key id, another key: the id matches but the signature does not.
    (stranger / FILES[1]).write_text(_sig(FILES[0].encode(), key=other))
    assert mod.main([str(stranger), "0.2.0", "v0.2.0", "o/r"]) == 1

    # The artifact changed after signing (a rebuilt or swapped file).
    swapped = _dist(tmp_path / "swapped", FILES)
    (swapped / FILES[0]).write_text("something else")
    assert mod.main([str(swapped), "0.2.0", "v0.2.0", "o/r"]) == 1
    assert not (swapped / "latest.json").exists()


def test_a_deb_signature_is_checked_too(tmp_path: Path) -> None:
    deb = ["YomiFlow_v0.2.0_Linux_x64.deb", "YomiFlow_v0.2.0_Linux_x64.deb.sig"]
    dist = _dist(tmp_path, [*FILES, *deb])
    (dist / deb[0]).write_text("tampered")
    assert _module().main([str(dist), "0.2.0", "v0.2.0", "o/r"]) == 1


def test_signed_artifacts_without_a_key_to_check_them_stop_the_release(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("UPDATER_PUBKEY")
    dist = _dist(tmp_path, FILES)
    assert _module().main([str(dist), "0.2.0", "v0.2.0", "o/r"]) == 1
    assert not (dist / "latest.json").exists()
