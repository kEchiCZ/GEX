"""Denní setup „Slabý závěr“ — ověření přepnutí kontraktu, čisté funkce (#2056, ADR-0064 bod 5).

Jen syntetické minuty a syntetická historie kontraktů: z dat po 25. 11. 2026 se před prvním
výpočtem (fáze 5, #2060) nic nepočítá a IBKR se v testech nevolá. Úlohu nad těmito funkcemi
ověřuje `test_daily_setup_roll_job.py`.
"""

from __future__ import annotations

import datetime as dt
import random
import statistics
from collections.abc import Sequence

import pytest
from test_daily_setups import M, flat

from gexlens_engine.compute import daily_setup_rolls as dr
from gexlens_engine.ibkr.underlying import BACKFILL_CONTRACT_TOLERANCE

MINUTE = dt.timedelta(minutes=1)
#: Starý kontrakt kolem 6000 b, nový o mezeru výš (1,06 % ceny; tolerance testu je 0,3 %)
OLD = 6000.0
GAP = 63.5
NEW = OLD + GAP


def utc(year: int, month: int, day: int, hour: int = 0, minute: int = 0) -> dt.datetime:
    return dt.datetime(year, month, day, hour, minute, tzinfo=dt.UTC)


def span(start: dt.datetime, count: int) -> list[dt.datetime]:
    return [start + index * MINUTE for index in range(count)]


def history(
    minutes: Sequence[dt.datetime], close: float, volume: float = 10.0
) -> dict[dt.datetime, dr.HistoryMinute]:
    return {ts: dr.HistoryMinute(close, volume) for ts in minutes}


def stored(minutes: Sequence[dt.datetime], close: float) -> list[M]:
    return [flat(ts, close) for ts in minutes]


# ── přiřazení minuty kontraktu ───────────────────────────────────────────────
def test_kontraktni_mesic_z_expirace_jde_porovnat_jako_text() -> None:
    # Den expirace z IBKR a z definic tastytrade se shodovat nemusí; kontrakt je měsíc
    assert dr.contract_month(dt.date(2027, 3, 19)) == dr.contract_month(dt.date(2027, 3, 18))
    assert dr.contract_month(dt.date(2026, 12, 18)) == "202612"
    assert dr.contract_month(dt.date(2026, 12, 18)) < dr.contract_month(dt.date(2027, 3, 19))


def test_minuta_sedi_na_kontrakt_do_tri_promile_close_z_historie() -> None:
    assert BACKFILL_CONTRACT_TOLERANCE == 0.003
    old, new = dr.HistoryMinute(OLD, 10.0), dr.HistoryMinute(NEW, 10.0)
    assert dr.assign(OLD, old, new) == "old"
    assert dr.assign(NEW, old, new) == "new"
    # Přesně 0,3 % close z historie ještě sedí, o cent dál už ne
    assert dr.assign(OLD - 18.0, old, None) == "old"
    assert dr.assign(OLD - 18.01, old, None) is None
    # Bar bez obchodu (nulový objem, poslední cena) se počítá stejně
    assert dr.assign(NEW + 1.0, old, dr.HistoryMinute(NEW, 0.0)) == "new"
    # Historie s nekladnou cenou se nedá porovnat
    assert dr.assign(0.0, dr.HistoryMinute(0.0, 1.0), None) is None


def test_minuta_na_oba_kontrakty_patri_blizsimu_a_pri_shode_se_neprirazuje() -> None:
    # Mezera v řádu bodů: minuta sedí na oba kontrakty
    old, new = dr.HistoryMinute(6000.0, 10.0), dr.HistoryMinute(6004.0, 10.0)
    assert dr.assign(6001.0, old, new) == "old"
    assert dr.assign(6003.5, old, new) == "new"
    assert dr.assign(6002.0, old, new) is None


def test_minuta_ktera_nesedi_je_cizi_jen_kdyz_bar_maji_obe_historie() -> None:
    old, new = dr.HistoryMinute(OLD, 10.0), dr.HistoryMinute(NEW, 10.0)
    between = OLD + GAP / 2
    assert dr.assign(between, old, new) == "foreign"
    # Aspoň jedna historie pro minutu bar nemá: nepřiřazuje se a používá se dál
    assert dr.assign(between, old, None) is None
    assert dr.assign(between, None, new) is None
    assert dr.assign(between, None, None) is None
    # Historie jen jednoho kontraktu stačí, když na něj minuta sedí
    assert dr.assign(NEW, None, new) == "new"


