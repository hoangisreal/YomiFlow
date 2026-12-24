"""Connection registry for the UI (ADR-0008).

A connection is derived from a provider profile (id = profile name; no extra config), plus the
ChatGPT plan (SIWC), which has no provider yet. Status is computed on this machine only — key
source, binary on PATH, saved token — and never calls the network ("Kiểm tra" is a user click).
"""

from __future__ import annotations

import shutil
import socket
from concurrent.futures import ThreadPoolExecutor
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict

from yomiflow.infra.llm import keys
from yomiflow.infra.llm.catalog import Safety, entry_for
from yomiflow.infra.llm.profiles import PRESETS, ProviderProfile, is_loopback
from yomiflow.infra.secrets.store import SecretStoreError

ConnKind = Literal["api_key", "chatgpt_plan", "acp_agent", "local"]
Status = Literal[
    "ready",
    "missing_key",
    "store_unavailable",
    "not_installed",
    "signed_out",
    "unverified",
    "not_running",
]
# A local server answers a TCP connect at once. A closed port is refused at once on Linux and
# macOS; Windows retries until this runs out.
LOCAL_PROBE_SECONDS = 0.3
BADGE: dict[Safety, str] = {"official": "✅", "conditional": "⚠️", "blocked": "⛔"}
CHATGPT_ID = "chatgpt"

_CUSTOM_NOTE = "Nhà cung cấp bạn tự thêm: điều khoản và chính sách dữ liệu do bên đó quy định."
_ACP_NOTE = "Agent bên thứ ba: điều khoản do hãng đó quy định, YomiFlow không hứa hợp lệ."


class Connection(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    kind: ConnKind
    preset: str | None  # the built-in preset it comes from; None for a config-only provider
    label: str
    safety: Safety
    status: Status
    note: str = ""

    @property
    def badge(self) -> str:
        return BADGE[self.safety]


def _key_status(profile: ProviderProfile) -> Status:
    source = keys.key_source(profile.api_key_env, profile.api_key_cmd)
    if source == "missing":
        return "missing_key"
    if source.endswith("unavailable"):
        return "store_unavailable"
    return "ready"


def listening(host: str, port: int) -> bool:
    """Is something accepting connections on this machine's port (Ollama, LM Studio)?

    A connect to loopback, not a request: no network leaves the machine (ADR-0008).
    """
    try:
        found = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except OSError:
        return False
    # "localhost" is ::1 and 127.0.0.1, and Windows waits out the timeout on a closed port.
    addresses = [str(sockaddr[0]) for *_, sockaddr in found]
    with ThreadPoolExecutor(len(addresses)) as pool:
        return any(pool.map(_accepts, addresses, [port] * len(addresses)))


def _accepts(address: str, port: int) -> bool:
    try:
        with socket.create_connection((address, port), timeout=LOCAL_PROBE_SECONDS):
            return True
    except OSError:
        return False


def _local_status(base_url: str) -> Status:
    parts = urlsplit(base_url)
    port = parts.port or (443 if parts.scheme == "https" else 80)
    return "ready" if listening(parts.hostname or "localhost", port) else "not_running"


def app_name(label: str) -> str:
    """The program in a connection label ("Ollama (máy này)" gives "Ollama")."""
    return label.split(" (", 1)[0].strip() or label


def is_local(profile: ProviderProfile) -> bool:
    """A keyless OpenAI-compatible server on this machine (Ollama, LM Studio)."""
    return profile.is_local


def local_server_down(profile: ProviderProfile) -> bool:
    """A local profile whose port nothing listens on; a loopback connect, no network."""
    return is_local(profile) and _local_status(profile.base_url or "") == "not_running"


def connection_for(profile: ProviderProfile) -> Connection | None:
    """The connection a profile stands for; None for the ``echo`` test double."""
    preset = profile.name if profile.name in PRESETS else None
    entry = entry_for(profile.name) if preset else None
    label = entry.label if entry else profile.name
    if profile.kind == "echo":
        return None
    if profile.kind == "siwc":
        return chatgpt_connection()
    if profile.kind in {"acp", "cli"}:
        found = shutil.which(profile.binary or profile.cli or "") is not None
        return Connection(
            id=profile.name,
            kind="chatgpt_plan" if profile.kind == "cli" else "acp_agent",
            preset=preset,
            label=label,
            safety="conditional",
            status="ready" if found else "not_installed",
            note=entry.note if entry and entry.note else _ACP_NOTE,
        )
    # "local" means this machine; a keyless remote endpoint is still someone else's server.
    host = urlsplit(profile.base_url or "").hostname or ""
    local = not profile.requires_key and is_loopback(host)
    return Connection(
        id=profile.name,
        kind="local" if local else "api_key",
        preset=preset,
        label=label,
        safety=entry.safety if entry else ("official" if local else "conditional"),
        status=(
            _key_status(profile)
            if profile.requires_key
            # Test report 2026-12-15: Ollama/LM Studio were "ready" with nothing on their port.
            else _local_status(profile.base_url or "")
            if local
            else "ready"
        ),
        note=entry.note if entry else ("" if local else _CUSTOM_NOTE),
    )


def chatgpt_connection() -> Connection:
    """Sign in with ChatGPT: official flow, but only tested against a fake server so far."""
    from yomiflow.infra.llm.siwc import UNVERIFIED_LABEL, DamagedTokensError, load_tokens

    status: Status = "signed_out"
    store = keys.secret_store()
    if store is not None:
        try:
            # Signed in is enough to run; the note keeps saying the flow is unverified.
            status = "ready" if load_tokens(store) is not None else "signed_out"
        except DamagedTokensError:
            status = "signed_out"  # a new sign-in replaces the damaged entry
        except SecretStoreError:
            status = "store_unavailable"
    return Connection(
        id=CHATGPT_ID,
        kind="chatgpt_plan",
        preset="siwc",
        label="ChatGPT Plus/Pro (Sign in with ChatGPT)",
        safety="official",
        status=status,
        note=f"{UNVERIFIED_LABEL}: chưa thử với tài khoản Plus/Pro thật.",
    )


def list_connections(profiles: dict[str, ProviderProfile]) -> list[Connection]:
    ordered = sorted(profiles.values(), key=lambda p: p.name)
    # Local profiles wait on their ports, so they are asked together. They need no key, so no
    # thread touches the secret store.
    with ThreadPoolExecutor() as pool:
        local = {p.name: pool.submit(connection_for, p) for p in ordered if is_local(p)}
        conns = (local[p.name].result() if p.name in local else connection_for(p) for p in ordered)
        found = [c for c in conns if c]
    if not any(c.id == CHATGPT_ID for c in found):  # a config without the preset
        found.append(chatgpt_connection())
    return found
