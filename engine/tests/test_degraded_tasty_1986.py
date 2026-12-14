"""Degradovaný start z definic tastytrade, když cache nejde použít (#1986, varianta B).

Data ve tvaru odpovědí tasty ze sondy 14. 12. 2026 (prosincový roll ES): týdenní
opce 14.–17. 12. a kvartální ES 18. 12. (AM) mají podklad /ESZ6, EW3 18. 12. (PM)
a další už /ESH7. Roll date Z6 je čt 10. 12. (expirace 18. 12. − 8 d).
"""

from __future__ import annotations

import asyncio
import datetime as dt
import json
import logging
from dataclasses import asdict
from pathlib import Path
from typing import Any, cast

import pytest
from ib_async import IB, Future

from gexlens_engine.__main__ import (
    _contract_from_cache,
    _fallback_discovery,
    _qualify_front,
    _verify_tasty_chain,
)
from gexlens_engine.discovery_cache import (
    CACHE_FILENAME,
    SOURCE_CACHE,
    SOURCE_TASTY,
    DiscoveryCache,
    FrontFuture,
    tasty_discovery,
)
from gexlens_engine.ibkr.discovery import ChainDiscovery, ExpiryInfo
from gexlens_engine.tasty.session import TastySession
from gexlens_engine.tasty.symbols import (
    SymbolMap,
    TastyDefinitions,
    TastyExpiration,
    TastyFuture,
)

FETCHED = dt.datetime(2026, 12, 10, 0, 5, tzinfo=dt.UTC)
# Den před roll date (9. 12.) a roll date (10. 12.), obojí poledne UTC
BEFORE_ROLL = dt.datetime(2026, 12, 9, 12, 0, tzinfo=dt.UTC)
ROLL_DAY = dt.datetime(2026, 12, 10, 12, 0, tzinfo=dt.UTC)


def _future_item(symbol: str, last: str) -> dict[str, object]:
    return {
        "symbol": f"/{symbol}",
        "streamer-symbol": f"/{symbol[:3]}2{symbol[3]}:XCME",
        "exchange-symbol": symbol,
        "expiration-date": last,
        "last-trade-date": last,
        "notional-multiplier": "50.0",
        "exchange": "CME",
        "future-product": {"code": "ES", "exchange": "CME"},
    }


def _expiration(root: str, underlying: str, date: str, strikes: list[float]) -> dict[str, object]:
    return {
        "underlying-symbol": underlying,
        "root-symbol": "/ES",
        "option-root-symbol": root,
        "expiration-date": date,
        "settlement-type": "PM",
        "strikes": [
            {
                "strike-price": f"{strike:.1f}",
                "call-streamer-symbol": f"./{root}C{strike:.0f}:XCME",
                "put-streamer-symbol": f"./{root}P{strike:.0f}:XCME",
            }
            for strike in strikes
        ],
    }


FUTURES = [
    _future_item("ESZ6", "2026-12-18"),
    _future_item("ESH7", "2027-03-19"),
    _future_item("ESM7", "2027-06-17"),
]
EXPIRATIONS = [
    _expiration("E2B", "/ESZ6", "2026-12-08", [6900.0, 6905.0]),
    _expiration("E2C", "/ESZ6", "2026-12-09", [6900.0, 6905.0]),
    _expiration("E2D", "/ESZ6", "2026-12-10", [6900.0, 6905.0]),
    _expiration("EW2", "/ESZ6", "2026-12-11", [6900.0, 6905.0]),
    _expiration("E2A", "/ESZ6", "2026-12-14", [6900.0, 6905.0]),
    _expiration("ES", "/ESZ6", "2026-12-18", [6900.0, 6910.0]),
    _expiration("EW3", "/ESH7", "2026-12-18", [6950.0, 6900.0, 6925.0]),
    _expiration("E3A", "/ESH7", "2026-12-21", [6900.0, 6925.0]),
    _expiration("ES", "/ESH7", "2027-03-19", [6900.0, 7000.0]),
]


