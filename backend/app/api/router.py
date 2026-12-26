"""API 路由汇总。新增模块只在这里挂一行，main.py 不动。"""

from fastapi import APIRouter

from app.api import (
    admin,
    admin_hub,
    admin_slo,
    assistant,
    auth,
    confirmations,
    conversation,
    events,
    export,
    extractions,
    facts,
    feedback,
    health,
    ingest,
    knowledge_base,
    ledger,
    memory_v2,
    metering,
    perception,
    persons,
    persons_batch,
    preferences,
    products,
    profile_fields,
    reminders,
    search,
    settings,
    sync,
    today,
    todo_templates,
    todos,
    trash_sample,
)

api_router = APIRouter(prefix="/api")

# 系统
api_router.include_router(health.router)

# 业务模块（按 07-后端设计 逐个加）
api_router.include_router(auth.router)
api_router.include_router(persons_batch.router)
api_router.include_router(persons.router)
api_router.include_router(products.router)
api_router.include_router(preferences.router)
api_router.include_router(profile_fields.router)
api_router.include_router(ingest.router)
api_router.include_router(conversation.router)
# 助理只读接口：给 Harness 侧车用，主流程不依赖
api_router.include_router(assistant.router)
api_router.include_router(confirmations.router)
api_router.include_router(extractions.router)
api_router.include_router(facts.router)
api_router.include_router(ledger.router)
api_router.include_router(events.router)
api_router.include_router(todos.router)
api_router.include_router(todo_templates.router)
api_router.include_router(reminders.router)
api_router.include_router(perception.router)
api_router.include_router(search.router)
api_router.include_router(today.router)
api_router.include_router(settings.router)
api_router.include_router(sync.router)
api_router.include_router(admin.router)
api_router.include_router(admin.overview_router)
api_router.include_router(admin_hub.router)
api_router.include_router(admin_slo.router)
api_router.include_router(metering.router)
api_router.include_router(memory_v2.router)
api_router.include_router(knowledge_base.router)
api_router.include_router(feedback.router)
api_router.include_router(export.router)
api_router.include_router(trash_sample.router)
