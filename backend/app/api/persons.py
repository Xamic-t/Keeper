"""人模块路由：列表 / 档案 / 建 / 改 / 改关系 / 删。

路由只做三件事：接参数、调 service、包响应。每个函数不超过 15 行。
请求/响应模型写在文件顶部（接口契约跟路由走，见 ARCHITECTURE 11.3.1）。
对应文档：specs/02-persons.md 5.2
"""

import json
from datetime import date, datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from pydantic import BaseModel, Field, PlainSerializer, field_validator, model_validator
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, PageMeta, ok, page_meta
from app.deps import (
    CurrentUser,
    Pagination,
    get_current_user,
    get_session,
    require_csrf,
)
from app.models.person import Person
from app.models.relationship import Relationship
from app.services import circle_promotion as promotion_service
from app.services import data_export as data_export_service
from app.services import followup_script as followup_script_service
from app.services import person as person_service
from app.services import person_import as person_import_service
from app.services import person_tag as person_tag_service
from app.services import temperature as temperature_service
from app.services.person import PersonDetailData, PersonSummary

router = APIRouter(prefix="/persons", tags=["persons"])

# 角色（v3.8，docs/50 D1）：两级 = subject_type × roles。
# roles 不再用 Literal 白名单——用户要"允许自定义"，写死白名单反而挡住。
# 已知值（前端显示中文）：customer 客户 / ge_jie 哥姐 / dealer 经销商 /
# supplier 供应商 / decision_maker 决策人 / end_user 终端用户。
# 校验在 `RolesField`：长度 1–20、≤5 个、去重、不能空。
MAX_ROLES = 5
MAX_ROLE_LENGTH = 20
Stage = Literal["new", "familiar", "core", "cold"]
Circle = Literal["core", "pool"]
BirthdayType = Literal["solar", "lunar"]

# 金额按字符串输出 "12400.00"，前端不做浮点运算（docs/10 第 3.2 节）
Money = Annotated[
    Decimal,
    PlainSerializer(lambda value: f"{value:.2f}", return_type=str, when_used="json"),
]


# ---------- 请求模型 ----------


def _clean_roles(values: list[str]) -> list[str]:
    """角色校验：去空白、去重、长度与个数上限。库里没 CHECK，这里必须卡住。"""
    cleaned: list[str] = []
    for item in values:
        text = str(item or "").strip()
        if not text or len(text) > MAX_ROLE_LENGTH:
            raise ValueError(f"角色名要 1–{MAX_ROLE_LENGTH} 个字")
        if text not in cleaned:
            cleaned.append(text)
    if not cleaned:
        raise ValueError("至少要有一个角色")
    if len(cleaned) > MAX_ROLES:
        raise ValueError(f"最多 {MAX_ROLES} 个角色")
    return cleaned


class LunarBirthday(BaseModel):
    """农历生日。换算成公历是 W8 的事，这里只负责存对。"""

    month: int = Field(ge=1, le=12)
    day: int = Field(ge=1, le=30)
    is_leap: bool = False


class PersonCreate(BaseModel):
    """建人。roles 不传默认哥姐。"""

    nickname: str = Field(min_length=1, max_length=50)
    roles: list[str] = Field(default_factory=lambda: ["customer"])

    @field_validator("roles")
    @classmethod
    def _roles_ok(cls, value: list[str]) -> list[str]:
        return _clean_roles(value)
    aliases: list[str] | None = None
    platform_ids: dict[str, str] | None = None
    note: str | None = Field(default=None, max_length=2000)
    subject_type: Literal["personal", "company", "end_user", "decision_team"] = "personal"
    persona_tags: list[str] | None = None
    circle: Circle = "core"


class PersonaTagsUpdate(BaseModel):
    """整体替换人物身份/人群小标签（v1.1.0 模块 2）。"""

    persona_tags: list[str] = Field(default_factory=list, max_length=20)


class PersonCircleUpdate(BaseModel):
    """切换联系人圈层（Batch M1）。"""

    circle: Circle


