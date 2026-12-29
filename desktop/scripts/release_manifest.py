"""Release files: checksums and the updater manifest (``latest.json``) for a tagged build.

Run by ``.github/workflows/desktop.yml`` on the collected, already renamed files
(``YomiFlow_v<ver>_<OS>_<arch>.<ext>``, ADR-0013):

    python desktop/scripts/release_manifest.py DIST_DIR VERSION TAG REPO

VERSION is the app's (tauri.conf.json); the tag must match it, and every ``.sig`` must carry it
in its signed comment, or the release fails here instead of every user's update failing later.

Writes ``SHA256SUMS.txt`` always, and ``latest.json`` only when the build signed updater
artifacts (``*.sig`` next to them). The app checks ``latest.json`` over HTTPS and verifies the
minisign signature of what it downloads; the signature text is embedded here, as
tauri-plugin-updater expects. Every ``.sig`` is first checked against ``UPDATER_PUBKEY`` (the
key the app carries, from the environment): a signature the app would reject stops the release.
Needs the ``cryptography`` package for that check (``uv run --with cryptography``).

On Linux only the AppImage updates itself: there is no ``-deb`` entry, so a .deb install finds the
new version through the plain ``linux-<arch>`` entry and the app links to the releases page.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import re
import sys
from datetime import UTC, datetime
from pathlib import Path

_NAME = re.compile(r"^YomiFlow_v[^_]+_(Windows|macOS|Linux)_(x64|arm64)(.*)$")
_OS = {"Windows": "windows", "macOS": "darwin", "Linux": "linux"}
_ARCH = {"x64": "x86_64", "arm64": "aarch64"}
# Updatable artifact suffix → installer kind in the platform key ("" = the plain target key,
# used by an app that cannot tell how it was installed).
_KINDS = {
    "_Setup.exe": ("nsis", True),
    ".app.tar.gz": ("app", True),
    ".AppImage": ("appimage", True),
}


def checksums(dist: Path) -> str:
    lines = []
    for path in sorted(p for p in dist.iterdir() if p.is_file()):
        if path.name in {"SHA256SUMS.txt", "latest.json"} or path.suffix == ".sig":
            continue
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        lines.append(f"{digest}  {path.name}")
    return "\n".join(lines) + "\n"


class ManifestError(ValueError):
    """A signed artifact the app would refuse: publishing it would break every update."""


def signed_version(signature: str) -> str | None:
    """The ``version:`` field of a Tauri ``.sig`` file's trusted comment (base64 minisign)."""
    try:
        text = base64.b64decode(signature, validate=True).decode("utf-8")
    except binascii.Error, UnicodeDecodeError:
        return None
    for line in text.splitlines():
        if line.startswith("trusted comment:"):
            for field in line.removeprefix("trusted comment:").strip().split("\t"):
                key, _, value = field.partition(":")
                if key == "version":
                    return value
    return None


def _b64(text: str) -> bytes:
    return base64.b64decode(text.strip(), validate=True)


