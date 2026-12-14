"""Tasty front future roluje vlastním pravidlem v okamžiku rollu IBKR pipeline (#1991, směr c).

Roll 10. 12. 2026: IBKR pipeline přešla na H7 v settle ve 21:01 UTC, tasty
zůstala na Z6 až do restartu enginu 12. 12. Tasty od IBKR nebere nic
o kontraktu, jen okamžik: novou pipeline (`InstrumentPipeline.generation`).
"""

import datetime as dt
import logging
from typing import Any, cast

import pytest

from gexlens_engine.__main__ import _warn_front_mismatch
from gexlens_engine.tasty.session import TastySession
from gexlens_engine.tasty.symbols import SymbolMap, front_epoch

Z6 = dt.date(2026, 12, 18)
H7 = dt.date(2027, 3, 19)


class _FuturesSession:
    """`/instruments/futures` s kontrakty Z6 a H7, jak je vrací tasty API."""

    def __init__(self) -> None:
        self.calls = 0

    async def get_json(self, path: str) -> dict[str, Any]:
        assert path == "/instruments/futures?product-code=ES"
        self.calls += 1
        return {
            "data": {
                "items": [
                    {
                        "symbol": "/ESZ6",
                        "streamer-symbol": "/ESZ26:XCME",
                        "expiration-date": Z6.isoformat(),
                    },
                    {
                        "symbol": "/ESH7",
                        "streamer-symbol": "/ESH27:XCME",
                        "expiration-date": H7.isoformat(),
                    },
                ]
            }
        }


class _Clock:
    def __init__(self, now: dt.datetime) -> None:
        self.now = now

    def __call__(self) -> dt.datetime:
        return self.now


def _utc(day: int, hour: int, minute: int = 0) -> dt.datetime:
    return dt.datetime(2026, 12, day, hour, minute, tzinfo=dt.UTC)


def _symbol_map(clock: _Clock) -> tuple[SymbolMap, _FuturesSession]:
    session = _FuturesSession()
    return SymbolMap(cast(TastySession, session), front_roll_days=8, clock=clock), session


async def test_roll_s_novou_ibkr_pipeline_ne_o_pulnoci() -> None:
    """Tasty přejde na H7 s pipeline založenou v settle 10. 12., ne o půlnoci UTC."""
    clock = _Clock(_utc(9, 21, 1))
    symbols, session = _symbol_map(clock)

    # Pipeline založená v settle 9. 12.: do expirace Z6 9 dní → Z6
    assert await symbols.front_future("ES", epoch=front_epoch(1, clock.now.date())) == (
        "/ESZ26:XCME"
    )
    assert symbols.front_expiry("ES") == Z6

    # Roll date 10. 12. přes den: táž pipeline, IBKR je dál na Z6 → tasty taky
    clock.now = _utc(10, 15, 30)
    assert await symbols.front_future("ES", epoch=front_epoch(1, clock.now.date())) == (
        "/ESZ26:XCME"
    )
    assert session.calls == 1

    # Settle 10. 12.: nová pipeline (roll IBKR na H7) → tasty vyhodnotí znovu
    clock.now = _utc(10, 21, 1)
    assert await symbols.front_future("ES", epoch=front_epoch(2, clock.now.date())) == (
        "/ESH27:XCME"
    )
    assert symbols.front_expiry("ES") == H7
    assert session.calls == 2


async def test_bez_ibkr_pipeline_obnova_pri_zmene_dne() -> None:
    """Start bez IBKR (#1153, server #1986): není s čím se sladit, obnova při změně dne UTC."""
    clock = _Clock(_utc(9, 23, 59))
    symbols, session = _symbol_map(clock)

    assert await symbols.front_future("ES", epoch=front_epoch(None, clock.now.date())) == (
        "/ESZ26:XCME"
    )
    assert await symbols.front_future("ES", epoch=front_epoch(None, clock.now.date())) == (
        "/ESZ26:XCME"
    )
    assert session.calls == 1

    clock.now = _utc(10, 0, 0)
    assert await symbols.front_future("ES", epoch=front_epoch(None, clock.now.date())) == (
        "/ESH27:XCME"
    )
    assert session.calls == 2


async def test_pipeline_vznikne_az_po_startu_bez_ibkr() -> None:
    """Přechod z cesty bez pipeline na pipeline vyhodnotí pravidlo znovu, stejným dnem."""
    clock = _Clock(_utc(10, 20, 0))
    symbols, session = _symbol_map(clock)

    assert await symbols.front_future("ES", epoch=front_epoch(None, clock.now.date())) == (
        "/ESH27:XCME"
    )
    clock.now = _utc(10, 20, 5)
    assert await symbols.front_future("ES", epoch=front_epoch(7, clock.now.date())) == (
        "/ESH27:XCME"
    )
    assert session.calls == 2


async def test_bez_epochy_plati_do_konce_procesu() -> None:
    """Volající bez epochy (plán a ad-hoc pohledy) mají chování jako do #1991."""
    clock = _Clock(_utc(9, 12, 0))
    symbols, session = _symbol_map(clock)

    assert await symbols.front_future("ES") == "/ESZ26:XCME"
    clock.now = _utc(11, 12, 0)
    assert await symbols.front_future("ES") == "/ESZ26:XCME"
    assert session.calls == 1


def test_epocha_pipeline_nezavisi_na_dni() -> None:
    assert front_epoch(3, dt.date(2026, 12, 10)) == front_epoch(3, dt.date(2026, 12, 11))
    assert front_epoch(3, dt.date(2026, 12, 10)) != front_epoch(4, dt.date(2026, 12, 10))
    assert front_epoch(None, dt.date(2026, 12, 10)) != front_epoch(None, dt.date(2026, 12, 11))


def test_pojistka_neshody_expirace_varuje_jednou(caplog: pytest.LogCaptureFixture) -> None:
    reported: set[tuple[str, dt.date, dt.date]] = set()
    with caplog.at_level(logging.WARNING):
        assert _warn_front_mismatch("ES", H7, Z6, reported) is True
        assert _warn_front_mismatch("ES", H7, Z6, reported) is True
    assert [r.getMessage() for r in caplog.records if "#1991" in r.getMessage()] == [
        "Front future ES: IBKR expirace 2027-03-19, tasty 2026-12-18 — CVD podkladu, bary "
        "a fallback spotu z tasty měří jiný kontrakt než IBKR (#1991)"
    ]
    assert _warn_front_mismatch("ES", H7, H7, reported) is False
    assert _warn_front_mismatch("SPY", None, None, reported) is False
