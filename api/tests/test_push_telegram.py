"""Push na Telegram (#1175, #1284): přepínače per druh, dědění, tiché hodiny, dedup, strop."""

import datetime as dt
import logging
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from gexlens_api.live import LiveHub
from gexlens_api.push_telegram import (
    KIND_TOPIC,
    PUSH_MASTER_KEY,
    PUSH_SETTING_KEYS,
    PUSH_TOPICS,
    Photo,
    PhotoSource,
    PushOptions,
    PushTopic,
    TelegramPush,
    _index_kinds,
    effective,
    fallback_cumdelta_bullet,
    format_message,
    in_quiet_hours,
    parse_quiet_hours,
)

PRAGUE = ZoneInfo("Europe/Prague")
REPO = Path(__file__).resolve().parents[2]

#: Druhy, které dnes chodí do kanálu alerts (inventura #1284: engine, news-engine,
#: API AlertEngine, paper/scénáře v API, docker-cleanup.ps1). Nový alert = doplnit
#: sem i do PUSH_TOPICS, jinak na Telegram neodejde.
PUBLISHED_KINDS = frozenset(
    {
        "setup",
        "risk_brake",
        "setup_stage",
        "paper",
        "scenario_created",
        "scenario_result",
        "option_plan_created",
        "option_plan_repriced",
        "option_plan_state",
        "option_plan_result",
        "t6_candidate",
        "level_proximity",
        "vol_concentration",
        "news_anomaly",
        "news_preopen",
        "release_preview",
        "expiry_calendar",
        "drift",
        "setup_degraded",
        "setup_recovered",
        "disconnect",
        "connection_stall",
        "competing_session",
        "subscription_error",
        "degraded_start",
        "instrument_error",
        "spot_fallback",
        "chain_fallback",
        "feed_backup_dead",
        "tasty_grant_invalid",
        "feed_crosscheck",
        "feed_probe",
        "feed_silent",
        "greeks_suspect",
        "greeks_stalled",
        "greeks_recovered",
        "greeks_bs_fallback",
        "strikes_stalled",
        "strikes_recovered",
        "bars_stalled",
        "bars_recovered",
        "news_feed_error",
        "news_feed_recovered",
        "oi_missing",
        "oi_refresh_failed",
        "wide_oi_stale",
        "band_capped",
        "fa_validation",
        "fa_calibration",
        "disk_space",
        "disk_limit",
        "disk_low",
        "scenario_disk",
    }
)
#: Druhy jen pro skripty mimo Docker (OpsAlert.ps1) — do API se nepublikují
SCRIPT_KINDS = frozenset({"vhdx_compact", "deploy_rollback", "backup_nightly"})


def _legacy_category(kind: str) -> str:
    """Dřívější `category_of` (#1175) bez mrtvého `broker` — kotva pro „nic se nepřevrátí"."""
    # setup_stage (#1323, konec zkoušky v Knihovně) vznikl po #1175 — patří k setupům
    # option_plan_* (#1742, #1769, #1748, #1757; přepínač F4c #1745) — plán opce QQQ
    if kind in (
        "setup",
        "scenario_result",
        "scenario_created",
        "option_plan_created",
        "option_plan_repriced",
        "option_plan_state",
        "option_plan_result",
        "risk_brake",
        "paper",
        "setup_stage",
    ):
        return "setup"
    ops = {
        "disconnect",
        "disk_limit",
        "disk_space",
        "connection_stall",
        "degraded_start",
        "competing_session",
        "feed_backup_dead",
        # tasty_grant_invalid (#2103) vznikl po #1175 — neplatný grant zálohy patří k provozu
        "tasty_grant_invalid",
        "instrument_error",
        "subscription_error",
        "greeks_stalled",
        "greeks_suspect",
        "strikes_stalled",
        "oi_refresh_failed",
        "oi_missing",
        # wide_oi_stale (#1611) vznikl po #1175 — zastaralé OI patří k provozu jako oi_missing
        "wide_oi_stale",
        "spot_fallback",
        "chain_fallback",
        "setup_degraded",
        "scenario_disk",
    }
    if kind in ops:
        return "ops"
    # news_preopen (#1291) a release_preview (#1296) vznikly po #1175 — patří ke zprávám
    # jako news_anomaly
    # news_feed_* (#1451): výpadek zdroje zpráv — výchozí zapnuto jako zprávy
    if kind in (
        "news_anomaly",
        "news_preopen",
        "release_preview",
        "vol_concentration",
        "expiry_calendar",
        "news_feed_error",
        "news_feed_recovered",
    ):
        return "news"
    return "info"


