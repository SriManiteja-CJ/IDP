"""Tokenizer + Pratt parser for the rule expression language.

Grammar (lowest -> highest precedence):
    implication   a -> b                (NOT_APPLICABLE when a is false)
    or            a OR b
    and           a AND b
    not           NOT a
    comparison    == != < <= > >= ~= IN, NOT IN
    additive      + -
    multiplicative * /
    unary         -a
    postfix       f(x)  a.b  a[i]
    primary       number | 'string' | true | false | null | ident | [list] | (expr)

The AST is a tree of tuples so it can be cached and serialised:
    ("num", 1.0) ("str", "x") ("bool", True) ("null",) ("ident", "app")
    ("list", [..]) ("call", name, [args]) ("attr", obj, name) ("index", obj, idx)
    ("unop", op, a) ("binop", op, a, b) ("imply", a, b)
"""
from __future__ import annotations

import re
from functools import lru_cache


class ParseError(ValueError):
    def __init__(self, msg: str, pos: int = -1) -> None:
        super().__init__(f"{msg} (at {pos})" if pos >= 0 else msg)
        self.pos = pos


TOKEN_RX = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<num>\d+(?:\.\d+)?)
  | (?P<str>'(?:[^'\\]|\\.)*'|"(?:[^"\\]|\\.)*")
  | (?P<op>->|==|!=|<=|>=|~=|=|<|>|\(|\)|\[|\]|,|\.|\+|-|\*|/|%)
  | (?P<ident>[A-Za-z_][A-Za-z0-9_]*)
    """,
    re.VERBOSE,
)
KEYWORDS = {"AND", "OR", "NOT", "IN", "TRUE", "FALSE", "NULL"}


def tokenize(src: str) -> list[tuple[str, str, int]]:
    pos = 0
    out: list[tuple[str, str, int]] = []
    while pos < len(src):
        m = TOKEN_RX.match(src, pos)
        if not m:
            raise ParseError(f"unexpected character {src[pos]!r}", pos)
        kind = m.lastgroup or ""
        val = m.group(kind)
        if kind == "ident" and val.upper() in KEYWORDS:
            kind, val = "kw", val.upper()
        elif kind == "op" and val == "=":
            val = "=="
        if kind != "ws":
            out.append((kind, val, pos))
        pos = m.end()
    out.append(("eof", "", pos))
    return out


BP = {
    "->": 1,
    "OR": 2,
    "AND": 3,
    "==": 5, "!=": 5, "<": 5, "<=": 5, ">": 5, ">=": 5, "~=": 5, "IN": 5, "NOT IN": 5,
    "+": 6, "-": 6,
    "*": 7, "/": 7, "%": 7,
}


class _Parser:
    def __init__(self, src: str) -> None:
        self.toks = tokenize(src)
        self.i = 0

    def peek(self, k: int = 0):
        return self.toks[min(self.i + k, len(self.toks) - 1)]

    def next(self):
        t = self.toks[self.i]
        self.i += 1
        return t

    def expect(self, kind: str, val: str | None = None):
        t = self.next()
        if t[0] != kind or (val is not None and t[1] != val):
            raise ParseError(f"expected {val or kind}, got {t[1] or t[0]!r}", t[2])
        return t

    def infix_op(self) -> str | None:
        k, v, _ = self.peek()
        if k == "op" and v in BP:
            return v
        if k == "kw" and v in ("AND", "OR", "IN"):
            return v
        if k == "kw" and v == "NOT" and self.peek(1)[:2] == ("kw", "IN"):
            return "NOT IN"
        return None

    def parse(self):
        node = self.expr(0)
        if self.peek()[0] != "eof":
            t = self.peek()
            raise ParseError(f"unexpected token {t[1]!r}", t[2])
        return node

    def expr(self, rbp: int):
        left = self.prefix()
        while True:
            op = self.infix_op()
            if op is None or BP[op] <= rbp:
                break
            self.next()
            if op == "NOT IN":
                self.next()
            if op == "->":
                right = self.expr(BP[op] - 1)  # right associative
                left = ("imply", left, right)
            else:
                right = self.expr(BP[op])
                left = ("binop", op, left, right)
        return left

    def prefix(self):
        k, v, pos = self.next()
        if k == "num":
            node = ("num", float(v) if "." in v else int(v))
        elif k == "str":
            node = ("str", bytes(v[1:-1], "utf-8").decode("unicode_escape") if "\\" in v else v[1:-1])
        elif k == "kw" and v in ("TRUE", "FALSE"):
            node = ("bool", v == "TRUE")
        elif k == "kw" and v == "NULL":
            node = ("null",)
        elif k == "kw" and v == "NOT":
            return ("unop", "NOT", self.expr(4))
        elif k == "op" and v == "-":
            return ("unop", "-", self.expr(8))
        elif k == "op" and v == "(":
            node = self.expr(0)
            self.expect("op", ")")
        elif k == "op" and v == "[":
            items = []
            if not (self.peek()[0] == "op" and self.peek()[1] == "]"):
                while True:
                    items.append(self.expr(0))
                    if self.peek()[:2] == ("op", ","):
                        self.next()
                        continue
                    break
            self.expect("op", "]")
            node = ("list", items)
        elif k == "ident":
            if self.peek()[:2] == ("op", "("):
                self.next()
                args = []
                if not (self.peek()[0] == "op" and self.peek()[1] == ")"):
                    while True:
                        args.append(self.expr(0))
                        if self.peek()[:2] == ("op", ","):
                            self.next()
                            continue
                        break
                self.expect("op", ")")
                node = ("call", v, args)
            else:
                node = ("ident", v)
        else:
            raise ParseError(f"unexpected token {v or k!r}", pos)
        return self.postfix(node)

    def postfix(self, node):
        while True:
            k, v, _ = self.peek()
            if k == "op" and v == ".":
                self.next()
                t = self.next()
                if t[0] not in ("ident", "kw"):
                    raise ParseError("expected attribute name", t[2])
                name = t[1] if t[0] == "ident" else t[1].lower()
                if self.peek()[:2] == ("op", "("):
                    # method-call sugar: x.f(a) == f(x, a)
                    self.next()
                    args = [node]
                    if not (self.peek()[0] == "op" and self.peek()[1] == ")"):
                        while True:
                            args.append(self.expr(0))
                            if self.peek()[:2] == ("op", ","):
                                self.next()
                                continue
                            break
                    self.expect("op", ")")
                    node = ("call", name, args)
                else:
                    node = ("attr", node, name)
            elif k == "op" and v == "[":
                self.next()
                idx = self.expr(0)
                self.expect("op", "]")
                node = ("index", node, idx)
            else:
                return node


@lru_cache(maxsize=4096)
def parse(src: str):
    if not src or not src.strip():
        raise ParseError("empty expression")
    return _Parser(src).parse()


def referenced_symbols(ast) -> dict[str, set]:
    """Collect doc roles, app fields, parameters, lists and functions used (for authoring checks)."""
    out = {"docs": set(), "app": set(), "params": set(), "lists": set(), "functions": set()}

    def walk(n, parent_attr_chain=None):
        if not isinstance(n, tuple):
            return
        t = n[0]
        if t == "call":
            out["functions"].add(n[1])
            if n[1] == "doc" and n[2] and n[2][0][0] == "str":
                out["docs"].add(n[2][0][1])
            for a in n[2]:
                walk(a)
        elif t == "attr":
            chain = []
            cur = n
            while isinstance(cur, tuple) and cur[0] == "attr":
                chain.append(cur[2])
                cur = cur[1]
            if isinstance(cur, tuple) and cur[0] == "ident" and cur[1] == "app" and chain:
                out["app"].add(".".join(reversed(chain)))
            walk(cur)
        elif t == "ident":
            if re.match(r"^P\d{2}$", n[1]):
                out["params"].add(n[1])
            elif re.match(r"^L\d{2}$", n[1]):
                out["lists"].add(n[1])
        elif t in ("binop",):
            walk(n[2]); walk(n[3])
        elif t == "imply":
            walk(n[1]); walk(n[2])
        elif t == "unop":
            walk(n[2])
        elif t == "list":
            for x in n[1]:
                walk(x)
        elif t == "index":
            walk(n[1]); walk(n[2])

    walk(ast)
    return out
