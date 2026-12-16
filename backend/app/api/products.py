"""产品库与 Excel 批量导入路由（Batch M3，specs/13-products.md）。

路由只接参数、调 service、包响应，每个函数 ≤ 30 行且绝不直接碰 session。
"""

import json
from datetime import datetime
from decimal import Decimal
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, Query, Response, UploadFile, status
from pydantic import BaseModel, Field, PlainSerializer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import AppError, ErrorCode
from app.core.response import DataResponse, ok
from app.deps import CurrentUser, get_current_user, get_session, require_csrf
from app.models.product import Product
from app.services import product as product_service
from app.services import product_import as import_service

router = APIRouter(prefix="/products", tags=["products"])

ProductStatus = Literal["active", "seasonal", "archived"]
Money = Annotated[
    Decimal,
    PlainSerializer(lambda value: f"{value:.2f}", return_type=str, when_used="json"),
]


class ProductCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    category: str = Field(default="未分类", max_length=50)
    price_min: Decimal | None = Field(default=None, ge=0)
    price_max: Decimal | None = Field(default=None, ge=0)
    status: ProductStatus = "active"
    selling_points: str | None = Field(default=None, max_length=2000)
    scene_tags: list[str] = Field(default_factory=list)
    target_audience: str | None = Field(default=None, max_length=300)
    avoid_taboos: list[str] = Field(default_factory=list)


class ProductUpdateIn(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=100)
    category: str | None = Field(default=None, max_length=50)
    price_min: Decimal | None = Field(default=None, ge=0)
    price_max: Decimal | None = Field(default=None, ge=0)
    status: ProductStatus | None = None
    selling_points: str | None = Field(default=None, max_length=2000)
    scene_tags: list[str] | None = None
    target_audience: str | None = Field(default=None, max_length=300)
    avoid_taboos: list[str] | None = None


class ProductOut(BaseModel):
    id: int
    name: str
    category: str
    price_min: Money | None = None
    price_max: Money | None = None
    price_label: str | None = None
    status: str
    selling_points: str | None = None
    scene_tags: list[str] = Field(default_factory=list)
    target_audience: str | None = None
    avoid_taboos: list[str] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime


class ProductsMeta(BaseModel):
    total: int
    active_count: int


class ProductsListResponse(BaseModel):
    data: list[ProductOut]
    meta: ProductsMeta


class ImportPreviewOut(BaseModel):
    headers: list[str]
    sample_rows: list[list[str]]
    total_rows: int
    suggested_mapping: dict[str, str | None]


class StagedProductOut(BaseModel):
    id: int
    name: str
    category: str
    price_min: Money | None = None
    price_max: Money | None = None
    status: str
    selling_points: str | None = None
    scene_tags: list[str] = Field(default_factory=list)
    target_audience: str | None = None
    avoid_taboos: list[str] = Field(default_factory=list)
    conflict_product_id: int | None = None
    conflict_name: str | None = None


class ImportStageOut(BaseModel):
    batch_id: str
    ai_degraded: bool
    items: list[StagedProductOut]


class ImportDecisionIn(BaseModel):
    pending_id: int
    action: Literal["confirm", "overwrite", "skip"] = "confirm"
    name: str | None = Field(default=None, min_length=1, max_length=100)
    category: str | None = Field(default=None, max_length=50)
    price_min: Decimal | None = Field(default=None, ge=0)
    price_max: Decimal | None = Field(default=None, ge=0)
    status: ProductStatus | None = None
    selling_points: str | None = Field(default=None, max_length=2000)
    scene_tags: list[str] | None = None
    target_audience: str | None = Field(default=None, max_length=300)
    avoid_taboos: list[str] | None = None


class ImportConfirmIn(BaseModel):
    decisions: list[ImportDecisionIn] = Field(default_factory=list)


class ImportConfirmOut(BaseModel):
    created: int
    updated: int
    skipped: int


def _product_out(item: Product) -> ProductOut:
    return ProductOut(
        id=item.id or 0,
        name=item.name,
        category=item.category,
        price_min=item.price_min,
        price_max=item.price_max,
        price_label=product_service.format_price_label(item.price_min, item.price_max),
        status=item.status,
        selling_points=item.selling_points,
        scene_tags=list(item.scene_tags or []),
        target_audience=item.target_audience,
        avoid_taboos=list(item.avoid_taboos or []),
        created_at=item.created_at,
        updated_at=item.updated_at,
    )


@router.get("", response_model=ProductsListResponse, summary="产品列表（含空库自隐计数）")
async def list_products(
    session: Annotated[AsyncSession, Depends(get_session)],
    status_filter: Annotated[
        Literal["active", "seasonal", "archived"] | None, Query(alias="status")
    ] = None,
    category: Annotated[str | None, Query(max_length=50)] = None,
    q: Annotated[str | None, Query(max_length=100)] = None,
) -> dict[str, Any]:
    """查询自有商品列表，meta.active_count 供前端判定空库自隐。"""
    items = await product_service.list_products(
        session, status=status_filter, category=category, q=q
    )
    active_count = await product_service.count_active_products(session)
    return ok(
        [_product_out(item) for item in items],
        meta={"total": len(items), "active_count": active_count},
    )


