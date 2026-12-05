"""Locate exact c_gpa keys, including keys below array elements."""
import json
import math
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation


class FieldError(ValueError):
    pass


@dataclass(frozen=True)
class Reading:
    value: str | float | int
    path: str


def normalized(value):
    text = str(value).strip()
    try:
        number = Decimal(text)
        if number.is_finite():
            return number
    except InvalidOperation:
        pass
    return text


def extract(document) -> Reading:
    matches = []

    def visit(node, path):
        if isinstance(node, dict):
            for name, child in node.items():
                if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*", name):
                    subpath = f"{path}.{name}"
                else:
                    subpath = f"{path}[{json.dumps(name, ensure_ascii=False)}]"
                if name == "c_gpa":
                    matches.append((subpath, child))
                visit(child, subpath)
        elif isinstance(node, list):
            for index, child in enumerate(node):
                visit(child, f"{path}[{index}]")

    visit(document, "$")
    if len(matches) != 1:
        paths = [path for path, _ in matches]
        raise FieldError(f"getauditinfo 中 c_gpa 匹配数={len(matches)}，全部路径={paths!r}")
    path, value = matches[0]
    if type(value) not in (str, int, float) or (isinstance(value, str) and not value.strip()):
        raise FieldError(f"{path} 的值无效，类型={type(value).__name__}")
    if isinstance(value, float) and not math.isfinite(value):
        raise FieldError(f"{path} 的值无效，数值超出可存储范围")
    return Reading(value, path)
