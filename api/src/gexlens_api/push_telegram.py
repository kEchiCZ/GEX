"""Push notifikace mimo prohlížeč přes Telegram bota (#1175, #1126 bod 3b, #1284).

Zvonek žije jen v otevřeném tabu; uživatel chce alerty na mobil. Rozhodnutí
15. 9. 2026: Telegram (klienta má, bot = jeden HTTPS POST, žádná knihovna).
Signal nemá bot API, ntfy/Web Push by chtěly další aplikaci nebo hosting.

Jedna fronta, dva výstupy: zdroj je TENTÝŽ kanál `alerts`, který plní
zvonek (engine i news-engine ho posílají přes `/internal/publish`, provozní
alerty API přes `AlertEngine`) — `LiveHub` zavolá posluchače, tady se
rozhodne a pošle. Žádná nová rozhodovací logika: co nezvoní, neodejde.
Zvonek na nastavení Telegramu nezávisí, dostává vždy všechno.

Pravidla:
- Hlavní vypínač `push_telegram_enabled` a přepínač per druh upozornění
  `push_telegram_topic_<key>` (#1284) v serverových nastaveních
  (Settings → Notifikace). Jediný zdroj pravdy je tabulka `PUSH_TOPICS`:
  mapování kind → přepínač, výchozí hodnoty, výjimka z tichých hodin
  a české popisky s tooltipy, které UI i `OpsAlert.ps1` čtou z `/push/status`.
- Přepínač bez vlastní uložené hodnoty dědí dřívější přepínač své kategorie
  (`push_telegram_<kategorie>`, #1175), jinak výchozí hodnotu kategorie —
  kdo měl vypnuté „Zprávy", nedostane je ani po přestavbě.
- Druh bez záznamu v tabulce neodejde (WARNING jednou za druh).
- Setup jen `event=created` a s confidence ≥ práh (env), uzavření ne.
- Tiché hodiny (env, default 23:00–06:00 Europe/Prague) — provozní přepínače
  (kategorie ops) jdou i v noci (pád enginu nepočká), z ostatních jen výslovná
  výjimka `quiet_exempt` (předobchodní zprávy, #1291); ostatní ne.
- Dedup per (kind, symbol, klíč zprávy) po 10 min, denní strop zpráv.
- Token a chat id jen z `.env`; hlavička ani log token nikdy nenesou,
  URL s tokenem se do logu nepíše (Telegram ho má v cestě).
- Odeslání běží v daemon vlákně mimo publish — WS klienti nečekají na síť.

Fotky (F4c #1745, ADR-0062 Q2b): po textu alertu se zeptá zdroj fotek
(`push_photos.AlertPhotos`), jestli k alertu patří snímek, a pošle ho `sendPhoto`
(multipart) se stejným tokenem, retry a bez URL v logu. Fotka se rozhoduje znovu
v okamžiku odeslání (vlastník 16. 11., #1738: 1 B): přepínač, tiché hodiny, dedup
podle jména snímku a denní strop, do kterého se počítá jako zpráva. Snímek, který
nejde nakreslit nebo odeslat, ohlásí text „Snímek se nepodařilo poslat — důvod“
(žádné tiché vynechání).
"""

import datetime as dt
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from gexlens_engine.compute.setups import CUMDELTA_PRINTS

logger = logging.getLogger(__name__)

TELEGRAM_URL = "https://api.telegram.org/bot{token}/sendMessage"
TELEGRAM_PHOTO_URL = "https://api.telegram.org/bot{token}/sendPhoto"
REQUEST_TIMEOUT_S = 5.0
#: Upload snímku (heatmapa až ~600 kB) potřebuje víc než text
PHOTO_TIMEOUT_S = 30.0
RETRIES = 3
DEDUP_WINDOW_S = 600.0
MESSAGE_MAX_CHARS = 900
#: Limit popisku fotky v Bot API (`sendPhoto` caption)
CAPTION_MAX_CHARS = 1024
#: Délka důvodu chyby z odpovědi Telegramu (`description`)
REASON_MAX_CHARS = 200
PHOTO_MARK = "📷"
#: Délka klíče v PG tabulce `settings` (String(64), engine storage/meta.py)
SETTING_KEY_MAX_CHARS = 64

#: Hlavní vypínač Telegramu (#1284): false = neodejde nic, přepínače zůstanou uložené
PUSH_MASTER_KEY = "push_telegram_enabled"
#: Prefix přepínačů per druh; bez `topic_` by se klíč „Nový setup" (`push_telegram_setup`)
#: kryl s dřívějším přepínačem celé kategorie setup (#1175)
TOPIC_KEY_PREFIX = "push_telegram_topic_"
#: Výchozí hodnota přepínače podle kategorie (= dřívější přepínače kategorií #1175)
CATEGORY_DEFAULTS: dict[str, bool] = {"setup": True, "ops": True, "news": True, "info": False}
#: Dřívější přepínače kategorií (#1175) — jen čtení jako záloha při dědění, zápis 422
LEGACY_CATEGORY_KEYS: dict[str, str] = {c: f"push_telegram_{c}" for c in CATEGORY_DEFAULTS}
CATEGORY_PREFIX: dict[str, str] = {"setup": "🎯", "ops": "⚠️", "news": "📰", "info": "ℹ️"}
#: Skupiny v Settings → Notifikace v pořadí vykreslení
PUSH_GROUPS: tuple[tuple[str, str], ...] = (
    ("market", "Setupy a burza"),
    ("app", "Chování aplikace"),
)