@router.post(
    "",
    response_model=DataResponse[ProductOut],
    status_code=status.HTTP_201_CREATED,
    summary="手动新建单品",
    dependencies=[Depends(require_csrf)],
)
async def create_product(
    payload: ProductCreateIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """手动新建商品直接生效并构建检索向量。"""
    created = await product_service.create_product(
        session, user.id, **payload.model_dump()
    )
    return ok(_product_out(created))


@router.get("/import/template", summary="下载标准 Excel 导入模板")
async def download_import_template(
    _user: Annotated[CurrentUser, Depends(get_current_user)],
) -> Response:
    """返回 3 行示例的标准 .xlsx 模板文件。"""
    data = import_service.build_template_xlsx()
    return Response(
        content=data,
        media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        headers={"Content-Disposition": 'attachment; filename="keeper-products-template.xlsx"'},
    )


@router.post(
    "/import/preview",
    response_model=DataResponse[ImportPreviewOut],
    summary="预览 Excel/CSV 并猜测列映射",
    dependencies=[Depends(require_csrf)],
)
async def preview_import(
    _user: Annotated[CurrentUser, Depends(get_current_user)],
    file: Annotated[UploadFile, File(description=".xlsx 或 .csv，≤5MB，≤500 行")],
) -> dict[str, Any]:
    """读取表头和前 5 行样本，自动建议列映射。"""
    content = await file.read(import_service.MAX_IMPORT_BYTES + 1)
    preview = import_service.preview_import(file.filename, content)
    return ok(
        ImportPreviewOut(
            headers=preview.headers,
            sample_rows=preview.sample_rows,
            total_rows=preview.total_rows,
            suggested_mapping=preview.suggested_mapping,
        )
    )


def _parse_mapping_json(raw: str) -> dict[str, str | None]:
    try:
        mapping = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise AppError(ErrorCode.VALIDATION_ERROR, "列映射 JSON 格式不对", status_code=400) from exc
    if not isinstance(mapping, dict):
        raise AppError(ErrorCode.VALIDATION_ERROR, "列映射必须是对象", status_code=400)
    return mapping


def _stage_to_out(staged: import_service.ImportStageResult) -> ImportStageOut:
    return ImportStageOut(
        batch_id=staged.batch_id,
        ai_degraded=staged.ai_degraded,
        items=[
            StagedProductOut(
                id=item.id,
                name=item.name,
                category=item.category,
                price_min=item.price_min,
                price_max=item.price_max,
                status=item.status,
                selling_points=item.selling_points,
                scene_tags=item.scene_tags,
                target_audience=item.target_audience,
                avoid_taboos=item.avoid_taboos,
                conflict_product_id=item.conflict_product_id,
                conflict_name=item.conflict_name,
            )
            for item in staged.items
        ],
    )


@router.post(
    "/import/parse",
    response_model=DataResponse[ImportStageOut],
    summary="解析全表并暂存待确认",
    dependencies=[Depends(require_csrf)],
)
async def parse_import(
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
    file: Annotated[UploadFile, File(description=".xlsx 或 .csv")],
    mapping_json: Annotated[str, Form(description="列映射 JSON")],
    ai_enrich: Annotated[bool, Form()] = True,
) -> dict[str, Any]:
    """解析全表 + 可选 AI 补全，全部暂存为 pending 等人工审核。"""
    mapping = _parse_mapping_json(mapping_json)
    content = await file.read(import_service.MAX_IMPORT_BYTES + 1)
    staged = await import_service.parse_and_stage_import(
        session,
        user.id,
        filename=file.filename,
        content=content,
        mapping=mapping,
        ai_enrich=ai_enrich,
    )
    return ok(_stage_to_out(staged))


@router.get(
    "/import/{batch_id}",
    response_model=DataResponse[ImportStageOut],
    summary="按批次号回查待确认暂存商品",
)
async def get_import_batch(
    batch_id: str,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """回查对话或导入向导暂存的 pending 商品，供「产品」页直接打开审核抽屉。"""
    staged = await import_service.get_staged_import_batch(session, batch_id)
    return ok(_stage_to_out(staged))


@router.post(
    "/import/{batch_id}/confirm",
    response_model=DataResponse[ImportConfirmOut],
    summary="人工审核确认导入批次",
    dependencies=[Depends(require_csrf)],
)
async def confirm_import(
    batch_id: str,
    payload: ImportConfirmIn,
    user: Annotated[CurrentUser, Depends(get_current_user)],
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """确认所选商品入库（支持重名覆盖或跳过）并批量构建检索向量。"""
    decisions = [item.model_dump(exclude_unset=True) for item in payload.decisions]
    res = await import_service.confirm_import_batch(session, user.id, batch_id, decisions)
    return ok(ImportConfirmOut(created=res.created, updated=res.updated, skipped=res.skipped))


@router.patch(
    "/{product_id}",
    response_model=DataResponse[ProductOut],
    summary="修改商品或切换状态",
    dependencies=[Depends(require_csrf)],
)
async def update_product(
    product_id: int,
    payload: ProductUpdateIn,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> dict[str, Any]:
    """修改单品任意字段或 1 秒上下架，语义字段变动自动刷新向量。"""
    updated = await product_service.update_product(
        session, product_id, payload.model_dump(exclude_unset=True)
    )
    return ok(_product_out(updated))


@router.delete(
    "/{product_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="删除单品",
    dependencies=[Depends(require_csrf)],
)
async def delete_product(
    product_id: int,
    session: Annotated[AsyncSession, Depends(get_session)],
) -> Response:
    """删除商品（越权返回 404）。"""
    await product_service.delete_product(session, product_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
