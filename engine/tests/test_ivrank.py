"""Testy IV Ranku (#871): okno rank/percentil, tři řady, izolace zdrojů."""

import datetime as dt
import logging
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from sqlalchemy import create_engine, insert
from sqlalchemy.engine import Engine

from gexlens_engine.compute.settle import ET_TZ, previous_trading_session, session_time_utc
from gexlens_engine.ivrank import (
    RETRY_AFTER,
    IvRankCollector,
    rank_of,
    transient_error,
    window_context,
)
from gexlens_engine.storage.ivrank_store import (
    SOURCE_IBKR,
    SOURCE_OWN_ATM,
    SOURCE_TASTY,
    IvRankRepository,
    iv_rank_metadata,
)
from gexlens_engine.storage.oi_archive import metadata as oi_metadata
from gexlens_engine.storage.oi_archive import oi_eod_table

SESSION = dt.date(2026, 8, 26)


def num(value: object) -> float:
    assert isinstance(value, (int, float, str))
    return float(value)


def make_db(tmp_path: Path) -> Engine:
    engine = create_engine(f"sqlite+pysqlite:///{tmp_path / 'iv.sqlite'}")
    oi_metadata.create_all(engine)
    iv_rank_metadata.create_all(engine)
    return engine


def series(values: list[float], end: dt.date = SESSION) -> list[tuple[dt.date, float]]:
    start = end - dt.timedelta(days=len(values))
    return [(start + dt.timedelta(days=index), value) for index, value in enumerate(values)]


def test_rank_a_percentil_okna() -> None:
    assert rank_of(15.0, [10.0, 20.0]) == pytest.approx(0.5)
    assert rank_of(25.0, [10.0, 20.0]) == 1.0  # clamp
    assert rank_of(10.0, [10.0, 10.0]) is None  # degenerované okno

    history = series([float(value) for value in range(100)])  # dny SESSION−100 … SESSION−1
    rank, pct, sample = window_context(history, SESSION, 50.0)
    assert sample == 100  # všechny dny jsou před hodnoceným dnem
    assert rank == pytest.approx(50.0 / 99.0)
    assert pct is not None and 0.4 < pct < 0.6


def test_pod_min_sample_zadny_rank() -> None:
    """ADR-0028: percentil z hrstky dnů je náhoda vydávaná za měření."""
    rank, pct, sample = window_context(series([1.0] * 10), SESSION, 1.0)
    assert rank is None and pct is None and sample == 10


class _FakeIb:
    """reqContractDetails + reqHistoricalData s předpřipravenými bary."""

    def __init__(self, bars: list[SimpleNamespace]) -> None:
        self._bars = bars
        self.requests: list[str] = []
        self.looked_up: list[tuple[str, str, str]] = []
        self.historical: list[Any] = []

    async def reqContractDetailsAsync(self, contract: Any) -> list[SimpleNamespace]:
        self.looked_up.append((contract.secType, contract.symbol, contract.exchange))
        return [SimpleNamespace(contract=SimpleNamespace(conId=416904, symbol=contract.symbol))]

    async def reqHistoricalDataAsync(self, contract: Any, **kwargs: Any) -> list[SimpleNamespace]:
        self.requests.append(str(kwargs.get("durationStr")))
        self.historical.append((contract, kwargs.get("whatToShow")))
        return self._bars


class _FakeTasty:
    def __init__(self, items: list[dict[str, object]]) -> None:
        self._items = items
        self.paths: list[str] = []

    async def get_json(self, path: str) -> dict[str, Any]:
        self.paths.append(path)
        return {"data": {"items": self._items}}


def ib_bars(count: int) -> list[SimpleNamespace]:
    """`count` obchodních dnů končících dnem před SESSION, IV roste."""
    days: list[dt.date] = []
    day = SESSION
    while len(days) < count:
        day = previous_trading_session(day)
        days.append(day)
    return [
        SimpleNamespace(date=day, close=0.10 + 0.001 * index)
        for index, day in enumerate(reversed(days))
    ]


async def run_collector(collector: IvRankCollector) -> None:
    after_settle = session_time_utc(SESSION, 16, 20, ET_TZ)
    await collector.on_minute(after_settle)


