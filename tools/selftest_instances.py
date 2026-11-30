r"""按平台实例分目录存储的自测：拆分保存 / 合并加载 / 老数据迁移 / 归属表。

运行（需要 AstrBot 运行时）：
    $env:PYTHONPATH="D:\App\AstrBot\backend\app"
    D:\App\AstrBot\backend\python\python.exe tools\selftest_instances.py
"""

import importlib.util
import json
import shutil
import sys
import traceback
from pathlib import Path

PKG_DIR = Path(__file__).resolve().parent.parent
# 用插件目录下的临时目录：系统临时目录在部分环境里不可写
TMP_ROOT = PKG_DIR / "_selftest_tmp"


def load_plugin_module():
    spec = importlib.util.spec_from_file_location(
        "majsoul_selftest_pkg",
        PKG_DIR / "main.py",
        submodule_search_locations=[str(PKG_DIR)],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def read_json(path: Path):
    if not path.exists():
        return None
    return json.loads(path.read_text(encoding="utf-8-sig") or "{}")


def write_json(path: Path, data) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def _tmp_dir(name: str) -> Path:
    path = TMP_ROOT / name
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)
    return path


def run() -> None:
    m = load_plugin_module()
    checks = []

    def check(name, cond, extra=""):
        checks.append((name, bool(cond), extra))
        if not cond:
            print(f"  [FAIL] {name} {extra}")

    # ── 1. 拆分保存 / 合并加载 ──
    if True:
        base = _tmp_dir("split")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()
        m.set_instance_context(
            "botA", "onebot1",
            {"onebot1": "OneBot", "botA": "QQ官方机器人 A", "botB": "QQ官方机器人 B"},
        )
        m.bind_group_instance("111", "onebot1")
        m.bind_group_instance("OPENID_A", "botA")
        m.bind_group_instance("OPENID_B", "botB")

        data = {
            "alice": {"account_id": 1, "group_ids": ["111"]},
            "bob": {"account_id": 2, "group_ids": ["OPENID_A", "OPENID_B"]},
        }
        m.save_monitored(data)
        onebot_players = read_json(base / "instances" / "default_onebot" / "players.json")
        bot_a_players = read_json(base / "instances" / "botA" / "players.json")
        bot_b_players = read_json(base / "instances" / "botB" / "players.json")
        check("alice 落在 OneBot 目录", "alice" in (onebot_players or {}) and "bob" not in (onebot_players or {}))
        check("bob 在 A 机器人目录里只有 A 的群",
              (bot_a_players or {}).get("bob", {}).get("group_ids") == ["OPENID_A"],
              bot_a_players)
        check("bob 在 B 机器人目录里只有 B 的群",
              (bot_b_players or {}).get("bob", {}).get("group_ids") == ["OPENID_B"],
              bot_b_players)

        merged = m.load_monitored()
        check("加载时合并成一条 bob", sorted(merged.get("bob", {}).get("group_ids") or [])
              == ["OPENID_A", "OPENID_B"], merged.get("bob"))
        check("加载时有 alice", "alice" in merged)

        # 归属表落盘
        owners = read_json(base / "majsoul_matchreport_group_instances.json") or {}
        check("群归属表已保存", owners.get("OPENID_A") == "botA" and owners.get("111") == "onebot1", owners)

        # 群播报开关也按实例拆
        m.save_group_settings({"111": {"three": 1}, "OPENID_A": {"east": 0}})
        check("群设置分实例保存",
              read_json(base / "instances" / "default_onebot" / "group_settings.json") == {"111": {"three": 1}},
              read_json(base / "instances" / "default_onebot" / "group_settings.json"))
        check("群设置能合回来", set(m.load_group_settings().keys()) == {"111", "OPENID_A"},
              m.load_group_settings())

        # 列表只显示当前实例的群
        active = m.active_instance_id()
        check("active 是 botA", active == "botA", active)
        visible = [g for g in merged["bob"]["group_ids"]
                   if (m.instance_for_group(g) or active) == active]
        check("按 botA 看 bob 只剩 A 的群", visible == ["OPENID_A"], visible)

        # 切换实例后重新加载再保存：别的机器人的数据不能被覆盖
        m.set_instance_context("botB", "onebot1", {"onebot1": "OneBot", "botA": "A", "botB": "B"})
        merged2 = m.load_monitored()
        merged2["carol"] = {"account_id": 3, "group_ids": ["OPENID_B"]}
        m.save_monitored(merged2)
        bot_a_after = read_json(base / "instances" / "botA" / "players.json")
        check("切换实例保存后 A 的数据还在",
              (bot_a_after or {}).get("bob", {}).get("group_ids") == ["OPENID_A"], bot_a_after)
        check("切换实例保存后 alice 还在 OneBot 目录",
              "alice" in (read_json(base / "instances" / "default_onebot" / "players.json") or {}))

    # ── 2. 老数据迁移 ──
    if True:
        base = _tmp_dir("migrate")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()
        m.set_instance_context("botA", "", {"botA": "QQ官方机器人 A"})
        (base / m.DATA_FILE).write_text(json.dumps({
            "old_player": {"account_id": 9, "group_ids": ["555"]},
        }, ensure_ascii=False), encoding="utf-8")
        (base / m.GROUP_SETTINGS_FILE).write_text(json.dumps({"555": {"three": 1}}), encoding="utf-8")
        (base / m.GROUP_NAMES_FILE).write_text(json.dumps({"555": {"name": "老群"}}, ensure_ascii=False),
                                               encoding="utf-8")

        migrated = m.load_monitored()
        check("老数据迁移后能读到", "old_player" in migrated, migrated)
        check("迁移后建了 instances 目录", (base / "instances").exists())
        disp = m._GROUP_INSTANCE.get("555")
        check("老群归属登记了", bool(disp), m._GROUP_INSTANCE)
        check("迁移后群名还在", m.load_group_names().get("555", {}).get("name") == "老群",
              m.load_group_names())

    # ── 3. default 兜底目录的收编（用户后来才选定机器人） ──
    if True:
        base = _tmp_dir("default_move")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()
        # 一开始没有平台实例可选，数据落到 default
        m.set_instance_context("", "", {})
        m.bind_group_instance("OPENID_D", "default")
        m.save_monitored({"dave": {"account_id": 4, "group_ids": ["OPENID_D"]}})
        m.save_group_names({"OPENID_D": {"name": "兜底群"}})
        check("无实例时数据落 default 目录",
              "dave" in (read_json(base / "instances" / "default" / "players.json") or {}))

        # 用户终于在设置里选了 QQ 官方机器人 A
        m.set_instance_context("botA", "", {"botA": "QQ官方机器人 A"})
        moved = m.load_monitored()
        m._migrate_default_instance("botA")
        check("default 的数据搬到 botA",
              "dave" in (read_json(base / "instances" / "botA" / "players.json") or {}))
        check("搬完后群归属跟着改成 botA", m._GROUP_INSTANCE.get("OPENID_D") == "botA", m._GROUP_INSTANCE)
        active = m.active_instance_id()
        visible = [g for g in moved["dave"]["group_ids"] if (m.instance_for_group(g) or active) == active]
        check("搬完后列表里能看到这个群", visible == ["OPENID_D"], visible)
        check("搬完后群名还在", m.load_group_names().get("OPENID_D", {}).get("name") == "兜底群",
              m.load_group_names())

        # 配置被外部重置时还能靠备份记住选的实例
        m.save_active_instance_pref("botA")
        check("当前实例备份可读回", m.load_active_instance_pref() == "botA", m.load_active_instance_pref())

    # ── 4. 设置里的「平台实例」下拉：停用的机器人也要能选 ──
    if True:
        base = _tmp_dir("platform_choices")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()

        class FakeMeta:
            def __init__(self, name, pid):
                self.name, self.id = name, pid

        class FakePlatform:
            def __init__(self, name, pid, cfg=None):
                self._name, self._pid, self.config = name, pid, cfg or {}

            def meta(self):
                return FakeMeta(self._name, self._pid)

        class FakeContext:
            def __init__(self, platform_cfg):
                self._platform_cfg = platform_cfg

            def get_config(self):
                return {"platform": self._platform_cfg}

        class Dummy:
            QQ_OFFICIAL_PLATFORM_NAMES = m.MajsoulMonitorPlugin.QQ_OFFICIAL_PLATFORM_NAMES
            _platform_label = staticmethod(m.MajsoulMonitorPlugin._platform_label)
            _platform_meta = staticmethod(m.MajsoulMonitorPlugin._platform_meta)
            _configured_platforms = m.MajsoulMonitorPlugin._configured_platforms
            _onebot_shared_id = m.MajsoulMonitorPlugin._onebot_shared_id
            _platform_choices = m.MajsoulMonitorPlugin._platform_choices
            _active_instance_id = m.MajsoulMonitorPlugin._active_instance_id

            def __init__(self, cfg_list, live):
                self.context = FakeContext(cfg_list)
                self.config = {}
                self._live = live

            def _platform_insts(self):
                return list(self._live)

        cfg_list = [
            {"id": "default_600000123", "type": "qq_official", "enable": False, "appid": "600000123"},
            {"id": "live_bot", "type": "qq_official", "enable": True, "appid": "888888"},
            {"id": "onebot_x", "type": "aiocqhttp", "enable": True},
            {"id": "webchat_1", "type": "webchat", "enable": True},
        ]
        live = [
            FakePlatform("qq_official", "live_bot", {"appid": "888888"}),
            FakePlatform("aiocqhttp", "onebot_x"),
            FakePlatform("webchat", "webchat_1"),
        ]
        dummy = Dummy(cfg_list, live)
        choices = dummy._platform_choices()
        labels = {c["id"]: c["label"] for c in choices}
        check("停用的机器人在下拉里且标注未启用",
              labels.get("default_600000123", "").endswith("（未启用）"), labels)
        check("运行中的机器人正常显示", labels.get("live_bot") == "QQ官方机器人 888888", labels)
        check("OneBot 只写 OneBot", labels.get("onebot_x") == "OneBot", labels)
        check("webchat 之类不进下拉", "webchat_1" not in labels, labels)
        check("有 OneBot 时优先用 OneBot",
              dummy._active_instance_id(choices) == "onebot_x", dummy._active_instance_id(choices))
        no_onebot = Dummy([c for c in cfg_list if c["type"] != "aiocqhttp"],
                          [p for p in live if p._name != "aiocqhttp"])
        check("没有 OneBot 时用第一个官方机器人",
              no_onebot._active_instance_id(no_onebot._platform_choices()) == "live_bot",
              [c["id"] for c in no_onebot._platform_choices()])

        # 只剩停用机器人时，也把它当成当前实例（数据跟着它走）
        only_off = Dummy([cfg_list[0]], [])
        only_choices = only_off._platform_choices()
        check("只有停用机器人时也能选中",
              only_off._active_instance_id(only_choices) == "default_600000123", only_choices)

    # ── 5. 老版本留在根目录的群名缓存要能补进来 ──
    if True:
        base = _tmp_dir("legacy_names")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()
        m.set_instance_context("botA", "", {"botA": "QQ官方机器人 A"})
        m.bind_group_instance("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "botA")
        m.save_group_names({"AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA": {"name": "新群", "at": 1}})
        # 模拟老版本：根目录还有一份群名缓存，里面有个按实例拆分时漏掉的群
        legacy = base / m.GROUP_NAMES_FILE
        legacy.write_text(
            json.dumps({"BCDEF0123456789ABCDEF0123456789A": {"name": "老群", "at": 2}}, ensure_ascii=False),
            encoding="utf-8",
        )
        names = m.load_group_names()
        check("实例目录里的群名还在", names.get("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", {}).get("name") == "新群", names)
        check("根目录老群名补进来了", names.get("BCDEF0123456789ABCDEF0123456789A", {}).get("name") == "老群", names)

        # 日志文本里的群号 / openid 换成群名
        class Dummy2:
            _group_names = names
            _LOG_GROUP_ID_RE = m.MajsoulMonitorPlugin._LOG_GROUP_ID_RE
            _log_group_names = m.MajsoulMonitorPlugin._log_group_names

        dummy2 = Dummy2()
        text = dummy2._log_group_names("删除本群监控 | 群 BCDEF0123456789ABCDEF0123456789A：删除 1 个玩家（某人）")
        check("日志里的 openid 换成群名", "BCDEF0123456789ABCDEF0123456789A" not in text and "老群" in text, text)

    # ── 6. 轮询只针对当前机器人：别的机器人的群不参与 ──
    if True:
        base = _tmp_dir("active_targets")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()
        m.set_instance_context("botA", "onebot_x", {"botA": "QQ官方机器人 A", "onebot_x": "OneBot"})
        m.bind_group_instance("123456789", "onebot_x")
        m.bind_group_instance("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "botA")

        entry_both = {
            "nickname": "双群玩家",
            "account_id": 111,
            "group_ids": ["123456789", "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"],
        }
        entry_onebot = {"nickname": "只有OneBot", "account_id": 222, "group_ids": ["123456789"]}

        class FakePlugin:
            monitored = {"双群玩家": entry_both, "只有OneBot": entry_onebot}

            def _group_expired(self, entry, gid, now=0):
                return False

            def _monitor_expired(self, info, now=0):
                return False

            def _plugin_active(self):
                return True

            _monitored_groups = m.MajsoulMonitorPlugin._monitored_groups
            _monitor_targets = m.MajsoulMonitorPlugin._monitor_targets

        fake = FakePlugin()
        groups = fake._monitored_groups(entry_both)
        check("只保留当前机器人的群", groups == ["AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"], groups)
        targets = [t["nickname"] for t in fake._monitor_targets()]
        check("只轮询当前机器人有群的玩家", targets == ["双群玩家"], targets)

        m.set_instance_context("onebot_x", "onebot_x", {"botA": "QQ官方机器人 A", "onebot_x": "OneBot"})
        groups2 = fake._monitored_groups(entry_both)
        check("切回 OneBot 后只保留数字群", groups2 == ["123456789"], groups2)
        targets2 = sorted(t["nickname"] for t in fake._monitor_targets())
        check("切回后两个人都在轮询列表", targets2 == ["双群玩家", "只有OneBot"], targets2)

    # ── 7. 补群名：别的机器人的群不问、失败过的群不反复问 ──
    if True:
        import asyncio

        base = _tmp_dir("name_sync")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()
        m.set_instance_context("botA", "", {"botA": "QQ官方机器人 A"})
        m.bind_group_instance("AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA", "botA")
        m.bind_group_instance("BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB", "botB")

        calls = []

        class FakePlatform:
            def get_client(self):
                return None

        class FakePM:
            platform_insts = [FakePlatform()]

        class FakeCtx:
            platform_manager = FakePM()

        class Dummy3:
            QQ_OFFICIAL_PLATFORM_NAMES = m.MajsoulMonitorPlugin.QQ_OFFICIAL_PLATFORM_NAMES
            _group_names_synced_at = 0.0
            monitored = {
                "p1": {
                    "group_ids": [
                        "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA",
                        "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB",
                    ]
                }
            }
            _group_names = {}
            group_settings = {}
            _group_alive_cache = {}
            _group_name_fail = {}
            context = FakeCtx()

            _is_qq_official_group = m.MajsoulMonitorPlugin._is_qq_official_group
            _qq_official_left_error = m.MajsoulMonitorPlugin._qq_official_left_error
            _sync_group_names = m.MajsoulMonitorPlugin._sync_group_names

            def _platform_meta(self, platform):
                return "qq_official", "botA"

            async def _qq_official_group_info_ex(self, platform, group_id):
                calls.append(group_id)
                return {}, "请求的资源不存在(用户/群已注销)"

        dummy3 = Dummy3()

        async def run_sync():
            dummy3._group_names_synced_at = 0.0
            await dummy3._sync_group_names(force=True)

        asyncio.run(run_sync())
        check("只查属于本机器人的群", calls == ["AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"], calls)
        check("查失败的群记进失败缓存",
              "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA" in dummy3._group_name_fail, dummy3._group_name_fail)

        asyncio.run(run_sync())
        check("失败过的群不再反复查", calls == ["AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"], calls)

    # ── 8. 多个 OneBot 连接共用一套数据 ──
    if True:
        base = _tmp_dir("onebot_shared")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()

        class FakeMeta8:
            def __init__(self, name, pid):
                self.name, self.id = name, pid

        class FakePlatform8:
            def __init__(self, name, pid, cfg=None):
                self._name, self._pid, self.config = name, pid, cfg or {}

            def meta(self):
                return FakeMeta8(self._name, self._pid)

        class FakeCtx8:
            def __init__(self, cfg):
                self._cfg = cfg

            def get_config(self):
                return {"platform": self._cfg}

        class FakeEvent8:
            def __init__(self, name, pid, gid):
                self.platform_meta = FakeMeta8(name, pid)
                self._gid = gid

            def get_group_id(self):
                return self._gid

            def get_platform_id(self):
                return self.platform_meta.id

        class DummyBot8:
            QQ_OFFICIAL_PLATFORM_NAMES = m.MajsoulMonitorPlugin.QQ_OFFICIAL_PLATFORM_NAMES
            _platform_label = staticmethod(m.MajsoulMonitorPlugin._platform_label)
            _platform_meta = staticmethod(m.MajsoulMonitorPlugin._platform_meta)
            _raw_platform_id = staticmethod(m.MajsoulMonitorPlugin._raw_platform_id)
            _configured_platforms = m.MajsoulMonitorPlugin._configured_platforms
            _onebot_shared_id = m.MajsoulMonitorPlugin._onebot_shared_id
            _platform_choices = m.MajsoulMonitorPlugin._platform_choices
            _event_instance_id = m.MajsoulMonitorPlugin._event_instance_id
            _find_platform = m.MajsoulMonitorPlugin._find_platform
            _bind_event_group = m.MajsoulMonitorPlugin._bind_event_group
            _session_for_group = m.MajsoulMonitorPlugin._session_for_group

            def __init__(self, cfg, live):
                self.context = FakeCtx8(cfg)
                self.config = {}
                self._live = live
                self._group_event_pid = {}

            def _platform_insts(self):
                return list(self._live)

        live8 = [FakePlatform8("aiocqhttp", "onebot_a"), FakePlatform8("aiocqhttp", "onebot_b")]
        cfg8 = [{"id": "onebot_a", "type": "aiocqhttp"}, {"id": "onebot_b", "type": "aiocqhttp"}]
        bot8 = DummyBot8(cfg8, live8)
        m.set_instance_context("onebot_a", "onebot_a", {"onebot_a": "OneBot", "onebot_b": "OneBot"})

        choices8 = bot8._platform_choices()
        check("多个 OneBot 只占一个下拉选项", [c["id"] for c in choices8] == ["onebot_a"], choices8)
        check("第二个 OneBot 的消息也记到共用那套",
              bot8._event_instance_id(FakeEvent8("aiocqhttp", "onebot_b", "123456")) == "onebot_a")

        bot8._bind_event_group(FakeEvent8("aiocqhttp", "onebot_b", "123456"))
        check("群归属记到 OneBot 共用实例",
              m.instance_for_group("123456") == "onebot_a", m.instance_for_group("123456"))
        check("记住这个群是哪个连接收到的", bot8._group_event_pid.get("123456") == "onebot_b",
              bot8._group_event_pid)

        session8, official8 = bot8._session_for_group("123456")
        check("播报优先从收到消息的那个连接发",
              session8 == "onebot_b:GroupMessage:123456" and official8 is False, session8)

    # ── 9. 实例目录名：OneBot 固定 default_onebot，其它机器人保持原 id ──
    if True:
        base = _tmp_dir("dirname")
        m._plugin_data_dir = lambda: base
        m.set_instance_context("一姬", "一姬", {"一姬": "OneBot", "default_700000001": "QQ官方机器人 X"})

        check("OneBot 的目录名是 default_onebot", m._safe_dir_name("一姬") == "default_onebot",
              m._safe_dir_name("一姬"))
        check("官方机器人目录名保持原 id", m._safe_dir_name("default_700000001") == "default_700000001")
        check("中文名的官方机器人也用原名", m._safe_dir_name("小号") == "小号", m._safe_dir_name("小号"))
        check("非法字符会被替换", m._safe_dir_name("a/b") == "a_b", m._safe_dir_name("a/b"))

        m._GROUP_INSTANCE.clear()
        m.bind_group_instance("123456", "一姬")
        m.save_monitored({"alice": {"account_id": 1, "group_ids": ["123456"]}})
        check("OneBot 数据真的落在 default_onebot 目录",
              (base / "instances" / "default_onebot" / "players.json").exists(),
              sorted(p.name for p in (base / "instances").iterdir()))

    # ── 10. 唯一性：只有选中的已启用实例能收发消息 ──
    if True:
        base = _tmp_dir("gate")
        m._plugin_data_dir = lambda: base
        m._GROUP_INSTANCE.clear()

        class FakeMetaG:
            def __init__(self, name, pid):
                self.name, self.id = name, pid

        class FakePlatformG:
            def __init__(self, name, pid):
                self._name, self._pid = name, pid
                self.config = {}

            def meta(self):
                return FakeMetaG(self._name, self._pid)

        class FakeCtxG:
            def __init__(self, cfgs):
                self._cfgs = cfgs

            def get_config(self):
                return {"platform": self._cfgs}

        class FakeEventG:
            def __init__(self, name, pid, gid="OPENID_G"):
                self.platform_meta = FakeMetaG(name, pid)
                self._gid = gid

            def get_group_id(self):
                return self._gid

            def get_platform_id(self):
                return self.platform_meta.id

        class DummyBotG:
            QQ_OFFICIAL_PLATFORM_NAMES = m.MajsoulMonitorPlugin.QQ_OFFICIAL_PLATFORM_NAMES
            _platform_label = staticmethod(m.MajsoulMonitorPlugin._platform_label)
            _platform_meta = staticmethod(m.MajsoulMonitorPlugin._platform_meta)
            _raw_platform_id = staticmethod(m.MajsoulMonitorPlugin._raw_platform_id)
            _configured_platforms = m.MajsoulMonitorPlugin._configured_platforms
            _onebot_shared_id = m.MajsoulMonitorPlugin._onebot_shared_id
            _platform_choices = m.MajsoulMonitorPlugin._platform_choices
            _event_instance_id = m.MajsoulMonitorPlugin._event_instance_id
            _find_platform = m.MajsoulMonitorPlugin._find_platform
            _instance_type = m.MajsoulMonitorPlugin._instance_type
            _instance_enabled = m.MajsoulMonitorPlugin._instance_enabled
            _plugin_active = m.MajsoulMonitorPlugin._plugin_active
            _is_active_instance_event = m.MajsoulMonitorPlugin._is_active_instance_event
            _monitored_groups = m.MajsoulMonitorPlugin._monitored_groups
            _group_expired = m.MajsoulMonitorPlugin._group_expired
            _group_expire_ts = m.MajsoulMonitorPlugin._group_expire_ts
            _group_added_at = m.MajsoulMonitorPlugin._group_added_at
            _monitor_validity = m.MajsoulMonitorPlugin._monitor_validity
            _monitor_expired = m.MajsoulMonitorPlugin._monitor_expired
            _monitor_targets = m.MajsoulMonitorPlugin._monitor_targets

            def __init__(self, cfgs, live):
                self.context = FakeCtxG(cfgs)
                self.config = {}
                self._live = live
                self.monitored = {"alice": {"account_id": 1, "group_ids": ["OPENID_G"]}}

            def _platform_insts(self):
                return list(self._live)

        cfgs_g = [
            {"id": "botA", "type": "qq_official", "enable": True},
            {"id": "botB", "type": "qq_official", "enable": True},
            {"id": "botOff", "type": "qq_official", "enable": False},
            {"id": "一姬", "type": "aiocqhttp", "enable": False},
        ]
        live_g = [FakePlatformG("qq_official", "botA"), FakePlatformG("qq_official", "botB")]
        botG = DummyBotG(cfgs_g, live_g)

        m.set_instance_context("botA", "", {"botA": "机器人A", "botB": "机器人B", "botOff": "停用的"})
        m.bind_group_instance("OPENID_G", "botA")
        check("选中已启用的实例 -> 插件正常运行", botG._plugin_active() is True)
        check("选中的机器人收到消息 -> 处理",
              botG._is_active_instance_event(FakeEventG("qq_official", "botA")) is True)
        check("未选中的机器人收到消息 -> 不理",
              botG._is_active_instance_event(FakeEventG("qq_official", "botB")) is False)
        check("选中实例启用时正常轮询", len(botG._monitor_targets()) == 1)

        m.set_instance_context("botOff", "", {"botOff": "停用的"})
        check("选中未启用的实例 -> 插件停摆", botG._plugin_active() is False)
        check("停摆时不收指令",
              botG._is_active_instance_event(FakeEventG("qq_official", "botOff")) is False)
        check("停摆时不轮询", botG._monitor_targets() == [])

        m.set_instance_context("一姬", "一姬", {"一姬": "OneBot", "botA": "机器人A"})
        check("OneBot 停用但另有 OneBot 连接在跑 -> 视为启用（共用一套）",
              botG._plugin_active() is (len(live_g) == 0))
        live_g.append(FakePlatformG("aiocqhttp", "onebot_live"))
        check("有 OneBot 连接在跑时选中 OneBot 可正常工作", botG._plugin_active() is True)

        ok = all(item[1] for item in checks)
    shutil.rmtree(TMP_ROOT, ignore_errors=True)
    print(f"\n{len(checks)} 项检查，{'全部通过' if ok else '有失败'}")
    if not ok:
        raise SystemExit(1)
    print("ALL SELFTESTS OK")


if __name__ == "__main__":
    try:
        run()
    except SystemExit:
        raise
    except Exception:
        traceback.print_exc()
        sys.exit(1)