MASTER_LABEL = "Posílat notifikace na Telegram"
MASTER_HELP: tuple[str, ...] = (
    "Hlavní vypínač všech zpráv na Telegram.",
    "",
    "• Vypnuto = na Telegram neodejde nic, ani provozní výpadky a noční údržba",
    "• Zvonek v aplikaci dostává vždy všechno",
    "• Přepínače níže zůstanou uložené, jen zešednou",
    "• Výchozí: zapnuto",
)


@dataclass(frozen=True)
class PushTopic:
    """Jeden přepínač v Settings → Notifikace: druhy alertů se stejnou příčinou.

    `category` je dřívější kategorie (#1175) VŠECH jeho druhů — určuje výchozí
    hodnotu, dědění, výjimku z tichých hodin (ops) a emoji zprávy. Přepínač
    nikdy nemíchá kategorie, jinak by se někomu uložená volba převrátila.
    `bell=False`: druh posílá jen skript mimo Docker (`OpsAlert.ps1`), zvonek ho nemá.
    `quiet_exempt=True`: chodí i v tichých hodinách, i když není provozní —
    upozornění vázané na čas otevření trhu, které ráno ztrácí smysl.
    """

    key: str
    group: str
    category: str
    kinds: tuple[str, ...]
    label: str
    summary: str
    bullets: tuple[str, ...] = ()
    bell: bool = True
    quiet_exempt: bool = False

    @property
    def setting(self) -> str:
        return TOPIC_KEY_PREFIX + self.key

    @property
    def ignores_quiet_hours(self) -> bool:
        """Provozní přepínače (pád enginu nepočká) a výslovné výjimky."""
        return self.category == "ops" or self.quiet_exempt

    @property
    def default(self) -> bool:
        return CATEGORY_DEFAULTS[self.category]

    def help_lines(self) -> list[str]:
        """Tooltip po řádcích (vzor ivRankTooltip): věta, prázdný řádek, odrážky."""
        lines = [self.summary, "", *(f"• {bullet}" for bullet in self.bullets)]
        if self.ignores_quiet_hours:
            lines.append("• Chodí i v tichých hodinách")
        if self.bell:
            lines.append(f"• Ve zvonku: {', '.join(self.kinds)}")
        lines.append(f"• Výchozí: {'zapnuto' if self.default else 'vypnuto'}")
        return lines


def fallback_cumdelta_bullet(cumdelta_prints: bool) -> str:
    """Dopad fallbacku řetězu na CumΔ podle zdroje znaménka — týž obsah jako text
    alertu v enginu (`tasty/chain_fallback.fallback_alert_message`, #1588): pod
    midpointem (v5) řady stojí, pod tisky (v6, ADR-0057) běží dál."""
    if cumdelta_prints:
        return "Během fallbacku běží CumΔ a net objem dál z tisků, chybí jen rozklad objemu"
    return "Během fallbacku stojí CumΔ a net objem"


