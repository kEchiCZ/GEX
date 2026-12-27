"""Testy sdílené settle konvence (#498, #511): burzovní čas → UTC přes zoneinfo.

Fixní 20:00 UTC platilo jen v letním čase — v zimě je settle 16:00 ET
= 21:00 UTC. Letní chování se přepnutím na zoneinfo NESMÍ změnit.
"""

import datetime as dt

from gexlens_engine.compute.settle import (
    CME_TZ,
    ET_TZ,
    before_settle,
    easter_sunday,
    expiry_settle,
    is_early_close,
    is_trading_session,
    next_trading_session,
    previous_trading_session,
    session_time_utc,
    settle_ts,
    trading_session_date,
    us_market_holidays,
    us_open_ts,
    verdict_writable,
)


def test_settle_letni_cas_zustava_20_utc() -> None:
    """Regres #498: v letním čase (EDT) je settle 20:00 UTC jako dřív."""
    assert settle_ts(dt.date(2026, 7, 17)) == dt.datetime(2026, 7, 17, 20, 0, tzinfo=dt.UTC)
    assert settle_ts(dt.date(2026, 8, 5)) == dt.datetime(2026, 8, 5, 20, 0, tzinfo=dt.UTC)


def test_settle_zimni_cas_je_21_utc() -> None:
    """#511: v zimě (EST) je 16:00 ET = 21:00 UTC — fixní hodina se míjela."""
    assert settle_ts(dt.date(2026, 1, 15)) == dt.datetime(2026, 1, 15, 21, 0, tzinfo=dt.UTC)
    assert settle_ts(dt.date(2026, 12, 18)) == dt.datetime(2026, 12, 18, 21, 0, tzinfo=dt.UTC)


def test_settle_kolem_prechodu_dst() -> None:
    """Přechodové dny 2026: DST začíná 8. 3. a končí 1. 11. (US pravidla)."""
    assert settle_ts(dt.date(2026, 3, 6)).hour == 21  # pátek před přechodem — EST
    assert settle_ts(dt.date(2026, 3, 9)).hour == 20  # pondělí po přechodu — EDT
    assert settle_ts(dt.date(2026, 10, 30)).hour == 20  # EDT
    assert settle_ts(dt.date(2026, 11, 2)).hour == 21  # EST


def test_session_time_utc_chicago_i_new_york() -> None:
    day_summer = dt.date(2026, 7, 17)
    day_winter = dt.date(2026, 1, 15)
    # 15:00 CT == 16:00 ET == settle
    assert session_time_utc(day_summer, 15, 0, CME_TZ) == settle_ts(day_summer)
    assert session_time_utc(day_winter, 15, 0, CME_TZ) == settle_ts(day_winter)
    # US open 9:30 ET: léto 13:30 UTC, zima 14:30 UTC
    assert session_time_utc(day_summer, 9, 30, ET_TZ) == dt.datetime(
        2026, 7, 17, 13, 30, tzinfo=dt.UTC
    )
    assert session_time_utc(day_winter, 9, 30, ET_TZ) == dt.datetime(
        2026, 1, 15, 14, 30, tzinfo=dt.UTC
    )


def test_us_open_ts_dst_i_zkracena_seance() -> None:
    """#1585: US open 9:30 ET — léto 13:30, zima 14:30 UTC; zkrácená seance otevírá stejně."""
    assert us_open_ts(dt.date(2026, 10, 30)) == dt.datetime(2026, 10, 30, 13, 30, tzinfo=dt.UTC)
    assert us_open_ts(dt.date(2026, 11, 2)) == dt.datetime(2026, 11, 2, 14, 30, tzinfo=dt.UTC)
    # Den po Thanksgiving: settle 13:00 ET, open beze změny
    assert is_early_close(dt.date(2026, 11, 27))
    assert us_open_ts(dt.date(2026, 11, 27)) == dt.datetime(2026, 11, 27, 14, 30, tzinfo=dt.UTC)


