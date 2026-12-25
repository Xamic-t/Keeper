"""Owner 管理后台：数据中台 / 评测中台 / Bad Case 池 / 24h 只读排障与审计（v1.1.0）。

所有路由强制校验 `require_owner`，写操作强制挂 `require_csrf`。
业务编排全部在 `services/data_hub.py`、`services/eval_hub.py`、`services/support_access.py`。
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.core.response import DataResponse, PageResponse, ok, page_meta
from app.deps import (
    CurrentUser,
    Pagination,
    get_raw_session,
    get_session,
    require_csrf,
    require_owner,
)
from app.services import data_hub as data_hub_service
from app.services import eval_hub as eval_hub_service
from app.services import support_access as support_service

router = APIRouter(prefix="/admin", tags=["admin-hub"])

SuiteLiteral = Literal["harness", "rag", "extract", "recommend", "perception"]


class RollupTriggerIn(BaseModel):
    target_date: date | None = Field(default=None, description="业务自然日，默认今天")


class EvalRunImportIn(BaseModel):
    suite: SuiteLiteral
    label: str = Field(min_length=1, max_length=100)
    external_run_id: str | None = Field(default=None, max_length=128)
    git_commit: str | None = Field(default=None, max_length=40)
    dataset: dict[str, Any] | None = None
    dataset_name: str | None = None
    dataset_version: str | None = None
    config_snapshot: dict[str, Any] = Field(default_factory=dict)
    status: Literal["pending", "running", "done", "failed"] = "done"
    summary_metrics: dict[str, Any] = Field(default_factory=dict)
    cases: list[dict[str, Any]] = Field(default_factory=list)
    results: list[dict[str, Any]] = Field(default_factory=list)
    error_msg: str | None = None
    started_at: datetime | None = None
    finished_at: datetime | None = None


class EvalSignoffIn(BaseModel):
    decision: Literal["approved", "rejected"]
    note: str | None = Field(default=None, max_length=1000)


class BadCasePromoteIn(BaseModel):
    dataset_id: int | None = None
    suite: SuiteLiteral = "harness"
    case_code: str | None = Field(default=None, max_length=64)
    title: str | None = Field(default=None, max_length=120)
    tags: list[str] | None = None


class EvalCandidatePromoteIn(BaseModel):
    candidate_key: str = Field(min_length=1, max_length=64)
    pattern_key: str = Field(min_length=1, max_length=80)
    kind: Literal["category_drift", "layer_drift", "category_feedback", "scene_role_drift"]
    from_value: str | None = Field(default=None, max_length=40)
    to_value: str | None = Field(default=None, max_length=40)
    occurrence_count: int = Field(default=1, ge=1)
    prompt_versions: list[str] = Field(default_factory=list)
    suite: SuiteLiteral = "extract"
    dataset_id: int | None = None
    case_code: str | None = Field(default=None, max_length=64)
    title: str | None = Field(default=None, max_length=120)
    tags: list[str] | None = None


class SupportInspectIn(BaseModel):
    reason: str | None = Field(default=None, max_length=120)
    limit: int = Field(default=20, ge=1, le=50)


class SupportGrantsResponse(BaseModel):
    data: list[dict[str, Any]]
    meta: dict[str, Any]


# ── 数据中台 ─────────────────────────────────────────────


@router.get(
    "/data-hub/overview",
    response_model=DataResponse[dict[str, Any]],
    summary="数据中台总览",
)
async def data_hub_overview(
    days: int = Query(default=14, ge=1, le=90),
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """零隐私跨租户聚合：DAU、AI 成本与 Prompt Cache 命中率、LLM 步数/耗时、抽取纠偏矩阵。"""
    return ok(await data_hub_service.get_data_hub_overview(days=days))


@router.post(
    "/data-hub/rollup",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="手动触发数据中台日度预聚合",
)
async def trigger_data_hub_rollup(
    payload: RollupTriggerIn | None = None,
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """逐租户幂等汇总指定自然日（默认今日）零隐私遥测数据。"""
    target = payload.target_date if payload is not None else None
    return ok(await data_hub_service.rollup_daily_telemetry(target))


@router.get(
    "/data-hub/prompts",
    response_model=DataResponse[list[dict[str, Any]]],
    summary="Prompt Git 真源只读盘点",
)
async def list_prompts(
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """只读扫描 backend/prompts/*.md（严禁在线编辑）。"""
    return ok(data_hub_service.list_prompt_versions())


@router.get(
    "/hub/eval-candidates",
    response_model=DataResponse[dict[str, Any]],
    summary="评测飞轮候选池（高频 user_edits 聚类）",
)
async def list_eval_candidates(
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    days: int = Query(default=30, ge=1, le=90),
    min_count: int = Query(default=2, ge=1, le=100),
    limit: int = Query(default=30, ge=1, le=100),
    include_promoted: bool = Query(default=True),
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """跨租户聚类高频 user_edits 纠偏为待升格评测候选（零原文隐私）。"""
    return ok(
        await data_hub_service.cluster_eval_candidates(
            days=days,
            min_count=min_count,
            limit=limit,
            include_promoted=include_promoted,
            raw_session=session,
        )
    )


@router.post(
    "/hub/eval-candidates/promote",
    response_model=DataResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
    summary="一键将飞轮候选聚类升格为黄金评测用例",
)
async def promote_eval_candidate(
    payload: EvalCandidatePromoteIn,
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    """幂等写入 eval_datasets / eval_cases，形成线上纠偏 → 离线回归闭环。"""
    return ok(
        await data_hub_service.promote_eval_candidate(
            session,
            **payload.model_dump(),
        )
    )


# ── 评测中台 ─────────────────────────────────────────────


@router.get(
    "/eval/datasets",
    response_model=DataResponse[list[dict[str, Any]]],
    summary="评测数据集列表",
)
async def list_eval_datasets(
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    suite: SuiteLiteral | None = None,
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    return ok(await eval_hub_service.list_datasets(session, suite=suite))


@router.get("/eval/runs", response_model=PageResponse[dict[str, Any]], summary="评测实验台账")
async def list_eval_runs(
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    page: Annotated[Pagination, Depends()],
    suite: SuiteLiteral | None = None,
    prompt_version: str | None = None,
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    rows, total = await eval_hub_service.list_runs(
        session, suite=suite, prompt_version=prompt_version, limit=page.size, offset=page.offset
    )
    items = [eval_hub_service._serialize_run(r) for r in rows]
    return ok(items, meta=page_meta(page=page.page, size=page.size, total=total))


@router.get(
    "/eval/runs/{run_id}",
    response_model=DataResponse[dict[str, Any]],
    summary="评测实验详情与逐条轨迹",
)
async def get_eval_run(
    run_id: int,
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    return ok(await eval_hub_service.get_run_detail(session, run_id))


@router.post(
    "/eval/runs/import",
    response_model=DataResponse[dict[str, Any]],
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(require_csrf)],
    summary="幂等导入评测实验结果",
)
async def import_eval_run(
    payload: EvalRunImportIn,
    actor: Annotated[CurrentUser, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_raw_session)],
) -> dict[str, Any]:
    run, created = await eval_hub_service.import_eval_run(
        session, payload.model_dump(), created_by=actor.id
    )
    return ok({"run": eval_hub_service._serialize_run(run), "created": created})


@router.get("/eval/diff", response_model=DataResponse[dict[str, Any]], summary="双实验多维 Diff")
async def eval_diff(
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    baseline_id: int = Query(ge=1),
    candidate_id: int = Query(ge=1),
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    return ok(
        await eval_hub_service.diff_runs(
            session, baseline_id=baseline_id, candidate_id=candidate_id
        )
    )


@router.post(
    "/eval/runs/{run_id}/signoff",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="HITL 人工签核评测实验",
)
async def signoff_eval_run(
    run_id: int,
    payload: EvalSignoffIn,
    actor: Annotated[CurrentUser, Depends(require_owner)],
    session: Annotated[AsyncSession, Depends(get_raw_session)],
) -> dict[str, Any]:
    run = await eval_hub_service.signoff_run(
        session, run_id, actor_id=actor.id, decision=payload.decision, note=payload.note
    )
    return ok(eval_hub_service._serialize_run(run))


@router.get("/eval/runs/{run_id}/export", summary="导出评测战报（MD / 防注入 CSV / JSON）")
async def export_eval_run(
    run_id: int,
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    export_format: Literal["md", "csv", "json"] = Query(default="md", alias="format"),
    baseline_id: int | None = Query(default=None, ge=1),
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> Response:
    content, media_type, filename = await eval_hub_service.export_run(
        session, run_id, fmt=export_format, baseline_id=baseline_id
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/eval/pull-bad-cases",
    response_model=DataResponse[list[dict[str, Any]]],
    summary="拉取脱敏 Bad Case 供离线评测 CLI 导入",
)
async def pull_bad_cases(
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    status_filter: Literal["new", "promoted", "ignored"] | None = Query(
        default="new", alias="status"
    ),
    limit: int = Query(default=200, ge=1, le=500),
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    return ok(await eval_hub_service.pull_bad_cases(session, status=status_filter, limit=limit))


# ── Bad Case 候选池 ──────────────────────────────────────


@router.get("/bad-cases", response_model=PageResponse[dict[str, Any]], summary="脱敏 Bad Case 池")
async def list_bad_cases(
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    page: Annotated[Pagination, Depends()],
    status_filter: Literal["new", "promoted", "ignored"] | None = Query(
        default=None, alias="status"
    ),
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    items, total = await eval_hub_service.list_bad_cases(
        session, status=status_filter, limit=page.size, offset=page.offset
    )
    return ok(items, meta=page_meta(page=page.page, size=page.size, total=total))


@router.post(
    "/bad-cases/{report_id}/promote",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="一键将脱敏 Bad Case 升格为黄金评测用例",
)
async def promote_bad_case(
    report_id: int,
    payload: BadCasePromoteIn,
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    report, case = await eval_hub_service.promote_bad_case(
        session, report_id, **payload.model_dump()
    )
    return ok(
        {
            "report": eval_hub_service._serialize_bad_case(report),
            "case_id": case.id,
            "case_code": case.case_code,
        }
    )


@router.post(
    "/bad-cases/{report_id}/dismiss",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="忽略一条 Bad Case",
)
async def dismiss_bad_case(
    report_id: int,
    session: Annotated[AsyncSession, Depends(get_raw_session)],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    report = await eval_hub_service.dismiss_bad_case(session, report_id)
    return ok(eval_hub_service._serialize_bad_case(report))


# ── 24h 只读排障与审计 ───────────────────────────────────


@router.get(
    "/support/grants",
    response_model=SupportGrantsResponse,
    summary="查看当前有效 24h 只读排障授权",
)
async def list_support_grants(
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    return ok(
        await support_service.list_support_grants(),
        meta={"consent_required": bool(settings.support_require_user_consent)},
    )


@router.post(
    "/support/inspect/{target_user_id}",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="只读排障查询目标租户诊断摘要（强制 READ ONLY + 审计）",
)
async def inspect_user_readonly(
    target_user_id: int,
    actor: Annotated[CurrentUser, Depends(require_owner)],
    payload: SupportInspectIn | None = None,
) -> dict[str, Any]:
    reason = payload.reason if payload is not None else None
    limit = payload.limit if payload is not None else 20
    return ok(
        await support_service.inspect_user_readonly(
            actor_id=actor.id, target_user_id=target_user_id, reason=reason, limit=limit
        )
    )


@router.get(
    "/support/audit-logs",
    response_model=PageResponse[dict[str, Any]],
    summary="只读排障审计日志列表",
)
async def list_support_audit_logs(
    session: Annotated[AsyncSession, Depends(get_session)],
    page: Annotated[Pagination, Depends()],
    _: Annotated[CurrentUser, Depends(require_owner)] = None,
) -> dict[str, Any]:
    rows, total = await support_service.list_support_audit_logs(
        session, offset=page.offset, limit=page.size
    )
    items = [
        {
            "id": r.id,
            "actor_id": r.actor_id,
            "action": r.action,
            "target_id": r.target_id,
            "detail": r.detail,
            "created_at": r.created_at,
        }
        for r in rows
    ]
    return ok(items, meta=page_meta(page=page.page, size=page.size, total=total))
