"""Architecture 的可执行约束。

这些测试不测业务，只防“代码慢慢偏离 ARCHITECTURE”：
  · api/ 不许直接访问数据库
  · services/ 不许 import fastapi
  · models/ 不许写查询
  · 路由函数不超过 30 行
"""

import ast
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]
API = ROOT / "app" / "api"
SERVICES = ROOT / "app" / "services"
MODELS = ROOT / "app" / "models"

DB_CALLS = {
    "get",
    "execute",
    "add",
    "delete",
    "commit",
    "refresh",
    "flush",
}
ROUTE_METHODS = {"get", "post", "patch", "put", "delete"}


def _python_files(folder: pathlib.Path) -> list[pathlib.Path]:
    return sorted(folder.glob("*.py"))


@pytest.mark.parametrize("path", _python_files(API), ids=lambda p: p.name)
def test_api_does_not_access_database(path: pathlib.Path) -> None:
    """api/ 只解析参数、调 service；直接 session 操作算违规。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Attribute):
            continue
        owner = node.func.value
        if isinstance(owner, ast.Name) and owner.id in {"session", "probe"}:
            assert node.func.attr not in DB_CALLS, (
                f"{path}:{node.lineno} 直接调 session.{node.func.attr}"
            )
        if isinstance(owner, ast.Name) and owner.id == "select":
            pytest.fail(f"{path}:{node.lineno} 直接写 select()")


@pytest.mark.parametrize("path", _python_files(SERVICES), ids=lambda p: p.name)
def test_services_do_not_import_fastapi(path: pathlib.Path) -> None:
    """services/ 必须能脱离 HTTP 单测。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            assert not (node.module or "").startswith("fastapi"), f"{path}:{node.lineno}"
        if isinstance(node, ast.Import):
            assert all(alias.name != "fastapi" for alias in node.names), f"{path}:{node.lineno}"


@pytest.mark.parametrize("path", _python_files(MODELS), ids=lambda p: p.name)
def test_models_do_not_query(path: pathlib.Path) -> None:
    """models/ 只定义表。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            assert node.func.id != "select", f"{path}:{node.lineno} 出现 select()"


@pytest.mark.parametrize("path", _python_files(API), ids=lambda p: p.name)
def test_route_functions_under_30_lines(path: pathlib.Path) -> None:
    """ARCHITECTURE 11.2：路由函数超过 30 行说明业务逻辑塞进来了。"""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in ast.walk(tree):
        if not isinstance(node, ast.AsyncFunctionDef | ast.FunctionDef):
            continue
        is_route = any(
            isinstance(d, ast.Call)
            and isinstance(d.func, ast.Attribute)
            and d.func.attr in ROUTE_METHODS
            for d in node.decorator_list
        )
        if not is_route:
            continue
        length = (node.end_lineno or node.lineno) - node.lineno + 1
        assert length <= 30, f"{path}:{node.lineno} {node.name} 有 {length} 行（上限 30）"


# ── v3.6 D-22：RLS 登记实现只有一处 ─────────────────────────────


def test_rls_registration_only_in_db_module() -> None:
    """`session.info["rls_user_id"] = ...` 只许出现在 `app/db.py`。

    以前 8 个文件各写一遍，漏一处就会在跑到那条路径时报
    `invalid input syntax for type bigint: ""`，而且很难定位。
    现在统一走 `db.scoped_session(user_id)`；这条断言防止有人 再 手写一遍。
    （历史遗留：注释里提到这个 key 不算违规，只禁**赋值**。）
    """
    offenders: list[str] = []
    for path in sorted((ROOT / "app").rglob("*.py")):
        if path.name == "db.py" and path.parent.name == "app":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Assign):
                continue
            for target in node.targets:
                # session.info["rls_user_id"] = ...
                if (
                    isinstance(target, ast.Subscript)
                    and isinstance(target.value, ast.Attribute)
                    and target.value.attr == "info"
                    and isinstance(target.slice, ast.Constant)
                    and target.slice.value == "rls_user_id"
                ):
                    offenders.append(f"{path.relative_to(ROOT)}:{node.lineno}")

    assert not offenders, (
        "RLS 登记只许在 app/db.py::scoped_session 里做；"
        f"以下位置自己写了赋值：{offenders}"
    )


def test_scoped_session_is_the_single_entrypoint() -> None:
    """确认唯一入口还在，且被至少 5 个调用点使用（防止被当成死代码删掉）。"""
    source = (ROOT / "app" / "db.py").read_text(encoding="utf-8")
    assert "async def scoped_session" in source
    uses = 0
    for path in sorted((ROOT / "app").rglob("*.py")):
        if path == ROOT / "app" / "db.py":
            continue
        if "scoped_session(" in path.read_text(encoding="utf-8"):
            uses += 1
    assert uses >= 5, f"scoped_session 调用点只有 {uses} 个，可能漏改了"