def test_verdict_writable_jen_obchodni_den_pred_openem() -> None:
    """#1585, #1595: jediná stráž zápisu verdiktu — US open v létě i v zimě, víkend, svátek."""
    at = dt.datetime
    # Léto: open 13:30 UTC — minuta před ano, od openu ne (ani po settle)
    assert verdict_writable(dt.date(2026, 10, 19), at(2026, 10, 19, 13, 29, 59, tzinfo=dt.UTC))
    assert not verdict_writable(dt.date(2026, 10, 19), at(2026, 10, 19, 13, 30, tzinfo=dt.UTC))
    assert not verdict_writable(dt.date(2026, 10, 19), at(2026, 10, 19, 20, 25, tzinfo=dt.UTC))
    # Evropa už v zimním čase (od 25. 10.), USA ještě v letním: open dál 13:30 UTC
    assert verdict_writable(dt.date(2026, 10, 30), at(2026, 10, 30, 13, 29, tzinfo=dt.UTC))
    assert not verdict_writable(dt.date(2026, 10, 30), at(2026, 10, 30, 13, 30, tzinfo=dt.UTC))
    # Zima (USA už bez letního času, Evropa taky): open 14:30 UTC
    assert verdict_writable(dt.date(2026, 11, 2), at(2026, 11, 2, 14, 29, tzinfo=dt.UTC))
    assert not verdict_writable(dt.date(2026, 11, 2), at(2026, 11, 2, 14, 30, tzinfo=dt.UTC))
    # Zkrácená seance je obchodní den s openem 9:30 ET
    assert verdict_writable(dt.date(2026, 11, 27), at(2026, 11, 27, 14, 15, tzinfo=dt.UTC))
    # Sobota, neděle a svátek NYSE (Thanksgiving) seanci nemají
    assert not verdict_writable(dt.date(2026, 10, 17), at(2026, 10, 17, 8, 0, tzinfo=dt.UTC))
    assert not verdict_writable(dt.date(2026, 10, 18), at(2026, 10, 18, 8, 0, tzinfo=dt.UTC))
    assert not verdict_writable(dt.date(2026, 11, 26), at(2026, 11, 26, 8, 0, tzinfo=dt.UTC))
    # Nedělní večer (Globex otevřený) patří pondělní seanci — zapisovat jde;
    # páteční verdikt v pondělí ráno už ne
    sunday_evening = at(2026, 10, 18, 22, 5, tzinfo=dt.UTC)
    assert trading_session_date(sunday_evening) == dt.date(2026, 10, 19)
    assert verdict_writable(dt.date(2026, 10, 19), sunday_evening)
    assert not verdict_writable(dt.date(2026, 10, 16), at(2026, 10, 19, 8, 0, tzinfo=dt.UTC))


def test_session_bounds_a_trading_session_date() -> None:
    """Obchodní den = Globex seance (ADR-0023, #512/#638): [17:00 CT D−1, 17:00 CT D)."""
    from gexlens_engine.compute.settle import session_bounds, trading_session_date

    start, end = session_bounds(dt.date(2026, 7, 20))
    assert start == dt.datetime(2026, 7, 19, 22, 0, tzinfo=dt.UTC)  # CDT
    assert end == dt.datetime(2026, 7, 20, 22, 0, tzinfo=dt.UTC)
    start_winter, _ = session_bounds(dt.date(2026, 1, 20))
    assert start_winter == dt.datetime(2026, 1, 19, 23, 0, tzinfo=dt.UTC)  # CST

    # Polouzavřený interval: open patří NOVÉ seanci
    assert trading_session_date(start) == dt.date(2026, 7, 20)
    assert trading_session_date(start - dt.timedelta(minutes=1)) == dt.date(2026, 7, 19)
    # Půlnoc UTC uprostřed seance den nemění (19:00 CT)
    assert trading_session_date(dt.datetime(2026, 7, 21, 0, 30, tzinfo=dt.UTC)) == dt.date(
        2026, 7, 21
    )


def test_obchodni_seance_po_pa_vikend_ne() -> None:
    """#1309: neděle 27. 9. 15:15 CEST patří k „seanci“ neděle, která nemá RTH ani
    settle; od 17:00 CT už běží pondělní seance."""
    assert [is_trading_session(dt.date(2026, 9, day)) for day in range(25, 30)] == [
        True,  # pátek
        False,  # sobota
        False,  # neděle
        True,  # pondělí
        True,  # úterý
    ]
    sunday_1515_cest = dt.datetime(2026, 9, 27, 13, 15, tzinfo=dt.UTC)
    assert trading_session_date(sunday_1515_cest) == dt.date(2026, 9, 27)
    assert not is_trading_session(trading_session_date(sunday_1515_cest))
    sunday_open = dt.datetime(2026, 9, 27, 17, 0, tzinfo=CME_TZ)
    assert is_trading_session(trading_session_date(sunday_open))  # pondělí 28. 9.


