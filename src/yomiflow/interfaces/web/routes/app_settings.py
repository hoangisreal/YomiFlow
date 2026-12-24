"""Connections, keys, budgets, models per stage, sharing, folders."""

from typing import Literal

from fastapi import APIRouter
from pydantic import BaseModel, Field

from yomiflow import __version__
from yomiflow.infra.system import opener
from yomiflow.interfaces.web.errors import call, http_error, opened
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.interfaces.web.opds import OpdsShare, SharingError, SharingView
from yomiflow.shared.errors import code_of
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


# No length constraints here: FastAPI's 422 body echoes the rejected ``input``, which would send
# the key back to the WebView. Lengths are checked in services, whose errors name no value.
class SecretBody(BaseModel):
    value: str


class PasswordBody(BaseModel):
    password: str


class SetupBody(BaseModel):
    backend: Literal["keyring", "vault", "session"] | None = None
    password: str | None = None


class LinkBody(BaseModel):
    url: str = Field(max_length=2048)


def add_routes(r: APIRouter, settings: Settings, manager: JobManager, share: OpdsShare) -> None:
    @r.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "version": __version__}

    @r.get("/connections")
    def connections() -> list[services.ConnectionView]:
        return call(lambda: services.list_connection_views(settings))

    @r.get("/readiness")
    def readiness() -> list[services.StageReadiness]:
        """Can each paid step's model run here (key, store, binary)? No network call; the
        library shows the way to Settings while one cannot."""
        return call(lambda: services.stage_readiness(settings))

    @r.get("/connections/{conn_id}/models")
    def connection_models(conn_id: str) -> services.ModelListView:
        """Models the endpoint serves (``GET /models``, free); failures come back as text."""
        return call(lambda: services.list_provider_models(settings, conn_id))

    @r.get("/chatgpt/sign-in")
    def chatgpt_sign_in_get() -> services.ChatGptSignIn:
        return services.chatgpt_sign_in_state()

    @r.post("/chatgpt/sign-in")
    def chatgpt_sign_in_start() -> services.ChatGptSignIn:
        """Open the browser sign-in (experimental, ADR-0009); poll GET until it ends."""
        return call(services.start_chatgpt_sign_in)

    @r.delete("/chatgpt/sign-in")
    def chatgpt_sign_out() -> services.ChatGptSignIn:
        return call(services.chatgpt_sign_out)

    @r.put("/providers/{name}")
    def provider_put(name: str, body: services.ProviderBody) -> services.ConnectionView:
        """Add or edit a custom OpenAI-compatible provider (saved to app-settings.json)."""
        return call(
            lambda: services.upsert_custom_provider(
                settings, name, body, guard=manager.settings_write()
            )
        )

    @r.delete("/providers/{name}")
    def provider_delete(name: str) -> list[services.ConnectionView]:
        """Remove a custom provider and its key; 409 while a step still uses it."""

        def run() -> list[services.ConnectionView]:
            services.delete_custom_provider(settings, name, guard=manager.settings_write())
            return services.list_connection_views(settings)

        return call(run)

    @r.post("/open-link", status_code=204)
    def open_link(body: LinkBody) -> None:
        """Open an https link in the user's browser (the shell has no opener of its own)."""
        opened(lambda: opener.open_link(body.url))

    @r.post("/open-downloads", status_code=204)
    def open_downloads() -> None:
        """Show the Downloads folder, where exports are saved, in the file manager."""
        opened(lambda: opener.open_folder(services.downloads_dir()))

    @r.get("/sharing/opds")
    def sharing_get() -> SharingView:
        """Whether exported books are shared over OPDS on the home network (ADR-0016)."""
        return share.status()

    @r.post("/sharing/opds")
    def sharing_start() -> SharingView:
        """Start sharing ``out/`` read-only on the LAN with a fresh PIN; a running share is
        returned unchanged. 409 ``opds_port_busy`` when the port is taken."""
        try:
            return share.start()
        except SharingError as err:
            found = code_of(err)
            status = 409 if found and found[0] == "opds_port_busy" else 503
            raise http_error(status, err) from None

    @r.delete("/sharing/opds")
    def sharing_stop() -> SharingView:
        return share.stop()

    @r.get("/folders")
    def folders() -> services.FoldersView:
        return services.folders(settings)

    @r.post("/open-data-folder", status_code=204)
    def open_data_folder() -> None:
        """Show the library's data folder (books, database, logs) in the file manager."""
        opened(lambda: opener.open_folder(settings.data_dir.resolve()))

    @r.post("/open-logs-folder", status_code=204)
    def open_logs_folder() -> None:
        """Show the folder of the app's log files in the file manager."""
        opened(lambda: opener.open_folder(services.logs_dir(settings)))

    @r.get("/settings/budget")
    def budget_get() -> services.BudgetNow | None:
        return call(lambda: services.budget_view(settings))

    @r.put("/settings/budget")
    def budget_put(body: services.BudgetView) -> services.BudgetView:
        return call(lambda: services.set_budget(settings, body, guard=manager.budget_write()))

    @r.get("/settings/thinking")
    def thinking_get() -> services.ThinkingView:
        return call(lambda: services.thinking_view(settings))

    @r.put("/settings/thinking")
    def thinking_put(body: services.ThinkingView) -> services.ThinkingView:
        return call(lambda: services.set_thinking(settings, body, guard=manager.settings_write()))

    @r.get("/stage-models")
    def stage_models_get() -> services.StageModels:
        return call(lambda: services.stage_models(settings))

    @r.put("/stage-models")
    def stage_models_put(body: services.StageModels) -> services.StageModels:
        return call(
            lambda: services.set_stage_models(settings, body, guard=manager.settings_write())
        )

    @r.get("/connections/{conn_id}/secret")
    def secret_get(conn_id: str) -> services.SecretInfo:
        return call(lambda: services.connection_secret(settings, conn_id))

    @r.put("/connections/{conn_id}/secret")
    def secret_put(conn_id: str, body: SecretBody) -> services.SecretInfo:
        return call(lambda: services.set_connection_secret(settings, conn_id, body.value))

    @r.delete("/connections/{conn_id}/secret")
    def secret_delete(conn_id: str) -> services.SecretInfo:
        return call(lambda: services.delete_connection_secret(settings, conn_id))

    @r.get("/secrets")
    def secrets_status() -> services.SecretBackendView:
        return call(services.secret_backend_view)

    @r.post("/secrets/setup")
    def secrets_setup(body: SetupBody) -> services.SecretBackendView:
        return call(lambda: services.setup_secret_backend(body.backend, body.password))

    @r.post("/secrets/unlock")
    def secrets_unlock(body: PasswordBody) -> services.SecretBackendView:
        return call(lambda: services.unlock_vault(body.password))

    @r.post("/secrets/lock")
    def secrets_lock() -> services.SecretBackendView:
        return call(services.lock_vault)