def _at(hour: int, minute: int = 0, day: int = 15) -> float:
    return dt.datetime(2026, 9, day, hour, minute, tzinfo=PRAGUE).timestamp()


class FakePost:
    def __init__(self, status: int = 200) -> None:
        self.calls: list[dict[str, Any]] = []
        self._status = status

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"url": url, **kwargs})
        return httpx.Response(self._status, json={"ok": self._status == 200})


def _push(
    post: Callable[..., httpx.Response],
    *,
    clock: float = _at(12),
    stored: dict[str, Any] | None = None,
    photos: PhotoSource | None = None,
    **options: Any,
) -> TelegramPush:
    opts = PushOptions(token="t", chat_id="42", **options)
    state = {"now": clock}
    push = TelegramPush(
        opts,
        lambda: dict(stored or {}),
        post=post,
        clock=lambda: state["now"],
        run_in_thread=False,
        photos=photos,
    )
    push.set_clock = lambda value: state.__setitem__("now", value)  # type: ignore[attr-defined]
    return push


# ── Tabulka PUSH_TOPICS ────────────────────────────────────────────


def test_kazdy_druh_prave_jeden_prepinac() -> None:
    assert set(KIND_TOPIC) == PUBLISHED_KINDS | SCRIPT_KINDS
    assert sum(len(topic.kinds) for topic in PUSH_TOPICS) == len(KIND_TOPIC)  # žádný dvakrát
    # broker je druh zprávy v kanálu news, retro_pass jde také kanálem news
    assert "broker" not in KIND_TOPIC and "retro_pass" not in KIND_TOPIC
    assert len(PUSH_TOPICS) == 34
    assert all(len(topic.setting) <= 64 for topic in PUSH_TOPICS)
    assert {topic.key for topic in PUSH_TOPICS if not topic.bell} == {"maintenance"}


def test_tooltip_fallbacku_podle_zdroje_cumdelta() -> None:
    """#1588: pod midpointem (v5) CumΔ za fallbacku stojí, pod tisky (v6) běží dál —
    tooltip tématu říká totéž co alert enginu, celým zněním pro obě verze."""
    from gexlens_engine.compute.setups import CUMDELTA_PRINTS

    assert fallback_cumdelta_bullet(False) == "Během fallbacku stojí CumΔ a net objem"
    assert fallback_cumdelta_bullet(True) == (
        "Během fallbacku běží CumΔ a net objem dál z tisků, chybí jen rozklad objemu"
    )
    (topic,) = [topic for topic in PUSH_TOPICS if topic.key == "tasty_fallback"]
    assert topic.help_lines() == [
        "Zdroj dat se přepnul mezi IBKR a tastytrade.",
        "",
        "• Cena podkladu z tastytrade",
        "• Opční řetěz z tastytrade a návrat na IBKR",
        f"• {fallback_cumdelta_bullet(CUMDELTA_PRINTS)}",
        "• Chodí i v tichých hodinách",
        "• Ve zvonku: spot_fallback, chain_fallback",
        "• Výchozí: zapnuto",
    ]


def test_duplicitni_druh_shodi_import() -> None:
    twice = (
        PushTopic("a", "app", "ops", ("disconnect",), "A", "a"),
        PushTopic("b", "app", "ops", ("disconnect",), "B", "b"),
    )
    with pytest.raises(ValueError, match="disconnect"):
        _index_kinds(twice)
    with pytest.raises(ValueError, match="neznámá skupina"):
        _index_kinds((PushTopic("c", "jinde", "ops", ("x",), "C", "c"),))


