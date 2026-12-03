"""Testy podkladových dat (issue #10): 1min agregace, PacingGuard, backfill bez violation."""

import asyncio
import datetime as dt
import time
from collections.abc import Sequence

from ib_async import Contract, RealTimeBar, RealTimeBarList, Ticker

from gexlens_engine.config import Settings
from gexlens_engine.ibkr.mock import MockHistoricalClient, MockIB
from gexlens_engine.ibkr.pacing import PacingGuard
from gexlens_engine.ibkr.underlying import (
    BACKFILL_CONTRACT_TOLERANCE,
    Bar,
    BarsStallDetector,
    IncompleteMinute,
    RealTimeBarAggregator,
    UnderlyingBackfiller,
    UnderlyingSubscriptions,
    contract_mismatch,
)

TODAY = dt.date(2026, 7, 16)


def bar_5s(minute: int, second: int, close: float, volume: float = 1.0) -> Bar:
    ts = dt.datetime(2026, 7, 16, 15, minute, second, tzinfo=dt.UTC)
    return Bar(
        ts=ts, open=close - 0.25, high=close + 0.5, low=close - 0.5, close=close, volume=volume
    )


# ── contract_mismatch (#1232) ──────────────────────────────────────


def _bar(ts: dt.datetime, close: float) -> Bar:
    return Bar(ts=ts, open=close, high=close, low=close, close=close, volume=1.0)


def test_jiny_kontrakt_v_backfillu_se_pozna_podle_merenych_minut() -> None:
    """Roll týden 9/2026: měřené NQU6 ~29 100, historical NQZ6 ~29 530 (+1,5 %) → zahodit."""
    t0 = dt.datetime(2026, 9, 15, 13, 30, tzinfo=dt.UTC)
    measured = {t0 + dt.timedelta(minutes=i): 29100.0 + i for i in range(0, 60, 2)}
    foreign = [_bar(t0 + dt.timedelta(minutes=i), 29530.0 + i) for i in range(1, 60, 2)]
    deviation = contract_mismatch(measured, foreign)
    assert deviation is not None and deviation > BACKFILL_CONTRACT_TOLERANCE
    # Týž kontrakt: sousední minuty se liší o zlomky procenta
    same = [_bar(t0 + dt.timedelta(minutes=i), 29100.0 + i + 3) for i in range(1, 60, 2)]
    deviation = contract_mismatch(measured, same)
    assert deviation is not None and deviation < BACKFILL_CONTRACT_TOLERANCE
    # Bez měřené reference (prázdná partice) nebo bez sousedů nelze rozhodnout
    assert contract_mismatch({}, foreign) is None
    far = [_bar(t0 + dt.timedelta(hours=5, minutes=i), 29530.0) for i in range(10)]
    assert contract_mismatch(measured, far) is None


# ── RealTimeBarAggregator ──────────────────────────────────────────


def test_aggregates_twelve_5s_bars_into_one_minute() -> None:
    minutes: list[Bar] = []
    incomplete: list[IncompleteMinute] = []
    aggregator = RealTimeBarAggregator(minutes.append, incomplete.append)

    for second in range(0, 60, 5):
        aggregator.add_5s_bar(bar_5s(0, second, close=100.0 + second))
    aggregator.add_5s_bar(bar_5s(1, 0, close=200.0))  # překročení hranice minuty

    assert len(minutes) == 1
    assert incomplete == []
    minute = minutes[0]
    assert minute.ts == dt.datetime(2026, 7, 16, 15, 0, tzinfo=dt.UTC)
    assert minute.open == 100.0 - 0.25  # open prvního 5s baru
    assert minute.close == 155.0  # close posledního 5s baru minuty
    assert minute.high == 155.5
    assert minute.low == 99.5
    assert minute.volume == 12.0


def _aggregate(
    seconds_by_minute: dict[int, Sequence[int]],
) -> tuple[list[Bar], list[IncompleteMinute]]:
    minutes: list[Bar] = []
    incomplete: list[IncompleteMinute] = []
    aggregator = RealTimeBarAggregator(minutes.append, incomplete.append)
    for minute, seconds in seconds_by_minute.items():
        for second in seconds:
            aggregator.add_5s_bar(bar_5s(minute, second, close=100.0 + minute))
    return minutes, incomplete


