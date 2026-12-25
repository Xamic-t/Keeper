"""v1.1.6 API 端到端测试：评测飞轮接口权限与闭环 + 双风格跟进话术与跨租户 RLS 隔离。"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import delete

from app.db import SessionLocal, scoped_session
from app.models.eval_platform import EvalCase
from app.models.log import ExtractionLog
from app.models.person import Person
from app.models.product import Product
from app.models.relationship import Relationship
from app.services import vision
from tests.conftest import create_user, csrf_headers, delete_users, login, new_client


@pytest.mark.asyncio
async def test_eval_flywheel_endpoints_owner_only_and_promote_flow() -> None:
    member = create_user("flm", role="member")
    owner = create_user("flo", role="owner")
    src_cat = f"src_{uuid.uuid4().hex[:6]}"
    dst_cat = f"dst_{uuid.uuid4().hex[:6]}"
    created_case_ids: list[int] = []
    try:
        async with scoped_session(member.id) as session:
            session.add(
                ExtractionLog(
                    user_id=member.id,
                    model_name="deepseek-flash",
                    prompt_version="v8",
                    user_action="edit",
                    user_edits={
                        "counts": {"edited": 3},
                        "category_diffs": [
                            {"from": src_cat, "to": dst_cat},
                            {"from": src_cat, "to": dst_cat},
                            {"from": src_cat, "to": dst_cat},
                        ],
                    },
                    created_at=datetime.now(UTC),
                )
            )
            await session.commit()

        # 普通用户访问管理端飞轮接口必须 403
        async with new_client() as cm:
            m_csrf = await login(cm, member)
            r_get = await cm.get("/api/admin/hub/eval-candidates")
            assert r_get.status_code == 403
            r_post = await cm.post(
                "/api/admin/hub/eval-candidates/promote",
                json={
                    "candidate_key": "FLY-CAT-0000",
                    "pattern_key": f"category:{src_cat}->{dst_cat}",
                    "kind": "category_drift",
                },
                headers=csrf_headers(m_csrf),
            )
            assert r_post.status_code == 403

        # Owner 查看聚类候选并一键升格
        async with new_client() as co:
            o_csrf = await login(co, owner)
            resp = await co.get("/api/admin/hub/eval-candidates?days=7&min_count=2")
            assert resp.status_code == 200, resp.text
            body = resp.json()["data"]
            cand = next(
                (
                    c
                    for c in body["pending_eval_candidates"]
                    if c["pattern_key"] == f"category:{src_cat}->{dst_cat}"
                ),
                None,
            )
            assert cand is not None
            assert cand["occurrence_count"] == 3
            assert cand["status"] == "pending"

            promote_resp = await co.post(
                "/api/admin/hub/eval-candidates/promote",
                json={
                    "candidate_key": cand["candidate_key"],
                    "pattern_key": cand["pattern_key"],
                    "kind": cand["kind"],
                    "from_value": cand["from_value"],
                    "to_value": cand["to_value"],
                    "occurrence_count": cand["occurrence_count"],
                    "prompt_versions": cand["prompt_versions"],
                    "suite": "extract",
                },
                headers=csrf_headers(o_csrf),
            )
            assert promote_resp.status_code == 201, promote_resp.text
            pdata = promote_resp.json()["data"]
            assert pdata["promoted"] is True
            assert pdata["created"] is True
            created_case_ids.append(pdata["case_id"])

            # 再次查询应体现 promoted 状态
            resp2 = await co.get("/api/admin/hub/eval-candidates?days=7&min_count=2")
            assert resp2.status_code == 200
            cand2 = next(
                c
                for c in resp2.json()["data"]["pending_eval_candidates"]
                if c["candidate_key"] == cand["candidate_key"]
            )
            assert cand2["status"] == "promoted"
            assert cand2["promoted_case_id"] == pdata["case_id"]
    finally:
        delete_users(member.id, owner.id)
        if created_case_ids:
            async with SessionLocal() as clean_sess:
                await clean_sess.execute(delete(EvalCase).where(EvalCase.id.in_(created_case_ids)))
                await clean_sess.commit()


@pytest.mark.asyncio
async def test_followup_script_api_dual_style_and_rls_isolation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    user_a = create_user("fua")
    user_b = create_user("fub")
    monkeypatch.setattr(vision, "_providers", lambda: [])
    try:
        async with scoped_session(user_a.id) as session:
            person = Person(
                user_id=user_a.id,
                nickname="赵总",
                persona_tags=["企业老板"],
                status="confirmed",
            )
            session.add(person)
            await session.flush()
            assert person.id is not None
            person_id = person.id

            session.add(
                Relationship(
                    user_id=user_a.id,
                    person_id=person_id,
                    roles=["customer"],
                    taboo=["花生过敏"],
                )
            )
            session.add_all(
                [
                    Product(
                        user_id=user_a.id,
                        name="香脆花生酥",
                        category="糕点",
                        price_min=Decimal("68.00"),
                        status="active",
                        avoid_taboos=["含花生"],
                    ),
                    Product(
                        user_id=user_a.id,
                        name="明前龙井礼盒",
                        category="茶饮",
                        price_min=Decimal("320.00"),
                        status="active",
                        selling_points="春茶清香，适合商务待客",
                    ),
                ]
            )
            await session.commit()

        # User A 正常生成双风格话术并采纳
        async with new_client() as ca:
            csrf_a = await login(ca, user_a)
            gen_resp = await ca.post(
                f"/api/persons/{person_id}/followup-script",
                json={"style": "both", "use_llm": False},
                headers=csrf_headers(csrf_a),
            )
            assert gen_resp.status_code == 200, gen_resp.text
            data = gen_resp.json()["data"]
            assert data["person_id"] == person_id
            assert data["scripts"]["warm"]["taboo_checked"] is True
            assert data["scripts"]["recommend"]["taboo_checked"] is True
            assert data["scripts"]["recommend"]["recommended_product"]["name"] == "明前龙井礼盒"
            assert "花生" not in data["scripts"]["warm"]["text"]
            assert "花生" not in data["scripts"]["recommend"]["text"]

            adopt_resp = await ca.post(
                f"/api/persons/{person_id}/followup-script/adopt",
                json={
                    "style": "recommend",
                    "action": "adopt",
                    "product_id": data["scripts"]["recommend"]["recommended_product"]["id"],
                    "edited": False,
                },
                headers=csrf_headers(csrf_a),
            )
            assert adopt_resp.status_code == 200, adopt_resp.text
            assert adopt_resp.json()["data"]["recorded"] is True

        # User B 跨租户访问必须 404（RLS 严格隔离）
        async with new_client() as cb:
            csrf_b = await login(cb, user_b)
            cross_gen = await cb.post(
                f"/api/persons/{person_id}/followup-script",
                json={"style": "both"},
                headers=csrf_headers(csrf_b),
            )
            assert cross_gen.status_code == 404
            assert cross_gen.json()["error"]["code"] == "NOT_FOUND"

            cross_adopt = await cb.post(
                f"/api/persons/{person_id}/followup-script/adopt",
                json={"style": "warm", "action": "copy"},
                headers=csrf_headers(csrf_b),
            )
            assert cross_adopt.status_code == 404
            assert cross_adopt.json()["error"]["code"] == "NOT_FOUND"
    finally:
        delete_users(user_a.id, user_b.id)