class PersonUpdate(BaseModel):
    """改身份信息。只改传了的字段（PATCH 语义）。"""

    nickname: str | None = Field(default=None, min_length=1, max_length=50)
    aliases: list[str] | None = None
    platform_ids: dict[str, str] | None = None
    contact: dict[str, str] | None = None
    note: str | None = Field(default=None, max_length=2000)
    subject_type: Literal["personal", "company", "end_user", "decision_team"] | None = None
    profile: dict[str, Any] | None = None
    persona_tags: list[str] | None = None


class RelationshipUpdate(BaseModel):
    """改关系状态。改 stage 会自动打上 manual 标记。"""

    roles: list[str] | None = None
    stage: Stage | None = None

    @field_validator("roles")
    @classmethod
    def _roles_ok(cls, value: list[str] | None) -> list[str] | None:
        return _clean_roles(value) if value is not None else None
    birthday_type: BirthdayType | None = None
    birthday_solar: date | None = None
    birthday_lunar: LunarBirthday | None = None
    gift_budget_min: Decimal | None = Field(default=None, ge=0)
    gift_budget_max: Decimal | None = Field(default=None, ge=0)
    taboo: list[str] | None = None

    @model_validator(mode="after")
    def _birthday_type_needs_value(self) -> "RelationshipUpdate":
        """生日类型和生日值必须配套，不能只写类型（specs/02 6.2）。"""
        if self.birthday_type == "solar" and self.birthday_solar is None:
            raise ValueError("birthday_type=solar 时必须同时给 birthday_solar")
        if self.birthday_type == "lunar" and self.birthday_lunar is None:
            raise ValueError("birthday_type=lunar 时必须同时给 birthday_lunar")
        return self


# ---------- 响应模型 ----------


class PersonListItem(BaseModel):
    """列表一行：不查关联明细。"""

    id: int
    nickname: str
    subject_type: str = "personal"
    circle: Circle = "core"
    stage: str
    stage_source: str
    tags: list[str]
    persona_tags: list[str] = Field(default_factory=list)
    last_interaction_at: datetime | None = None


class PersonsPageMeta(PageMeta):
    core_count: int = 0
    pool_count: int = 0


class PersonsPageResponse(BaseModel):
    data: list[PersonListItem]
    meta: PersonsPageMeta


class PromotionCandidateOut(BaseModel):
    person_id: int
    nickname: str
    reasons: list[str]
    max_single_amount: Money
    last_interaction_at: datetime | None = None


class RelationshipOut(BaseModel):
    """关系状态。前端档案页直接渲染这几块。"""

    roles: list[str]
    circle: Circle = "core"
    stage: str
    stage_source: str
    birthday_type: BirthdayType | None = None
    birthday_solar: date | None = None
    birthday_lunar: dict[str, Any] | None = None
    gift_budget_min: Money | None = None
    gift_budget_max: Money | None = None
    taboo: list[str]
    total_in: Money
    total_out: Money
    last_interaction_at: datetime | None = None


class PersonOut(BaseModel):
    """创建 / 更新后返回的完整对象——前端不用再发一次 GET。"""

    id: int
    nickname: str
    subject_type: str = "personal"
    profile: dict[str, Any] = {}
    persona_tags: list[str] = Field(default_factory=list)
    aliases: list[str]
    platform_ids: dict[str, Any]
    contact: dict[str, Any]
    note: str | None = None
    created_at: datetime
    updated_at: datetime
    relationship: RelationshipOut


class PersonCounts(BaseModel):
    """档案页四个计数。W2 只有计数，明细在各板块。"""

    facts: int
    ledger: int
    events: int
    todos: int


class TimelineItem(BaseModel):
    """时间线上的一格。

    at 是事件发生时间；precision 说明能精确到哪儿：
      minute —— 有时分（事实：用的是截图里那句对话的时间）
      day    —— 只有日期（往来 / 事件，表里就没有时分）
    前端按 precision 决定显示「今天 14:32」还是「10月28日」。
    """

    at: datetime
    precision: str = "minute"
    kind: str  # fact | ledger | event
    title: str
    detail: str | None = None
    amount: str | None = None
    direction: str | None = None


class PersonTagOut(BaseModel):
    """人设标签（v3.8）：人工维护，可置顶。"""

    id: int
    label: str
    category: str = "custom"
    is_pinned: bool = False
    created_at: datetime


