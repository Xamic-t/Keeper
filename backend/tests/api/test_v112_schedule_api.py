"""v1.1.2 日历×今日×待办统一与重复规则 API 集成测试。

覆盖：
  1. 创建/完成重复待办：保留已完成历史、幂等派生下一期（含 next_todo、COUNT/recur_end_on）
  2. 幂等重复勾选与 done->open->done 不产生重复下一期
  3. PATCH /api/todos/{id} scope="single" vs scope="all"（同步标题/规则/时间与日期偏移）
  4. /api/todo-templates 暴露 rrule & person_id，ensure_daily_template 按 rrule 过滤日期并复制字段
  5. PATCH /api/events/{id} 拖拽改期与重复事件 scope="single"|"all"，GET /api/events 带 rrule
  6. 跨用户 RLS 严格隔离（404 而非 403）
"""

import asyncio
from datetime import UTC, date, datetime

import httpx
from sqlalchemy import select

from app.models.todo import Todo
from app.models.todo_reminder import TodoReminder
from app.models.todo_template import TodoTemplate
from app.services import todo as todo_service
from app.services.person import create_person
from tests.conftest import Account, csrf_headers, login, new_client, rls_session


async def _make_person(user: Account, nickname: str) -> int:
    async with rls_session(user.id) as session:
        summary = await create_person(session, user.id, nickname=nickname, roles=["customer"])
        assert summary.person.id is not None
        return summary.person.id


