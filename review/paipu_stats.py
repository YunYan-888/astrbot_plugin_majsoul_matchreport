"""段位场对局统计：每局结束时落库一行，查询时按玩家聚合。

和 main.py 的分工：
- 采集：``MajsoulMonitorPlugin._on_game_finished`` 拉到牌谱后调 ``build_record`` +
  ``append_record``，只记段位场（mode_id 在段位场表里、room_id=0、contest_uid=0）；
- 查询：``/近期数据`` 从 ``stats/games.jsonl`` 末尾倒读，凑够 N 场就停，不联网、不重解析牌谱；
- 三麻 / 四麻分开存（记录里带 ``sanma``），查询时也分开算；
- 保留：``prune_records`` 删除「既不在每个玩家四麻/三麻最近 N 场内、又早于最近 30 天」的旧行
  （main.py 每天第一局后跑一次，N 取插件设置页的 ``stats_retain_games``，默认 100，0 = 不清理）；
- 口径定死在 record 里：改口径时把 ``SCHEMA_VERSION`` 加一、旧文件改名即可。

口径（与雀魂牌谱里的数据一致，不要按天凤惯例另算）：
- 局数 = 打过的每一局（含流局、途中流局），和牌率/放铳率/立直率/副露率/流局率的分母都是它；
- 双响时两个和牌者各记一次和牌，放铳者记两次放铳；
- 暗杠、加杠、北抜き不算副露；副露率 = 有副露的局数 / 局数；
- 平均打点 / 平均铳点按「手牌点数」算，不含本场（本场另加 300 点/家）也不含供託；
- 立直和牌率 = 立直后和牌 / 立直局数，和牌中立直占比的分母是和牌局数。
"""

from __future__ import annotations

import json
import math
import os
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

__all__ = [
    "SCHEMA_VERSION",
    "DEFAULT_LIMIT",
    "MAX_LIMIT",
    "DEFAULT_RECENT_DAYS",
    "MODE_LABELS",
    "build_record",
    "append_record",
    "load_records",
    "iter_records_reverse",
    "collect_recent",
    "count_periods",
    "prune_records",
    "aggregate",
    "format_report",
    "format_compact",
    "stats_path",
]

SCHEMA_VERSION = 1
DEFAULT_LIMIT = 50
MAX_LIMIT = 200
DEFAULT_KEEP_GAMES = 100
DEFAULT_RECENT_DAYS = 30  # 保留场数之外，最近 30 天的行也一律保留（保证近1月统计准确）
STATS_FILE = Path("stats") / "games.jsonl"

# 段位场 mode_id（和 main.py 的 RANKED_MODE_IDS 一致：MODE_LABELS 去掉乱斗 13/14）
# 天外有天：四人东/南 501/502，三人东/南 503/504
FOUR_PLAYER_MODE_IDS = {2, 3, 5, 6, 8, 9, 11, 12, 15, 16, 501, 502}
THREE_PLAYER_MODE_IDS = {17, 18, 19, 20, 21, 22, 23, 24, 25, 26, 503, 504}
RANKED_MODE_IDS = FOUR_PLAYER_MODE_IDS | THREE_PLAYER_MODE_IDS

MODE_LABELS = {
    2: "铜之间·四人东",
    3: "铜之间·四人南",
    5: "银之间·四人东",
    6: "银之间·四人南",
    8: "金之间·四人东",
    9: "金之间·四人南",
    11: "玉之间·四人东",
    12: "玉之间·四人南",
    15: "王座间·四人东",
    16: "王座间·四人南",
    17: "铜之间·三人东",
    18: "铜之间·三人南",
    19: "银之间·三人东",
    20: "银之间·三人南",
    21: "金之间·三人东",
    22: "金之间·三人南",
    23: "玉之间·三人东",
    24: "玉之间·三人南",
    25: "王座间·三人东",
    26: "王座间·三人南",
    501: "天外有天·四人东",
    502: "天外有天·四人南",
    503: "天外有天·三人东",
    504: "天外有天·三人南",
}