def test_minuta_po_reconnectu_s_useknutym_koncem_i_s_dirou_neni_uplna() -> None:
    """#1876 (24. 11. Error 1100): minuta před výpadkem končí 5s barem :45, první minuta
    po reconnectu začíná :30 (ES objem 17 místo ~60). Konzumenti dostanou jen úplné
    minuty; neúplné jdou zvlášť i s popisem chybějících 5s barů."""
    full = range(0, 60, 5)
    minutes, incomplete = _aggregate(
        {
            0: full,
            1: range(0, 50, 5),  # useknutý konec (stream umřel v :50)
            2: range(30, 60, 5),  # start po reconnectu
            3: [s for s in full if s not in (20, 25)],  # díra uvnitř minuty
            4: full,
            5: [0],  # rozdělaná minuta, neuzavřená
        }
    )
    t0 = dt.datetime(2026, 7, 16, 15, 0, tzinfo=dt.UTC)
    assert [bar.ts for bar in minutes] == [t0, t0 + dt.timedelta(minutes=4)]
    assert [(item.bar.ts, item.describe()) for item in incomplete] == [
        (t0 + dt.timedelta(minutes=1), "5s bary 10/12, chybí :50–:55"),
        (t0 + dt.timedelta(minutes=2), "5s bary 6/12, chybí :00–:25"),
        (t0 + dt.timedelta(minutes=3), "5s bary 10/12, chybí :20–:25"),
    ]
    assert incomplete[1].bar.volume == 6.0  # agregát jen z toho, co přišlo


def test_minuta_s_jedinym_5s_barem_a_neprilehle_diry_v_popisu() -> None:
    _, incomplete = _aggregate({0: [0, 15, 55], 1: [0]})
    assert [item.describe() for item in incomplete] == ["5s bary 3/12, chybí :05–:10, :20–:50"]
    _, incomplete = _aggregate({0: [30], 1: [0]})
    assert incomplete[0].missing == (0, 5, 10, 15, 20, 25, 35, 40, 45, 50, 55)


def test_flush_emits_partial_minute_as_incomplete() -> None:
    minutes: list[Bar] = []
    incomplete: list[IncompleteMinute] = []
    aggregator = RealTimeBarAggregator(minutes.append, incomplete.append)
    aggregator.add_5s_bar(bar_5s(0, 0, close=100.0))
    aggregator.add_5s_bar(bar_5s(0, 5, close=101.0))

    flushed = aggregator.flush()

    assert minutes == []
    assert [item.bar for item in incomplete] == [flushed]
    assert flushed is not None
    assert flushed.close == 101.0
    assert aggregator.flush() is None  # druhý flush nemá co emitovat
    for second in range(0, 60, 5):
        aggregator.add_5s_bar(bar_5s(1, second, close=102.0))
    assert aggregator.flush() is not None
    assert len(minutes) == 1  # úplná minuta po flushi nenese sloty předchozí


# ── BarsStallDetector (#221) ───────────────────────────────────────


def test_stall_detector_alerts_after_threshold() -> None:
    detector = BarsStallDetector(stall_minutes=3)
    assert detector.observe(bar_activity=False, market_open=True) is None
    assert detector.observe(bar_activity=False, market_open=True) is None
    assert detector.observe(bar_activity=False, market_open=True) == "stalled"
    assert detector.stalled is True
    # Anti-spam: další tiché cykly už alert neopakují
    assert detector.observe(bar_activity=False, market_open=True) is None


def test_stall_detector_ignores_quiet_market() -> None:
    # Zavřený trh / noční přestávka CME → chybějící bary nejsou závada
    detector = BarsStallDetector(stall_minutes=2)
    for _ in range(10):
        assert detector.observe(bar_activity=False, market_open=False) is None
    assert detector.stalled is False
    # Přestávka uprostřed výpadku čítač drží, neresetuje: 1 tichý + pauza + 1 tichý = práh
    assert detector.observe(bar_activity=False, market_open=True) is None
    assert detector.observe(bar_activity=False, market_open=False) is None
    assert detector.observe(bar_activity=False, market_open=True) == "stalled"