# ── hranice rollu a vyřazené minuty ──────────────────────────────────────────
def test_tvar_10_12_2026_prvni_minuta_po_prepnuti_je_jeste_ze_stareho_kontraktu() -> None:
    """Pipeline přešla na nový kontrakt ve 21:01:17 UTC, minutu 21:01 ale dodal zdroj, který
    ještě držel starý kontrakt: hranice je až první minuta nového kontraktu (21:02)."""
    day = span(utc(2026, 12, 10, 20, 0), 120)
    switch = utc(2026, 12, 10, 21, 2)
    minutes = [flat(ts, OLD if ts < switch else NEW) for ts in day]
    result = dr.verify_day((), minutes, history(day, OLD), history(day, NEW))
    assert result.boundary == switch != utc(2026, 12, 10, 21, 1)
    assert result.excluded == ()
    assert (result.old, result.new, result.foreign, result.unassigned) == (62, 58, 0, 0)
    assert result.runs == (
        dr.Run("old", 62, utc(2026, 12, 10, 20, 0)),
        dr.Run("new", 58, switch),
    )


def test_hodina_noveho_kontraktu_pred_hranici_se_vyradi_a_zaznam_bezi_dal() -> None:
    """Tvar #1997: první hodina seance nese bary nového kontraktu, za ní je celý den starého."""
    hour = span(utc(2026, 11, 29, 23, 0), 60)
    rest = span(utc(2026, 11, 30, 0, 0), 1320)
    minutes = [*stored(hour, NEW), *stored(rest, OLD)]
    both = [*hour, *rest]
    monday = dr.verify_day((), minutes, history(both, OLD), history(both, NEW))
    # Hranice ještě nenastala, hodina je na špatné straně a nepoužije se
    assert monday.boundary is None
    assert monday.excluded == tuple(hour)
    assert (monday.old, monday.new) == (1320, 60)

    # Další dny jdou stejně, den po dni; v den rollu je hranice první minuta nového kontraktu
    roll_day = span(utc(2026, 12, 10, 20, 0), 120)
    switch = utc(2026, 12, 10, 21, 1)
    later = dr.verify_day(
        monday.runs,
        [flat(ts, OLD if ts < switch else NEW) for ts in roll_day],
        history(roll_day, OLD),
        history(roll_day, NEW),
    )
    assert later.boundary == switch and later.excluded == ()
    assert [(run.side, run.count) for run in later.runs] == [
        ("new", 60),
        ("old", 1381),
        ("new", 59),
    ]


def test_minuta_stareho_kontraktu_za_hranici_a_cizi_minuta_se_vyradi() -> None:
    day = span(utc(2026, 12, 10, 20, 0), 120)
    switch = utc(2026, 12, 10, 21, 1)
    stray = utc(2026, 12, 10, 21, 30)  # zdroj, který zůstal na starém kontraktu
    foreign = utc(2026, 12, 10, 20, 15)  # cena, která nesedí na žádný kontrakt
    unknown = utc(2026, 12, 10, 21, 45)  # nesedí a starý kontrakt pro ni bar nemá
    prices = {ts: OLD if ts < switch else NEW for ts in day}
    prices[stray] = OLD
    prices[foreign] = OLD + GAP / 2
    prices[unknown] = NEW + 40.0
    old = history(day, OLD)
    del old[unknown]
    result = dr.verify_day((), [flat(ts, prices[ts]) for ts in day], old, history(day, NEW))
    assert result.boundary == switch
    assert result.excluded == (foreign, stray)
    assert (result.old, result.new, result.foreign, result.unassigned) == (61, 57, 1, 1)


def test_restart_v_den_rollu_minuty_noveho_kontraktu_pred_hranici_se_vyradi() -> None:
    """Pipeline založená v první části dne UTC: doplnění přepsalo nezměřené minuty z doby
    před přepnutím barem nového kontraktu. Hranice zůstane na skutečném přepnutí."""
    day = span(utc(2026, 12, 10, 0, 0), 600)
    switch = utc(2026, 12, 10, 8, 0)
    rewritten = set(span(utc(2026, 12, 10, 3, 0), 25))
    minutes = [flat(ts, NEW if ts >= switch or ts in rewritten else OLD) for ts in day]
    result = dr.verify_day((), minutes, history(day, OLD), history(day, NEW))
    assert result.boundary == switch
    assert result.excluded == tuple(sorted(rewritten))


