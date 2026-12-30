"""助理接口：给 DeepSeek Harness 侧车调。

对应文档：`ARCHITECTURE` 19.7 / 19.7.10 / 19.7.12、`docs/07` 5.1「助理」

三条硬规则（19.7.4），破了就伤到主架构：
  ① 业务真相只在 Postgres —— 每次都回源查，不缓存、不落副本
  ② 走用户级令牌 + RLS —— token 里的 user_id 是签出来的，改不动
  ③ 侧车挂了不影响主流程 —— 主流程一条都不依赖这些接口

**为什么单独一组，不复用现成接口**：现成接口要 cookie 会话 + CSRF，侧车没有浏览器；
而且现成接口返回的字段是给前端页面用的，塞给模型会带一堆噪音。
这里返回的是"给模型看的最小集"，字段少、名字直白。

2026-11-06 起这组含 **6 个只读接口 + 1 个写接口**（`/actions`，4 种白名单动作），
不再是早期「5 个只读」。认证只认 `X-Assistant-Token` 里的用户级签名令牌，
全局静态 token 路径已删除（docs/40 H1）；`get_session` / CSRF 豁免登记在
ARCHITECTURE §16.2 与 `docs/07`。
"""

from collections.abc import AsyncGenerator
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Header, Query, status
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, ok
from app.db import scoped_session
from app.models.ledger import Ledger
from app.services import assistant as assistant_service
from app.services import assistant_token
from app.services import auth as auth_service
from app.services import conversation as conversation_service
from app.services import embedding as embedding_service
from app.services import general_knowledge as knowledge_service
from app.services import ledger as ledger_service
from app.services import person as person_service
from app.services import preference_inference as pref_service
from app.services import product as product_service
from app.services import profile as profile_service
from app.services import rag as rag_service
from app.services import temperature as temperature_service
from app.services import today as today_service
from app.services.person import PersonDetailData

router = APIRouter(prefix="/assistant", tags=["assistant"])


