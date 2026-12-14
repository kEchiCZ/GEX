"""Role stroje aktivní / prohlížení a nastavení stroje (#1847, ADR-0063 body 2, 3 a 12)."""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
import os
import re
import signal
import sys
from pathlib import Path

import pytest

from gexlens_engine import __main__ as engine_main
from gexlens_engine import instance
from gexlens_engine.config import Settings
from gexlens_engine.instance import (
    DEFAULT_STATE,
    STOP_FLUSH_TIMEOUT_S,
    EngineStopped,
    InstanceError,
    Role,
    RoleGate,
    install_stop_signal,
    overlay_machine_settings,
    read_engine_stopped,
    read_instance,
    read_machine_settings,
    run_viewer,
    stop_active,
    stop_point,
    watch_role,
    write_engine_stopped,
)
from gexlens_engine.runtime_settings import apply_connection_settings

T0 = dt.datetime(2026, 12, 2, 15, 30, tzinfo=dt.UTC)


def write_role(data_dir: Path, role: str, epoch: int = 0) -> None:
    """Soubor v tvaru, který zakládá bootstrap serveru (#1802) a bude psát API (F16)."""
    local = data_dir / "local"
    local.mkdir(parents=True, exist_ok=True)
    (local / "instance.json").write_text(
        json.dumps({"role": role, "epoch": epoch, "changed_at": "2026-11-20T14:40:29Z"}),
        encoding="utf-8",
    )


def tree(data_dir: Path) -> dict[str, tuple[int, int]]:
    """Spy na `data/`: každý soubor s velikostí a mtime; zápis cokoli změní."""
    return {
        str(path.relative_to(data_dir)): (path.stat().st_size, path.stat().st_mtime_ns)
        for path in sorted(data_dir.rglob("*"))
        if path.is_file()
    }


class FakePublisher:
    """Zaznamená /status i kanály; `publish` (alerty) se v prohlížení volat nesmí."""

    def __init__(self) -> None:
        self.statuses: list[dict[str, object]] = []
        self.published: list[tuple[str, dict[str, object]]] = []

    async def status(self, **fields: object) -> None:
        self.statuses.append(fields)

    async def publish(self, channel: str, data: dict[str, object]) -> None:
        self.published.append((channel, data))


# --- stav stroje ---------------------------------------------------------------------------


def test_bez_souboru_je_role_aktivni(tmp_path: Path) -> None:
    assert read_instance(tmp_path) == DEFAULT_STATE
    assert DEFAULT_STATE.role is Role.ACTIVE
    assert DEFAULT_STATE.present is False


def test_tvar_z_bootstrapu_serveru(tmp_path: Path) -> None:
    write_role(tmp_path, "viewer", epoch=3)

    state = read_instance(tmp_path)

    assert state.role is Role.VIEWER
    assert state.epoch == 3
    assert state.changed_at == dt.datetime(2026, 11, 20, 14, 40, 29, tzinfo=dt.UTC)
    assert state.present is True


@pytest.mark.parametrize(
    "content",
    [
        "{nedokončený",
        "[]",
        json.dumps({"epoch": 1}),
        json.dumps({"role": "standby"}),
        json.dumps({"role": "active", "epoch": -1}),
        json.dumps({"role": "active", "epoch": True}),
        json.dumps({"role": "active", "changed_at": "2026-11-20T14:40:29"}),
        json.dumps({"role": "active", "changed_at": 5}),
    ],
)
def test_neplatny_soubor_je_chyba_ne_odhad(tmp_path: Path, content: str) -> None:
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "instance.json").write_text(content, encoding="utf-8")

    with pytest.raises(InstanceError):
        read_instance(tmp_path)


# --- nastavení stroje (past #446/#992) -----------------------------------------------------


def write_machine(data_dir: Path, values: dict[str, object]) -> None:
    (data_dir / "local").mkdir(parents=True, exist_ok=True)
    (data_dir / "local" / "instance_settings.json").write_text(json.dumps(values), encoding="utf-8")


def test_nastaveni_stroje_bez_souboru_je_none(tmp_path: Path) -> None:
    assert read_machine_settings(tmp_path) is None
    assert instance.read_machine_file(tmp_path) is None


def test_nastaveni_stroje_vraci_jen_adresu_ibkr(tmp_path: Path) -> None:
    write_machine(
        tmp_path,
        {"ibkr_host": " ib-gateway ", "ibkr_port": 4003, "peer_url": "https://jinde"},
    )

    assert read_machine_settings(tmp_path) == {"ibkr_host": "ib-gateway", "ibkr_port": 4003}


@pytest.mark.parametrize(
    "values",
    [
        {"ibkr_host": ""},
        {"ibkr_host": 7},
        {"ibkr_port": 0},
        {"ibkr_port": "4003"},
        {"ibkr_port": True},
        {"ibkr_client_id": 1000},
    ],
)
def test_neplatne_nastaveni_stroje_je_chyba(tmp_path: Path, values: dict[str, object]) -> None:
    write_machine(tmp_path, values)

    with pytest.raises(InstanceError):
        read_machine_settings(tmp_path)


