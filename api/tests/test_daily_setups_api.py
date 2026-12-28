"""Čtecí endpoint bloku „Denní setupy“ (#2057, ADR-0064 bod 1): `GET /daily-setups`.

Záznam je syntetický a zapisuje ho přímo úložiště enginu nad sqlite, stejnými zápisy jako
úloha (`close_day`, `save_status`, `halt_roll`): z dat po 25. 11. 2026 se před prvním výpočtem
(fáze 5, #2060) nic nepočítá.
"""

import datetime as dt
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, inspect, update
from sqlalchemy.engine import Engine

from gexlens_api.main import create_app
from gexlens_engine.compute import daily_setup_positioning as dp
from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.settle import next_trading_session
from gexlens_engine.compute.setups import SetupParams
from gexlens_engine.config import Settings
from gexlens_engine.storage.daily_setups_store import (
    DailySetupRepository,
    TradeRow,
    daily_setup_trades,
)
from gexlens_engine.storage.setup_params_store import SetupParamsRepository

UTC = dt.UTC
STARTED = dt.datetime(2026, 12, 28, 8, 0, tzinfo=UTC)
D1 = dt.date(2026, 11, 27)
D2 = dt.date(2026, 11, 30)
D3 = dt.date(2026, 12, 1)
D4 = dt.date(2026, 12, 2)
D5 = dt.date(2026, 12, 3)
COST = 3.72  # náklad 1 MES
#: Signál po 27. 11.: stop 82, vstup na první minutě baru 30. 11. za 93
FIRST = ds.Signal(D1, 0.1, 4.0, 82.0)
ENTRY_TS = ds.first_scheduled_minute(D2)
OPEN_TRADE = ds.Trade(signal=FIRST, entry_ts=ENTRY_TS, entry=93.0, cost=COST)
#: Druhý signál po 2. 12. nevstoupí: vstupní minuta otevřela pod stopem
SECOND = ds.Signal(D4, 0.05, 4.0, 80.0)


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return Settings(
        data_dir=tmp_path,
        database_url=f"sqlite+pysqlite:///{tmp_path / 'meta.sqlite'}",
    )


@pytest.fixture
def db(settings: Settings) -> Engine:
    return create_engine(settings.database_url)


@pytest.fixture
def repository(db: Engine) -> DailySetupRepository:
    repo = DailySetupRepository(db)
    repo.ensure_schema()
    return repo


@pytest.fixture
def client(settings: Settings) -> TestClient:
    return TestClient(create_app(settings))


def bar(day: dt.date, o: float, h: float, lo: float, c: float, **changes: Any) -> ds.DailyBar:
    whole = ds.DailyBar(
        day=day,
        open=o,
        high=h,
        low=lo,
        close=c,
        gap_sum=0.0,
        minutes=1380,
        excluded=0,
        first_ts=ds.bar_start(day),
        close_ts=ds.bar_end(day) - dt.timedelta(minutes=1),
        incomplete=False,
    )
    return replace(whole, **changes)


#: Kontext positioningu signálu bez dat: řetěz se nesleduje
NO_DATA = dp.Positioning(0.0, {rule: dp.Condition("no_data", "no_chain") for rule in dp.RULES})


class Record:
    """Zapisuje dny po řadě stejně jako úloha: stav po dni je vstupem dalšího dne."""

    def __init__(self, repository: DailySetupRepository, symbol: str = "ES") -> None:
        self.repository = repository
        self.symbol = symbol
        self.state = ds.State()

    def close(
        self,
        day: dt.date,
        daily_bar: ds.DailyBar | None,
        state: ds.State,
        outcomes: Sequence[ds.Trade | ds.UnfilledSignal] = (),
    ) -> None:
        after = replace(state, closed=day, evaluated_to=ds.bar_end(day) - dt.timedelta(minutes=1))
        result = ds.DayResult(after, daily_bar, list(outcomes))
        self.repository.close_day(
            self.symbol,
            day,
            before=self.state,
            result=result,
            computed_at=STARTED,
            started_at=STARTED,
            # Signál dne se zapisuje s kontextem positioningu (#2126); blok ho zatím nečte
            positioning=NO_DATA if dp.signal_of_day(result, day) is not None else None,
        )
        self.state = after


