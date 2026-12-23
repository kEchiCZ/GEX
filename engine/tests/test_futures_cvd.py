"""CVD podkladu z dxFeed TimeAndSale (#829)."""

import datetime as dt

from gexlens_engine.compute.futures_cvd import FuturesCvdTracker

TS = dt.datetime(2026, 8, 24, 14, 30, tzinfo=dt.UTC)
#: Poslední minuta pauzy 24. 8. (CDT) a open seance 25. 8. (17:00 CT = 22:00 UTC)
PAUSE_END = dt.datetime(2026, 8, 24, 21, 59, tzinfo=dt.UTC)
OPEN = dt.datetime(2026, 8, 24, 22, 0, tzinfo=dt.UTC)
FRONT = "/ESU6:XCME"
#: Dokončení subskripce DXLink, po kterém spojení nespadlo (#2077)
SUBSCRIBED = dt.datetime(2026, 8, 24, 13, 0, tzinfo=dt.UTC)


def trade(symbol: str, size: float, aggressor: str | None) -> list[object]:
    """TimeAndSale dle pořadí polí v tasty.stream.EVENT_FIELDS."""
    return [symbol, 0, 7680.0, size, aggressor, False, False]


def tracker() -> FuturesCvdTracker:
    """Tracker ES na spojení bez výpadku; první uzávěrka po registraci je
    mezera (#2077), proto jedna proběhne před minutou testu."""
    t = FuturesCvdTracker()
    t.stream_subscribed_at = lambda: SUBSCRIBED
    t.register("ES", FRONT)
    assert t.close_minute("ES", TS - dt.timedelta(minutes=1)).cvd is None
    return t


def test_agresor_urcuje_znamenko_toku() -> None:
    t = tracker()

    t.on_event("TimeAndSale", trade(FRONT, 10.0, "BUY"))
    t.on_event("TimeAndSale", trade(FRONT, 4.0, "SELL"))

    row = t.close_minute("ES", TS)
    assert row.cvd_delta == 6.0  # 10 buy − 4 sell
    assert row.cvd == 6.0
    assert row.aggressor_share == 1.0


def test_opcni_printy_se_nepocitaji() -> None:
    """Týmž callbackem tečou i všechny opční printy — nesmí do CVD podkladu."""
    t = tracker()

    t.on_event("TimeAndSale", trade(".ESU6P7600:XCME", 100.0, "SELL"))
    t.on_event("TimeAndSale", trade(FRONT, 3.0, "BUY"))

    row = t.close_minute("ES", TS)
    assert row.cvd == 3.0


def test_print_bez_agresora_se_nezapocita_ale_snizi_pokryti() -> None:
    """UNDEFINED agresor je díra v datech — nesmí se tvářit jako nula toku."""
    t = tracker()

    t.on_event("TimeAndSale", trade(FRONT, 5.0, "BUY"))
    t.on_event("TimeAndSale", trade(FRONT, 50.0, "UNDEFINED"))

    row = t.close_minute("ES", TS)
    assert row.cvd == 5.0
    assert row.aggressor_share == 0.5  # polovina printů bez agresora


def test_kumulativ_bezi_pres_minuty_a_minutovy_agregat_se_nuluje() -> None:
    t = tracker()

    t.on_event("TimeAndSale", trade(FRONT, 10.0, "BUY"))
    first = t.close_minute("ES", TS)
    t.on_event("TimeAndSale", trade(FRONT, 2.0, "SELL"))
    second = t.close_minute("ES", TS + dt.timedelta(minutes=1))

    assert (first.cvd_delta, first.cvd) == (10.0, 10.0)
    assert (second.cvd_delta, second.cvd) == (-2.0, 8.0)


def test_roll_session_nuluje_az_pri_zmene_dne() -> None:
    """První volání jen zafixuje seanci — restart uprostřed dne nesmí zahodit tok."""
    t = tracker()
    day = dt.date(2026, 8, 24)

    assert t.roll_session(day) is False  # fixace, bez resetu
    t.on_event("TimeAndSale", trade(FRONT, 7.0, "BUY"))
    assert t.roll_session(day) is False  # táž seance
    assert t.close_minute("ES", TS).cvd == 7.0

    assert t.roll_session(dt.date(2026, 8, 25)) is True
    assert t.close_minute("ES", TS).cvd == 0.0