class PersonDetail(PersonOut):
    """档案详情。tags 是列表口径的标签值；person_tags 是可编辑的人设标签。"""

    tags: list[str]
    counts: PersonCounts
    summary: str | None = None
    summary_stale: bool = False
    person_tags: list[PersonTagOut] = Field(default_factory=list)
    derived_tags: list[str] = Field(default_factory=list)


class TagCreate(BaseModel):
    label: str = Field(min_length=1, max_length=30)
    category: Literal["role", "career", "age", "wealth", "custom"] = "custom"
    is_pinned: bool = False


class TagUpdate(BaseModel):
    label: str | None = Field(default=None, min_length=1, max_length=30)
    category: Literal["role", "career", "age", "wealth", "custom"] | None = None
    is_pinned: bool | None = None


class TagsOut(BaseModel):
    person_tags: list[PersonTagOut]
    derived_tags: list[str]


class PersonImportRowPreviewOut(BaseModel):
    row_index: int
    nickname: str
    aliases: list[str] = Field(default_factory=list)
    circle: Circle = "core"
    roles: list[str] = Field(default_factory=lambda: ["customer"])
    birthday_type: BirthdayType | None = None
    birthday_solar: date | None = None
    birthday_lunar: dict[str, Any] | None = None
    taboo: list[str] = Field(default_factory=list)
    gift_budget_min: Money | None = None
    gift_budget_max: Money | None = None
    note: str | None = None
    matched_person_id: int | None = None
    matched_nickname: str | None = None
    match_reason: str | None = None
    default_action: Literal["create", "merge", "skip"] = "create"


class PersonImportPreviewOut(BaseModel):
    headers: list[str]
    suggested_mapping: dict[str, str | None]
    total_rows: int
    duplicate_count: int
    items: list[PersonImportRowPreviewOut]


class PersonImportConfirmItemIn(BaseModel):
    action: Literal["create", "merge", "skip"] = "create"
    nickname: str = Field(min_length=1, max_length=50)
    aliases: list[str] = Field(default_factory=list)
    circle: Circle = "core"
    roles: list[str] = Field(default_factory=lambda: ["customer"])
    birthday_type: BirthdayType | None = None
    birthday_solar: date | None = None
    birthday_lunar: dict[str, Any] | None = None
    taboo: list[str] = Field(default_factory=list)
    gift_budget_min: Decimal | None = Field(default=None, ge=0)
    gift_budget_max: Decimal | None = Field(default=None, ge=0)
    note: str | None = Field(default=None, max_length=2000)
    matched_person_id: int | None = None


class PersonImportConfirmIn(BaseModel):
    items: list[PersonImportConfirmItemIn] = Field(min_length=1, max_length=500)


class PersonImportConfirmOut(BaseModel):
    created: int
    merged: int
    skipped: int
    person_ids: list[int]


class FollowupScriptRequest(BaseModel):
    style: Literal["direct", "warm", "recommend", "both", "all"] = "all"
    scene: Literal["icebreak", "report", "thanks", "meet", "gift"] | None = None
    context_hint: str | None = Field(default=None, max_length=240)
    use_llm: bool = True


class FollowupScriptAdoptIn(BaseModel):
    style: Literal["direct", "warm", "recommend"]
    action: Literal["copy", "adopt", "regenerate"] = "adopt"
    product_id: int | None = Field(default=None, ge=1)
    edited: bool = False


# ---------- 转换（model → 响应模型） ----------


def _relationship_out(relationship: Relationship) -> RelationshipOut:
    return RelationshipOut(
        roles=relationship.roles,
        circle=relationship.circle,  # type: ignore[arg-type]
        stage=relationship.stage,
        stage_source=relationship.stage_source,
        birthday_type=relationship.birthday_type,  # type: ignore[arg-type]
        birthday_solar=relationship.birthday_solar,
        birthday_lunar=relationship.birthday_lunar,
        gift_budget_min=relationship.gift_budget_min,
        gift_budget_max=relationship.gift_budget_max,
        taboo=relationship.taboo,
        total_in=relationship.total_in,
        total_out=relationship.total_out,
        last_interaction_at=relationship.last_interaction_at,
    )


