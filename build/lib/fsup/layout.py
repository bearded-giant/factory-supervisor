import copy
import re

TOKEN = re.compile(r"[A-Za-z][\w-]*|\d+|[|/():]")


def parse_layout(expr: str) -> dict:
    toks = TOKEN.findall(expr)
    if "".join(toks) != re.sub(r"\s+", "", expr):
        raise ValueError(f"layout has a character it cannot read: {expr!r}")
    pos = 0

    def peek():
        return toks[pos] if pos < len(toks) else None

    def take():
        nonlocal pos
        if pos >= len(toks):
            raise ValueError(f"layout ends early: {expr!r}")
        pos += 1
        return toks[pos - 1]

    def sized(node):
        if peek() == ":":
            take()
            size = take()
            if not size.isdigit():
                raise ValueError(f"layout expected a size after ':', got {size!r}: {expr!r}")
            node = {**node, "size": int(size)}
        return node

    def atom():
        tok = take()
        if tok == "(":
            node = stack()
            if take() != ")":
                raise ValueError(f"layout is missing a ')': {expr!r}")
            return sized(node)
        if not tok[0].isalpha():
            raise ValueError(f"layout expected a pane name, got {tok!r}: {expr!r}")
        return sized({"pane": tok})

    def seq(sub, sep, kind):
        items = [sub()]
        while peek() == sep:
            take()
            items.append(sub())
        return items[0] if len(items) == 1 else {"split": kind, "items": items}

    def row():
        return seq(atom, "|", "row")

    def stack():
        return seq(row, "/", "col")

    node = stack()
    if pos != len(toks):
        raise ValueError(f"layout has text after its end: {expr!r}")
    return node


def to_expr(node: dict, top: bool = True) -> str:
    if "pane" in node:
        text = node["pane"]
    else:
        sep = " | " if node["split"] == "row" else " / "
        text = sep.join(to_expr(item, False) for item in node["items"])
        if not top or "size" in node:
            text = f"({text})"
    return text + (f":{node['size']}" if "size" in node else "")


def pane_ids(node: dict) -> list:
    if "pane" in node:
        return [node["pane"]]
    return [pid for item in node["items"] for pid in pane_ids(item)]


def split(tree: dict, pid: str, new: str, kind: str) -> dict:
    def walk(node):
        if "pane" in node:
            if node["pane"] != pid:
                return node
            group = {"split": kind, "items": [{"pane": pid}, {"pane": new}]}
            return {**group, "size": node["size"]} if "size" in node else group
        items = []
        for item in (walk(i) for i in node["items"]):
            same = "split" in item and item["split"] == node["split"] and "size" not in item
            items.extend(item["items"] if same else [item])
        return {**node, "items": items}

    return walk(copy.deepcopy(tree))


def close(tree: dict, pid: str) -> dict:
    if tree.get("pane") == pid:
        raise ValueError("the last pane in a window cannot close")

    def walk(node):
        if "pane" in node:
            return node
        items = [walk(i) for i in node["items"] if i.get("pane") != pid]
        if len(items) == 1:
            only = {k: v for k, v in items[0].items() if k != "size"}
            return {**only, "size": node["size"]} if "size" in node else only
        return {**node, "items": items}

    return walk(copy.deepcopy(tree))


def resize(tree: dict, pid: str, delta: int) -> dict:
    tree = copy.deepcopy(tree)

    def walk(node):
        if "pane" in node:
            return False
        for item in node["items"]:
            if item.get("pane") == pid:
                sized = sum(i.get("size", 0) for i in node["items"])
                unsized = sum(1 for i in node["items"] if "size" not in i)
                current = item.get("size", max(5, 100 - sized) / max(1, unsized))
                item["size"] = int(max(5, min(95, round(current + delta))))
                return True
        return any(walk(i) for i in node["items"])

    walk(tree)
    return tree


def shares(node: dict) -> list:
    unsized = [i for i in node["items"] if "size" not in i]
    rest = max(1, 100 - sum(i.get("size", 0) for i in node["items"])) / max(1, len(unsized))
    return [i.get("size", rest) for i in node["items"]]