# 每局里按座位累加的计数器（点数类另外存 win_pts / lose_pts）
_COUNTER_KEYS = (
    "win",  # 和牌
    "tsumo",  # 自摸
    "ron",  # 荣和
    "deal",  # 放铳（双响算两次）
    "riichi",  # 立直（局数口径）
    "meld",  # 副露（局数口径，暗杠/加杠/北抜き不算）
    "draw",  # 流局
    "riichi_win",  # 立直后和牌
)


# ── 取值小工具 ────────────────────────────────────────────────
def _unwrap(value: Any) -> Any:
    """缓存里的数组常被序列化包成 {"value": [...], "Count": n}，逐层剥掉。"""
    for _ in range(5):
        if isinstance(value, dict) and "value" in value and len(value) <= 3:
            value = value["value"]
            continue
        break
    return value


def _as_int(value: Any, default: int = 0) -> int:
    value = _unwrap(value)
    if isinstance(value, bool):
        return default
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        try:
            return int(float(value.strip()))
        except (TypeError, ValueError):
            return default
    return default


def _as_list(value: Any) -> List[Any]:
    value = _unwrap(value)
    if isinstance(value, (list, tuple)):
        return list(value)
    return []


def _as_int_list(value: Any) -> List[int]:
    return [_as_int(item) for item in _as_list(value)]


def _as_str(value: Any) -> str:
    value = _unwrap(value)
    if isinstance(value, str):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return str(value)
    return ""


def _is_riichi(item: Any) -> bool:
    text = _as_str(item)
    return bool(text) and text.startswith("r")


def _is_meld(item: Any) -> bool:
    """副露记号：c…（吃）/ 含 p（碰）/ 含 m（大明杠）/ 含 k（加杠）。

    加杠虽然不新增副露面子，但代表这手牌确实副露过（原「碰」记号会被加杠替换掉），
    按「该局有没有副露」的局数口径应当计入。暗杠是「a」、北抜き是「f44」不算副露；
    立直记号以 r 开头，前面已排除。
    """
    text = _as_str(item)
    if not text or text.startswith("r"):
        return False
    if text.startswith("c"):
        return True
    return "p" in text or "m" in text or "k" in text


def stats_path(data_dir: Any) -> Path:
    """插件数据目录下的统计文件路径（data/plugin_data/<插件>/stats/games.jsonl）。"""
    return Path(str(data_dir)) / STATS_FILE


