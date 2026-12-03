# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""``install(harness, workspace)``: set a workspace up for one harness (design.md §6.3).

Each install entry is applied by the strategy of its ``InstallMode``.  Every strategy takes
``(src, dst, context)``; none deletes anything.
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Callable, Iterator
from importlib.resources import files
from importlib.resources.abc import Traversable
from pathlib import Path
from typing import Any

from jinja2 import Environment, StrictUndefined

from evotrias.enums_and_consts import InstallMode
from evotrias.setup.harness.base import Harness
from evotrias.setup.workspace import ACTIVE_HARNESS, write_active_harness
from evotrias.utils.io import read_json, write_json_atomic

TEMPLATES = files("evotrias") / "templates"

_env = Environment(
    undefined=StrictUndefined,
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
    autoescape=False,
)


def render_jinja(src: Traversable | Path, dst: Path, context: dict[str, Any]) -> None:
    """Render/copy every file under the directory ``src`` into ``dst``: ``*.jinja`` files are rendered
    and lose the suffix, everything else is copied."""
    suffix = ".jinja"
    for entry in sorted(src.iterdir(), key=lambda e: e.name):
        if entry.is_dir():
            render_jinja(entry, dst / entry.name, context)
            continue
        dst.mkdir(parents=True, exist_ok=True)
        if entry.name.endswith(suffix):
            source = entry.read_bytes().decode("utf-8").replace("\r\n", "\n")
            text = _env.from_string(source).render(context)
            (dst / entry.name.removesuffix(suffix)).write_bytes(text.encode("utf-8"))
        else:
            (dst / entry.name).write_bytes(entry.read_bytes())


def merge_json_data(user: Any, template: Any) -> Any:
    """Objects merge key by key; arrays get the template's elements not already present; anything
    else (scalars, mismatched types) takes the template's value.  Neither input is modified."""
    if isinstance(user, dict) and isinstance(template, dict):
        merged = dict(user)
        for key, value in template.items():
            merged[key] = merge_json_data(user[key], value) if key in user else value
        return merged
    if isinstance(user, list) and isinstance(template, list):
        return user + [item for item in template if item not in user]
    return template


def merge_json(src: Traversable | Path, dst: Path, context: dict[str, Any]) -> None:
    """Merge the JSON file ``src`` into ``dst``; an unreadable or non-object ``dst`` counts as empty.
    ``dst`` is rewritten only when the merge changes it, keeping the user's key order."""
    user = read_json(dst, {})
    merged = merge_json_data(user, json.loads(src.read_text(encoding="utf-8")))
    if merged != user or not dst.exists():
        write_json_atomic(dst, merged, sort_keys=False)


def _merge_yaml_node(user: Any, template: Any) -> tuple[Any, bool]:
    """Merge ``template`` into ``user`` in place, ruamel-node aware; return (merged, changed).

    Same semantics as ``merge_json_data`` -- objects merge key by key, arrays get the
    template's elements not already present, anything else takes the template's value.
    Mutates ``user`` in place (never copies it) so ruamel's CommentedMap/CommentedSeq keep
    the user's comments and key order.
    """
    if isinstance(user, dict) and isinstance(template, dict):
        changed = False
        for key, value in template.items():
            if key in user:
                merged, child_changed = _merge_yaml_node(user[key], value)
                if merged is not user[key]:
                    user[key] = merged
                changed = changed or child_changed
            else:
                user[key] = value
                changed = True
        return user, changed
    if isinstance(user, list) and isinstance(template, list):
        added = [item for item in template if item not in user]
        if not added:
            return user, False
        user.extend(added)
        return user, True
    if user == template:
        return user, False
    return template, True


