"""无构造器的单文档规则语法。只产生 JSON 值。"""

from __future__ import annotations

import json
import math
import re
from pathlib import Path


class RuleError(ValueError):
    pass


_NUMBER = re.compile(r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[Ee][-+]?\d+)?")
_PAIR = re.compile(r"""(?:[^\s\[\]{},:'"]+|'(?:[^']|'')*'|"(?:[^"\\]|\\.)*"):(?:\s|$)""")


def _number(text):
    value = float(text) if any(ch in text for ch in ".eE") else int(text)
    if not math.isfinite(value):
        raise ValueError("数字必须有限")
    return value


class DuplicateKey(ValueError):
    def __init__(self, key):
        super().__init__(f"重复键 {key!r}")
        self.key = key


def _insert(mapping, key, value):
    if not isinstance(key, str) or not key or key == "<<":
        raise ValueError("键须为非空字符串，禁止合并键 <<")
    if key in mapping:
        raise DuplicateKey(key)
    mapping[key] = value


def _object(pairs):
    obj = {}
    for key, value in pairs:
        _insert(obj, key, value)
    return obj


def _comment(line):
    quote = ""
    escaped = False
    for i, ch in enumerate(line):
        if escaped:
            escaped = False
        elif quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"':
                escaped = True
        elif ch in "\"'":
            quote = ch
        elif ch == "#" and (i == 0 or line[i-1].isspace()):
            return line[:i].rstrip()
    return line.rstrip()


class Flow:
    def __init__(self, text, line, col, file):
        self.text, self.line, self.col, self.file = text, line, col, file
        self.i = 0

    def error(self, reason):
        raise RuleError(f"{self.file}:{self.line}:{self.col+self.i}: {reason}")

    def peek(self):
        while self.i < len(self.text) and self.text[self.i] == " ":
            self.i += 1
        return self.text[self.i:self.i+1]

    def take(self, ch):
        if self.peek() == ch:
            self.i += 1
            return True
        return False

    def key(self, mapping):
        key = self.value(key=True)
        if not self.take(":"):
            self.error("映射缺少冒号")
        try:
            _insert(mapping, key, None)
        except ValueError as exc:
            self.error(str(exc))
        return key

    def value(self, key=False):
        ch = self.peek()
        start = self.i
        if not ch or ch in "&*!|>%@":
            self.error("缺少值或使用了锚点、别名、标签等不支持的语法")
        if ch == '"':
            try:
                value, self.i = json.JSONDecoder().raw_decode(self.text, start)
            except json.JSONDecodeError as exc:
                self.error(exc.msg)
            return value
        if ch == "'":
            match = re.compile(r"'(?:[^']|'')*'").match(self.text, start)
            if not match:
                self.error("单引号未闭合")
            self.i = match.end()
            return match[0][1:-1].replace("''", "'")
        if ch in "[{":
            if key:
                self.error("不支持复合键")
            self.i += 1
            result = [] if ch == "[" else {}
            close = "]" if ch == "[" else "}"
            while not self.take(close):
                if ch == "[":
                    result.append(self.value())
                else:
                    name = self.key(result)
                    result[name] = self.value()
                if self.take(close):
                    break
                if not self.take(","):
                    self.error(f"需要逗号或 {close}")
            return result
        while self.i < len(self.text):
            c = self.text[self.i]
            if c in ",[]{}" or (c == ":" and key):
                break
            self.i += 1
        text = self.text[start:self.i].strip()
        if not text or ": " in text or "\t" in text or text in {"---", "..."}:
            self.error("普通标量无效")
        if key:
            return text
        token = text.lower()
        if token.lstrip("+-").lstrip(".") in {"nan", "inf", "infinity"}:
            self.error("数字必须有限")
        if token in {"true", "false", "null", "~"}:
            return {"true": True, "false": False}.get(token)
        if _NUMBER.fullmatch(text):
            try:
                return _number(text)
            except (OverflowError, ValueError) as exc:
                self.error(str(exc))
        if re.fullmatch(r"\d{4}-\d\d-\d\d", text):
            self.error("请对日期加引号")
        return text

    def finish(self):
        value = self.value()
        if self.peek():
            self.error("值后存在额外内容")
        return value


def _yaml(source, file):
    lines = []
    for n, raw in enumerate(source.splitlines(), 1):
        if re.match(r"^ *\t", raw):
            raise RuleError(f"{file}:{n}:{raw.index(chr(9))+1}: 禁止 Tab 缩进")
        line = _comment(raw)
        if not line:
            continue
        text = line.lstrip(" ")
        indent = len(line)-len(text)
        if text.startswith("\t") or indent % 2 or re.match(r"^(---|\.\.\.)(\s|$)", text):
            raise RuleError(f"{file}:{n}:{indent+1}: 要求两空格缩进，禁止 Tab 和多文档")
        # 把 “- key: value” 归一为列表项和其下一级的映射。
        if text.startswith("- ") and _PAIR.match(text[2:]):
            lines.append((indent, Flow("-", n, indent+1, file)))
            indent += 2
            text = text[2:]
        lines.append((indent, Flow(text, n, indent+1, file)))
    if not lines:
        raise RuleError(f"{file}:1:1: 空规则文件")
    if len(lines) == 1 and lines[0][0] == 0 and lines[0][1].text.startswith(("{", "[")):
        return lines[0][1].finish()

    index = 0

    def block(level):
        nonlocal index
        result = None
        while index < len(lines):
            indent, flow = lines[index]
            if indent < level:
                break
            if indent != level:
                flow.error("每层缩进必须增加两空格")
            index += 1
            item = flow.text == "-" or flow.text.startswith("- ")
            if result is None:
                result = [] if item else {}
            if item != isinstance(result, list):
                flow.error("同层不能混用列表与映射")
            if item:
                flow.i += 1
            else:
                key = flow.key(result)
            if flow.peek():
                value = flow.finish()
            elif index < len(lines) and lines[index][0] > level:
                value = block(level+2)
            else:
                flow.error("缺少值，请显式写 null")
            if item:
                result.append(value)
            else:
                result[key] = value
        return result

    return block(0)


def loads(source, file="<rules.yaml>"):
    try:
        if str(file).lower().endswith(".json"):
            return json.loads(source, object_pairs_hook=_object, parse_float=_number,
                              parse_int=_number, parse_constant=_number)
        return _yaml(source, file)
    except RuleError:
        raise
    except DuplicateKey as exc:
        # object_pairs_hook 不提供位置，重新定位未转义的同名键。
        pattern = re.escape(json.dumps(exc.key, ensure_ascii=False)) + r"\s*:"
        matches = list(re.finditer(pattern, source))
        pos = matches[-1].start() if matches else 0
        line = source.count("\n", 0, pos)+1
        column = pos-source.rfind("\n", 0, pos)
        raise RuleError(f"{file}:{line}:{column}: {exc}") from exc
    except json.JSONDecodeError as exc:
        raise RuleError(f"{file}:{exc.lineno}:{exc.colno}: {exc.msg}") from exc
    except (ValueError, OverflowError, RecursionError) as exc:
        raise RuleError(f"{file}:1:1: {exc}") from exc


def load(path: Path):
    if path.suffix.lower() not in {".json", ".yaml", ".yml"}:
        raise RuleError(f"{path}:1:1: 规则只支持 .json/.yaml/.yml")
    return loads(path.read_text(encoding="utf-8-sig"), path)