def test_prepinac_nemicha_kategorie_a_nic_se_neprevraci() -> None:
    """Kategorie přepínače = dřívější kategorie každého jeho druhu → výchozí hodnota,
    dědění i tiché hodiny zůstávají pro každý druh přesně jako před #1284."""
    for kind in PUBLISHED_KINDS:
        assert KIND_TOPIC[kind].category == _legacy_category(kind), kind
    assert KIND_TOPIC["vhdx_compact"].category == "ops"  # kompaktace dřív chodila vždy


def test_setting_keys_jen_master_a_topic() -> None:
    assert PUSH_MASTER_KEY in PUSH_SETTING_KEYS
    assert all(
        key == PUSH_MASTER_KEY or key.startswith("push_telegram_topic_")
        for key in PUSH_SETTING_KEYS
    )
    assert "push_telegram_news" not in PUSH_SETTING_KEYS
    assert len(PUSH_SETTING_KEYS) == len(PUSH_TOPICS) + 1 == 35


# ── Dědění a efektivní stav ────────────────────────────────────────


def test_vychozi_stav_bez_ulozenych_klicu() -> None:
    master, topics = effective({})
    assert master is True
    for topic in PUSH_TOPICS:
        assert topics[topic.key] is (topic.category != "info"), topic.key


def test_dedeni_z_kategorii() -> None:
    news = {t.key for t in PUSH_TOPICS if t.category == "news"}
    info = {t.key for t in PUSH_TOPICS if t.category == "info"}
    setup = {t.key for t in PUSH_TOPICS if t.category == "setup"}
    assert news == {
        "news_anomaly",
        "news_preopen",
        "release_preview",
        "vol_concentration",
        "expiry_calendar",
        "news_feed",
    }
    assert len(info) == 10  # 4 v „Setupy a burza", 6 v „Chování aplikace"
    assert setup == {"setup", "risk_brake", "setup_stage", "paper", "scenario", "option_plan"}

    _, topics = effective({"push_telegram_news": False})
    assert {k for k, on in topics.items() if not on} == news | info

    _, topics = effective({"push_telegram_info": True})
    assert all(topics.values())

    _, topics = effective({"push_telegram_setup": False})
    assert {k for k, on in topics.items() if not on} == setup | info

    # Vlastní klíč má přednost před zděděnou kategorií
    _, topics = effective(
        {"push_telegram_news": False, "push_telegram_topic_expiry_calendar": True}
    )
    assert topics["expiry_calendar"] is True
    assert topics["news_anomaly"] is False and topics["vol_concentration"] is False

    # Hodnota, která není bool, se přeskočí (vlastní → kategorie → výchozí)
    _, topics = effective(
        {"push_telegram_topic_disk": "ne", "push_telegram_ops": 0, PUSH_MASTER_KEY: "x"}
    )
    assert topics["disk"] is True
    assert effective({PUSH_MASTER_KEY: "x"})[0] is True


def test_hlavni_vypinac() -> None:
    stored = {PUSH_MASTER_KEY: False, "push_telegram_topic_disk": False}
    push = _push(FakePost(), stored=stored)
    assert push.decide({"kind": "disconnect", "message": "w"}) == "Telegram vypnut"
    assert push.decide({"kind": "setup", "symbol": "ES", "message": "x"}) == "Telegram vypnut"
    status = push.status()
    assert status["enabled"] is False
    # Hodnoty přepínačů se vypnutím hlavního nemění
    topics = {t["key"]: t["enabled"] for g in status["groups"] for t in g["topics"]}
    assert topics["disk"] is False and topics["ibkr_connection"] is True


def test_neznamy_druh_neodejde_a_zaloguje(caplog: pytest.LogCaptureFixture) -> None:
    post = FakePost()
    push = _push(post)
    with caplog.at_level(logging.WARNING, logger="gexlens_api.push_telegram"):
        push.handle({"kind": "novy_alert", "message": "a"})
        push.handle({"kind": "novy_alert", "message": "b"})
        push.handle({"kind": "broker", "message": "c"})
    assert post.calls == []
    assert push.decide({"kind": "novy_alert", "message": "x"}) == "neznámý druh"
    warnings = [r.getMessage() for r in caplog.records if r.levelno == logging.WARNING]
    assert len(warnings) == 2  # jednou za druh
    assert "novy_alert" in warnings[0] and "broker" in warnings[1]


