# Copyright (c) Huawei Technologies Co., Ltd. 2026-2026. All rights reserved.
import pytest

from evotrias.utils import io


class _Recorder:
    """Stand-in for ``evotrias.logger.logger`` that keeps every message by level."""

    def __init__(self):
        self.records: list[tuple[str, str]] = []

    def messages(self, level: str) -> list[str]:
        return [msg for lvl, msg in self.records if lvl == level]

    @property
    def warnings(self) -> list[str]:
        return self.messages("warning")

    def debug(self, msg, **kwargs):
        self.records.append(("debug", msg))

    def info(self, msg, **kwargs):
        self.records.append(("info", msg))

    def warning(self, msg, **kwargs):
        self.records.append(("warning", msg))

    def error(self, msg, **kwargs):
        self.records.append(("error", msg))

    def critical(self, msg, **kwargs):
        self.records.append(("critical", msg))


@pytest.fixture
def log(monkeypatch):
    # evotrias.logger writes to ./.evotrias/logs relative to cwd and does not
    # propagate, so swap it for a recorder instead of relying on caplog.
    rec = _Recorder()
    monkeypatch.setattr(io, "logger", rec)
    return rec


@pytest.fixture(autouse=True)
def _jiuwenswarm_data_root(monkeypatch, tmp_path_factory):
    """Point jiuwenswarm's data root at a throwaway directory for every test.

    jiuwenswarm's fixed workspace is the host's data root (``~/.jiuwenswarm`` by
    default): setup writes there and the launcher falls back to it, so a test must
    never see -- or write into -- the developer's real instance.  Tests that care
    about the root set it themselves.
    """
    monkeypatch.setenv("JIUWENSWARM_DATA_DIR", str(tmp_path_factory.mktemp("jiuwenswarm-data")))
    monkeypatch.delenv("JIUWENSWARM_HOME", raising=False)