def test_nastaveni_stroje_prebiji_pg(tmp_path: Path) -> None:
    """Obnova DB z druhého stroje přinese jeho adresu IBKR; soubor stroje vyhraje."""
    settings = Settings(_env_file=None, ibkr_host="127.0.0.1", ibkr_port=7496, ibkr_client_id=1)  # type: ignore[call-arg]
    write_machine(tmp_path, {"ibkr_host": "ib-gateway", "ibkr_port": 4003, "ibkr_client_id": 7})
    stored_pg: dict[str, object] = {"ibkr_host": "host.docker.internal", "ibkr_port": 4001}

    machine = read_machine_settings(tmp_path)
    assert machine is not None
    assert apply_connection_settings(settings, machine) is True
    changed = apply_connection_settings(settings, overlay_machine_settings(stored_pg, machine))

    assert changed is False
    assert (settings.ibkr_host, settings.ibkr_port, settings.ibkr_client_id) == (
        "ib-gateway",
        4003,
        7,
    )


def test_bez_souboru_plati_pg_jako_dnes(tmp_path: Path) -> None:
    settings = Settings(_env_file=None, ibkr_host="127.0.0.1", ibkr_port=7496)  # type: ignore[call-arg]
    stored_pg: dict[str, object] = {"ibkr_host": "host.docker.internal", "ibkr_port": 4001}

    merged = overlay_machine_settings(stored_pg, read_machine_settings(tmp_path))

    assert merged == stored_pg
    assert apply_connection_settings(settings, merged) is True
    assert (settings.ibkr_host, settings.ibkr_port) == ("host.docker.internal", 4001)


def test_se_souborem_se_adresa_ibkr_z_pg_nebere(tmp_path: Path) -> None:
    """Klíč, který v souboru chybí, nesmí doplnit DB obnovená z druhého stroje (#1848):
    platí pro něj `.env` (výchozí `Settings`), ostatní nastavení z PG zůstanou."""
    settings = Settings(_env_file=None, ibkr_host="127.0.0.1", ibkr_port=7496, ibkr_client_id=1)  # type: ignore[call-arg]
    write_machine(tmp_path, {"ibkr_host": "ib-gateway"})
    stored_pg: dict[str, object] = {
        "ibkr_host": "host.docker.internal",
        "ibkr_port": 4001,
        "ibkr_client_id": 9,
        "batch_size": 40,
    }

    merged = overlay_machine_settings(stored_pg, read_machine_settings(tmp_path))

    assert merged == {"ibkr_host": "ib-gateway", "batch_size": 40}
    apply_connection_settings(settings, merged)
    assert (settings.ibkr_host, settings.ibkr_port, settings.ibkr_client_id) == (
        "ib-gateway",
        7496,
        1,
    )


def test_neplatna_adresa_druheho_stroje_sber_nezastavi(tmp_path: Path) -> None:
    write_machine(tmp_path, {"ibkr_port": 4003, "peer_url": "ftp://x", "ibkr_on_server": "ano"})

    assert read_machine_settings(tmp_path) == {"ibkr_port": 4003}
    with pytest.raises(InstanceError):
        instance.read_machine_file(tmp_path)


def test_zapis_nastaveni_stroje(tmp_path: Path) -> None:
    write_machine(tmp_path, {"ibkr_port": 4003, "budouci_klic": 1})

    saved = instance.write_machine_settings(
        tmp_path,
        {
            "ibkr_host": " ib-gateway ",
            "peer_url": "https://server.example/",
            "ibkr_on_server": True,
        },
    )

    assert saved == {
        "ibkr_host": "ib-gateway",
        "ibkr_port": 4003,
        "ibkr_on_server": True,
        "peer_url": "https://server.example",
    }
    raw = json.loads((tmp_path / "local" / "instance_settings.json").read_text(encoding="utf-8"))
    assert raw["budouci_klic"] == 1  # neznámý klíč souboru zůstane
    assert not list((tmp_path / "local").glob("*.tmp"))  # dočasný soubor po os.replace zmizí

    assert instance.write_machine_settings(tmp_path, {"ibkr_port": None}) == {
        "ibkr_host": "ib-gateway",
        "ibkr_on_server": True,
        "peer_url": "https://server.example",
    }


@pytest.mark.parametrize(
    "updates",
    [{"ibkr_port": 0}, {"ibkr_port": "4003"}, {"peer_url": "server"}, {"batch_size": 10}],
)
def test_neplatny_zapis_nastaveni_stroje_soubor_nezmeni(
    tmp_path: Path, updates: dict[str, object]
) -> None:
    write_machine(tmp_path, {"ibkr_port": 4003})
    before = (tmp_path / "local" / "instance_settings.json").read_bytes()

    with pytest.raises(InstanceError):
        instance.write_machine_settings(tmp_path, updates)

    assert (tmp_path / "local" / "instance_settings.json").read_bytes() == before


def test_migrace_z_pg_prevede_hodnoty_jako_engine(tmp_path: Path) -> None:
    """Migrace nezmění, kam se engine připojuje: převede a sevře hodnoty jako poll z PG."""
    stored_pg: dict[str, object] = {
        "ibkr_host": " host.docker.internal ",
        "ibkr_port": "4001",  # text z dřívějšího UI engine převedl
        "ibkr_client_id": 1500.0,  # engine sevřel na 999
        "theme": "dark",
    }
    settings = Settings(_env_file=None, ibkr_host="127.0.0.1", ibkr_port=7496, ibkr_client_id=1)  # type: ignore[call-arg]
    apply_connection_settings(settings, stored_pg)
    engine_used = (settings.ibkr_host, settings.ibkr_port, settings.ibkr_client_id)

    migrated = instance.migrate_machine_settings(tmp_path, stored_pg)

    assert migrated == {
        "ibkr_host": "host.docker.internal",
        "ibkr_port": 4001,
        "ibkr_client_id": 999,
    }
    assert read_machine_settings(tmp_path) == migrated
    assert tuple(migrated[key] for key in instance.IBKR_KEYS) == engine_used


