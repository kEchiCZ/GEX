"""news-engine podle role stroje (#1847): v prohlížení žádné collectory, klasifikace ani push."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

import pytest

from gexlens_engine import instance
from gexlens_engine.instance import DEFAULT_STATE, InstanceState, Role
from gexlens_news import __main__ as news_main
from gexlens_news.config import NewsSettings


def write_role(data_dir: Path, role: str, epoch: int = 0) -> None:
    local = data_dir / "local"
    local.mkdir(parents=True, exist_ok=True)
    (local / "instance.json").write_text(
        json.dumps({"role": role, "epoch": epoch, "changed_at": "2026-12-01T22:00:00Z"}),
        encoding="utf-8",
    )


class Stop(Exception):
    pass


class FakeActive:
    """Místo `_run_active` (collectory, klasifikace, push, zápisy do PG)."""

    def __init__(self, data_dir: Path, *, then: str | None) -> None:
        self.data_dir = data_dir
        self.calls: list[InstanceState] = []
        self.then = then

    async def __call__(
        self, settings: NewsSettings, state: InstanceState, shutdown: asyncio.Event
    ) -> InstanceState:
        self.calls.append(state)
        if self.then is None or len(self.calls) > 1:
            raise Stop
        write_role(self.data_dir, self.then, epoch=state.epoch + 1)
        return instance.read_instance(self.data_dir)


@pytest.fixture
def settings(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> NewsSettings:
    monkeypatch.setattr(instance, "seconds_to_next_minute", lambda now: 0.01)
    return NewsSettings(_env_file=None, data_dir=tmp_path)  # type: ignore[call-arg]


async def test_bez_souboru_bezi_aktivne_jako_dnes(
    settings: NewsSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeActive(tmp_path, then=None)
    monkeypatch.setattr(news_main, "_run_active", fake)

    with pytest.raises(Stop):
        await news_main.run(settings)

    assert fake.calls == [DEFAULT_STATE]


async def test_pri_startu_zapise_revizi_sluzby(
    settings: NewsSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Revize pro `/instance` (#1848) se zapíše i v prohlížení, ještě před čekáním na roli."""
    monkeypatch.setenv("GEXLENS_BUILD_SHA", "c" * 40)
    write_role(tmp_path, "viewer")
    monkeypatch.setattr(news_main, "_run_active", FakeActive(tmp_path, then=None))

    task = asyncio.create_task(news_main.run(settings))
    await asyncio.sleep(0.05)
    versions = instance.read_service_versions(tmp_path)
    task.cancel()

    assert versions["news-engine"].build_sha == "c" * 40


async def test_prohlizeni_nespusti_aktivni_beh_dokud_neni_aktivni(
    settings: NewsSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    write_role(tmp_path, "viewer", epoch=1)
    fake = FakeActive(tmp_path, then=None)
    monkeypatch.setattr(news_main, "_run_active", fake)

    task = asyncio.create_task(news_main.run(settings))
    await asyncio.sleep(0.1)  # ~10 simulovaných minut v prohlížení
    assert fake.calls == []
    assert not task.done()

    write_role(tmp_path, "active", epoch=2)
    with pytest.raises(Stop):
        await asyncio.wait_for(task, timeout=2.0)

    assert [(state.role, state.epoch) for state in fake.calls] == [(Role.ACTIVE, 2)]


async def test_aktivni_beh_po_prechodu_do_prohlizeni_ceka(
    settings: NewsSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Aktivní běh skončí rolí prohlížení → news-engine čeká, nový běh až s rolí aktivní."""
    fake = FakeActive(tmp_path, then="viewer")
    monkeypatch.setattr(news_main, "_run_active", fake)

    task = asyncio.create_task(news_main.run(settings))
    await asyncio.sleep(0.1)
    assert len(fake.calls) == 1
    assert not task.done()

    write_role(tmp_path, "active", epoch=5)
    with pytest.raises(Stop):
        await asyncio.wait_for(task, timeout=2.0)

    assert [state.role for state in fake.calls] == [Role.ACTIVE, Role.ACTIVE]


async def test_poskozeny_soubor_pri_startu_shodi_proces(
    settings: NewsSettings, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "instance.json").write_text("{", encoding="utf-8")
    fake = FakeActive(tmp_path, then=None)
    monkeypatch.setattr(news_main, "_run_active", fake)

    with pytest.raises(instance.InstanceError):
        await news_main.run(settings)

    assert fake.calls == []
