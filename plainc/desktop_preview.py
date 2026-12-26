"""Compile a deliberately small subset of checked app screens for a desktop host."""

from pathlib import Path

from .app import new_app
from .core import Assign, Builtin, Concat, Eval, Handler, Persist, Print, Text, Var
from .errors import EngError
from .desktop_model import Entry, Program, portable_name
from .parser import parse_program, starts_with_word
from .syntax import split_sentences


def _label(node):
    if type(node) is Text:
        return node.value
    if type(node) is Concat and all(type(x) is Text for x in node.parts):
        return "".join(x.value for x in node.parts)
    return None


def _builtin(node, name):
    return node.args if type(node) is Builtin and node.name == name else []


def _user(node):
    return node.name if type(node) is Var and node.scope == "user" else None


def compile_desktop(source, file):
    """Check the existing language first, then translate authored UI markers only."""
    import engc

    def unsupported(node, message):
        raise EngError("Desktop preview: " + message, getattr(node, "line", 0), file)

    for s in split_sentences(source, file):
        if starts_with_word(s.text, "use"):
            unsupported(s, "package and module imports are not supported.")
    meta = {}
    root, _ = parse_program(source, file, as_written=True, _app_metadata=meta)
    defaults = new_app()
    if not meta or (set(meta) - set(defaults)) or any(
            meta.get(k) != value for k, value in defaults.items() if k not in ("line", "name")
    ):
        unsupported(None, "only ordinary local screens are supported; app settings and access rules are not.")
    engc.compile_source(source, file)  # check real Plain semantics; do not run the web program
    title = None
    path = None
    pages = {}
    taps = {}
    for node in root:
        if type(node) is Eval:
            args = _builtin(node.expr, "app_name")
            if len(args) == 1 and _label(args[0]) and title is None:
                title = _label(args[0])
                continue
        if type(node) is Persist and path is None:
            path = _label(node.path)
            if portable_name(path):
                continue
            unsupported(node, "memory needs a portable literal .json basename.")
        if type(node) is Handler:
            for label, target in (("app_screen", pages), ("app_tap", taps)):
                args = _builtin(node.cond, label)
                if len(args) == 1 and _label(args[0]) and _label(args[0]) not in target:
                    target[_label(args[0])] = node
                    break
            else:
                unsupported(node, "only named screens and taps are supported.")
            continue
        unsupported(node, "only an app name, literal local memory, screens and one save tap are supported.")
    if not title or not path or not 2 <= len(pages) <= 8 or len(taps) != 1:
        unsupported(None, "write an app name, local memory, 2 to 8 screens and one save tap.")
    save_button, handler = next(iter(taps.items()))
    if len(handler.body) != 2 or type(handler.body[0]) is not Assign or type(handler.body[1]) is not Eval:
        unsupported(handler, "write one text assignment followed by a screen jump in the save tap.")
    assign, goto = handler.body
    source_field, record = _user(assign.expr), _user(assign.target)
    jump = _builtin(goto.expr, "app_goto")
    after_save = _label(jump[0]) if len(jump) == 1 else None
    if not source_field or not record or source_field == record or after_save not in pages:
        unsupported(handler, "save their text draft to a separate value, then go to a known screen.")

    compiled = {}
    entry = None
    form = None
    buttons = []
    record_views = 0
    for page, handler in pages.items():
        parts = []
        for node in handler.body:
            if type(node) is Print and len(node.parts) == 1 and _user(node.parts[0]) == record:
                parts.append(("value",))
                record_views += 1
                continue
            args = _builtin(node.expr, "app_show") if type(node) is Eval else []
            kind = _label(args[0]) if args else None
            label = _label(args[1]) if len(args) >= 2 else None
            if kind in ("title", "heading") and len(args) == 2 and label:
                parts.append(("heading", label))
                continue
            if kind == "link" and len(args) == 3 and label:
                href = _builtin(args[2], "app_href")
                target = _label(href[0]) if len(href) == 1 else None
                if target in pages:
                    parts.append(("link", label, target))
                    continue
            if kind == "button" and len(args) == 2 and label == save_button:
                buttons.append(page)
                parts.append(("save",))
                continue
            if kind == "text box" and len(args) == 9 and label and _user(args[2]) == source_field and entry is None:
                rules = [_label(rule) for rule in args[3:]]
                if rules[0] == "required" and rules[2] == "letters" and rules[1] and rules[5] and all(rule is not None for rule in rules):
                    lo, hi = rules[3:5]
                    if lo.isascii() and lo.isdecimal() and hi.isascii() and hi.isdecimal() and 1 <= int(lo) <= int(hi) <= 2000:
                        entry = Entry(source_field, label, rules[1], (int(lo), int(hi), rules[5]))
                        parts.append(("entry",))
                        form = page
                        continue
            unsupported(node, "use static headings, local links, one required text box with bounds, the save button, or the saved value.")
        compiled[page] = tuple(parts)
    if entry is None or buttons != [form] or not record_views:
        unsupported(None, "the form needs one matching button and at least one screen must display the saved value.")
    return Program(title, path, compiled, next(iter(pages)), form, entry, save_button, after_save)


def load_desktop(path):
    path = Path(path)
    return compile_desktop(path.read_text(encoding="utf-8"), str(path))
