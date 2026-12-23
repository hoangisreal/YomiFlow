"""Password-protected secrets file for machines without a usable OS keyring.

Format (all integers big-endian):

    magic  b"YFV"      3 bytes
    version            1 byte   (= 1)
    memory_kib         u32      Argon2id memory cost
    iterations         u32
    lanes              u32
    salt               16 bytes
    nonce              12 bytes  fresh for every write
    ciphertext + tag   AES-256-GCM over JSON {name: secret}

The whole header is the GCM associated data, so editing any field (e.g. weakening the KDF
params) makes decryption fail instead of being obeyed. Protects against a stolen disk/backup
or another OS user; not against malware running as the same user (ADR-0010).
"""

import contextlib
import json
import os
import secrets
import struct
import tempfile
import threading
import time
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.argon2 import Argon2id

from yomiflow.infra.secrets.store import SecretStoreError
from yomiflow.infra.system import filelock
from yomiflow.shared.errors import coded

MAGIC = b"YFV"
VERSION = 1
_HEADER = struct.Struct(">3sBIII16s12s")
KEY_LEN = 32
REPLACE_ATTEMPTS = 5
REPLACE_BACKOFF_S = 0.05
LOCK_TIMEOUT_S = 30.0  # another session's write holds the lock for milliseconds


class VaultError(SecretStoreError):
    """The vault file is missing, corrupt, tampered with or unsupported.

    A SecretStoreError so callers of any backend catch one type (review 2026-12-09).
    """


class WrongPasswordError(VaultError):
    """Decryption failed: wrong master password (or a tampered file; GCM cannot tell)."""


@dataclass(frozen=True)
class KdfParams:
    memory_kib: int
    iterations: int
    lanes: int

    def check(self) -> None:
        # Upper bounds stop a planted file from pinning CPU/RAM; lower bounds per RFC 9106.
        if not (
            8 * self.lanes <= self.memory_kib <= 1024 * 1024
            and 1 <= self.iterations <= 10
            and 1 <= self.lanes <= 16
        ):
            raise VaultError(f"tham số KDF không được hỗ trợ: {self}")


# OWASP Argon2id guidance (ADR-0010).
DEFAULT_PARAMS = KdfParams(memory_kib=64 * 1024, iterations=3, lanes=4)


def _derive(password: str, salt: bytes, params: KdfParams) -> bytes:
    params.check()
    kdf = Argon2id(
        salt=salt,
        length=KEY_LEN,
        iterations=params.iterations,
        lanes=params.lanes,
        memory_cost=params.memory_kib,
    )
    return kdf.derive(password.encode("utf-8"))


def _replace(tmp: str, path: Path) -> None:
    # Windows refuses to replace a file another handle has open without delete sharing
    # (Defender, the search indexer); those holds last milliseconds, so retry briefly.
    for attempt in range(REPLACE_ATTEMPTS):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == REPLACE_ATTEMPTS - 1:
                raise
            time.sleep(REPLACE_BACKOFF_S * (attempt + 1))


def _exists(path: Path) -> VaultError:
    return coded(
        VaultError(f"{path} đã có; hãy mở khóa hoặc xóa nó trước"), "vault_exists", path=str(path)
    )


def _atomic_write(path: Path, data: bytes, *, exclusive: bool = False) -> None:
    """Write via a temp file in the same dir; ``exclusive`` never replaces an existing file."""
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".vault-", suffix=".tmp")
    try:
        # mkstemp already creates the file 0600 on POSIX; Windows ACLs follow the user dir.
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        if exclusive:
            # link() fails if the target exists, closing the exists()-then-write race.
            try:
                os.link(tmp, path)
            except FileExistsError:
                raise _exists(path) from None
            os.unlink(tmp)
        else:
            _replace(tmp, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp)
        raise
    if os.name == "posix":
        # Make the rename itself durable across a power loss.
        dir_fd = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(dir_fd)
        finally:
            os.close(dir_fd)


def _read(path: Path) -> tuple[bytes, tuple[bytes, KdfParams]]:
    """The raw file and its (salt, KDF params), after checking it is a vault we can read."""
    try:
        raw = path.read_bytes()
    except OSError as err:
        raise coded(
            VaultError(f"không đọc được {path}: {err}"),
            "vault_unreadable",
            path=str(path),
            reason=str(err),
        ) from None
    if len(raw) < _HEADER.size or raw[:3] != MAGIC:
        raise coded(
            VaultError(f"{path} không phải kho mật khẩu của YomiFlow"),
            "vault_not_vault",
            path=str(path),
        )
    _magic, version, mem, its, lanes, salt, _nonce = _HEADER.unpack_from(raw)
    if version != VERSION:
        raise coded(
            VaultError(f"kho mật khẩu phiên bản {version} chưa được hỗ trợ; hãy cập nhật YomiFlow"),
            "vault_version",
            version=version,
        )
    return raw, (salt, KdfParams(mem, its, lanes))