# ── 牌谱 → 一局记录 ──────────────────────────────────────────
def build_record(raw: Any, game_id: str = "") -> Optional[Dict[str, Any]]:
    """把一份雀魂牌谱（天凤 log 结构）压成一行统计数据；非段位场返回 None。"""
    raw = _unwrap(raw)
    if not isinstance(raw, dict):
        return None
    head = _unwrap(raw.get("head"))
    if not isinstance(head, dict):
        return None
    log = _as_list(raw.get("log"))
    if not log:
        return None

    meta = _unwrap((_unwrap(head.get("config")) or {}).get("meta")) or {}
    mode_id = _as_int(meta.get("mode_id"))
    room_id = _as_int(meta.get("room_id"))
    contest_uid = _as_int(meta.get("contest_uid"))
    if mode_id not in RANKED_MODE_IDS or room_id or contest_uid:
        return None

    accounts = [_unwrap(a) for a in _as_list(head.get("accounts"))]
    result = _unwrap(head.get("result")) or {}
    result_players = [_unwrap(p) for p in _as_list((result or {}).get("players"))]
    nplayers = len(result_players) or len(accounts)
    if nplayers not in (3, 4):
        nplayers = 3 if mode_id in THREE_PLAYER_MODE_IDS else 4
    sanma = mode_id in THREE_PLAYER_MODE_IDS or nplayers == 3

    counters: Dict[int, Dict[str, int]] = {
        seat: {key: 0 for key in _COUNTER_KEYS} for seat in range(nplayers)
    }
    totals: Dict[int, Dict[str, int]] = {
        seat: {"win_pts": 0, "lose_pts": 0} for seat in range(nplayers)
    }
    rounds = 0

    for entry_raw in log:
        entry = _as_list(entry_raw)
        if len(entry) < 5:
            continue
        round_info = _as_int_list(entry[0])
        # round = [通算局序号, 本场, 供託]，本场在第二项
        honba = round_info[1] if len(round_info) > 1 else 0
        # 固定人数最稳：4+3n 个元素 + 1/2/3 个结果，靠长度反推会被三响算错
        n = 3 if sanma else 4
        if len(entry) < 4 + 3 * n + 1:
            n = max(min((len(entry) - 5) // 3, nplayers), 1)
        n = min(n, nplayers)
        rounds += 1

        riichi_seats: Set[int] = set()
        meld_seats: Set[int] = set()
        for seat in range(n):
            block = entry[4 + 3 * seat : 7 + 3 * seat]
            draws = _as_list(block[1]) if len(block) > 1 else []
            discards = _as_list(block[2]) if len(block) > 2 else []
            for item in list(draws) + list(discards):
                if not isinstance(item, str):
                    continue
                if _is_riichi(item):
                    riichi_seats.add(seat)
                elif _is_meld(item):
                    meld_seats.add(seat)
        for seat in riichi_seats:
            counters[seat]["riichi"] += 1
        for seat in meld_seats:
            counters[seat]["meld"] += 1

        for res_raw in entry[4 + 3 * n :]:
            res = _as_list(res_raw)
            if not res:
                continue
            kind = _as_str(res[0])
            deltas = _as_int_list(res[1]) if len(res) > 1 else []
            detail = _as_list(res[2]) if len(res) > 2 else []
            if kind == "流局":
                for seat in range(min(len(deltas) or nplayers, nplayers)):
                    counters[seat]["draw"] += 1
                continue
            if kind != "和了" or not detail:
                continue
            winner = _as_int(detail[0], -1)
            if winner < 0 or winner >= nplayers:
                continue
            yaku = [_as_str(y) for y in detail[3:]]
            negatives = [index for index, delta in enumerate(deltas) if delta < 0]
            if len(negatives) == 1:
                # 荣和：只有一家付点，付点方就是放铳者
                discarder = negatives[0]
                win_pts = -deltas[discarder] - 300 * honba
                counters[discarder]["deal"] += 1
                totals[discarder]["lose_pts"] += max(win_pts, 0)
                counters[winner]["ron"] += 1
            else:
                # 自摸：负值合计 = 各家付点之和（不含供託），再扣掉本场的加付
                paid = -sum(delta for delta in deltas if delta < 0)
                win_pts = paid - 100 * max(len(deltas) - 1, 1) * honba
                counters[winner]["tsumo"] += 1
            counters[winner]["win"] += 1
            totals[winner]["win_pts"] += max(win_pts, 0)
            if any("立直" in y for y in yaku):
                counters[winner]["riichi_win"] += 1

    # 最终点数 / 顺位 / 段位分
    final_points: Dict[int, int] = {}
    ranks: Dict[int, int] = {}
    pts: Dict[int, int] = {}
    if result_players:
        ordered = sorted(
            result_players, key=lambda p: _as_int(p.get("part_point_1")), reverse=True
        )
        for index, player in enumerate(ordered, 1):
            seat = _as_int(player.get("seat"), -1)
            if seat < 0:
                continue
            final_points[seat] = _as_int(player.get("part_point_1"))
            pts[seat] = _as_int(player.get("grading_score"))
            ranks[seat] = index

    seats_out: List[Dict[str, Any]] = []
    for acc in accounts:
        seat = _as_int(acc.get("seat"), -1)
        if seat < 0 or seat >= nplayers:
            continue
        level = _unwrap(acc.get("level3" if sanma else "level")) or {}
        row: Dict[str, Any] = {
            "acc": _as_int(acc.get("account_id")),
            "seat": seat,
            "name": _as_str(acc.get("nickname")),
            "lv": _as_int(level.get("id")),
            "lv_score": _as_int(level.get("score")),
            "final": final_points.get(seat, 0),
            "pt": pts.get(seat, 0),
            "rank": ranks.get(seat, 0),
        }
        row.update(counters.get(seat) or {})
        row.update(totals.get(seat) or {})
        seats_out.append(row)

    if not seats_out:
        return None

    return {
        "v": SCHEMA_VERSION,
        "uuid": _as_str(head.get("uuid")) or _as_str(raw.get("game_id")) or str(game_id or ""),
        "time": _as_int(head.get("start_time")) or _as_int(head.get("end_time")),
        "mode_id": mode_id,
        "room_id": room_id,
        "sanma": sanma,
        "rounds": rounds,
        "seats": seats_out,
    }


# ── 落库 / 读取 ──────────────────────────────────────────────
_KNOWN_UUIDS: Dict[str, Set[str]] = {}
_KNOWN_SIZES: Dict[str, int] = {}


def _known_uuids(path: Path) -> Set[str]:
    """已经在文件里的 uuid 集合（按文件大小缓存，避免每局重读整个文件）。"""
    key = str(path)
    try:
        size = path.stat().st_size
    except OSError:
        size = -1
    cached = _KNOWN_UUIDS.get(key)
    if cached is not None and _KNOWN_SIZES.get(key) == size:
        return cached
    known: Set[str] = set()
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    uuid = _as_str(json.loads(line).get("uuid"))
                except (ValueError, TypeError, AttributeError):
                    continue
                if uuid:
                    known.add(uuid)
    except OSError:
        pass
    _KNOWN_UUIDS[key] = known
    _KNOWN_SIZES[key] = size
    return known


def append_record(path: Any, record: Dict[str, Any]) -> bool:
    """追加一行；同一 uuid 只写一次（同桌多个监控玩家、两个机器人都会触发）。"""
    if not isinstance(record, dict):
        return False
    uuid = _as_str(record.get("uuid"))
    if not uuid:
        return False
    path = Path(str(path))
    known = _known_uuids(path)
    if uuid in known:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    with path.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")
    known.add(uuid)
    try:
        _KNOWN_SIZES[str(path)] = path.stat().st_size
    except OSError:
        pass
    return True


def load_records(path: Any) -> List[Dict[str, Any]]:
    """读出全部记录（按 uuid 去重，后写的覆盖先写的），坏行、旧版本行直接跳过。"""
    path = Path(str(path))
    records: Dict[str, Dict[str, Any]] = {}
    try:
        with path.open("r", encoding="utf-8") as handle:
            for line in handle:
                line = line.strip()
                if not line:
                    continue
                try:
                    item = json.loads(line)
                except ValueError:
                    continue
                if not isinstance(item, dict) or item.get("v") != SCHEMA_VERSION:
                    continue
                uuid = _as_str(item.get("uuid"))
                if uuid:
                    records[uuid] = item
    except OSError:
        return []
    return list(records.values())


def _decode_line(raw: bytes) -> Optional[Dict[str, Any]]:
    """一行 JSON → dict；坏行、旧版本行返回 None。"""
    try:
        item = json.loads(raw.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    if not isinstance(item, dict) or item.get("v") != SCHEMA_VERSION:
        return None
    return item


def iter_records_reverse(path: Any, chunk_size: int = 1 << 18) -> Iterable[Dict[str, Any]]:
    """从文件末尾往前逐条产出记录（新 → 旧），只读用到的那一段。

    记录是按对局结束顺序 append 的，所以倒着读就是「最近的在前」；用来做
    「最近 N 场」查询时不必把几百 MB 的文件整份解析。
    """
    path = Path(str(path))
    try:
        handle = path.open("rb")
    except OSError:
        return
    with handle:
        handle.seek(0, os.SEEK_END)
        pos = handle.tell()
        tail = b""
        while pos > 0:
            step = min(chunk_size, pos)
            pos -= step
            handle.seek(pos)
            chunk = handle.read(step) + tail
            parts = chunk.split(b"\n")
            tail = parts[0]
            for part in reversed(parts[1:]):
                if not part.strip():
                    continue
                item = _decode_line(part)
                if item is not None:
                    yield item
        if tail.strip():
            item = _decode_line(tail)
            if item is not None:
                yield item


def collect_recent(
    path: Any,
    accounts: Iterable[int],
    sanma: bool,
    limit: int = DEFAULT_LIMIT,
) -> Dict[int, List[Dict[str, Any]]]:
    """给一批账号各收集最近 limit 场（新 → 旧），凑齐就停。

    一次倒读同时服务本群多个玩家：一局里可能同时有多个被监控玩家，
    所以按 ``seats[].acc`` 匹配、一局只进对应账号的列表。
    """
    wanted = {_as_int(acc) for acc in accounts if _as_int(acc)}
    result: Dict[int, List[Dict[str, Any]]] = {acc: [] for acc in wanted}
    if not result:
        return result
    limit = max(1, min(_as_int(limit) or DEFAULT_LIMIT, MAX_LIMIT))
    for item in iter_records_reverse(path):
        if bool(item.get("sanma")) != bool(sanma):
            continue
        hit = False
        for seat in item.get("seats") or []:
            if not isinstance(seat, dict):
                continue
            acc = _as_int(seat.get("acc"))
            if acc in result and len(result[acc]) < limit:
                result[acc].append(item)
                hit = True
        if hit and all(len(rows) >= limit for rows in result.values()):
            break
    return result


def count_periods(
    path: Any,
    accounts: Iterable[int],
    sanma: bool,
    now: Optional[float] = None,
    window_days: int = 30,
) -> Dict[int, Dict[str, Any]]:
    """统计每个账号最近 1 日 / 7 日 / 30 日各打了多少场，以及最近一场的时间。

    和 ``collect_recent`` 分开扫：那边凑够 N 场就停，这边要一直读到
    ``window_days`` 之前为止，才能把「近 1 日 / 周 / 月」的场数数准。
    """
    wanted = {_as_int(acc) for acc in accounts if _as_int(acc)}
    if not wanted:
        return {}
    now = float(now if now is not None else time.time())
    window_days = max(1, min(int(window_days or 30), 3650))
    cutoffs = {
        "day": now - 86400,
        "week": now - 7 * 86400,
        "month": now - window_days * 86400,
    }
    oldest = min(cutoffs.values())
    out: Dict[int, Dict[str, Any]] = {
        acc: {"day": 0, "week": 0, "month": 0, "last": 0} for acc in wanted
    }
    for item in iter_records_reverse(path):
        ts = _as_int(item.get("time"))
        if ts and ts < oldest:
            break
        if bool(item.get("sanma")) != bool(sanma):
            continue
        for seat in item.get("seats") or []:
            if not isinstance(seat, dict):
                continue
            acc = _as_int(seat.get("acc"))
            if acc not in out:
                continue
            row = out[acc]
            if not row["last"]:
                row["last"] = ts
            for key, cutoff in cutoffs.items():
                if ts >= cutoff:
                    row[key] += 1
    return out


def prune_records(
    path: Any,
    keep: int = DEFAULT_KEEP_GAMES,
    recent_days: int = DEFAULT_RECENT_DAYS,
    now: Optional[float] = None,
) -> int:
    """清理旧记录；返回删掉的行数。

    一行只有在「对所有座位都已过期」时才会删：
    - 场数：每个（账号, 四麻/三麻）各自数最近 keep 场，这一行仍在这条窗口内就留着；
    - 时间：最近 ``recent_days`` 天内的行一律留着，保证「近 1 日 / 周 / 月」
      的统计不会被场数上限截断。

    也就是说：既不在最近 keep 场内、又早于 ``recent_days`` 天的行才删。
    ``keep <= 0`` 表示完全不清理。
    """
    keep = _as_int(keep)
    if keep <= 0:
        return 0
    try:
        recent_days = _as_int(recent_days)
    except (TypeError, ValueError):
        recent_days = DEFAULT_RECENT_DAYS
    if now is None:
        now = time.time()
    cutoff = float(now) - recent_days * 86400 if recent_days > 0 else 0.0
    path = Path(str(path))
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return 0

    entries: List[Tuple[int, str, Dict[str, Any]]] = []
    for idx, raw in enumerate(lines):
        raw = raw.strip()
        if not raw:
            continue
        item = _decode_line(raw.encode("utf-8"))
        if item is None:
            continue
        entries.append((idx, raw, item))
    if not entries:
        return 0

    # 倒着数：每个 (账号, 模式) 数到第 keep 场时，记下那一行是保留起点
    bound: Dict[Tuple[int, bool], int] = {}
    counts: Dict[Tuple[int, bool], int] = {}
    for idx, _raw, item in reversed(entries):
        sanma = bool(item.get("sanma"))
        for seat in item.get("seats") or []:
            if not isinstance(seat, dict):
                continue
            acc = _as_int(seat.get("acc"))
            if not acc:
                continue
            key = (acc, sanma)
            if key in bound:
                continue
            counts[key] = counts.get(key, 0) + 1
            if counts[key] >= keep:
                bound[key] = idx

    kept: List[str] = []
    for idx, raw, item in entries:
        ts = _as_int(item.get("time"))
        if cutoff and ts and ts >= cutoff:  # 最近 30 天内的局：即使超过场数上限也留着
            kept.append(raw)
            continue
        sanma = bool(item.get("sanma"))
        alive = False
        for seat in item.get("seats") or []:
            if not isinstance(seat, dict):
                continue
            acc = _as_int(seat.get("acc"))
            if acc and idx >= bound.get((acc, sanma), 0):
                alive = True
                break
        if alive:
            kept.append(raw)

    # 没有超出的行（也没顺手丢掉坏行）就不用重写文件
    non_empty = sum(1 for line in lines if line.strip())
    if len(kept) == non_empty:
        return 0
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text("\n".join(kept) + ("\n" if kept else ""), encoding="utf-8")
    os.replace(tmp, path)
    # 文件被重写了，去重缓存必须丢掉，否则会拿旧 uuid 集合判断
    _KNOWN_UUIDS.pop(str(path), None)
    _KNOWN_SIZES.pop(str(path), None)
    return len(lines) - len(kept)


# ── 聚合 / 输出 ──────────────────────────────────────────────
def _level_text(level_id: int, score: int) -> str:
    if not level_id:
        return ""
    try:  # 插件根目录已进 sys.path；两种导入方式都试一下
        from level import level_id_to_display as display  # type: ignore
    except Exception:  # noqa: BLE001
        try:
            from ..level import level_id_to_display as display  # type: ignore
        except Exception:  # noqa: BLE001
            return ""
    try:
        return display(level_id, score)
    except Exception:  # noqa: BLE001
        return ""


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


def _ratio_text(count: int, total: int) -> str:
    if total <= 0:
        return "-"
    return _pct(count / total)


def _ago_text(ts: int, now: Optional[float] = None) -> str:
    """把时间戳说成「5小时前」这种相对时间。"""
    ts = _as_int(ts)
    if ts <= 0:
        return "-"
    now = float(now if now is not None else time.time())
    delta = max(0.0, now - ts)
    if delta < 60:
        return "刚刚"
    if delta < 3600:
        return f"{int(delta // 60)}分钟前"
    if delta < 86400:
        return f"{int(delta // 3600)}小时前"
    if delta < 30 * 86400:
        return f"{int(delta // 86400)}天前"
    return f"{int(delta // (30 * 86400))}个月前"


def _rank_progress(stats: Dict[str, Any]) -> str:
    """按近 N 场的场均段位分，估「还要多少场升段 / 降段」。

    只输出「预计 N 战后升段 / 降段」这一句；魂天、没有段位分、
    场均分为 0、已经在最低段位时返回空串（消息里就不显示这一行）。
    """
    level_id = _as_int(stats.get("level"))
    if not level_id:
        return ""
    try:  # 插件根目录已进 sys.path；两种导入方式都试一下
        from level import MajsoulLevel  # type: ignore
    except Exception:  # noqa: BLE001
        try:
            from ..level import MajsoulLevel  # type: ignore
        except Exception:  # noqa: BLE001
            return ""
    games = _as_int(stats.get("games"))
    totals = stats.get("totals") or {}
    pt = _as_int(totals.get("pt"))
    if games <= 0 or pt == 0:
        return ""
    # 最新一局的 level_score 就是“现在的段位分”（已经含了这局的结果），不要再加 pt
    score = max(0, _as_int(stats.get("level_score")))
    try:
        level = MajsoulLevel(level_id)
        level = level.get_adjusted_level(score)
        if level.is_konten():
            return ""
        cap = level.get_max_point()
    except Exception:  # noqa: BLE001
        return ""
    if cap <= 0:
        return ""

    avg = pt / games
    if avg > 0:
        need = cap - score
        if need <= 0:
            return "预计 1 战后升段"
        wars = max(1, math.ceil(need / avg))
        if wars > 999:
            return "预计 999+ 战后升段"
        return f"预计 {wars} 战后升段"
    # 场均负分：最低段位不会掉段，就不显示
    can_demote = not (
        level.major_rank == 1
        or (level.major_rank == 2 and level.minor_rank == 1)
    )
    if not can_demote:
        return ""
    wars = max(1, math.ceil(score / -avg))
    if wars > 999:
        return "预计 999+ 战后降段"
    return f"预计 {wars} 战后降段"


def aggregate(
    records: Iterable[Dict[str, Any]],
    account_id: int,
    sanma: bool,
    limit: int = DEFAULT_LIMIT,
    period: Optional[Dict[str, Any]] = None,
) -> Optional[Dict[str, Any]]:
    """按玩家聚合最近 limit 局；没有记录返回 None。

    ``period`` 是 ``count_periods`` 里该账号的那一条（近 1 日/周/月场数与最近对战时间），
    只用于输出，不参与统计。
    """
    limit = max(1, min(int(limit or DEFAULT_LIMIT), MAX_LIMIT))
    rows: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
    for record in records:
        if bool(record.get("sanma")) != bool(sanma):
            continue
        for seat in record.get("seats") or []:
            if _as_int(seat.get("acc")) == account_id:
                rows.append((record, seat))
                break
    rows.sort(key=lambda item: _as_int(item[0].get("time")), reverse=True)
    rows = rows[:limit]
    if not rows:
        return None

    totals: Dict[str, int] = {key: 0 for key in _COUNTER_KEYS}
    totals["win_pts"] = 0
    totals["lose_pts"] = 0
    totals["pt"] = 0
    rank_counts = {1: 0, 2: 0, 3: 0, 4: 0}
    rounds = 0
    mode_counts: Dict[int, int] = {}
    for record, seat in rows:
        rounds += _as_int(record.get("rounds"))
        for key in _COUNTER_KEYS:
            totals[key] += _as_int(seat.get(key))
        totals["win_pts"] += _as_int(seat.get("win_pts"))
        totals["lose_pts"] += _as_int(seat.get("lose_pts"))
        totals["pt"] += _as_int(seat.get("pt"))
        rank = _as_int(seat.get("rank"))
        if rank in rank_counts:
            rank_counts[rank] += 1
        mode_id = _as_int(record.get("mode_id"))
        mode_counts[mode_id] = mode_counts.get(mode_id, 0) + 1

    _latest_record, latest_seat = rows[0]
    times = [_as_int(record.get("time")) for record, _seat in rows if _as_int(record.get("time"))]
    return {
        "account_id": account_id,
        "sanma": bool(sanma),
        "name": _as_str(latest_seat.get("name")),
        "level": _as_int(latest_seat.get("lv")),
        "level_score": _as_int(latest_seat.get("lv_score")),
        "games": len(rows),
        "rounds": rounds,
        "totals": totals,
        "rank_counts": rank_counts,
        "mode_counts": mode_counts,
        "avg_rank": sum(rank * count for rank, count in rank_counts.items()) / len(rows),
        "first_time": min(times) if times else 0,
        "last_time": max(times) if times else 0,
        # 最近 10 场的顺位（老→新，和播报里的「近期战绩：[1234]」口径一致）
        "recent_ranks": [
            _as_int(seat.get("rank")) for _record, seat in rows[:10] if _as_int(seat.get("rank"))
        ][::-1],
        "period": dict(period or {}),
    }


def format_compact(stats: Dict[str, Any]) -> str:
    """列表用的一行摘要（不带括号明细）。"""
    title = "三麻" if stats.get("sanma") else "四麻"
    totals = stats.get("totals") or {}
    rounds = max(_as_int(stats.get("rounds")), 1)
    games = _as_int(stats.get("games"))
    return (
        f"{title} {games} 场/{rounds} 局"
        f"·和 {_pct(_as_int(totals.get('win')) / rounds)}"
        f"·铳 {_pct(_as_int(totals.get('deal')) / rounds)}"
        f"·顺位 {float(stats.get('avg_rank') or 0):.2f}"
        f"·{_as_int(totals.get('pt')):+d} 分"
    )


def format_report(stats: Dict[str, Any]) -> str:
    """把一个 aggregate() 的结果排成一条群消息。"""
    totals = stats.get("totals") or {}
    rounds = max(_as_int(stats.get("rounds")), 1)
    games = _as_int(stats.get("games"))
    win = _as_int(totals.get("win"))
    win_pts = _as_int(totals.get("win_pts"))
    lose_pts = _as_int(totals.get("lose_pts"))
    deal = _as_int(totals.get("deal"))
    riichi = _as_int(totals.get("riichi"))
    riichi_win = _as_int(totals.get("riichi_win"))

    title = "三麻" if stats.get("sanma") else "四麻"
    lines: List[str] = [f"🀄 【雀魂战绩】{title} · 最近 {games} 场"]

    name = _as_str(stats.get("name"))
    level_text = _level_text(_as_int(stats.get("level")), _as_int(stats.get("level_score")))
    if name:
        lines.append(f"玩家：{name}" + (f" · {level_text}" if level_text else ""))
    recent_ranks = [str(rank) for rank in (stats.get("recent_ranks") or []) if _as_int(rank)]
    if recent_ranks:
        lines.append(f"近期战绩：[{''.join(recent_ranks)}]")

    period = stats.get("period") or {}
    last_time = _as_int(period.get("last")) or _as_int(stats.get("last_time"))
    lines.append(
        f"近1日/周/月：{_as_int(period.get('day'))}/{_as_int(period.get('week'))}"
        f"/{_as_int(period.get('month'))}　最近对战：{_ago_text(last_time)}"
    )
    lines.append("")

    lines.append(
        f"和牌率 {_ratio_text(win, rounds)}　自摸率 {_ratio_text(_as_int(totals.get('tsumo')), rounds)}"
    )
    lines.append(
        f"放铳率 {_ratio_text(deal, rounds)}　流局率 {_ratio_text(_as_int(totals.get('draw')), rounds)}"
    )
    lines.append(
        f"立直率 {_ratio_text(riichi, rounds)}"
        f"　副露率 {_ratio_text(_as_int(totals.get('meld')), rounds)}"
    )
    lines.append(
        f"平均打点 {round(win_pts / win) if win else '-'}"
        f"　平均铳点 {round(lose_pts / deal) if deal else '-'}"
    )
    lines.append(
        f"立直和牌率 {_ratio_text(riichi_win, riichi)}"
        f"　和牌中立直 {_ratio_text(riichi_win, win)}"
    )
    rank_counts = stats.get("rank_counts") or {}
    rank_pairs = [(1, "一位"), (2, "二位"), (3, "三位")]
    if not stats.get("sanma"):
        rank_pairs.append((4, "四位"))
    rank_text = "　".join(
        f"{label} {_pct((rank_counts.get(rank) or 0) / games) if games else '-'}"
        for rank, label in rank_pairs
    )
    lines.append(rank_text)
    avg_rank_line = f"平均顺位 {float(stats.get('avg_rank') or 0):.2f}"
    progress = _rank_progress(stats)
    if progress:
        avg_rank_line += f"　{progress}"
    lines.append(avg_rank_line)
    return "\n".join(lines)