def test_engine_vypnuty_pres_roll_hranice_je_prvni_doplnena_minuta() -> None:
    before = span(utc(2026, 12, 8, 14, 0), 90)  # poslední minuty před vypnutím
    after = span(utc(2026, 12, 14, 9, 0), 90)  # doplněné po startu už z nového kontraktu
    minutes = [*stored(before, OLD), *stored(after, NEW)]
    both = [*before, *after]
    result = dr.verify_day((), minutes, history(both, OLD), history(both, NEW))
    assert result.boundary == after[0] and result.excluded == ()


def test_zname_omezeni_blok_vetsi_nez_minuty_za_nim_posune_prozatimni_hranici() -> None:
    """Cizí hodina ve dni s výpadkem, po které zbylo jen 40 vlastních minut (ADR-0064 bod 5)."""
    own = span(utc(2026, 12, 1, 14, 0), 100)
    block = span(utc(2026, 12, 1, 15, 40), 60)
    tail = span(utc(2026, 12, 1, 16, 40), 40)
    day = [*own, *block, *tail]
    minutes = [flat(ts, NEW if ts in set(block) else OLD) for ts in day]
    first = dr.verify_day((), minutes, history(day, OLD), history(day, NEW))
    # Prozatímní hranice sedí na začátku bloku a platné minuty za ním se vyřadí
    assert first.boundary == block[0]
    assert first.excluded == tuple(tail)

    # Další den starého kontraktu dělení posune za konec: hranice zase nenastala
    next_day = span(utc(2026, 12, 2, 0, 0), 600)
    second = dr.verify_day(
        first.runs, stored(next_day, OLD), history(next_day, OLD), history(next_day, NEW)
    )
    assert second.boundary is None and second.excluded == ()

    # Se 61 vlastními minutami za blokem se vyřadí blok a hranice nenastane už první den
    longer = [*day, *span(utc(2026, 12, 1, 17, 20), 21)]
    kept = dr.verify_day(
        (),
        [flat(ts, NEW if ts in set(block) else OLD) for ts in longer],
        history(longer, OLD),
        history(longer, NEW),
    )
    assert kept.boundary is None and kept.excluded == tuple(block)


def test_pri_shode_poctu_plati_nejdrivejsi_deleni() -> None:
    minutes = span(utc(2026, 12, 1, 14, 0), 6)
    sides = ["old", "old", "new", "old", "new", "new"]
    result = dr.verify_day(
        (),
        [flat(ts, OLD if side == "old" else NEW) for ts, side in zip(minutes, sides, strict=True)],
        history(minutes, OLD),
        history(minutes, NEW),
    )
    # Dělení před třetí i před pátou minutou má jednu minutu na špatné straně
    assert result.boundary == minutes[2]
    assert result.excluded == (minutes[3],)


def _brute_force(sides: Sequence[str]) -> int:
    """Nejdřívější dělení s nejméně minutami na špatné straně, minutu po minutě."""
    costs = [
        sides[:index].count("new") + sides[index:].count("old") for index in range(len(sides) + 1)
    ]
    return costs.index(min(costs))


def test_deleni_je_nejlepsi_a_nejdrivejsi_a_den_po_dni_vyjde_stejne() -> None:
    rng = random.Random(2056)
    start = utc(2026, 12, 1, 0, 0)
    for _ in range(300):
        sides = [rng.choice(["old", "new"]) for _ in range(rng.randint(0, 14))]
        minutes = span(start, len(sides))
        marks = [
            flat(ts, OLD if side == "old" else NEW) for ts, side in zip(minutes, sides, strict=True)
        ]
        old, new = history(minutes, OLD), history(minutes, NEW)
        best = _brute_force(sides)
        wrong = tuple(
            ts
            for index, (ts, side) in enumerate(zip(minutes, sides, strict=True))
            if (side == "new") == (index < best)
        )

        whole = dr.verify_day((), marks, old, new)
        assert whole.boundary == (minutes[best] if best < len(sides) else None)
        assert whole.excluded == wrong
        assert sum(run.count for run in whole.runs) == len(sides)
        if whole.boundary is not None:
            assert sides[best] == "new"  # hranice je vždy na novém kontraktu

        # Totéž po dnech: dřívější dny nese jen zápis úseků, výsledek se nemění
        cut = rng.randint(0, len(sides))
        earlier = dr.verify_day((), marks[:cut], old, new)
        later = dr.verify_day(earlier.runs, marks[cut:], old, new)
        assert (later.boundary, later.runs) == (whole.boundary, whole.runs)
        assert later.excluded == tuple(ts for ts in wrong if ts >= start + cut * MINUTE)


