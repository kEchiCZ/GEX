"""Testy ConnectionManageru (issue #4) nad MockIB: connect, reconnect, backoff, delayed data."""

import asyncio
import contextlib
import datetime as dt
from collections.abc import Callable
from typing import Any, cast

import pytest

import gexlens_engine.__main__ as engine_main
from gexlens_engine.config import Settings
from gexlens_engine.ibkr.connection import ConnectionManager, ConnectionState, StatusEvent
from gexlens_engine.ibkr.mock import MockIB
from gexlens_engine.instruments import ReconnectGrace
from gexlens_engine.runtime import PublisherLike


def fast_settings() -> Settings:
    return Settings(
        reconnect_backoff_base_s=0.01,
        reconnect_backoff_max_s=0.04,
        connect_timeout_s=0.5,
    )


def manager_with(client: MockIB) -> ConnectionManager:
    return ConnectionManager(
        client, fast_settings(), heartbeat_interval_s=0.02, heartbeat_timeout_s=0.05
    )


async def wait_for_state(
    manager: ConnectionManager, state: ConnectionState, timeout: float = 2.0
) -> None:
    async with asyncio.timeout(timeout):
        while manager.state is not state:
            await asyncio.sleep(0.005)


async def test_connect_flow_sets_live_and_resubscribes() -> None:
    client = MockIB()
    manager = manager_with(client)
    resubscribed = 0

    async def resubscribe() -> None:
        nonlocal resubscribed
        resubscribed += 1

    manager.on_resubscribe(resubscribe)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    assert client.market_data_type_requests == [1]  # vynucený live režim (SPEC 3.1)
    assert resubscribed == 1
    await manager.stop()
    assert manager.state is ConnectionState.DISCONNECTED


async def test_reconnect_after_connection_loss() -> None:
    client = MockIB()
    manager = manager_with(client)
    resubscribed = 0

    async def resubscribe() -> None:
        nonlocal resubscribed
        resubscribed += 1

    manager.on_resubscribe(resubscribe)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    client.drop_connection()  # kill TWS
    async with asyncio.timeout(2.0):
        while resubscribed < 2:
            await asyncio.sleep(0.005)
    await wait_for_state(manager, ConnectionState.CONNECTED)

    # AC: přechody Connected → Reconnecting → Connected
    states = [event.state for event in manager.history]
    first_connected = states.index(ConnectionState.CONNECTED)
    assert ConnectionState.RECONNECTING in states[first_connected:]
    assert states[-1] is ConnectionState.CONNECTED
    assert client.market_data_type_requests == [1, 1]
    await manager.stop()