def _person_out(person: Person, relationship: Relationship) -> PersonOut:
    if person.id is None:
        raise ValueError("person.id 为空：数据库里读出来的行必有 id")
    return PersonOut(
        id=person.id,
        nickname=person.nickname,
        subject_type=person.subject_type,
        profile=person.profile,
        persona_tags=list(person.persona_tags or []),
        aliases=person.aliases,
        platform_ids=person.platform_ids,
        contact=person.contact,
        note=person.note,
        created_at=person.created_at,
        updated_at=person.updated_at,
        relationship=_relationship_out(relationship),
    )


def _list_item(summary: PersonSummary) -> PersonListItem:
    if summary.person.id is None:
        raise ValueError("person.id 为空：数据库里读出来的行必有 id")
    return PersonListItem(
        id=summary.person.id,
        nickname=summary.person.nickname,
        subject_type=summary.person.subject_type,
        circle=summary.relationship.circle,  # type: ignore[arg-type]
        stage=summary.relationship.stage,
        stage_source=summary.relationship.stage_source,
        tags=summary.tags,
        persona_tags=list(summary.person.persona_tags or []),
        last_interaction_at=summary.relationship.last_interaction_at,
    )


def _tag_out(item: Any) -> PersonTagOut:
    return PersonTagOut(
        id=item.id or 0,
        label=item.label,
        category=item.category,
        is_pinned=bool(item.is_pinned),
        created_at=item.created_at,
    )


def _detail(data: PersonDetailData) -> PersonDetail:
    base = _person_out(data.person, data.relationship)
    persona = [_tag_out(item) for item in data.person_tags]
    derived = [value for value in data.tags if value not in {item.label for item in persona}]
    return PersonDetail(
        **base.model_dump(),
        tags=data.tags,
        counts=PersonCounts(**data.counts),
        summary=data.person.summary,
        summary_stale=bool(data.person.summary_stale),
        person_tags=persona,
        derived_tags=derived,
    )


# ---------- 路由 ----------


@router.get("", response_model=PersonsPageResponse, summary="人列表")
async def list_persons(
    pagination: Annotated[Pagination, Query()],
    session: Annotated[AsyncSession, Depends(get_session)],
    keyword: Annotated[str | None, Query(max_length=50, description="搜昵称或别名")] = None,
    circle: Annotated[Circle | None, Query(description="圈层筛选：core / pool")] = None,
    persona_tag: Annotated[
        str | None, Query(max_length=20, description="按身份/人群小标签筛选")
    ] = None,
) -> dict[str, Any]:
    """分页查人（有 keyword 时跨圈全局搜索）。meta 附带两圈人数。"""
    items, total = await person_service.list_persons(
        session,
        offset=pagination.offset,
        limit=pagination.size,
        keyword=keyword,
        circle=circle,
        persona_tag=persona_tag,
    )
    core_count, pool_count = await person_service.count_circles(session)
    meta = {
        **page_meta(total, pagination.page, pagination.size),
        "core_count": core_count,
        "pool_count": pool_count,
    }
    return ok([_list_item(item) for item in items], meta)


@router.get(
    "/persona-tag-presets",
    response_model=DataResponse[list[str]],
    summary="常见人物身份/人群小标签预设列表",
)
async def list_persona_tag_presets(
    _: Annotated[CurrentUser, Depends(get_current_user)],
) -> dict[str, Any]:
    """返回常用身份/人群小标签（公司老板娘/企业老板/公务员/医生/教师/宝妈等）。"""
    return ok(list(person_service.PERSONA_TAG_PRESETS))


@router.get(
    "/promotion-candidates",
    response_model=DataResponse[list[PromotionCandidateOut]],
    summary="泛客池升格提示候选",
)
async def list_promotion_candidates(
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """检测泛客池中触发大额/高频/大单意向信号的联系人（带 30 天冷却）。"""
    rows = await promotion_service.list_promotion_candidates(session)
    return ok(
        [
            PromotionCandidateOut(
                person_id=row.person_id,
                nickname=row.nickname,
                reasons=row.reasons,
                max_single_amount=row.max_single_amount,
                last_interaction_at=row.last_interaction_at,
            )
            for row in rows
        ]
    )


def _parse_mapping_json(raw: str | None) -> dict[str, str | None] | None:
    if not raw or not raw.strip():
        return None
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, "列映射参数格式错误", status_code=400) from exc
    if not isinstance(parsed, dict):
        raise AppError(ErrorCode.VALIDATION_ERROR, "列映射参数格式错误", status_code=400)
    return {str(k): (str(v) if v else None) for k, v in parsed.items()}