PUSH_TOPICS: tuple[PushTopic, ...] = (
    # ── Setupy a burza ───────────────────────────────────────────────
    PushTopic(
        "setup",
        "market",
        "setup",
        ("setup",),
        "Nový setup",
        "Vznikl obchodní setup LONG/SHORT se vstupem, cílem a stopem.",
        (
            "Jen vznik, uzavření setupu na Telegram nechodí",
            "Stínový setup (stop nad rozpočtem, brzda, stín v Knihovně, brána) se neposílá",
            "Zpráva nese stádium (AUTO, ZKOUŠKA s čerpáním) a řádek důkazu: ØR čistě, n, brána",
            "Bez kladné dolní meze ØR (vždy u zkoušky) řádek začíná „edge neprokázán“",
            "Práh confidence v % (0–100) z .env (GEXLENS_PUSH_SETUP_MIN_CONFIDENCE)",
        ),
    ),
    PushTopic(
        "risk_brake",
        "market",
        "setup",
        ("risk_brake",),
        "Brzda ztráty",
        "Byla dosažena denní nebo týdenní brzda ztráty.",
        (
            "Nové setupy jsou jen stínové: denní brzda do konce seance (17:00 CT), "
            "týdenní do konce obchodního týdne (neděle 17:00 CT)",
            "Jednou za seanci pro každou brzdu",
        ),
    ),
    PushTopic(
        "setup_stage",
        "market",
        "setup",
        ("setup_stage",),
        "Konec zkoušky setupu",
        "Zkouška setupu v Knihovně vyčerpala rozpočet a buňka je zpět na Auto.",
        (
            "Rozpočet: počet setupů, nebo ztráta v R (nastavuje se při zahájení zkoušky)",
            "Na Auto rozhoduje znovu brána šablon; zkoušku jde obnovit v Setupy → Knihovna",
            "Jednou na zkoušku",
        ),
    ),
    PushTopic(
        "paper",
        "market",
        "setup",
        ("paper",),
        "Paper účet",
        "Události paper účtu.",
        (
            "Zadání a úprava orderu, fill, zrušení",
            "Uzavření obchodu s výsledkem v R a $",
            "Kill switch",
        ),
    ),
    PushTopic(
        "scenario",
        "market",
        "setup",
        ("scenario_created", "scenario_result"),
        "Scénář dne",
        "Automatický scénář dne a jeho vyhodnocení.",
        (
            "Vznik scénáře před US openem (směr, cíle, termín)",
            "Ke scénáři NQ fotka: heatmapa z otevřené aplikace, když dorazí do 3 min,"
            " jinak serverový graf NQ",
            "Výsledek po termínu: verdikt, cíl 1/2, max. odchylka",
        ),
    ),
    PushTopic(
        "option_plan",
        "market",
        "setup",
        (
            "option_plan_created",
            "option_plan_repriced",
            "option_plan_state",
            "option_plan_result",
        ),
        "Plán opce QQQ",
        "Plán opce QQQ 1DTE ke scénáři dne NQ: vznik, přecenění po openu, živý průběh a výsledek.",
        (
            "Vznik v 9:15 ET s fotkou plánu: směr, vstup A, TP1/TP2 a exit v popisku",
            "SL a R:R až při spoušti vstupu A",
            "Přecenění v 9:31 ET; „ZMĚNA“, když se změní stav plánu. Fotka jen u plánu"
            " sestaveného až v 9:31",
            "Živě bez fotky: vstup A se SL, TP1/TP2 a R:R z kotace, pak TP1, TP2, SL"
            " nebo exit (nejvýš 3 zprávy za den)",
            "Výsledek po close z naměřených kotací, bez fotky",
        ),
    ),
    PushTopic(
        "news_anomaly",
        "market",
        "news",
        ("news_anomaly",),
        "Reakce trhu na zprávu",
        "Trh na shluk zpráv s významnou zprávou zareagoval nad obvyklou míru.",
        (
            "Výchylka do 5 min nad 97. percentilem denní doby i volatility poslední hodiny",
            "Významná: kalendář High/Medium, headline s důležitostí 2+ mimo earnings,"
            " kurátor na sociálních sítích",
            "Jednou pro shluk zpráv × instrument, ES a NQ zvlášť",
        ),
    ),
    PushTopic(
        "news_preopen",
        "market",
        "news",
        ("news_preopen",),
        "Zprávy před otevřením po víkendu",
        "Zásadní zprávy za zavřený trh a úrovně poslední seance před otevřením Globexu.",
        (
            "Souhrn 4 h před otevřením (v běžném týdnu 20:00), aktualizace 15 min předem"
            " jen s novou zásadní zprávou",
            "Zásadní: kalendář High/Medium, Fed, makro, geopolitika a cla s důležitostí 3,"
            " kurátor; ostatní jen počtem",
            "ES a NQ zvlášť: směr zpráv, souhrnný sklon, call/put zeď, flip, těžiště",
            "Jen když za zavřený trh vyšla aspoň jedna zásadní zpráva; denní pauza ne",
        ),
        # Aktualizace 15 min před nedělním otevřením padá na 23:45 — bez výjimky
        # by ji výchozí tiché hodiny (23:00–06:00) nikdy nepustily
        quiet_exempt=True,
    ),
    # Releasy padají do 13:30–20:00 Praha — výjimka z tichých hodin netřeba
    PushTopic(
        "release_preview",
        "market",
        "news",
        ("release_preview",),
        "Očekávaný pohyb před releasem",
        "60 a 15 min před CPI, NFP, FOMC, PPI, PCE, Retail Sales a ISM Services:"
        " typická výchylka ES a NQ a úrovně v jejím dosahu.",
        (
            "Medián–p75 výchylky za 15 min z minulých releasů, přepočtený na dnešní volatilitu",
            "Call/put zeď, flip a těžiště v dosahu p75",
            "Směr jen u jádra inflace: předem registrovaná hypotéza H1 se stavem ověřování",
            "ES a NQ zvlášť",
        ),
    ),
    PushTopic(
        "vol_concentration",
        "market",
        "news",
        ("vol_concentration",),
        "Koncentrace opčního objemu",
        "Neobvyklý objem na jednom striku expirace.",
        (
            "Aspoň 3× medián top 10 striků",
            "Put pod trhem = pojistka nebo magnet, call nad trhem = strop",
        ),
    ),
    PushTopic(
        "expiry_calendar",
        "market",
        "news",
        ("expiry_calendar",),
        "Kalendář expirací",
        "Roll futures, OPEX týden a stav po SOQ.",
        ("Každá událost jednou za den",),
    ),
    PushTopic(
        "setup_degraded",
        "market",
        "ops",
        ("setup_degraded",),
        "Setup detektor prodělává",
        "Denní sebekontrola: setupy symbolu za sledované okno prodělávají.",
        ("Doporučí vypnout nejhorší šablonu nebo upravit prahy",),
    ),
    PushTopic(
        "level_proximity",
        "market",
        "info",
        ("level_proximity",),
        "Cena u GEX úrovně",
        "Cena se blíží k flipu nebo ke zdi.",
        ("Po vystřelení úroveň 15 min mlčí", "Může chodit často"),
    ),
    PushTopic(
        "t6_candidate",
        "market",
        "info",
        ("t6_candidate",),
        "Kandidát vzorce T6",
        "Ranní konstelace premarket squeeze po výprodeji.",
        ("Vzorec se zatím jen sbírá",),
    ),
    PushTopic(
        "setup_recovered",
        "market",
        "info",
        ("setup_recovered",),
        "Setup detektor se zotavil",
        "Setupy symbolu se vrátily nad práh výkonnosti.",
        ("Pár k „Setup detektor prodělává“",),
    ),
    PushTopic(
        "drift",
        "market",
        "info",
        ("drift",),
        "Drift vzorců",
        "Vzorec zpráv nebo šablona setupu má poslední výsledky výrazně horší než dlouhodobě.",
        ("Noční kontrola, hlásí jen nové nálezy",),
    ),
    # ── Chování aplikace ─────────────────────────────────────────────
    PushTopic(
        "ibkr_connection",
        "app",
        "ops",
        ("disconnect", "connection_stall", "degraded_start"),
        "Výpadek spojení s IBKR",
        "Spojení s IBKR chybí a sběr dat stojí.",
        (
            "Přechod do výpadku (hlásí API)",
            "Opakované hlášení, dokud výpadek trvá",
            "Start instrumentu bez IBKR (z cache a tastytrade)",
        ),
    ),
    PushTopic(
        "competing_session",
        "app",
        "ops",
        ("competing_session",),
        "IBKR přihlášen jinde",
        "Stejný účet je přihlášený v mobilu nebo v Client Portalu a přetahuje market data.",
        ("Pomůže odhlásit ostatní relace", "Nejvýš jednou za hodinu"),
    ),
    PushTopic(
        "subscription_error",
        "app",
        "ops",
        ("subscription_error",),
        "IBKR odmítá market data",
        "TWS opakovaně odmítá data kontraktů (error 354).",
        (
            "Vypíše dotčené kontrakty",
            "Zkontroluj subskripce v Market Data Subscription Manager",
        ),
    ),
    PushTopic(
        "tasty_fallback",
        "app",
        "ops",
        ("spot_fallback", "chain_fallback"),
        "Přepnutí na zálohu tastytrade",
        "Zdroj dat se přepnul mezi IBKR a tastytrade.",
        (
            "Cena podkladu z tastytrade",
            "Opční řetěz z tastytrade a návrat na IBKR",
            fallback_cumdelta_bullet(CUMDELTA_PRINTS),
        ),
    ),
    PushTopic(
        "feed_backup_dead",
        "app",
        "ops",
        ("feed_backup_dead",),
        "Záloha tastytrade nefunguje",
        "Tastytrade mlčí, zatímco data z IBKR chodí.",
        ("Při výpadku IBKR by nebylo na co přepnout",),
    ),
    PushTopic(
        "tasty_grant",
        "app",
        "ops",
        ("tasty_grant_invalid",),
        "Neplatný grant tastytrade",
        "Tastytrade odmítá grant aplikace (invalid_grant) a sám se to nespraví.",
        (
            "Nutný nový grant a restart enginu",
            "Při vzniku a pak jednou denně, i při zavřeném trhu",
        ),
    ),
    PushTopic(
        "option_data",
        "app",
        "ops",
        ("greeks_stalled", "strikes_stalled", "greeks_suspect"),
        "Neúplná data opcí",
        "Část striků nemá spolehlivá data, GEX a zdi jsou neúplné.",
        (
            "TWS nedodává Greeks nebo kompletní data striků",
            "Greeks jsou podezřelé ve srovnání s tastytrade",
        ),
    ),
    PushTopic(
        "oi",
        "app",
        "ops",
        ("oi_missing", "oi_refresh_failed", "wide_oi_stale"),
        "Chybí OI",
        "Open Interest dne chybí nebo je zastaralý.",
        (
            "OI z IBKR nedorazilo nebo selhala archivace",
            "Obnova OI po publikačním okně selhala",
            "Křídla OI z tasty se po publikaci neobnovila",
        ),
    ),
    PushTopic(
        "instrument_error",
        "app",
        "ops",
        ("instrument_error",),
        "Instrument nejde spustit",
        "Instrument z watchlistu se nepodařilo spustit.",
        ("Další pokus po cooldownu",),
    ),
    PushTopic(
        "disk",
        "app",
        "ops",
        ("disk_space", "disk_limit", "scenario_disk"),
        "Dochází místo na disku",
        "Data aplikace se blíží limitu disku.",
        (
            "Volné místo pod prahem",
            "Překročený limit dat ze Settings → Engine",
            "Snímky scénářů nad 1 GB",
        ),
    ),
    # Druhy jen pro dokumentaci přepínače: skripty mimo Docker (#1279) je do API
    # nepublikují, čtou jen efektivní stav z /push/status před zastavením Dockeru
    PushTopic(
        "maintenance",
        "app",
        "ops",
        ("vhdx_compact", "deploy_rollback", "backup_nightly"),
        "Noční údržba selhala",
        "Skript mimo Docker ohlásil problém a stack může stát.",
        (
            "Po kompaktaci VHDX Docker nenaběhl, chybí kontejnery nebo se místo neuvolnilo",
            "Deploy enginu selhal a proběhl rollback",
            "Noční záloha restic selhala nebo přes 72 h chybí snapshot (T7 odpojený)",
            "Do zvonku nejde, protože API může stát; zůstane záznam v logu skriptu",
        ),
        bell=False,
    ),
    PushTopic(
        "feed_checks",
        "app",
        "info",
        ("feed_crosscheck", "feed_probe", "feed_silent"),
        "Kontrola datových toků",
        "Diagnostika zdrojů dat.",
        (
            "Křížová kontrola: IBKR mlčí, tastytrade data má",
            "Výsledek sondy IBKR a obnova subskripcí",
            "Stream tastytrade mlčel a engine ho přepojil",
        ),
    ),
    PushTopic(
        "greeks_bs_fallback",
        "app",
        "info",
        ("greeks_bs_fallback",),
        "Greeks z dopočtu",
        "Velký podíl striků jede na Greeks dopočtených modelem Black-Scholes.",
        ("Začátek a konec epizody", "Vynucená obnova nebo reconnect"),
    ),
    PushTopic(
        "bars",
        "app",
        "info",
        ("bars_stalled", "bars_recovered"),
        "Svíčky nechodí",
        "Real-time bary z TWS nechodí, přestože cena žije.",
        ("Engine obnovuje stream", "Návrat barů a doplnění díry"),
    ),
    PushTopic(
        "news_feed",
        "app",
        # Kategorie zpráv (rozhodnutí uživatele 8. 10. 2026): výchozí zapnuto, ale
        # tiché hodiny počká — zvonek bez otevřeného tabu alert neudrží a výpadek
        # Yahoo 23. 9. – 8. 10. tak zůstal dva týdny bez povšimnutí
        "news",
        ("news_feed_error", "news_feed_recovered"),
        "Feed zpráv nefunguje",
        "RSS feed zpráv selhává bez přerušení déle než hodinu (#1451).",
        (
            "Zrušená adresa, chyba serveru nebo sítě — jednou za výpadek feedu",
            "Obnova feedu s délkou výpadku",
        ),
    ),
    PushTopic(
        "option_data_recovered",
        "app",
        "info",
        ("greeks_recovered", "strikes_recovered"),
        "Data opcí zase chodí",
        "Greeks a striky se zotavily.",
        ("Pár k „Neúplná data opcí“",),
    ),
    PushTopic(
        "disk_low",
        "app",
        "info",
        ("disk_low",),
        "Málo místa pro Docker",
        "Úklid Dockeru zjistil málo místa na disku nebo příliš velký VHDX.",
        (
            "Běží po nočním deployi a v sobotu",
            "Podléhá tichým hodinám, noční hlášení po deployi proto na Telegram nedorazí",
        ),
    ),
    PushTopic(
        "diagnostics",
        "app",
        "info",
        ("fa_validation", "fa_calibration", "band_capped"),
        "Diagnostika modelu",
        "Denní technické výstupy modelu.",
        ("FA validace a kalibrace α", "Obálka striků na stropu"),
    ),
)