async def test_recurring_todo_complete_spawns_next_and_is_idempotent(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    person_id = await _make_person(single_user, "重复待办王姐")
    csrf = await login(client, single_user)
    headers = csrf_headers(csrf)

    # 非法 rrule / due_time 拦截 400
    bad_rrule = await client.post(
        "/api/todos",
        json={"title": "坏规则", "rrule": "FREQ=HOURLY"},
        headers=headers,
    )
    assert bad_rrule.status_code == 400
    assert bad_rrule.json()["error"]["code"] == "VALIDATION_ERROR"

    bad_time = await client.post(
        "/api/todos",
        json={"title": "坏时间", "due_time": "25:00"},
        headers=headers,
    )
    assert bad_time.status_code == 400

    # 创建每月 31 号、COUNT=3、带 due_time 与 person_id 的重复待办
    created = await client.post(
        "/api/todos",
        json={
            "title": "月结对账",
            "due_date": "2026-01-31",
            "due_time": "19:30",
            "person_id": person_id,
            "rrule": "FREQ=MONTHLY;BYMONTHDAY=31;COUNT=3",
            "lunar": False,
            "recur_end_on": "2026-06-30",
        },
        headers=headers,
    )
    assert created.status_code == 201, created.text
    t1 = created.json()["data"]
    assert t1["rrule"] == "FREQ=MONTHLY;BYMONTHDAY=31;COUNT=3"
    assert t1["due_time"] == "19:30"
    assert t1["parent_todo_id"] is None

    # 完成第 1 期 -> 保留历史 + 派生第 2 期（2026-02-28 钳位）
    r1 = await client.patch(
        f"/api/todos/{t1['id']}",
        json={"status": "done"},
        headers=headers,
    )
    assert r1.status_code == 200, r1.text
    done1 = r1.json()["data"]
    assert done1["status"] == "done"
    assert done1["done_at"] is not None
    t2 = done1["next_todo"]
    assert t2 is not None
    assert t2["status"] == "open"
    assert t2["due_date"] == "2026-02-28"
    assert t2["due_time"] == "19:30"
    assert t2["parent_todo_id"] == t1["id"]
    assert t2["person_id"] == person_id
    assert t2["rrule"] == "FREQ=MONTHLY;BYMONTHDAY=31;COUNT=3"

    # 幂等再点一次完成第 1 期 -> 不重复派生
    r1_again = await client.patch(
        f"/api/todos/{t1['id']}",
        json={"status": "done"},
        headers=headers,
    )
    assert r1_again.status_code == 200
    assert r1_again.json()["data"]["next_todo"] is None

    # 撤销第 1 期再重新完成 -> 仍然幂等，不重复派生 2026-02-28
    await client.patch(f"/api/todos/{t1['id']}", json={"status": "open"}, headers=headers)
    r1_re = await client.patch(f"/api/todos/{t1['id']}", json={"status": "done"}, headers=headers)
    assert r1_re.status_code == 200
    assert r1_re.json()["data"]["next_todo"] is None

    # 完成第 2 期 -> 派生第 3 期（2026-03-31）
    r2 = await client.patch(f"/api/todos/{t2['id']}", json={"status": "done"}, headers=headers)
    assert r2.status_code == 200
    t3 = r2.json()["data"]["next_todo"]
    assert t3 is not None
    assert t3["due_date"] == "2026-03-31"
    assert t3["parent_todo_id"] == t1["id"]

    # 完成第 3 期 -> 达到 COUNT=3 上限，不再派生
    r3 = await client.patch(f"/api/todos/{t3['id']}", json={"status": "done"}, headers=headers)
    assert r3.status_code == 200
    assert r3.json()["data"]["next_todo"] is None

    # 查全部待办：严格 3 条历史记录（无重复）
    all_todos = (await client.get("/api/todos?status=all")).json()["data"]
    assert len(all_todos) == 3
    assert all(item["status"] == "done" for item in all_todos)


async def test_recurring_todo_scope_single_vs_all(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    csrf = await login(client, single_user)
    headers = csrf_headers(csrf)

    # 建根待办并完成第 1 期生成第 2 期，再手动加一条同系列 open 兄弟验证全系列同步
    created = await client.post(
        "/api/todos",
        json={
            "title": "每周回访",
            "due_date": "2026-06-01",
            "due_time": "10:00",
            "rrule": "FREQ=WEEKLY;BYDAY=MO",
        },
        headers=headers,
    )
    root = created.json()["data"]

    done_resp = await client.patch(
        f"/api/todos/{root['id']}", json={"status": "done"}, headers=headers
    )
    child1 = done_resp.json()["data"]["next_todo"]
    assert child1["due_date"] == "2026-06-08"

    async with rls_session(single_user.id) as session:
        child2 = await todo_service.create_todo(
            session,
            single_user.id,
            title="每周回访",
            due_date=date(2026, 6, 15),
            due_time="10:00",
            rrule="FREQ=WEEKLY;BYDAY=MO",
            parent_todo_id=root["id"],
        )
        child2_id = child2.id

    # scope="single"：只改 child1，不动 root 和 child2
    s_resp = await client.patch(
        f"/api/todos/{child1['id']}",
        json={"title": "仅改这一期", "due_time": "11:00", "scope": "single"},
        headers=headers,
    )
    assert s_resp.status_code == 200
    assert s_resp.json()["data"]["title"] == "仅改这一期"

    all_after_single = {
        item["id"]: item for item in (await client.get("/api/todos?status=all")).json()["data"]
    }
    assert all_after_single[root["id"]]["title"] == "每周回访"
    assert all_after_single[child2_id]["title"] == "每周回访"
    assert all_after_single[child2_id]["due_time"] == "10:00"

    # scope="all"：改 child1 的标题/时间/规则，并把 due_date 顺延 +2 天
    a_resp = await client.patch(
        f"/api/todos/{child1['id']}",
        json={
            "title": "全系列新标题",
            "due_time": "20:00",
            "rrule": "FREQ=WEEKLY;BYDAY=WE",
            "due_date": "2026-06-10",
            "scope": "all",
        },
        headers=headers,
    )
    assert a_resp.status_code == 200

    all_after_all = {
        item["id"]: item for item in (await client.get("/api/todos?status=all")).json()["data"]
    }
    # root（历史已完成）：绝不篡改，保持原样
    assert all_after_all[root["id"]]["title"] == "每周回访"
    assert all_after_all[root["id"]]["rrule"] == "FREQ=WEEKLY;BYDAY=MO"
    assert all_after_all[root["id"]]["due_time"] == "10:00"
    assert all_after_all[root["id"]]["due_date"] == "2026-06-01"
    # child2（open 兄弟）：元信息同步 + 日期偏移 +2 天（06-15 -> 06-17）
    assert all_after_all[child2_id]["title"] == "全系列新标题"
    assert all_after_all[child2_id]["rrule"] == "FREQ=WEEKLY;BYDAY=WE"
    assert all_after_all[child2_id]["due_time"] == "20:00"
    assert all_after_all[child2_id]["due_date"] == "2026-06-17"

    # 拖拽改期未显式传 rrule：BYDAY=WE 从周三 06-10 拖到周五 06-12，应自动同步为 BYDAY=FR
    drag_resp = await client.patch(
        f"/api/todos/{child1['id']}",
        json={"due_date": "2026-06-12", "scope": "all"},
        headers=headers,
    )
    assert drag_resp.status_code == 200
    assert drag_resp.json()["data"]["rrule"] == "FREQ=WEEKLY;BYDAY=FR"
    all_after_drag = {
        item["id"]: item for item in (await client.get("/api/todos?status=all")).json()["data"]
    }
    assert all_after_drag[child2_id]["rrule"] == "FREQ=WEEKLY;BYDAY=FR"
    assert all_after_drag[child2_id]["due_date"] == "2026-06-19"


async def test_todo_templates_rrule_filtering_and_person_copy(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    person_id = await _make_person(single_user, "大客户张总")
    csrf = await login(client, single_user)
    headers = csrf_headers(csrf)

    # 先停用默认播种的 3 条每日模板，隔离测试自定义周期模板
    seeded = (await client.get("/api/todo-templates")).json()["data"]
    assert all(item["rrule"] == "FREQ=DAILY" for item in seeded)
    for tpl in seeded:
        del_r = await client.delete(f"/api/todo-templates/{tpl['id']}", headers=headers)
        assert del_r.status_code == 204

    # 非法 rrule 拒绝 400
    bad_tpl = await client.post(
        "/api/todo-templates",
        json={"title": "非法周期", "rrule": "BAD_RRULE"},
        headers=headers,
    )
    assert bad_tpl.status_code == 400

    # 新建工作日模板（带 person_id）+ 周一专属模板
    t_wd = await client.post(
        "/api/todo-templates",
        json={
            "title": "工作日盘点",
            "rrule": "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR",
            "person_id": person_id,
        },
        headers=headers,
    )
    assert t_wd.status_code == 201, t_wd.text
    wd_data = t_wd.json()["data"]
    assert wd_data["rrule"] == "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"
    assert wd_data["person_id"] == person_id

    t_mon = await client.post(
        "/api/todo-templates",
        json={"title": "周一例会", "rrule": "FREQ=WEEKLY;BYDAY=MO"},
        headers=headers,
    )
    assert t_mon.status_code == 201

    # 周日 2026-06-07：两条都不命中 -> 生成 0 条
    async with rls_session(single_user.id) as session:
        sun_count = await todo_service.ensure_daily_template(
            session, single_user.id, date(2026, 6, 7)
        )
    assert sun_count == 0

    # 周一 2026-06-08：两条都命中 -> 生成 2 条并复制 rrule 与 person_id
    async with rls_session(single_user.id) as session:
        mon_count = await todo_service.ensure_daily_template(
            session, single_user.id, date(2026, 6, 8)
        )
    assert mon_count == 2

    # 周二 2026-06-09：仅工作日模板命中 -> 生成 1 条（同时验证多天不撞唯一约束）
    async with rls_session(single_user.id) as session:
        tue_count = await todo_service.ensure_daily_template(
            session, single_user.id, date(2026, 6, 9)
        )
    assert tue_count == 1

    todos = (await client.get("/api/todos?status=open")).json()["data"]
    assert len(todos) == 1
    assert todos[0]["title"] == "工作日盘点"
    assert todos[0]["person_id"] == person_id
    assert todos[0]["rrule"] == "FREQ=WEEKLY;BYDAY=MO,TU,WE,TH,FR"


async def test_event_reschedule_and_scope(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    csrf = await login(client, single_user)
    headers = csrf_headers(csrf)

    created = await client.post(
        "/api/events",
        json={
            "type": "custom",
            "title": "月度复盘会",
            "occurs_on": "2026-06-10",
            "rrule": "FREQ=MONTHLY",
        },
        headers=headers,
    )
    assert created.status_code == 201
    event_id = created.json()["data"]["id"]

    # GET /api/events 暴露 rrule
    listed = (await client.get("/api/events?from=2026-06-01&to=2026-06-30")).json()["data"]
    matched = [item for item in listed if item.get("event_id") == event_id]
    assert len(matched) == 1
    assert matched[0]["rrule"] == "FREQ=MONTHLY"

    # scope="single" 对重复日程显式拒绝（400），绝不制造重复副本
    bad_single = await client.patch(
        f"/api/events/{event_id}",
        json={"occurs_on": "2026-06-12", "scope": "single"},
        headers=headers,
    )
    assert bad_single.status_code == 400
    assert bad_single.json()["error"]["code"] == "VALIDATION_ERROR"
    listed_after_reject = (await client.get("/api/events?from=2026-06-01&to=2026-06-30")).json()[
        "data"
    ]
    assert [i["day"] for i in listed_after_reject if i.get("event_id") == event_id] == [
        "2026-06-10"
    ]

    # scope="all" 拖拽改期 -> 原地改整个系列锚点到 06-15
    shifted_resp = await client.patch(
        f"/api/events/{event_id}",
        json={"occurs_on": "2026-06-15", "scope": "all"},
        headers=headers,
    )
    assert shifted_resp.status_code == 200
    shifted = shifted_resp.json()["data"]
    assert shifted["id"] == event_id
    assert shifted["occurs_on"] == "2026-06-15"
    assert shifted["rrule"] == "FREQ=MONTHLY"


async def test_cross_user_rls_isolation_returns_404(two_users: tuple[Account, Account]) -> None:
    user_a, user_b = two_users

    async with new_client() as client_a, new_client() as client_b:
        csrf_a = await login(client_a, user_a)
        csrf_b = await login(client_b, user_b)
        headers_a = csrf_headers(csrf_a)
        headers_b = csrf_headers(csrf_b)

        todo_a = (
            await client_a.post(
                "/api/todos",
                json={
                    "title": "A的私密重复任务",
                    "due_date": "2026-07-01",
                    "rrule": "FREQ=WEEKLY;BYDAY=MO",
                    "due_time": "09:00",
                },
                headers=headers_a,
            )
        ).json()["data"]

        tpl_a = (
            await client_a.post(
                "/api/todo-templates",
                json={"title": "A的模板", "rrule": "FREQ=DAILY"},
                headers=headers_a,
            )
        ).json()["data"]

        event_a = (
            await client_a.post(
                "/api/events",
                json={"type": "custom", "title": "A的日程", "occurs_on": "2026-07-05"},
                headers=headers_a,
            )
        ).json()["data"]

        # B 看不到 A 的数据
        assert (await client_b.get("/api/todos?status=all")).json()["data"] == []

        # B 越权改/删全部返回 404（而非 403）
        r_todo = await client_b.patch(
            f"/api/todos/{todo_a['id']}",
            json={"status": "done", "scope": "all"},
            headers=headers_b,
        )
        assert r_todo.status_code == 404

        r_tpl = await client_b.patch(
            f"/api/todo-templates/{tpl_a['id']}",
            json={"title": "篡改"},
            headers=headers_b,
        )
        assert r_tpl.status_code == 404

        r_evt = await client_b.patch(
            f"/api/events/{event_a['id']}",
            json={"occurs_on": "2026-07-06", "scope": "all"},
            headers=headers_b,
        )
        assert r_evt.status_code == 404


# ── P0#1 / P0#2 / P1#4 / P1#6 / P2#7 regressions ───────────


async def test_concurrent_complete_spawns_single_next_todo(single_user: Account) -> None:
    """P0#1：两个并发事务同时完成同一重复待办，只能生成 1 条 next_todo 和 1 份提醒。"""
    async with rls_session(single_user.id) as session:
        todo = await todo_service.create_todo(
            session,
            single_user.id,
            title="并发双击测试",
            due_date=date(2030, 7, 1),
            rrule="FREQ=DAILY",
            remind_policy="once",
            remind_offsets=[0],
        )
        assert todo.id is not None
        todo_id = todo.id

    async def complete_once() -> int | None:
        async with rls_session(single_user.id) as session:
            _updated, nxt = await todo_service.update_todo_with_next(
                session, todo_id, {"status": "done"}
            )
            return nxt.id if nxt is not None else None

    first_next, second_next = await asyncio.gather(complete_once(), complete_once())
    spawned = [nid for nid in (first_next, second_next) if nid is not None]
    assert len(spawned) == 1

    async with rls_session(single_user.id) as session:
        rows = list(
            (
                await session.execute(
                    select(Todo).where((Todo.id == todo_id) | (Todo.parent_todo_id == todo_id))
                )
            )
            .scalars()
            .all()
        )
        assert len(rows) == 2
        next_reminders = list(
            (
                await session.execute(
                    select(TodoReminder).where(TodoReminder.todo_id == spawned[0])
                )
            )
            .scalars()
            .all()
        )
        assert len(next_reminders) == 1


async def test_events_rrule_blocks_dos_and_handles_until_z_and_clamping(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    """P0#2 & P2#7：拦截高频 RRULE DoS，正确展开 UNTIL=...Z 与 BYMONTHDAY=31 钳位。"""
    csrf = await login(client, single_user)
    headers = csrf_headers(csrf)

    for bad in ("FREQ=SECONDLY", "FREQ=MINUTELY", "FREQ=HOURLY", "FREQ=DAILY;COUNT=999999"):
        resp = await client.post(
            "/api/events",
            json={"type": "custom", "title": "DoS", "occurs_on": "2026-06-01", "rrule": bad},
            headers=headers,
        )
        assert resp.status_code == 400, f"{bad} should be rejected"
        assert resp.json()["error"]["code"] == "VALIDATION_ERROR"

    # UNTIL=...Z 不崩，且按日期截止
    ev_until = await client.post(
        "/api/events",
        json={
            "type": "custom",
            "title": "带Z截止日程",
            "occurs_on": "2026-06-01",
            "rrule": "FREQ=DAILY;UNTIL=20260603T235959Z",
        },
        headers=headers,
    )
    assert ev_until.status_code == 201, ev_until.text
    until_id = ev_until.json()["data"]["id"]
    assert ev_until.json()["data"]["rrule"] == "FREQ=DAILY;UNTIL=20260603"

    listed_until = (await client.get("/api/events?from=2026-06-01&to=2026-06-10")).json()["data"]
    assert [i["day"] for i in listed_until if i.get("event_id") == until_id] == [
        "2026-06-01",
        "2026-06-02",
        "2026-06-03",
    ]

    # BYMONTHDAY=31 在 2/4 月钳位到 28/30
    ev_m31 = await client.post(
        "/api/events",
        json={
            "type": "custom",
            "title": "月末结账",
            "occurs_on": "2026-01-31",
            "rrule": "FREQ=MONTHLY;BYMONTHDAY=31",
        },
        headers=headers,
    )
    assert ev_m31.status_code == 201
    m31_id = ev_m31.json()["data"]["id"]
    listed_m31 = (await client.get("/api/events?from=2026-01-01&to=2026-04-30")).json()["data"]
    assert [i["day"] for i in listed_m31 if i.get("event_id") == m31_id] == [
        "2026-01-31",
        "2026-02-28",
        "2026-03-31",
        "2026-04-30",
    ]


async def test_todo_series_monthly_no_bymonthday_no_drift_and_dangling_cleanup(
    client: httpx.AsyncClient, single_user: Account
) -> None:
    """P1#4 & P2#7：无 BYMONTHDAY 月重复不漂移；清/切 rrule 自动清理 lunar 与 recur_end_on。"""
    csrf = await login(client, single_user)
    headers = csrf_headers(csrf)

    c1 = await client.post(
        "/api/todos",
        json={"title": "月底汇报", "due_date": "2026-01-31", "rrule": "FREQ=MONTHLY"},
        headers=headers,
    )
    assert c1.status_code == 201
    t1 = c1.json()["data"]

    r1 = await client.patch(f"/api/todos/{t1['id']}", json={"status": "done"}, headers=headers)
    t2 = r1.json()["data"]["next_todo"]
    assert t2["due_date"] == "2026-02-28"

    r2 = await client.patch(f"/api/todos/{t2['id']}", json={"status": "done"}, headers=headers)
    t3 = r2.json()["data"]["next_todo"]
    assert t3["due_date"] == "2026-03-31"

    # P2#7：创建农历年重复 + 截止日 -> 切换为 MONTHLY 应清 lunar -> 清空 rrule 应清 recur_end_on
    cy = await client.post(
        "/api/todos",
        json={
            "title": "年检",
            "due_date": "2026-05-01",
            "rrule": "FREQ=YEARLY",
            "lunar": True,
            "recur_end_on": "2030-05-01",
        },
        headers=headers,
    )
    assert cy.status_code == 201
    ty = cy.json()["data"]
    assert ty["lunar"] is True
    assert ty["recur_end_on"] == "2030-05-01"

    pm = await client.patch(
        f"/api/todos/{ty['id']}", json={"rrule": "FREQ=MONTHLY"}, headers=headers
    )
    assert pm.status_code == 200
    assert pm.json()["data"]["lunar"] is False
    assert pm.json()["data"]["recur_end_on"] == "2030-05-01"

    pc = await client.patch(f"/api/todos/{ty['id']}", json={"rrule": None}, headers=headers)
    assert pc.status_code == 200
    assert pc.json()["data"]["rrule"] is None
    assert pc.json()["data"]["lunar"] is False
    assert pc.json()["data"]["recur_end_on"] is None


async def test_ensure_daily_template_uses_local_tz_for_created_at_anchor(
    single_user: Account,
) -> None:
    """P1#6：北京时间凌晨 02:00（UTC 前一天 18:00）建的 INTERVAL=2 模板，当天（day 0）必须命中。"""
    async with rls_session(single_user.id) as session:
        tpl = TodoTemplate(
            user_id=single_user.id,
            title="隔日凌晨巡检",
            rrule="FREQ=DAILY;INTERVAL=2",
            position=0,
            is_active=True,
            # UTC 2026-06-09 18:00 == Asia/Shanghai 2026-06-10 02:00
            created_at=datetime(2026, 6, 9, 18, 0, tzinfo=UTC),
        )
        session.add(tpl)
        await session.commit()

        created = await todo_service.ensure_daily_template(
            session, single_user.id, date(2026, 6, 10)
        )
    assert created == 1
