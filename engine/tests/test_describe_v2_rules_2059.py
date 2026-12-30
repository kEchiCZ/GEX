"""Popisný běh pravidel v2 denního setupu „Slabý závěr“ (#2059) na syntetických particích.

Žádná skutečná data: bary, řádky `levels` i log `features` jsou vymyšlené a leží před
25. 11. 2026. Shodu stavu podmínek s úlohou enginu ověřuje syntetický den 27. 11. 2026 přes
funkci skriptu, která hranici dat nehlídá (hlídá ji `run_symbol`).
"""

from __future__ import annotations

import datetime as dt
import importlib.util
import sys
from pathlib import Path
from typing import Any

import pytest
from test_daily_setup_job import (
    BASE,
    FEE,
    FRI_27,
    WEAK,
    Clock,
    add_roll,
    after_decision,
    day_minutes,
    make_db,
    make_job,
    make_repository,
    utc,
    views,
    write_history,
    write_minutes,
)
from test_daily_setup_positioning import (
    US_OPEN,
    context_of,
    make_oi,
    write_inputs,
    write_levels,
    write_log,
)
from test_daily_setups import M, flat

from gexlens_engine.compute import daily_setup_positioning as dp
from gexlens_engine.compute import daily_setups as ds
from gexlens_engine.compute.settle import previous_trading_session
from gexlens_engine.daily_setups import StoredPositioning, partition_reader

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
MINUTE = dt.timedelta(minutes=1)

MON_16 = dt.date(2026, 11, 16)
TUE_17 = dt.date(2026, 11, 17)
WED_18 = dt.date(2026, 11, 18)
THU_19 = dt.date(2026, 11, 19)
FRI_20 = dt.date(2026, 11, 20)
MON_23 = dt.date(2026, 11, 23)
TUE_24 = dt.date(2026, 11, 24)
WED_25 = dt.date(2026, 11, 25)
#: Denní bary scénáře (open, maximum, minimum, závěr)
SCENARIO: dict[dt.date, tuple[float, float, float, float]] = {
    MON_16: WEAK,  # slabý závěr 4955 → signál 1
    TUE_17: (4960.0, 5010.0, 4955.0, 5005.0),  # vstup 4960; IBS 0,91 → výstup pravidlem
    WED_18: (5005.0, 5010.0, 4950.0, 4955.0),  # výstup 5005; slabý závěr → signál 2
    THU_19: (4960.0, 4990.0, 4940.0, 4955.0),  # vstup 4960; IBS 0,30
    FRI_20: (4955.0, 4985.0, 4945.0, 4960.0),  # druhý den → výstup časem
    MON_23: (4960.0, 4970.0, 4900.0, 4905.0),  # výstup 4960 v neděli; slabý závěr → signál 3
    TUE_24: (4910.0, 4915.0, 4700.0, 4720.0),  # vstup 4910; open pod stopem → stop; signál 4
    WED_25: (4725.0, 4760.0, 4690.0, 4750.0),  # vstup 4725; obchod otevřený na hranici dat
}
#: Konec obchodování a US open ve dnech scénáře (zimní čas)
END_UTC, OPEN_UTC = (22, 0), (14, 30)


def _load(name: str) -> Any:
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def mod() -> Any:
    return _load("describe_v2_rules_2059")


def at(day: dt.date, clock: tuple[int, int]) -> dt.datetime:
    return dt.datetime(day.year, day.month, day.day, *clock, tzinfo=dt.UTC)


def write_atr_history(derived: Path, first: dt.date) -> None:
    """Dvacet obchodních dnů před `first` s barem `BASE`: jen historie ATR."""
    day = first
    for _ in range(ds.ATR_BARS):
        day = previous_trading_session(day)
        write_minutes(derived, "ES", day_minutes(day, *BASE))