def merge_yaml(src: Traversable | Path, dst: Path, context: dict[str, Any]) -> None:
    """Merge the YAML file ``src`` into ``dst``, preserving the user's comments and key order.

    ``dst`` is loaded round-trip (ruamel ``typ='rt'``) and the template's keys are merged
    in place with ``merge_json_data`` semantics; it is rewritten atomically, and only when
    the merge changes it.  When ``dst`` cannot be parsed, nothing is written: the template
    is printed for the user to merge by hand, so the user's file is never damaged.
    """
    from ruamel.yaml import YAML

    yaml = YAML()  # round-trip: keeps comments, key order and quoting
    yaml.preserve_quotes = True
    template_text = src.read_text(encoding="utf-8")
    try:
        template = yaml.load(template_text)
    except Exception as exc:  # a broken template is a packaging bug; fail loudly
        raise ValueError(f"merge_yaml: template {src} is not valid YAML") from exc
    if template is None:
        return
    try:
        user = yaml.load(dst.read_text(encoding="utf-8")) if dst.exists() else None
    except Exception as exc:
        print(
            f"warning: could not parse {dst} ({exc}).\n"
            f"Nothing was changed. Merge the following into it by hand:\n\n{template_text}",
            file=sys.stderr,
        )
        return
    if user is None:
        merged, changed = template, True
    elif isinstance(user, dict) and isinstance(template, dict):
        merged, changed = _merge_yaml_node(user, template)
    else:
        print(
            f"warning: {dst} top level is not a mapping; nothing was changed.\n"
            f"Merge the following into it by hand:\n\n{template_text}",
            file=sys.stderr,
        )
        return
    if not changed and dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        yaml.dump(merged, handle)
    os.replace(tmp, dst)


def _dotenv_key(line: str) -> str | None:
    """The key a ``KEY=VALUE`` line assigns (an ``export`` prefix allowed), else None."""
    stripped = line.strip()
    if not stripped or stripped.startswith("#") or "=" not in stripped:
        return None
    key = stripped.split("=", 1)[0].strip()
    key = key.removeprefix("export ").strip()
    return key or None


def merge_dotenv(src: Traversable | Path, dst: Path, context: dict[str, Any]) -> None:
    """Merge the ``KEY=VALUE`` lines of ``src`` into the dotenv file ``dst``.

    Each template key is set in place where ``dst`` already assigns it (every occurrence) and
    appended otherwise; every other line -- comments, blank lines, other keys -- is kept
    byte for byte, line endings included.  Comments in the template are not copied.  ``dst``
    is rewritten atomically, and only when the merge changes it.
    """
    wanted: dict[str, str] = {}
    for line in src.read_text(encoding="utf-8").splitlines():
        key = _dotenv_key(line)
        if key is not None:
            wanted[key] = line.strip()
    # bytes, not read_text: universal newlines would turn the user's CRLF into LF
    original = dst.read_bytes().decode("utf-8") if dst.exists() else ""
    lines = original.splitlines(keepends=True)
    newline = "\r\n" if original.count("\r\n") > original.count("\n") / 2 else "\n"
    seen: set[str] = set()
    for index, line in enumerate(lines):
        key = _dotenv_key(line)
        if key in wanted:
            ending = line[len(line.rstrip("\r\n")) :]
            lines[index] = wanted[key] + ending
            seen.add(key)
    missing = [assignment for key, assignment in wanted.items() if key not in seen]
    if missing:
        if lines and not lines[-1].endswith(("\n", "\r")):
            lines[-1] += newline
        lines.extend(assignment + newline for assignment in missing)
    merged = "".join(lines)
    if merged == original and dst.exists():
        return
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f".{dst.name}.{os.getpid()}.tmp")
    tmp.write_bytes(merged.encode("utf-8"))
    os.replace(tmp, dst)


def overwrite(src: Traversable | Path, dst: Path, context: dict[str, Any]) -> None:
    """Copy the file ``src`` to ``dst`` byte for byte."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    dst.write_bytes(src.read_bytes())


STRATEGIES: dict[InstallMode, Callable[[Traversable | Path, Path, dict[str, Any]], None]] = {
    InstallMode.RENDER_JINJA: render_jinja,
    InstallMode.MERGE_JSON: merge_json,
    InstallMode.MERGE_YAML: merge_yaml,
    InstallMode.MERGE_DOTENV: merge_dotenv,
    InstallMode.OVERWRITE: overwrite,
}


def install(harness: Harness, workspace: Path) -> Iterator[str]:
    """Apply the install entries of ``harness`` to ``workspace`` one by one, then record it as the
    active harness.  Yields each step's destination once the step is done, so a caller can show
    progress.  Lazy: nothing is installed unless the caller iterates.  Files outside the template
    list are never touched or deleted."""
    context = harness.template_context()
    for src, dst, mode in harness.install_entries:
        STRATEGIES[mode](TEMPLATES / src, workspace / dst, context)
        yield dst
    write_active_harness(workspace, harness.name)
    yield ACTIVE_HARNESS.as_posix()