class _FakeSession:
    async def get_json(self, path: str) -> dict[str, Any]:
        if path.startswith("/instruments/futures"):
            return {"data": {"items": FUTURES}}
        if path.startswith("/futures-option-chains/ES/nested"):
            return {
                "data": {
                    "option-chains": [
                        {
                            "underlying-symbol": "/ES",
                            "root-symbol": "/ES",
                            "expirations": EXPIRATIONS,
                        }
                    ]
                }
            }
        raise AssertionError(path)


def _loaded_map() -> SymbolMap:
    symbol_map = SymbolMap(
        cast(TastySession, _FakeSession()), front_roll_days=8, clock=lambda: FETCHED
    )

    async def load() -> None:
        await symbol_map.front_future("ES", epoch=("den", FETCHED.date()))
        await symbol_map.chain("ES", FETCHED.date())

    asyncio.run(load())
    return symbol_map


def _definitions() -> TastyDefinitions:
    definitions = _loaded_map().definitions("ES")
    assert definitions is not None
    return definitions


def test_symbol_map_drzi_definice_futures_i_expiraci() -> None:
    symbol_map = _loaded_map()
    definitions = symbol_map.definitions("ES")
    assert definitions is not None
    assert definitions.fetched_at == FETCHED
    assert [f.exchange_symbol for f in definitions.futures] == ["ESZ6", "ESH7", "ESM7"]
    h7 = definitions.futures[1]
    assert h7 == TastyFuture("/ESH7", "ESH7", dt.date(2027, 3, 19), 50.0, "CME", "ES")
    ew3 = next(e for e in definitions.expirations if e.trading_class == "EW3")
    # Striky seřazené (IBKR discovery je vrací seřazené po třídě)
    assert ew3 == TastyExpiration("EW3", "/ESH7", "20261218", (6900.0, 6925.0, 6950.0))
    # Pinovaný ticker sdílí definice kořene (#1191)
    assert symbol_map.definitions("ESZ6") == definitions


def test_definice_az_po_futures_i_retezu() -> None:
    symbol_map = SymbolMap(cast(TastySession, _FakeSession()), clock=lambda: FETCHED)
    assert symbol_map.definitions("ES") is None
    asyncio.run(symbol_map.chain("ES", FETCHED.date()))
    # Řetěz bez futures nestačí: podklad není z čeho vybrat
    assert symbol_map.definitions("ES") is None


def test_roll_date_bere_novy_kontrakt_a_jeho_retez() -> None:
    """Přesně případ serveru 10. 12.: cache se Z6 neplatí, tasty dá H7 a řetěz H7."""
    cached = tasty_discovery("ES", _definitions(), now=ROLL_DAY, front_roll_days=8)
    assert cached is not None
    assert cached.source == SOURCE_TASTY
    assert cached.source_label == "definic tastytrade"
    assert cached.stored_at == FETCHED
    assert cached.front == FrontFuture(
        symbol="ES",
        con_id=0,
        exchange="CME",
        multiplier="50",
        last_trade_date="20270319",
        local_symbol="ESH7",
        trading_class="ES",
    )
    # Jen opce na H7, seřazené podle expirace a třídy jako IBKR discovery;
    # týdenní opce na dobíhající Z6 v roll týdnu ne (ADR-0039 bod 1)
    assert [(i.trading_class, i.expiry) for i in cached.expiries] == [
        ("EW3", "20261218"),
        ("E3A", "20261221"),
        ("ES", "20270319"),
    ]
    assert all(i.exchange == "CME" and i.multiplier == "50" for i in cached.expiries)
    assert cached.unexpired(ROLL_DAY)[0].expiry == "20261218"


def test_den_pred_roll_date_drzi_dobihajici_kontrakt() -> None:
    cached = tasty_discovery("ES", _definitions(), now=BEFORE_ROLL, front_roll_days=8)
    assert cached is not None
    assert cached.front.local_symbol == "ESZ6"
    assert cached.front.last_trade_date == "20261218"
    # Dnešní 0DTE (9. 12.) je první nevypršená, včerejší 8. 12. vypršela
    assert [i.expiry for i in cached.unexpired(BEFORE_ROLL)][:2] == ["20261209", "20261210"]


