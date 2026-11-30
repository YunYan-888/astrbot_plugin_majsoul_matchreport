"""QQ 官方机器人适配的自测脚本（不联网）。

用法：把 AstrBot 的目录加进 sys.path 后运行，
    python tools/selftest_qq_official.py

会检查：
1. 播报文本清洗（URL -> 牌谱ID）、超长分段、群标识判定、被动回复截断
2. 群成员列表接口的翻页 / 角色解析 / 无权限降级 / 缓存
"""

import ast
import asyncio
import importlib.util
import re
import sys
from pathlib import Path

PLUGIN_DIR = Path(__file__).resolve().parent.parent
MAIN_PY = PLUGIN_DIR / "main.py"
SRC = MAIN_PY.read_text(encoding="utf-8")
TREE = ast.parse(SRC)


def get_func(scope, name):
    for node in ast.walk(scope):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name == name:
            return node
    raise SystemExit(f"missing {name}")


def test_text_helpers():
    ns = {"re": re, "List": list, "Any": object, "Optional": object}
    exec(compile(ast.Module(body=[get_func(TREE, "extract_paipu_id")], type_ignores=[]), "<x>", "exec"), ns)
    cls = next(n for n in ast.walk(TREE) if isinstance(n, ast.ClassDef) and n.name == "MajsoulMonitorPlugin")
    body = [get_func(cls, name) for name in ("_is_qq_official_group", "_strip_urls_for_qq", "_split_text")]
    body.append(
        ast.Assign(
            targets=[ast.Name(id="QQ_OFFICIAL_PLATFORM_NAMES", ctx=ast.Store())],
            value=ast.Constant(value=("qq_official", "qq_official_webhook")),
        )
    )
    fake = ast.Module(body=[ast.ClassDef(name="T", bases=[], keywords=[], body=body, decorator_list=[])], type_ignores=[])
    ast.fix_missing_locations(fake)
    exec(compile(fake, "<x>", "exec"), ns)
    T = ns["T"]

    msg = (
        "🀄 【雀魂对局播报】\n"
        "玩家：云上归雁（雀圣一 638/1400）\n"
        "牌谱：https://game.maj-soul.com/1/?paipu=251028-abcdefgh-ijklm\n"
    )
    clean = T._strip_urls_for_qq(msg)
    assert "http" not in clean, clean
    assert "牌谱ID：251028-abcdefgh-ijklm" in clean, clean

    mixed = "看这个 https://example.com/a?b=1 和 牌谱：https://game.maj-soul.com/1/?paipu=251028-abcdefgh-ijklm 谢谢"
    clean2 = T._strip_urls_for_qq(mixed)
    assert "http" not in clean2 and "（链接已省略）" in clean2, clean2
    assert "牌谱ID：251028-abcdefgh-ijklm" in clean2

    long_text = "\n".join(f"第{i}行" + "x" * 100 for i in range(40))
    chunks = T._split_text(long_text, 500)
    assert all(len(c) <= 500 for c in chunks)
    assert "".join(chunks) == long_text
    assert T._split_text("", 500) == []
    assert T._split_text("a" * 1200, 500)[0] == "a" * 500

    check = T()._is_qq_official_group
    assert check("123456") is False
    assert check("A1B2C3D4E5F60718293A4B5C6D7E8F90") is True
    assert check("qq_official:GroupMessage:ABC") is False

    body2 = [get_func(cls, name) for name in ("_strip_urls_for_qq", "_split_text", "_official_reply_text")]
    body2.append(ast.parse("def _is_qq_official_event(self, event):\n    return True\n").body[0])
    body2.append(ast.parse("def _qq_official_text_limit(self):\n    return 300\n").body[0])
    fake2 = ast.Module(body=[ast.ClassDef(name="T2", bases=[], keywords=[], body=body2, decorator_list=[])], type_ignores=[])
    ast.fix_missing_locations(fake2)
    exec(compile(fake2, "<x>", "exec"), ns)
    reply = ns["T2"]()._official_reply_text(None, "https://a.b/c\n" + "\n".join(f"行{i}" for i in range(200)))
    assert "http" not in reply and len(reply) <= 300 and "已截断" in reply
    print("[1/4] 文本清洗 / 分段 / 标识判定 / 回复截断 OK")


class FakeHttp:
    """假装成 botpy 的 BotHttp，按顺序吐出预设的响应。"""

    def __init__(self, pages):
        self.pages = pages
        self.calls = []

    async def request(self, route, **kwargs):
        self.calls.append((route.method, route.path, kwargs.get("params")))
        index = min(len(self.calls) - 1, len(self.pages) - 1)
        return self.pages[index]


