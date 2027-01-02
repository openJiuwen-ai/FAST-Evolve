# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
"""README contracts for coding-agent status, the AtomGit mark, and PyPI images."""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVO = ROOT / "evo_trias"
PYPI_READMES = (EVO / "README.md", EVO / "README.zh.md")
PROJECT_READMES = (ROOT / "README.md", ROOT / "README.zh.md", *PYPI_READMES)

_IMG = re.compile(
    r"""<img\b[^>]*\bsrc=["']([^"']+)["']|!\[[^\]]*\]\(\s*<?([^)\s>]+)>?""",
    re.IGNORECASE,
)
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg")


def _image_srcs(text: str) -> list[str]:
    srcs: list[str] = []
    for html_src, md_src in _IMG.findall(text):
        src = html_src or md_src
        path = src.split("?", 1)[0].split("#", 1)[0].lower()
        if path.endswith(_IMAGE_SUFFIXES):
            srcs.append(src)
    return srcs


def _jiuwenswarm_rows(text: str) -> list[str]:
    return [line for line in text.splitlines() if line.startswith("|") and "JiuwenSwarm" in line]


def test_jiuwenswarm_support_status_is_current():
    """JiuwenSwarm is a registered harness; the support table must not still say planned."""
    for path in PYPI_READMES:
        rows = _jiuwenswarm_rows(path.read_text(encoding="utf-8"))
        assert rows, path.name
        for row in rows:
            assert "Planned" not in row
            assert "规划中" not in row
            assert "✅" in row


def test_project_readmes_name_jiuwenswarm_as_supported():
    for path in (ROOT / "README.md", ROOT / "README.zh.md"):
        text = path.read_text(encoding="utf-8")
        assert "JiuwenSwarm" in text
        assert "Planned" not in text
        assert "规划中" not in text


def test_readmes_carry_the_atomgit_mark():
    """G-Star applications expect the AtomGit logo linked to this repository."""
    for path in PROJECT_READMES:
        text = path.read_text(encoding="utf-8")
        assert 'alt="AtomGit"' in text
        assert "https://atomgit.com/openJiuwen/FAST-Evolve" in text
        assert "https://docs.gitcode.com/img/logo-AtomGit-light.png" in text


def test_pypi_readme_images_use_absolute_urls():
    """PyPI renders only the README text, so relative asset paths never load."""
    for path in PYPI_READMES:
        srcs = _image_srcs(path.read_text(encoding="utf-8"))
        assert srcs, path.name
        for src in srcs:
            assert src.startswith("https://"), f"{path.name}: {src}"
            assert not src.startswith("../"), src