def _index_kinds(topics: tuple[PushTopic, ...]) -> dict[str, PushTopic]:
    """kind → přepínač. Chyba v tabulce shodí import (fail fast), ne tichý push.

    Druh ve dvou přepínačích by měl dvě protichůdné volby; neznámá skupina
    nebo kategorie by se v UI nevykreslila nebo neměla výchozí hodnotu.
    """
    groups = {key for key, _ in PUSH_GROUPS}
    seen: set[str] = set()
    index: dict[str, PushTopic] = {}
    for topic in topics:
        if topic.key in seen:
            raise ValueError(f"Přepínač {topic.key!r} je v PUSH_TOPICS dvakrát")
        seen.add(topic.key)
        if topic.group not in groups or topic.category not in CATEGORY_DEFAULTS:
            raise ValueError(f"Přepínač {topic.key!r}: neznámá skupina nebo kategorie")
        if len(topic.setting) > SETTING_KEY_MAX_CHARS:
            raise ValueError(f"Klíč {topic.setting!r} je delší než {SETTING_KEY_MAX_CHARS} znaků")
        for kind in topic.kinds:
            if kind in index:
                raise ValueError(
                    f"Druh {kind!r} je v přepínačích {index[kind].key!r} i {topic.key!r}"
                )
            index[kind] = topic
    return index