# ── 认证 ─────────────────────────────────────────────────
async def assistant_session(
    token: Annotated[str | None, Header(alias="X-Assistant-Token")] = None,
) -> AsyncGenerator[AsyncSession]:
    """校验用户级签名令牌，然后给一个**带 RLS 变量**的 session。

    只认 `assistant_token.verify()`：令牌格式 `v1.<uid>.<exp>.<hmac>`，
    `user_id` 是主服务签出来、由 HMAC 保护的，请求方改不动，也不需要再查
    `users` 表映射账号。缺失 / 过期 / 签名不对一律 401（docs/40 H1）。

    早期「全局 ASSISTANT_TOKEN 常量时间比对 → 映射到 ASSISTANT_USERNAME」的
    else 分支等于任何人拿静态 token 就能固定以 owner 身份读写全部接口，
    与 ARCHITECTURE 19.7.11 冲突，2026-11-06 删除。

    和 `deps.get_session` 同构：注入 `session.info["rls_user_id"]`，
    由 `db.py` 的 `after_begin` 事件执行 `SET LOCAL app.user_id`，RLS 照常生效。
    """
    user_id = assistant_token.verify(token or "")
    if user_id is None:
        raise AppError(
            ErrorCode.UNAUTHENTICATED,
            "助理令牌无效或已过期",
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    async with scoped_session(user_id) as session:
        # 令牌是纯签名、不查库，所以这里补一次「账号还在且没被停用」的校验，
        # 口径与 `deps.get_current_user` 对齐（查库放在 service 里，api/ 不碰 session）。
        await auth_service.ensure_active(session, user_id)
        yield session


Session = Annotated[AsyncSession, Depends(assistant_session)]


# ── 响应模型（给模型看的最小集）────────────────────────────
class TaskOut(BaseModel):
    kind: str
    title: str
    why: str = ""
    person_id: int | None = None
    due: str | None = None


class TodayOut(BaseModel):
    date: str
    tasks: list[TaskOut]
    pending_count: int
    degraded: bool = False


class PersonBrief(BaseModel):
    id: int
    nickname: str
    circle: str = "core"
    stage: str
    tags: list[str] = []
    persona_tags: list[str] = []
    last_interaction_at: str | None = None


class PersonListOut(BaseModel):
    total: int
    items: list[PersonBrief]


class PersonDateOut(BaseModel):
    type: str
    title: str
    occurs_on: str
    in_days: int


class PersonDetailOut(BaseModel):
    id: int
    nickname: str
    circle: str = "core"
    aliases: list[str] = []
    stage: str
    roles: list[str] = []
    gift_budget_min: str | None = None
    gift_budget_max: str | None = None
    birthday: str | None = None
    taboo: list[str] = []
    tags: list[str] = []
    persona_tags: list[str] = []
    note: str | None = None
    total_in: str = "0"
    total_out: str = "0"
    counts: dict[str, int] = {}
    # 接下来的日子（生日/结款/自定义），模型回答"她生日哪天"靠它
    dates: list[PersonDateOut] = []


class FactOut(BaseModel):
    content: str
    category: str
    weight: float
    evidence: str | None = None
    confirmed_at: str | None = None


class FactListOut(BaseModel):
    person_id: int
    nickname: str
    items: list[FactOut]


class LedgerItemOut(BaseModel):
    direction: str
    kind: str
    amount: str
    occurred_at: str
    due_date: str | None = None
    note: str | None = None


class LedgerOut(BaseModel):
    person_id: int | None = None
    total_in: str | None = None
    total_out: str | None = None
    unsettled: int = 0
    recent: list[LedgerItemOut] = []


# ── 六个只读接口（写接口在文末）──────────────────────────
@router.get("/today", response_model=DataResponse[TodayOut], summary="今天该做什么")
async def assistant_today(session: Session) -> dict[str, Any]:
    """今日页的精简版：只留模型组织回答需要的东西。"""
    user_id = session.info["rls_user_id"]
    view = await today_service.get_today(session, user_id)
    return ok(
        TodayOut(
            date=view.date.isoformat(),
            tasks=[
                TaskOut(
                    kind=item.type,
                    title=item.title,
                    why=item.subtitle,
                    person_id=item.person_id,
                    due=item.due.isoformat() if item.due else None,
                )
                for item in view.tasks
            ],
            pending_count=view.pending_count,
            degraded=view.degraded,
        )
    )


def _person_brief(item: Any) -> PersonBrief:
    last = item.relationship.last_interaction_at
    return PersonBrief(
        id=item.person.id or 0,
        nickname=item.person.nickname,
        circle=item.relationship.circle,
        stage=item.relationship.stage,
        tags=item.tags,
        persona_tags=list(item.person.persona_tags or []),
        last_interaction_at=last.isoformat() if last else None,
    )


@router.get("/persons", response_model=DataResponse[PersonListOut], summary="找人")
async def assistant_persons(
    session: Session,
    keyword: Annotated[str | None, Query(description="昵称或别名的一部分")] = None,
    circle: Annotated[Literal["core", "pool"] | None, Query(description="圈层筛选")] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    """按关键词跨圈全库找人；不传关键词且不指定圈层时默认聚焦核心圈（Batch M1）。"""
    default_circle = None if (keyword or "").strip() else "core"
    effective_circle = circle if circle is not None else default_circle
    items, total = await person_service.list_persons(
        session, offset=0, limit=limit, keyword=keyword, circle=effective_circle
    )
    return ok(PersonListOut(total=total, items=[_person_brief(item) for item in items]))


def _person_detail_out(detail: PersonDetailData, dates: list[dict[str, Any]]) -> PersonDetailOut:
    relationship = detail.relationship
    birthday = relationship.birthday_solar.isoformat() if relationship.birthday_solar else None
    return PersonDetailOut(
        id=detail.person.id or 0,
        nickname=detail.person.nickname,
        circle=relationship.circle,
        aliases=[str(item) for item in (detail.person.aliases or [])],
        stage=relationship.stage,
        roles=[str(item) for item in (relationship.roles or [])],
        gift_budget_min=(
            str(relationship.gift_budget_min)
            if relationship.gift_budget_min is not None
            else None
        ),
        gift_budget_max=(
            str(relationship.gift_budget_max)
            if relationship.gift_budget_max is not None
            else None
        ),
        birthday=birthday,
        taboo=[str(item) for item in (relationship.taboo or [])],
        tags=detail.tags,
        persona_tags=list(detail.person.persona_tags or []),
        note=detail.person.note,
        total_in=str(relationship.total_in),
        total_out=str(relationship.total_out),
        counts=detail.counts,
        dates=[PersonDateOut(**item) for item in dates],
    )


@router.get("/persons/{person_id}", response_model=DataResponse[PersonDetailOut], summary="档案")
async def assistant_person(session: Session, person_id: int) -> dict[str, Any]:
    """一个人的身份、关系、预算、标签、四类计数。**不含事实列表**（那是另一个接口）。"""
    detail = await person_service.get_person_detail(session, person_id)
    dates = await assistant_service.person_dates(session, person_id)
    return ok(_person_detail_out(detail, dates))


class PersonBriefProfileOut(BaseModel):
    id: int
    nickname: str
    aliases: list[str] = []
    circle: str = "core"
    stage: str
    roles: list[str] = []
    gift_budget_min: str | None = None
    gift_budget_max: str | None = None
    birthday: str | None = None
    tags: list[str] = []
    persona_tags: list[str] = []
    note: str | None = None
    summary: str | None = None
    counts: dict[str, int] = {}
    dates: list[PersonDateOut] = []


class PersonBriefLedgerOut(BaseModel):
    total_in: str = "0"
    total_out: str = "0"
    count_12m: int = 0
    unsettled: int = 0
    recent: list[LedgerItemOut] = []


class PersonBriefInteractionsOut(BaseModel):
    last_interaction_at: str | None = None
    days_since_last: int | None = None
    count_12m: int = 0


class PersonBriefTemperatureOut(BaseModel):
    score: int | None = None
    insufficient: bool = True
    trend: int | None = None
    direction: str = "unknown"
    scenario: bool = False
    quadrant: str = "unknown"
    quadrant_label: str = ""
    declining_factors: int = 0
    alert_allowed: bool = False


class PersonBriefCompositeOut(BaseModel):
    person_id: int
    profile: PersonBriefProfileOut
    persona_tags: list[str] = []
    taboos: list[str] = []
    facts: list[FactOut] = []
    ledger_12m: PersonBriefLedgerOut
    interactions: PersonBriefInteractionsOut
    temperature: PersonBriefTemperatureOut


@router.get(
    "/persons/{person_id}/brief",
    response_model=DataResponse[PersonBriefCompositeOut],
    summary="单次聚合完整档案简报（档案+人群标签+禁忌+事实+近12月往来互动+温度）",
)
async def assistant_person_brief(
    session: Session,
    person_id: int,
    ledger_limit: Annotated[int, Query(ge=1, le=50)] = 12,
    fact_limit: Annotated[int, Query(ge=1, le=50)] = 30,
) -> dict[str, Any]:
    """复合只读接口：把 4-5 跳工具调用压成 1 次，严格走用户级 RLS。"""
    brief = await conversation_service.get_person_brief(
        session, person_id, ledger_limit=ledger_limit, fact_limit=fact_limit
    )
    return ok(PersonBriefCompositeOut(**brief))


@router.get(
    "/persons/{person_id}/facts",
    response_model=DataResponse[FactListOut],
    summary="一个人的事实",
)
async def assistant_facts(session: Session, person_id: int) -> dict[str, Any]:
    """只返回**已确认**的事实，按权重降序。

    这一条是 19.7.5 的落地：模型必须每次来这儿读，不许把事实记进自己的 memory。
    """
    detail = await person_service.get_person_detail(session, person_id)
    facts = await profile_service.facts_of(session, person_id)
    return ok(
        FactListOut(
            person_id=person_id,
            nickname=detail.person.nickname,
            items=[
                FactOut(
                    content=fact.content,
                    category=fact.category,
                    weight=fact.weight,
                    evidence=fact.evidence,
                    confirmed_at=fact.last_confirmed_at.isoformat()
                    if fact.last_confirmed_at
                    else None,
                )
                for fact in facts
            ],
        )
    )


def _ledger_out(rows: list[Ledger], detail: PersonDetailData, person_id: int) -> LedgerOut:
    """把逐笔明细 + 人员汇总映射成助理响应。"""
    return LedgerOut(
        person_id=person_id,
        total_in=str(detail.relationship.total_in),
        total_out=str(detail.relationship.total_out),
        unsettled=sum(1 for row in rows if row.settled_at is None),
        recent=[
            LedgerItemOut(
                direction=row.direction,
                kind=row.kind,
                amount=str(row.amount),
                occurred_at=row.occurred_at.isoformat(),
                due_date=row.due_date.isoformat() if row.due_date else None,
                note=row.note,
            )
            for row in rows
        ],
    )


@router.get("/ledger", response_model=DataResponse[LedgerOut], summary="某人的往来汇总")
async def assistant_ledger(
    session: Session,
    person_id: Annotated[int, Query(description="必须指定人")],
    limit: Annotated[int, Query(ge=1, le=50)] = 10,
) -> dict[str, Any]:
    """逐笔明细 + 收/支合计 + 未结清笔数。

    **person_id 必填**：跨人加总没有业务含义（不是"我的钱"），
    助理真正需要的是"我跟王姐还差多少"，那必须带人。
    """
    rows, _total = await ledger_service.list_ledger(session, person_id, offset=0, limit=limit)
    detail = await person_service.get_person_detail(session, person_id)
    return ok(_ledger_out(rows, detail, person_id))


# ── RAG 检索（2026-11-04 新增）──────────────────────────
class SearchItemOut(BaseModel):
    content: str
    source_type: str
    source_id: int | None = None
    person_id: int | None = None
    scope: str
    layer: str | None = None
    category: str | None = None
    score: float
    fact_weight: float | None = None
    product_meta: dict[str, Any] | None = None


class SearchOut(BaseModel):
    query: str
    semantic: bool
    items: list[SearchItemOut]


@router.get("/search", response_model=DataResponse[SearchOut], summary="检索资料（RAG）")
async def assistant_search(
    session: Session,
    q: Annotated[str, Query(min_length=1, max_length=200)],
    limit: Annotated[int, Query(ge=1, le=20)] = 5,
    person_id: Annotated[int | None, Query(ge=1)] = None,
    source_types: Annotated[list[str] | None, Query()] = None,
    layers: Annotated[list[str] | None, Query()] = None,
    categories: Annotated[list[str] | None, Query()] = None,
    exclude_categories: Annotated[list[str] | None, Query()] = None,
    include_products: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """按语义（或关键词）分层检索历史资料、事实与在售自有产品。"""
    items = await rag_service.search(
        session,
        q,
        limit=limit,
        person_id=person_id,
        source_types=source_types,
        layers=layers,
        categories=categories,
        exclude_categories=exclude_categories,
        include_products=include_products,
    )
    return ok(
        SearchOut(
            query=q,
            semantic=embedding_service.available(),
            items=[SearchItemOut(**item) for item in items],
        )
    )


class AssistantProductItemOut(BaseModel):
    id: int
    name: str
    category: str
    price_label: str | None = None
    status: str
    selling_points: str | None = None
    scene_tags: list[str] = []
    target_audience: str | None = None
    avoid_taboos: list[str] = []


class AssistantProductListOut(BaseModel):
    active_count: int
    items: list[AssistantProductItemOut]


class AssistantRecommendationItemOut(BaseModel):
    id: int
    kind: str
    product_id: int | None = None
    label: str
    price_label: str | None = None
    is_seasonal: bool = False
    reason: str
    evidence_fact_ids: list[int] = []
    evidence_snippets: list[str] = []
    confidence: float
    source: str = "inferred"


class AssistantRecommendationListOut(BaseModel):
    person_id: int
    active_product_count: int
    mode: str = "cached"
    guard_stats: dict[str, int] | None = None
    items: list[AssistantRecommendationItemOut]


def _assistant_product_out(prod: Any) -> AssistantProductItemOut:
    return AssistantProductItemOut(
        id=prod.id or 0,
        name=prod.name,
        category=prod.category,
        price_label=pref_service.format_price_label(prod.price_min, prod.price_max),
        status=prod.status,
        selling_points=prod.selling_points,
        scene_tags=[str(t) for t in (prod.scene_tags or [])],
        target_audience=prod.target_audience,
        avoid_taboos=[str(t) for t in (prod.avoid_taboos or [])],
    )


def _rag_product_item_out(item: dict[str, Any]) -> AssistantProductItemOut:
    meta = item.get("product_meta") or {}
    return AssistantProductItemOut(
        id=int(meta.get("product_id") or item.get("source_id") or 0),
        name=str(meta.get("name") or ""),
        category=str(meta.get("category") or "未分类"),
        price_label=meta.get("price_label"),
        status="seasonal" if meta.get("is_seasonal") else "active",
        selling_points=meta.get("selling_points") or None,
        scene_tags=[str(t) for t in (meta.get("scene_tags") or [])],
        target_audience=meta.get("target_audience") or None,
        avoid_taboos=[str(t) for t in (meta.get("avoid_taboos") or [])],
    )


def _assistant_rec_out(row: Any) -> AssistantRecommendationItemOut:
    if isinstance(row, dict):
        return AssistantRecommendationItemOut(
            id=int(row.get("id") or 0),
            kind=str(row.get("kind") or "product"),
            product_id=row.get("product_id"),
            label=str(row.get("label") or ""),
            price_label=row.get("price_label"),
            is_seasonal=bool(row.get("is_seasonal")),
            reason=str(row.get("reason") or ""),
            evidence_fact_ids=[int(x) for x in (row.get("evidence_fact_ids") or [])],
            evidence_snippets=[str(s) for s in (row.get("evidence_snippets") or [])],
            confidence=float(row.get("confidence") or 0.0),
            source=str(row.get("source") or "realtime_rag"),
        )
    return AssistantRecommendationItemOut(
        id=row.id or 0,
        kind=row.kind,
        product_id=row.product_id,
        label=row.label,
        price_label=row.price_label,
        is_seasonal=row.is_seasonal,
        reason=row.reason,
        evidence_fact_ids=[int(x) for x in (row.evidence_fact_ids or [])],
        confidence=row.confidence,
        source="inferred",
    )


@router.get(
    "/products",
    response_model=DataResponse[AssistantProductListOut],
    summary="检索自有在售产品库",
)
async def assistant_products(
    session: Session,
    q: Annotated[str | None, Query(max_length=100)] = None,
    category: Annotated[str | None, Query(max_length=50)] = None,
    limit: Annotated[int, Query(ge=1, le=50)] = 20,
) -> dict[str, Any]:
    """返回当前用户自有在售/季节限定产品（有 q 时走统一 RAG 语义+关键词检索）。"""
    active_count = await product_service.count_active_products(session)
    if (q or "").strip():
        rag_hits = await rag_service.search_products(
            session, (q or "").strip(), limit=min(limit, 20), category=category
        )
        items_out = [_rag_product_item_out(hit) for hit in rag_hits]
    else:
        all_items = await product_service.list_products(session, category=category)
        sellable = [p for p in all_items if p.status in ("active", "seasonal")][:limit]
        items_out = [_assistant_product_out(p) for p in sellable]
    return ok(AssistantProductListOut(active_count=active_count, items=items_out))


def _build_rec_list_out(
    person_id: int,
    active_count: int,
    rows: list[Any],
    *,
    mode: str,
    guard_stats: dict[str, int] | None = None,
) -> AssistantRecommendationListOut:
    return AssistantRecommendationListOut(
        person_id=person_id,
        active_product_count=active_count,
        mode=mode,
        guard_stats=guard_stats,
        items=[_assistant_rec_out(r) for r in rows],
    )


async def _fetch_person_recommendations(
    session: AsyncSession,
    person_id: int,
    *,
    q: str | None,
    realtime: bool,
    refresh: bool,
) -> AssistantRecommendationListOut:
    if realtime or (q or "").strip():
        res = await rag_service.recommend_products_for_person(session, person_id, query=q)
        return _build_rec_list_out(
            person_id,
            res["active_product_count"],
            res["items"],
            mode="realtime_rag",
            guard_stats=res["guard_stats"],
        )
    user_id = int(session.info.get("rls_user_id") or 0)
    rows = (
        await pref_service.refresh_inferred_preferences(
            session, user_id, person_id, respect_cooldown=False, temporary=True
        )
        if refresh
        else await pref_service.list_active_preferences(session, person_id)
    )
    active_count = await product_service.count_active_products(session)
    return _build_rec_list_out(
        person_id, active_count, rows, mode="refreshed" if refresh else "cached"
    )


@router.get(
    "/persons/{person_id}/recommendations",
    response_model=DataResponse[AssistantRecommendationListOut],
    summary="查某人的推品与礼赠软建议",
)
async def assistant_person_recommendations(
    session: Session,
    person_id: int,
    q: Annotated[str | None, Query(max_length=200)] = None,
    realtime: Annotated[bool, Query()] = False,
    refresh: Annotated[bool, Query()] = False,
) -> dict[str, Any]:
    """读取软建议或实时走统一 RAG 推品（严守四道硬闸门，绝不写 facts/vector_chunks）。"""
    out = await _fetch_person_recommendations(
        session, person_id, q=q, realtime=realtime, refresh=refresh
    )
    return ok(out)


class AssistantTemperatureOut(BaseModel):
    person_id: int
    score: int | None = None
    insufficient: bool = True
    trend: int | None = None
    direction: str = "unknown"
    scenario: bool = False
    quadrant: str = "unknown"
    quadrant_label: str = ""
    declining_factors: int = 0
    alert_allowed: bool = False
    factors: dict[str, Any] = {}


@router.get(
    "/persons/{person_id}/temperature",
    response_model=DataResponse[AssistantTemperatureOut],
    summary="查某人的关系温度与 2×2 落点",
)
async def assistant_person_temperature(session: Session, person_id: int) -> dict[str, Any]:
    """返回关系温度分、五维因子、趋势与 2×2 行动落点（泛客池或冷启动返回 insufficient=true）。"""
    data = await temperature_service.read(session, person_id)
    return ok(
        AssistantTemperatureOut(
            person_id=person_id,
            score=data.get("score"),
            insufficient=bool(data.get("insufficient", True)),
            trend=data.get("trend"),
            direction=str(data.get("direction") or "unknown"),
            scenario=bool(data.get("scenario", False)),
            quadrant=str(data.get("quadrant") or "unknown"),
            quadrant_label=str(data.get("quadrant_label") or ""),
            declining_factors=int(data.get("declining_factors") or 0),
            alert_allowed=bool(data.get("alert_allowed", False)),
            factors=dict(data.get("factors") or {}),
        )
    )


@router.get(
    "/knowledge",
    response_model=DataResponse[dict],
    summary="检索通用礼仪、茶酒、节令与沟通知识库（无需绑定联系人）",
)
async def assistant_general_knowledge(
    session: Session,
    q: Annotated[str, Query(max_length=200)] = "",
    category: Annotated[
        Literal["etiquette", "tea_wine", "festival", "business_comm", "taboo_care"] | None,
        Query(),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=10)] = 5,
) -> dict[str, Any]:
    """公共通用知识检索（离线确定性，与私域客户档案物理隔离）。"""
    _ = session
    return ok(knowledge_service.search_knowledge(q, category=category, limit=limit))


# ── 写操作（2026-11-04：Harness 这条路上模型也要能建东西）──────
# 为什么只有一个端点、不按动作分三个：
# 写操作的校验（人名解析、日期解析、类型白名单、上限）全在
# `conversation.execute_actions` 里，那是内置对话与 Harness **共用**的一份实现。
# 在这里再拆三个端点，等于把同一套规则抄三遍，迟早有两份不一致。
class ActionIn(BaseModel):
    """一条动作。字段名与 `execute_actions` 认的 payload 完全一致。"""

    type: str = Field(description="create_todo / create_event / add_fact / create_ledger")
    title: str | None = None
    person: str | None = Field(default=None, description="对方昵称，认不出就不会建")
    due_on: str | None = None
    event_type: str | None = None
    occurs_on: str | None = None
    content: str | None = None
    category: str | None = None
    layer: Literal["meta", "behavior", "attitude"] | None = Field(
        default=None, description="add_fact 可选三层：meta / behavior / attitude"
    )
    # create_ledger 专用（docs/38 A3 的第 4 个写工具，2026-11-05 补齐）
    direction: str | None = Field(default=None, description="in 对方给我 / out 我给对方")
    amount: float | str | None = Field(default=None, description="金额，必须为正数")
    kind: str | None = Field(default=None, description="tip/order/gift/payment/refund")
    occurred_on: str | None = Field(default=None, description="发生日期 YYYY-MM-DD，不填算今天")
    note: str | None = None


class ActionResultOut(BaseModel):
    type: str
    ok: bool
    summary: str
    ref_id: int | None = None
    reason: str | None = None
    meta: dict[str, Any] | None = None


@router.post(
    "/actions",
    response_model=DataResponse[ActionResultOut],
    summary="执行一条写操作（建待办 / 建事件 / 记事实 / 记往来）",
)
async def assistant_action(session: Session, payload: ActionIn) -> dict[str, Any]:
    """白名单外动作直接拒（§19.7.10）；透出 meta.written_items 供摘要卡与 1 秒撤销。"""
    user_id = int(session.info.get("rls_user_id") or 0)
    # D-22②：预算判断在 service 里，路由只做映射
    result = await assistant_service.run_action_with_budget(
        session, user_id, payload.model_dump(exclude_none=True)
    )
    return ok(
        ActionResultOut(
            type=result.type,
            ok=result.ok,
            summary=result.summary,
            ref_id=result.ref_id,
            reason=result.reason,
            meta=result.meta,
        )
    )