def write_scenario(
    derived: Path, last: dt.date = WED_25, *, roll: dt.datetime | None = None
) -> None:
    """Historie ATR, dny scénáře do `last` a vstupy podmínek; od `roll` jsou ceny o 50 b výš."""
    write_atr_history(derived, MON_16)
    for day, prices in SCENARIO.items():
        if day > last:
            continue
        minutes: list[M] = day_minutes(day, *prices)
        if roll is not None:
            minutes = [flat(m.ts, m.open + (50.0 if m.ts >= roll else 0.0)) for m in minutes]
        write_minutes(derived, "ES", minutes)
    # Signál 1 (16. 11., závěr 4955): všechny tři podmínky platí. Řádek se štítkem času čtení
    # by stav otočil, ale nečte se
    end, us_open = at(MON_16, END_UTC), at(MON_16, OPEN_UTC)
    write_levels(
        derived,
        TUE_17,
        [(end - MINUTE, 4900.0, None, 1.0e9), (end, 5000.0, None, 1.0e9)],
    )
    write_levels(
        derived,
        MON_16,
        [(us_open - MINUTE, None, 4950.0, -2.0), (us_open, None, 4990.0, -2.0)],
    )
    write_log(derived, [(end - MINUTE, TUE_17, 5000.0), (end, TUE_17, 4000.0)])
    if last < WED_18:
        return
    # Signál 2 (18. 11., závěr 4955): gamma záporná, závěr přesně na zdi, log 19 minut starý
    end, us_open = at(WED_18, END_UTC), at(WED_18, OPEN_UTC)
    write_levels(derived, THU_19, [(end - MINUTE, 5000.0, None, 1.0e9)])
    write_levels(derived, WED_18, [(us_open - MINUTE, None, 4955.0, -2.0)])
    write_log(derived, [(end - 20 * MINUTE, THU_19, 5000.0)])
    if last < MON_23:
        return
    # Signál 3 (23. 11.): řetěz dne se nesleduje, řetěz dalšího dne nemá partici dne (vznikne
    # až se vstupy signálu 4) a log nemá řádek řetězu
    write_log(derived, [(at(MON_23, END_UTC) - MINUTE, MON_23, 5000.0)])
    if last < TUE_24:
        return
    # Signál 4 (24. 11.): prázdný profil, řádek bez put wall a řádek logu bez max pain
    end, us_open = at(TUE_24, END_UTC), at(TUE_24, OPEN_UTC)
    write_levels(derived, WED_25, [(end - MINUTE, 4700.0, None, 0.0)])
    write_levels(derived, TUE_24, [(us_open - MINUTE, None, None, -2.0)])
    write_log(derived, [(end - MINUTE, WED_25, None)])


def states(run: Any, day: dt.date) -> dict[str, tuple[str, str | None]]:
    return {
        rule: (condition.state, condition.reason)
        for rule, condition in run.signals[day].conditions.items()
    }


def grouped(mod: Any, run: Any, rule: str) -> dict[str, list[dt.date]]:
    return {
        state: [trade.signal.day for trade in trades]
        for state, trades in mod.groups_of(run, rule).items()
    }


def test_obchody_v1_a_tri_skupiny_kazdeho_pravidla(mod: Any, tmp_path: Path) -> None:
    write_scenario(tmp_path)
    run = mod.run_symbol(tmp_path, "ES", MON_16, WED_25, [], FEE)
    # Sobota a neděle den s rozhodnutím nemají
    assert run.days == (MON_16, TUE_17, WED_18, THU_19, FRI_20, MON_23, TUE_24, WED_25)
    assert run.history_from == dt.date(2026, 10, 19)
    assert run.no_bar == () and run.boundaries == ()
    assert run.cost == pytest.approx(3.72)
    assert sorted(run.signals) == [MON_16, WED_18, MON_23, TUE_24]

    first, second, third = run.trades
    assert (first.signal.day, first.entry, first.exit, first.reason) == (
        MON_16,
        4960.0,
        5005.0,
        "rule",
    )
    assert ds.trade_usd(first, 5.0) == pytest.approx(45 * 5 - 3.72)
    assert ds.trade_r(first, 5.0) == pytest.approx(221.28 / 537.5)  # stop 4955 − 2,5 × 41
    # Výstup časem v neděli v 18:00 ET: první minuta baru pondělí
    assert (second.signal.day, second.reason) == (WED_18, "time")
    assert second.exit_ts == utc(2026, 11, 22, 23)
    assert ds.trade_usd(second, 5.0) == pytest.approx(-3.72)
    # Minuta otevřela pod stopem 4793,125: plní se na jejím open
    assert (third.signal.day, third.exit, third.reason) == (MON_23, 4700.0, "stop")
    assert third.signal.stop == pytest.approx(4905 - 2.5 * 44.75)
    assert run.unfilled == []
    # Obchod ze signálu 24. 11. je na hranici dat otevřený a výsledek nemá
    assert run.final.trade is not None and run.final.trade.signal.day == TUE_24
    assert run.final.trade.exit is None and run.final.signal is None

    assert states(run, MON_16) == {
        dp.GAMMA: ("holds", None),
        dp.PUT_WALL: ("holds", None),
        dp.MAX_PAIN: ("holds", None),
    }
    assert states(run, WED_18) == {
        dp.GAMMA: ("fails", None),
        dp.PUT_WALL: ("fails", None),  # ostrá nerovnost
        dp.MAX_PAIN: ("no_data", "stale"),
    }
    assert states(run, MON_23) == {
        dp.GAMMA: ("no_data", "no_partition"),
        dp.PUT_WALL: ("no_data", "no_chain"),
        dp.MAX_PAIN: ("no_data", "no_row"),
    }
    assert states(run, TUE_24) == {
        dp.GAMMA: ("no_data", "empty_profile"),
        dp.PUT_WALL: ("no_data", "no_level"),
        dp.MAX_PAIN: ("no_data", "no_level"),
    }
    assert run.signals[MON_16].close == 4955.0
    assert run.signals[MON_16].conditions[dp.GAMMA].row_ts == at(MON_16, END_UTC) - MINUTE

    # Tři skupiny dávají dohromady uzavřené obchody v1; bez dat není mezi vynechanými
    for rule in (dp.GAMMA, dp.PUT_WALL):
        assert grouped(mod, run, rule) == {
            "holds": [MON_16],
            "fails": [WED_18],
            "no_data": [MON_23],
        }
    assert grouped(mod, run, dp.MAX_PAIN) == {
        "holds": [MON_16],
        "fails": [],
        "no_data": [WED_18, MON_23],
    }