def test_stall_detector_recovers_once() -> None:
    detector = BarsStallDetector(stall_minutes=1)
    assert detector.observe(bar_activity=False, market_open=True) == "stalled"
    assert detector.observe(bar_activity=True, market_open=True) == "recovered"
    assert detector.stalled is False
    # Normální provoz ani opakovaná aktivita už nic nehlásí
    assert detector.observe(bar_activity=True, market_open=True) is None
    # Bar aktivita bez alertu čítač jen resetuje
    assert detector.observe(bar_activity=False, market_open=True) == "stalled"


def test_stall_detector_repeats_after_failed_restart() -> None:
    """#1082: obnova streamu nepomohla → po dalším prahu `still_stalled` (další pokus)."""
    detector = BarsStallDetector(stall_minutes=2)
    assert detector.observe(bar_activity=False, market_open=True) is None
    assert detector.observe(bar_activity=False, market_open=True) == "stalled"
    # Čítač jede od nuly: další pokus až po stejné době ticha
    assert detector.observe(bar_activity=False, market_open=True) is None
    assert detector.observe(bar_activity=False, market_open=True) == "still_stalled"
    assert detector.observe(bar_activity=False, market_open=True) is None
    assert detector.observe(bar_activity=False, market_open=True) == "still_stalled"
    assert detector.stalled is True
    # Návrat barů hlásí recovery jednou, bez ohledu na počet pokusů
    assert detector.observe(bar_activity=True, market_open=True) == "recovered"
    assert detector.stalled is False


# ── PacingGuard ────────────────────────────────────────────────────


async def test_guard_prevents_pacing_violation_under_burst() -> None:
    client = MockHistoricalClient(max_requests=3, window_s=0.2)
    guard = PacingGuard(max_requests=3, window_s=0.2)

    async def one(day_offset: int) -> None:
        await guard.run(
            key=("ES", day_offset),
            func=lambda: client.fetch_day_bars("ES", TODAY - dt.timedelta(days=day_offset)),
        )

    start = time.monotonic()
    await asyncio.gather(*(one(i) for i in range(10)))  # bez guardu by 4. request spadl
    duration = time.monotonic() - start

    assert len(client.calls) == 10
    assert duration >= 0.4  # 10 requestů po 3 v okně 0.2 s → min. 3 čekací okna


async def test_guard_dedups_identical_concurrent_requests() -> None:
    client = MockHistoricalClient()
    guard = PacingGuard(max_requests=60, window_s=600)

    results = await asyncio.gather(
        *(
            guard.run(key=("ES", TODAY), func=lambda: client.fetch_day_bars("ES", TODAY))
            for _ in range(5)
        )
    )

    assert len(client.calls) == 1  # jediný skutečný request, výsledek sdílen
    assert all(len(bars) == len(results[0]) for bars in results)


async def test_guard_priority_orders_waiting_requests() -> None:
    client = MockHistoricalClient(max_requests=1, window_s=0.05)
    guard = PacingGuard(max_requests=1, window_s=0.05)

    async def request(name: str, day: dt.date, priority: int) -> None:
        await guard.run(key=name, func=lambda: client.fetch_day_bars("ES", day), priority=priority)

    first = asyncio.create_task(request("first", TODAY, 0))
    await asyncio.sleep(0.01)  # první drží jediný slot okna
    low = asyncio.create_task(request("low", TODAY - dt.timedelta(days=2), 5))
    await asyncio.sleep(0.01)
    high = asyncio.create_task(request("high", TODAY - dt.timedelta(days=1), 0))
    await asyncio.gather(first, low, high)

    days_in_order = [day for _, day in client.calls]
    # Vysoká priorita předběhla dřív zařazený low-priority request
    assert days_in_order == [TODAY, TODAY - dt.timedelta(days=1), TODAY - dt.timedelta(days=2)]


# ── Backfill (AC issue #10) ────────────────────────────────────────


async def test_backfill_14_days_without_pacing_violation() -> None:
    client = MockHistoricalClient(max_requests=60, window_s=600, bars_per_day=5)
    guard = PacingGuard(max_requests=60, window_s=600)
    backfiller = UnderlyingBackfiller(client, guard, Settings())

    result = await backfiller.backfill("ES", TODAY)

    # AC: backfill 14 dní (+ aktuální den) proběhne bez pacing violation
    assert len(result) == 15
    assert all(len(bars) == 5 for bars in result.values())
    assert len(client.calls) == 15
    assert client.calls[0] == ("ES", TODAY)  # aktuální den má prioritu 0 → jde první