def record_open_trade(repository: DailySetupRepository) -> Record:
    """27. 11. signál, 30. 11. vstup za 93; obchod je otevřený."""
    record = Record(repository)
    record.close(D1, bar(D1, 100.0, 110.0, 90.0, 92.0), ds.State(signal=FIRST, fill_from=ENTRY_TS))
    record.close(D2, bar(D2, 93.0, 96.0, 91.0, 95.0), ds.State(trade=OPEN_TRADE))
    return record


def record_five_days(repository: DailySetupRepository) -> Record:
    """K tomu: 1. 12. výstup pravidlem rozhodnut, 2. 12. výstup za 98 a nový signál,
    3. 12. signál nevstoupil a bar je neúplný."""
    record = record_open_trade(repository)
    exit_ts = ds.bar_start(D4)
    record.close(
        D3,
        bar(D3, 95.0, 100.0, 94.0, 99.0),
        ds.State(trade=OPEN_TRADE, exit_reason="rule", fill_from=exit_ts),
    )
    closed = replace(OPEN_TRADE, exit_ts=exit_ts, exit=98.0, reason="rule")
    entry_ts = ds.first_scheduled_minute(D5)
    record.close(
        D4,
        bar(D4, 98.0, 99.0, 89.0, 90.0),
        ds.State(signal=SECOND, fill_from=entry_ts),
        [closed],
    )
    record.close(
        D5,
        bar(D5, 79.0, 85.0, 78.0, 84.0, incomplete=True, excluded=3),
        ds.State(),
        [ds.UnfilledSignal(SECOND, entry_ts, "stop", open=79.0)],
    )
    return record


def block(client: TestClient, symbol: str = "ES") -> dict[str, Any]:
    response = client.get("/daily-setups")
    assert response.status_code == 200, response.text
    found = [item for item in response.json()["symbols"] if item["symbol"] == symbol]
    assert len(found) == 1
    return found[0]  # type: ignore[no-any-return]


def test_bez_tabulek_vraci_prazdny_zaznam_s_priznakem(client: TestClient) -> None:
    payload = client.get("/daily-setups").json()
    assert payload["recorded"] is False
    assert payload["measurement_start"] == "2026-11-27"
    assert [item["symbol"] for item in payload["symbols"]] == ["ES", "NQ"]
    for item in payload["symbols"]:
        assert item["status"] is None and item["closed_day"] is None
        assert item["series"] == [] and item["trades"] == [] and item["rolls"] == []
    assert [(item["micro"], item["point_usd"]) for item in payload["symbols"]] == [
        ("MES", 5.0),
        ("MNQ", 2.0),
    ]


def test_endpoint_tabulky_nezaklada(client: TestClient, db: Engine) -> None:
    assert client.get("/daily-setups").status_code == 200
    assert not [name for name in inspect(db).get_table_names() if name.startswith("daily_setup")]


@pytest.mark.usefixtures("repository")
def test_prazdny_zaznam_ma_kartu_v1_bez_obchodu(client: TestClient) -> None:
    payload = client.get("/daily-setups").json()
    assert payload["recorded"] is True
    es = block(client)
    assert es["status"] is None and es["closed_day"] is None and es["days"] == 0
    assert es["trades"] == []
    (series,) = es["series"]
    assert (series["variant"], series["definition"]) == ("v1", 1)
    assert series["card"] == {
        "trades": 0,
        "unfilled": 0,
        "win_rate": None,
        "sum_r": 0.0,
        "mean_r": None,
        "sum_usd": 0.0,
        "days": 0,
        "max_drawdown": 0.0,
        "worst_day": None,
        "sharpe": None,
    }
    assert series["value_usd"] is None and series["hold_usd"] is None
    assert series["measured_sharpe"] == 0.92
    assert [point["state"] for point in series["checkpoints"]] == [None] * 5
    assert [point["day"] for point in series["checkpoints"]][:3] == [
        "2027-02-24",
        "2027-05-28",
        "2027-11-29",
    ]


