"""Testy SubscriptionScheduleru (issue #7): dávky, repair fronta, stale, priorita ATM/křídla.

#547 přidává repair backoff per kontrakt a fallback vlastních BS greeks — testy
používají FakeClock, aby se odklady daly řídit deterministicky.
"""

import datetime as dt
import logging

import pytest

from gexlens_engine.config import Settings
from gexlens_engine.ibkr.discovery import OptionContractSpec
from gexlens_engine.ibkr.mock import MockQuoteStreamer
from gexlens_engine.ibkr.scheduler import (
    GREEKS_SOURCE_COMPUTED,
    GREEKS_SOURCE_MODEL,
    GREEKS_WORSENED_SHARE,
    GreeksStallDetector,
    PartialQuote,
    QuoteSnapshot,
    RepairStallDetector,
    SubscriptionScheduler,
    repair_delay_s,
)

SPOT = 7600.0
# Pevné „teď" pro fallback greeks: týden před expirací řetězce (τ > 0)
UTC_NOW = dt.datetime(2026, 7, 10, 14, 0, tzinfo=dt.UTC)


class FakeClock:
    """Deterministický monotonic čas pro testy backoffu (#547)."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += seconds


def chain_360() -> list[OptionContractSpec]:
    """Simulovaný řetězec 360 kontraktů: 180 strikes (krok 5) × C/P (AC issue #7)."""
    strikes = [float(k) for k in range(7155, 8055, 5)]
    assert len(strikes) == 180
    return [
        OptionContractSpec(
            symbol="ES",
            sec_type="FOP",
            expiry="20260716",
            strike=strike,
            right=right,
            exchange="CME",
            trading_class="E3D",
            multiplier="50",
        )
        for strike in strikes
        for right in ("C", "P")
    ]


async def test_full_sweep_caches_everything_under_90s() -> None:
    contracts = chain_360()
    streamer = MockQuoteStreamer(delay_s=0.01)
    scheduler = SubscriptionScheduler(streamer, Settings())

    metrics = await scheduler.sweep(contracts, SPOT)

    assert metrics.total == 360  # cyklus 0 zahrnuje křídla
    assert metrics.greeks_complete == 360
    assert metrics.repair_count == 0
    assert metrics.stale_count == 0
    assert metrics.sweep_duration_s <= 90  # AC: kompletní sweep ≤ 90 s
    assert len(scheduler.quotes()) == 360
    assert scheduler.stale_contracts == set()


async def test_batching_respects_batch_size_and_lines() -> None:
    contracts = chain_360()
    streamer = MockQuoteStreamer(delay_s=0.005)
    scheduler = SubscriptionScheduler(streamer, Settings())

    await scheduler.sweep(contracts, SPOT)

    assert streamer.max_concurrent <= 80  # dávka nikdy nepřekročí batch_size


async def test_incomplete_contracts_repair_and_recover() -> None:
    contracts = chain_360()
    flaky = {spec: 1 for spec in contracts[:10]}  # 10 kontraktů selže na 1. pokus
    streamer = MockQuoteStreamer(fail_first=flaky)
    scheduler = SubscriptionScheduler(streamer, Settings())

    metrics = await scheduler.sweep(contracts, SPOT)

    # AC: nekompletní kontrakty končí v repair frontě a po retry se doplní
    assert metrics.repair_count == 10
    assert metrics.greeks_complete == 360
    assert metrics.stale_count == 0
    assert len(streamer.fetch_calls) == 360 + 10
    assert scheduler.stale_contracts == set()


async def test_persistent_failures_marked_stale_after_max_attempts() -> None:
    contracts = chain_360()
    dead = set(contracts[:4])
    streamer = MockQuoteStreamer(always_fail=dead)
    settings = Settings(repair_max_attempts=3)
    scheduler = SubscriptionScheduler(streamer, settings, clock=FakeClock())

    metrics = await scheduler.sweep(contracts, SPOT)

    assert metrics.repair_count == 4
    assert metrics.stale_count == 4
    assert metrics.greeks_complete == 356
    assert scheduler.stale_contracts == dead
    # 1 pokus v dávce + 1 okamžitý repair; další kola až po backoffu (#547)
    dead_calls = [spec for spec in streamer.fetch_calls if spec in dead]
    assert len(dead_calls) == 4 * (1 + 1)


async def test_stale_flag_clears_after_recovery() -> None:
    contracts = chain_360()
    # 2 ATM kontrakty (sweepují se každý cyklus) selžou celý první sweep
    # (dávka + okamžitý repair), pak se v dalším sweepu zotaví
    atm = [spec for spec in contracts if spec.strike == SPOT]
    assert len(atm) == 2
    flaky = {spec: 2 for spec in atm}
    streamer = MockQuoteStreamer(fail_first=flaky)
    clock = FakeClock()
    scheduler = SubscriptionScheduler(streamer, Settings(), clock=clock)

    first = await scheduler.sweep(contracts, SPOT)
    assert first.stale_count == 2

    clock.advance(60.0)  # minutová kadence — backoff 4 s dávno vypršel
    second = await scheduler.sweep(contracts, SPOT)
    assert second.stale_count == 0
    assert scheduler.stale_contracts == set()
    cached = scheduler.quote(atm[0])
    assert cached is not None
    assert not cached.stale
    assert cached.source == GREEKS_SOURCE_MODEL


async def test_wings_swept_only_every_kth_cycle() -> None:
    contracts = chain_360()
    streamer = MockQuoteStreamer()
    settings = Settings(wings_sweep_every=3, atm_sweep_width=30)
    scheduler = SubscriptionScheduler(streamer, settings)

    m0 = await scheduler.sweep(contracts, SPOT)
    m1 = await scheduler.sweep(contracts, SPOT)
    m2 = await scheduler.sweep(contracts, SPOT)
    m3 = await scheduler.sweep(contracts, SPOT)

    assert m0.total == 360  # cyklus 0: ATM + křídla
    # Cykly 1–2: jen ATM ± 30 strikes = 61 strikes × C/P
    assert m1.total == 61 * 2
    assert m2.total == 61 * 2
    assert m3.total == 360  # cyklus 3: opět křídla


async def test_streamer_exception_does_not_kill_sweep() -> None:
    contracts = chain_360()[:8]

    class ExplodingStreamer(MockQuoteStreamer):
        async def fetch_quote(
            self, spec: OptionContractSpec, timeout_s: float
        ) -> QuoteSnapshot | PartialQuote | None:
            if spec is contracts[0]:
                raise RuntimeError("mock: pacing violation")
            return await super().fetch_quote(spec, timeout_s)

    streamer = ExplodingStreamer()
    scheduler = SubscriptionScheduler(streamer, Settings())

    metrics = await scheduler.sweep(contracts, SPOT)

    # Výjimka streamu = nekompletní kontrakt, sweep běží dál (SPEC kap. 8: odolnost)
    assert metrics.greeks_complete == 7
    assert metrics.stale_count == 1


# ── Detekce tiché ztráty Greeks (#306) ─────────────────────────────


def test_greeks_stall_detector_reports_once_and_recovers() -> None:
    """Podíl stale nad prahem po N sweepech → "stalled"; návrat → "recovered"."""
    detector = GreeksStallDetector(stale_share=0.1, stall_cycles=3)

    # 27 % stale, ale ještě ne dost cyklů
    assert detector.observe(total=222, stale=61) is None
    assert detector.observe(total=222, stale=61) is None
    assert detector.observe(total=222, stale=61) == "stalled"
    assert detector.stalled
    # Alert jde právě jednou, i když stav trvá
    assert detector.observe(total=222, stale=61) is None

    assert detector.observe(total=228, stale=0) == "recovered"
    assert not detector.stalled
    assert detector.observe(total=228, stale=0) is None


def test_greeks_stall_detector_ignores_noise_and_empty_sweeps() -> None:
    detector = GreeksStallDetector(stale_share=0.1, stall_cycles=3)
    # Občasný výpadek pod prahem sérii nezaloží
    for _ in range(10):
        assert detector.observe(total=100, stale=5) is None
    # Prázdný sweep není z čeho hodnotit a nesmí sérii ani založit, ani zrušit
    assert detector.observe(total=100, stale=50) is None
    assert detector.observe(total=0, stale=0) is None
    assert detector.observe(total=100, stale=50) is None
    assert detector.observe(total=100, stale=50) == "stalled"


def test_greeks_stall_detector_zhorseni_ohlasi_jednou() -> None:
    """#1880 (NQ 24. 11. 2026): alert na 28 ze 122, po reconnectu 121 ze 122 bez
    alertu. Výpadek ohlášený do 50 % ohlásí překročení 50 % ještě jednou; další
    zhoršení ani kolísání nic nehlásí, obnova stav zapomene."""
    assert GREEKS_WORSENED_SHARE == 0.5
    detector = GreeksStallDetector(stale_share=0.1, stall_cycles=2)
    assert detector.observe(total=122, stale=28) is None
    assert detector.observe(total=122, stale=28) == "stalled"
    assert detector.observe(total=122, stale=61) is None  # přesně 50 % = ještě ne
    assert detector.observe(total=122, stale=121) == "worsened"
    assert detector.observe(total=122, stale=40) is None
    assert detector.observe(total=122, stale=121) is None
    assert detector.observe(total=122, stale=0) == "recovered"
    # nový výpadek se zhoršit smí znovu
    assert detector.observe(total=122, stale=28) is None
    assert detector.observe(total=122, stale=28) == "stalled"
    assert detector.observe(total=122, stale=100) == "worsened"


def test_greeks_stall_detector_vypadek_nad_polovinou_zhorseni_nehlasi() -> None:
    """#1880: výpadek ohlášený už nad 50 % (24. 11. 08:38 „95 z 96“) zhoršení
    nehlásí; zhoršení před ohlášením se nehlásí vůbec. Reset (hrana otevření trhu,
    #1307) zapomene i zhoršení."""
    detector = GreeksStallDetector(stale_share=0.1, stall_cycles=2)
    assert detector.observe(total=96, stale=95) is None
    assert detector.observe(total=96, stale=95) == "stalled"
    assert detector.observe(total=96, stale=96) is None
    detector.reset()
    assert detector.observe(total=96, stale=20) is None
    assert detector.observe(total=96, stale=20) == "stalled"
    assert detector.observe(total=96, stale=90) == "worsened"


# ── Repair backoff per kontrakt (#547) ─────────────────────────────


def test_repair_delay_roste_exponencialne_se_stropem() -> None:
    """Posloupnost odkladů: okamžitý retry, pak 4 → 8 → 16 → … → strop 300 s."""
    delays = [repair_delay_s(rounds, 4.0, 300.0) for rounds in range(1, 11)]
    assert delays == [0.0, 4.0, 8.0, 16.0, 32.0, 64.0, 128.0, 256.0, 300.0, 300.0]


async def test_backoff_odklada_pokusy_mrtveho_kontraktu() -> None:
    """#547: mrtvý kontrakt se nefetchuje každý sweep, ale až po vypršení odkladu."""
    contracts = chain_360()
    dead = {spec for spec in contracts if spec.strike == SPOT}
    assert len(dead) == 2
    streamer = MockQuoteStreamer(always_fail=dead)
    clock = FakeClock()
    scheduler = SubscriptionScheduler(streamer, Settings(), clock=clock)

    def dead_calls() -> int:
        return sum(1 for spec in streamer.fetch_calls if spec in dead)

    await scheduler.sweep(contracts, SPOT)
    assert dead_calls() == 2 * 2  # dávka + okamžitý repair, pak due = +4 s

    # Čas se nehnul → kontrakt je v backoffu, sweep ho přeskočí (stále stale)
    metrics = await scheduler.sweep(contracts, SPOT)
    assert dead_calls() == 2 * 2
    assert metrics.stale_count == 2

    clock.advance(4.0)  # 3. kolo je na řadě → 1 pokus, další due = +8 s
    await scheduler.sweep(contracts, SPOT)
    assert dead_calls() == 2 * 3

    clock.advance(4.0)  # jen 4 s z 8 → pořád v backoffu
    await scheduler.sweep(contracts, SPOT)
    assert dead_calls() == 2 * 3

    clock.advance(4.0)  # 8 s uplynulo → 4. kolo
    await scheduler.sweep(contracts, SPOT)
    assert dead_calls() == 2 * 4


async def test_stalled_count_po_n_kolech_a_navrat() -> None:
    """#547: po repair_stall_rounds neúspěšných kolech metriky hlásí zaseknuté striky."""
    contracts = chain_360()
    dead = {spec for spec in contracts if spec.strike == SPOT and spec.right == "C"}
    streamer = MockQuoteStreamer(always_fail=dead)
    clock = FakeClock()
    scheduler = SubscriptionScheduler(streamer, Settings(repair_stall_rounds=3), clock=clock)

    first = await scheduler.sweep(contracts, SPOT)
    assert first.stalled_count == 0  # 2 kola nestačí

    clock.advance(60.0)
    second = await scheduler.sweep(contracts, SPOT)
    assert second.stalled_count == 1  # 3. kolo neúspěšné

    # TWS se zotaví → stav kontraktu se čistí a stalled_count padá na nulu
    streamer.always_fail.clear()
    clock.advance(60.0)
    third = await scheduler.sweep(contracts, SPOT)
    assert third.stalled_count == 0
    assert third.stale_count == 0


def test_repair_stall_detector_hrana_prave_jednou() -> None:
    """Alert strikes_stalled jde právě jednou; recovery při návratu na nulu."""
    detector = RepairStallDetector()
    assert detector.observe(0) is None
    assert detector.observe(74) == "stalled"
    assert detector.stalled
    assert detector.observe(74) is None  # anti-spam
    assert detector.observe(30) is None  # pořád zaseknuté, jen méně
    assert detector.observe(0) == "recovered"
    assert not detector.stalled
    assert detector.observe(0) is None


# ── Fallback vlastní greeks (#547) ─────────────────────────────────


async def test_fallback_greeks_po_n_sweepech_bez_tws_modelu() -> None:
    """Kotace tečou, TWS model mlčí → po N sweepech BS dopočet z mid ceny."""
    contracts = chain_360()
    atm = [spec for spec in contracts if spec.strike == SPOT]
    streamer = MockQuoteStreamer(partial_greeks=set(atm))
    clock = FakeClock()
    scheduler = SubscriptionScheduler(
        streamer,
        Settings(greeks_fallback_sweeps=2),
        clock=clock,
        utc_now=lambda: UTC_NOW,
    )

    first = await scheduler.sweep(contracts, SPOT)
    assert first.stale_count == 2  # 1. sweep: ještě se čeká na TWS model
    assert first.computed_greeks == 0

    clock.advance(60.0)
    second = await scheduler.sweep(contracts, SPOT)
    assert second.stale_count == 0
    assert second.computed_greeks == 2
    assert second.greeks_complete == second.total

    call = next(spec for spec in atm if spec.right == "C")
    put = next(spec for spec in atm if spec.right == "P")
    cached_call = scheduler.quote(call)
    cached_put = scheduler.quote(put)
    assert cached_call is not None and cached_put is not None
    assert cached_call.source == GREEKS_SOURCE_COMPUTED
    assert not cached_call.stale
    # BS hodnoty ze skutečné inverze: IV > 0, ATM call delta ~0.5, gamma > 0
    assert cached_call.snapshot.iv > 0.0
    assert 0.4 < cached_call.snapshot.delta < 0.6
    assert cached_call.snapshot.gamma > 0.0
    assert -0.6 < cached_put.snapshot.delta < -0.4
    # Kotace se přebírají z částečného snapshotu
    assert cached_call.snapshot.bid == 10.0
    assert cached_call.snapshot.ask == 10.5


async def test_fallback_nekonverguje_strike_zustava_nekompletni() -> None:
    """Kraj (#547): mid pod vnitřní hodnotou → žádné vymyšlené hodnoty, stale."""
    contracts = chain_360()
    itm = {spec for spec in contracts if spec.strike == 7500.0 and spec.right == "C"}
    # Mock mid 10.25 « vnitřní hodnota 100 → IV inverze musí odmítnout
    streamer = MockQuoteStreamer(partial_greeks=itm)
    clock = FakeClock()
    scheduler = SubscriptionScheduler(
        streamer,
        Settings(greeks_fallback_sweeps=1),
        clock=clock,
        utc_now=lambda: UTC_NOW,
    )

    metrics = await scheduler.sweep(contracts, SPOT)

    assert metrics.computed_greeks == 0
    assert metrics.stale_count == 1
    assert scheduler.stale_contracts == itm
    assert scheduler.quote(next(iter(itm))) is None


async def test_fallback_ustoupi_kdyz_se_tws_model_vrati() -> None:
    """Návrat TWS modelu: zdroj greeks se vrací na model a stav repair se čistí."""
    contracts = chain_360()
    atm_call = next(spec for spec in contracts if spec.strike == SPOT and spec.right == "C")
    # První 2 pokusy jen kotace bez greeks, od 3. plná sada z TWS
    streamer = MockQuoteStreamer(partial_first={atm_call: 2})
    clock = FakeClock()
    scheduler = SubscriptionScheduler(
        streamer,
        Settings(greeks_fallback_sweeps=1),
        clock=clock,
        utc_now=lambda: UTC_NOW,
    )

    first = await scheduler.sweep(contracts, SPOT)
    assert first.computed_greeks == 1  # dávka + repair bez modelu → fallback
    cached = scheduler.quote(atm_call)
    assert cached is not None
    assert cached.source == GREEKS_SOURCE_COMPUTED

    clock.advance(60.0)
    second = await scheduler.sweep(contracts, SPOT)
    assert second.computed_greeks == 0
    assert second.stalled_count == 0
    cached = scheduler.quote(atm_call)
    assert cached is not None
    assert cached.source == GREEKS_SOURCE_MODEL
    assert cached.snapshot.iv == 0.15  # hodnoty zase z TWS modelu


async def test_reset_na_otevreni_zahodi_backoff_ale_bs_dopocet_drzi() -> None:
    """#1307: hrana otevření trhu zahodí repair kola a backoff ze zavřeného trhu
    (žádný `strikes_stalled`, striky se fetchují hned), ale čítače BS fallbacku
    ne — kontrakt bez TWS greeks dostane BS dopočet z čerstvých kotací už
    v prvním sweepu seance, ne až po `greeks_fallback_sweeps` sweepech stale."""
    contracts = chain_360()
    atm = {spec for spec in contracts if spec.strike == SPOT}
    streamer = MockQuoteStreamer(partial_greeks=atm)
    clock = FakeClock()
    settings = Settings()
    scheduler = SubscriptionScheduler(streamer, settings, clock=clock, utc_now=lambda: UTC_NOW)

    def atm_calls() -> int:
        return sum(1 for spec in streamer.fetch_calls if spec in atm)

    # Zavřený trh: TWS model mlčí sweep za sweepem, kola rostou až do stall
    for _ in range(settings.repair_stall_rounds):
        clock.advance(settings.repair_backoff_max_s + 1.0)
        closed = await scheduler.sweep(contracts, SPOT)
    assert closed.stalled_count == len(atm)
    assert closed.computed_greeks == len(atm)

    scheduler.reset_repair_state()
    before = atm_calls()
    opened = await scheduler.sweep(contracts, SPOT)  # hodiny stojí: backoff je pryč

    assert atm_calls() > before  # žádný odklad z víkendu
    assert opened.stalled_count == 0
    assert opened.stale_count == 0
    assert opened.computed_greeks == len(atm)


# ── Mlčící IBKR: první dávka bez kotace ukončí sweep (#1710) ───────


async def test_mlcici_ibkr_sweep_skonci_prvni_davkou_v_rozpoctu_cyklu(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Error 1100: každá dávka čeká timeout naprázdno; sweep skončí po první (#1710).

    3. 11. 2026 trval sweep NQ 36,4 s (dávky po 4 s + 3 kola repair) a kolo
    minuty 107,8 s. Teď stojí jeden `batch_timeout_s`, takže ES, NQ i oba
    sekundáry se vejdou do minuty.
    """
    contracts = chain_360()
    settings = Settings(batch_timeout_s=0.2)
    streamer = MockQuoteStreamer(always_fail=set(contracts), delay_s=settings.batch_timeout_s)
    scheduler = SubscriptionScheduler(streamer, settings, utc_now=lambda: UTC_NOW)

    with caplog.at_level(logging.INFO, logger="gexlens_engine.ibkr.scheduler"):
        metrics = await scheduler.sweep(contracts, SPOT)

    assert len(streamer.fetch_calls) == settings.batch_size  # jen první dávka, bez repair
    assert metrics.sweep_duration_s < 2 * settings.batch_timeout_s
    assert 4 * metrics.sweep_duration_s < 60.0  # ES, NQ a dva sekundáry v jedné minutě
    assert metrics.greeks_complete == 0 and metrics.stale_count == len(contracts)
    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 1 and "IBKR mlčí" in warnings[0].getMessage()
    assert not any("Repair:" in r.getMessage() for r in caplog.records)


async def test_mlcici_ibkr_hlasi_jen_hranu_a_navrat(caplog: pytest.LogCaptureFixture) -> None:
    """Varování jen na začátku ticha, při návratu jeden řádek a sweep znovu celý (#1710)."""
    contracts = chain_360()
    streamer = MockQuoteStreamer()
    clock = FakeClock()
    scheduler = SubscriptionScheduler(streamer, Settings(), clock=clock, utc_now=lambda: UTC_NOW)
    await scheduler.sweep(contracts, SPOT)  # zdravý sweep naplní cache
    streamer.always_fail = set(contracts)  # Error 1100

    atm = {spec for spec in contracts if spec.strike == SPOT}
    with caplog.at_level(logging.INFO, logger="gexlens_engine.ibkr.scheduler"):
        first = await scheduler.sweep(contracts, SPOT)
        second = await scheduler.sweep(contracts, SPOT)
        # Ticho neeskaluje backoff: druhý sweep zkusil znovu tutéž ATM dávku
        silent_calls = streamer.fetch_calls[len(contracts) :]
        assert len(silent_calls) == 2 * 80
        assert set(silent_calls[80:]) == set(silent_calls[:80])
        assert scheduler._fail_rounds == {} and scheduler._due_at == {}
        assert first.greeks_complete == 0 and second.greeks_complete == 0
        # Cache z doby před tichem zůstává, ale nese stale (stáří vidí UI)
        assert atm <= scheduler.stale_contracts
        assert all(quote.stale for spec in atm if (quote := scheduler.quote(spec)) is not None)
        streamer.always_fail.clear()  # IBKR zase dodává
        recovered = await scheduler.sweep(contracts, SPOT)

    # Po návratu je ATM čerstvé hned v prvním sweepu, žádný odklad
    assert recovered.greeks_complete == recovered.total and recovered.stale_count == 0
    records = [(r.levelno, r.getMessage()) for r in caplog.records]
    warnings = [msg for level, msg in records if level == logging.WARNING]
    assert len(warnings) == 1 and "IBKR mlčí" in warnings[0]
    assert sum("zase dodává kotace" in msg for _, msg in records) == 1


async def test_ticha_pozdejsi_davka_sweep_neukonci() -> None:
    """Jen první dávka rozhoduje: zdravé ATM a mlčící křídla = sweep jde celý (#1710)."""
    contracts = chain_360()
    atm_80 = sorted(contracts, key=lambda spec: abs(spec.strike - SPOT))[:80]
    wings = set(contracts) - set(atm_80)
    streamer = MockQuoteStreamer(always_fail=wings)
    scheduler = SubscriptionScheduler(streamer, Settings(), clock=FakeClock())

    metrics = await scheduler.sweep(contracts, SPOT)

    assert not scheduler._silent
    assert len(set(streamer.fetch_calls)) == len(contracts)  # i křídla se zkusila
    assert metrics.greeks_complete == 80 and metrics.stale_count == len(wings)


@pytest.mark.parametrize(
    ("utc_now", "level"),
    [
        (dt.datetime(2026, 11, 7, 15, 0, tzinfo=dt.UTC), logging.INFO),  # sobota
        (dt.datetime(2026, 11, 10, 22, 30, tzinfo=dt.UTC), logging.INFO),  # denní pauza
        (dt.datetime(2026, 11, 8, 22, 30, tzinfo=dt.UTC), logging.INFO),  # neděle před otevřením
        (dt.datetime(2026, 11, 8, 23, 5, tzinfo=dt.UTC), logging.WARNING),  # nedělní otevření
        (dt.datetime(2026, 11, 9, 15, 0, tzinfo=dt.UTC), logging.WARNING),  # pondělí RTH
    ],
)
async def test_ticho_pri_zavrenem_trhu_jen_info(
    caplog: pytest.LogCaptureFixture, utc_now: dt.datetime, level: int
) -> None:
    """Zavřený trh: ticho IBKR je očekávané, jen INFO; otevřený trh varování (AGENTS.md)."""
    contracts = chain_360()
    streamer = MockQuoteStreamer(always_fail=set(contracts))
    scheduler = SubscriptionScheduler(streamer, Settings(), utc_now=lambda: utc_now)

    with caplog.at_level(logging.INFO, logger="gexlens_engine.ibkr.scheduler"):
        await scheduler.sweep(contracts, SPOT)

    silence = [r for r in caplog.records if "první dávka bez jediné kotace" in r.getMessage()]
    assert len(silence) == 1 and silence[0].levelno == level


async def test_prvni_davka_jde_od_atm() -> None:
    """První dávka = nejlikvidnější striky kolem spotu, ne nejnižší striky křídel (#1710)."""
    contracts = chain_360()
    streamer = MockQuoteStreamer()
    scheduler = SubscriptionScheduler(streamer, Settings())

    await scheduler.sweep(contracts, SPOT)

    first = streamer.fetch_calls[:80]
    assert max(abs(spec.strike - SPOT) for spec in first) <= 20 * 5  # ±20 striků po 5 b
    assert len(streamer.fetch_calls) == len(contracts)


async def test_castecne_kotace_nejsou_ticho() -> None:
    """Kotace bez greeks (TWS model mlčí) = IBKR žije; sweep jde celý a repair běží (#547)."""
    contracts = chain_360()
    streamer = MockQuoteStreamer(partial_greeks=set(contracts))
    scheduler = SubscriptionScheduler(streamer, Settings(), clock=FakeClock())

    await scheduler.sweep(contracts, SPOT)

    assert not scheduler._silent
    assert len(streamer.fetch_calls) >= len(contracts)


async def test_not_connected_jeden_radek_bez_tracebacku(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Restart Gateway: „Not connected“ u každého kontraktu = jeden řádek, ne traceback (#1710)."""
    contracts = chain_360()

    class DisconnectedStreamer(MockQuoteStreamer):
        async def fetch_quote(
            self, spec: OptionContractSpec, timeout_s: float
        ) -> QuoteSnapshot | PartialQuote | None:
            self.fetch_calls.append(spec)
            raise ConnectionError("Not connected")

    streamer = DisconnectedStreamer()
    scheduler = SubscriptionScheduler(streamer, Settings(), utc_now=lambda: UTC_NOW)

    with caplog.at_level(logging.INFO, logger="gexlens_engine.ibkr.scheduler"):
        metrics = await scheduler.sweep(contracts, SPOT)

    assert len(streamer.fetch_calls) == 80
    assert metrics.stale_count == len(contracts)
    assert not any(r.exc_info for r in caplog.records)
    messages = [r.getMessage() for r in caplog.records]
    assert len(messages) == 1 and "Not connected u 80 kontraktů" in messages[0]


# ── Zamrznutí procesu: monotónní hodiny přes spánek stojí (#1784) ──


class FakeWall:
    """Nástěnné hodiny (UTC) posouvané nezávisle na monotónních (#1784)."""

    def __init__(self) -> None:
        self.now = UTC_NOW

    def __call__(self) -> dt.datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += dt.timedelta(seconds=seconds)


async def test_spanek_hostitele_zahodi_cache_a_minuta_je_mezera(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """6. 11. 2026: VM stála 6 h, monotónní hodiny ne → kotace z 08:55 se stářím 0–14 s.

    Sweep po probuzení nesmí vrátit kotace z doby před spánkem: cache je pryč,
    minuta nemá ani čerstvě staženou kotaci (mezera) a další sweep jde celý
    i s křídly, jako po startu.
    """
    contracts = chain_360()
    streamer = MockQuoteStreamer()
    clock, wall = FakeClock(), FakeWall()
    settings = Settings(wings_sweep_every=3, atm_sweep_width=30)
    scheduler = SubscriptionScheduler(streamer, settings, clock=clock, utc_now=wall)

    await scheduler.sweep(contracts, SPOT)  # cyklus 0: ATM i křídla
    clock.advance(60.0)
    wall.advance(60.0)
    await scheduler.sweep(contracts, SPOT)  # cyklus 1: jen ATM
    assert len(scheduler.quotes()) == 360
    calls_before = len(streamer.fetch_calls)

    # Spánek: nástěnné hodiny utečou o 6 h, monotónní jen o pár sekund běhu
    clock.advance(5.0)
    wall.advance(6 * 3600.0 + 5.0)
    with caplog.at_level(logging.WARNING, logger="gexlens_engine.ibkr.scheduler"):
        frozen = await scheduler.sweep(contracts, SPOT)

    assert frozen.total == 0 and frozen.greeks_complete == 0
    assert scheduler.quotes() == {}
    assert scheduler.stale_contracts == set()
    assert len(streamer.fetch_calls) == calls_before  # minuta bez jediné kotace
    warnings = [r.getMessage() for r in caplog.records]
    assert len(warnings) == 1 and "Proces stál" in warnings[0] and "360 kotací" in warnings[0]

    clock.advance(60.0)
    wall.advance(60.0)
    after = await scheduler.sweep(contracts, SPOT)
    assert after.total == 360  # křídla hned, ne až za `wings_sweep_every` cyklů
    assert after.greeks_complete == 360
    assert all(quote.age_s(clock()) == 0.0 for quote in scheduler.quotes().values())


@pytest.mark.parametrize(
    ("wall_s", "mono_s"),
    [
        (60.0, 60.0),  # běžný chod: obě hodiny stejně
        (80.0, 60.0),  # korekce času pod prahem
        (60.0, 90.0),  # nástěnné hodiny posunuté zpět: zamrznutí to není
    ],
)
async def test_rozchod_hodin_pod_prahem_cache_drzi(
    caplog: pytest.LogCaptureFixture, wall_s: float, mono_s: float
) -> None:
    """Rozchod do `CLOCK_FREEZE_THRESHOLD_S` nebo opačným směrem cache nezahodí (#1784)."""
    contracts = chain_360()
    streamer = MockQuoteStreamer()
    clock, wall = FakeClock(), FakeWall()
    settings = Settings(wings_sweep_every=3, atm_sweep_width=30)
    scheduler = SubscriptionScheduler(streamer, settings, clock=clock, utc_now=wall)

    await scheduler.sweep(contracts, SPOT)
    with caplog.at_level(logging.WARNING, logger="gexlens_engine.ibkr.scheduler"):
        for _ in range(3):
            clock.advance(mono_s)
            wall.advance(wall_s)
            metrics = await scheduler.sweep(contracts, SPOT)
            assert metrics.total > 0
            assert len(scheduler.quotes()) == 360

    assert not any("Proces stál" in r.getMessage() for r in caplog.records)