KIND_TOPIC: dict[str, PushTopic] = _index_kinds(PUSH_TOPICS)
#: Zapisovatelné klíče (PUT /settings, jen bool); dřívější kategorie mezi nimi nejsou
PUSH_SETTING_KEYS: frozenset[str] = frozenset(
    {PUSH_MASTER_KEY} | {topic.setting for topic in PUSH_TOPICS}
)


def effective(stored: dict[str, Any]) -> tuple[bool, dict[str, bool]]:
    """Efektivní stav Telegramu z uložených nastavení — čistá funkce (#1284).

    Hlavní vypínač: uložený bool, jinak zapnuto. Přepínač: vlastní klíč →
    dřívější přepínač jeho kategorie (#1175) → výchozí hodnota kategorie.
    Hodnota, která není bool, se přeskočí. Nic se nezapisuje: starý klíč
    zůstává, jak ho uživatel nechal, zápis z UI jde jen na vlastní klíč.
    """
    master = stored.get(PUSH_MASTER_KEY)
    topics: dict[str, bool] = {}
    for topic in PUSH_TOPICS:
        value = topic.default
        for key in (topic.setting, LEGACY_CATEGORY_KEYS[topic.category]):
            candidate = stored.get(key)
            if isinstance(candidate, bool):
                value = candidate
                break
        topics[topic.key] = value
    return (master if isinstance(master, bool) else True), topics