def test_cteni_nastaveni_selze_bere_vychozi() -> None:
    def broken() -> dict[str, Any]:
        raise RuntimeError("DB down")

    push = TelegramPush(
        PushOptions(token="t", chat_id="42"),
        broken,
        post=FakePost(),
        clock=lambda: _at(12),
        run_in_thread=False,
    )
    assert push.decide({"kind": "disconnect", "message": "x"}) is None
    assert push.decide({"kind": "fa_validation", "message": "x"}) == "diagnostics vypnuto"
    assert push.status()["enabled"] is True


# ── Rozhodování, formát, odeslání ──────────────────────────────────


def test_format_beze_zmeny() -> None:
    text = format_message({"kind": "setup", "symbol": "ES", "message": "Nový setup LONG"})
    assert text == "🎯 GEXLens · ES\nNový setup LONG"
    assert format_message({"kind": "disk_limit", "symbol": "*", "message": "Disk"}).startswith(
        "⚠️ GEXLens\nDisk"
    )
    assert format_message({"kind": "disconnect", "message": "x"}).startswith("⚠️")
    assert format_message({"kind": "setup_degraded", "message": "x"}).startswith("⚠️")
    assert format_message({"kind": "news_anomaly", "message": "x"}).startswith("📰")
    assert format_message({"kind": "fa_validation", "message": "x"}).startswith("ℹ️")
    assert format_message({"kind": "neznamy", "message": "x"}).startswith("ℹ️")


def test_tiche_hodiny_pres_pulnoc() -> None:
    window = parse_quiet_hours("23:00-06:00")
    assert in_quiet_hours(dt.time(23, 30), window)
    assert in_quiet_hours(dt.time(2, 0), window)
    assert not in_quiet_hours(dt.time(6, 0), window)
    assert not in_quiet_hours(dt.time(12, 0), window)
    assert parse_quiet_hours("") is None and parse_quiet_hours("x") is None


def test_setup_odejde_jednou_a_uzavreni_ne() -> None:
    post = FakePost()
    push = _push(post)
    payload = {"kind": "setup", "event": "created", "symbol": "ES", "message": "LONG 7580"}
    push.handle(payload)
    push.handle(payload)  # duplicita do 10 min
    push.handle({"kind": "setup", "event": "closed", "symbol": "ES", "message": "uzavřen"})
    assert len(post.calls) == 1
    call = post.calls[0]
    assert call["url"].endswith("/bott/sendMessage")
    assert call["json"]["chat_id"] == "42"
    assert call["json"]["text"] == "🎯 GEXLens · ES\nLONG 7580"
    assert push.status()["sent_today"] == 1


def test_prah_confidence_a_prepinace() -> None:
    post = FakePost()
    # Práh i confidence setupu jsou v procentech 0–100 (#1285)
    push = _push(post, setup_min_confidence=50, stored={"push_telegram_news": False})
    assert push.decide({"kind": "setup", "symbol": "ES", "message": "x", "confidence": 40})
    assert push.decide({"kind": "setup", "symbol": "ES", "message": "x", "confidence": 60}) is None
    # Stínový setup (#1185) nejde ven; brzda účtu má vlastní přepínač
    assert push.decide(
        {"kind": "setup", "symbol": "ES", "message": "y", "confidence": 90, "tradeable": False}
    )
    assert push.decide({"kind": "risk_brake", "symbol": "ES", "message": "brzda"}) is None
    # Zděděné vypnutí kategorie news
    assert push.decide({"kind": "news_anomaly", "symbol": "ES", "message": "y"}) == (
        "news_anomaly vypnuto"
    )
    assert push.decide({"kind": "expiry_calendar", "message": "roll"}) == "expiry_calendar vypnuto"
    # info je ve výchozím stavu vypnuto, ops zapnuto
    assert push.decide({"kind": "fa_validation", "message": "z"}) == "diagnostics vypnuto"
    assert push.decide({"kind": "disconnect", "message": "w"}) is None