def test_vypis_nese_obchody_skupiny_duvody_a_hranici_dat(mod: Any, tmp_path: Path) -> None:
    write_scenario(tmp_path)
    text = "\n".join(mod.report(mod.run_symbol(tmp_path, "ES", MON_16, WED_25, [], FEE)))
    assert "== ES: obchodní dny 2026-11-16 až 2026-11-25 (8 dnů)" in text
    assert "historie ATR od 2026-10-19, 1 MES, náklad obchodu 3.72 $" in text
    assert "signály v1: 4, uzavřené obchody: 3, neprovedené signály: 0" in text
    assert "v1 celkem: počet 3, ziskových 1," in text
    assert (
        "2026-11-16: vstup 2026-11-16 23:00 za 4960.00, stop 4852.50,"
        " výstup 2026-11-17 23:00 za 5005.00 (pravidlo), rollů uvnitř 0, R +0.41, +221.28 $"
    ) in text
    assert "v2_gamma: platí (flip 4900.00, total GEX +1e+09; řádek 2026-11-16 21:59)" in text
    assert "v2_put_wall: neplatí (put wall 4955.00; řádek 2026-11-18 14:29)" in text
    assert "v2_max_pain: bez dat: řádek starší než 15 minut" in text
    assert "v2_put_wall: bez dat: řetěz se nesleduje" in text
    assert "Na hranici dat (bez výsledku, do skupin se nepočítá):" in text
    assert "2026-11-24: otevřený obchod, vstup 2026-11-24 23:00 za 4725.00" in text
    gamma = text[text.index("    v2_gamma (verze definice 1):") :]
    assert "vzalo: počet 1, ziskových 1, ΣR +0.41, průměr R +0.41, +221.28 $ (2026-11-16)" in gamma
    assert "vynechalo: počet 1, ziskových 0," in gamma
    assert "bez dat: počet 1, ziskových 0," in gamma
    assert "důvody: bez partice dne 1×" in gamma
    pain = text[text.index("    v2_max_pain (verze definice 1):") :]
    assert "vynechalo: počet 0\n" in pain
    assert "důvody: řádek starší než 15 minut 1×, žádný řádek před časem čtení 1×" in pain


def test_bod_v_minulosti_pozdejsi_minuty_a_radky_beh_nezmeni(mod: Any, tmp_path: Path) -> None:
    full, cut = tmp_path / "full", tmp_path / "cut"
    write_scenario(full)
    write_scenario(cut, WED_18)
    # Běh do 18. 11. nad všemi daty a nad daty, která 18. 11. končí, je stejný: minuty od konce
    # obchodování posledního dne dál ani pozdější řádky se nečtou
    late = mod.run_symbol(full, "ES", MON_16, WED_18, [], FEE)
    early = mod.run_symbol(cut, "ES", MON_16, WED_18, [], FEE)
    assert late == early
    assert [trade.signal.day for trade in late.trades] == [MON_16]
    # Signál z 18. 11. čeká na vstupní minutu, která leží po konci dat
    assert late.final.signal is not None and late.final.signal.day == WED_18
    assert late.final.trade is None
    text = "\n".join(mod.report(late))
    assert "2026-11-18: signál čeká na vstupní minutu po konci dat" in text