async def test_backoff_grows_exponentially_and_caps() -> None:
    client = MockIB(fail_connects=4)
    manager = manager_with(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    assert manager.backoff_history == [0.01, 0.02, 0.04, 0.04]  # 2× růst, strop max
    await manager.stop()


async def test_heartbeat_detects_dead_socket() -> None:
    client = MockIB()
    manager = manager_with(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    client.heartbeat_hang = True  # socket visí, isConnected stále True
    async with asyncio.timeout(2.0):
        while client.disconnect_calls == 0:
            await asyncio.sleep(0.005)
    client.heartbeat_hang = False
    await wait_for_state(manager, ConnectionState.CONNECTED)  # sám se obnovil
    await manager.stop()


async def test_delayed_market_data_is_error_state() -> None:
    client = MockIB()
    manager = manager_with(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    manager.report_market_data_type(3)  # TWS přepnul na delayed
    assert manager.state is ConnectionState.ERROR
    assert "delayed" in manager.history[-1].detail
    await manager.stop()


@pytest.mark.parametrize("code", [10167])
async def test_delayed_error_codes_are_error_state(code: int) -> None:
    client = MockIB()
    manager = manager_with(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    manager.report_error(code, "mock hláška TWS")
    assert manager.state is ConnectionState.ERROR
    await manager.stop()


async def test_competing_session_does_not_change_state() -> None:
    """Konkurenční relace (10197) není potvrzení delayed dat (#451).

    Naměřeno 4. 8.: kód chodil 2× za minutu na trvalých spot subskripcích,
    zatímco bary i Greeks tekly kompletní. Fail-fast kvůli němu překlápěl stav
    do `error` dvakrát za minutu, přestože bylo všechno v pořádku.
    """
    client = MockIB()
    manager = manager_with(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    manager.report_error(10197, "No market data during competing live session")
    assert manager.state is ConnectionState.CONNECTED
    await manager.stop()


async def test_not_subscribed_error_does_not_change_state() -> None:
    """Error 354 je per-request a chodí i s platnou subskripcí (#417).

    Do #417 shazoval stav na ERROR — jedna přechodná chyba ze sweepu (~1 ze 70k)
    by tak z výpadku farmy udělala trvalou chybu spojení. Hlídá ho
    `SubscriptionErrorTracker`, ne stavový automat.
    """
    client = MockIB()
    manager = manager_with(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    manager.report_error(354, "Requested market data is not subscribed")
    assert manager.state is ConnectionState.CONNECTED
    await manager.stop()


async def test_unrelated_error_codes_do_not_change_state() -> None:
    client = MockIB()
    manager = manager_with(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    manager.report_error(2104, "Market data farm connection is OK")
    assert manager.state is ConnectionState.CONNECTED
    await manager.stop()


# --- Odolnost reconnectu (#770): smyčka nesmí umřít, dlouhý výpadek se musí ozvat ---


def manager_with_watchdog(
    client: MockIB, *, stall_alert_s: float = 0.05, watchdog_interval_s: float = 0.01
) -> ConnectionManager:
    settings = fast_settings().model_copy(update={"reconnect_stall_alert_s": stall_alert_s})
    return ConnectionManager(
        client,
        settings,
        heartbeat_interval_s=0.02,
        heartbeat_timeout_s=0.05,
        watchdog_interval_s=watchdog_interval_s,
    )


async def test_status_callback_exception_does_not_kill_loop() -> None:
    """Padlý odběratel stavu zabíjel reconnect — výjimka propadla ze `_set_state`
    až do supervisora a engine zůstal viset offline (#770)."""
    client = MockIB()
    manager = manager_with_watchdog(client)

    def broken(_event: object) -> None:
        raise RuntimeError("odběratel spadl")

    manager.on_status(broken)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    client.drop_connection()
    await wait_for_state(manager, ConnectionState.CONNECTED)  # sám se vrátil
    assert manager.supervisor_restarts == 0  # ani nebylo potřeba křísit
    await manager.stop()


async def test_failed_resubscribe_returns_to_reconnect() -> None:
    """Spojení bez obnovených subskripcí je k ničemu — patří zpátky na reconnect,
    ne k pádu smyčky."""
    client = MockIB()
    manager = manager_with_watchdog(client)
    attempts = 0

    async def resubscribe() -> None:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise RuntimeError("subskripce selhala")

    manager.on_resubscribe(resubscribe)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    assert attempts >= 2  # první pokus selhal, druhý prošel
    details = [event.detail for event in manager.history]
    assert any("obnova subskripcí selhala" in detail for detail in details)
    await manager.stop()


async def test_watchdog_revives_dead_supervisor() -> None:
    """Jádro #770: i kdyby smyčka spojení z jakéhokoli důvodu skončila, watchdog
    ji nastartuje znovu. Do teď tam engine zůstal osm hodin viset."""
    client = MockIB()
    manager = manager_with_watchdog(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    # Simulace přesně toho, co se stalo v provozu: supervisor přestane existovat
    supervisor = manager._supervisor  # noqa: SLF001 — test sahá na vnitřek schválně
    assert supervisor is not None
    supervisor.cancel()
    with contextlib.suppress(asyncio.CancelledError):
        await supervisor

    async with asyncio.timeout(2.0):
        while manager.supervisor_restarts == 0:
            await asyncio.sleep(0.005)
    await wait_for_state(manager, ConnectionState.CONNECTED)
    await manager.stop()


async def test_long_outage_is_reported() -> None:
    """Osmihodinový výpadek nikde nezazněl (#770). Po překročení prahu musí
    přijít hlášení — a opakovat se, dokud spojení nechybí."""
    client = MockIB(fail_connects=1000)  # TWS je trvale dole
    manager = manager_with_watchdog(client, stall_alert_s=0.05)
    reports: list[float] = []
    manager.on_stall(reports.append)

    await manager.start()
    async with asyncio.timeout(3.0):
        while len(reports) < 2:
            await asyncio.sleep(0.005)

    assert reports[0] >= 0.05
    assert reports[1] > reports[0]  # hlášení se opakuje a čas roste
    await manager.stop()


async def test_no_report_while_connection_holds() -> None:
    """Falešné poplachy: dokud spojení drží, nesmí se ozvat nic."""
    client = MockIB()
    manager = manager_with_watchdog(client, stall_alert_s=0.02)
    reports: list[float] = []
    manager.on_stall(reports.append)

    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)
    await asyncio.sleep(0.15)  # několikanásobek prahu i intervalu watchdogu

    assert reports == []
    await manager.stop()


# ── Zapojení do zvonečku a /status (#770) ────────────────────────────


class _RecordingPublisher(PublisherLike):
    def __init__(self) -> None:
        self.messages: list[tuple[str, dict[str, object]]] = []

    async def status(self, **fields: object) -> None:
        pass

    async def publish(self, channel: str, data: dict[str, object]) -> None:
        self.messages.append((channel, data))


# Rozvrh CME (#1307): čtvrtek 24. 9. 2026 10:00 CDT běží, sobota 26. 9. je zavřeno
OPEN_MARKET = dt.datetime(2026, 9, 24, 15, 0, tzinfo=dt.UTC)
CLOSED_SATURDAY = dt.datetime(2026, 9, 26, 12, 0, tzinfo=dt.UTC)


async def test_offline_for_s_measures_only_outage() -> None:
    """Do prvního connectu spojení chybí; po připojení je hodnota None."""
    client = MockIB()
    manager = manager_with(client)
    assert manager.offline_for_s is not None

    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)
    assert manager.offline_for_s is None
    await manager.stop()


async def test_stall_report_publishes_bell_alert() -> None:
    """Konec #770: hlášení watchdogu doteče až do zvonečku jako alert
    `connection_stall` — 18. 8. se osmihodinový výpadek poznal jen tím,
    že si člověk všiml zamrzlého grafu."""
    client = MockIB(fail_connects=1000)  # TWS je trvale dole
    manager = manager_with_watchdog(client, stall_alert_s=0.05)
    publisher = _RecordingPublisher()
    engine_main._watch_connection_stall(
        manager, Settings(reconnect_stall_alert_s=0.05), publisher, utc_now=lambda: OPEN_MARKET
    )

    await manager.start()
    async with asyncio.timeout(3.0):
        while not publisher.messages:
            await asyncio.sleep(0.005)

    channel, data = publisher.messages[0]
    assert channel == "alerts"
    assert data["kind"] == "connection_stall"
    assert data["symbol"] == "*"
    assert "sběr dat" in str(data["message"])
    await manager.stop()


async def test_stall_report_pri_zavrenem_trhu_jen_loguje() -> None:
    """#1307: o víkendu 12.–13. 9. chodilo „IBKR spojení chybí… sběr dat stojí"
    à 5 min (~216×) — při zavřeném trhu žádná data nejsou, takže nic nestojí.
    Watchdog dál volá (hlášení po otevření ponese celou délku výpadku)."""
    client = MockIB(fail_connects=1000)
    manager = manager_with_watchdog(client, stall_alert_s=0.05)
    publisher = _RecordingPublisher()
    engine_main._watch_connection_stall(
        manager, Settings(), publisher, utc_now=lambda: CLOSED_SATURDAY
    )
    reports: list[float] = []
    manager.on_stall(reports.append)

    await manager.start()
    async with asyncio.timeout(3.0):
        while len(reports) < 2:
            await asyncio.sleep(0.005)
    await asyncio.sleep(0.02)  # případný publish task by mezitím doběhl

    assert publisher.messages == []
    await manager.stop()


@pytest.mark.parametrize(
    "now",
    [
        CLOSED_SATURDAY,
        dt.datetime(2026, 9, 26, 0, 1, tzinfo=dt.UTC),  # sobotní roll = denní odpojení IBKR
        dt.datetime(2026, 9, 23, 21, 30, tzinfo=dt.UTC),  # středa 16:30 CDT, denní pauza
    ],
)
async def test_degraded_start_a_instrument_error_pri_zavrenem_trhu_jen_loguji(
    now: dt.datetime,
) -> None:
    """#1307: sobotní roll v 00:00 UTC se kryje s denním odpojením IBKR —
    nový instrument se založí z cache (`degraded_start`) nebo setup selže
    (`instrument_error`). Data se přitom neočekávají, takže jen log."""
    publisher = _RecordingPublisher()
    for kind in ("degraded_start", "instrument_error"):
        sent = await engine_main._publish_outage_alert(publisher, kind, "ES", "IBKR mlčí", now)
        assert sent is False
    assert publisher.messages == []


async def test_degraded_start_pri_otevrenem_trhu_hlasi() -> None:
    """Regrese #1307: v seanci se výpadek hlásí beze změny (nic se neumlčuje)."""
    publisher = _RecordingPublisher()
    assert await engine_main._publish_outage_alert(
        publisher, "degraded_start", "ES", "IBKR neodpovídá", OPEN_MARKET
    )
    assert publisher.messages == [
        (
            "alerts",
            {
                "kind": "degraded_start",
                "symbol": "ES",
                "message": "IBKR neodpovídá",
                "ts": OPEN_MARKET.timestamp(),
            },
        )
    ]


async def test_connection_offline_status_key_only_when_offline() -> None:
    """/status: klíč `connection_offline_for_s` chybí, když spojení drží —
    nepřítomnost znamená „nic k hlášení" (konvence z #517 A)."""
    client = MockIB()
    manager = manager_with(client)
    before = engine_main._connection_offline_status(manager)
    assert isinstance(before.get("connection_offline_for_s"), int)

    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)
    assert engine_main._connection_offline_status(manager) == {}
    await manager.stop()


# ── Vynucená obnova subskripcí (#517 fáze B) ─────────────────────────


async def test_resubscribe_now_probehne_vsechny_callbacky() -> None:
    """Sonda našla mrtvé subskripce při živé farmě → jedna cílená obnova."""
    client = MockIB()
    manager = manager_with(client)
    calls: list[str] = []

    async def first() -> None:
        calls.append("first")

    async def second() -> None:
        calls.append("second")

    manager.on_resubscribe(first)
    manager.on_resubscribe(second)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)
    calls.clear()  # connect je volá taky; měří se jen vynucený běh

    assert await manager.resubscribe_now() is True
    assert calls == ["first", "second"]
    await manager.stop()


async def test_selhana_vynucena_obnova_prepoji_spojeni() -> None:
    """Když obnova neprojde, spojení nenese data → disconnect a supervisor
    se přepojí standardní cestou; výsledek se hlásí jako False."""
    client = MockIB()
    manager = manager_with(client)
    attempts = {"n": 0}

    async def flaky() -> None:
        attempts["n"] += 1
        if attempts["n"] == 2:  # první volání je z connectu; selže až vynucený běh
            raise RuntimeError("subscription farm refused")

    manager.on_resubscribe(flaky)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    assert await manager.resubscribe_now() is False
    # Disconnect nastartuje reconnect; MockIB se nechá znovu připojit
    await wait_for_state(manager, ConnectionState.CONNECTED)
    await manager.stop()


async def test_rucni_prepojeni_drzi_stav_mimo_connected_az_do_navazani() -> None:
    """#1884: po záměrném přepojení nesmí stav hlásit CONNECTED, dokud spojení není zpět.

    Holé `ib.disconnect()` supervisor pozná až heartbeatem, takže stráž startu
    pipeline viděla CONNECTED a `create_pipeline` šla degradovaně z cache (24. 11.).
    `force_reconnect` přepne stav hned; CONNECTED přijde až po obnově subskripcí
    a ukončí odklad startu (`ReconnectGrace`), jak to dělá `__main__`.
    """
    client = MockIB()
    manager = ConnectionManager(
        client, fast_settings(), heartbeat_interval_s=0.2, heartbeat_timeout_s=0.05
    )
    grace = ReconnectGrace()
    wakes: list[float] = []

    def on_status(event: StatusEvent) -> None:
        if event.state is ConnectionState.CONNECTED and grace.connected(0.0):
            wakes.append(event.ts)

    manager.on_status(on_status)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)

    assert manager.force_reconnect("ruční přepojení z UI (#950)") is True
    grace.disconnected(0.0)
    # Ve stejné iteraci smyčky: stráž vidí výpadek a odklad drží start
    assert manager.state is ConnectionState.RECONNECTING
    assert not client.isConnected()
    assert grace.holds_start(0.0) is True
    assert wakes == []

    await wait_for_state(manager, ConnectionState.CONNECTED)
    assert len(wakes) == 1
    assert grace.holds_start(0.0) is False
    await manager.stop()


async def test_prepojeni_behem_obnovy_subskripci_nehlasi_connected_nad_mrtvym_socketem() -> None:
    """#1884: klik během resubskripce zavře socket — CONNECTED až po dalším připojení."""
    client = MockIB()
    manager = manager_with(client)
    clicks = {"n": 0}
    connected_on_dead: list[bool] = []

    async def resubscribe() -> None:
        if clicks["n"] == 0:
            clicks["n"] += 1
            manager.force_reconnect("ruční přepojení z UI (#950)")

    def on_status(event: StatusEvent) -> None:
        if event.state is ConnectionState.CONNECTED:
            connected_on_dead.append(not client.isConnected())

    manager.on_resubscribe(resubscribe)
    manager.on_status(on_status)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)
    assert client.isConnected()
    assert connected_on_dead == [False]
    await manager.stop()


async def test_rucni_prepojeni_bez_ziveho_api_vrati_false() -> None:
    """API dole už předtím (Gateway vyhozená mobilem): není na co čekat, platí #1153."""
    client = MockIB()
    manager = manager_with(client)
    await manager.start()
    await wait_for_state(manager, ConnectionState.CONNECTED)
    client.disconnect()
    assert manager.force_reconnect("ruční přepojení z UI (#950)") is False
    await manager.stop()


class _FakeManager:
    """Zachytí callbacky watchdogu — volání řídí test (#1317)."""

    def __init__(self) -> None:
        self.stall: list[Callable[[float], None]] = []
        self.status: list[Callable[[StatusEvent], None]] = []

    def on_stall(self, callback: Callable[[float], None]) -> None:
        self.stall.append(callback)

    def on_status(self, callback: Callable[[StatusEvent], None]) -> None:
        self.status.append(callback)


def test_stall_alert_stage_eskalace() -> None:
    """5 min, 15 min, 1 h, pak à 4 h (násobky prahu 300 s)."""
    stage = engine_main.stall_alert_stage
    assert [stage(s, 300.0) for s in (299, 300, 899, 900, 3599, 3600)] == [0, 1, 1, 2, 2, 3]
    assert stage(3600 + 4 * 3600 - 1, 300.0) == 3
    assert stage(3600 + 4 * 3600, 300.0) == 4
    assert stage(3600 + 8 * 3600, 300.0) == 5


async def test_dlouhy_vypadek_omezeny_pocet_zprav_a_pravdivy_text() -> None:
    """#1317: 28. 9. odešlo za 35 min 15 zpráv „sběr dat stojí“, ač data jela
    ze zálohy tastytrade. Teď eskalace a text podle zálohy; po návratu „zpět“."""
    manager = _FakeManager()
    publisher = _RecordingPublisher()
    backup = {"active": True}
    engine_main._watch_connection_stall(
        cast(Any, manager),
        Settings(),
        publisher,
        utc_now=lambda: OPEN_MARKET,
        backup_active=lambda: backup["active"],
    )
    # Watchdog volá každých 5 min dvě hodiny
    for minute in range(5, 125, 5):
        for callback in manager.stall:
            callback(minute * 60.0)
    await asyncio.sleep(0)
    messages = [str(data["message"]) for _, data in publisher.messages]
    assert len(messages) == 3  # 5 min, 15 min, 1 h
    assert all("zálohy tastytrade" in text and "stojí" not in text for text in messages)
    assert "1.0 h" not in messages[0] and "5 min" in messages[0]
    # Bez zálohy pravdivě „sběr dat stojí“ (další milník po 4 h)
    backup["active"] = False
    for callback in manager.stall:
        callback((60 + 4 * 60) * 60.0)
    # Návrat spojení
    for on_status in manager.status:
        on_status(StatusEvent(state=ConnectionState.CONNECTED, detail="", port=4001, ts=0.0))
    await asyncio.sleep(0)
    messages = [str(data["message"]) for _, data in publisher.messages]
    assert "sběr dat stojí" in messages[3] and "5.0 h" in messages[3]
    assert messages[4].startswith("IBKR spojení je zpět")
    # Nový výpadek začíná eskalaci znovu
    for callback in manager.stall:
        callback(300.0)
    await asyncio.sleep(0)
    assert len(publisher.messages) == 6