def _preview_out(res: person_import_service.PersonImportPreviewResult) -> PersonImportPreviewOut:
    return PersonImportPreviewOut(
        headers=res.headers,
        suggested_mapping=res.suggested_mapping,
        total_rows=res.total_rows,
        duplicate_count=res.duplicate_count,
        items=[
            PersonImportRowPreviewOut(
                row_index=row.row_index,
                nickname=row.nickname,
                aliases=row.aliases,
                circle=row.circle,
                roles=row.roles,
                birthday_type=row.birthday_type,
                birthday_solar=row.birthday_solar,
                birthday_lunar=row.birthday_lunar,
                taboo=row.taboo,
                gift_budget_min=row.gift_budget_min,
                gift_budget_max=row.gift_budget_max,
                note=row.note,
                matched_person_id=row.matched_person_id,
                matched_nickname=row.matched_nickname,
                match_reason=row.match_reason,
                default_action=row.default_action,
            )
            for row in res.items
        ],
    )


@router.get("/import/template", summary="下载老客名单标准 .xlsx 模板")
async def download_person_import_template(
    _: Annotated[CurrentUser, Depends(get_current_user)],
) -> Response:
    """下载 3 行示例的标准 `.xlsx` 老客名单模板。"""
    content = person_import_service.build_template_xlsx()
    return Response(
        content=content,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="keeper-persons-template.xlsx"'},
    )


@router.post(
    "/import/preview",
    response_model=DataResponse[PersonImportPreviewOut],
    dependencies=[Depends(require_csrf)],
    summary="老客名单 Excel/CSV 上传预览与查重",
)
async def preview_person_import(
    session: Annotated[AsyncSession, Depends(get_session)],
    file: Annotated[UploadFile, File(description=".xlsx 或 .csv，≤5MB / ≤500 行")],
    mapping: Annotated[str | None, Form(description="可选 JSON 列映射覆盖")] = None,
) -> dict[str, Any]:
    """解析老客名单并与已有联系人查重，仅返回预览清单，不落库。"""
    content = await file.read(person_import_service.MAX_IMPORT_BYTES + 1)
    result = await person_import_service.preview_import(
        session,
        filename=file.filename,
        content=content,
        mapping_override=_parse_mapping_json(mapping),
    )
    return ok(_preview_out(result))


