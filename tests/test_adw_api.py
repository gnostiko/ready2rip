# SPDX-License-Identifier: GPL-3.0-or-later
"""Safety net: method calls on Adw/Gtk objects we construct exist on this library."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

gi = pytest.importorskip('gi')
gi.require_version('Gtk', '4.0')
gi.require_version('Adw', '1')
from gi.repository import Adw, Gtk

SRC = Path(__file__).resolve().parents[1] / 'src' / 'ready2rip'

_GENERIC_OK = {
    'connect',
    'disconnect',
    'emit',
    'get_property',
    'set_property',
    'set_data',
    'get_data',
    'notify',
    'bind_property',
    'freeze_notify',
    'thaw_notify',
    'handler_block',
    'handler_unblock',
    'handler_disconnect',
    'get_parent',
}


def _modules() -> list[Path]:
    files = [
        SRC / 'application.py',
        SRC / 'window.py',
        SRC / 'shortcuts.py',
        SRC / 'setup_dialog.py',
    ]
    files.extend(sorted((SRC / 'ui').glob('*.py')))
    return [p for p in files if p.is_file()]


def _cls_name(node: ast.AST) -> str | None:
    if isinstance(node, ast.Call):
        return _cls_name(node.func)
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        if node.value.id in ('Adw', 'Gtk'):
            return f'{node.value.id}.{node.attr}'
    if isinstance(node, ast.Subscript):
        return _cls_name(node.value)
    if isinstance(node, ast.Name) and node.id in ('Adw', 'Gtk'):
        return None
    if (
        isinstance(node, ast.Attribute)
        and isinstance(node.value, ast.Name)
        and node.value.id
        in (
            'Adw',
            'Gtk',
        )
    ):
        return f'{node.value.id}.{node.attr}'
    return None


def _bind_target(target: ast.AST, cls: str, types: dict[str, str]) -> None:
    if isinstance(target, ast.Name):
        types[target.id] = cls
    elif (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == 'self'
    ):
        types[f'self.{target.attr}'] = cls


def _ann_cls(ann: ast.AST) -> str | None:
    return _cls_name(ann)


def _function_findings(fn: ast.AST, path: Path) -> list[str]:
    types: dict[str, str] = {}
    missing: list[str] = []

    # Annotated arguments: row: Adw.SwitchRow
    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
        args = list(fn.args.args) + list(fn.args.kwonlyargs)
        if fn.args.vararg:
            args.append(fn.args.vararg)
        if fn.args.kwarg:
            args.append(fn.args.kwarg)
        for arg in args:
            if arg.annotation:
                cls = _ann_cls(arg.annotation)
                if cls:
                    types[arg.arg] = cls

    class Visitor(ast.NodeVisitor):
        def visit_AnnAssign(self, node: ast.AnnAssign) -> None:
            cls = _ann_cls(node.annotation) or (_cls_name(node.value) if node.value else None)
            if cls:
                _bind_target(node.target, cls, types)
            self.generic_visit(node)

        def visit_Assign(self, node: ast.Assign) -> None:
            cls = _cls_name(node.value)
            if cls:
                for t in node.targets:
                    _bind_target(t, cls, types)
            self.generic_visit(node)

        def visit_Call(self, node: ast.Call) -> None:
            func = node.func
            if isinstance(func, ast.Attribute):
                cls = None
                if isinstance(func.value, ast.Name):
                    cls = types.get(func.value.id)
                elif (
                    isinstance(func.value, ast.Attribute)
                    and isinstance(func.value.value, ast.Name)
                    and func.value.value.id == 'self'
                ):
                    cls = types.get(f'self.{func.value.attr}')
                if cls and func.attr not in _GENERIC_OK:
                    ns, _, name = cls.partition('.')
                    gicls = getattr(Adw if ns == 'Adw' else Gtk, name, None)
                    if gicls is not None and not hasattr(gicls, func.attr):
                        missing.append(
                            f'{path.relative_to(path.parents[2])}:{node.lineno} {cls}.{func.attr}'
                        )
            self.generic_visit(node)

        # Don't descend into nested functions with this type map.
        def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
            if node is fn:
                self.generic_visit(node)

        visit_AsyncFunctionDef = visit_FunctionDef

    Visitor().visit(fn)
    return missing


def test_adw_gtk_methods_we_call_exist() -> None:
    missing: list[str] = []
    for path in _modules():
        tree = ast.parse(path.read_text(encoding='utf-8'), filename=str(path))
        for node in tree.body:
            if isinstance(node, ast.ClassDef):
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        missing.extend(_function_findings(item, path))
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                missing.extend(_function_findings(node, path))
    assert missing == [], 'methods missing on this libadwaita/GTK:\n' + '\n'.join(missing)


def test_adw_toast_has_no_use_underline() -> None:
    """The crash at window_metadata.py:233 — Adw.Toast has no mnemonic API."""
    assert not hasattr(Adw.Toast, 'set_use_underline')
    assert not hasattr(Adw.Toast(), 'set_use_underline')
    assert hasattr(Adw.Toast, 'set_button_label')
    from ready2rip.ui.toasts import make_toast

    toast = make_toast('Applied “Fortitude”', timeout=6, button='Undo', on_button=lambda: None)
    assert toast.get_button_label() == 'Undo'
    assert toast.get_title() == 'Applied “Fortitude”'


def test_undo_toast_path_does_not_call_missing_apis() -> None:
    text = (SRC / 'ui' / 'window_metadata.py').read_text(encoding='utf-8')
    assert 'set_use_underline' not in text
    assert "button=_('Undo')" in text
    assert 'make_toast(' in text
    import ast

    for path in _modules():
        tree = ast.parse(path.read_text(encoding='utf-8'))
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr == 'set_use_underline':
                raise AssertionError(f'{path}:{node.lineno} calls set_use_underline')