def test_roll_kontraktu_odpoji_stary_streamer() -> None:
    """Po rollu nesmí tok expirujícího kontraktu přitékat do nové řady; minuta
    rollu je mezera (#2077) — nový kontrakt se přihlašuje až v ní."""
    t = tracker()
    t.on_event("TimeAndSale", trade(FRONT, 50.0, "BUY"))  # starý kontrakt před rollem
    t.register("ES", "/ESZ6:XCME")

    t.on_event("TimeAndSale", trade(FRONT, 99.0, "BUY"))  # starý kontrakt po rollu
    t.on_event("TimeAndSale", trade("/ESZ6:XCME", 4.0, "BUY"))
    gap = t.close_minute("ES", TS)
    t.on_event("TimeAndSale", trade(FRONT, 99.0, "BUY"))
    t.on_event("TimeAndSale", trade("/ESZ6:XCME", 4.0, "BUY"))

    assert (gap.cvd_delta, gap.cvd) == (None, None)
    assert t.close_minute("ES", TS + dt.timedelta(minutes=1)).cvd == 4.0
    assert t.is_tracking("ES") is True


def test_neregistrovany_instrument_se_nesleduje() -> None:
    t = FuturesCvdTracker()
    assert t.is_tracking("ES") is False
    t.on_event("TimeAndSale", trade(FRONT, 10.0, "BUY"))
    assert t.close_minute("ES", TS).cvd is None  # bez tasty větve není spojení


def test_minuta_s_vypadkem_streamu_je_mezera_a_kumulativ_pokracuje() -> None:
    """#2077: reconnect od minulé uzávěrky = mezera (NULL), ne tichá 0 ani
    podhodnocená minuta; tisky částečné minuty se zahodí a další měřená
    minuta pokračuje od poslední měřené úrovně (konvence ADR-0057 bod 3)."""
    reconnected = SUBSCRIBED + dt.timedelta(hours=2)
    t = tracker()
    t.on_event("TimeAndSale", trade(FRONT, 10.0, "BUY"))
    assert t.close_minute("ES", TS).cvd == 10.0

    t.stream_subscribed_at = lambda: reconnected  # spojení spadlo a naběhlo znovu
    t.on_event("TimeAndSale", trade(FRONT, 7.0, "BUY"))  # tisky po reconnectu
    gap = t.close_minute("ES", TS + dt.timedelta(minutes=1))
    t.on_event("TimeAndSale", trade(FRONT, 3.0, "SELL"))
    after = t.close_minute("ES", TS + dt.timedelta(minutes=2))

    assert (gap.cvd_delta, gap.cvd) == (None, None)
    assert (after.cvd_delta, after.cvd) == (-3.0, 7.0)


def test_minuty_bez_spojeni_a_po_jeho_navratu_jsou_mezera() -> None:
    """#2077: bez subskripce je minuta mezera; i první minuta po návratu, jejíž
    úsek začal ještě bez spojení. Teprve další je měřená."""
    state: list[dt.datetime | None] = [None]
    t = tracker()
    t.stream_subscribed_at = lambda: state[0]
    down = t.close_minute("ES", TS)
    state[0] = SUBSCRIBED + dt.timedelta(hours=2)
    t.on_event("TimeAndSale", trade(FRONT, 6.0, "BUY"))
    back = t.close_minute("ES", TS + dt.timedelta(minutes=1))
    t.on_event("TimeAndSale", trade(FRONT, 2.0, "BUY"))
    measured = t.close_minute("ES", TS + dt.timedelta(minutes=2))

    assert (down.cvd_delta, back.cvd_delta) == (None, None)
    assert (measured.cvd_delta, measured.cvd) == (2.0, 2.0)


def test_minuta_bez_obchodu_pri_spojeni_je_nula() -> None:
    """#2077: spojení bez výpadku a žádný tisk = změřená nula, ne mezera."""
    t = tracker()
    assert t.restore_cum("ES", 120.0) is True

    row = t.close_minute("ES", TS)

    assert (row.cvd_delta, row.cvd, row.aggressor_share) == (0.0, 120.0, None)


def test_prvni_uzaverka_po_registraci_je_mezera() -> None:
    """#2077: úsek první minuty po startu začal před spojením — nevíme, co chybí."""
    t = FuturesCvdTracker()
    t.stream_subscribed_at = lambda: SUBSCRIBED
    t.register("ES", FRONT)
    t.on_event("TimeAndSale", trade(FRONT, 5.0, "BUY"))

    first = t.close_minute("ES", TS)

    assert (first.cvd_delta, first.cvd) == (None, None)
    assert t.has_level("ES") is False  # mezera úroveň nezakládá — navázání z partice platí


def test_restore_cum_navaze_po_restartu() -> None:
    t = tracker()
    assert t.has_level("ES") is False
    assert t.restore_cum("ES", -1200.0) is True

    t.on_event("TimeAndSale", trade(FRONT, 200.0, "BUY"))

    assert t.close_minute("ES", TS).cvd == -1000.0


