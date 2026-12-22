#!/usr/bin/env python3
"""Exact decimal calculator, so nobody does arithmetic in their head.

  python3 calc.py "1200.00*0.026 + 48*0.10"     -> unrounded and rounded to cents
  python3 calc.py "round(4100*0.04) - 150"      -> round() is half-up to cents
Allowed: + - * / ( ) numbers, round(x), min(a,b), max(a,b), abs(x). No commas in numbers.
"""
import ast
import sys
from decimal import Decimal, getcontext

from books_lib import q

getcontext().prec = 40


def evaluate(expr):
    def go(n):
        if isinstance(n, ast.Expression):
            return go(n.body)
        if isinstance(n, ast.Constant) and type(n.value) in (int, float):
            return Decimal(ast.get_source_segment(src, n))
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, (ast.USub, ast.UAdd)):
            v = go(n.operand)
            return -v if isinstance(n.op, ast.USub) else v
        if isinstance(n, ast.BinOp):
            a, b = go(n.left), go(n.right)
            if isinstance(n.op, ast.Add):
                return a + b
            if isinstance(n.op, ast.Sub):
                return a - b
            if isinstance(n.op, ast.Mult):
                return a * b
            if isinstance(n.op, ast.Div):
                return a / b
        if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            args = [go(a) for a in n.args]
            f = {"round": lambda x: q(x), "min": min, "max": max, "abs": abs}.get(n.func.id)
            if f and args:
                return f(*args)
        raise ValueError("not allowed in a math expression: " + ast.dump(n)[:80])
    src = str(expr).strip()
    return go(ast.parse(src, mode="eval"))


if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit(__doc__)
    for e in sys.argv[1:]:
        v = evaluate(e)
        print(f"{e} = {v}  -> {q(v)}")