def _decrypt(raw: bytes, key: bytes) -> dict[str, str]:
    header = raw[: _HEADER.size]
    try:
        plain = AESGCM(key).decrypt(header[-12:], raw[_HEADER.size :], header)
    except InvalidTag:
        raise coded(
            WrongPasswordError("sai mật khẩu chủ hoặc tệp kho mật khẩu bị hỏng"),
            "wrong_master_password",
        ) from None
    data = json.loads(plain.decode("utf-8"))
    if not isinstance(data, dict) or not all(
        isinstance(k, str) and isinstance(v, str) for k, v in data.items()
    ):
        raise coded(VaultError("nội dung kho mật khẩu bị hỏng"), "vault_malformed")
    return data


def _stamp(path: Path) -> tuple[int, int, int] | None:
    """Changes whenever the file is replaced (every write is a rename of a new file)."""
    try:
        st = path.stat()
    except FileNotFoundError:
        return None
    return (st.st_mtime_ns, st.st_size, st.st_ino)


class Vault:
    """An unlocked vault: the derived key and the secrets live in memory for this session."""

    backend = "vault"  # label for the SecretStore protocol (secrets/store.py)

    def __init__(
        self, path: Path, key: bytes, salt: bytes, params: KdfParams, data: dict[str, str]
    ) -> None:
        self.path = path
        self.params = params
        self._key = key
        self._salt = salt
        self._data = data
        self._seen: tuple[int, int, int] | None = None  # file stamp `_data` was read from
        # set/delete are read-modify-write of the whole file; GUI threads may call both.
        self._lock = threading.Lock()

    @classmethod
    def create(cls, path: Path, password: str, params: KdfParams = DEFAULT_PARAMS) -> Vault:
        if path.exists():
            raise _exists(path)
        salt = secrets.token_bytes(16)
        vault = cls(path, _derive(password, salt, params), salt, params, {})
        _atomic_write(path, vault._encrypt(vault._data), exclusive=True)
        vault._seen = _stamp(path)
        return vault

    @classmethod
    def unlock(cls, path: Path, password: str) -> Vault:
        raw, (salt, params) = _read(path)
        key = _derive(password, salt, params)
        vault = cls(path, key, salt, params, _decrypt(raw, key))
        vault._seen = _stamp(path)
        return vault

    # The app and `yomiflow secrets` may hold the same vault open: reads pick up the other
    # session's writes, and every write re-reads the file under a cross-process lock and
    # changes only its own key, so neither drops what the other just saved.
    def get(self, name: str) -> str | None:
        with self._lock:
            self._refresh()
            return self._data.get(name)

    def names(self) -> list[str]:
        with self._lock:
            self._refresh()
            return sorted(self._data)

    def set(self, name: str, value: str) -> None:
        if not name or not value:
            raise ValueError("tên và giá trị bí mật không được để trống")
        with self._lock, self._file_lock():
            self._refresh(force=True)
            self._commit({**self._data, name: value})

    def delete(self, name: str) -> None:
        with self._lock, self._file_lock():
            self._refresh(force=True)
            if name in self._data:
                self._commit({k: v for k, v in self._data.items() if k != name})

    @contextlib.contextmanager
    def _file_lock(self) -> Iterator[None]:
        try:
            with filelock.held(f"{self.path}.lock", timeout=LOCK_TIMEOUT_S):
                yield
        except TimeoutError as err:
            raise VaultError(str(err)) from None

    def _refresh(self, *, force: bool = False) -> None:
        """Reload the file if another session replaced it since we last read or wrote it."""
        stamp = _stamp(self.path)
        if not force and stamp == self._seen:
            return
        try:
            raw, header = _read(self.path)
        except VaultError:
            if force:
                raise
            # Windows can refuse a read while another session renames its write into place:
            # a read serves what this session already has; the next call tries again.
            return
        if header != (self._salt, self.params):
            # Re-created with another password: our key cannot read it, and writing our copy
            # back would destroy it.
            raise coded(
                VaultError(f"{self.path} vừa được tạo lại ở nơi khác; hãy mở khóa lại"),
                "vault_recreated",
                path=str(self.path),
            )
        try:
            self._data = _decrypt(raw, self._key)
        except WrongPasswordError:
            # Same salt, so the password was right: the file itself is damaged (a half-done
            # copy or sync). Asking for the password again would not help.
            raise coded(
                VaultError(f"{self.path} đã bị thay đổi và không còn đọc được"),
                "vault_changed",
                path=str(self.path),
            ) from None
        self._seen = stamp

    def _commit(self, data: dict[str, str]) -> None:
        # Memory changes only after the disk write succeeds, so the two never disagree.
        try:
            _atomic_write(self.path, self._encrypt(data))
        except OSError as err:
            raise coded(
                VaultError(f"không ghi được {self.path}: {err}"),
                "vault_unwritable",
                path=str(self.path),
                reason=str(err),
            ) from None
        self._data = data
        self._seen = _stamp(self.path)

    def _encrypt(self, data: dict[str, str]) -> bytes:
        p = self.params
        # A fresh random 96-bit nonce per write: a vault sees few writes, far below the
        # 2^32 limit for random GCM nonces under one key.
        header = _HEADER.pack(
            MAGIC, VERSION, p.memory_kib, p.iterations, p.lanes, self._salt, os.urandom(12)
        )
        nonce = header[-12:]
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        return header + AESGCM(self._key).encrypt(nonce, body, header)
