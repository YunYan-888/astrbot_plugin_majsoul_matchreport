"""雀魂「天外有天」MR（Rating）积分解析。

MR 是 0.11.25x 才上线的新字段，当前 liqi proto 里还没有定义，
betterproto 会把它们放进消息的 ``_unknown_fields``。这里直接按
protobuf wire format 读取，不依赖私有 schema：

* ``Account._unknown_fields`` 字段 36：当前模式的一条 MR，字段 1 模式（1=四麻，2=三麻），
  字段 3 是 MR × 1000；
* ``PlayerGameView._unknown_fields`` 字段 13：可重复，四个/三个模式各一条，字段同上；
* ``GameEndResult.PlayerItem._unknown_fields`` 字段 7 / 8：本局开始前 / 结束后的
  MR × 1000（牌谱头部里的 ``AccountLevel.score`` 仍然是魂珠/段位 PT，不是 MR）。

proto 的字段号是 wire 数据的一部分，服务端更新 proto 后这些字段名可能会变，
但字段号和含义是稳定的。所有解析失败都返回空结果，让播报退回其它 MR 来源，不影响正常流程。
"""

from __future__ import annotations

from typing import Dict, Iterator, Optional, Tuple


def _read_varint(data: bytes, pos: int) -> Tuple[int, int]:
    value = 0
    shift = 0
    while pos < len(data):
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if not byte & 0x80:
            return value, pos
        shift += 7
        if shift > 70:
            raise ValueError("varint too long")
    raise ValueError("truncated varint")


def _iter_fields(data: bytes) -> Iterator[Tuple[int, int, object]]:
    pos = 0
    length = len(data)
    while pos < length:
        tag, pos = _read_varint(data, pos)
        field_no = tag >> 3
        wire_type = tag & 0x07
        if field_no <= 0:
            raise ValueError("invalid field number")
        if wire_type == 0:
            value, pos = _read_varint(data, pos)
            yield field_no, wire_type, value
        elif wire_type == 1:
            if pos + 8 > length:
                raise ValueError("truncated fixed64")
            yield field_no, wire_type, data[pos : pos + 8]
            pos += 8
        elif wire_type == 2:
            size, pos = _read_varint(data, pos)
            if size < 0 or pos + size > length:
                raise ValueError("truncated bytes field")
            yield field_no, wire_type, data[pos : pos + size]
            pos += size
        elif wire_type == 5:
            if pos + 4 > length:
                raise ValueError("truncated fixed32")
            yield field_no, wire_type, data[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"unsupported wire type {wire_type}")


def _parse_mr_entry(raw: bytes) -> Optional[Tuple[int, int]]:
    mode = -1
    score: Optional[int] = None
    try:
        for field_no, wire_type, value in _iter_fields(raw):
            if wire_type != 0:
                continue
            if field_no == 1:
                mode = int(value)
            elif field_no == 3:
                score = int(value)
    except (ValueError, IndexError, TypeError):
        return None
    if mode <= 0 or score is None:
        return None
    return mode, score


def _mr_map_from_unknown(obj, field_no: int) -> Dict[int, int]:
    raw = getattr(obj, "_unknown_fields", b"") or b""
    if not isinstance(raw, (bytes, bytearray)):
        return {}
    result: Dict[int, int] = {}
    try:
        for unknown_field, wire_type, value in _iter_fields(bytes(raw)):
            if unknown_field != field_no or wire_type != 2:
                continue
            parsed = _parse_mr_entry(value)
            if parsed:
                result[parsed[0]] = parsed[1]
    except (ValueError, IndexError, TypeError):
        return result
    return result


def account_mr_map(account) -> Dict[int, int]:
    """Account 的未知字段 36 -> {1: 四麻 MR×1000, 2: 三麻 MR×1000}。"""
    return _mr_map_from_unknown(account, 36)


def view_mr_map(player_view) -> Dict[int, int]:
    """观战/直播头部的 PlayerGameView 未知字段 13 -> 模式到 MR×1000。"""
    return _mr_map_from_unknown(player_view, 13)


def player_mr_change(player_item) -> Optional[Tuple[int, int]]:
    """牌谱 PlayerItem 未知字段 7/8 -> (赛前 MR×1000, 赛后 MR×1000)。"""
    raw = getattr(player_item, "_unknown_fields", b"") or b""
    if not isinstance(raw, (bytes, bytearray)):
        return None
    before: Optional[int] = None
    after: Optional[int] = None
    try:
        for field_no, wire_type, value in _iter_fields(bytes(raw)):
            if wire_type != 0:
                continue
            if field_no == 7:
                before = int(value)
            elif field_no == 8:
                after = int(value)
    except (ValueError, IndexError, TypeError):
        return None
    if before is None or after is None:
        return None
    return before, after


def _round_mr(value: int) -> int:
    """MR×1000 按四舍五入转成游戏内显示的整数 MR（0.5 远离 0）。"""
    whole = (abs(value) + 500) // 1000
    if value < 0:
        return -whole
    return whole


def format_mr_value(score_milli: int) -> str:
    """把 MR×1000 显示成游戏内整数，例如 1481117 -> 1481。"""
    try:
        value = int(score_milli or 0)
    except (TypeError, ValueError):
        value = 0
    return f"{_round_mr(value)}"


def format_mr_delta(delta_milli: int) -> str:
    """把 MR 变化（×1000）显示成整数加减，例如 12185 -> +12MR、-4596 -> -5MR。"""
    try:
        value = int(delta_milli or 0)
    except (TypeError, ValueError):
        return ""
    rounded = _round_mr(value)
    if not rounded:
        return ""
    sign = "+" if rounded > 0 else "-"
    return f"{sign}{abs(rounded)}MR"
