"""OS keyring access (Keychain / Credential Manager / Secret Service) and a capability probe.

The probe writes, reads back and deletes a throwaway secret at the sizes we really store:
API keys are short, but OAuth tokens (SIWC) can exceed the 2560-byte Windows credential cap,
so callers must know the largest size that round-trips before choosing where to put a token.
:class:`KeyringStore` uses that size to move longer secrets into encrypted blob files.
"""

import base64
import contextlib
import logging
import os
import re
import secrets
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import keyring
import keyring.backend
import keyring.errors
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from keyring.backends.chainer import ChainerBackend

from yomiflow.infra.secrets.store import SecretStoreError
from yomiflow.infra.secrets.vault import VaultError, _atomic_write
from yomiflow.shared.errors import coded

logger = logging.getLogger(__name__)

SERVICE = "YomiFlow"
PROBE_NAME = "__yomiflow_probe__"
PROBE_SIZES = (64, 1024, 2048, 4096)
# Backends that "work" but are not a real OS secret store; never use them silently.
_UNSAFE_MODULES = ("keyring.backends.fail", "keyring.backends.null", "keyrings.alt")
NO_SECURE_KEYRING = "máy không có kho khóa an toàn của hệ điều hành"


@dataclass(frozen=True)
class ProbeResult:
    backend: str
    ok: bool
    max_size: int  # largest probed secret length (chars) that round-tripped; 0 if none
    error: str


def _name(kr: keyring.backend.KeyringBackend) -> str:
    cls = type(kr)
    return f"{cls.__module__}.{cls.__qualname__}"


def resolve(kr: keyring.backend.KeyringBackend) -> keyring.backend.KeyringBackend:
    """The store a write really lands in: ChainerBackend writes to its first backend."""
    if isinstance(kr, ChainerBackend):
        inner = list(kr.backends)
        if inner:
            return inner[0]  # type: ignore[no-any-return]
    return kr


