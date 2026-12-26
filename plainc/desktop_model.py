"""The bounded, serializable native desktop preview model."""

from dataclasses import dataclass
import json
from pathlib import Path
import re


@dataclass(frozen=True)
class Entry:
    field: str
    label: str
    required: str
    bounds: tuple

    def problem(self, value):
        if not value:
            return self.required
        low, high, message = self.bounds
        return "" if low <= len(value) <= high else message


@dataclass(frozen=True)
class Program:
    title: str
    save_name: str
    pages: dict
    first_page: str
    form_page: str
    entry: Entry
    save_button: str
    after_save: str


def portable_name(path):
    return isinstance(path, str) and bool(re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,39}\.json", path)) and path.split(".")[0].upper() not in {
        "CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))
    }


def unique_object(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def read_model(path):
    """Read the checked model shipped beside a packaged preview executable."""
    def text(value):
        return type(value) is str and bool(value)

    try:
        with Path(path).open("rb") as stream:
            data = stream.read(1_048_577)
        if len(data) > 1_048_576:
            raise ValueError
        raw = json.loads(data, object_pairs_hook=unique_object)
        if type(raw) is not dict or set(raw) != set(Program.__dataclass_fields__):
            raise ValueError
        fields = raw["entry"]
        if type(fields) is not dict or set(fields) != set(Entry.__dataclass_fields__):
            raise ValueError
        low, high, message = fields["bounds"]
        if not all(text(fields[key]) for key in ("field", "label", "required")) or type(low) is not int or type(high) is not int or not 1 <= low <= high <= 2000 or not text(message):
            raise ValueError
        fields["bounds"] = (low, high, message)
        raw["entry"] = Entry(**fields)
        pages = raw["pages"]
        if type(pages) is not dict or not 2 <= len(pages) <= 8 or not all(text(name) for name in pages):
            raise ValueError
        if not text(raw["title"]) or not text(raw["save_button"]) or not portable_name(raw["save_name"]) or not all(raw[key] in pages for key in ("first_page", "form_page", "after_save")):
            raise ValueError
        entries, buttons, values = [], [], 0
        for page, parts in pages.items():
            if type(parts) is not list:
                raise ValueError
            for part in parts:
                if type(part) is not list or not part:
                    raise ValueError
                kind, *args = part
                if kind == "heading" and len(args) == 1 and text(args[0]):
                    continue
                if kind == "link" and len(args) == 2 and text(args[0]) and args[1] in pages:
                    continue
                if kind == "entry" and not args:
                    entries.append(page)
                elif kind == "save" and not args:
                    buttons.append(page)
                elif kind == "value" and not args:
                    values += 1
                else:
                    raise ValueError
            pages[page] = tuple(tuple(part) for part in parts)
        if entries != [raw["form_page"]] or buttons != entries or not values:
            raise ValueError
        return Program(**raw)
    except (ValueError, TypeError, KeyError, UnicodeError, RecursionError):
        raise OSError("The packaged desktop model is invalid.") from None
