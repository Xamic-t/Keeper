"""所有表定义。Alembic 的 env.py 会 import 这个包来发现全部表。

新增表必须在这里导出，否则 autogenerate 会漏掉。
"""

from app.models.agent_run import AgentRun
from app.models.audit import AdminAuditLog
from app.models.chat import ChatMessage
from app.models.data_hub import SupportAccessGrant, TelemetryDailyRollup
from app.models.eval_platform import (
    EvalBadCaseReport,
    EvalCase,
    EvalCaseResult,
    EvalDataset,
    EvalRun,
)
from app.models.event import Event, Reminder
from app.models.fact import Fact, Tag
from app.models.input import ChatSegment, RawInput
from app.models.invite import InviteCode
from app.models.job import BackgroundJob
from app.models.knowledge_base import KnowledgeChunk, KnowledgeDoc
from app.models.ledger import Ledger
from app.models.log import ExtractionLog
from app.models.memory_v2 import EpisodicMemory, PersonRelation
from app.models.metering import UsageLedger
from app.models.notification import NotificationChannel
from app.models.perception import PerceptionState
from app.models.person import Person
from app.models.person_tag import PersonTag
from app.models.preference import CatalogChunk, InferredPreference
from app.models.product import Product
from app.models.profile_field import ProfileField
from app.models.quota import AiUsageDaily, TenantQuota
from app.models.rate_limit import RateLimitBucket
from app.models.relationship import Relationship
from app.models.sync_device import SyncDevice
from app.models.temperature import TemperatureSnapshot
from app.models.todo import Todo
from app.models.todo_reminder import TodoReminder
from app.models.todo_template import TodoTemplate
from app.models.user import User
from app.models.vector import VectorChunk

__all__ = [
    "AdminAuditLog",
    "AgentRun",
    "AiUsageDaily",
    "BackgroundJob",
    "CatalogChunk",
    "ChatMessage",
    "ChatSegment",
    "EpisodicMemory",
    "EvalBadCaseReport",
    "EvalCase",
    "EvalCaseResult",
    "EvalDataset",
    "EvalRun",
    "Event",
    "ExtractionLog",
    "Fact",
    "InferredPreference",
    "InviteCode",
    "KnowledgeChunk",
    "KnowledgeDoc",
    "Ledger",
    "NotificationChannel",
    "PerceptionState",
    "Person",
    "PersonRelation",
    "PersonTag",
    "Product",
    "ProfileField",
    "RateLimitBucket",
    "RawInput",
    "Relationship",
    "SupportAccessGrant",
    "SyncDevice",
    "TelemetryDailyRollup",
    "TemperatureSnapshot",
    "Reminder",
    "Tag",
    "TenantQuota",
    "Todo",
    "TodoReminder",
    "TodoTemplate",
    "UsageLedger",
    "User",
    "VectorChunk",
]