def verify_signature(data: bytes, signature: str, pubkey: str) -> None:
    """Check a Tauri ``.sig`` as the app will before installing: signed by the key in
    ``pubkey`` (same key id), an Ed25519 signature of the file (of its BLAKE2b-512 hash when
    the algorithm is "ED") and the global signature over the trusted comment. Raises
    ManifestError on any mismatch."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    try:
        key_text = _b64(pubkey).decode("utf-8").splitlines()
        key = _b64(next(ln for ln in key_text if ln and not ln.startswith("untrusted comment:")))
        lines = _b64(signature).decode("utf-8").splitlines()
        sig, trusted, glob = _b64(lines[1]), lines[2], _b64(lines[3])
    except (binascii.Error, UnicodeDecodeError, IndexError, StopIteration) as err:
        raise ManifestError(f"unreadable signature or UPDATER_PUBKEY ({err})") from None
    if len(key) != 42 or key[:2] != b"Ed":
        raise ManifestError("UPDATER_PUBKEY is not a minisign Ed25519 public key")
    if len(sig) != 74 or not trusted.startswith("trusted comment: "):
        raise ManifestError("not a minisign signature")
    if sig[2:10] != key[2:10]:
        raise ManifestError(
            f"signed with key {sig[2:10][::-1].hex().upper()}, "
            f"UPDATER_PUBKEY is {key[2:10][::-1].hex().upper()}"
        )
    if sig[:2] == b"ED":
        message = hashlib.blake2b(data, digest_size=64).digest()
    elif sig[:2] == b"Ed":
        message = data
    else:
        raise ManifestError(f"unknown signature algorithm {sig[:2]!r}")
    public = Ed25519PublicKey.from_public_bytes(key[10:])
    try:
        public.verify(sig[10:], message)
        public.verify(glob, sig[10:] + trusted.removeprefix("trusted comment: ").encode())
    except InvalidSignature:
        raise ManifestError("signature does not match the file and UPDATER_PUBKEY") from None


def verify_all(dist: Path, pubkey: str) -> int:
    """Check every ``NAME.sig`` that has its NAME in ``dist``; returns how many."""
    checked = 0
    for sig in sorted(dist.glob("*.sig")):
        artifact = sig.with_suffix("")
        if not artifact.is_file():
            continue
        if not pubkey:
            raise ManifestError(f"{sig.name}: signed, but UPDATER_PUBKEY is not set to check it")
        try:
            verify_signature(artifact.read_bytes(), sig.read_text(encoding="utf-8"), pubkey)
        except ManifestError as err:
            raise ManifestError(f"{sig.name}: {err}") from None
        checked += 1
    return checked


def manifest(dist: Path, version: str, tag: str, repo: str, notes: str = "") -> dict[str, object]:
    """``version`` is the app's own (tauri.conf.json), not the tag: the app compares it with
    the version signed into each artifact (requireSignedVersion), so they must agree."""
    version = version.removeprefix("v")
    platforms: dict[str, dict[str, str]] = {}
    for sig in sorted(dist.glob("*.sig")):
        artifact = sig.with_suffix("")
        m = _NAME.match(artifact.name)
        if m is None or not artifact.is_file():
            continue
        os_name, arch, rest = m.groups()
        kind = next(((k, plain) for suffix, (k, plain) in _KINDS.items() if rest == suffix), None)
        if kind is None:
            continue
        signature = sig.read_text(encoding="utf-8").strip()
        signed = signed_version(signature)
        if signed is None or signed.removeprefix("v") != version:
            raise ManifestError(
                f"{sig.name}: signed for version {signed!r}, release is {version!r}; "
                "the app would refuse this update"
            )
        target = f"{_OS[os_name]}-{_ARCH[arch]}"
        entry = {
            "signature": signature,
            "url": f"https://github.com/{repo}/releases/download/{tag}/{artifact.name}",
        }
        platforms[f"{target}-{kind[0]}"] = entry
        if kind[1]:
            platforms.setdefault(target, entry)
    return {
        "version": version,
        "notes": notes,
        "pub_date": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "platforms": platforms,
    }


def main(argv: list[str]) -> int:
    if len(argv) != 4:
        print(__doc__, file=sys.stderr)
        return 2
    dist, version, tag, repo = Path(argv[0]), *argv[1:]
    if tag.removeprefix("v") != version.removeprefix("v"):
        print(f"tag {tag} does not match the app version {version}", file=sys.stderr)
        return 1
    (dist / "SHA256SUMS.txt").write_text(checksums(dist), encoding="utf-8")
    try:
        checked = verify_all(dist, os.environ.get("UPDATER_PUBKEY", "").strip())
        data = manifest(dist, version, tag, repo, notes=f"YomiFlow {tag}")
    except ManifestError as err:
        print(f"error: {err}", file=sys.stderr)
        return 1
    if checked:
        print(f"{checked} signature(s) match UPDATER_PUBKEY")
    platforms = data["platforms"]
    if isinstance(platforms, dict) and platforms:
        text = json.dumps(data, ensure_ascii=False, indent=1)
        (dist / "latest.json").write_text(text + "\n", encoding="utf-8")
        print(f"latest.json: {', '.join(sorted(platforms))}")
    else:
        print("no updater signatures: latest.json not written")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