def test_otevreny_obchod_je_v_knihovne_a_oceneny_zaverem(
    client: TestClient, repository: DailySetupRepository
) -> None:
    record_open_trade(repository)
    es = block(client)
    assert es["closed_day"] == "2026-11-30" and es["days"] == 2
    assert es["status"]["status"] == "running"
    assert es["status"]["evaluated_to"] == "2026-11-30T21:59:00+00:00"
    (row,) = es["trades"]
    assert row["status"] == "open" and row["provisional"] is False
    assert (row["signal_day"], row["entry"], row["stop"]) == ("2026-11-27", 93.0, 82.0)
    assert row["entry_ts"] == "2026-11-29T23:00:00+00:00"
    assert row["usd"] is None and row["r"] is None and row["exit"] is None
    (series,) = es["series"]
    card = series["card"]
    # otevřený obchod není v počtu ani v součtech, denní řada ho oceňuje závěrem 95
    assert (card["trades"], card["sum_usd"], card["sum_r"]) == (0, 0.0, 0.0)
    assert (series["open_trades"], series["pending_signals"]) == (1, 0)
    assert series["value_usd"] == pytest.approx((95.0 - 93.0) * 5.0 - COST)
    # měřítko držení: open baru 27. 11. je 100, závěr 30. 11. je 95
    assert series["hold_usd"] == pytest.approx(-25.0)
    # druhý instrument záznam nemá
    assert block(client, "NQ")["trades"] == []


def test_uzavreny_obchod_neprovedeny_signal_a_karta(
    client: TestClient, repository: DailySetupRepository
) -> None:
    record_five_days(repository)
    es = block(client)
    assert es["closed_day"] == "2026-12-03" and es["days"] == 5
    assert es["incomplete_days"] == [{"day": "2026-12-03", "minutes": 1380, "excluded": 3}]
    assert es["missing_days"] == [] and es["error"] is None
    unfilled, closed = es["trades"]  # nejnovější signál nahoře
    assert (unfilled["status"], unfilled["reason"]) == ("unfilled", "stop")
    assert unfilled["entry"] == 79.0 and unfilled["usd"] is None and unfilled["r"] is None
    assert (closed["status"], closed["reason"], closed["exit"]) == ("closed", "rule", 98.0)
    usd = (98.0 - 93.0) * 5.0 - COST  # 21,28 $ za 1 MES po nákladech
    assert closed["usd"] == pytest.approx(usd)
    assert closed["r"] == pytest.approx(usd / ((93.0 - 82.0) * 5.0))
    (series,) = es["series"]
    card = series["card"]
    assert (card["trades"], card["unfilled"], card["win_rate"]) == (1, 1, 1.0)
    assert card["sum_usd"] == pytest.approx(usd)
    assert card["sum_r"] == pytest.approx(usd / 55.0)
    assert card["mean_r"] == pytest.approx(usd / 55.0)
    # denní řada: 0 · 6,28 · 26,28 · 21,28 · 21,28
    assert card["days"] == 5
    assert card["max_drawdown"] == pytest.approx(-5.0)
    assert card["worst_day"] == pytest.approx(-5.0)
    assert card["sharpe"]["sharpe"] > 0 and card["sharpe"]["error"] > 0
    assert series["value_usd"] == pytest.approx(usd)
    assert series["hold_usd"] == pytest.approx((84.0 - 100.0) * 5.0)
    assert (series["open_trades"], series["pending_signals"]) == (0, 0)
    assert [point["state"] for point in series["checkpoints"]] == [None] * 5


def test_den_bez_baru_je_vyhrada_a_radu_neprerusi(
    client: TestClient, repository: DailySetupRepository
) -> None:
    record = record_open_trade(repository)
    record.close(D3, None, ds.State(trade=OPEN_TRADE))
    es = block(client)
    assert es["closed_day"] == "2026-12-01" and es["days"] == 3
    assert es["missing_days"] == ["2026-12-01"]
    # den bez baru oceňuje otevřený obchod posledním známým závěrem
    assert es["series"][0]["value_usd"] == pytest.approx((95.0 - 93.0) * 5.0 - COST)