def test_neserazene_minuty_a_nekonecny_close_jsou_chyba() -> None:
    minutes = span(utc(2026, 12, 1, 14, 0), 2)
    old, new = history(minutes, OLD), history(minutes, NEW)
    with pytest.raises(ValueError, match="nejsou seřazené"):
        dr.verify_day((), stored(minutes[::-1], OLD), old, new)
    with pytest.raises(ValueError, match="nejsou seřazené"):
        dr.verify_day((dr.Run("old", 5, minutes[1]),), stored(minutes[:1], OLD), old, new)
    with pytest.raises(ValueError, match="konečný close"):
        dr.verify_day((), [flat(minutes[0], float("nan"))], old, new)


# ── mezera rollu ─────────────────────────────────────────────────────────────
BOUNDARY = utc(2026, 12, 10, 21, 1)


def test_mezera_je_median_ze_dvou_historii_ne_rozdil_sousednich_ulozenych_minut() -> None:
    before = span(BOUNDARY - 90 * MINUTE, 90)
    old = {ts: dr.HistoryMinute(OLD + index, 10.0) for index, ts in enumerate(before)}
    # Nový kontrakt je o mezeru výš; posledních deset minut se rozdíl rozšířil o čtvrt bodu
    new = {
        ts: dr.HistoryMinute(OLD + index + GAP + (0.25 if index >= 80 else 0.0), 10.0)
        for index, ts in enumerate(before)
    }
    differences = dr.common_differences(BOUNDARY, old, new)
    assert len(differences) == dr.GAP_MINUTES == 60
    assert differences[:10] == [GAP + 0.25] * 10 and differences[10:] == [GAP] * 50
    assert dr.roll_gap(differences) == GAP
    # Rozdíl sousedních uložených minut nese i pohyb trhu mezi nimi: první uložená minuta
    # nového kontraktu proti poslední starého by dala o pohyb jedné minuty jinou hodnotu
    assert dr.roll_gap(differences) != (OLD + 90 + GAP) - (OLD + 89)


def test_mezera_bere_jen_minuty_kde_se_obchodovaly_oba_kontrakty() -> None:
    before = span(BOUNDARY - 200 * MINUTE, 200)
    old = history(before, OLD)
    new = history(before, NEW)
    # Bary bez obchodu a minuty jen jednoho kontraktu se do mezery nepočítají
    for ts in before[-30:]:
        new[ts] = dr.HistoryMinute(NEW + 5.0, 0.0)
    for ts in before[-60:-30]:
        del old[ts]
    old[BOUNDARY] = dr.HistoryMinute(OLD, 10.0)  # minuta hranice a pozdější do mezery nepatří
    new[BOUNDARY] = dr.HistoryMinute(NEW + 9.0, 10.0)
    differences = dr.common_differences(BOUNDARY, old, new)
    assert differences == [GAP] * 60


def test_mezera_z_mene_nez_60_minut_bere_vsechny_a_pod_5_nejde_zmerit() -> None:
    assert dr.GAP_MIN_MINUTES == 5
    for count, expected in ((59, GAP), (5, GAP), (4, None), (0, None)):
        before = span(BOUNDARY - count * MINUTE, count)
        differences = dr.common_differences(BOUNDARY, history(before, OLD), history(before, NEW))
        assert len(differences) == count
        assert dr.roll_gap(differences) == expected


def test_mezera_se_hleda_nejvys_96_hodin_pred_hranici() -> None:
    inside = span(BOUNDARY - dr.GAP_LOOKBACK, 3)
    outside = span(BOUNDARY - dr.GAP_LOOKBACK - 10 * MINUTE, 10)
    both = [*outside, *inside]
    assert len(dr.common_differences(BOUNDARY, history(both, OLD), history(both, NEW))) == 3
    # Okno sahá do pěti dnů UTC, od nejnovějšího; hranice o půlnoci svůj den nepotřebuje
    assert dr.gap_days(BOUNDARY) == [dt.date(2026, 12, day) for day in (10, 9, 8, 7, 6)]
    assert dr.gap_days(utc(2026, 12, 10)) == [dt.date(2026, 12, day) for day in (9, 8, 7, 6)]


def test_mezera_se_nezaokrouhluje_a_sudy_pocet_dava_stred() -> None:
    values = [63.125, 63.375, 63.5, 63.75, 64.0, 64.0625]
    assert dr.roll_gap(values) == statistics.median(values) == 63.625
