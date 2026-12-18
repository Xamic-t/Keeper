"""Day 9 定向测试：老客名单 Excel/CSV 批量导入（预览查重 + 人工确认落库 + RLS）与开箱引导。"""

import pytest
from sqlalchemy import func, select

from app.models.person import Person
from app.models.relationship import Relationship
from app.services import person as person_service
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


@pytest.mark.asyncio
async def test_person_import_template_preview_and_confirm_with_dedup(
    single_user: Account,
) -> None:
    """模板下载 → CSV 预览查重（零写库）→ 人工确认（新建 + 合并补全 + 跳过）。"""
    async with rls_session(single_user.id) as session:
        existing = await person_service.create_person(
            session,
            single_user.id,
            nickname="王姐",
            roles=["customer"],
            aliases=["王女士"],
            note="原有备注",
            circle="core",
        )
        existing_id = existing.person.id or 0

    csv_content = (
        "称呼,别名,圈层,角色,生日,禁忌,送礼预算,备注\n"
        "王姐,王总,核心圈,经销商,1985-08-15,酒精过敏,300-600,新增补充备注\n"
        "李总,老李,核心圈,决策人,农历八月十五,控糖,800-1500,年底采购\n"
        "小陈,,泛客池,客户,05-20,,200,直播间咨询\n"
        "小陈,,泛客池,客户,,,100,表内重复行\n"
    ).encode("utf-8-sig")

    async with new_client() as http:
        csrf = await login(http, single_user)

        # 1. 下载模板
        tpl = await http.get("/api/persons/import/template")
        assert tpl.status_code == 200
        assert "spreadsheetml" in tpl.headers["content-type"]
        assert tpl.content[:2] == b"PK"

        # 2. 上传预览与查重（严禁直接写库）
        prev = await http.post(
            "/api/persons/import/preview",
            files={"file": ("customers.csv", csv_content, "text/csv")},
            headers=csrf_headers(csrf),
        )
        assert prev.status_code == 200, prev.text
        pdata = prev.json()["data"]
        assert pdata["total_rows"] == 4
        assert pdata["duplicate_count"] == 2  # 王姐命中已有 + 第二条小陈表内重复

        items = pdata["items"]
        assert items[0]["nickname"] == "王姐"
        assert items[0]["matched_person_id"] == existing_id
        assert items[0]["default_action"] == "merge"

        assert items[1]["nickname"] == "李总"
        assert items[1]["birthday_type"] == "lunar"
        assert items[1]["birthday_lunar"] == {"month": 8, "day": 15, "is_leap": False}
        assert items[1]["default_action"] == "create"

        assert items[2]["nickname"] == "小陈"
        assert items[2]["circle"] == "pool"
        assert items[3]["default_action"] == "skip"

        # 确认预览阶段确实未写入新联系人
        async with rls_session(single_user.id) as session:
            cnt = (await session.execute(select(func.count()).select_from(Person))).scalar_one()
            assert cnt == 1

        # 3. 人工审核确认落库
        confirm_payload = {
            "items": [
                {
                    "action": row["default_action"],
                    "nickname": row["nickname"],
                    "aliases": row["aliases"],
                    "circle": row["circle"],
                    "roles": row["roles"],
                    "birthday_type": row["birthday_type"],
                    "birthday_solar": row["birthday_solar"],
                    "birthday_lunar": row["birthday_lunar"],
                    "taboo": row["taboo"],
                    "gift_budget_min": row["gift_budget_min"],
                    "gift_budget_max": row["gift_budget_max"],
                    "note": row["note"],
                    "matched_person_id": row["matched_person_id"],
                }
                for row in items
            ]
        }
        conf = await http.post(
            "/api/persons/import/confirm",
            json=confirm_payload,
            headers=csrf_headers(csrf),
        )
        assert conf.status_code == 200, conf.text
        cdata = conf.json()["data"]
        assert cdata["created"] == 2
        assert cdata["merged"] == 1
        assert cdata["skipped"] == 1

    # 4. 校验合并补全结果（不破坏原数据）
    async with rls_session(single_user.id) as session:
        p_wang = await session.get(Person, existing_id)
        assert p_wang is not None
        assert set(p_wang.aliases or []) >= {"王女士", "王总"}
        assert "原有备注" in (p_wang.note or "")
        assert "新增补充备注" in (p_wang.note or "")
        rel_wang = (
            await session.execute(select(Relationship).where(Relationship.person_id == existing_id))
        ).scalar_one()
        assert set(rel_wang.roles) >= {"customer", "dealer"}
        assert "酒精过敏" in (rel_wang.taboo or [])
        assert rel_wang.birthday_type == "solar"


@pytest.mark.asyncio
async def test_person_import_rls_and_today_onboarding_auto_hide(
    two_users: tuple[Account, Account],
) -> None:
    """跨租户 merge 被 RLS 静默跳过，且 0 联系人开箱引导在入档后自动隐身。"""
    user_a, user_b = two_users

    async with rls_session(user_a.id) as sa:
        pa = await person_service.create_person(
            sa, user_a.id, nickname="机密老客", roles=["customer"]
        )
        pa_id = pa.person.id or 0

    async with new_client() as hb:
        csrf_b = await login(hb, user_b)

        # 新账号 0 联系人：今日页返回 onboarding.show = True
        t1 = await hb.get("/api/today")
        assert t1.status_code == 200
        assert t1.json()["data"]["onboarding"]["show"] is True
        assert t1.json()["data"]["onboarding"]["confirmed_persons"] == 0

        # B 尝试传 A 的 person_id 合并 → RLS 不可见，安全跳过不越权改 A
        bad_merge = await hb.post(
            "/api/persons/import/confirm",
            json={
                "items": [
                    {
                        "action": "merge",
                        "nickname": "机密老客",
                        "matched_person_id": pa_id,
                        "note": "越权写入",
                    }
                ]
            },
            headers=csrf_headers(csrf_b),
        )
        assert bad_merge.status_code == 200
        assert bad_merge.json()["data"]["merged"] == 0
        assert bad_merge.json()["data"]["skipped"] == 1

        # B 正常导入 1 位联系人后，今日页 onboarding.show 自动变 False
        ok_imp = await hb.post(
            "/api/persons/import/confirm",
            json={"items": [{"action": "create", "nickname": "我的首位客户", "circle": "core"}]},
            headers=csrf_headers(csrf_b),
        )
        assert ok_imp.status_code == 200
        assert ok_imp.json()["data"]["created"] == 1

        t2 = await hb.get("/api/today")
        assert t2.status_code == 200
        assert t2.json()["data"]["onboarding"]["show"] is False
        assert t2.json()["data"]["onboarding"]["confirmed_persons"] == 1

    # A 的联系人未被篡改
    async with rls_session(user_a.id) as sa:
        pa_after = await sa.get(Person, pa_id)
        assert pa_after is not None
        assert pa_after.note is None