def test_migrace_vynecha_hodnotu_kterou_engine_ignoroval(tmp_path: Path) -> None:
    assert instance.migrate_machine_settings(tmp_path, {"ibkr_host": " ", "ibkr_port": "x"}) == {}


def test_migrace_bez_hodnot_v_pg_zalozi_prazdny_soubor(tmp_path: Path) -> None:
    """Prázdný soubor je značka hotové migrace: adresa IBKR pak platí z `.env`, ne z PG."""
    assert instance.migrate_machine_settings(tmp_path, {}) == {}
    assert read_machine_settings(tmp_path) == {}


# --- zápis role (F16 #1848, ADR-0063 bod 6) --------------------------------------------------


def test_aktivace_zvedne_epochu_nad_druhy_stroj(tmp_path: Path) -> None:
    write_role(tmp_path, "viewer", epoch=2)

    state, changed = instance.write_role(tmp_path, Role.ACTIVE, peer_epoch=5, now=lambda: T0)

    assert changed is True
    assert (state.role, state.epoch, state.changed_at) == (Role.ACTIVE, 6, T0)
    assert read_instance(tmp_path) == state


def test_aktivace_bez_epochy_druheho_stroje_zvedne_vlastni(tmp_path: Path) -> None:
    write_role(tmp_path, "viewer", epoch=2)

    state, _ = instance.write_role(tmp_path, Role.ACTIVE, now=lambda: T0)

    assert state.epoch == 3


def test_deaktivace_epochu_nemeni(tmp_path: Path) -> None:
    write_role(tmp_path, "active", epoch=4)

    state, changed = instance.write_role(tmp_path, Role.VIEWER, peer_epoch=9, now=lambda: T0)

    assert changed is True
    assert (state.role, state.epoch) == (Role.VIEWER, 4)
    raw = json.loads((tmp_path / "local" / "instance.json").read_text(encoding="utf-8"))
    assert raw == {"role": "viewer", "epoch": 4, "changed_at": "2026-12-02T15:30:00Z"}


def test_tataz_role_nic_nezapise(tmp_path: Path) -> None:
    state, changed = instance.write_role(tmp_path, Role.ACTIVE, peer_epoch=3)

    assert changed is False
    assert state == DEFAULT_STATE
    assert not (tmp_path / "local" / "instance.json").exists()


def test_zapis_role_nad_poskozenym_souborem_je_chyba(tmp_path: Path) -> None:
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "instance.json").write_text("{", encoding="utf-8")

    with pytest.raises(InstanceError):
        instance.write_role(tmp_path, Role.ACTIVE)


# --- brána role ----------------------------------------------------------------------------


def test_brana_pozna_zmenu_role(tmp_path: Path) -> None:
    gate = RoleGate(tmp_path, read_instance(tmp_path))
    assert gate.poll().role is Role.ACTIVE

    write_role(tmp_path, "viewer", epoch=2)

    assert gate.poll().role is Role.VIEWER
    assert gate.state.epoch == 2


