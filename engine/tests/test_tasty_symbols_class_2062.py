"""Mapa streamer symbolů podle trading class (#2062).

18. 12. 2026 měl ES na jedno datum dvě třídy: kvartální `ES` (podklad /ESZ6,
vypořádání v SOQ, obchod končí 9:30 ET) a týdenní `EW3` (podklad /ESH7, 16:00 ET).
Mapa bez třídy brala tu, kterou API vrátilo později, a tisky CumΔ šly 18. 12.
z kvartální třídy místo z `EW3`, kterou sbírá IBKR. Tvar odpovědi podle sondy
14. 12. 2026 (`test_degraded_tasty_1986.py`).
"""

from __future__ import annotations

import asyncio
import datetime as dt
from typing import Any, cast

import pytest

from gexlens_engine.ibkr.discovery import OptionContractSpec
from gexlens_engine.tasty.session import TastySession
from gexlens_engine.tasty.symbols import SymbolMap

DAY = dt.date(2026, 12, 18)


def _expiration(root: str, underlying: str, date: str, strike: float) -> dict[str, object]:
    return {
        "underlying-symbol": underlying,
        "root-symbol": "/ES",
        "option-root-symbol": root,
        "expiration-date": date,
        "strikes": [
            {
                "strike-price": f"{strike:.1f}",
                "call-streamer-symbol": f"./{root}Z26C{strike:.0f}:XCME",
                "put-streamer-symbol": f"./{root}Z26P{strike:.0f}:XCME",
            }
        ],
    }


QUARTERLY = _expiration("ES", "/ESZ6", "2026-12-18", 7000.0)
WEEKLY = _expiration("EW3", "/ESH7", "2026-12-18", 7000.0)
MONDAY = _expiration("E3A", "/ESH7", "2026-12-21", 7000.0)


class _Session:
    def __init__(self, expirations: list[dict[str, object]]) -> None:
        self._expirations = expirations

    async def get_json(self, path: str) -> dict[str, Any]:
        assert path.startswith("/futures-option-chains/ES/nested"), path
        return {
            "data": {
                "option-chains": [
                    {
                        "underlying-symbol": "/ES",
                        "root-symbol": "/ES",
                        "expirations": self._expirations,
                    }
                ]
            }
        }


def _spec(trading_class: str, *, expiry: str = "20261218", right: str = "C") -> OptionContractSpec:
    return OptionContractSpec(
        symbol="ES",
        sec_type="FOP",
        expiry=expiry,
        strike=7000.0,
        right=right,
        exchange="CME",
        trading_class=trading_class,
        multiplier="50",
    )


def _chain(expirations: list[dict[str, object]]) -> Any:
    symbol_map = SymbolMap(cast(TastySession, _Session(expirations)))
    return asyncio.run(symbol_map.chain("ES", DAY))


@pytest.mark.parametrize(
    "order",
    [
        [QUARTERLY, WEEKLY, MONDAY],
        [WEEKLY, QUARTERLY, MONDAY],
        [MONDAY, WEEKLY, QUARTERLY],
    ],
    ids=["kvartalni-prvni", "tydenni-prvni", "pondeli-prvni"],
)
def test_trida_urci_streamer_bez_ohledu_na_poradi_api(order: list[dict[str, object]]) -> None:
    chain = _chain(order)
    assert chain.streamer_symbol(_spec("EW3")) == "./EW3Z26C7000:XCME"
    assert chain.streamer_symbol(_spec("ES", right="P")) == "./ESZ26P7000:XCME"
    assert chain.streamer_symbol(_spec("E3A", expiry="20261221")) == "./E3AZ26C7000:XCME"
    # Pohledy nad celým řetězem: při shodě data týdenní třída, ne kvartální se SOQ
    assert chain.by_contract[("20261218", 7000.0, "C")] == "./EW3Z26C7000:XCME"


def test_trida_kterou_tasty_nema_je_mezera_ne_jiny_kontrakt() -> None:
    chain = _chain([QUARTERLY])
    assert chain.streamer_symbol(_spec("EW3")) is None
    # Spec bez třídy (starší cesty) dál podle data, strike a strany
    assert chain.streamer_symbol(_spec("")) == "./ESZ26C7000:XCME"