def test_vlastni_prepinac_vypne_jen_svuj_druh() -> None:
    push = _push(FakePost(), stored={"push_telegram_topic_competing_session": False})
    assert push.decide({"kind": "competing_session", "message": "a"}) == (
        "competing_session vypnuto"
    )
    assert push.decide({"kind": "subscription_error", "message": "b"}) is None
    assert push.decide({"kind": "connection_stall", "message": "c"}) is None


def test_tiche_hodiny_pousti_jen_provozni() -> None:
    push = _push(FakePost(), clock=_at(23, 30), stored={"push_telegram_info": True})
    assert push.decide({"kind": "setup", "symbol": "NQ", "message": "s"}) == "tiché hodiny"
    assert push.decide({"kind": "connection_stall", "symbol": "NQ", "message": "o"}) is None
    # setup_degraded byl provozní (ops) — tichými hodinami projde dál
    assert push.decide({"kind": "setup_degraded", "symbol": "NQ", "message": "d"}) is None
    # disk_low zůstává v info — i zapnutý podléhá tichým hodinám
    assert push.decide({"kind": "disk_low", "symbol": "*", "message": "l"}) == "tiché hodiny"
    # Zprávy před otevřením (#1291): aktualizace 15 min před nedělním openem je
    # ve 23:45 — výslovná výjimka, ostatní zprávy (news) tiché hodiny drží
    assert push.decide({"kind": "news_preopen", "symbol": "ES", "message": "p"}) is None
    assert push.decide({"kind": "news_anomaly", "symbol": "ES", "message": "a"}) == "tiché hodiny"


def test_vyjimku_z_tichych_hodin_maji_jen_provozni_a_predobchodni() -> None:
    exempt = {topic.key for topic in PUSH_TOPICS if topic.ignores_quiet_hours}
    ops = {topic.key for topic in PUSH_TOPICS if topic.category == "ops"}
    assert exempt == ops | {"news_preopen"}
    help_lines = KIND_TOPIC["news_preopen"].help_lines()
    assert "• Chodí i v tichých hodinách" in help_lines
    assert "• Chodí i v tichých hodinách" not in KIND_TOPIC["news_anomaly"].help_lines()


def test_denni_strop_se_resetuje_o_pulnoci() -> None:
    push = _push(FakePost(), daily_cap=1)
    assert push.decide({"kind": "setup", "symbol": "ES", "message": "a"}) is None
    assert push.decide({"kind": "setup", "symbol": "ES", "message": "b"}) == "denní strop"
    push.set_clock(_at(9, day=16))  # type: ignore[attr-defined]
    assert push.decide({"kind": "setup", "symbol": "ES", "message": "c"}) is None


def test_bez_udaju_nic_neposila_a_4xx_neopakuje(monkeypatch: pytest.MonkeyPatch) -> None:
    post = FakePost()
    empty = TelegramPush(PushOptions(), lambda: {}, post=post, run_in_thread=False)
    empty.handle({"kind": "disconnect", "message": "x"})
    assert post.calls == [] and empty.status()["configured"] is False

    monkeypatch.setattr("gexlens_api.push_telegram.time.sleep", lambda _s: None)
    bad = FakePost(status=401)
    push = _push(bad)
    push.handle({"kind": "disconnect", "message": "x"})
    assert len(bad.calls) == 1  # 4xx = konfigurace, žádné opakování
    assert push.status()["last_error"] == "HTTP 401"


def test_livehub_vola_posluchace_jen_pro_alerts() -> None:
    hub = LiveHub()
    seen: list[dict[str, Any]] = []
    hub.alert_listeners.append(seen.append)
    hub.alert_listeners.append(lambda _p: (_ for _ in ()).throw(RuntimeError("boom")))
    hub.publish("alerts", {"kind": "setup"})
    hub.publish("status", {"engine": "online"})
    assert seen == [{"kind": "setup"}]


# ── /push/status a skripty ─────────────────────────────────────────