def test_nahled_neuzavreneho_dne_nahradi_radek_a_do_karty_nejde(
    client: TestClient, repository: DailySetupRepository
) -> None:
    record_open_trade(repository)
    stopped_at = dt.datetime(2026, 12, 1, 15, 7, tzinfo=UTC)
    preview = TradeRow(
        symbol="ES",
        signal_day=D1,
        decided_at=None,
        ibs=0.1,
        atr=4.0,
        stop=82.0,
        status="closed",
        entry_ts=ENTRY_TS,
        entry=93.0,
        cost=COST,
        exit_ts=stopped_at,
        exit=82.0,
        reason="stop",
    )
    repository.save_status(
        "ES",
        status="running",
        reason=None,
        detail=None,
        shown=(stopped_at, preview),
        updated_at=stopped_at + dt.timedelta(minutes=1),
        started_at=STARTED,
    )
    es = block(client)
    assert es["status"]["evaluated_to"] == "2026-12-01T15:07:00+00:00"
    (row,) = es["trades"]
    assert row["provisional"] is True
    assert (row["status"], row["reason"], row["exit"]) == ("closed", "stop", 82.0)
    assert row["usd"] == pytest.approx((82.0 - 93.0) * 5.0 - COST)
    # karta je ze záznamu uzavřených dnů: obchod v ní zůstává otevřený
    series = es["series"][0]
    assert (series["card"]["trades"], series["open_trades"]) == (0, 1)
    assert es["closed_day"] == "2026-11-30"


def test_ceka_na_overeni_rollu_s_prozatimni_hranici(
    client: TestClient, repository: DailySetupRepository
) -> None:
    record_open_trade(repository)
    detected = dt.datetime(2026, 12, 10, 21, 1, tzinfo=UTC)
    first_seen = dt.datetime(2026, 12, 1, 8, 0, tzinfo=UTC)
    repository.record_contract("ES", "202612", old_contract=None, detected_at=first_seen)
    repository.record_contract("ES", "202703", old_contract="202612", detected_at=detected)
    repository.save_status(
        "ES",
        status="waiting",
        reason="roll_verification",
        detail="spojení s IBKR není",
        shown=None,
        updated_at=detected,
        started_at=STARTED,
    )
    es = block(client)
    assert es["status"] == {
        "status": "waiting",
        "reason": "roll_verification",
        "detail": "spojení s IBKR není",
        "evaluated_to": "2026-11-30T21:59:00+00:00",
        "updated_at": "2026-12-10T21:01:00+00:00",
    }
    first, switch = es["rolls"]
    assert first["old_contract"] is None
    assert (switch["old_contract"], switch["new_contract"]) == ("202612", "202703")
    assert switch["verified_at"] is None and switch["boundary_ts"] is None
    assert switch["halt_reason"] is None and switch["excluded_minutes"] == 0
    # záznam obchodů zůstává vidět i při čekání
    assert len(es["trades"]) == 1


def test_stojici_zaznam_nese_duvod(client: TestClient, repository: DailySetupRepository) -> None:
    record_open_trade(repository)
    detected = dt.datetime(2026, 12, 10, 21, 1, tzinfo=UTC)
    reason = "mezeru rollu 202612 → 202703 nejde změřit: 3 společných minut za 96 hodin"
    repository.record_contract("ES", "202703", old_contract="202612", detected_at=detected)
    repository.halt_roll("ES", "202703", reason)
    repository.save_status(
        "ES",
        status="halted",
        reason="roll",
        detail=reason,
        shown=None,
        updated_at=detected,
        started_at=STARTED,
    )
    es = block(client)
    assert (es["status"]["status"], es["status"]["reason"]) == ("halted", "roll")
    assert es["status"]["detail"] == reason
    assert es["status"]["evaluated_to"] == "2026-11-30T21:59:00+00:00"
    assert es["rolls"][0]["halt_reason"] == reason
    assert block(client, "NQ")["status"] is None


def test_nedostupna_db_je_503(tmp_path: Path) -> None:
    broken = Settings(
        data_dir=tmp_path,
        database_url=f"sqlite+pysqlite:///{tmp_path / 'chybi' / 'adresar' / 'meta.sqlite'}",
    )
    response = TestClient(create_app(broken)).get("/daily-setups")
    assert response.status_code == 503
    assert "nedostupná" in response.json()["detail"]


def test_denni_obchody_nejdou_do_souhrnu_setupu(
    client: TestClient, repository: DailySetupRepository, db: Engine
) -> None:
    record_five_days(repository)
    params = SetupParamsRepository(db)
    params.ensure_schema()
    params.save(SetupParams(), note="seed", created_by="engine")
    summary = client.get("/setups/summary", params={"symbols": "ES"})
    assert summary.status_code == 200, summary.text
    assert summary.json()["all"]["count"] == 0 and summary.json()["total_count"] == 0


