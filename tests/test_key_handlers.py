"""GTK ``key-pressed`` emits (controller, keyval, keycode, state) — four
arguments — so every bound handler must take exactly self + 4 parameters. An
over-long signature crashes on the first keypress, and because the exception
does not stop propagation the failure is silent: plain typing works while
Escape, Ctrl+Enter and every navigation key are dead.

Checked from the AST so the regression runs without a gi install.
"""

import ast
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src" / "omacatch"


def _key_handlers():
    """Yield (file, handler_name, param_count) for every key-pressed bind."""
    for path in sorted(SRC.glob("*.py")):
        tree = ast.parse(path.read_text())
        connects = set()
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "connect"
                    and node.args
                    and isinstance(node.args[0], ast.Constant)
                    and node.args[0].value == "key-pressed"):
                target = node.args[1]
                if isinstance(target, ast.Attribute):
                    connects.add(target.attr)
        funcs = {n.name: n for n in ast.walk(tree)
                 if isinstance(n, ast.FunctionDef)}
        for name in connects:
            if name in funcs:
                yield path.name, name, len(funcs[name].args.args)


def test_key_pressed_handlers_take_self_plus_four():
    bad = [
        f"{fname}:{name} declares {nargs} params (need self + 4)"
        for fname, name, nargs in _key_handlers()
        if nargs != 5
    ]
    assert not bad, bad


def test_key_pressed_handlers_exist():
    handlers = list(_key_handlers())
    assert handlers, "no key-pressed handlers found — the scan itself broke"
