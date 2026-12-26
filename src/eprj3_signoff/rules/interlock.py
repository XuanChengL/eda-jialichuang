"""有限的布尔语法和强 Kleene 逻辑。True 表示允许动作。"""

import re
from itertools import product


def state(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (str, int)):
        token = str(value).lower()
        if token in {"true", "high", "closed", "on", "1", "allow"}:
            return True
        if token in {"false", "low", "open", "off", "0", "deny"}:
            return False
        if token in {"unknown", "floating", "z"}:
            return None
    raise ValueError(f"不支持的联锁电平 {value!r}")


def parse(expr, names):
    # 递归下降：OR < AND < NOT。只生成内部节点，禁止调用、属性、下标。
    if len(expr) > 1024:
        raise ValueError("联锁表达式过长")
    tokens = re.findall(r"[A-Za-z_]\w*|\S", expr)
    if len(tokens) > 128:
        raise ValueError("联锁表达式超过 128 个词元")
    pos = 0

    def take(token):
        nonlocal pos
        if pos < len(tokens) and tokens[pos].upper() == token:
            pos += 1
            return True
        return False

    def atom():
        nonlocal pos
        if take("NOT"):
            return ("not", atom())
        if take("("):
            node = disjunction()
            if not take(")"):
                raise ValueError("联锁表达式缺少右括号")
            return node
        for name in ("TRUE", "FALSE", "UNKNOWN"):
            if take(name):
                return ("const", state(name))
        if pos >= len(tokens) or tokens[pos] not in names:
            raise ValueError("联锁表达式缺少操作数或引用了未知输入")
        pos += 1
        return ("var", tokens[pos-1])

    def conjunction():
        node = atom()
        while take("AND"):
            node = ("and", node, atom())
        return node

    def disjunction():
        node = conjunction()
        while take("OR"):
            node = ("or", node, conjunction())
        return node

    result = disjunction()
    if pos != len(tokens):
        raise ValueError("联锁表达式含非法操作")
    return result


def evaluate(node, values):
    op, arg, *rest = node
    if op == "const":
        return arg
    if op == "var":
        return values[arg]
    a = evaluate(arg, values)
    if op == "not":
        return None if a is None else not a
    b = evaluate(rest[0], values)
    decisive = op == "or"
    if a is decisive or b is decisive:
        return decisive
    return None if a is None or b is None else not decisive


def counterexample(rule):
    safe = {item["id"]: state(item["safe_state"]) for item in rule.get("required_inputs", [])}

    def witness(vector):
        if not vector:
            return {"unconditional": True}
        return {k: "UNKNOWN" if v is None else str(v).upper() for k, v in vector.items()}

    if "boolean_expr" in rule:
        tree = parse(rule["boolean_expr"], safe)
        choices = [(value, not value, None) for value in safe.values()]
        for values in product(*choices):
            vector = dict(zip(safe, values))
            if (not safe or vector != safe) and evaluate(tree, vector) is True:
                return witness(vector)
    for row in rule.get("truth_table", []):
        if "allow" in row:
            vector = {k: state(row[k]) for k in safe}
            if row["allow"] and (not safe or vector != safe):
                return witness(vector)
            continue
        permitted = row["gate"] == ("closed" if rule.get("contact_closed_means", "allow") == "allow" else "open")
        if not permitted and (row["switch_state"] == "on" or row["enable_level"] == rule["enable_active"]):
            return row
    return None
