"""Shared substring expression grammar. Implicit AND binds more tightly than NOT."""
from dataclasses import dataclass
from functools import lru_cache
import re


@dataclass(frozen=True)
class Expression:
    op: str
    value: str = ""
    left: "Expression | None" = None
    right: "Expression | None" = None

    def uses_trigrams(self):
        if self.op == "term":
            return len(self.value) >= 3
        return self.left is not None and (self.left.uses_trigrams() or self.right.uses_trigrams())

    def matches(self, fields):
        if self.op == "term":
            return any(self.value in field for field in fields)
        if self.op == "OR":
            return self.left.matches(fields) or self.right.matches(fields)
        if self.op == "NOT":
            return self.left.matches(fields) and not self.right.matches(fields)
        if self.op == "AND":
            return self.left.matches(fields) and self.right.matches(fields)
        return self.op == "all"


TOKEN = re.compile(r'"(?:[^"]|"")*"|[^"()\s]+|[()]|"')
PRECEDENCE = {"OR":1, "AND":2, "NOT":3, "implicit":4}


@lru_cache(maxsize=128)
def parse(text):
    values, operators = [], []
    operand = True

    def reduce():
        operator = operators.pop()
        right = values.pop()
        values.append(Expression("AND" if operator == "implicit" else operator,left=values.pop(),right=right))

    def push(operator):
        while operators and operators[-1] != "(" and PRECEDENCE[operators[-1]] >= PRECEDENCE[operator]:
            reduce()
        operators.append(operator)

    for match in TOKEN.finditer(text):
        token = match.group()
        upper = token.upper()
        if token == '"':
            return Expression("incomplete")
        if upper in ("AND","OR","NOT"):
            if operand:
                return Expression("incomplete")
            push(upper)
            operand = True
        elif token == ")":
            if operand or "(" not in operators:
                return Expression("incomplete")
            while operators[-1] != "(":
                reduce()
            operators.pop()
        else:
            if not operand:
                push("implicit")
            if token == "(":
                operators.append(token)
                operand = True
            else:
                term = token[1:-1].replace('""','"') if token.startswith('"') else token
                values.append(Expression("term",term.casefold()))
                operand = False
    if not values and not operators:
        return Expression("all")
    if operand or "(" in operators:
        return Expression("incomplete")
    while operators:
        reduce()
    return values[0]