def test_po_25_11_2026_se_nic_nepocita(mod: Any, tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="2026-11-25"):
        mod.run_symbol(tmp_path, "ES", MON_16, dt.date(2026, 11, 27), [], FEE)
    assert mod.MEASURED_END == WED_25
    with pytest.raises(SystemExit, match="žádný obchodní den"):
        mod.run_symbol(tmp_path, "ES", dt.date(2026, 11, 21), dt.date(2026, 11, 22), [], FEE)


def test_bez_souboru_definice_v2_se_nic_nepocita(mod: Any, tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="Definice pravidel v2"):
        mod.require_definition(tmp_path / "2039-denni-setup-slaby-zaver-v2.md")
    mod.require_definition(mod.DEFINITION_V2)  # v repu zápis je
    assert mod.DEFINITION_V2.name == "2039-denni-setup-slaby-zaver-v2.md"


def test_roll_uvnitr_obchodu_mezera_ze_sousednich_minut_a_naklad_navic(
    mod: Any, tmp_path: Path
) -> None:
    # Hranice na první minutě baru pátku 20. 11.: obchod ze signálu 18. 11. ji má uvnitř
    boundary = ds.bar_start(FRI_20)
    write_scenario(tmp_path, roll=boundary)
    run = mod.run_symbol(tmp_path, "ES", MON_16, WED_25, [boundary], FEE)
    # Mezera = open hraniční minuty (4955 + 50) − close poslední minuty před ní (4955)
    assert run.boundaries == (ds.RollBoundary(boundary, 50.0),)
    second = run.trades[1]
    assert second.signal.day == WED_18 and second.rolls == (ds.RollBoundary(boundary, 50.0),)
    # Upravené ceny mezeru nenesou a roll uvnitř obchodu platí jeden náklad navíc
    assert (second.entry, second.exit) == (4960.0, 4960.0)
    assert ds.trade_usd(second, 5.0) == pytest.approx(-2 * 3.72)
    # Závěr dne signálu po hranici je ve skutečné ceně kontraktu, na kterém řetěz stojí
    assert run.signals[MON_23].close == 4905.0 + 50.0
    text = "\n".join(mod.report(run))
    assert "roll: hranice 2026-11-19 23:00 UTC, mezera +50.00 b" in text
    assert "výstup 2026-11-22 23:00 za 5010.00 (čas), rollů uvnitř 1" in text


def test_hranice_ktera_nesedi_s_daty_beh_zastavi(mod: Any, tmp_path: Path) -> None:
    write_scenario(tmp_path)
    # Na první minutě baru 20. 11. skok není: hranice s daty nesedí
    with pytest.raises(SystemExit, match="hranice nesedí s daty"):
        mod.run_symbol(tmp_path, "ES", MON_16, WED_25, [ds.bar_start(FRI_20)], FEE)
    # Hraniční minuta není uložená
    with pytest.raises(SystemExit, match="chybí uložená minuta"):
        mod.run_symbol(tmp_path, "ES", MON_16, WED_25, [ds.bar_start(FRI_20) + MINUTE], FEE)
    # Hranice mimo čtené období se nepoužije
    outside = mod.run_symbol(tmp_path, "ES", MON_16, WED_25, [utc(2026, 9, 16, 22)], FEE)
    assert outside.boundaries == ()


def test_hranice_rollu_mezi_radkem_a_zaverem_da_bez_dat(mod: Any, tmp_path: Path) -> None:
    write_scenario(tmp_path, MON_16)
    read = partition_reader(tmp_path)
    # Hranice mezi závěrečnou minutou (20:59 UTC) a řádky z konce obchodování (21:59 UTC)
    boundaries = [ds.RollBoundary(at(MON_16, (21, 30)), 50.0)]
    bar = ds.build_daily_bar(MON_16, read("ES", *ds.day_segment(MON_16)), boundaries)
    assert bar is not None and bar.close_ts == at(MON_16, (20, 59))
    context = mod.positioning_of(tmp_path, "ES", MON_16, bar, boundaries)
    assert context.close == 4955.0
    gamma, wall, pain = (context.conditions[rule] for rule in dp.RULES)
    assert (gamma.state, gamma.reason) == ("no_data", "roll")
    assert (pain.state, pain.reason) == ("no_data", "roll")
    assert wall.state == "holds"  # ranní řádek i závěr jsou z téhož kontraktu
    assert mod.describe_condition(dp.GAMMA, gamma).startswith(
        "bez dat: hranice rollu mezi řádkem a závěrem (flip 4900.00"
    )


