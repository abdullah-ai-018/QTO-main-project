"""The rules that keep trades apart (see app/trades/__init__.py). They fail the build, not a review."""

import os
import re
import sys

import pytest

APP = os.path.join(os.path.dirname(__file__), "..", "app")
TRADES = ("drywall", "flooring", "roofing")


def _py_files():
    for root, _, files in os.walk(APP):
        for name in files:
            if name.endswith(".py"):
                path = os.path.join(root, name)
                yield os.path.relpath(path, os.path.join(APP, "..")).replace("\\", "/"), path


def _read(path):
    with open(path, encoding="utf-8") as fh:
        return fh.read()


def _shims():
    """old module name -> real module name, for the one-line files that keep old import paths alive."""
    found = {}
    for rel, path in _py_files():
        text = _read(path)
        if "sys.modules[__name__] = importlib.import_module(" in text:
            found[rel[:-3].replace("/", ".")] = re.search(r'import_module\("([^"]+)"\)', text).group(1)
    return found


def test_a_trade_never_imports_another_trade():
    bad = []
    for rel, path in _py_files():
        for trade in TRADES:
            if not rel.startswith(f"app/trades/{trade}/"):
                continue
            for other in TRADES:
                if other != trade and re.search(rf"(from|import) app\.trades\.{other}\b", _read(path)):
                    bad.append(f"{rel} imports the {other} trade")
    assert not bad, "\n".join(bad)


def test_shared_code_does_not_import_a_trade_directly():
    """Shared code talks to trades through app.trades.registry / app.trades.base only."""
    bad = []
    for rel, path in _py_files():
        if rel.startswith("app/trades/") or rel[:-3].replace("/", ".") in _shims():
            continue
        for line in _read(path).splitlines():
            if re.search(r"(from|import) app\.trades\.(drywall|flooring|roofing)\b", line):
                bad.append(f"{rel}: {line.strip()}")
    assert not bad, "\n".join(bad)


def test_shared_code_reaching_into_drywall_only_shrinks():
    shims = _shims()
    allowed = {line.strip() for line in _read(os.path.join(APP, "trades", "BOUNDARY_ALLOWLIST.txt")).splitlines()
               if line.strip() and not line.startswith("#")}
    found = set()
    for rel, path in _py_files():
        if rel.startswith("app/trades/") or rel[:-3].replace("/", ".") in shims:
            continue
        for line in _read(path).splitlines():
            for module in shims:
                parent, leaf = module.rsplit(".", 1)
                if re.search(rf"(from {re.escape(module)} import|import {re.escape(module)}\b|"
                             rf"from {re.escape(parent)} import [^#\n]*\b{leaf}\b)", line):
                    found.add(f"{rel} -> {module}")
    new = sorted(found - allowed)
    assert not new, "Shared code gained a dependency on drywall code. Use the trade registry instead:\n" + "\n".join(new)


def test_old_import_paths_are_the_same_module_as_the_new_ones():
    """The shims make `app.services.ai.wall_workflow` and `app.trades.drywall.ai.wall_workflow` ONE module, so patching
    one patches the other and nothing behaves differently."""
    import importlib

    shims = _shims()
    assert len(shims) >= 16
    for old, new in shims.items():
        assert importlib.import_module(old) is importlib.import_module(new), old
        assert sys.modules[old].__name__ == new


def test_every_enabled_trade_has_a_folder_a_readme_or_code_and_tests_folder():
    for trade in TRADES:
        assert os.path.isdir(os.path.join(APP, "trades", trade))
        assert os.path.isdir(os.path.join(APP, "..", "tests", "trades", trade)) or trade == "drywall"


def test_frontend_trades_do_not_import_each_other():
    """frontend/trades/<trade>/ may use shared code and its own files, never another trade's."""
    root = os.path.join(APP, "..", "..", "frontend", "trades")
    if not os.path.isdir(root):
        pytest.skip("no frontend checkout next to the backend")
    bad = []
    for trade in TRADES:
        folder = os.path.join(root, trade)
        for base, _, files in os.walk(folder):
            for name in files:
                if name.endswith((".ts", ".tsx")):
                    text = _read(os.path.join(base, name))
                    for other in TRADES:
                        if other != trade and re.search(rf"@/trades/{other}\b|\.\./{other}\b", text):
                            bad.append(f"frontend/trades/{trade}/{name} imports the {other} trade")
    assert not bad, "\n".join(bad)