async def test_backfill_window_is_independent_of_retention() -> None:
    """Delší retence (ADR-0022) nesmí rozšířit backfill.

    `retention_days` řídil obojí; při 90denní retenci by každý start enginu
    znamenal 91 historických dotazů na symbol, protože backfill nepřeskakuje
    dny, které už na disku jsou.
    """
    client = MockHistoricalClient(max_requests=200, window_s=600, bars_per_day=1)
    guard = PacingGuard(max_requests=200, window_s=600)
    settings = Settings(retention_days=90, bars_backfill_days=14)
    backfiller = UnderlyingBackfiller(client, guard, settings)

    result = await backfiller.backfill("ES", TODAY)

    assert len(result) == 15  # 14 dní zpět + aktuální den, ne 91
    assert len(client.calls) == 15


async def test_backfill_respects_tight_pacing_limit() -> None:
    # Limit těsnější než počet dní: guard musí requesty rozprostřít, žádný nesmí spadnout
    client = MockHistoricalClient(max_requests=4, window_s=0.1, bars_per_day=1)
    guard = PacingGuard(max_requests=4, window_s=0.1)
    backfiller = UnderlyingBackfiller(client, guard, Settings())

    result = await backfiller.backfill("ES", TODAY)

    assert len(result) == 15
    assert len(client.calls) == 15


async def test_backfill_day_single_request_priority_zero() -> None:
    # Re-backfill díry po výpadku streamu (#221): jediný den, žádné okno historie
    client = MockHistoricalClient(bars_per_day=7)
    guard = PacingGuard()
    backfiller = UnderlyingBackfiller(client, guard, Settings())

    bars = await backfiller.backfill_day("ES", TODAY)

    assert len(bars) == 7
    assert client.calls == [("ES", TODAY)]


async def test_backfill_skips_failed_day_and_continues() -> None:
    # Mrtvá HMDS farma u jednoho dne nesmí zahodit zbytek okna (#221)
    class FlakyClient:
        def __init__(self) -> None:
            self.calls: list[dt.date] = []

        async def fetch_day_bars(self, symbol: str, day: dt.date) -> Sequence[Bar]:
            self.calls.append(day)
            if day == TODAY - dt.timedelta(days=3):
                raise TimeoutError("mock: HMDS farm broken")
            return [bar_5s(0, 0, close=100.0)]

    client = FlakyClient()
    backfiller = UnderlyingBackfiller(client, PacingGuard(), Settings())

    result = await backfiller.backfill("ES", TODAY)

    assert len(result) == 15
    assert result[TODAY - dt.timedelta(days=3)] == []  # selhaný den = prázdný, ne výjimka
    assert sum(1 for bars in result.values() if bars) == 14


async def test_backfill_razi_puvod_ibkr_hist() -> None:
    """#1055: každý bar z historical cesty nese `source = ibkr_hist` — obě
    veřejné metody (okno i jednodenní re-backfill); živá agregace pole nevyplňuje."""
    from gexlens_engine.storage.parquet_store import BAR_SOURCE_HISTORICAL

    client = MockHistoricalClient(max_requests=60, window_s=600, bars_per_day=3)
    backfiller = UnderlyingBackfiller(client, PacingGuard(), Settings())

    window = await backfiller.backfill("ES", TODAY)
    assert all(bar.source == BAR_SOURCE_HISTORICAL for bars in window.values() for bar in bars)
    single = await backfiller.backfill_day("ES", TODAY)
    assert single and all(bar.source == BAR_SOURCE_HISTORICAL for bar in single)
    # Živá cesta: agregátor staví bary bez původu (writer je zapíše jako `ibkr`)
    assert (
        Bar(
            ts=dt.datetime(2026, 7, 16, tzinfo=dt.UTC), open=1, high=1, low=1, close=1, volume=1
        ).source
        is None
    )


# ── Trvalé subskripce podkladu: jeden stream barů a jeden handler spotu (#1919) ──