def test_patek_cte_retez_dalsiho_obchodniho_dne_pres_vikend_a_svatek(
    mod: Any, tmp_path: Path
) -> None:
    # Pátek 4. 9. 2026, pondělí 7. 9. je Svátek práce: další obchodní den je úterý 8. 9.
    friday, tuesday = dt.date(2026, 9, 4), dt.date(2026, 9, 8)
    write_atr_history(tmp_path, friday)
    write_minutes(tmp_path, "ES", day_minutes(friday, *WEAK))
    write_minutes(tmp_path, "ES", day_minutes(tuesday, *SCENARIO[TUE_17]))
    end = dt.datetime(2026, 9, 4, 21, 0, tzinfo=dt.UTC)  # 17:00 ET v letním čase
    write_levels(tmp_path, tuesday, [(end - MINUTE, 4900.0, None, 1.0e9)])
    for other in (dt.date(2026, 9, 5), dt.date(2026, 9, 6), dt.date(2026, 9, 7)):
        write_levels(tmp_path, other, [(end - MINUTE, 5000.0, None, 1.0e9)])  # nečtou se
    run = mod.run_symbol(tmp_path, "ES", friday, tuesday, [], FEE)
    assert run.days == (friday, tuesday)  # sobota, neděle ani sváteční pondělí den nemají
    gamma = run.signals[friday].conditions[dp.GAMMA]
    assert (gamma.state, gamma.values) == ("holds", {"flip": 4900.0, "total_gex": 1.0e9})
    # Vstup na první minutě baru úterý: sváteční seance otevírá v neděli v 18:00 ET
    assert run.final.trade is not None
    assert run.final.trade.entry_ts == dt.datetime(2026, 9, 6, 22, 0, tzinfo=dt.UTC)


def test_stav_podminek_je_stejny_jako_ve_zpetnem_dopoctu_ulohy(mod: Any, tmp_path: Path) -> None:
    write_history(tmp_path)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    oi = make_oi(tmp_path)
    write_inputs(tmp_path, oi)
    db = make_db(tmp_path)
    make_repository(db)
    add_roll(db)
    # První běh úlohy až po skončení dne: zpětný dopočet, den čas uzavření nemá
    job = make_job(
        tmp_path, Clock(after_decision(FRI_27)), db, positioning=StoredPositioning(tmp_path, oi)
    )
    job.run(views(ES=True))
    stored = context_of(db)
    assert stored.conditions[dp.MAX_PAIN].read_at is None  # čteno z logu, ne z archivu

    read = partition_reader(tmp_path)
    bar = ds.build_daily_bar(FRI_27, read("ES", *ds.day_segment(FRI_27)))
    assert bar is not None
    assert mod.positioning_of(tmp_path, "ES", FRI_27, bar, ()) == stored


def test_stav_podminek_s_hranici_rollu_je_stejny_jako_v_uloze(mod: Any, tmp_path: Path) -> None:
    write_history(tmp_path)
    write_minutes(tmp_path, "ES", day_minutes(FRI_27, *WEAK))
    oi = make_oi(tmp_path)
    write_inputs(tmp_path, oi)
    db = make_db(tmp_path)
    make_repository(db)
    # Přepnutí dopoledne 27. 11.: ranní řádek je na starém kontraktu, závěr už na novém
    boundary = US_OPEN + 60 * MINUTE
    add_roll(db, boundary_ts=boundary, detected_at=boundary)
    job = make_job(
        tmp_path, Clock(after_decision(FRI_27)), db, positioning=StoredPositioning(tmp_path, oi)
    )
    job.run(views(ES=True))
    stored = context_of(db)
    assert stored.conditions[dp.PUT_WALL].reason == "roll"

    boundaries = [ds.RollBoundary(boundary, 0.0)]
    read = partition_reader(tmp_path)
    bar = ds.build_daily_bar(FRI_27, read("ES", *ds.day_segment(FRI_27)), boundaries)
    assert bar is not None
    assert mod.positioning_of(tmp_path, "ES", FRI_27, bar, boundaries) == stored