class FakeHttpRaising(FakeHttp):
    """每次请求都抛异常，模拟 botpy 在非 2xx 响应时的行为（只有 message 文本）。"""

    def __init__(self, message):
        super().__init__([])
        self.message = message

    async def request(self, route, **kwargs):
        self.calls.append((route.method, route.path, kwargs.get("params")))
        raise RuntimeError(self.message)


def page(members, cursor):
    return {"members": members, "next_cursor": cursor}


def member(openid, role):
    return {"member_openid": openid, "member_role": role, "username": "测试"}


def load_plugin():
    """把 main.py 当包导入，返回模块对象（需要 AstrBot 可导入）。"""
    sys.path.insert(0, str(PLUGIN_DIR.parent))
    spec = importlib.util.spec_from_file_location(
        "astrbot_plugin_majsoul_matchreport.selftest", MAIN_PY, submodule_search_locations=[str(PLUGIN_DIR)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


async def test_member_roles():
    Cls = load_plugin().MajsoulMonitorPlugin

    def make(http):
        obj = Cls.__new__(Cls)
        obj._qq_official_platform = lambda: object()
        Cls._qq_official_http = staticmethod(lambda platform: http)
        return obj

    # 翻页 + 角色解析 + 缓存
    http = FakeHttp([
        page([member("A" * 32, "owner"), member("B" * 32, "member")], "c1"),
        page([member("C" * 32, "admin"), member("D" * 32, "member")], ""),
    ])
    obj = make(http)
    assert await obj._qq_official_owner_admins("G" * 32) == ("A" * 32, {"C" * 32})
    assert len(http.calls) == 2 and http.calls[1][2] == {"cursor": "c1"}
    assert await obj._qq_official_owner_admins("G" * 32) == ("A" * 32, {"C" * 32})
    assert len(http.calls) == 2, "命中缓存时不该再请求"

    # 无权限（11253）：返回空并负缓存，不反复打接口
    http2 = FakeHttp([{"code": 11253, "message": "应用无接口访问权限"}])
    obj2 = make(http2)
    assert await obj2._qq_official_owner_admins("H" * 32) == ("", set())
    assert await obj2._qq_official_owner_admins("H" * 32) == ("", set())
    assert len(http2.calls) == 1

    # 空群 / 末页
    obj3 = make(FakeHttp([page([], "")]))
    assert await obj3._qq_official_owner_admins("I" * 32) == ("", set())

    # 翻页上限
    pages = [page([member("Z" * 32, "member")], f"c{i}") for i in range(1, Cls._QQ_OFFICIAL_MEMBER_MAX_PAGES + 5)]
    http4 = FakeHttp(pages)
    await make(http4)._qq_official_owner_admins("J" * 32)
    assert len(http4.calls) == Cls._QQ_OFFICIAL_MEMBER_MAX_PAGES, len(http4.calls)

    # 服务端重复返回同一个游标时立即停止
    http5 = FakeHttp([page([member("Z" * 32, "member")], "same")])
    await make(http5)._qq_official_owner_admins("K" * 32)
    assert len(http5.calls) == 2, len(http5.calls)
    print("[2/4] 群成员列表翻页 / 角色解析 / 降级 / 缓存 OK")


async def test_switch_permission():
    """官方群全员可用四个播报开关；OneBot 群仍然只认群主/管理员。"""
    Cls = load_plugin().MajsoulMonitorPlugin

    class Ev:
        def get_group_id(self):
            return "G" * 32

    def make(official, admin_calls):
        obj = Cls.__new__(Cls)
        obj.config = {}
        obj._broadcast_cmd_names = lambda: {"three": "三麻播报"}
        async def fake_log_usage(*args, **kwargs):
            return None

        obj._log_command_usage = fake_log_usage
        obj._ensure_group_name = fake_log_usage
        obj._reply = lambda event, text: ("reply", text)
        obj._is_qq_official_event = lambda event: official
        obj._group_setting = lambda gid, kind: False
        obj._set_group_setting = lambda gid, kind, enabled: True

        async def fake_is_admin(event):
            admin_calls.append(event)
            return False

        obj._is_admin = fake_is_admin
        return obj

    calls = []
    official = make(True, calls)
    out = [item async for item in official._handle_broadcast_switch(Ev(), "three", "开")]
    assert calls == [], "官方群不该再走群主/管理员判断"
    assert out and "已开启" in out[0][1], out

    calls.clear()
    onebot = make(False, calls)
    out2 = [item async for item in onebot._handle_broadcast_switch(Ev(), "three", "开")]
    assert len(calls) == 1, "OneBot 群仍要判断权限"
    assert out2 and "没有权限" in out2[0][1], out2
    print("[3/4] 播报开关权限：官方群全员放行 / OneBot 仍受限 OK")


async def test_group_alive():
    """按群聊页的「还在不在群里」判定：bot_state 成功=在、明确报错=已退出、无权限=未知。"""
    module = load_plugin()
    Cls = module.MajsoulMonitorPlugin

    # 群归属都算当前实例，省掉真实平台上下文
    module.instance_for_group = lambda gid: "qq_official_1"
    module.active_instance_id = lambda: "qq_official_1"

    def make(http, gids):
        obj = Cls.__new__(Cls)
        obj._group_alive_cache = {}
        obj._group_names = {}
        obj._group_name_fail = {}
        obj._group_settings = {}
        obj.monitored = {}
        obj._monitored_group_ids = lambda: list(gids)
        platform = object()
        obj._find_platform = lambda platform_id="": platform
        obj._qq_official_platform = lambda: platform
        obj._platform_meta = lambda p: ("qq_official", "qq_official_1")
        obj._group_display_name = lambda gid: "群" + gid[:4]
        Cls._qq_official_http = staticmethod(lambda p: http)
        return obj

    # 1) 拿到群内状态 => 还在群里
    alive = make(FakeHttp([{"member_openid": "B" * 32, "member_role": "member"}]), ["A" * 32])
    got = await alive._group_alive_map(force=True)
    assert got["A" * 32]["left"] is False, got

    # 2) 明确报「不在群」 => 已退出
    left = make(FakeHttpRaising("机器人不在群内"), ["A" * 32])
    got2 = await left._group_alive_map(force=True)
    assert got2["A" * 32]["left"] is True, got2

    # 3) 11253 无接口权限 => 未知，不误标
    unknown = make(FakeHttpRaising("应用无接口访问权限"), ["A" * 32])
    got3 = await unknown._group_alive_map(force=False)
    assert got3["A" * 32]["left"] is None, got3

    # 4) 缓存命中时不再请求
    cached = make(FakeHttpRaising("机器人不在群内"), ["A" * 32])
    await cached._group_alive_map(force=True)
    calls = len(cached._group_alive_cache)
    await cached._group_alive_map(force=False)
    assert calls == 1 and len(cached._group_alive_cache) == 1

    # 5) 写日志前补群名：没有缓存就查一次接口，查到后落缓存、不再重复请求
    module.save_group_names = lambda data: None
    http_name = FakeHttp([{"group_name": "测试群", "group_openid": "L" * 32}])
    named = make(http_name, [])
    assert await named._ensure_group_name(group_id="L" * 32) == "测试群"
    assert named._group_names["L" * 32]["name"] == "测试群"
    before = len(http_name.calls)
    assert await named._ensure_group_name(group_id="L" * 32) == "测试群"
    assert len(http_name.calls) == before, "命中缓存不该再请求接口"

    # 6) 查不到群名时记负数缓存，10 分钟内不再打接口
    http_fail = FakeHttpRaising("请求的资源不存在(用户/群已注销)")
    failed = make(http_fail, [])
    assert await failed._ensure_group_name(group_id="M" * 32) == ""
    calls_fail = len(http_fail.calls)
    assert await failed._ensure_group_name(group_id="M" * 32) == ""
    assert len(http_fail.calls) == calls_fail, "失败后 10 分钟内不该重试"

    # 7) 错误文本分类器
    assert Cls._qq_official_left_error("应用无接口访问权限") is False
    assert Cls._qq_official_left_error("11253") is False
    assert Cls._qq_official_left_error("bot is not in group") is True
    # 群已解散 / openid 失效：也算不在群里（页面会标红，用户可以据此清掉这个群）
    assert Cls._qq_official_left_error("请求的资源不存在(用户/群已注销)") is True
    assert Cls._qq_official_left_error("网络连接超时") is None
    print("[4/4] 群存活判定：bot_state / 已退出 / 无权限未知 / 缓存 OK")


if __name__ == "__main__":
    test_text_helpers()
    asyncio.run(test_member_roles())
    asyncio.run(test_switch_permission())
    asyncio.run(test_group_alive())
    print("ALL SELFTESTS OK")