def test_cekajici_signal_je_v_knihovne_bez_vstupu(
    client: TestClient, repository: DailySetupRepository
) -> None:
    Record(repository).close(
        D1, bar(D1, 100.0, 110.0, 90.0, 92.0), ds.State(signal=FIRST, fill_from=ENTRY_TS)
    )
    es = block(client)
    (row,) = es["trades"]
    assert (row["status"], row["entry"], row["entry_ts"], row["usd"]) == (
        "pending",
        None,
        None,
        None,
    )
    series = es["series"][0]
    assert (series["pending_signals"], series["open_trades"], series["value_usd"]) == (1, 0, 0.0)


def test_nq_pocita_bodem_mikra_a_roll_uvnitr_obchodu_plati_naklad_znovu(
    client: TestClient, repository: DailySetupRepository
) -> None:
    record = Record(repository, "NQ")
    cost = 2.22  # náklad 1 MNQ
    trade = replace(OPEN_TRADE, cost=cost)
    record.close(D1, bar(D1, 100.0, 110.0, 90.0, 92.0), ds.State(signal=FIRST, fill_from=ENTRY_TS))
    record.close(D2, bar(D2, 93.0, 96.0, 91.0, 95.0), ds.State(trade=trade))
    boundary = ds.RollBoundary(dt.datetime(2026, 12, 1, 14, 0, tzinfo=UTC), 276.75)
    rolled = replace(trade, rolls=(boundary,), exit_ts=ds.bar_start(D4), exit=98.0, reason="time")
    record.close(D3, bar(D3, 95.0, 100.0, 94.0, 99.0, gap_sum=276.75), ds.State(), [rolled])
    nq = block(client, "NQ")
    (row,) = nq["trades"]
    usd = (98.0 - 93.0) * 2.0 - 2 * cost  # bod MNQ 2 $, náklad vstupu a rollu
    assert row["rolls"] == [{"ts": "2026-12-01T14:00:00+00:00", "gap": 276.75}]
    assert row["usd"] == pytest.approx(usd)
    assert row["r"] == pytest.approx(usd / ((93.0 - 82.0) * 2.0))
    series = nq["series"][0]
    assert series["card"]["sum_usd"] == pytest.approx(usd)
    assert series["measured_sharpe"] == 0.82
    assert block(client)["trades"] == []


def test_kontrolni_bod_se_vyhodnoti_po_uzavreni_sveho_dne(
    client: TestClient, repository: DailySetupRepository
) -> None:
    record = Record(repository)
    first = ds.CHECKPOINTS[0]
    day = D1
    while day <= first.day:
        record.close(day, bar(day, 100.0, 101.0, 99.0, 100.0), ds.State())
        day = next_trading_session(day)
    es = block(client)
    assert es["closed_day"] == first.day.isoformat() and es["days"] == first.sessions
    series = es["series"][0]
    assert series["card"]["days"] == first.sessions
    # řada bez obchodu nic nedokládá: první bod je otevřený, další ještě nenastaly
    assert [point["state"] for point in series["checkpoints"]] == ["open", None, None, None, None]
    assert series["hold_usd"] == 0.0 and series["value_usd"] == 0.0


def test_vadny_radek_zaznamu_je_videt_jako_chyba_symbolu(
    client: TestClient, repository: DailySetupRepository, db: Engine
) -> None:
    record_five_days(repository)
    Record(repository, "NQ").close(D1, bar(D1, 100.0, 110.0, 90.0, 92.0), ds.State())
    with db.begin() as conn:
        conn.execute(
            update(daily_setup_trades)
            .where(daily_setup_trades.c.status == "closed")
            .values(exit=None)
        )
    es = block(client)
    assert "výstup nesedí" in es["error"]
    # stav symbolu zůstává vidět, řady a knihovna se za vadný záznam nevydávají
    assert es["status"]["status"] == "running" and es["status"]["evaluated_to"] is not None
    assert es["series"] == [] and es["trades"] == [] and es["closed_day"] is None
    nq = block(client, "NQ")
    assert nq["error"] is None and nq["closed_day"] == "2026-11-27"


def test_rada_jine_verze_definice_se_nevydava_za_v1(
    client: TestClient, repository: DailySetupRepository, db: Engine
) -> None:
    record_five_days(repository)
    with db.begin() as conn:
        conn.execute(
            update(daily_setup_trades)
            .where(daily_setup_trades.c.status == "unfilled")
            .values(definition=2)
        )
    es = block(client)
    assert "verze 2" in es["error"] and es["series"] == []
