"""Dataclass <-> JSON thuần (không phụ thuộc thư viện ngoài)."""
from __future__ import annotations

import enum
from dataclasses import asdict, fields, is_dataclass
from typing import Any, Union, get_args, get_origin, get_type_hints


def to_dict(obj: Any) -> Any:
    if is_dataclass(obj) and not isinstance(obj, type):
        return {k: to_dict(v) for k, v in asdict(obj).items()}
    if isinstance(obj, enum.Enum):
        return obj.value
    if isinstance(obj, dict):
        return {k: to_dict(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [to_dict(v) for v in obj]
    return obj


def from_dict(tp: Any, data: Any) -> Any:
    """Dựng lại dataclass lồng nhau từ dict. Khóa lạ bị bỏ qua, khóa thiếu dùng giá trị mặc định."""
    if data is None:
        return None
    origin = get_origin(tp)
    if origin is Union:
        args = [a for a in get_args(tp) if a is not type(None)]
        return from_dict(args[0], data) if args else data
    if origin is list:
        (arg,) = get_args(tp) or (Any,)
        return [from_dict(arg, x) for x in data]
    if origin is dict:
        args = get_args(tp)
        return {k: from_dict(args[1] if len(args) == 2 else Any, v) for k, v in data.items()}
    if isinstance(tp, type) and issubclass(tp, enum.Enum):
        return tp(data)
    if isinstance(tp, type) and is_dataclass(tp):
        hints = get_type_hints(tp)
        return tp(**{f.name: from_dict(hints[f.name], data[f.name]) for f in fields(tp) if f.name in data})
    return data
