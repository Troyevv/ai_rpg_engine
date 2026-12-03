"""Explicit long interval API; ordinary <=7-day turns are unchanged."""

from dataclasses import asdict
from backend.api.schemas import Credential, ModelConfig, Revision
from backend.runtime_v3.long_term import AdvanceRequest, automatic_call_limit, new_contract, plan, period_budget
from backend.runtime_v3.calendar import calendar_label
from backend.runtime_v3.selectors import public_advance_choices
from pydantic import Field
from fastapi import HTTPException, Query, Response
from typing import Literal
from backend.repositories.advance_chronicle import read as read_chronicle
import engine


class ChapterRetry(Credential):
    max_llm_calls: int = Field(default=1, ge=1, le=2, strict=True)
    config: ModelConfig
    revision: int = Field(ge=0)


class Advance(Credential):
    revision: int = Field(ge=0)
    request: AdvanceRequest
    config: ModelConfig


def install(app, repo, credentials, public_job):
    base = "/api/saves/{sid}/turns/{tid}/chronicle/{variant}"

    @app.get(base)
    def chronicle(sid: int, tid: int, variant: str, response: Response):
        response.headers['Cache-Control'] = 'private, no-store'
        try:
            return read_chronicle(repo, sid, tid, variant)
        except LookupError:
            raise HTTPException(404, "Хроника этого варианта недоступна.", headers={"Cache-Control": "no-store"})

    @app.get(base + "/{cid}/{side}/{aid}")
    def portrait(sid: int, tid: int, variant: str, cid: str, side: Literal["before", "after"], aid: str):
        try:
            content = read_chronicle(repo, sid, tid, variant, image=(cid, side, aid))
        except (LookupError, ValueError):
            raise HTTPException(404, "Портрет недоступен.", headers={"Cache-Control": "no-store"})
        return Response(content, media_type="image/png", headers={"Cache-Control": "private, no-store",
                        "X-Content-Type-Options": "nosniff"})

    @app.post("/api/saves/{sid}/long-term/{variant}/rollback")
    def rollback_advance(sid: int, variant: str, body: Revision):
        repo.rollback_last(sid, body.revision, advance_variant=variant)
        return {"ok": True}

    @app.post(base + "/retry-scene")
    def retry_scene(sid: int, tid: int, variant: str, body: ChapterRetry):
        settings = dict(body.config.model_dump(), expected_revision=body.revision,
                        target_turn_id=tid, _retry_chapter_variant=variant, _retry_scene_limit=body.max_llm_calls)
        jid = engine.submit(repo, sid, "", "regenerate", settings,
                            api_key=credentials.resolve(body.config.provider, body.key()))
        return public_job(jid)

    @app.get("/api/saves/{sid}/long-term/diagnostics/{jid}")
    def diagnostics(sid: int, jid: str, response: Response, full: bool = False):
        from backend.repositories.advance_chronicle import diagnostic_report
        response.headers['Cache-Control'] = 'private, no-store'
        try:
            result = diagnostic_report(repo, sid, jid, full=full)
            if full and result is None:
                raise HTTPException(403, "Полная диагностика недоступна для закрытого журнала.", headers={"Cache-Control":"no-store"})
            return result
        except LookupError as exc:
            raise HTTPException(404, str(exc)) from None

    @app.post("/api/saves/{sid}/long-term/preview")
    def preview(sid: int, body: AdvanceRequest, context_length: int = Query(32768, ge=2048),
                provider: str = 'local', model: str = ''):
        from llm import thinking_options
        saved = repo.get_save(sid)
        snapshot = repo.get_snapshot(sid)
        from backend.runtime_v3.repository import advance_receipt_reader
        from backend.runtime_v3.milestones import reader

        from backend.runtime_v3.player_actions import EXTRACTION_VERSION
        contract = new_contract(snapshot, body, EXTRACTION_VERSION)
        from backend.runtime_v3.advance_wishes import threads
        prior = snapshot.get('last_long_term_advance') or {}
        wishes = prior.get('wish_threads', []) if body.resume_id else []
        if not body.resume_id and body.wishes.strip() and contract == 4:
            wishes = threads(snapshot, body.wishes, ordered=True)
        p = plan(
            snapshot,
            body,
            {
                "_advance_receipts": advance_receipt_reader(
                    repo, snapshot.get("history_head")
                ),
                "_milestone_query": reader(repo, snapshot.get("history_head")),
            }, version=EXTRACTION_VERSION, hero_periods=contract >= 3, calendar_weeks=contract == 4, wish_threads=wishes,
            visits=(snapshot.get("last_long_term_advance") or {}).get("visits", {}),
        )
        interval = contract == 4 and (not body.resume_id or bool(prior.get('interval_contract')))
        periods, estimate = period_budget(snapshot, p.start, p.actual_target,
                                          {"context_length": context_length, "_lta_recovery":contract == 4,
                                           "_lta_interval":interval, "long_term_advance":body.model_dump()})
        choices = public_advance_choices(p.interruption, [asdict(c) for c in p.candidates if c.requires_player],
                                         state=snapshot["world_state"])
        return dict(
            thinking_supported=thinking_options(provider, model, 'low')[0] == 'low',
            automatic_limit=automatic_call_limit(estimate, interval=interval, start=p.start, target=p.actual_target),
            estimated_calls=estimate, estimated_periods=periods, event_mode=body.event_mode, autonomy=body.autonomy,
            revision=saved["revision"],
            requested_target=p.requested_target,
            actual_target=p.actual_target,
            label=calendar_label(snapshot["world_state"], p.actual_target),
            candidate_count=len(choices["decisions"]), **choices,
        )

    @app.post("/api/saves/{sid}/long-term")
    def start(sid: int, body: Advance):
        settings = dict(
            body.config.model_dump(),
            expected_revision=body.revision,
            long_term_advance=body.request.model_dump(),
        )
        jid = engine.submit(
            repo,
            sid,
            "",
            "long_term",
            settings,
            api_key=credentials.resolve(body.config.provider, body.key()) if body.request.max_llm_calls != 0 else None,
        )
        return public_job(jid)