def test_podklad_od_ibkr_ma_prednost_pred_roll_pravidlem() -> None:
    """IBKR podklad našlo, jen řetěz ne: tasty dá řetěz téhož kontraktu."""
    cached = tasty_discovery(
        "ES", _definitions(), now=ROLL_DAY, front_roll_days=8, front_local_symbol="ESZ6"
    )
    assert cached is not None
    assert cached.front.local_symbol == "ESZ6"
    assert {i.trading_class for i in cached.expiries} >= {"E2A", "ES"}
    assert (
        tasty_discovery(
            "ES", _definitions(), now=ROLL_DAY, front_roll_days=8, front_local_symbol="ESU7"
        )
        is None
    )


def test_pinovany_kontrakt_plati_do_expirace() -> None:
    """#1191: pinovaný ESZ6 roll pravidlo nemá, po expiraci se nepoužije."""
    in_roll_week = dt.datetime(2026, 12, 14, 12, 0, tzinfo=dt.UTC)
    cached = tasty_discovery("ESZ6", _definitions(), now=in_roll_week, front_roll_days=8)
    assert cached is not None
    assert cached.symbol == "ESZ6"
    assert cached.front.local_symbol == "ESZ6"
    after_expiry = dt.datetime(2026, 12, 19, 12, 0, tzinfo=dt.UTC)
    assert tasty_discovery("ESZ6", _definitions(), now=after_expiry, front_roll_days=8) is None


def test_bez_kontraktu_nad_roll_oknem_ani_nevyprsene_expirace_nic() -> None:
    definitions = _definitions()
    only_z6 = TastyDefinitions(definitions.futures[:1], definitions.expirations, FETCHED)
    # Žádný návrat k dobíhajícímu kontraktu (ADR-0039 bod 1)
    assert tasty_discovery("ES", only_z6, now=ROLL_DAY, front_roll_days=8) is None
    no_chain = TastyDefinitions(definitions.futures, (), FETCHED)
    assert tasty_discovery("ES", no_chain, now=ROLL_DAY, front_roll_days=8) is None


def _cache_with_z6(tmp_path: Path, age: dt.timedelta) -> DiscoveryCache:
    """Cache se Z6 stará `age` — stáří měří `load` proti skutečnému času."""
    path = tmp_path / CACHE_FILENAME
    record = {
        "stored_at": (dt.datetime.now(dt.UTC) - age).isoformat(),
        "front": asdict(FrontFuture("ES", 649180600, "CME", "50", "20261218", "ESZ6", "ES")),
        "expiries": [
            {
                "trading_class": "E2D",
                "expiry": "20261210",
                "exchange": "CME",
                "multiplier": "50",
                "strikes": [6900.0],
            }
        ],
    }
    path.write_text(json.dumps({"ES": record}), encoding="utf-8")
    return DiscoveryCache(path)


def test_fallback_nejdriv_cache_pak_tasty(tmp_path: Path) -> None:
    cache = _cache_with_z6(tmp_path, dt.timedelta(hours=1))
    definitions = _definitions()

    def tasty(symbol: str, now: dt.datetime, local: str | None) -> Any:
        return tasty_discovery(
            symbol, definitions, now=now, front_roll_days=8, front_local_symbol=local
        )

    before = _fallback_discovery(
        "ES", BEFORE_ROLL, discovery_cache=cache, tasty_definitions=tasty, front_roll_days=8
    )
    assert before is not None and before.source == SOURCE_CACHE
    assert before.front.con_id == 649180600
    # Roll date: cache se Z6 nejde použít — dřív konec, teď definice z tasty
    on_roll = _fallback_discovery(
        "ES", ROLL_DAY, discovery_cache=cache, tasty_definitions=tasty, front_roll_days=8
    )
    assert on_roll is not None and on_roll.source == SOURCE_TASTY
    assert on_roll.front.local_symbol == "ESH7"
    assert (
        _fallback_discovery(
            "ES", ROLL_DAY, discovery_cache=cache, tasty_definitions=None, front_roll_days=8
        )
        is None
    )