def test_restore_cum_jen_bez_urovne_v_seanci() -> None:
    """#1603: znovu založená pipeline nad sdíleným trackerem základ nepřičte podruhé."""
    t = tracker()
    assert t.restore_cum("ES", 4360.0) is True
    assert t.restore_cum("ES", 4360.0) is False  # druhé navázání
    t.on_event("TimeAndSale", trade(FRONT, 5.0, "BUY"))
    assert t.close_minute("ES", TS).cvd == 4365.0

    fresh = tracker()
    fresh.close_minute("ES", TS)  # uzavřená minuta = úroveň seance existuje
    assert fresh.has_level("ES") is True
    assert fresh.restore_cum("ES", 4360.0) is False
    assert fresh.close_minute("ES", TS).cvd == 0.0


def test_tisk_po_openu_pred_rollem_patri_nove_seanci() -> None:
    """#1603: roll provede runtime ES (sdílená instance) — tisky ES i NQ přijaté po
    openu, ale před rollem, skončí v první minutě nové seance; stará seance ne."""
    nq_front = "/NQU6:XCME"
    t = tracker()
    t.register("NQ", nq_front)
    old_day, new_day = dt.date(2026, 8, 24), dt.date(2026, 8, 25)
    t.roll_session(old_day)
    t.on_event("TimeAndSale", trade(FRONT, 40.0, "BUY"))
    t.on_event("TimeAndSale", trade(nq_front, 30.0, "SELL"))
    t.close_minute("ES", PAUSE_END)
    t.close_minute("NQ", PAUSE_END)

    # 17:00 CT: tisky přijdou dřív, než první cyklus nové seance zavolá roll
    t.on_event("TimeAndSale", trade(FRONT, 3.0, "BUY"))
    t.on_event("TimeAndSale", trade(nq_front, 2.0, "SELL"))
    assert t.roll_session(new_day) is True  # ES roluje za oba

    es = t.close_minute("ES", OPEN)
    nq = t.close_minute("NQ", OPEN)
    assert (es.cvd_delta, es.cvd, es.aggressor_share) == (3.0, 3.0, 1.0)
    assert (nq.cvd_delta, nq.cvd) == (-2.0, -2.0)


def test_roll_zahodi_rozdelanou_minutu_bez_uzaverky_od_pauzy() -> None:
    """#1603: front future registrovaný bez běžící pipeline (watchlist nad stropem,
    cooldown) nesmí tok staré seance přenést do první minuty nové."""
    nq_front = "/NQU6:XCME"
    t = tracker()
    t.register("NQ", nq_front)
    t.roll_session(dt.date(2026, 8, 24))
    t.on_event("TimeAndSale", trade(nq_front, 30.0, "SELL"))  # NQ bez pipeline
    t.close_minute("NQ", TS)  # poslední uzávěrka v RTH, pak už žádná
    t.on_event("TimeAndSale", trade(nq_front, 12.0, "SELL"))  # stará seance
    t.close_minute("ES", PAUSE_END)  # ES běží
    t.on_event("TimeAndSale", trade(FRONT, 3.0, "BUY"))  # ES po openu

    assert t.roll_session(dt.date(2026, 8, 25)) is True

    assert t.close_minute("NQ", OPEN).cvd_delta == 0.0
    assert t.close_minute("ES", OPEN).cvd_delta == 3.0


def test_status_fields_odlisi_tri_pricini_nuly() -> None:
    """#829: CVD = 0 může znamenat tři různé věci — status je musí rozlišit."""
    t = tracker()

    # (a) registrováno, ale žádné printy
    assert t.status_fields() == {
        "futures_cvd": {
            "ES": {"streamer": FRONT, "trades_minute": 0, "with_aggressor_minute": 0, "cum": 0.0}
        }
    }

    # (b) printy chodí, ale bez agresora → tok zůstane nula, počet ne
    t.on_event("TimeAndSale", trade(FRONT, 50.0, "UNDEFINED"))
    es = t.status_fields()["futures_cvd"]["ES"]  # type: ignore[index]
    assert es == {"streamer": FRONT, "trades_minute": 1, "with_aggressor_minute": 0, "cum": 0.0}

    # (c) plnohodnotný print
    t.on_event("TimeAndSale", trade(FRONT, 5.0, "BUY"))
    es = t.status_fields()["futures_cvd"]["ES"]  # type: ignore[index]
    assert es == {"streamer": FRONT, "trades_minute": 2, "with_aggressor_minute": 1, "cum": 5.0}

    # Neregistrovaný instrument se v diagnostice vůbec neobjeví
    assert "NQ" not in t.status_fields()["futures_cvd"]  # type: ignore[operator]