async def test_ibkr_backfill_pocita_rank_jen_z_minulosti(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    ib = _FakeIb(ib_bars(100))
    collector = IvRankCollector(symbol="ES", repository=repository, db=db, ib=ib, tasty=None)
    await run_collector(collector)
    assert ib.requests == ["1 Y"]  # první běh = backfill
    rows = repository.series("ES", SOURCE_IBKR)
    assert len(rows) == 100
    latest = repository.latest("ES")
    ibkr = next(row for row in latest if row["source"] == SOURCE_IBKR)
    # Poslední den má okno 99 dnů minulosti a rostoucí řadu → rank u 1
    assert ibkr["sample"] == 99
    assert num(ibkr["iv_rank"]) > 0.95
    # Druhý běh (nová instance ~ restart) už jen dotahuje
    collector2 = IvRankCollector(symbol="ES", repository=repository, db=db, ib=ib, tasty=None)
    collector2._ibkr_backfilled = True
    await collector2._collect_ibkr(dt.datetime.now(dt.UTC), SESSION)
    assert ib.requests[-1] == "10 D"


async def test_tasty_cisla_se_prebiraji(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    tasty = _FakeTasty(
        [
            {
                "symbol": "/ES",
                "implied-volatility-index": "0.1557",
                "implied-volatility-index-rank": "0.3119",
                "implied-volatility-percentile": "0.1883",
            },
            {"symbol": "ES", "implied-volatility-index": "0.2495"},  # equity ES — ignorovat
        ]
    )
    collector = IvRankCollector(symbol="ES", repository=repository, db=db, ib=None, tasty=tasty)
    await run_collector(collector)
    latest = repository.latest("ES")
    row = next(item for item in latest if item["source"] == SOURCE_TASTY)
    assert num(row["iv"]) == pytest.approx(0.1557)
    assert num(row["iv_rank"]) == pytest.approx(0.3119)
    assert num(row["iv_percentile"]) == pytest.approx(0.1883)
    assert tasty.paths == ["/market-metrics?symbols=%2FES"]


async def test_own_atm_tenor_a_atm_vyber(tmp_path: Path) -> None:
    """Expirace nejblíž ~7 dnům, strike nejblíž und_price s oběma stranami."""
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    rows = []
    for expiry, iv_call, iv_put in (
        ("20260827", 0.30, 0.32),  # 1 den — moc krátký tenor
        ("20260902", 0.20, 0.22),  # 7 dní — vítěz
        ("20260918", 0.18, 0.19),  # 23 dní
    ):
        for right, iv in (("C", iv_call), ("P", iv_put)):
            rows.append(
                {
                    "symbol": "ES",
                    "expiry": expiry,
                    "trading_class": "",
                    "strike": 7600.0,
                    "right": right,
                    "date": SESSION,
                    "oi": 10.0,
                    "iv": iv,
                    "und_price": 7598.0,
                }
            )
    # ATM kandidát bez druhé strany nesmí vyhrát ani při bližším striku
    rows.append(
        {
            "symbol": "ES",
            "expiry": "20260902",
            "trading_class": "",
            "strike": 7597.5,
            "right": "C",
            "date": SESSION,
            "oi": 10.0,
            "iv": 0.99,
            "und_price": 7598.0,
        }
    )
    with db.begin() as conn:
        conn.execute(insert(oi_eod_table), rows)
    collector = IvRankCollector(symbol="ES", repository=repository, db=db, ib=None, tasty=None)
    await run_collector(collector)
    latest = repository.latest("ES")
    own = next(item for item in latest if item["source"] == SOURCE_OWN_ATM)
    assert num(own["iv"]) == pytest.approx(0.21)  # (0.20 + 0.22) / 2
    assert own["iv_rank"] is None  # 0 dnů historie < MIN_SAMPLE — žádný default


async def test_pad_jedne_rady_neshodi_ostatni(tmp_path: Path) -> None:
    db = make_db(tmp_path)
    repository = IvRankRepository(db)

    class _BrokenTasty:
        async def get_json(self, path: str) -> dict[str, Any]:
            raise RuntimeError("tasty down")

    ib = _FakeIb(ib_bars(70))
    collector = IvRankCollector(
        symbol="ES", repository=repository, db=db, ib=ib, tasty=_BrokenTasty()
    )
    await run_collector(collector)
    sources = {row["source"] for row in repository.latest("ES")}
    assert SOURCE_IBKR in sources and SOURCE_TASTY not in sources


def _http_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("GET", "https://api.tastytrade.com/market-metrics?symbols=%2FES")
    return httpx.HTTPStatusError(
        "err", request=request, response=httpx.Response(status, request=request)
    )


class _FlakyTasty(_FakeTasty):
    """Prvních `failures` volání skončí chybou `error`, pak vrací položky."""

    def __init__(self, items: list[dict[str, object]], error: Exception, failures: int) -> None:
        super().__init__(items)
        self._error = error
        self._failures = failures

    async def get_json(self, path: str) -> dict[str, Any]:
        self.paths.append(path)
        if len(self.paths) <= self._failures:
            raise self._error
        return {"data": {"items": self._items}}


TASTY_ES: list[dict[str, object]] = [
    {
        "symbol": "/ES",
        "implied-volatility-index": "0.15",
        "implied-volatility-index-rank": "0.2",
        "implied-volatility-percentile": "0.3",
    }
]


async def test_tasty_5xx_varovani_bez_tracebacku_a_dalsi_pokus(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#2128: HTTP 500 tasty = přechodná chyba; po RETRY_AFTER se řada doplní,
    ibkr se znovu nečte a v logu není traceback (kontrola nasazení ho bere za pád)."""
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    ib = _FakeIb(ib_bars(70))
    tasty = _FlakyTasty(TASTY_ES, _http_error(500), failures=1)
    collector = IvRankCollector(symbol="ES", repository=repository, db=db, ib=ib, tasty=tasty)
    first = session_time_utc(SESSION, 16, 20, ET_TZ)
    with caplog.at_level(logging.WARNING, logger="gexlens_engine.ivrank"):
        await collector.on_minute(first)
    assert all(record.exc_info is None for record in caplog.records)
    assert any("HTTP 500 /market-metrics" in record.getMessage() for record in caplog.records)
    assert SOURCE_TASTY not in {row["source"] for row in repository.latest("ES")}
    # Před uplynutím odkladu se nic nevolá
    await collector.on_minute(first + RETRY_AFTER - dt.timedelta(minutes=1))
    assert len(tasty.paths) == 1
    await collector.on_minute(first + RETRY_AFTER)
    assert len(tasty.paths) == 2
    assert SOURCE_TASTY in {row["source"] for row in repository.latest("ES")}
    assert len(ib.requests) == 1  # úspěšná řada ibkr se neopakuje
    # Hotová seance už nic nevolá
    await collector.on_minute(first + 2 * RETRY_AFTER)
    assert len(tasty.paths) == 2


async def test_ibkr_nepripojene_je_prechodne(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """#2128: ib_async bez spojení hází ConnectionError — varování, další pokus."""
    db = make_db(tmp_path)
    repository = IvRankRepository(db)

    class _DisconnectedIb(_FakeIb):
        connected = False

        async def reqContractDetailsAsync(self, contract: Any) -> list[SimpleNamespace]:
            if not self.connected:
                raise ConnectionError("Not connected")
            return await super().reqContractDetailsAsync(contract)

    ib = _DisconnectedIb(ib_bars(70))
    collector = IvRankCollector(symbol="ES", repository=repository, db=db, ib=ib)
    first = session_time_utc(SESSION, 16, 20, ET_TZ)
    with caplog.at_level(logging.WARNING, logger="gexlens_engine.ivrank"):
        await collector.on_minute(first)
    assert all(record.exc_info is None for record in caplog.records)
    assert any("ConnectionError: Not connected" in r.getMessage() for r in caplog.records)
    ib.connected = True
    await collector.on_minute(first + RETRY_AFTER)
    assert SOURCE_IBKR in {row["source"] for row in repository.latest("ES")}


async def test_jina_chyba_s_tracebackem_bez_dalsiho_pokusu(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Chyba kódu nebo dat (HTTP 4xx, RuntimeError) se loguje s tracebackem
    a v téže seanci se neopakuje."""
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    tasty = _FlakyTasty(TASTY_ES, _http_error(400), failures=1)
    collector = IvRankCollector(
        symbol="ES", repository=repository, db=db, ib=_FakeIb(ib_bars(70)), tasty=tasty
    )
    first = session_time_utc(SESSION, 16, 20, ET_TZ)
    with caplog.at_level(logging.ERROR, logger="gexlens_engine.ivrank"):
        await collector.on_minute(first)
    assert any(record.exc_info is not None for record in caplog.records)
    await collector.on_minute(first + RETRY_AFTER)
    assert len(tasty.paths) == 1


def test_transient_error_rozlisi_zdroj() -> None:
    assert transient_error(_http_error(503))
    assert not transient_error(_http_error(404))
    assert transient_error(ConnectionError("Not connected"))
    assert transient_error(TimeoutError())
    assert transient_error(httpx.ConnectError("dns"))
    assert not transient_error(RuntimeError("bug"))


@pytest.mark.parametrize(
    ("day", "written"),
    [
        (dt.date(2026, 11, 26), False),  # Thanksgiving — zkrácený Globex, seance ne
        (dt.date(2026, 11, 27), True),  # pátek po svátku (zkrácená seance)
        (dt.date(2026, 11, 28), False),  # sobota
        (dt.date(2026, 11, 29), False),  # neděle před otevřením Globexu
        (dt.date(2026, 11, 30), True),  # pondělí
    ],
)
async def test_neobchodni_den_nic_nezapise(tmp_path: Path, day: dt.date, written: bool) -> None:
    """#1906: v svátek a o víkendu se tasty nevolá a řádek nevznikne."""
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    tasty = _FakeTasty([{"symbol": "/ES", "implied-volatility-index": "0.1557"}])
    collector = IvRankCollector(symbol="ES", repository=repository, db=db, ib=None, tasty=tasty)
    await collector.on_minute(session_time_utc(day, 16, 20, ET_TZ))
    assert [row[0] for row in repository.series("ES", SOURCE_TASTY)] == ([day] if written else [])
    assert bool(tasty.paths) is written


async def test_ibkr_bar_svatku_se_nezapise(tmp_path: Path) -> None:
    """#1906: IBKR vrátila bar za Velký pátek 2026-04-03 — do řady nepatří."""
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    good_friday = SimpleNamespace(date=dt.date(2026, 4, 3), close=0.2)
    ib = _FakeIb([*ib_bars(5), good_friday])
    collector = IvRankCollector(symbol="ES", repository=repository, db=db, ib=ib, tasty=None)
    await run_collector(collector)
    days = [row[0] for row in repository.series("ES", SOURCE_IBKR)]
    assert len(days) == 5
    assert dt.date(2026, 4, 3) not in days


@pytest.mark.parametrize(
    ("symbol", "index"),
    [
        ("ES", ("IND", "SPX", "CBOE")),
        ("NQ", ("IND", "NDX", "NASDAQ")),
        ("ESH7", ("IND", "SPX", "CBOE")),
    ],
)
async def test_ibkr_rada_z_indexu(tmp_path: Path, symbol: str, index: tuple[str, str, str]) -> None:
    """#1905: IV z IBKR se žádá u indexu (SPX/NDX), ne u front future — pro futures
    IBKR historickou IV nepodporuje a řada byla kvantovaná po √252/400."""
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    ib = _FakeIb(ib_bars(5))
    collector = IvRankCollector(symbol=symbol, repository=repository, db=db, ib=ib, tasty=None)
    await run_collector(collector)
    assert ib.looked_up == [index]
    contract, what = ib.historical[0]
    assert contract.symbol == index[1]
    assert what == "OPTION_IMPLIED_VOLATILITY"
    assert len(repository.series(symbol, SOURCE_IBKR)) == 5
    assert SOURCE_IBKR == "ibkr_index"  # stará řada `ibkr` z futures se nečte


async def test_produkt_bez_indexu_ibkr_nevola(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """Produkt bez indexového podkladu: IBKR se neptá, varování místo tracebacku."""
    db = make_db(tmp_path)
    repository = IvRankRepository(db)
    ib = _FakeIb(ib_bars(5))
    collector = IvRankCollector(symbol="CL", repository=repository, db=db, ib=ib, tasty=None)
    with caplog.at_level(logging.WARNING):
        await run_collector(collector)
    assert ib.looked_up == [] and ib.requests == []
    assert "indexový podklad IV nenalezen" in caplog.text
    assert "Traceback" not in caplog.text