def test_status_tvar() -> None:
    status = _push(FakePost(), stored={"push_telegram_topic_level_proximity": True}).status()
    # Bez tokenu a chat id — OpsAlert i UI dostanou jen stav a přepínače
    assert set(status) == {
        "configured",
        "quiet_hours",
        "daily_cap",
        "sent_today",
        "last_sent_at",
        "last_error",
        "enabled",
        "master",
        "groups",
    }
    assert status["enabled"] is True
    assert status["master"]["setting"] == PUSH_MASTER_KEY
    assert status["master"]["help"][1] == ""
    groups = status["groups"]
    assert [g["label"] for g in groups] == ["Setupy a burza", "Chování aplikace"]
    keys = [t["key"] for g in groups for t in g["topics"]]
    assert keys == [t.key for t in PUSH_TOPICS]  # pořadí z tabulky
    assert [t["key"] for t in groups[0]["topics"]][:2] == ["setup", "risk_brake"]
    for group in groups:
        for topic in group["topics"]:
            assert topic["setting"] == f"push_telegram_topic_{topic['key']}"
            help_lines = topic["help"]
            assert help_lines[0] and help_lines[1] == ""
            assert all(line.startswith("• ") for line in help_lines[2:])
            assert help_lines[-1].startswith("• Výchozí: ")
    by_key = {t["key"]: t for g in groups for t in g["topics"]}
    assert by_key["level_proximity"]["enabled"] is True  # uložená hodnota
    assert by_key["drift"]["enabled"] is False  # výchozí info
    assert "• Chodí i v tichých hodinách" in by_key["ibkr_connection"]["help"]
    assert (
        "• Ve zvonku: disconnect, connection_stall, degraded_start"
        in (by_key["ibkr_connection"]["help"])
    )
    assert not any(line.startswith("• Ve zvonku") for line in by_key["maintenance"]["help"])


def test_skripty_odkazuji_existujici_topic() -> None:
    """OpsAlert.ps1 volá `Send-OpsAlert … -Topic '<key>'` — překlep by tiše poslal
    Telegram mimo přepínač (fail-open). Pester v repu není, tak aspoň regex."""
    pattern = re.compile(r"-Topic\s+'(\w+)'")
    found = {
        match
        for path in (REPO / "scripts").rglob("*.ps1")
        for match in pattern.findall(path.read_text(encoding="utf-8"))
    }
    assert found, "žádný skript nepoužívá -Topic — pojistka by nic nekontrolovala"
    assert found <= {topic.key for topic in PUSH_TOPICS}


def test_release_preview_zpravy_vychozi_zapnuto() -> None:
    """#1296: upozornění před releasem = kategorie zpráv, výchozí zapnuto, tiché hodiny drží."""
    topic = KIND_TOPIC["release_preview"]
    assert (topic.key, topic.group, topic.category) == ("release_preview", "market", "news")
    assert topic.default is True and not topic.ignores_quiet_hours
    _, topics = effective({})
    assert topics["release_preview"] is True
    day = _push(FakePost(), clock=_at(13, 30))
    assert day.decide({"kind": "release_preview", "symbol": "ES", "message": "CPI"}) is None
    night = _push(FakePost(), clock=_at(23, 30))
    assert night.decide({"kind": "release_preview", "symbol": "ES", "message": "x"}) == (
        "tiché hodiny"
    )
    help_lines = topic.help_lines()
    assert help_lines[0].startswith("60 a 15 min před CPI")
    assert "• Ve zvonku: release_preview" in help_lines


# ── Fotky (F4c #1745): sendPhoto, pojistky při odeslání, viditelné selhání ──

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 32
PLAN_ALERT = {
    "kind": "option_plan_created",
    "symbol": "QQQ",
    "message": "Plán QQQ #2 ke scénáři dne #39 (PUT, 9:15 ET): hlavní put 659",
    "plan_id": 2,
    "scenario_id": 39,
}