ES_FRONT = Contract(conId=1, symbol="ES", secType="FUT", exchange="CME")
MINUTE_0530 = dt.datetime(2026, 11, 30, 5, 30, tzinfo=dt.UTC)


class _Pipeline:
    """Handlery pipeline nad mockem: 5s bary do 1min agregace, ticky spotu do seznamu."""

    def __init__(self, ib: MockIB) -> None:
        self.minutes: list[Bar] = []
        self.incomplete: list[IncompleteMinute] = []
        self.ticks: list[Ticker] = []
        self.aggregator = RealTimeBarAggregator(self.minutes.append, self.incomplete.append)
        self.subs = UnderlyingSubscriptions(
            ib, ES_FRONT, on_bar=self.on_bar, on_tick=self.ticks.append
        )

    def on_bar(self, bars: RealTimeBarList, has_new: bool) -> None:
        latest = bars[-1]
        self.aggregator.add_5s_bar(
            Bar(
                ts=latest.time,
                open=latest.open_,
                high=latest.high,
                low=latest.low,
                close=latest.close,
                volume=float(latest.volume),
            )
        )


def _server_minute(ib: MockIB, start: dt.datetime, volume: float = 5.0) -> None:
    """Server pošle 12 5s barů minuty a první bar další (ten minutu uzavře)."""
    for second in range(0, 65, 5):
        at = start + dt.timedelta(seconds=second)
        ib.emit_realtime_bar(
            RealTimeBar(time=at, open_=6800.0, high=6801.0, low=6799.0, close=6800.5, volume=volume)
        )


async def test_stall_reconnect_resubscribe_da_jeden_stream() -> None:
    """30. 11. 05:08 UTC: hlídač stall obnovil stream po návratu IB Gateway a `resubscribe`
    po reconnectu založil druhý — objem minuty ES dvojnásobný 16 hodin."""
    ib = MockIB()
    await ib.connectAsync("127.0.0.1", 4001, clientId=1, timeout=1)
    pipeline = _Pipeline(ib)
    pipeline.subs.subscribe()  # start pipeline

    ib.drop_connection()  # IB Gateway pryč (~6,8 h)
    await ib.connectAsync("127.0.0.1", 4001, clientId=1, timeout=1)  # API connection ready
    pipeline.subs.restart_bars()  # hlídač stall vidí spojení a stream obnoví
    pipeline.subs.subscribe()  # `resubscribe` po reconnectu

    assert len(ib.realtimeBars()) == 1
    _server_minute(ib, MINUTE_0530)
    assert [bar.volume for bar in pipeline.minutes] == [60.0]  # 12 × 5, ne 120
    # Stream z doby před výpadkem IBKR zahodil se spojením: na novém se neruší,
    # zrušil se jen stream hlídače stall
    assert ib.cancelled_bars == [2]


async def test_vynucena_obnova_bez_reconnectu_nezdvoji_stream_ani_spot() -> None:
    """`resubscribe_now` (#517) volá týž řetěz bez reconnectu: ib_async vrací týž Ticker."""
    ib = MockIB()
    await ib.connectAsync("127.0.0.1", 4001, clientId=1, timeout=1)
    pipeline = _Pipeline(ib)
    first = pipeline.subs.subscribe()
    second = pipeline.subs.subscribe()

    assert second is first
    ib.emit_tick(ES_FRONT)
    assert len(pipeline.ticks) == 1
    assert len(ib.realtimeBars()) == 1
    assert ib.cancelled_bars == [1]
    _server_minute(ib, MINUTE_0530)
    assert [bar.volume for bar in pipeline.minutes] == [60.0]


async def test_stop_zrusi_stream_i_spot() -> None:
    """Roll v settle zastaví pipeline: žádný stream ani handler nesmí přežít."""
    ib = MockIB()
    await ib.connectAsync("127.0.0.1", 4001, clientId=1, timeout=1)
    pipeline = _Pipeline(ib)
    pipeline.subs.subscribe()
    pipeline.subs.restart_bars()
    pipeline.subs.stop()

    assert ib.realtimeBars() == []
    assert ib.cancelled_mkt_data == 1
    ib.emit_tick(ES_FRONT)
    _server_minute(ib, MINUTE_0530)
    assert pipeline.ticks == [] and pipeline.minutes == []