def test_svatky_nyse_z_pravidel() -> None:
    """#1308, ADR-0046: celodenní svátky NYSE z pravidel (2025 a 2026 = oficiální rozvrh)."""

    def iso(year: int) -> list[str]:
        return sorted(day.isoformat() for day in us_market_holidays(year))

    assert iso(2026) == [
        "2026-01-01", "2026-01-19", "2026-02-16", "2026-04-03", "2026-05-25",
        "2026-06-19", "2026-07-03", "2026-09-07", "2026-11-26", "2026-12-25",
    ]  # fmt: skip
    assert iso(2025) == [
        "2025-01-01", "2025-01-20", "2025-02-17", "2025-04-18", "2025-05-26",
        "2025-06-19", "2025-07-04", "2025-09-01", "2025-11-27", "2025-12-25",
    ]  # fmt: skip
    # Přesuny: Vánoce a Juneteenth v sobotu → pátek, 4. 7. v neděli → pondělí
    assert {dt.date(2027, 12, 24), dt.date(2027, 6, 18), dt.date(2027, 7, 5)} <= (
        us_market_holidays(2027)
    )
    # Nový rok v sobotu (2028) se na pátek 31. 12. 2027 nepřesouvá
    assert dt.date(2027, 12, 31) not in us_market_holidays(2027)
    assert not any(day.month == 1 and day.day <= 2 for day in us_market_holidays(2028))
    assert easter_sunday(2026) == dt.date(2026, 4, 5)
    assert easter_sunday(2027) == dt.date(2027, 3, 28)


def test_svatek_neni_obchodni_den_zkracena_seance_ano() -> None:
    """Thanksgiving a Vánoce nemají US seanci; den po Thanksgiving ano, se settle 13:00 ET."""
    assert not is_trading_session(dt.date(2026, 11, 26))  # Thanksgiving
    assert not is_trading_session(dt.date(2026, 12, 25))  # Vánoce
    assert is_trading_session(dt.date(2026, 11, 27))  # zkrácená seance
    assert is_early_close(dt.date(2026, 11, 27)) and is_early_close(dt.date(2026, 12, 24))
    # 3. 7. 2026 je držený svátek (4. 7. v sobotu), 2. 7. zkrácený není
    assert not is_early_close(dt.date(2026, 7, 3)) and not is_early_close(dt.date(2026, 7, 2))
    assert is_early_close(dt.date(2025, 7, 3))
    # Settle zkrácené seance 13:00 ET (= 18:00 UTC v zimě) — i pro 0DTE expiraci
    assert settle_ts(dt.date(2026, 11, 27)) == dt.datetime(2026, 11, 27, 18, 0, tzinfo=dt.UTC)
    assert expiry_settle("20261127") == dt.datetime(2026, 11, 27, 18, 0, tzinfo=dt.UTC)
    assert settle_ts(dt.date(2026, 11, 25)) == dt.datetime(2026, 11, 25, 21, 0, tzinfo=dt.UTC)


def test_dalsi_a_predchozi_obchodni_den_preskoci_vikend_i_svatek() -> None:
    """Sousední obchodní den (#2054): pondělí navazuje na pátek, svátek se přeskočí."""
    friday, saturday, sunday, monday = (dt.date(2026, 11, day) for day in (20, 21, 22, 23))
    assert next_trading_session(friday) == monday
    assert next_trading_session(saturday) == next_trading_session(sunday) == monday
    assert previous_trading_session(monday) == friday
    assert previous_trading_session(sunday) == previous_trading_session(saturday) == friday
    # Díkůvzdání ve čtvrtek 26. 11. 2026: středa ↔ pátek
    assert next_trading_session(dt.date(2026, 11, 25)) == dt.date(2026, 11, 27)
    assert previous_trading_session(dt.date(2026, 11, 27)) == dt.date(2026, 11, 25)
    # svátek v pátek 3. 7. 2026 a víkend: čtvrtek ↔ pondělí
    assert next_trading_session(dt.date(2026, 7, 2)) == dt.date(2026, 7, 6)
    assert previous_trading_session(dt.date(2026, 7, 6)) == dt.date(2026, 7, 2)


def test_before_settle_bar_zacinajici_v_settle_nepatri() -> None:
    """Close k settle = bar 15:59 ET; bar 16:00 ET (začátek minuty) už ne (#1597)."""
    summer = dt.date(2026, 7, 14)  # settle 20:00 UTC
    assert before_settle(dt.datetime(2026, 7, 14, 19, 59, tzinfo=dt.UTC), summer)
    assert not before_settle(dt.datetime(2026, 7, 14, 20, 0, tzinfo=dt.UTC), summer)
    # Zkrácená seance 24. 12. 2026: settle 13:00 ET = 18:00 UTC
    early = dt.date(2026, 12, 24)
    assert is_early_close(early)
    assert before_settle(dt.datetime(2026, 12, 24, 17, 59, tzinfo=dt.UTC), early)
    assert not before_settle(dt.datetime(2026, 12, 24, 18, 0, tzinfo=dt.UTC), early)