@router.post(
    "/import/confirm",
    response_model=DataResponse[PersonImportConfirmOut],
    dependencies=[Depends(require_csrf)],
    summary="人工审核确认老客名单批量导入",
)
async def confirm_person_import(
    payload: PersonImportConfirmIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """执行人工审核确认后的新建 / 合并补全 / 跳过操作，单事务落库。"""
    items = [
        person_import_service.PersonImportConfirmItem(**item.model_dump())
        for item in payload.items
    ]
    res = await person_import_service.confirm_import(session, user_id=user.id, items=items)
    return ok(
        PersonImportConfirmOut(
            created=res.created,
            merged=res.merged,
            skipped=res.skipped,
            person_ids=res.person_ids,
        )
    )


@router.get("/{person_id}", response_model=DataResponse[PersonDetail], summary="档案详情")
async def get_person(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """聚合档案：身份 + 关系 + 标签 + 四项计数。越权返回 404。"""
    return ok(_detail(await person_service.get_person_detail(session, person_id)))


@router.post(
    "",
    response_model=DataResponse[PersonOut],
    status_code=status.HTTP_201_CREATED,
    summary="新建人",
    dependencies=[Depends(require_csrf)],
)
async def create_person(
    payload: PersonCreate,
    response: Response,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """建人 + 建关系（同一事务）。返回完整对象和 Location 头。"""
    summary = await person_service.create_person(
        session,
        user.id,
        nickname=payload.nickname,
        roles=list(payload.roles),
        aliases=payload.aliases,
        platform_ids=payload.platform_ids,
        note=payload.note,
        subject_type=payload.subject_type,
        persona_tags=payload.persona_tags,
        circle=payload.circle,
    )
    response.headers["Location"] = f"/api/persons/{summary.person.id}"
    return ok(_person_out(summary.person, summary.relationship))


@router.patch(
    "/{person_id}",
    response_model=DataResponse[PersonOut],
    summary="改身份信息",
    dependencies=[Depends(require_csrf)],
)
async def update_person(
    person_id: int,
    payload: PersonUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """只改传了的字段。返回更新后的完整对象，不是只有改动的字段。"""
    summary = await person_service.update_person(
        session,
        person_id,
        payload.model_dump(exclude_unset=True),
    )
    return ok(_person_out(summary.person, summary.relationship))


@router.put(
    "/{person_id}/persona-tags",
    response_model=DataResponse[PersonOut],
    summary="整体更新人物身份/人群小标签",
    dependencies=[Depends(require_csrf)],
)
async def update_persona_tags(
    person_id: int,
    payload: PersonaTagsUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """档案页头部一键增删改身份/人群小标签（自动去重、trim、限长）。"""
    summary = await person_service.set_persona_tags(session, person_id, payload.persona_tags)
    return ok(_person_out(summary.person, summary.relationship))


@router.patch(
    "/{person_id}/relationship",
    response_model=DataResponse[RelationshipOut],
    summary="改关系状态",
    dependencies=[Depends(require_csrf)],
)
async def update_relationship(
    person_id: int,
    payload: RelationshipUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """改阶段 / 角色 / 生日 / 预算 / 禁忌。改 stage 后自动算法不再覆盖。"""
    relationship = await person_service.update_relationship(
        session,
        person_id,
        payload.model_dump(exclude_unset=True),
    )
    return ok(_relationship_out(relationship))


@router.patch(
    "/{person_id}/circle",
    response_model=DataResponse[RelationshipOut],
    summary="切换圈层（核心圈 / 泛客池）",
    dependencies=[Depends(require_csrf)],
)
async def update_circle(
    person_id: int,
    payload: PersonCircleUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """一键移入核心圈或移回泛客池，立即生效。"""
    relationship = await person_service.update_circle(session, person_id, payload.circle)
    return ok(_relationship_out(relationship))


@router.post(
    "/{person_id}/promotion-dismiss",
    response_model=DataResponse[RelationshipOut],
    summary="暂不关注升格提示（30 天冷却）",
    dependencies=[Depends(require_csrf)],
)
async def dismiss_promotion(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """记录暂不关注并开启 30 天冷却；仅出现更高额单笔收款才破冷却。"""
    relationship = await promotion_service.dismiss_promotion(session, person_id)
    return ok(_relationship_out(relationship))


@router.delete(
    "/{person_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除（级联）",
    dependencies=[Depends(require_csrf)],
)
async def delete_person(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """真删：级联 10 张表 + 删文件，待办保留但失去归属。204 无 body。"""
    await person_service.delete_person(session, person_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{person_id}/events",
    response_model=DataResponse[list[dict]],
    summary="某人的全部事件（v3.8）",
)
async def list_person_events(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 200,
) -> dict[str, Any]:
    """档案页事件区用：全量 + 按发生日倒序，前端固定高度滚动。"""
    items = await person_service.events_of(session, person_id, limit=limit)
    return ok(
        [
            {
                "id": item.id,
                "title": item.title,
                "type": item.type,
                "occurs_on": item.occurs_on,
            }
            for item in items
        ]
    )


@router.get(
    "/{person_id}/temperature",
    response_model=DataResponse[dict],
    summary="关系温度与需求感知落点（v3.9）",
)
async def get_temperature(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """分数 / 五维分解 / 趋势 / 2×2 落点 / 近 30 天历史。

    今天还没有快照就现算一条（档案页打开时补算），同一天重算只是覆盖。
    冷启动（互动 < 2 次）`score` 为 null + `insufficient=true`，不给编出来的分。
    """
    return ok(await temperature_service.read(session, person_id))


@router.get(
    "/{person_id}/tags",
    response_model=DataResponse[TagsOut],
    summary="标签（人设 + 派生）",
)
async def list_tags(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """人设标签可编辑；派生标签只读，只做检索用（v3.8）。"""
    items = await person_tag_service.list_tags(session, person_id)
    derived = await person_service.derived_tags(session, person_id)
    return ok(TagsOut(person_tags=[_tag_out(item) for item in items], derived_tags=derived))


@router.post(
    "/{person_id}/tags",
    response_model=DataResponse[PersonTagOut],
    status_code=status.HTTP_201_CREATED,
    summary="新增人设标签",
    dependencies=[Depends(require_csrf)],
)
async def create_tag(
    person_id: int,
    payload: TagCreate,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    item = await person_tag_service.create_tag(
        session,
        user.id,
        person_id,
        label=payload.label,
        category=payload.category,
        is_pinned=payload.is_pinned,
    )
    return ok(_tag_out(item))


@router.patch(
    "/{person_id}/tags/{tag_id}",
    response_model=DataResponse[PersonTagOut],
    summary="改标签 / 置顶",
    dependencies=[Depends(require_csrf)],
)
async def update_tag(
    person_id: int,
    tag_id: int,
    payload: TagUpdate,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    item = await person_tag_service.update_tag(
        session, person_id, tag_id, payload.model_dump(exclude_unset=True)
    )
    return ok(_tag_out(item))


@router.delete(
    "/{person_id}/tags/{tag_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删人设标签",
    dependencies=[Depends(require_csrf)],
)
async def delete_tag(
    person_id: int,
    tag_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    await person_tag_service.delete_tag(session, person_id, tag_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get(
    "/{person_id}/timeline",
    response_model=DataResponse[list[TimelineItem]],
    summary="时间线",
)
async def get_timeline(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
) -> dict[str, Any]:
    """事实、往来、事件混排的时间线，新的在前。

    `limit` 必须封顶：不封顶时 `?limit=99999` 会把一个人全部历史拉出来，
    前端一次渲染几万条会卡死，数据库也白读。
    """
    return ok(await person_service.build_timeline(session, person_id, limit=limit))


@router.get(
    "/{person_id}/export",
    summary="单人私域记忆档案导出（Markdown / JSON）",
)
async def export_person(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    export_format: Annotated[Literal["md", "json"], Query(alias="format")] = "md",
) -> Response:
    """导出单人完整私域记忆档案（支持 md / json），以附件形式下载。"""
    bundle = await data_export_service.export_person_dossier(
        session, person_id, fmt=export_format
    )
    return Response(
        content=bundle.content.encode("utf-8"),
        media_type=bundle.media_type,
        headers={"Content-Disposition": bundle.content_disposition},
    )


@router.post(
    "/{person_id}/followup-script",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="生成多风格跟进话术（克制直接 / 借事升温 / 带礼推品）",
)
async def generate_followup_script(
    person_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
    payload: FollowupScriptRequest | None = None,
) -> dict[str, Any]:
    """结合完整档案、近期动态、人情往来与本次场景生成高情商跟进话术（严格 M4 零禁忌穿透）。"""
    req = payload or FollowupScriptRequest()
    return ok(
        await followup_script_service.generate_followup_scripts(
            session,
            person_id,
            style=req.style,
            scene=req.scene,
            context_hint=req.context_hint,
            use_llm=req.use_llm,
        )
    )


@router.post(
    "/{person_id}/followup-script/adopt",
    response_model=DataResponse[dict[str, Any]],
    dependencies=[Depends(require_csrf)],
    summary="记录跟进话术采纳/复制反馈",
)
async def adopt_followup_script(
    person_id: int,
    payload: FollowupScriptAdoptIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """零隐私记录多风格话术的复制与采纳遥测，供后续优化。"""
    return ok(
        await followup_script_service.record_followup_adoption(
            session,
            user_id=user.id,
            person_id=person_id,
            style=payload.style,
            action=payload.action,
            product_id=payload.product_id,
            edited=payload.edited,
        )
    )