def parse_quiet_hours(spec: str) -> tuple[dt.time, dt.time] | None:
    """`HH:MM-HH:MM` v lokálním čase; prázdné/nesmyslné = bez tichých hodin."""
    try:
        start_text, end_text = spec.strip().split("-")
        start = dt.time.fromisoformat(start_text.strip())
        end = dt.time.fromisoformat(end_text.strip())
    except ValueError:
        return None
    return (start, end)


def in_quiet_hours(now_local: dt.time, window: tuple[dt.time, dt.time] | None) -> bool:
    """Okno přes půlnoc (23:00–06:00) i v rámci dne (12:00–13:00)."""
    if window is None:
        return False
    start, end = window
    if start == end:
        return False
    if start < end:
        return start <= now_local < end
    return now_local >= start or now_local < end


@dataclass(frozen=True)
class PushOptions:
    token: str = field(default="", repr=False)
    chat_id: str = field(default="", repr=False)
    quiet_hours: str = "23:00-06:00"
    daily_cap: int = 200
    setup_min_confidence: float = 0.0
    timezone: str = "Europe/Prague"

    @property
    def configured(self) -> bool:
        return bool(self.token.strip() and self.chat_id.strip())

    @classmethod
    def from_settings(cls, settings: Any) -> "PushOptions":
        return cls(
            token=str(settings.push_telegram_token or "").strip(),
            chat_id=str(settings.push_telegram_chat_id or "").strip(),
            quiet_hours=str(settings.push_quiet_hours or ""),
            daily_cap=int(settings.push_daily_cap),
            setup_min_confidence=float(settings.push_setup_min_confidence),
        )


@dataclass(frozen=True)
class Photo:
    """Snímek k alertu (F4c #1745): PNG s popiskem, nebo důvod, proč PNG není.

    `filename` je jméno souboru v Telegramu a zároveň klíč dedupu fotky. Popisek se při
    selhání pošle v textu s důvodem (vlastník 16. 11., #1738: 3 A).
    """

    filename: str
    caption: str
    png: bytes | None = field(default=None, repr=False)
    error: str | None = None


#: Zdroj fotek: k alertu vrátí snímek, nebo None (k alertu snímek nepatří). Smí blokovat
#: (čekání na heatmapu z aplikace), běží ve vlákně odeslání.
PhotoSource = Callable[[dict[str, Any]], Photo | None]


def _head(payload: dict[str, Any]) -> str:
    kind = str(payload.get("kind", "alert"))
    symbol = str(payload.get("symbol") or "").strip()
    topic = KIND_TOPIC.get(kind)
    prefix = CATEGORY_PREFIX[topic.category] if topic is not None else "ℹ️"
    head = f"{prefix} GEXLens"
    if symbol and symbol != "*":
        head += f" · {symbol}"
    return head


def format_message(payload: dict[str, Any]) -> str:
    kind = str(payload.get("kind", "alert"))
    text = str(payload.get("message") or "").strip()
    head = _head(payload)
    body = f"{head}\n{text}" if text else f"{head}\n{kind}"
    return body[:MESSAGE_MAX_CHARS]


def photo_failure_message(payload: dict[str, Any], photo: Photo, reason: str) -> str:
    """Text místo snímku: důvod hned pod hlavičkou (zkrácení ho neusekne), pak popisek."""
    lines = [_head(payload), f"{PHOTO_MARK} Snímek se nepodařilo poslat — {reason}"]
    if photo.caption:
        lines.append(photo.caption)
    return "\n".join(lines)[:MESSAGE_MAX_CHARS]


def _rejection(response: httpx.Response) -> str:
    """Důvod odmítnutí z odpovědi Bot API (`description`); token v ní není."""
    try:
        body = response.json()
    except ValueError:
        body = None
    description = body.get("description") if isinstance(body, dict) else None
    reason = f"HTTP {response.status_code}"
    if description:
        reason += f": {str(description)[:REASON_MAX_CHARS]}"
    return reason