def test_fallback_po_max_age_bez_ibkr(tmp_path: Path) -> None:
    """Server bez IBKR (#1985): cache propadne po 14 dnech i mimo roll, tasty platí dál."""
    now = BEFORE_ROLL
    cache = _cache_with_z6(tmp_path, dt.timedelta(days=16))
    definitions = _definitions()
    result = _fallback_discovery(
        "ES",
        now,
        discovery_cache=cache,
        tasty_definitions=lambda s, n, local: tasty_discovery(
            s, definitions, now=n, front_roll_days=8, front_local_symbol=local
        ),
        front_roll_days=8,
    )
    assert result is not None and result.source == SOURCE_TASTY
    assert result.front.local_symbol == "ESZ6"


class _QualifyingIB:
    def __init__(self, con_id: int | None, delay_s: float = 0.0) -> None:
        self._con_id = con_id
        self._delay_s = delay_s

    async def qualifyContractsAsync(self, *contracts: Future) -> list[Future | None]:
        await asyncio.sleep(self._delay_s)
        if self._con_id is None:
            return [None]
        for contract in contracts:
            contract.conId = self._con_id
        return list(contracts)


def _tasty_front() -> Future:
    return cast(
        Future,
        _contract_from_cache(FrontFuture("ES", 0, "CME", "50", "20270319", "ESH7", "ES")),
    )


async def test_qualify_front_doplni_conid_na_miste() -> None:
    front = _tasty_front()
    assert await _qualify_front(cast(IB, _QualifyingIB(649180684)), front, "ES")
    # Týž objekt drží UnderlyingSubscriptions — ticker už jde založit (hash podle conId)
    assert front.conId == 649180684
    assert hash(front) == 649180684


async def test_qualify_front_selhani_nechava_tasty(caplog: pytest.LogCaptureFixture) -> None:
    front = _tasty_front()
    with caplog.at_level(logging.WARNING):
        assert not await _qualify_front(cast(IB, _QualifyingIB(None)), front, "ES")
    assert front.conId == 0
    assert "IBKR nezná" in caplog.text
    with pytest.raises(ValueError):
        hash(front)  # bez kvalifikace by reqMktData spadlo — resubscribe proto čeká


async def test_qualify_front_timeout(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setattr("gexlens_engine.__main__.QUALIFY_TIMEOUT_S", 0.01)
    front = _tasty_front()
    with caplog.at_level(logging.WARNING):
        assert not await _qualify_front(cast(IB, _QualifyingIB(1, delay_s=1.0)), front, "ES")
    assert "TimeoutError" in caplog.text


class _FakeDiscovery:
    def __init__(self, infos: list[ExpiryInfo]) -> None:
        self._infos = infos

    async def discover(self, underlying: object) -> list[ExpiryInfo]:
        return self._infos


async def test_pojistka_tridy_shoda_obnovi_cache(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    cache = DiscoveryCache(tmp_path / CACHE_FILENAME)
    front = _tasty_front()
    front.conId = 649180684
    active = ExpiryInfo("EW3", "20261218", "CME", "50", (6900.0,))
    ibkr = [active, ExpiryInfo("E3A", "20261221", "CME", "50", (6900.0,))]
    with caplog.at_level(logging.INFO):
        await _verify_tasty_chain(
            cast(ChainDiscovery, _FakeDiscovery(ibkr)), front, "ES", active, cache
        )
    assert "odpovídá IBKR" in caplog.text
    stored = cache.load("ES", now=ROLL_DAY, front_roll_days=8)
    assert stored is not None and stored.front.con_id == 649180684


async def test_pojistka_tridy_neshoda_varuje(caplog: pytest.LogCaptureFixture) -> None:
    front = _tasty_front()
    front.conId = 649180684
    active = ExpiryInfo("EW3", "20261218", "CME", "50", (6900.0,))
    ibkr = [ExpiryInfo("E3F", "20261218", "CME", "50", (6900.0,))]
    with caplog.at_level(logging.WARNING):
        await _verify_tasty_chain(
            cast(ChainDiscovery, _FakeDiscovery(ibkr)), front, "ES", active, None
        )
    assert "třídu EW3 20261218 IBKR nezná (IBKR v ten den: E3F)" in caplog.text