def probe(kr: keyring.backend.KeyringBackend | None = None) -> ProbeResult:
    kr = resolve(kr or keyring.get_keyring())
    name = _name(kr)
    if insecure(name):
        return ProbeResult(name, False, 0, NO_SECURE_KEYRING)
    max_size, error = 0, ""
    for size in PROBE_SIZES:
        value = secrets.token_hex(size // 2)
        try:
            kr.set_password(SERVICE, PROBE_NAME, value)
            back = kr.get_password(SERVICE, PROBE_NAME)
        # Not just KeyringError: backends leak D-Bus/OS errors untyped.
        except Exception as err:
            error = f"{size} ký tự: {type(err).__name__}: {err}"
            break
        finally:
            try:
                kr.delete_password(SERVICE, PROBE_NAME)
            except Exception:
                logger.debug("probe cleanup failed at size %s", size, exc_info=True)
        if back != value:
            error = f"{size} ký tự: đọc lại ra giá trị khác"
            break
        max_size = size
    return ProbeResult(name, max_size > 0, max_size, error)


def insecure(backend: str) -> bool:
    """A backend that keeps secrets in plain text or nowhere (fail, null, keyrings.alt)."""
    return backend.startswith(_UNSAFE_MODULES)


def unusable[E: BaseException](err: E, result: ProbeResult) -> E:
    """Tag a failed probe's error with a code the app says in its own language (ADR-0011)."""
    if insecure(result.backend):
        return coded(err, "keyring_insecure", backend=result.backend)
    return coded(err, "keyring_unusable", reason=result.error or result.backend)


def _damaged(message: str, name: str) -> SecretStoreError:
    return coded(SecretStoreError(message), "secret_damaged", name=name)


BLOB_PREFIX = "yfblob1:"
_BLOB_MAGIC = b"YFB\x01"
_MARKER = re.compile(r"yfblob1:([0-9a-f]{32}):([A-Za-z0-9_-]{43}=)")


class KeyringStore:
    """Secrets in the OS keyring; ones longer than the probed limit go to an encrypted file.

    A long secret (an OAuth token on Windows, where a credential holds 1024 chars) is
    encrypted with a fresh random 32-byte key into ``blob_dir/<id>.blob``; the keyring keeps
    only ``yfblob1:<id>:<key>``. The secret's name is the GCM associated data, so pointing one
    entry at another's blob fails to decrypt. Each write uses a new id and key: the new blob
    exists before the keyring entry switches to it, and the old blob goes only after that.
    """

    backend = "keyring"

    def __init__(self, kr: keyring.backend.KeyringBackend, max_size: int, blob_dir: Path) -> None:
        self._kr = resolve(kr)
        self.max_size = max_size
        self.blob_dir = blob_dir
        self._lock = threading.Lock()

    @classmethod
    def open(cls, blob_dir: Path, kr: keyring.backend.KeyringBackend | None = None) -> KeyringStore:
        """Probe the keyring; raise rather than fall back if it is not a usable OS store."""
        kr = resolve(kr or keyring.get_keyring())
        result = probe(kr)
        if not result.ok:
            raise unusable(
                SecretStoreError(
                    f"kho khóa hệ điều hành không dùng được ({result.backend}): {result.error}"
                ),
                result,
            )
        return cls(kr, result.max_size, blob_dir)

    # -------------------------------------------------------------- keyring calls
    def _kr_call[T](self, what: str, fn: Callable[[], T]) -> T:
        try:
            return fn()
        # Backends raise D-Bus/OS errors untyped; only the type is shown, never the text,
        # which a backend could build from the value it was handed.
        except Exception as err:
            kind = type(err).__name__
            verb = {"read": "đọc", "write": "ghi", "delete": "xóa"}[what]
            raise coded(
                SecretStoreError(f"không {verb} được kho khóa hệ điều hành ({kind})"),
                f"keyring_{what}_failed",
                reason=kind,
            ) from None

    def _entry(self, name: str) -> str | None:
        return self._kr_call("read", lambda: self._kr.get_password(SERVICE, name))

    def _blob_path(self, blob_id: str) -> Path:
        return self.blob_dir / f"{blob_id}.blob"

    def _drop_blob(self, entry: str | None) -> None:
        match = _MARKER.fullmatch(entry or "")
        if match:
            # The write already succeeded; a leftover blob is harmless since its key is gone.
            # On Windows Defender/the indexer may hold the file for a moment.
            try:
                self._blob_path(match[1]).unlink()
            except FileNotFoundError:
                pass
            except OSError:
                logger.debug("could not remove old blob %s", match[1], exc_info=True)

    # -------------------------------------------------------------- SecretStore
    def get(self, name: str) -> str | None:
        entry = self._entry(name)
        try:
            return self._decode(name, entry)
        except FileNotFoundError:
            # A concurrent set() (another thread or process) switched the entry to a new
            # blob and removed the one we were pointed at: follow the new entry once.
            fresh = self._entry(name)
            if fresh != entry:
                with contextlib.suppress(FileNotFoundError):
                    return self._decode(name, fresh)
            raise _damaged(f"tệp mã hóa của {name} bị mất", name) from None

    def _decode(self, name: str, entry: str | None) -> str | None:
        """The secret an entry stands for; FileNotFoundError if its blob file is gone."""
        if entry is None or not entry.startswith(BLOB_PREFIX):
            return entry
        match = _MARKER.fullmatch(entry)
        if not match:
            raise _damaged(f"mục {name} trong kho khóa bị hỏng", name)
        try:
            raw = self._blob_path(match[1]).read_bytes()
        except FileNotFoundError:
            raise
        except OSError as err:
            raise coded(
                SecretStoreError(f"không đọc được tệp mã hóa của {name}: {err.strerror}"),
                "secret_blob_unreadable",
                name=name,
                reason=str(err.strerror),
            ) from None
        head = len(_BLOB_MAGIC)
        # magic + 12-byte nonce + 16-byte tag at least; shorter input makes AESGCM raise
        # ValueError rather than InvalidTag.
        if len(raw) < head + 12 + 16 or raw[:head] != _BLOB_MAGIC:
            raise _damaged(f"tệp mã hóa của {name} bị hỏng", name)
        try:
            plain = AESGCM(base64.urlsafe_b64decode(match[2])).decrypt(
                raw[head : head + 12], raw[head + 12 :], _BLOB_MAGIC + name.encode()
            )
        except InvalidTag:
            raise _damaged(
                f"tệp mã hóa của {name} bị hỏng hoặc không phải của mục này", name
            ) from None
        return plain.decode("utf-8")

    def set(self, name: str, value: str) -> None:
        if not name or not value:
            raise ValueError("tên và giá trị bí mật không được để trống")
        with self._lock:
            old = self._entry(name)
            # A value that itself starts with the marker prefix is stored as a blob, so a
            # plain entry never reads as a marker.
            if len(value) <= self.max_size and not value.startswith(BLOB_PREFIX):
                self._kr_call("write", lambda: self._kr.set_password(SERVICE, name, value))
            else:
                self._set_blob(name, value)
            self._drop_blob(old)

    def _set_blob(self, name: str, value: str) -> None:
        blob_id, key, nonce = secrets.token_hex(16), AESGCM.generate_key(256), os.urandom(12)
        body = AESGCM(key).encrypt(nonce, value.encode("utf-8"), _BLOB_MAGIC + name.encode())
        path = self._blob_path(blob_id)
        try:
            self.blob_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
            _atomic_write(path, _BLOB_MAGIC + nonce + body, exclusive=True)
        except (OSError, VaultError) as err:
            raise coded(
                SecretStoreError(f"không ghi được tệp mã hóa của {name}: {err}"),
                "secret_blob_unwritable",
                name=name,
                reason=str(err),
            ) from None
        marker = f"{BLOB_PREFIX}{blob_id}:{base64.urlsafe_b64encode(key).decode()}"
        try:
            self._kr_call("write", lambda: self._kr.set_password(SERVICE, name, marker))
        except SecretStoreError:
            with contextlib.suppress(OSError):
                path.unlink()
            raise

    def delete(self, name: str) -> None:
        with self._lock:
            old = self._entry(name)
            if old is None:
                return
            self._kr_call("delete", lambda: self._kr.delete_password(SERVICE, name))
            self._drop_blob(old)


if __name__ == "__main__":
    # Keyring probe on CI: `python -m yomiflow.infra.secrets.keyring_store`
    # prints the probe as JSON.
    import dataclasses
    import json

    result = probe()
    print(json.dumps(dataclasses.asdict(result)))
    raise SystemExit(0 if result.ok else 1)
