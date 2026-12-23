"""QA issues, QA switches, replacement rules and their suggestions."""

from typing import Annotated, Literal

from fastapi import APIRouter, Query, Response
from pydantic import BaseModel, StringConstraints

from yomiflow.content.bible.model import GlossaryEntry
from yomiflow.infra.store import repo
from yomiflow.interfaces.web.errors import edit_call, job_running, route_call, store_call
from yomiflow.interfaces.web.jobs.manager import JobManager
from yomiflow.usecases import services
from yomiflow.usecases.config import Settings


class QaRuleBody(BaseModel):
    on: bool


class KeepBody(BaseModel):
    phrase: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


def add_routes(r: APIRouter, settings: Settings, manager: JobManager) -> None:
    @r.get("/volumes/{vid}/issues")
    def issues(vid: int, include_resolved: bool = False) -> list[repo.QaIssueRow]:
        return store_call(
            lambda: services.list_issues(settings, vid, include_resolved=include_resolved)
        )

    @r.get("/volumes/{vid}/issues/page")
    def issue_page(
        vid: int,
        code: str | None = None,
        group: services.IssueGroup | None = None,
        offset: Annotated[int, Query(ge=0)] = 0,
        limit: Annotated[int, Query(ge=1, le=2000)] = 50,
    ) -> services.IssuePage:
        """One page of the open issues (by code or group) with their lines and the counts of
        all of them: the inbox and the finished volume page load this, not every line."""
        return store_call(
            lambda: services.issue_page(
                settings, vid, code=code, group=group, offset=offset, limit=limit
            )
        )

    @r.post("/volumes/{vid}/qa")
    def qa_run(vid: int) -> list[repo.QaIssueRow]:
        """Rerun the offline checks (no LLM call) and return the open issues."""
        return store_call(lambda: services.rerun_qa(settings, vid))

    @r.post("/issues/{iid}/resolve")
    def issue_resolve(iid: int) -> repo.QaIssueRow:
        return store_call(lambda: services.resolve_issue(settings, iid))

    @r.post("/volumes/{vid}/keep")
    def keep_phrase(vid: int, body: KeepBody) -> services.KeptPhrase:
        """Always keep a phrase as is (notebook entry); returns the open issues re-checked."""
        return route_call(lambda: services.keep_phrase(settings, vid, body.phrase))

    @r.get("/volumes/{vid}/qa-rules")
    def qa_rules(vid: int) -> list[services.QaRule]:
        """Style checks of the volume's series and whether each is on."""
        return store_call(lambda: services.qa_rules(settings, vid))

    @r.put("/volumes/{vid}/qa-rules/{code}")
    def set_qa_rule(vid: int, code: str, body: QaRuleBody) -> list[services.QaRule]:
        """Switch a style check on/off for the whole series; the volume is re-checked."""
        return route_call(lambda: services.set_qa_rule(settings, vid, code, body.on))

    @r.get("/volumes/{vid}/rules")
    def rules_list(vid: int) -> services.RulesView:
        """Post-translation replacement rules: global first, then this volume's series."""
        return store_call(lambda: services.list_rules(settings, vid))

    @r.post("/volumes/{vid}/rules", status_code=201)
    def rule_add(
        vid: int, body: services.RuleInput, scope: Literal["global", "series"] = "series"
    ) -> repo.RuleRow:
        """Append a rule (``scope=global`` applies to every series); 422 for a broken regex."""
        return edit_call(lambda: services.add_rule(settings, vid, body, scope=scope))

    @r.put("/rules/{rule_id}")
    def rule_put(
        rule_id: int, body: services.RuleInput, ordinal: int | None = None
    ) -> repo.RuleRow:
        return edit_call(lambda: services.edit_rule(settings, rule_id, body, ordinal=ordinal))

    @r.delete("/rules/{rule_id}", status_code=204)
    def rule_delete(rule_id: int) -> Response:
        store_call(lambda: services.delete_rule(settings, rule_id))
        return Response(status_code=204)

    @r.post("/volumes/{vid}/rules/apply")
    def rules_apply(vid: int, write: bool = False) -> services.RulesApplied:
        """Preview (default) or apply the rules to existing machine text; hand edits are never
        touched. 409 while a job of this volume runs."""
        if write and manager.running(vid):
            raise job_running()
        return store_call(lambda: services.apply_rules(settings, vid, write=write))

    @r.get("/volumes/{vid}/rule-suggestions")
    def rule_suggestions(
        vid: int,
        min_count: Annotated[int, Query(ge=1, le=1000)] = 2,
        limit: Annotated[int, Query(ge=1, le=200)] = services.SUGGESTION_LIMIT,
    ) -> services.SuggestionsView:
        """Changes the reader made by hand in at least ``min_count`` lines of the series, most
        frequent first: each can become a rule or (with ``source_term``) a notebook entry.
        Offline and free."""
        return store_call(
            lambda: services.rule_suggestions(settings, vid, min_count=min_count, limit=limit)
        )

    @r.post("/volumes/{vid}/rule-suggestions/rule", status_code=201)
    def rule_suggestion_rule(vid: int, body: services.SuggestionKey) -> repo.RuleRow:
        """Add the suggestion as a series rule (machine text only; preview with ``rules/apply``).
        422 ``suggestion_gone`` when it is no longer suggested."""
        return edit_call(lambda: services.suggestion_to_rule(settings, vid, body))

    @r.post("/volumes/{vid}/rule-suggestions/glossary", status_code=201)
    def rule_suggestion_glossary(vid: int, body: services.SuggestionKey) -> GlossaryEntry:
        """Add the suggestion to the series notebook as ``source_term`` → ``new``; 422
        ``suggestion_no_term`` when no English term clearly maps to it."""
        return edit_call(lambda: services.suggestion_to_glossary(settings, vid, body))

    @r.post("/volumes/{vid}/rule-suggestions/dismiss", status_code=204)
    def rule_suggestion_dismiss(vid: int, body: services.SuggestionKey) -> Response:
        """Never suggest this change again for the series."""
        store_call(lambda: services.dismiss_suggestion(settings, vid, body))
        return Response(status_code=204)