class RoutedPost:
    """Mock httpx.post: `sendMessage` vrací 200, `sendPhoto` podle nastavení."""

    def __init__(self, photo_status: int = 200, photo_error: Exception | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._photo_status = photo_status
        self._photo_error = photo_error

    def __call__(self, url: str, **kwargs: Any) -> httpx.Response:
        self.calls.append({"url": url, **kwargs})
        if url.endswith("/sendPhoto"):
            if self._photo_error is not None:
                raise self._photo_error
            if self._photo_status != 200:
                return httpx.Response(
                    self._photo_status,
                    json={"ok": False, "description": "Bad Request: IMAGE_PROCESS_FAILED"},
                )
        return httpx.Response(200, json={"ok": True})

    def texts(self) -> list[str]:
        return [call["json"]["text"] for call in self.calls if call["url"].endswith("/sendMessage")]

    def photos(self) -> list[dict[str, Any]]:
        return [call for call in self.calls if call["url"].endswith("/sendPhoto")]


def _photo(**values: Any) -> Photo:
    fields: dict[str, Any] = {"filename": "plan-2-0915.png", "caption": "Plán QQQ #2", "png": PNG}
    return Photo(**(fields | values))


def test_prepinac_planu_opce_qqq() -> None:
    """Vlastník 16. 11. a 18. 11. (#1738: 2 A): jeden přepínač pro celý plán i živý průběh."""
    topic = KIND_TOPIC["option_plan_created"]
    assert (topic.key, topic.group, topic.category, topic.default) == (
        "option_plan",
        "market",
        "setup",
        True,
    )
    assert topic.kinds == (
        "option_plan_created",
        "option_plan_repriced",
        "option_plan_state",
        "option_plan_result",
    )
    assert KIND_TOPIC["option_plan_state"] is topic
    assert not topic.ignores_quiet_hours
    assert "• SL a R:R až při spoušti vstupu A" in topic.help_lines()


def test_fotka_jde_po_textu_multipart(caplog: pytest.LogCaptureFixture) -> None:
    post = RoutedPost()
    sources: list[dict[str, Any]] = []

    def photos(payload: dict[str, Any]) -> Photo:
        sources.append(payload)
        return _photo(caption="Plán QQQ #2 · 16. 11.\nTP1 668,27")

    push = _push(post, photos=photos)
    with caplog.at_level(logging.DEBUG):
        push.handle(dict(PLAN_ALERT))
    assert [call["url"].rsplit("/", 1)[1] for call in post.calls] == ["sendMessage", "sendPhoto"]
    (photo,) = post.photos()
    assert photo["files"] == {"photo": ("plan-2-0915.png", PNG, "image/png")}
    assert photo["data"] == {"chat_id": "42", "caption": "Plán QQQ #2 · 16. 11.\nTP1 668,27"}
    assert photo["timeout"] == 30.0 and "json" not in photo
    assert sources == [PLAN_ALERT]
    assert push.status()["sent_today"] == 2  # fotka se do stropu počítá jako zpráva
    assert "bott" not in caplog.text  # URL s tokenem („bot" + token „t") v logu není


def test_bez_fotky_jen_text() -> None:
    post = RoutedPost()
    push = _push(post, photos=lambda _payload: None)
    push.handle({"kind": "option_plan_result", "symbol": "QQQ", "message": "výsledek"})
    assert post.texts() == ["🎯 GEXLens · QQQ\nvýsledek"] and post.photos() == []


def test_fotka_rozhoduje_tiche_hodiny_pri_odeslani() -> None:
    """1 B: text ve 22:58 odejde, fotka po 3 min čekání ve 23:01 už ne."""
    post = RoutedPost()
    holder: dict[str, TelegramPush] = {}

    def photos(_payload: dict[str, Any]) -> Photo:
        holder["push"].set_clock(_at(23, 1))  # type: ignore[attr-defined]
        return _photo()

    holder["push"] = _push(post, clock=_at(22, 58), photos=photos)
    holder["push"].handle(dict(PLAN_ALERT))
    assert len(post.texts()) == 1 and post.photos() == []
    assert holder["push"].decide_photo(PLAN_ALERT, _photo()) == "tiché hodiny"


def test_fotka_prepinac_vypnuty_pred_odeslanim() -> None:
    post = RoutedPost()
    stored: dict[str, Any] = {}

    def photos(_payload: dict[str, Any]) -> Photo:
        stored["push_telegram_topic_option_plan"] = False
        return _photo()

    push = TelegramPush(
        PushOptions(token="t", chat_id="42"),
        lambda: dict(stored),
        post=post,
        clock=lambda: _at(15, 15),
        run_in_thread=False,
        photos=photos,
    )
    push.handle(dict(PLAN_ALERT))
    assert len(post.texts()) == 1 and post.photos() == []


def test_fotka_dedup_podle_jmena_snimku() -> None:
    post = RoutedPost()
    calls: list[str] = []

    def photos(payload: dict[str, Any]) -> Photo:
        calls.append(str(payload["message"]))
        return _photo()

    push = _push(post, photos=photos)
    push.handle(dict(PLAN_ALERT))
    push.handle(dict(PLAN_ALERT))  # tentýž alert: text je duplicita, na fotku se ani nečeká
    push.handle({**PLAN_ALERT, "message": "jiný text, týž snímek"})
    assert len(post.texts()) == 2 and len(post.photos()) == 1
    assert len(calls) == 2
    push.set_clock(_at(12, 11))  # type: ignore[attr-defined]
    push.handle({**PLAN_ALERT, "message": "po 11 min"})
    assert len(post.photos()) == 2  # dedup fotky platí 10 min jako u textu


def test_fotka_denni_strop() -> None:
    post = RoutedPost()
    push = _push(post, photos=lambda _payload: _photo(), daily_cap=1)
    push.handle(dict(PLAN_ALERT))
    assert len(post.texts()) == 1 and post.photos() == []
    assert push.decide_photo(PLAN_ALERT, _photo(filename="jiny.png")) == "denní strop"


def test_snimek_bez_png_je_text_s_duvodem() -> None:
    post = RoutedPost()
    failed = _photo(png=None, caption="Plán QQQ #2\nTP1 668,27", error="kreslení selhalo")
    push = _push(post, photos=lambda _payload: failed)
    push.handle(dict(PLAN_ALERT))
    assert post.photos() == []
    assert post.texts()[1] == (
        "🎯 GEXLens · QQQ\n📷 Snímek se nepodařilo poslat — kreslení selhalo\n"
        "Plán QQQ #2\nTP1 668,27"
    )


def test_odmitnuta_fotka_je_text_s_duvodem_bez_opakovani() -> None:
    post = RoutedPost(photo_status=400)
    push = _push(post, photos=lambda _payload: _photo())
    push.handle(dict(PLAN_ALERT))
    assert len(post.photos()) == 1  # 4xx se neopakuje
    assert post.texts()[1].splitlines()[1] == (
        "📷 Snímek se nepodařilo poslat — HTTP 400: Bad Request: IMAGE_PROCESS_FAILED"
    )
    assert push.last_error is None  # text o selhání odešel


def test_vypadek_site_fotky_bez_tokenu_v_textu_a_logu(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    """Text výjimky httpx nese URL s tokenem — do zprávy ani logu nesmí."""
    monkeypatch.setattr("gexlens_api.push_telegram.time.sleep", lambda _s: None)
    secret = "fake-token-123"
    url = f"https://api.telegram.org/bot{secret}/sendPhoto"
    post = RoutedPost(photo_error=httpx.ConnectError(f"spojení s {url} selhalo"))
    push = TelegramPush(
        PushOptions(token=secret, chat_id="42"),
        lambda: {},
        post=post,
        clock=lambda: _at(15, 15),
        run_in_thread=False,
        photos=lambda _payload: _photo(),
    )
    with caplog.at_level(logging.DEBUG):
        push.handle(dict(PLAN_ALERT))
    assert len(post.photos()) == 3  # retry jako u textu
    failure = post.texts()[1]
    assert "Snímek se nepodařilo poslat — ConnectError po 3 z 3 pokusů" in failure
    assert secret not in failure and secret not in caplog.text


def test_chyba_zdroje_fotky_neni_tiche_vynechani() -> None:
    post = RoutedPost()

    def photos(_payload: dict[str, Any]) -> Photo:
        raise RuntimeError("PG nedostupné")

    push = _push(post, photos=photos)
    push.handle(dict(PLAN_ALERT))
    assert post.texts()[1] == (
        "🎯 GEXLens · QQQ\n📷 Snímek se nepodařilo poslat — RuntimeError: PG nedostupné"
    )


def test_popisek_fotky_zkracen_na_limit() -> None:
    post = RoutedPost()
    push = _push(post, photos=lambda _payload: _photo(caption="x" * 2000))
    push.handle(dict(PLAN_ALERT))
    assert len(post.photos()[0]["data"]["caption"]) == 1024