class TelegramPush:
    """Rozhodne, jestli alert odejde na Telegram, a pošle ho (mimo publish vlákno)."""

    def __init__(
        self,
        options: PushOptions,
        settings_reader: Callable[[], dict[str, Any]],
        *,
        post: Callable[..., httpx.Response] | None = None,
        clock: Callable[[], float] = time.time,
        run_in_thread: bool = True,
        photos: PhotoSource | None = None,
    ) -> None:
        self._options = options
        self._settings_reader = settings_reader
        self._post = post
        self._clock = clock
        self._run_in_thread = run_in_thread
        self._photos = photos
        self._quiet = parse_quiet_hours(options.quiet_hours)
        self._tz = ZoneInfo(options.timezone)
        self._lock = threading.Lock()
        self._recent: dict[tuple[str, str, str], float] = {}
        self._day: dt.date | None = None
        self._sent_today = 0
        self._unknown_kinds: set[str] = set()
        self.last_error: str | None = None
        self.last_sent_at: float | None = None

    # ── stav pro /push/status ─────────────────────────────────────
    def status(self) -> dict[str, Any]:
        """Stav bota + efektivní přepínače s popisky pro Settings a OpsAlert.

        Bez tokenu a chat id. Nastavení se čte mimo zámek — o ten se `decide`
        dělí při dedupu a DB dotaz by ho zbytečně držel.
        """
        master, topics = effective(self._read_settings())
        with self._lock:
            sent_today = self._sent_today if self._day == self._today() else 0
            last_sent_at = self.last_sent_at
            last_error = self.last_error
        return {
            "configured": self._options.configured,
            "quiet_hours": self._options.quiet_hours,
            "daily_cap": self._options.daily_cap,
            "sent_today": sent_today,
            "last_sent_at": last_sent_at,
            "last_error": last_error,
            "enabled": master,
            "master": {
                "setting": PUSH_MASTER_KEY,
                "label": MASTER_LABEL,
                "help": list(MASTER_HELP),
            },
            "groups": [
                {
                    "key": group_key,
                    "label": group_label,
                    "topics": [
                        {
                            "key": topic.key,
                            "setting": topic.setting,
                            "label": topic.label,
                            "help": topic.help_lines(),
                            "enabled": topics[topic.key],
                        }
                        for topic in PUSH_TOPICS
                        if topic.group == group_key
                    ],
                }
                for group_key, group_label in PUSH_GROUPS
            ],
        }

    def _today(self) -> dt.date:
        return dt.datetime.fromtimestamp(self._clock(), self._tz).date()

    def _read_settings(self) -> dict[str, Any]:
        try:
            return self._settings_reader()
        except Exception:  # noqa: BLE001 — DB výpadek nesmí shodit publish
            logger.exception("Push: čtení nastavení selhalo — beru výchozí hodnoty")
            return {}

    # ── rozhodnutí ────────────────────────────────────────────────
    def decide(self, payload: dict[str, Any]) -> str | None:
        """Vrátí důvod, proč alert NEODEJDE, nebo None (odejde). Čisté rozhodnutí."""
        if not self._options.configured:
            return "bez tokenu/chat id"
        kind = str(payload.get("kind") or "")
        if not kind:
            return "bez kind"
        topic = KIND_TOPIC.get(kind)
        if topic is None:
            # Nový alert bez přepínače: zvonek ho má, Telegram ne, dokud se
            # nezařadí do PUSH_TOPICS — WARNING jednou, ať se na to přijde
            if kind not in self._unknown_kinds:
                self._unknown_kinds.add(kind)
                logger.warning(
                    "Push: druh %r nemá přepínač v PUSH_TOPICS — na Telegram neodejde", kind
                )
            return "neznámý druh"
        if kind == "setup":
            if payload.get("event") not in (None, "created"):
                return "setup: jen vznik"
            # Stínový setup (#1185: stop nad rozpočtem, brzda, brána) push nedostane
            if payload.get("tradeable") is False:
                return "setup: neobchodovatelný (stín)"
            confidence = payload.get("confidence")
            if (
                isinstance(confidence, int | float)
                and float(confidence) < self._options.setup_min_confidence
            ):
                return f"setup: confidence {confidence} < práh"
        key = (kind, str(payload.get("symbol") or ""), str(payload.get("message") or "")[:80])
        return self._admit(topic, key)

    def decide_photo(self, payload: dict[str, Any], photo: Photo) -> str | None:
        """Fotka se rozhoduje znovu v okamžiku odeslání (vlastník 16. 11., #1738: 1 B).

        Přepínač druhu, tiché hodiny, dedup podle jména snímku a denní strop jako u textu;
        fotka se do stropu počítá jako zpráva. None = odejde.
        """
        if not self._options.configured:
            return "bez tokenu/chat id"
        kind = str(payload.get("kind") or "")
        topic = KIND_TOPIC.get(kind)
        if topic is None:
            return "neznámý druh"
        key = (kind, str(payload.get("symbol") or ""), f"{PHOTO_MARK} {photo.filename}")
        return self._admit(topic, key)

    def _admit(self, topic: PushTopic, key: tuple[str, str, str]) -> str | None:
        """Přepínače, tiché hodiny, dedup a denní strop; při průchodu rezervuje místo."""
        master, topics = effective(self._read_settings())
        if not master:
            return "Telegram vypnut"
        if not topics[topic.key]:
            return f"{topic.key} vypnuto"
        now = self._clock()
        local = dt.datetime.fromtimestamp(now, self._tz)
        if not topic.ignores_quiet_hours and in_quiet_hours(local.time(), self._quiet):
            return "tiché hodiny"
        with self._lock:
            last = self._recent.get(key)
            if last is not None and now - last < DEDUP_WINDOW_S:
                return "duplicita do 10 min"
            today = local.date()
            if self._day != today:
                self._day = today
                self._sent_today = 0
            if self._options.daily_cap > 0 and self._sent_today >= self._options.daily_cap:
                return "denní strop"
            # Rezervace: počítá se hned, ať souběžné alerty strop nepřekročí
            self._recent[key] = now
            self._sent_today += 1
            if len(self._recent) > 500:
                cutoff = now - DEDUP_WINDOW_S
                self._recent = {k: v for k, v in self._recent.items() if v >= cutoff}
        return None

    # ── odeslání ──────────────────────────────────────────────────
    def handle(self, payload: dict[str, Any]) -> None:
        """Posluchač `LiveHub` (kanál alerts): rozhodne synchronně, pošle mimo vlákno."""
        reason = self.decide(payload)
        if reason is not None:
            logger.debug("Push přeskočen (%s): %s", reason, payload.get("kind"))
            return
        text = format_message(payload)
        if self._run_in_thread:
            threading.Thread(target=self._deliver, args=(text, payload), daemon=True).start()
        else:
            self._deliver(text, payload)

    def _deliver(self, text: str, payload: dict[str, Any]) -> None:
        """Text alertu, pak snímek, patří-li k němu (ve vlákně odeslání)."""
        self._send(text)
        if self._photos is not None:
            self._deliver_photo(payload)

    def _deliver_photo(self, payload: dict[str, Any]) -> None:
        kind = str(payload.get("kind") or "")
        assert self._photos is not None
        try:
            photo = self._photos(payload)
        except Exception as exc:  # noqa: BLE001 — chyba zdroje fotky nesmí zůstat tichá
            logger.exception("Push: snímek k alertu %s se nepodařilo připravit", kind)
            photo = Photo(filename=f"{kind}.png", caption="", error=f"{type(exc).__name__}: {exc}")
        if photo is None:
            return
        reason = self.decide_photo(payload, photo)
        if reason is not None:
            logger.debug("Push snímku přeskočen (%s): %s", reason, photo.filename)
            return
        if photo.png is None:
            error: str | None = photo.error or "snímek chybí"
        else:
            error = self._send_photo(photo)
        if error is not None:
            logger.warning("Push: snímek %s se nepodařilo poslat — %s", photo.filename, error)
            self._send(photo_failure_message(payload, photo, error))

    def _send(self, text: str) -> bool:
        body = {"chat_id": self._options.chat_id, "text": text, "disable_web_page_preview": True}
        url = TELEGRAM_URL.format(token=self._options.token)
        return self._request(url, timeout=REQUEST_TIMEOUT_S, json=body) is None

    def _send_photo(self, photo: Photo) -> str | None:
        """`sendPhoto` multipart; None = odesláno, jinak důvod bez URL a tokenu."""
        assert photo.png is not None
        data = {"chat_id": self._options.chat_id, "caption": photo.caption[:CAPTION_MAX_CHARS]}
        files = {"photo": (photo.filename, photo.png, "image/png")}
        url = TELEGRAM_PHOTO_URL.format(token=self._options.token)
        return self._request(url, timeout=PHOTO_TIMEOUT_S, data=data, files=files)

    def _request(self, url: str, **kwargs: Any) -> str | None:
        """POST na Bot API s opakováním; None = 200, jinak důvod (bez URL — nese token)."""
        post = self._post or httpx.post
        reason = "neodesláno"
        for attempt in range(1, RETRIES + 1):
            try:
                response = post(url, **kwargs)
            except httpx.HTTPError as exc:
                # Text výjimky httpx může nést URL s tokenem — dál jde jen typ
                reason = f"{type(exc).__name__} po {attempt} z {RETRIES} pokusů"
                self.last_error = type(exc).__name__
                logger.warning(
                    "Push Telegram pokus %d/%d: %s", attempt, RETRIES, type(exc).__name__
                )
                if attempt < RETRIES:
                    time.sleep(min(2.0 * attempt, 5.0))
                continue
            if response.status_code == 200:
                with self._lock:
                    self.last_sent_at = self._clock()
                    self.last_error = None
                return None
            # 4xx = chyba konfigurace nebo obsahu (token, chat id, PNG) — opakovat nemá smysl
            reason = _rejection(response)
            self.last_error = f"HTTP {response.status_code}"
            logger.error(
                "Push Telegram odmítnut: HTTP %d %.200s", response.status_code, response.text
            )
            if 400 <= response.status_code < 500:
                return reason
            if attempt < RETRIES:
                time.sleep(min(2.0 * attempt, 5.0))
        return reason