def test_brana_pri_poskozenem_souboru_drzi_posledni_roli(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    write_role(tmp_path, "active", epoch=4)
    gate = RoleGate(tmp_path, read_instance(tmp_path))
    (tmp_path / "local" / "instance.json").write_text("{", encoding="utf-8")

    with caplog.at_level(logging.ERROR):
        state = gate.poll()

    assert state.role is Role.ACTIVE
    assert state.epoch == 4
    assert "nejde přečíst" in caplog.text


def test_status_nese_roli_epochu_a_posledni_minutu(tmp_path: Path) -> None:
    gate = RoleGate(tmp_path, read_instance(tmp_path))
    gate.record_cycle([("ES", object()), ("NQ", None)], T0)

    assert gate.status_fields() == {
        "role": "active",
        "epoch": 0,
        "last_written_minute": {"ES": "2026-12-02T15:30:00Z"},
    }


# --- potvrzení zastavení a přechod aktivní → prohlížení --------------------------------------


def test_engine_stopped_tam_a_zpet(tmp_path: Path) -> None:
    stopped = EngineStopped(
        stopped_at=T0,
        epoch=5,
        role_changed_at=T0 - dt.timedelta(seconds=20),
        last_written_minute={"ES": T0 - dt.timedelta(minutes=1)},
        flushed=True,
    )

    path = write_engine_stopped(tmp_path, stopped)

    assert path == tmp_path / "local" / "engine_stopped.json"
    assert read_engine_stopped(tmp_path) == stopped
    assert list((tmp_path / "local").glob("*.tmp")) == []


async def test_prechod_uprostred_minuty_dopise_minutu_a_dal_nezapisuje(tmp_path: Path) -> None:
    """Smyčka enginu se ptá na roli na začátku minuty, stejně jako `main()`.

    Role se přepne během zápisu minuty 2: minuta 2 se dopíše, vznikne engine_stopped.json
    s minutou 2 a minuta 3 se nezapíše.
    """
    gate = RoleGate(tmp_path, read_instance(tmp_path))
    written: list[dt.datetime] = []
    calls: list[str] = []

    async def flush() -> None:
        calls.append("flush")

    minutes = [T0 + dt.timedelta(minutes=k) for k in range(3)]
    clock = {"now": T0}
    for minute in minutes:
        clock["now"] = minute
        if gate.poll().role is Role.VIEWER:
            await stop_active(
                gate,
                flush=flush,
                disconnect=lambda: calls.append("disconnect"),
                now=lambda: clock["now"],
            )
            break
        if minute == minutes[1]:
            write_role(tmp_path, "viewer", epoch=1)  # změna role uprostřed zápisu minuty 2
        written.append(minute)
        gate.record_cycle([("ES", object()), ("NQ", object())], minute)

    assert written == minutes[:2]
    assert calls == ["flush", "disconnect"]
    stopped = read_engine_stopped(tmp_path)
    assert stopped is not None
    assert stopped.last_written_minute == {"ES": minutes[1], "NQ": minutes[1]}
    assert stopped.epoch == 1
    assert stopped.role_changed_at == dt.datetime(2026, 11, 20, 14, 40, 29, tzinfo=dt.UTC)
    assert stopped.flushed is True


class _ProcessEnd(Exception):
    """Místo konce nebo výměny procesu v testu: `exit_process` / `restart_process`."""


def _patch_process_end(monkeypatch: pytest.MonkeyPatch, calls: list[str]) -> None:
    def ended(kind: str) -> object:
        def end(*_args: object) -> None:
            calls.append(kind)
            raise _ProcessEnd(kind)

        return end

    monkeypatch.setattr(instance, "exit_process", ended("exit"))
    monkeypatch.setattr(instance, "restart_process", ended("restart"))


async def test_sigterm_uprostred_minuty_dopise_minutu_a_skonci(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """SIGTERM (`docker stop`, nasazení) během minuty 2, smyčka jako v `main()` (#1849).

    Obsluha jen nastaví příznak a probudí čekání. Minuta 2 se dopíše, na začátku další
    iterace `stop_point` týmž `stop_active` jako přechod do prohlížení dopíše recordery,
    odpojí IBKR, zapíše engine_stopped.json s minutou 2 a ukončí proces; minuta 3 nevznikne.
    """
    gate = RoleGate(tmp_path, read_instance(tmp_path))
    stop = asyncio.Event()
    written: list[dt.datetime] = []
    calls: list[str] = []
    _patch_process_end(monkeypatch, calls)

    async def flush() -> None:
        calls.append("flush")

    minutes = [T0 + dt.timedelta(minutes=k) for k in range(3)]
    with (
        caplog.at_level(logging.WARNING, logger=instance.logger.name),
        pytest.raises(_ProcessEnd),
    ):
        for minute in minutes:
            await stop_point(gate, stop, flush=flush, disconnect=lambda: calls.append("disconnect"))
            if minute == minutes[1]:
                stop.set()  # SIGTERM uprostřed zápisu minuty 2
            written.append(minute)
            gate.record_cycle([("ES", object()), ("NQ", object())], minute)

    assert written == minutes[:2]
    assert calls == ["flush", "disconnect", "exit"]
    stopped = read_engine_stopped(tmp_path)
    assert stopped is not None
    assert stopped.last_written_minute == {"ES": minutes[1], "NQ": minutes[1]}
    assert stopped.flushed is True
    assert "Engine zastaven po SIGTERM" in caplog.text
    assert gate.poll().role is Role.ACTIVE  # SIGTERM roli nemění


async def test_stop_point_bez_pozadavku_nic_nedela_a_prohlizeni_nahradi_proces(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Bez SIGTERM a změny role minuta běží; role prohlížení → zastavení a nový proces."""
    gate = RoleGate(tmp_path, read_instance(tmp_path))
    calls: list[str] = []
    _patch_process_end(monkeypatch, calls)

    async def flush() -> None:
        calls.append("flush")

    await stop_point(gate, asyncio.Event(), flush=flush, disconnect=lambda: None)
    assert calls == []

    write_role(tmp_path, "viewer", epoch=1)
    with pytest.raises(_ProcessEnd):
        await stop_point(gate, asyncio.Event(), flush=flush, disconnect=lambda: None)
    assert calls == ["flush", "restart"]


def test_exit_process_skonci_bez_teardownu(monkeypatch: pytest.MonkeyPatch) -> None:
    """Konec po SIGTERM jde přes os._exit (bez teardownu asyncio, #779) s kódem 0."""
    codes: list[int] = []

    def fake_exit(code: int) -> None:
        codes.append(code)
        raise _ProcessEnd("exit")

    monkeypatch.setattr(os, "_exit", fake_exit)
    monkeypatch.setattr(logging, "shutdown", lambda: None)
    with pytest.raises(_ProcessEnd):
        instance.exit_process()
    assert codes == [0]


@pytest.mark.parametrize("name", ["compose.yml", "compose.dev.yml"])
def test_stop_grace_period_pokryje_minutu_a_dopsani(name: str) -> None:
    """compose: SIGKILL nesmí přijít před dopsáním minuty a recorderů (#1849).

    Cyklus ES + NQ trvá až ~55 s (sweep NQ končí +40–55 s), dopsání recorderů má
    strop STOP_FLUSH_TIMEOUT_S. Výchozích 10 s Dockeru by engine zabilo uprostřed minuty.
    `init: true`: Python jako PID 1 by SIGTERM bez obsluhy ignoroval a před smyčkou
    i v prohlížení by čekal celou lhůtu na SIGKILL.
    """
    compose = Path(__file__).resolve().parents[2] / name
    text = compose.read_text(encoding="utf-8")
    engine = text.split("\n  engine:\n", 1)[1].split("\n  news-engine:", 1)[0]
    match = re.search(r"^    stop_grace_period: (\d+)s$", engine, re.MULTILINE)
    assert match is not None
    assert int(match.group(1)) >= 60 + STOP_FLUSH_TIMEOUT_S
    assert re.search(r"^    init: true$", engine, re.MULTILINE)


@pytest.mark.skipif(
    sys.platform == "win32", reason="smyčka událostí na Windows signály neobsluhuje"
)
async def test_sigterm_nastavi_stop_a_probudi_smycku() -> None:
    """Skutečný SIGTERM (Linux, kontejner): příznak zastavení a probuzení čekání smyčky."""
    loop = asyncio.get_running_loop()
    stop = asyncio.Event()
    woke: list[bool] = []
    assert install_stop_signal(loop, stop, lambda: woke.append(True))
    try:
        os.kill(os.getpid(), signal.SIGTERM)
        await asyncio.wait_for(stop.wait(), timeout=2.0)
    finally:
        loop.remove_signal_handler(signal.SIGTERM)
    assert woke == [True]


def test_smycka_bez_obsluhy_signalu_vrati_false() -> None:
    """Windows (vývoj mimo kontejner): bez obsluhy se start nezastaví, jen se to ohlásí."""

    class NoSignals:
        def add_signal_handler(self, *_args: object) -> None:
            raise NotImplementedError

    stop = asyncio.Event()
    assert install_stop_signal(NoSignals(), stop, lambda: None) is False  # type: ignore[arg-type]
    assert not stop.is_set()


async def test_zaseknute_dopsani_stop_nezastavi(tmp_path: Path) -> None:
    gate = RoleGate(tmp_path, read_instance(tmp_path))
    disconnected: list[bool] = []

    async def hang() -> None:
        await asyncio.sleep(10)

    stopped = await stop_active(
        gate, flush=hang, disconnect=lambda: disconnected.append(True), flush_timeout_s=0.01
    )

    assert stopped.flushed is False
    assert disconnected == [True]
    assert read_engine_stopped(tmp_path) == stopped


async def test_chyba_dopsani_stop_nezastavi(tmp_path: Path) -> None:
    gate = RoleGate(tmp_path, read_instance(tmp_path))

    async def broken() -> None:
        raise OSError("disk")

    stopped = await stop_active(gate, flush=broken, disconnect=lambda: None)

    assert stopped.flushed is False
    assert (tmp_path / "local" / "engine_stopped.json").exists()


# --- engine v roli prohlížení ---------------------------------------------------------------


class FakeClock:
    """Simulované minuty: `wait` posune hodiny a po `flip_after` minutách přepne roli."""

    def __init__(self, data_dir: Path, *, flip_after: int | None) -> None:
        self.data_dir = data_dir
        self.now = T0 + dt.timedelta(seconds=5)
        self.minutes = 0
        self.flip_after = flip_after

    async def wait(self, seconds: float) -> None:
        self.now += dt.timedelta(seconds=seconds)
        self.minutes += 1
        if self.flip_after is not None and self.minutes >= self.flip_after:
            write_role(self.data_dir, "active", epoch=2)


async def test_prohlizeni_tri_minuty_bez_zapisu_a_alertu(tmp_path: Path) -> None:
    """V prohlížení 3 minuty: jen /status, 0 zápisů do data/, 0 alertů; pak start."""
    write_role(tmp_path, "viewer", epoch=1)
    write_engine_stopped(
        tmp_path,
        EngineStopped(T0, 1, None, {"ES": T0 - dt.timedelta(minutes=1)}, flushed=True),
    )
    (tmp_path / "snapshots").mkdir()
    before = tree(tmp_path)
    publisher = FakePublisher()
    clock = FakeClock(tmp_path, flip_after=3)

    state = await run_viewer(
        tmp_path,
        read_instance(tmp_path),
        publisher=publisher,
        now=lambda: clock.now,
        wait=clock.wait,
    )

    assert state is not None and state.role is Role.ACTIVE and state.epoch == 2
    assert len(publisher.statuses) == 3
    assert publisher.published == []
    for fields in publisher.statuses:
        assert fields["engine"] == "viewer"
        assert fields["role"] == "viewer"
        assert fields["epoch"] == 1
        assert fields["last_tick_ts"] is None
        assert fields["connection"] is None  # text by API vyhodnotilo jako výpadek IBKR
        assert fields["last_written_minute"] == {"ES": "2026-12-02T15:29:00Z"}
    changed = {name for name, meta in tree(tmp_path).items() if before.get(name) != meta} - {
        str(Path("local") / "instance.json")
    }
    assert changed == set()


async def test_prohlizeni_skonci_signalem(tmp_path: Path) -> None:
    write_role(tmp_path, "viewer")
    stop = asyncio.Event()
    stop.set()

    assert await run_viewer(tmp_path, read_instance(tmp_path), stop=stop) is None


async def test_main_v_prohlizeni_nezaklada_ibkr_ani_pg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`main()` v prohlížení: žádné IB(), PG ani alert; po přepnutí na aktivní start jako dnes."""
    write_role(tmp_path, "viewer", epoch=1)
    (tmp_path / "snapshots").mkdir()
    before = tree(tmp_path)
    publisher = FakePublisher()

    class ReachedActiveStart(Exception):
        pass

    def fake_ib() -> None:
        raise ReachedActiveStart

    def forbidden(*args: object, **kwargs: object) -> None:
        raise AssertionError("v prohlížení se PG nezakládá")

    async def status_then_flip(**fields: object) -> None:
        publisher.statuses.append(fields)
        if len(publisher.statuses) == 3:
            write_role(tmp_path, "active", epoch=2)

    publisher.status = status_then_flip  # type: ignore[method-assign]
    monkeypatch.setattr(
        engine_main,
        "load_settings",
        lambda: Settings(_env_file=None, data_dir=tmp_path),  # type: ignore[call-arg]
    )
    monkeypatch.setattr(engine_main, "install_stack_dump", lambda: False)
    monkeypatch.setattr(engine_main, "HttpPublisher", lambda *args: publisher)
    monkeypatch.setattr(engine_main, "IB", fake_ib)
    monkeypatch.setattr(engine_main, "create_engine", forbidden)
    monkeypatch.setattr(instance, "seconds_to_next_minute", lambda now: 0.0)

    with pytest.raises(ReachedActiveStart):
        await engine_main.main()

    assert len(publisher.statuses) == 3
    assert all(fields["role"] == "viewer" for fields in publisher.statuses)
    assert publisher.published == []
    changed = {name for name, meta in tree(tmp_path).items() if before.get(name) != meta} - {
        str(Path("local") / "instance.json")
    }
    # Jediný zápis v prohlížení: revize služby pro `/instance` (#1848), stav stroje, ne data
    assert changed == {str(Path("local") / "versions" / "engine.json")}
    assert set(instance.read_service_versions(tmp_path)) == {"engine"}


def test_revize_sluzby_zapis_a_cteni(tmp_path: Path) -> None:
    instance.write_service_version(
        tmp_path, "engine", environ={"GEXLENS_BUILD_SHA": "a" * 40}, now=lambda: T0
    )
    instance.write_service_version(tmp_path, "news-engine", environ={}, now=lambda: T0)

    versions = instance.read_service_versions(tmp_path)

    assert versions == {
        "engine": instance.ServiceVersion("a" * 40, T0),
        "news-engine": instance.ServiceVersion("dev", T0),
    }


def test_revize_sluzby_selhani_zapisu_start_nezastavi(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    (tmp_path / "local").write_text("soubor místo adresáře", encoding="utf-8")

    with caplog.at_level(logging.ERROR):
        instance.write_service_version(tmp_path, "engine", environ={})

    assert "Revizi služby engine nejde zapsat" in caplog.text


def test_neplatna_revize_sluzby_je_chyba(tmp_path: Path) -> None:
    (tmp_path / "local" / "versions").mkdir(parents=True)
    (tmp_path / "local" / "versions" / "engine.json").write_text("{}", encoding="utf-8")

    with pytest.raises(InstanceError):
        instance.read_service_versions(tmp_path)


# --- news-engine: hlídání role aktivního běhu ------------------------------------------------


async def test_watch_role_zastavi_aktivni_beh(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(instance, "seconds_to_next_minute", lambda now: 0.0)
    gate = RoleGate(tmp_path, read_instance(tmp_path))
    stop = asyncio.Event()
    task = asyncio.create_task(watch_role(gate, stop))
    await asyncio.sleep(0.01)
    assert not stop.is_set()

    write_role(tmp_path, "viewer")
    await asyncio.wait_for(task, timeout=1.0)

    assert stop.is_set()


async def test_watch_role_skonci_se_stopem(tmp_path: Path) -> None:
    stop = asyncio.Event()
    task = asyncio.create_task(watch_role(RoleGate(tmp_path, DEFAULT_STATE), stop))
    stop.set()

    await asyncio.wait_for(task, timeout=1.0)


# --- CLI pro úlohy hostitele ----------------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "expected"), [(None, "active"), ("active", "active"), ("viewer", "viewer")]
)
def test_cli_role(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], role: str | None, expected: str
) -> None:
    if role is not None:
        write_role(tmp_path, role)

    assert instance.main(["role", "--data-dir", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == expected


def test_cli_role_poskozeny_soubor(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "instance.json").write_text("{", encoding="utf-8")

    assert instance.main(["role", "--data-dir", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "chyba" in captured.err


# --- služba Gateway serveru (#1850) ---------------------------------------------------------


@pytest.mark.parametrize(
    ("role", "machine", "expected"),
    [
        # bez souborů: role aktivní, přepínač výchozí zapnuto → Gateway běží
        (None, None, ("active", True, "running", "active")),
        ("active", {}, ("active", True, "running", "active")),
        ("active", {"ibkr_on_server": True}, ("active", True, "running", "active")),
        ("active", {"ibkr_on_server": False}, ("active", False, "stopped", "ibkr_off")),
        # prohlížení má přednost před zapnutým přepínačem
        ("viewer", {"ibkr_on_server": True}, ("viewer", True, "stopped", "viewer")),
        ("viewer", {"ibkr_on_server": False}, ("viewer", False, "stopped", "viewer")),
        # chyba jiného klíče stroje Gateway neřídí
        ("active", {"peer_url": "ftp://x"}, ("active", True, "running", "active")),
    ],
)
def test_cli_gateway(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    role: str | None,
    machine: dict[str, object] | None,
    expected: tuple[str, bool, str, str],
) -> None:
    if role is not None:
        write_role(tmp_path, role)
    if machine is not None:
        write_machine(tmp_path, machine)

    assert instance.main(["gateway", "--data-dir", str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert (out["role"], out["ibkr_on_server"], out["state"], out["reason"]) == expected
    # bez gateway_state.json služba ještě nic neuložila (#1976)
    assert (out["saved"], out["saved_error"]) == (None, None)


def test_cli_gateway_nese_ulozeny_stav_i_poskozeny(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Kolo loginu (#1976): skript dostane cíl i uložený stav jedním voláním
    instance.write_gateway_state(
        tmp_path,
        instance.GatewayState.RUNNING,
        instance.GatewayReason.LOGIN,
        "push IB Key 2/3",
        pushes=2,
        push_at=T0,
        now=lambda: T0,
    )
    assert instance.main(["gateway", "--data-dir", str(tmp_path)]) == 0
    saved = json.loads(capsys.readouterr().out)["saved"]
    assert saved == {
        "state": "running",
        "reason": "login",
        "detail": "push IB Key 2/3",
        "pushes": 2,
        "push_at": "2026-12-02T15:30:00Z",
        "alerted": False,
        "liveness_at": None,
        "changed_at": "2026-12-02T15:30:00Z",
    }
    # poškozený stav služby cíl neblokuje: saved null a důvod, kód 0
    (tmp_path / "local" / "gateway_state.json").write_text("{", encoding="utf-8")
    assert instance.main(["gateway", "--data-dir", str(tmp_path)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["state"] == "running"
    assert out["saved"] is None
    assert "neplatný JSON" in out["saved_error"]


@pytest.mark.parametrize(
    "files",
    [
        {"instance.json": "{"},
        {"instance_settings.json": json.dumps({"ibkr_on_server": "ano"})},
        {"instance_settings.json": "[]"},
    ],
)
def test_cli_gateway_neplatny_soubor_je_chyba(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], files: dict[str, str]
) -> None:
    (tmp_path / "local").mkdir()
    for name, content in files.items():
        (tmp_path / "local" / name).write_text(content, encoding="utf-8")

    assert instance.main(["gateway", "--data-dir", str(tmp_path)]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "chyba" in captured.err


def test_gateway_state_zapis_jen_pri_zmene(tmp_path: Path) -> None:
    times = iter([T0, T0 + dt.timedelta(minutes=5), T0 + dt.timedelta(minutes=9)])

    def now() -> dt.datetime:
        return next(times)

    state_file = tmp_path / "local" / "gateway_state.json"
    assert instance.write_gateway_state(
        tmp_path, instance.GatewayState.RUNNING, instance.GatewayReason.ACTIVE, now=now
    )
    first = json.loads(state_file.read_text(encoding="utf-8"))
    assert first == {
        "state": "running",
        "reason": "active",
        "detail": None,
        "pushes": 0,
        "push_at": None,
        "alerted": False,
        "liveness_at": None,
        "changed_at": "2026-12-02T15:30:00Z",
    }
    # týž stav: soubor ani changed_at se nemění (služba běží při každém zápisu role)
    assert not instance.write_gateway_state(
        tmp_path, instance.GatewayState.RUNNING, instance.GatewayReason.ACTIVE, "  ", now=now
    )
    assert json.loads(state_file.read_text(encoding="utf-8")) == first
    # jiný důvod je změna
    assert instance.write_gateway_state(
        tmp_path, instance.GatewayState.STOPPED, instance.GatewayReason.VIEWER, now=now
    )
    second = json.loads(state_file.read_text(encoding="utf-8"))
    assert (second["state"], second["reason"], second["changed_at"]) == (
        "stopped",
        "viewer",
        "2026-12-02T15:35:00Z",
    )


def test_gateway_neodpovida_drzi_cas_prvniho_selhani(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # #1992: služba měří, jak dlouho API Gateway neodpovídá, z changed_at — opakovaný zápis
    # téhož stavu ho nesmí posunout
    times = iter([T0, T0 + dt.timedelta(minutes=5), T0 + dt.timedelta(minutes=10)])
    push_at = T0 - dt.timedelta(hours=3)
    for _ in range(3):
        instance.write_gateway_state(
            tmp_path,
            instance.GatewayState.RUNNING,
            instance.GatewayReason.UNRESPONSIVE,
            "API Gateway neodpovídá",
            push_at=push_at,
            now=lambda: next(times),
        )
    stored = instance.read_gateway_state(tmp_path)
    assert stored is not None
    assert (stored["reason"], stored["changed_at"]) == ("unresponsive", "2026-12-02T15:30:00Z")
    # CLI služby důvod přijme (bez detailu a push_at je to změna)
    assert (
        instance.main(["gateway-state", "running", "unresponsive", "--data-dir", str(tmp_path)])
        == 0
    )
    assert capsys.readouterr().out.strip() == "changed"
    # 5 A: čas restartu kvůli živosti, po kterém API neodpovědělo, a upozornění „restart nepomohl“
    args = ["gateway-state", "running", "unresponsive", "--data-dir", str(tmp_path)]
    assert instance.main([*args, "--liveness-at", "2026-12-14T08:00:00Z", "--alerted"]) == 0
    assert capsys.readouterr().out.strip() == "changed"
    stored = instance.read_gateway_state(tmp_path)
    assert stored is not None
    assert (stored["liveness_at"], stored["alerted"]) == ("2026-12-14T08:00:00Z", True)
    # čas bez zóny je chyba (kód 2), soubor zůstane
    assert instance.main([*args, "--liveness-at", "2026-12-14T08:00:00"]) == 2
    assert "chyba" in capsys.readouterr().err
    assert instance.read_gateway_state(tmp_path) == stored


def test_gateway_state_pole_kola_loginu(tmp_path: Path) -> None:
    # #1976: soubor ze služby před F18b pole kola nemá — výchozí hodnoty ho nepřepíšou
    (tmp_path / "local").mkdir()
    state_file = tmp_path / "local" / "gateway_state.json"
    legacy = {
        "state": "running",
        "reason": "active",
        "detail": None,
        "changed_at": "2026-12-11T12:13:42Z",
    }
    state_file.write_text(json.dumps(legacy), encoding="utf-8")
    assert not instance.write_gateway_state(
        tmp_path, instance.GatewayState.RUNNING, instance.GatewayReason.ACTIVE, now=lambda: T0
    )
    assert json.loads(state_file.read_text(encoding="utf-8")) == legacy
    stored = instance.read_gateway_state(tmp_path)
    assert stored is not None
    assert (stored["pushes"], stored["push_at"], stored["alerted"]) == (0, None, False)

    # další push v kole je změna; push_at bez mikrosekund v UTC
    push_at = (T0 + dt.timedelta(microseconds=123456)).astimezone(
        dt.timezone(dt.timedelta(hours=1))
    )
    assert instance.write_gateway_state(
        tmp_path,
        instance.GatewayState.RUNNING,
        instance.GatewayReason.LOGIN,
        pushes=1,
        push_at=push_at,
        now=lambda: T0,
    )
    assert instance.write_gateway_state(
        tmp_path,
        instance.GatewayState.RUNNING,
        instance.GatewayReason.LOGIN,
        pushes=2,
        push_at=push_at,
        now=lambda: T0,
    )
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert (data["pushes"], data["push_at"]) == (2, "2026-12-02T15:30:00Z")
    # odeslané upozornění je změna, opakovaný zápis už ne
    for expected in (True, False):
        assert (
            instance.write_gateway_state(
                tmp_path,
                instance.GatewayState.STOPPED,
                instance.GatewayReason.AWAITING_LOGIN,
                pushes=3,
                push_at=push_at,
                alerted=True,
                now=lambda: T0,
            )
            is expected
        )
    with pytest.raises(ValueError, match="pushes"):
        instance.write_gateway_state(
            tmp_path, instance.GatewayState.RUNNING, instance.GatewayReason.LOGIN, pushes=-1
        )


@pytest.mark.parametrize(
    "content",
    [
        {"state": "running", "reason": "spim"},
        {"state": "waiting", "reason": "active"},
        {"state": "running", "reason": "login", "pushes": -1},
        {"state": "running", "reason": "login", "pushes": True},
        {"state": "running", "reason": "login", "push_at": "2026-12-12T22:30:00"},
        {"state": "stopped", "reason": "awaiting_login", "alerted": "ano"},
    ],
)
def test_read_gateway_state_neplatny_soubor_je_chyba(
    tmp_path: Path, content: dict[str, object]
) -> None:
    (tmp_path / "local").mkdir()
    (tmp_path / "local" / "gateway_state.json").write_text(json.dumps(content), encoding="utf-8")
    with pytest.raises(InstanceError):
        instance.read_gateway_state(tmp_path)


def test_gateway_state_poskozeny_soubor_prepise_a_zkrati_detail(tmp_path: Path) -> None:
    (tmp_path / "local").mkdir()
    state_file = tmp_path / "local" / "gateway_state.json"
    state_file.write_text("{", encoding="utf-8")

    assert instance.write_gateway_state(
        tmp_path,
        instance.GatewayState.RUNNING,
        instance.GatewayReason.ERROR,
        "x" * 900,
        now=lambda: T0,
    )
    data = json.loads(state_file.read_text(encoding="utf-8"))
    assert data["reason"] == "error"
    assert data["detail"] == "x" * instance.GATEWAY_DETAIL_MAX


def test_cli_gateway_state(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    args = ["gateway-state", "stopped", "ibkr_off", "--data-dir", str(tmp_path)]
    assert instance.main(args) == 0
    assert capsys.readouterr().out.strip() == "changed"
    assert instance.main(args) == 0
    assert capsys.readouterr().out.strip() == "unchanged"
    stored = instance.read_local_object(tmp_path, instance.GATEWAY_STATE_FILE)
    assert stored is not None
    assert (stored["state"], stored["reason"]) == ("stopped", "ibkr_off")
    # neznámý stav odmítne argparse (kód 2), soubor zůstane
    with pytest.raises(SystemExit) as excinfo:
        instance.main(["gateway-state", "waiting", "active", "--data-dir", str(tmp_path)])
    assert excinfo.value.code == 2

    # pole kola loginu (#1976)
    login = ["gateway-state", "stopped", "awaiting_login", "--data-dir", str(tmp_path)]
    login += ["--pushes", "3", "--push-at", "2026-12-13T21:30:30Z", "--alerted"]
    assert instance.main(login) == 0
    assert capsys.readouterr().out.strip() == "changed"
    stored = instance.read_gateway_state(tmp_path)
    assert stored is not None
    assert (stored["reason"], stored["pushes"], stored["push_at"], stored["alerted"]) == (
        "awaiting_login",
        3,
        "2026-12-13T21:30:30Z",
        True,
    )
    # čas bez zóny a záporný počet jsou chyba (kód 2), soubor zůstane
    for bad in (["--push-at", "2026-12-13T21:30:30"], ["--pushes", "-1"]):
        args = ["gateway-state", "running", "login", "--data-dir", str(tmp_path), *bad]
        assert instance.main(args) == 2
        assert "chyba" in capsys.readouterr().err
    assert instance.read_gateway_state(tmp_path) == stored
