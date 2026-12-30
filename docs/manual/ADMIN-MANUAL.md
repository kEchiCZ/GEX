# GEXLens — Manuál pro správce a vývojáře

*Verze 1.11 · říjen 2026 · interní dokumentace — není dostupná v aplikaci*

Technický popis architektury, provozu, konfigurace a vývoje aplikace GEXLens. Uživatelská příručka: `UZIVATELSKY-MANUAL.md`. Zdroj pravdy funkčních požadavků: [`docs/SPEC.md`](../SPEC.md) (v2.0); architektonická rozhodnutí v [`docs/adr/`](../adr/).

---

## Obsah

1. [Architektura](#1-architektura)
2. [Struktura repozitáře](#2-struktura-repozitáře)
3. [Provoz (docker compose)](#3-provoz-docker-compose)
4. [Konfigurace — kompletní reference](#4-konfigurace--kompletní-reference)
5. [Engine — datová pipeline](#5-engine--datová-pipeline)
6. [Datové formáty a persistence](#6-datové-formáty-a-persistence)
7. [API reference](#7-api-reference)
8. [Frontend](#8-frontend)
9. [Vývojové prostředí](#9-vývojové-prostředí)
10. [Testy a CI](#10-testy-a-ci)
11. [Známé limity účtu a otevřené body](#11-známé-limity-účtu-a-otevřené-body)
12. [Diagnostika a údržba](#12-diagnostika-a-údržba)
13. [Zprovoznění od nuly — IBKR účet, TWS/Gateway](#13-zprovoznění-od-nuly--ibkr-účet-twsgateway)
14. [Bezpečnost a nasazení na server](#14-bezpečnost-a-nasazení-na-server)

---

## 1. Architektura

```
┌────────────────────────────────────────────────────────┐
│ TWS / IB Gateway (host, port 7496/7497)                │
└──────────────┬─────────────────────────────────────────┘
               │ ib_async (jediné socket spojení)
┌──────────────▼─────────────────────────────────────────┐
│ ENGINE (kontejner, python -m gexlens_engine)           │
│  ConnectionManager · ChainDiscovery · Scheduler        │
│  ComputeEngine · Writers · Jobs · tasty (DXLink)       │
└───────┬──────────────────────────┬─────────────────────┘
        │ Parquet (./data volume)  │ PostgreSQL (kontejner)
        │                          │
        │      HTTP push /internal/* (status, kanály)
┌───────▼──────────────────────────▼─────────────────────┐
│ API (kontejner, FastAPI :8000)                         │
│  REST + WebSocket /ws/live + interní ingest            │
└──────────────┬─────────────────────────────────────────┘
┌──────────────▼─────────────────────────────────────────┐
│ FRONTEND (kontejner, nginx :8080, React SPA)           │
└────────────────────────────────────────────────────────┘
```

Klíčové vlastnosti:

- **Engine a API jsou oddělené procesy.** Engine počítá a zapisuje; API jen čte storage a přeposílá live push z enginu (interní HTTP ingest → StatusStore + LiveHub → WebSocket klientům).
- **Vše lokální** — API CORS povoluje jen `localhost`/`127.0.0.1`; žádná telemetrie.
- Engine se z kontejneru připojuje na TWS na hostiteli přes `host.docker.internal`.

## 2. Struktura repozitáře

```
GEX/
├─ engine/                  Python 3.12 balík gexlens_engine
│  └─ src/gexlens_engine/
│     ├─ config.py          Pydantic Settings (.env, GEXLENS_*)
│     ├─ ibkr/              connection, discovery, scheduler,
│     │                     underlying (bary+pacing), mock (pro testy)
│     ├─ compute/           gex, levels, heatmap, walls, cumdelta, profile
│     ├─ storage/           parquet_store, oi_archive, retention, meta
│     ├─ adapters.py        produkční ib_async adaptéry + HttpPublisher
│     ├─ runtime.py         EngineRuntime — minutový cyklus (testovatelný)
│     └─ __main__.py        vstupní bod: discovery→archiv→smyčka
├─ api/                     Python balík gexlens_api (FastAPI)
│  └─ src/gexlens_api/      main (routy+WS), data, heatmap (vektorizace),
│                           live (hub), status, crud, alerts, meta_repo
├─ frontend/                React + TypeScript + Vite
│  └─ src/                  components/, heatmap/, replay/, panels/,
│                           profile/, annotations/, state/, api/
├─ docs/                    SPEC.md, adr/, manual/
├─ docker/                  Dockerfiles + nginx.conf
├─ compose.yml              celý stack
├─ scripts/                 bootstrap, start skript pro plochu
└─ Makefile                 test / run / run-api / run-frontend / run-engine
```

Pravidla vývoje jsou v [`CLAUDE.md`](../../CLAUDE.md): práce po GitHub issues, golden testy výpočtů, IBKR se v CI nikdy nevolá živě (mock vrstva `engine/ibkr/mock.py`), komentáře česky / identifikátory anglicky.

## 3. Provoz (docker compose)

```powershell
docker compose up -d --build     # start / rebuild
docker compose ps                # stav služeb
docker compose logs -f engine    # živé logy enginu
docker compose stop              # zastavení (data zůstávají)
docker compose down              # odstranění kontejnerů (volume pgdata zůstává)
```

| Služba | Port (host) | Poznámka |
|---|---|---|
| frontend | **8080** | nginx, SPA + `/manual/` wiki |
| api | **8010** (kontejner 8000) | FastAPI, OpenAPI na `/docs`; loopback jen pro nástroje na hostiteli, prohlížeč jde přes nginx |
| postgres | **55432** | ⚠️ záměrně ne 5432/5433 — na vývojovém PC běží nativní PostgreSQL na obou |
| engine | — | bez portu; TWS přes `host.docker.internal:7496` |
| ops | — | krátkodobý kontejner noční zálohy restic (#1804, kap. 14 „Noční záloha restic“) a snímku teď pro synchronizaci (F19b #2067, kap. 14 „Snímek teď z požadavku“): profil `ops`, `docker compose up` ho nespouští, pouští ho úloha hostitele přes `docker compose run --rm` (jména `gex-ops-nightly` a `gex-ops-snapshot`); bez `build:`, `cpus: 1.0`. Repo serveru: na serveru `/repo` z `compose.server.yml`, z PC sftp s `compose.peer-sftp.yml` (F19a #1851, kap. 14 „Repo serveru a sftp z PC“) |

### Nasazení, pin revize image a návrat (#1393, ADR-0047 bod 1)

- **Kdy:** po merge do `main` jen v pauze Globexu (16:00–17:00 CT = 23:00–24:00 SELČ i SEČ; když
  mají USA letní čas a Evropa ne — od 2. neděle v březnu do poslední neděle v březnu a od poslední
  neděle v říjnu do 1. neděle v listopadu — 22:00–23:00 SEČ; `scripts/lib/GlobexClock.ps1`),
  mimo ni jen s výslovným svolením vlastníka a vždy po dotazu (AGENTS.md, rozhodnutí 3b v #1385). Na produkčním daemonu
  se nebuildí; image staví CI (kap. 9).
- **Revize image:** compose bere `ghcr.io/kechicz/gex-python` a `gex-frontend` s tagem
  `${GEXLENS_<SLUŽBA>_TAG:-${GEXLENS_IMAGE_TAG:-latest}}`. Bez proměnných běží `latest`
  (aktuální main). Tagy `sha-<7>` staví workflow *Images* pro každý merge, který mění kód.
  Služby: `GEXLENS_ENGINE_TAG`, `GEXLENS_API_TAG`, `GEXLENS_NEWS_TAG`, `GEXLENS_FRONTEND_TAG`.
- **Architektury (#1798, ADR-0063):** tagy `latest` a `sha-<7>` od #1798 ukazují na index pro
  `linux/amd64` (PC) i `linux/arm64` (server Oracle A1); `docker compose pull` si na každém stroji
  vezme svou architekturu sám, takže deploy skript i návrat pinem jsou na obou strojích stejné.
  Tagy z doby před #1798 mají jen amd64 — na serveru nepoběží. Které architektury tag má:
  `docker buildx imagetools inspect ghcr.io/kechicz/gex-python:sha-<rev>` (řádky `Platform:`).
- **Návrat celé aplikace jedním krokem:** do `.env` (končí-li newline) `GEXLENS_IMAGE_TAG=sha-<rev>`,
  pak `docker compose pull engine api news-engine frontend; docker compose up -d --no-deps engine api news-engine frontend`
  (výčet služeb, aby se nestáhl a nerestartoval `postgres`). Jen jedna služba: `GEXLENS_ENGINE_TAG=sha-<rev>`,
  `docker compose pull engine` a `docker compose up -d --no-deps engine`. Zpět na aktuální main = řádek
  z `.env` odebrat a znovu `pull` + `up -d` týchž služeb. Digest (`sha-<rev>@sha256:…`) jde jen do
  proměnné jedné služby — `gex-python` a `gex-frontend` mají různé digesty. Pinuje se digest
  indexu (řádek `Digest:` z `imagetools inspect`), ne digest jedné architektury — ten by na druhém
  stroji nešel.
- **`deploy-engine-offhours.ps1`** (PC i server, `-Server`; #1807) nasazuje **všechny služby**:
  engine (kontrola zdraví, při pádu návrat na zálohu `gex-python:pre-600`), pak API, news-engine
  a frontend, vše s `--no-deps` (Postgres ani IB Gateway serveru se nedotkne). `ops` se nenasazuje
  zvlášť: noční záloha i služba snímku serveru (F19b #2067) ho pouštějí v image běžícího API,
  takže jeho revize je revize API.
  - **`-Tag`:** bez něj HEAD main (`latest`, čeká na image z CI); `-Tag sha-<7>` nasadí přesnou
    revizi z GHCR, také **návrat** na revizi, která běžela před nasazením (zjistíš ji z `docker inspect`
    nebo z výpisu skriptu). Tag platí jen pro volání compose tohoto běhu (okno pwsh ani `.env`
    pin nedostanou). `start-prod.ps1` a `restore.sh` pouštějí `compose up` bez tagu, proto
    **trvalý** návrat zůstává pin v `.env` (výše). Návrat na revizi starší než #1807 nechá
    v `versions/frontend.json` novější revizi (starý image frontendu ji nepřepíše); co běží,
    rozhoduje výpis z `docker inspect`.
  - **Pojistka pinu:** při pinu v `.env` nebo v prostředí (`GEXLENS_IMAGE_TAG`, `_ENGINE_`, `_API_`,
    `_NEWS_`, `_FRONTEND_TAG`) skončí chybou, než cokoli restartuje — compose by jinak spustil
    pinovanou revizi.
  - **Ověření (#1807):** na konci vypíše pro každou službu revizi, čas startu a image kontejneru
    z `docker inspect` a porovná je s image cílového tagu. Neshoda = varování a kód 1 (engine běží
    dál); `versions` z `/instance` jen vypíše. HTTP 200 nestačí (AGENTS.md).
  - **Po `git pull`, který změní skript nebo `scripts/lib/`,** se skript spustí znovu v nové
    verzi (#1968): pull uvnitř běžícího skriptu kód v paměti nezmění. Selhaný `git pull --ff-only`
    nasazení zastaví (dřív skript pokračoval na staré HEAD).

  `start-prod.ps1 -Build` (nouzový lokální build) při pinu postaví HEAD pod pinovaný tag — před ním
  pin zruš.
- **PC v prohlížení na verzi serveru** (#2006): úloha GEXLens update-pc (kap. 13.6) na požadavek
  `update_pc` srovná revizi všech služeb PC s revizí, kterou hlásí server. Používá tytéž funkce
  `scripts/lib/Deploy.ps1`: tag jen pro volání compose, pojistku pinu a ověření z `docker inspect`.
  Kontrolu zdraví, návrat enginu ani bránu pauzy Globexu nemá, protože v prohlížení engine nesbírá.
- **Zastavení enginu** při `up -d` (nasazení, návrat, změna compose) trvá od #1849 déle: na SIGTERM
  engine dopíše rozběhnutou minutu a recordery a teprve pak skončí, compose na něj čeká nejvýš
  `stop_grace_period` 120 s (kap. 5, Řádné zastavení). V pauze Globexu je cyklus krátký;
  uprostřed seance zastavení trvá až ~90 s. Image bez obsluhy SIGTERM (návrat pinem pod #1849)
  skončí hned, protože kontejner enginu běží s `init: true`. Do #1849 byl Python PID 1, SIGTERM
  ignoroval a Docker ho po 10 s zabil SIGKILL.
- **Ověření po nasazení nebo návratu** (ne HTTP 200):
  `docker inspect --format '{{.Name}} {{.Config.Image}} {{index .Config.Labels "org.opencontainers.image.revision"}} {{.State.StartedAt}}' gex-engine-1 gex-api-1 gex-news-engine-1 gex-frontend-1`
  — revize musí odpovídat zamýšlenému commitu a čas startu nasazení.

Data: Parquet v `./data` (bind mount, sdílené engine↔API), PostgreSQL ve volume `pgdata`. Zálohovat stačí `./data` + `pg_dump` (hlavně tabulku `oi_eod`, která se nikdy nemaže); obojí naráz bere úplná záloha jedním balíčkem (kap. 6, #1799).

### Provozní detaily kontejnerů

- Kontejnery běží pod **UID 10001** (`docker/entrypoint.sh`) — bind-mount
  adresáře musí být zapisovatelné pro tento UID.
- **nginx frontendu proxuje `/api`** na službu API — port API se ven
  nepublikuje. Adresa služby `api` se **resolvuje za běhu** přes Docker DNS
  (`resolver 127.0.0.11 valid=10s` + proměnná v `proxy_pass`, #993, v1.3):
  se statickým `proxy_pass http://api:8000/` si nginx IP vyřešil jednou při
  startu a po restartu Docker Desktop, kdy api dostal jinou adresu, vracel
  502 na všechno (REST i WS), dokud se frontend ručně nerestartoval. Nově se
  proxy zotaví do ~10 s bez zásahu. S proměnnou nefunguje odříznutí prefixu
  koncovým lomítkem, proto je v konfiguraci `rewrite ^/api/(.*)$ /$1 break`.
- **Cache hlavičky** (#858): `index.html`, `/manual/` a SPA fallback jdou
  s `Cache-Control: no-cache`, hashované `/assets/` jako `immutable`. Do té
  doby si prohlížeč sám určoval, jak dlouho `index.html` podrží, a zastaralá
  kopie držela uživatele na starém bundlu i po deployi — hard reload
  (Ctrl+Shift+R) je od té doby jen záchranná brzda, ne standardní krok.
- **`scripts/` je v image enginu** (#960, `COPY` až za `uv sync`, aby
  úprava skriptu neshazovala cache vrstvy se závislostmi) — dokumentované
  kroky po nasazení (`docker compose exec engine python scripts/…`) fungují
  bez `docker cp`.
- **Start skripty ukazují skutečný výstup dockeru** (#975): `start-prod.ps1`
  i `start-dev.ps1` pouští docker přes sdílený `scripts/_docker.ps1` —
  výstup teče živě a při selhání se k chybě přiloží posledních 25 řádků;
  preflight rozliší „docker není v PATH" od „démon neběží". Dřív každé
  selhání skončilo domněnkou „běží Docker Desktop?".
- Shellové skripty mají v `.gitattributes` vynucené `eol=lf` — checkout na
  Windows je nesmí konvertovat na CRLF (kontejner by je nespustil.)
- **Zaručený exit enginu** (#779, v1.2): fatální výjimka v `main()` končí
  okamžitým `os._exit(1)` — kontejner spadne a `restart: unless-stopped` ho
  zvedne. Dřív po pádu zůstal zombie proces (kontejner „Up", mrtvý engine);
  při podezření na viselce: `docker kill -s USR1 gex-engine-1` vypíše
  zásobníky všech vláken (#771).
- **Broker news pásky** (#734, v1.2): kořeny se změřeným Error 200
  (`BRFUPDN`, `DJ` — `DEAD_TAPES` v `ibkr/newsticks.py`) se přeskakují;
  Dow Jones broad tape neexistuje v žádné variantě, reálně tečou BRFG a DJNL.
- **Vyhodnocení shadow porovnání**: `scripts/feed_comparison_report.py`
  `[--days N] [--symbol ES] [--sessions 2026-08-14,...]` — agregace v DB,
  rozpad per podklad, filtr čistých seancí (vstup prahů #614). **Surová
  historie do 22. 8. je od 1. 9. zhuštěná** do `feed_comparison_daily`
  (#965, varianta B): 25,7 M řádků / 2,5 GB = 79 % databáze se zálohovalo
  při každém dumpu. Percentily nejsou skládatelné, proto tabulka nese dvě
  úrovně — denní řádky (`session_date`) a **celkové řádky spočítané ze
  surových dat** (`session_date IS NULL`), takže čísla citovaná v #614, #616
  a #517 A zůstávají ověřitelná; nový řez (jiné okno, jiná podmnožina seancí)
  už nejde. Postup `scripts/feed_comparison_compact.py --build` → `--verify`
  → `--drop` (drop odmítne, když ověření neprojde). Databáze 3 169 → 653 MB;
  živý crosscheck na tabulce nezávisí (počítá se z `compare_minute`).

---

## 4. Konfigurace — kompletní reference

Zdroj: proměnné prostředí `GEXLENS_*` a `.env` (viz `.env.example`). Validuje se při startu — nevalidní hodnota = engine odmítne nastartovat se srozumitelnou chybou.

| Proměnná | Default | Význam |
|---|---|---|
| `GEXLENS_IBKR_HOST` | 127.0.0.1 | V compose přepsáno na `host.docker.internal`. Adresu IBKR (host, port, clientId) přebíjí soubor stroje `data/local/instance_settings.json`, do kterého zapisují Settings; `.env` platí jen pro klíč, který v souboru chybí (kap. 5 Role stroje, #1848) |
| `GEXLENS_IBKR_PORT` | 7496 | 7496 live / 7497 paper (TWS); 4001/4002 (Gateway) |
| `GEXLENS_IBKR_CLIENT_ID` | 1 | |
| `GEXLENS_MARKET_DATA_TYPE` | 1 | 1=live; delayed engine odmítá |
| `GEXLENS_CONNECT_TIMEOUT_S` | 10 | |
| `GEXLENS_RECONNECT_BACKOFF_BASE_S` / `_MAX_S` | 2 / 60 | Exponenciální reconnect |
| `GEXLENS_HEARTBEAT_INTERVAL_S` / `_TIMEOUT_S` | 30 / 15 | Heartbeat spojení; agresivnější hodnoty vedly k falešným reconnectům během sweep dávek |
| `GEXLENS_RECONNECT_STALL_ALERT_S` | 300 | Watchdog reconnectu (#770): po tolika sekundách bez spojení alert `connection_stall` do zvonečku, pak eskalací (#1317, `stall_alert_stage`: 1×, 3× a 12× prahu, dál à 48× — při 300 s tedy 5 min, 15 min, 1 h, à 4 h), s textem podle zálohy tastytrade (`spot_source = tasty` aspoň u jednoho instrumentu → „data jedou ze zálohy“, jinak „sběr dat stojí“) a zprávou „IBKR spojení je zpět“ po obnovení — jen při otevřeném trhu, jinak log (#1307); `/status.connection_offline_for_s` nese délku výpadku (klíč chybí, když spojení drží) |
| `GEXLENS_SYMBOLS` | ES | Základní sada futures podkladů (čárkami); watchlist z DB se přidává za běhu (ADR-0003) |
| `GEXLENS_MAX_INSTRUMENTS` | 3 | Strop souběžných instrumentů (rozpočet market data lines) |
| `GEXLENS_FRONT_ROLL_DAYS` | 8 | Roll front kontraktu (#1189, ADR-0039): kontrakt je front, dokud má do expirace VÍC než N dní (CME roll date = 8 d před expirací). Platí pro IBKR pipeline, tasty streamer i IV rank. 0 = původní chování (nejbližší nepropadlý kontrakt). Discovery cache front kontrakt po rollu zahodí. Den pravidla je UTC. IBKR ho vyhodnotí při založení pipeline (roll v settle, restart). Tasty vybírá svůj front future (`/ESH27:XCME`) svým pravidlem ze svého API ve stejném okamžiku, tedy při každé nové IBKR pipeline, a bez běžící pipeline při změně dne UTC (#1991). Když se expirace front kontraktu IBKR a tasty liší, log enginu jednou varuje „Front future ES: IBKR expirace …, tasty …“. Snížení hodnoty v týdnu rollu vrátí pipeline na starší kontrakt: záznam denního setupu symbolu potom stojí s důvodem a sám se nerozjede (kap. 5 „Denní setup „Slabý závěr““, „Když záznam stojí“). |
| `GEXLENS_WATCHLIST_POLL_CYCLES` | 5 | Watchlist + runtime nastavení (strike_range_points) se čtou z DB každý k-tý cyklus |
| `GEXLENS_OI_ARCHIVE_EXPIRIES` | 5 | Ranní OI archiv pokrývá N nejbližších expirací (základ ΔOI vs. včera) |
| `GEXLENS_SWEEP_NEXT_EXPIRY` | true | Sekundární sweep následující expirace (positioning příští seance) |
| `GEXLENS_NEXT_EXPIRY_SWEEP_EVERY` | 3 | Kadence sekundárního sweepu (každá k-tá minuta) |
| `GEXLENS_STRIKE_RANGE_POINTS` | 200 | Výchozí denní obálka spot ± X (ADR-0002); pipeline založená uprostřed seance obálku naváže z partic seance (#1849, kap. 5 Řádné zastavení a navázání); od mechaniky v6 začne aktivní řetěz po rollu v settle v obálce rozšířené o striky sekundáru (ADR-0057 doplněk 20. 10.) |
| `GEXLENS_STRIKE_RANGE_EXPAND_THRESHOLD` | 0.25 | Rozšíření při přiblížení k okraji |
| `GEXLENS_STRIKE_RANGE_MAX_POINTS` | 800 | Strop šířky obálky (≥ 2× base) |
| `GEXLENS_BATCH_SIZE` | 80 | Dávka rotačních subskripcí |
| `GEXLENS_BATCH_TIMEOUT_S` | 4 | Čekání na kompletní data kontraktu |
| `GEXLENS_WINGS_SWEEP_EVERY` | 3 | Křídla každý k-tý cyklus |
| `GEXLENS_ATM_SWEEP_WIDTH` | 30 | ATM ± N strikes každý cyklus |
| `GEXLENS_REPAIR_MAX_ATTEMPTS` | 3 | Retry repair fronty za sweep |
| `GEXLENS_MARKET_DATA_LINES` | 100 | Kapacita market data lines — **strop účtu je 100**: přidělení IBKR pro API (TWS „Maximum Allowed“, 9. 10. 2026, #1479); původní odhad „≥ 150" z ADR-0001 neplatil. `batch_size` nikdy nezvyšovat |
| `GEXLENS_DATABASE_URL` | postgres localhost | V compose směřuje na službu `postgres` |
| `GEXLENS_DATA_DIR` | data | Kořen Parquet partic |
| `GEXLENS_RETENTION_DAYS` | **90** | Purge okno (ADR-0022, odchylka od R3). Nemaže se: `oi_eod` ani žádná `bars/` partice |
| `GEXLENS_KEEP_BARS_FOREVER` | true | Bary podkladu se z purge vyjímají — základ historických výpočtů (ADR-0028) |
| `GEXLENS_DISK_LIMIT_GB` | 40 | Alert na revizi objemu `data/` včetně logů, nikdy nemaže (ADR-0029, dodatek 2026-11-24: 20 → 40 GB, #1338 C1). Hodnota uložená v Nastavení (PG `settings`) přebíjí `.env` (#438) |
| `GEXLENS_API_BASE` | http://127.0.0.1:8000 | Kam engine pushuje (v compose `http://api:8000`) |

| `GEXLENS_PG_PASSWORD` | — | **Povinné** — compose bez něj nenastartuje (generuje `scripts/init-secrets.ps1`) |
| `GEXLENS_API_TOKEN` | — | **Povinné** — sdílené tajemství `/internal/*` a `/backup/*` |
| `GEXLENS_BIND_ADDR` | 127.0.0.1 | Na jaké adrese publikují porty (server: ponechat loopback + reverse proxy) |
| `GEXLENS_ALLOWED_ORIGINS` | — | CORS whitelist API |
| `GEXLENS_NEWS_API_TOKEN` | — | Token news-engine → API push |
| `GEXLENS_TASTY_ENABLED` | true | **Trvalá** tastytrade větev (#613, #763): session, DXLink stream, chain mapa, křížová kontrola (#517 A), oba fallbacky (#614), OI fill (#664). Bez tajemství se stejně nespustí, proto default `true` |
| `GEXLENS_TASTY_COMPARISON_WRITE` | true | **Dočasný** zápis porovnávacích řádků do `feed_comparison` (#613). Vypnout po vyhodnocení M7 fáze 2 — tally pro detektor a fallbacky běží dál, takže se tím NEztrácí odolnost proti výpadku IBKR. Surová historie do 22. 8. je zhuštěná do `feed_comparison_daily` (#965, kap. 3) |
| `GEXLENS_TASTY_MAX_ENTRIES` / `GEXLENS_TASTY_ADHOC_RESERVE_ENTRIES` | 25 000 / 2 000 | **Rozpočet DXLink subskripce** (#982, ADR-0027): server počítá položky `symbol × event` na spojení a strop je 25 000 (změřeno sondou `tasty_probe.py sizecap`, 2. 9.) — produkce 6 236 symbolů × 4 eventy = 24 944, takže ad-hoc pohled přetekl a odmítnuté symboly tiše mlčely. `tasty/budget.py` odebírá **per účel jen eventy, které se čtou** (wide Quote+Summary — jde o OI; extended, ad-hoc a snímek plánu `plan_chain` Quote+Greeks+Summary; odběr kontraktů plánu `plan_quotes` Quote+Greeks; řetěz a podklad vše), produkce ≈ 18 400 položek; wide/extended smí jen po `strop − rezerva`. Rezervu čerpají ad-hoc pohledy a krátké snímky řetězu QQQ pro plán opce v 9:15 a 9:31 ET (#1740, #1768, kap. 5 „Plán opce QQQ ze scénáře dne“): snímek ~520 položek se vejde i vedle ad-hoc pohledu se stropem striků (481 symbolů) a extended kvůli němu nic neztratí. Z rezervy bere i odběr kontraktů plánu a podkladu QQQ od vzniku plánu do close (`plan_quotes`, #1747): 2 kontrakty a podklad = 6 položek. Deterministický ořez při přetečení: extended od nejvzdálenější expirace/striku, pak wide od okraje — řetěz/podklad/ad-hoc/snímek plánu/odběr plánu nikdy. `/status.tasty_budget` nese využití, ořez a `size_exceeded` (server nahlásil `subscription size is too big`; heal se na to nespouští) |
| `GEXLENS_TASTY_SHADOW` | — | **ZASTARALÉ (#763)**, nechávej nenastavené. Hlídalo obojí naráz, takže „vypínám doběhnuté měření" tiše bralo i fallbacky. Když je nastaven, řídí `GEXLENS_TASTY_ENABLED` a engine to při startu ohlásí varováním |
| `GEXLENS_TASTY_CLIENT_SECRET` / `_REFRESH_TOKEN` | — | OAuth2 grant **výhradně scope `read`** (ADR-0025); dev grant patří do `.env.dev` pod standardními názvy. PC a server mají každý vlastní refresh token, client secret je společný (#2098, kap. „Vydání a odvolání grantu (#620)“). Obsah `.env` se nikdy nevypisuje do konzole |
| `GEXLENS_CROSSCHECK_ENABLED` | true | Křížová kontrola IBKR × tasty (#517 fáze A) — pasivní, bez requestů a linek navíc. Bez zapnuté tasty větve se tiše nezapne |
| `GEXLENS_CROSSCHECK_SHARE_THRESHOLD` / `_MINUTES` / `_COOLDOWN_MINUTES` | 0.70 / 3 / 15 | Prahy **měřené** na shadow historii, ne odhadnuté — viz níže. `_MINUTES` pod 3 = falešný poplach každou třetí minutu |
| `GEXLENS_CROSSCHECK_CHANGE_THRESHOLD` | 0.30 | Rozlišovač „tichý trh × mrtvá záloha" (#764): podíl kontraktů s **měnícími se** IBKR hodnotami, od kterého je trh živý a mlčící tasty porucha → alert `feed_backup_dead`. Měřeno nad 4 833 min (13.–19. 8.): pauza CME má medián změn ~0, aktivní trh p5 ≈ 0,38–0,42; s prahem 0,30 vyšlo **0 planých poplachů** (bez rozlišovače 6 epizod, všechny v pauze CME 21–22 UTC) |
| `GEXLENS_DISK_FREE_WARN_GB` / `_CRIT_GB` / `GEXLENS_DB_SIZE_ALERT_GB` | 15 / 5 / 4 | Dohled nad volným místem (#773): alert `disk_space` do zvonečku (varování/kriticky) + výpis největších tabulek. Měří se SKUTEČNÉ volné místo disku s datovým adresářem (bind mount ukazuje čísla hostitele) a velikost PG přes `pg_database_size`. Obsazení hostitelského disku WSL vhdx (u nás `D:\Programy\Docker\DockerDesktopWSL`, PG volume uvnitř) z kontejneru změřit nejde — protože ale vhdx leží na témže disku jako data, jeho růst měřené volné místo ukusuje přímo; práh na velikost DB je časná výstraha na tahouna růstu. Vhdx se po úklidu sám nezmenší — kompaktace vyžaduje zastavený Docker (`wsl --shutdown` + `Optimize-VHD`/diskpart). Stejná čísla plní patičku UI (`Disk X / Y`), která do té doby ukazovala `— / —` |
| `GEXLENS_PROBE_ENABLED` | true | Aktivní IBKR sonda (#517 fáze B): na alert `ibkr_suspect` jednorázový snapshot front future → rozliší výpadek farmy („čekej") od potichu mrtvých subskripcí (cílená obnova bez reconnectu). Neběží periodicky; vlastní cooldown 10 min a pouští se jen s rezervou ≥ 2 market data lines |
| `GEXLENS_DAILY_SETUPS_ENABLED` | false | Denní setup „Slabý závěr“ (#2039, ADR-0064): úloha na pozadí a tabulky `daily_setup_*` v PG (kap. 5 „Denní setup „Slabý závěr““). Vypnuto do prvního výpočtu (fáze 5, #2060): engine schéma nezaloží a nic nepočítá. Před zapnutím na produkci záloha PG |
| `GEXLENS_TASTY_SPOT_FALLBACK` | true | Cena podkladu z tastytrade, když IBKR přestane posílat ticky (#614 fáze 2a) |
| `GEXLENS_TASTY_SPOT_STALE_AFTER_S` / `_RECOVER_AFTER_S` / `_MAX_AGE_S` | 30 / 60 / 30 | Hystereze spotu: kdy převzít, kdy vrátit, max stáří tasty kotace. Návrat je delší než převzetí schválně — kmitání zdroje stojí víc než o půl minuty pozdější návrat |
| `GEXLENS_TASTY_CHAIN_FALLBACK` | true | Fallback **celého opčního řetězu** (#614 fáze 2b). Spouští ho verdikt křížové kontroly, takže dědí její měřené prahy |
| `GEXLENS_TASTY_CHAIN_RECOVER_MINUTES` | 5 | Kolik čistých minut v řadě vrátí řetěz na IBKR. Delší než zapínací série (`_CROSSCHECK_MINUTES`): přepnutí překreslí celý profil |
| `GEXLENS_TASTY_CHAIN_MAX_AGE_S` | 120 | Max stáří tasty hodnoty, aby kontrakt vstoupil do fallbackového řetězu |
| `GEXLENS_TASTY_EXTENDED_ENABLED` / `_HORIZON_DAYS` / `_NEAR_DAYS` / `_FAR_INTERVAL_MIN` | true / 30 / 5 / 5 | **Extended expirace** z tastytrade (#616 fáze 4a, ADR-0058, popis v kap. 5): expirace mimo množinu IBKR do `_HORIZON_DAYS` dnů. Do `_NEAR_DAYS` kalendářních dnů (expirace − dnešní datum UTC) se zapisují každou minutu, vzdálenější jen v minutách dělitelných `_FAR_INTERVAL_MIN`. Hranice 5 platí od 1. 11. 2026 (dřív 7) a jen dopředu. Mění kadenci zápisu, subskripci ne |
| `GEXLENS_STARTUP_CONNECT_WAIT_S` | 60 | Jak dlouho se při startu čeká na IBKR, než engine rozjede zbytek i bez něj (#756). **Není to timeout spojení** — supervisor se pokouší dál. 0 = nečekat |
| `GEXLENS_TASTY_OI_FILL` | true | Díry denního OI archivu doplní tasty `Summary` (#664) — typicky 0DTE ráno, než CME publikuje |
| `GEXLENS_NEWS_LLM_ENABLED` | false | LLM klasifikace zpráv (Gemini). **Zakonzervováno** (#740 fáze 0): v `news_weights` neprošla Wilson gate ani jednou (0/20 řádků, hit rate 0,484 proti 0,516 u pravidel). Od ADR-0036 (#1150) váha z Wilson LB nikdy není 0 (rozsah 0,25–2,0, mince = 1,0) a event se váží řádkem svého predictoru (`sentiment_source`) |
| `GEXLENS_NEWS_EXPLAIN_ENABLED` | false | **Vysvětlení zprávy** (#1126 3d, v1.18): tlačítko „Vysvětlit" u karty v News → `POST /news/{id}/explain` → Gemini free tier přes REST (klíč `GEXLENS_NEWS_GEMINI_API_KEY` výše, api kontejner přes `env_file`; bez klíče 503, cache jede dál). Jiný účel než klasifikace: porozumění, ne predikce — do SentIndexu, vah ani signálů nic neteče (R4). Odpovědi navždy v PG `news_explanations` (event_id, model, text, tokeny, created_at) |
| `GEXLENS_NEWS_EXPLAIN_MODEL` | gemini-3.8-flash,gemini-3.6-flash,gemini-3.5-flash | Řetěz modelů oddělený čárkou — při 5xx „high demand" se hned zkusí další (free tier je přetěžovaný, 15. 9.: 3.8 200/503/503, 3.7 503). **Pinovat konkrétní verze**, ne alias `*-latest` (#738); `thinkingLevel: low` (`minimal` odmítá 400). Jedno vysvětlení ≈ 600 tokenů; uložený řádek nese model, který odpověděl |
| `GEXLENS_NEWS_EXPLAIN_DAILY_TOKENS` | 300000 | Denní strop prompt+output tokenů za UTC den, po překročení 429 (0 = bez stropu); free tier má navíc vlastní denní kvótu requestů (429 od Google se hlásí stejně). Spotřeba je v logu api (`Vysvětlení zprávy N: model, in+out tokenů (dnes X/strop)`) |
| `GEXLENS_PUSH_TELEGRAM_TOKEN` | — | **Push na Telegram** (#1175, v1.18): přihlašovací řetězec bota z @BotFather; api kontejner ho dostane přes `env_file`. Bez něj (nebo bez chat id) se nic neposílá, `GET /push/status` hlásí `configured: false`. Tytéž klíče čte z `.env` i `scripts/lib/OpsAlert.ps1` pro upozornění, když neběží Docker (#1279); ten se navíc řídí hlavním vypínačem a přepínačem Noční údržba selhala z `GET /push/status` (#1284) |
| `GEXLENS_PUSH_TELEGRAM_CHAT_ID` | — | Id soukromého chatu s botem (napiš botovi /start, id je v odpovědi metody `getUpdates` Bot API, pole `chat.id`) |
| `GEXLENS_PUSH_QUIET_HOURS` | 23:00-06:00 | Tiché hodiny v Europe/Prague (`HH:MM-HH:MM`, prázdné = žádné); provozní přepínače (kategorie `ops` v `PUSH_TOPICS`) jdou i v nich |
| `GEXLENS_PUSH_DAILY_CAP` | 200 | Denní strop odeslaných zpráv (0 = bez stropu); dedup per (kind, symbol, začátek textu) 10 min |
| `GEXLENS_PUSH_SETUP_MIN_CONFIDENCE` | 0 | Minimální confidence vzniklého setupu pro push, **v procentech 0–100** (stejná škála, jakou setup posílá v alertu; do #1285 byl rozsah 0–1 a práh nic nefiltroval) |
| *(serverová nastavení)* `option_plan_account_usd`, `option_plan_max_loss_usd` | — (bez výchozí hodnoty) | **Parametry účtu plánu opce QQQ** (ADR-0062 K2 A, #1742): velikost účtu v $ a rozpočet P4 v $ na obchod. Velikost účtu je dnes jen podmínka „rozpočet nastaven“ ve verdiktu varianty, „% účtu“ zatím nikde nevzniká (nález #1842). Zápis `PUT /settings/{key}` (#1743): kladné konečné číslo v $ (smí přijít i jako text), uloží se jako číslo; `null` nebo prázdný řetězec = nenastaveno, uloží se `null` (klíč smazat nejde, jako u ostatních nastavení). Nula, záporné číslo, jiný text, bool a NaN/∞ = 422 a nic se neuloží. Platnost posuzuje jediná funkce `compute/option_plan.account_value` pro API i engine. Engine hodnoty čte v okamžiku plánu (9:15 ET, plán z 9:31 v 9:31), neplatná hodnota = nenastaveno s WARNING bez hodnoty v logu. Nenastavené = varianty `neobchodovat — rozpočet nenastaven`, tichý default není (Q3 B). Hodnota nejde do logu API ani do hlášky chyby. V UI je sekce Settings → Plán opce QQQ — účet (F5a #1746), posílá jen změněné klíče. Hodnoty nepatří do repa ani do issues (repo je veřejné) |
| *(serverová nastavení)* `push_telegram_enabled`, `push_telegram_topic_<key>` | true / podle kategorie | **Hlavní vypínač a přepínače per druh upozornění** (#1284, Settings → Notifikace), jen bool — jiná hodnota nebo neznámý klíč v `PUT /settings` = 422. Jediný zdroj pravdy je tabulka `PUSH_TOPICS` v `api/src/gexlens_api/push_telegram.py`: 33 přepínačů ve dvou skupinách (`market` = Setupy a burza, `app` = Chování aplikace), každý slučuje druhy (`kind`) se stejnou dřívější kategorií `setup`/`ops`/`news`/`info`; z ní plyne výchozí hodnota (`info` vypnuto, ostatní zapnuto), výjimka z tichých hodin (`ops`) a emoji zprávy. Z tichých hodin je navíc vyjmutý přepínač s `quiet_exempt` — jen „Zprávy před otevřením po víkendu“ (`news_preopen`, #1291): aktualizace 15 min před nedělním otevřením padá na 23:45. Efektivní hodnota se počítá při čtení (`effective()`): vlastní klíč → dřívější `push_telegram_setup/ops/news/info` (#1175, už jen čtení, zápis 422) → výchozí; nic se nemigruje ani nepřepisuje. Hlavní vypínač vypnutý = na Telegram neodejde nic, hodnoty přepínačů zůstanou. Druh bez záznamu v `PUSH_TOPICS` na Telegram neodejde (WARNING v logu api jednou za druh) — nový alert = doplnit tabulku i `PUBLISHED_KINDS` v `api/tests/test_push_telegram.py`. Zdroj alertů = kanál `alerts` `LiveHub` (posluchač `TelegramPush`), takže engine, news-engine i provozní alerty api jdou jednou cestou; zvonek na přepínačích nezávisí. Odeslání běží v daemon vlákně, 3 pokusy, 4xx = chyba konfigurace bez opakování; stav a přepínače v `GET /push/status`. Po textu se pošle snímek, patří-li k alertu (`sendPhoto` multipart, F4c #1745, kap. 5 „Fotky na Telegram“): stejný token, retry a důvod chyby bez URL, rozhodnutí o fotce znovu při odeslání a do denního stropu se počítá jako zpráva |
| `GEXLENS_SCENARIO_AUTO_MINUTES_BEFORE_OPEN` | 15 | **Automatický scénář dne** (#1173 A): kolik minut před US openem (9:30 ET) engine per symbol sestaví scénář z verdiktu dne (`compute/dayverdict`). Verdikt převezme od zapisovače `DayVerdictWriter` z téže minuty (kap. 5 „Verdikty dne", #1595 d1) — API se za minutu čte jednou (`scenario_auto.gather_context`: `/candles`, `/bars`, `/instruments/{sym}/days`, `/gammacliff`, `/oidelta`, `/sentiment/state`, `/news/upcoming`; levels, tendence a tenká mapa z runtime). Jeden scénář per seance v okně [open − N, open), vznikne v **první minutě okna s úplným verdiktem** (neúplný — výpadek čtení API, chybí levels nebo tendence — ho odloží na další minutu; do #1595 jeden pokus v první minutě okna i při výpadku; při N > 15 před open − 15 min jen na pětiminutových značkách, kdy zapisovač počítá), **jen v obchodní den** (`settle.is_trading_session`: po–pá mimo svátky NYSE, ADR-0046, #1309); `source='auto'`, `rationale` = hlasy + chybějící vstupy; verdikt none/wait_news = bez scénáře (log), verdikt se uloží i tak. Snímek doplní frontend přes `PUT /scenarios/{id}/image` (jednou, jinak 409). 0 = vypnutý scénář, **ne** zápis verdiktu dne (zapisovač má vlastní kadenci). Plán opce QQQ (#1742) bere jen scénář NQ se štítkem 9:15 ET: hodnota jiná než 15 dá scénář jiné minuty a plán pak každý den vznikne bez opce („pozdní scénář“, kap. 5 „Plán opce QQQ ze scénáře dne“) |
| *(scénáře dne, #1173)* | — | PG tabulka `scenarios` (řádek per scénář: symbol, den a čas vzniku, termín + `deadline_ts` = settle termínu, vstup, cíle, cesta, `annotation_id`, `image_path`, `image_bytes`, `evaluated_at`, `result`), snímky `data/scenarios/{sym}/{den}/{id}.png` (max 4 MB, jen PNG). API: `POST /scenarios` (jen dopředu — termín ≥ aktuální seance, do 60 dní a v obchodní den po–pá, jinak 422; `created_at` razítkuje server), `GET /scenarios?symbol=`, `GET /scenarios/{id}/image`, `GET /scenarios/stats` (`preliminary` do n < 30; automatické scénáře jen z aktuální verze pravidel verdiktu `rationale.rules_version`, v odpovědi `rules_version`, ruční vždy — #1588), `GET /scenarios/disk` (součet z DB, ne rglob), `DELETE /scenarios/images?older_than_days=N` (jen PNG, řádky zůstávají), `DELETE /scenarios/{id}`. Engine `ScenarioCollector` per symbol jednou po settle (+15 min) **obchodní seance** (o víkendu neběží, #1309): scénáře po termínu bez výsledku → bary `derived/{sym}/bars/` od `created_at` do `deadline_ts`, EM z `em_respect` seance vzniku → `result` + alert `scenario_result` (přepínač Telegramu „Scénář dne"); scénář s termínem mimo obchodní seanci (víkendové řádky z doby před #1309) se uzavře bez výsledku a bez alertu a `GET /scenarios/stats` ho nezapočítá — bez ručního zásahu do dat. Nad 1 GB snímků alert `scenario_disk` (hranově, přepínač Telegramu „Dochází místo na disku"); žádné automatické mazání. Do limitu, `GET /scenarios/disk` (`bytes`, `images`) i ručního úklidu patří i PNG plánů QQQ ve stejném adresáři (`scenario_routes.ImageDiskWatch`, F4b #1744, kap. 5) |
| `GEXLENS_NEWS_ALPACA_KEY_ID` / `_SECRET` | — | Alpaca News API — živý stream i historický backfill (#743, #744). Stačí paper účet a **Trading API**, ne Broker API. Od 21. 10. 2026 Alpaca místo Benzinga posílá tiskové zprávy bez času zveřejnění a ty se neukládají (ADR-0065, #2093) |
| `GEXLENS_NEWS_UA_CONTACT` | — | Kontakt (jméno a e-mail) do hlavičky User-Agent pro zdroje, které bez identifikace vrací 403 — dostane ho **jen BLS** (ADR-0059 bod 7, #1516), ostatní zdroje posílají prohlížečovou hlavičku. Převádí se na ASCII (diakritika pryč). Bez proměnné se BLS nespustí a log hlásí `BLS nenakonfigurován` (není to porucha). Nahrazuje `GEXLENS_NEWS_SEC_CONTACT`; čte ho i sonda `scripts/news_candidates_probe.py` |
| `GEXLENS_NEWS_REDDIT_RSS_ENABLED` / `_INTERVAL_S` / `_FEED_DELAY_S` | true / 300 / 15 | Reddit nativní RSS (#578). **Reddit RSS ukončil 13. 11. 2026** (u nás 404 od 17. 11.), zdroj je proto vypnutý přepínačem v registru `news_sources` a výchozí hodnota se nemění (ADR-0014 dodatek, #1845). Reddit limituje **anonymní přístup per IP napříč subreddity** (#941, měřeno 29. 8.: 5 s → 429, 15 s → 200, dva feedy za sebou i tak 429 — potřebuje ~150 s klidu). Kolektor proto jede **round robin — jeden subreddit za cyklus** (každý à 10 min, pro crowd sentiment stačí), s jedním retry při 429; chyby feedů se logují se status kódem |

**Od #696 jde do kontejnerů celý `.env`** (`env_file`), ne ruční výčet — každý klíč z `.env.example` po `docker compose up -d <služba>` skutečně platí. `environment:` v compose nese jen odvozené hodnoty (DATABASE_URL, adresy služeb, /app/data) a ty mají přednost. **Dev stack navíc čte volitelný `.env.dev`** (přepisy jen pro dev: vlastní tasty grant, symboly…; viz `.env.dev.example`). Pozn.: změna PG hesla v `.env.dev` vyžaduje reseed dev volume.

Frontend build-time (build arg `docker/frontend.Dockerfile`): `VITE_API_BASE` (výchozí `/api`), `VITE_GEXLENS_ENV` (`dev` = badge DEV, prod nic) a `VITE_BUILD_SHA` (commit z CI workflow *Images* do exportu měřiče výkonu #1409; lokální build `dev`). Kvůli `VITE_BUILD_SHA` se bundle přestaví při každém běhu *Images*, i u commitu jen do backendu. Frontend se ale nasazuje jen výslovným pull, takže cache prohlížeče se zneplatní jen při nasazení frontendu.

## 5. Engine — datová pipeline

Minutový cyklus (`runtime.EngineRuntime.run_cycle`):

1. **Sweep** — `SubscriptionScheduler` projede řetězec v dávkách (ATM±30 každý cyklus, křídla každý 3.), nekompletní kontrakty přes repair frontu, výsledek do in-memory cache. Dávky jdou od ATM. **Když první dávka nedodá ani jednu kotaci** (Error 1100, souběh s mobilem, Gateway dolů), sweep skončí po ní: zbytek dávek a repair se přeskočí a kontrakty zůstanou stale se stářím (#1710). Při výpadku tak sweep stojí jeden `BATCH_TIMEOUT_S`, ne 8–36 s, a kolo ES, NQ a sekundárů se vejde do minuty. Ticho je stav feedu, ne vada kontraktu: backoff se neeskaluje a do kol `strikes_stalled` se nepočítá, takže po návratu IBKR je ATM čerstvé hned v prvním sweepu. Úplný výpadek hlásí `greeks_stalled` a fallback řetězu. Hlášení jde hranově: `Sweep ES 20261110: první dávka bez jediné kotace — IBKR mlčí; …` jako varování, při zavřeném trhu jen INFO (při restartu Gateway „API spojení není (Not connected u N kontraktů)“ místo tracebacku u každého kontraktu), a při návratu `… první dávka zase dodává kotace — sweep znovu celý`. **Zamrznutí procesu** (#1784): stáří kotace (`stale_age`) měří monotónní hodiny, které ve VM WSL2 přes spánek hostitele stojí. Sweep proto porovná, o kolik od minulého sweepu pokročily nástěnné a monotónní hodiny. Když nástěnné utečou o víc než 30 s (`CLOCK_FREEZE_THRESHOLD_S` ve `scheduler.py`), sweep zahodí cache kotací a ten cyklus nic nestáhne: minuta zůstane mezerou ve snapshotu. **Minuta bez jediné použitelné kotace** (prázdná cache po zamrznutí nebo samé prošlé kotace) nezapíše ani nepublikuje `levels`, `levels2`, `walldom`, `levelsband`, `ladder` a FA vrstvu a `last_levels` pipeline je v ní prázdné, takže setupy, mapa i verdikt ji vidí jako chybějící levels. Dřív se z prázdného vstupu zapsal řádek `levels` s `total_gex` 0 a bez zdí (nález 30. 11. v #1784). Řady z tisků a z archivu OI (`flow`, `netflow`, `oiwalls`, bary) na kotacích nestojí a píšou se dál. V logu `žádná použitelná kotace (N řádků snapshotu, M prošlých) — levels, zdi, žebřík ani FA se nepíšou, minuta je mezerou (#1784)`. Další sweep jde celý i s křídly, jako po startu. V logu: `Proces stál: od minulého sweepu utekly nástěnné hodiny monotónním o N s (spánek hostitele?) — zahazuji M kotací z cache, minuta zůstane mezerou (#1784)`. Bez opravy nesla 6. 11. první minuta po spánku kotace z doby před ním se stářím 2,7–14 s.
2. **Snapshot** — cache → `SnapshotRow` (OI z ranního archivu) → atomický zápis Parquet.
3. **Výpočty** — GEX per strike (naivní dealer model, vyměnitelná strategie) → levels (flip interpolovaně, walls, centroid) → zápis do `derived/levels`.
4. **Cum Δ** — `begin_cycle` jednou za cyklus zafixuje verdikt minuty (ADR-0057 bod 3: běží trade větev, nebo mezera). Bar větev rozkládá přírůstek objemu (printvol, pokrytí). Od v6 je přírůstek objemu (tracker, Δ Flow C/P a `opt_vol` setupů, hlas `delta_flow` tendence, replay) proti **maximu seance** (`compute/volume.py`, #1602, ADR-0057 doplněk 22. 10.). Pokles i návrat k maximu dají 0 a pokles zaloguje varování jednou za kontrakt a seanci. Kontrakt po cyklu bez objemu jen založí stav s referencí max(reference, hodnota). Setupy a tendence navíc volají `SessionVolumes.cycle` se štítkem každé minuty, i bez barů a za zavřeného trhu. Po přeskočené minutě (časová díra: zamrzlý proces, ztracená minuta; #1774, ADR-0057 doplněk 12. 11.) zůstane každý kontrakt v mezeře, dokud objem nepřeroste hodnotu z prvního cyklu po díře, a první změna jen založí stav (A+). Restart díru nedává: je mezera, maximum seance engine naváže z partic (#1944, kap. 5 Řádné zastavení a navázání). Pod v5 se přírůstek počítá proti poslední hodnotě. Znaménko toku pod mechanikou v5 (zdroj `midpoint`) dává minutový midpoint test, od v6 (zdroj `aggressor`) jen tisky dxFeed `TimeAndSale` se stranou (`add_dx_trade`, aktivní i sekundární řetěz přes trasy tisků). Od v6 se tisky řežou v okamžiku vzorku trade větve (`seal`), takže řádek minuty nese tisky mezi dvěma vzorky. Interval od minulého vzorku delší než práh ticha (180 s v RTH, 600 s v Globexu) je mezera stejně jako pád streamu: zamrzlý proces tisky z té doby nedostal (#1774). Tisky nové seance přijaté před rollem trackeru čekají stranou a nese je první řádek seance. Minuta v mezeře má pod v6 CumΔ NULL. `close_minute` → `derived/flow` (sekundární řetěz minutu uzavře kvůli netu a řádek zahodí).
5. **Bary podkladu** — 5s reqRealTimeBars agregované na 1min → `derived/bars`.
6. **Push do API** — `/internal/status` + kanály `levels.*`, `flow.*`, `price.*`.

### Multi-instrument orchestrátor (ADR-0003)

`__main__` řídí **pipeline per podklad** (`instruments.InstrumentPipeline`): cílová sada = `GEXLENS_SYMBOLS` ∪ watchlist z DB — změny chodí okamžitě přes PostgreSQL `LISTEN/NOTIFY` (kanál `gexlens_watchlist`, #207: API po zápisu notifikuje, orchestrátor se probudí ze sleep a nový symbol startuje do sekund; svíčky dne doplní backfill z #221), poll à `WATCHLIST_POLL_CYCLES` zůstává jako fallback pro backendy bez NOTIFY. Probuzení uprostřed minuty spustí plný cyklus jen pro nové pipeline — běžící by duplikovaly zápisy. Sweepy instrumentů běží **sekvenčně** — špička market data lines je vždy jedna dávka. Multiplikátor a burza se čtou z contract details. Symbol mimo futures (akcie, ETF, index; `ticker.is_futures`) IBKR pipeline nedostane, do `max_instruments` se nepočítá a alert `instrument_error` nedává: obstará ho tasty jako trvalý ad-hoc pohled, dokud je ve watchlistu (`plan_instruments` → `InstrumentPlan.tasty`, `AdhocViewer.pinned`; #2065, dodatek ADR-0003). Stínová tasty větev (`shadow_target_symbols`: řetěz, extended, wide, tisky podkladu) drží jen futures. Pád cyklu jednoho instrumentu neshodí ostatní; status se agreguje (součty Greeks/repair, pole `symbols`).

Každá pipeline navíc drží **sekundární runtime následující expirace** (`secondary=True`): sweep v kadenci `NEXT_EXPIRY_SWEEP_EVERY`, zapisuje jen snapshots + levels své expirace (flow/bary patří výhradně aktivnímu řetězu — soubory jsou per symbol).

**Takt minutového cyklu** (#1713, `instruments.cycle_minute`, `next_cycle_wait`): iteraci řídí nástěnné hodiny s pevnou fází `CYCLE_PHASE_S` = 10 s po hranici minuty. Štítek M (`ts_min` snapshotů, levels i flow) patří iteraci, která startuje v okně [M:10, M+1:10). Kolo, které přetáhne (sweep vedlejší expirace, FA validace po finalitě OI, krátký výpadek IBKR), pustí další iteraci hned a ta si vezme štítek okna, do kterého start padl. Minuta se ztratí, až když start iterace zaostane za začátkem okna své minuty o víc než minutu: jedno kolo nad ~2 min, nebo řada přetažených kol (100 + 85 s). Log je pak `WARNING` „Smyčka přeskočila N min (HH:MM–HH:MM): start iterace zaostal za oknem minuty — přetažená kola, nebo skok hodin vpřed“. Skok nástěnných hodin zpět hlásí `ERROR` a štítek se srovná s hodinami (čekání je nejvýš 60 s). Cyklus M má vždy uzavřený bar M−1 (agregátor 5s barů ho vydá s prvním barem minuty M, ~M:00:06). Řádek toku M pod tisky (v6, řez `seal` ve vzorku na startu iterace) nese tisky ~[M−1:10, M:10). Dávky OI archivu (#1646) končí 5 s před startem další minuty. Do #1713 startovala další iterace `max(1, 60 − elapsed)` s po startu předchozí a štítek byl `floor(start)`. Fáze tak klouzala o každé přetažení a start za hranicí minuty štítek přeskočil: 27. 10. 2026 chybělo 7 minut RTH ES i NQ po kolech s vedlejší expirací 60–71 s, 28. 10. minuta 15:09 UTC po FA validaci ES.

**Lag smyčky a znovunačtení partic** (#1782, #1786): cykly pipeline běží za sebou (ES, jeho moduly a sekundární řetěz, pak NQ), takže každé zdržení ES posune konec NQ. Smyčka asyncio, která stojí (CPU práce v témže vlákně nebo GIL držený vláknem z `to_thread`), nezpracuje ticky a kontrakty sweepu nestihnou `batch_timeout_s`, jdou do repairu a sweep se protáhne. Sonda běžící po celý běh enginu proto píše `INFO` „Lag smyčky asyncio až X s od minulé plné iterace (#1786)“, když nejhorší přesah od minulé plné iterace dosáhne 1 s. Buffery dnešních partic mají strop 400 MB (`BUFFER_MAX_BYTES`, #1247). Partice dne mají na konci dne v Arrow ~510 MB, takže večer se dnešní partice vyhazují („Uvolněno N partic z paměti …“) a při dalším zápisu načítají zpět. Načtení ≥ 1 s píše `INFO` „Partice … načtena do paměti za X s (N řádků) (#1782)“. Do #1782 šlo načtení přes `to_pylist()` (u partice s 590 tis. řádky ~9 s a smyčka stála) a 15. 12. 2026 přetáhl konec NQ 45 s 28×, vždy 18:45–20:57 UTC. Teď duplicity hledá `count_distinct` v Arrow a klíč času jde přes int64 (~1 s, smyčka nestojí). Rozklad iterace na fáze z logu (konec ES a NQ, sweepy, repair, evikce a řádky lagu po hodinách) ukáže `scripts/measure_cycle_phases_1786.py`.

**Roll expirace v settle** (#1331, ADR-0039 dodatek): hranice je settle EXPIRACE z jediného helperu `compute/settle.expiry_settle(expiry)` — 16:00 ET (DST přes IANA zónu, #511), kvartální expirace SOQ 9:30 ET. Ptají se ho roll (`instruments.expiry_expired(expiry, now)`), discovery i cache (`CachedDiscovery.unexpired(now)`, `DiscoveryCache.load(now=…)`), hlídka Greeks, setupy (timeout, čas do expirace, invariant `born_after_settle`), sondy T9 a Dyn profil. Orchestrátor pipeline s vypršelou expirací zastaví **po** cyklu minuty settle: ten cyklus je poslední nad starým řetězem — moduly v něm uzavřou, co k settle patří (timeout sond T9 a setupů z živé dávky, paper ordery, agregát `map_state` ze vzorků v paměti), nové setupy ani sondy v něm nevzniknou (`born_after_settle`). Příští minutu plán pipeline založí znovu a `create_pipeline` vybere první expiraci se settle v budoucnu (IBKR vrací dnešní expiraci i po settle — bez filtru by pipeline co minutu rolovala na tutéž). Mezera ve sběru 1–2 min, error 354 z resubskripce kryje grace `SUBSCRIPTION_ERROR_ROLLOVER_GRACE_S`. Do #1331 se rolovalo s novým UTC dnem (3–4 h nad mrtvým řetězem). Audit modulů „jednou po settle“: setupy (otevřené z DB, cesta z partic — nezávislé na staré pipeline), sondy T9 (jen v paměti → timeout v cyklu settle), paper (čte DB každou minutu, settle seance), `map_state` (zápis v cyklu settle, ne až po grace; nová pipeline bez vzorků nic nepřepíše), gamma útes, `volregime`, `em_respect`, verdikty briefingu, vyhodnocení scénářů a IV rank (po settle + grace v nové pipeline, nad partice/DB, idempotentní), T6 a automatický scénář (ráno, rollu se netýkají), tendence a max pain (OI archivu dne pro novou expiraci). Nová pipeline začíná s prázdnou historií `SetupEngine` — detekce se nad novým řetězem rozjede po zahřátí, úrovně dvou řetězů se nemíchají. Frontend vybírá výchozí expiraci podle settle (`AppState.defaultExpiry` nad `expirySettleUtc`) a automaticky zvolenou přepne v okamžiku settle (#1367); ruční volbu ani doskok #946 nemění. **Kvartální datum podle trading class (#1366, ADR-0039 dodatek):** SOQ 9:30 ET patří jen standardní kvartální třídě (trading class = kořen produktu, `settle.settles_at_soq`); týdenní série nového kontraktu na totéž datum (EW3/QN3), kterou pipeline po rollu front kontraktu sbírá, má settle 16:00 ET. Třídu nese `EngineRuntime.trading_class` / `.settle()` (roll, discovery i cache přes `ExpiryInfo.trading_class`, hlídka Greeks, Dyn profil, setupy, sondy) a `context.trading_class` setupu i sondy (čtení historie, timeout po restartu); řádky před #1366 se čtou podle data. Přepočet setupů a backtest třídu dovozují z tickeru (`settle.history_expiry_settle`: kořenový ticker = týdenní série, pinovaný expirující kontrakt = SOQ), frontend stejně (`settlesAtSoq`).

Další joby: **OI archiv** při startu + retry à 30 min dokud den nemá data (alert `oi_missing`, hranově, jen při otevřeném trhu v obchodní den CME po publikačním okně — kap. 5 „Provozní upozornění při zavřeném trhu“); pokrývá `OI_ARCHIVE_EXPIRIES` nejbližších expirací — základ ΔOI vs. včera. **První archiv po založení pipeline (start enginu, roll v settle), retry, čtení nového UTC dne i obnova po publikaci jdou po dávkách mezi cykly** (#1646, #1674): založení pipeline i `run_minute` průchod jen otevřou (`start_oi_archive`; platný snímek bez obnovy = OI hned — platný je jen IBKR snímek dne, `captured_ts`: řádky z tasty Summary (#828), které tasty zapíše v první minutě UTC dne (smyčka à 60 s) často dřív než cyklus, čtení od 00:00 UTC nepřeskočí, takže sekundár a další expirace mají IBKR OI dne hned a Forward GEX dne vznikne od půlnoci; do #1609 se čtení přeskočilo a z 28 dnů 8. 9.–26. 10. 2026 četl na začátku dne ES jen 13×, NQ 5×, `scripts/measure_oi_midnight_1609.py`; alerty dál berou tasty řádky jako „den má OI“, selhání IBKR je pak `oi_refresh_failed`, ne `oi_missing`; průchod bez zápisu propíše uloženou α jako dřív zkratka), dávky (`batch_size`, nikdy souběžně se sweepem — 100 lines) čte `advance_oi_archives` na konci iterace hlavní smyčky, a to jen když se dávka do startu další minuty vejde (`batch_timeout_s` + rezerva 5 s). Před zápisem jedna dávka znovu přečte kontrakty, které průchod nedodal (#1674, log „dočtení N chybějících kontraktů průchodu“ a za ním řádek „dávka 1–N/N“ dočtení; jen když jich je nejvýš `batch_size` — víc je systémový výpadek, který dočtení nespraví): 23. 10. 2026 nesl první průchod ES po publikaci 64 kontraktů „tick bez OI“ a průchody NQ 2–9 náhodných výpadků, které držely NQ nefinální do 14:39 UTC. Zápis a finalita (dvě shodná čtení + pokrytí `oi_final_min_coverage`) přijdou až po celém průchodu; FA validace, kalibrace α, sebekontrola setupů a Forward GEX pak běží na pozadí (IBKR nečtou). Průchod ES (~1 400 kontraktů, 18 dávek à ~3,6 s) se rozloží do 2–3 minut a minutový cyklus nezdrží. Rozpracovaný průchod se zahodí s novým UTC dnem, při zavření trhu (denní pauza, pátek; čtení nového UTC dne otevřené v zavřeném trhu doběhne, stejně jako první archiv po startu v zavřeném trhu — víkend, pauza Globexu jako okno nasazení) a se stopem pipeline (roll). Pipeline se čtou postupně (ES, pak NQ), i po startu a rollu: první OI má ES ~2–3 min po založení a NQ ~1–2 min po něm (do #1674 četly oba první archivy celý průchod naráz na pozadí souběžně se sweepy, #1208 a #1649 — 23. 10. po rollu stála smyčka 8,08 s a hlídač heartbeatu shodil spojení); o půlnoci UTC má ES IBKR OI nového dne (runtime čte OI podle UTC dne) až po ~2 min a NQ po ~3–4 min, mezitím díry doplní tasty `Summary` (#664, `oi_filled`), jinak zůstane viditelná mezera; dřív při čtení v cyklu vypadla celá minuta. Log: „OI archiv ES …: průchod N kontraktů po dávkách mezi cykly“, „přečteno n/N kontraktů, pokračuje v další minutě“, „N zapsáno, M chybí“. **Diagnostika chybějících kontraktů** (#1650, jen log INFO, chování archivu beze změny): každá dávka (i v prvním archivu po startu a rollu) píše řádek „OI archiv ES <den>: dávka 161–240/1344 (EW4 20261023 0/80) — přečteno 0, bez ticku 80, tick bez OI 0, nekvalifikováno 0, IBKR nezná 0, chyba 0, přeskočeno (IBKR nezná) 0; 4.3 s, lag smyčky max 0.02 s“ — pozice dávky v průchodu, přečteno/celkem po sériích (trading class a expirace) v pořadí průchodu, důvody chybění a délka dávky. *Bez ticku* = po `reqMktData` do `batch_timeout_s` (4 s) nedorazil žádný tick: request neodešel včas (throttle ib_async 45 zpráv/s), smyčka stála, nebo IBKR mlčí. *Tick bez OI* = kotace nebo greeks chodí, ale tick 101 se stranou kontraktu ne (IBKR ho posílá pozdě). *Nekvalifikováno* = odpověď kvalifikace nepřišla (sec-def farma mlčí, socket dolů), o existenci kontraktu to nic neříká a kontrakt chybí. *IBKR nezná* (#2014, směr A) = IBKR odpověděl bez shody (Error 200 „No security definition“). Striky třídy z `reqSecDefOptParams` jsou sjednocené přes všechny její expirace, takže univerzum nese i neexistující kontrakty: po rollu 10. 12. 2026 to bylo 52 z 334 u NQ `QN3 20270115` a 72 po rollu v settle 18. 12. Takový kontrakt nechybí: nejde do pokrytí, do dočtení (#1674) ani mezi chybějící dřív archivované. Archivář (`OIArchiver.unknown`) si ho pamatuje do konce UTC dne a dál ho nečte (*přeskočeno (IBKR nezná)*, bez Error 200 každou obnovu), nový den ho zkusí znovu. Dřív se počítal mezi chybějící a archiv NQ zůstal 14. a 18. 12. nefinální celý den (pokrytí 84 %, resp. 74 % < 90 %), takže FA validace a kalibrace ρ NQ neběžely. *Chyba* = výjimka (traceback „fetch_snapshot selhal“). *Lag smyčky* je nejdelší přesah `asyncio.sleep(0.25)` sondy souběžné s dávkou — jak dlouho nejvýš smyčka nezpracovávala příchozí ticky (CPU práce v témže vlákně, GIL držený vláknem z `to_thread`). Čtení: lag ≥ ~1 s u vypadlé dávky = zablokovaná smyčka; „bez ticku“ bez lagu = zahlcené odesílání nebo IBKR; „tick bez OI“ = pozdní tick 101; vypadávají jen série, které čte i sweep (aktivní a sekundární řetěz) = sdílený `Ticker` ib_async podle conId — u nich „tick bez OI“ hypotézu 3 nevylučuje, protože `ticker.time` posouvají i kotace sweepu (rozlišení platí pro průchod po dávkách, který se sweepem souběžně neběží; od #1674 i první archiv po startu a rollu). Řádek průchodu nese **důvod nefinality**: „N zapsáno, M chybí — pokrytí P % (na desetiny), změněno C, chybí dřív archivovaných A, IBKR nezná U“ (U = kontrakty, které IBKR v ten den nezná; v M ani v P nejsou). Finální je jen průchod po publikaci s C = 0 (žádná hodnota se proti archivu dne nezměnila; nový kontrakt i celý první snímek dne se počítají jako změna), A = 0 (chybějící kontrakt, který archiv dne už má, nejde potvrdit — #494) a P ≥ `oi_final_min_coverage`; pak následuje „OI archiv … je finální (dvě shodná čtení)“. Do #1646 se obnova četla v cyklu celá (~100 s) a každých ~31 min od 12:30 UTC chyběla minuta ES i NQ. **POZOR: OI se čte přes generic tick 101 i pro FOP** (tick 588 na FOP nedodává nikdy — ADR-0001 v3; hodnota se čte podle strany kontraktu, opačná strana je validní 0.0). **Auto-rozšíření obálky strikes** (grow-only, capped → alert) + runtime změna `strike_range_points` ze Settings UI (překlopí pipeline). **OI zdi** (#851): `compute/oiwalls.py` počítá maximum OI per strana nad širokým archivem (ne nad snapshoty omezenými obálkou) s cache na verzi archivu expirace dne (`OIEodRepository.archive_version` = max `captured_ts` IBKR a max `tasty_captured_ts`, #1605) — archiv se přes dopoledne dopisuje a tasty řádky mimo obálku se po publikaci CME obnovují, takže klíč jen na den nebo jen na `captured_ts` by zamrzl jako Max Pain (#826); vlastní řada `oiwalls/`, LEVELS_SCHEMA se nerozšiřuje (ADR-0008). Týž klíč má cache Max Pain v setupech a v tendenci.

**Extended expirace z tasty** (#616 fáze 4a, ADR-0058): expirace ES a NQ mimo množinu IBKR do 30 dnů (`tasty/extended.plan_extended_expiries`) skládá `extended_snapshot_loop` z kotací tastytrade do týchž partic `snapshots/{sym}/{expiry}/` jako IBKR. Vypršelou expiraci plán vyřadí v jejím settle (16:00 ET, ve zkrácené seanci 13:00 ET), stejně jako roll IBKR (#1759). Na kvartální datum rozhoduje ticker: kořenový drží týdenní sérii do 16:00 ET, pinovaný expirující kontrakt (#1191) končí v SOQ 9:30 ET. Po settle data expirace (16:00 ET, ve zkrácené seanci 13:00 ET) řádek nevznikne, ani když plán zůstal starý. Pojistka je v `build_snapshot_rows`, takže platí i pro ad-hoc pohledy a snímek plánu QQQ. Do nasazení #1759 plán vypršelou expiraci po rollu převzal a do 00:00 UTC psal zmrzlé kotace vypršelé série. Řádek z minuty 00:00 v partici dalšího dne pak přebil `/instruments/{sym}/days` a frontend doskočil na včerejšek. Tři takové partice (22. 10., 29. 10., 3. 11.) jsou v `data/quarantine/1759/`. Partice dnů expirace před nasazením (ES 28. 10., NQ 21. 10., ES a NQ 2. 11.) nesou řádky po settle dál, o nich rozhodne triáž. Greeks bere z dxFeed, jen když jsou čerstvé, jinak je dopočítá BS model z mid kotace (#547, #810), a `volume` zůstává prázdné, toky a CumΔ jsou jen z IBKR. Kadenci zápisu řídí `cadence_due`: expirace do `GEXLENS_TASTY_EXTENDED_NEAR_DAYS` = 5 kalendářních dnů od dnešního data UTC každou minutu, vzdálenější jen v minutách dělitelných 5. Hranice 5 platí od nasazení 1. 11. 2026, dřív byla 7 dnů. Dny před tím mají DTE 6–7 po minutách a nic se nepřevzorkovává (ADR-0029). Snímek vzniká na hranici minuty podle nástěnných hodin a štítkem je ta hranice (#1734). Do nasazení #1734 smyčka čekala 60 s po práci, takže minutu bez snímku měla co 5–54 min (30. 10. 89 minut, z toho 41 v RTH) a 5min expirace občas přišly o slot. Probuzení o minutu a víc pozdě (uspaný hostitel, skok hodin) dá štítek minuty probuzení, ne plánované hranice, aby kotace nenesly starší štítek. Hranice bez snímku (přetečení práce, pozdní probuzení) loguje „Extended: N min bez snímku … — smyčka nestihla hranici minuty“: za otevřeného trhu jako warning, v zavřeném jako INFO. Subskripce a rozpočet DXLink (ADR-0027) se kadencí neřídí. Log enginu při startu: „Extended expirace ZAPNUTY (#616 4a): horizont 30 dnů, kadence 1 min/≤5 dnů jinak 5 min“. Objem podle DTE, řádky mimo kadenci a odhad jiné hranice měří `scripts/measure_extended_near_days_1338.py` (jen čtení).

**Široký OI archiv z tasty** (#828, oprava #1605): striky aktivní expirace, které IBKR nezměřilo, archivuje do `oi_eod` tasty `Summary.open_interest` (`wide_oi_once` → `tasty/wideoi.wide_oi_pass` v kadenci extended smyčky; subskripce účelu `wide` v pásmu `GEXLENS_TASTY_NEAR_BAND_PCT` kolem ceny; vypíná `GEXLENS_TASTY_WIDE_OI`). Za pokrytý se bere jen strike s IBKR řádkem dne (vyplněný `captured_ts`, přes všechny série). Tasty řádky se obnovují celý den a zapisuje se jen změněná hodnota (porovnání per PK proti tasty řádku), takže minutový běh obvykle nezapíše nic. Novou publikaci CME nese tasty už ~01:45–02:30 UTC (#1626; IBKR ji dodá až po 07:00 CT), za pátek přes víkend (24.–25. 10. 2026 až v neděli). Zda ji křídla aktivní expirace nesou, ukazuje `/status.wide_oi_published` a alert `wide_oi_stale` (#1611). IBKR řádek je pro tasty nedotknutelný: stráž přímo v SQL (`upsert_many`: `ON CONFLICT … DO UPDATE … WHERE oi_eod.captured_ts IS NULL AND oi_eod.oi != excluded.oi`, jen sloupce `oi`, `tasty_captured_ts` a `captured_ts`) drží i při souběhu s IBKR archivací a nevynuluje greeks. **Výjimka: IBKR řádek z doby před publikací** (#1610, varianta a, Rozhodnuto 1. 11. 2026). Strike, který doarchivace přečetla před publikací CME (`_archive_new_strikes`, např. v 05:01 UTC) a který pak vypadl z obálky, obnova po publikaci nepřečte (`_archive_universe` čte jen univerzum), takže by do konce dne nesl předchozí publikaci. V měření 1. 9.–31. 10. 2026 to bylo 13 ze 43 dnů, u NQ až 16 % Σ OI front expirace, a zasahovalo to OI zdi, Max Pain, P/C a křídla, `/chain` a Forward GEX. Až expirace dne v obchodní den (`is_trading_session`) má IBKR čtení po publikaci (`captured_ts ≥ oi_publication_utc(D)`), bere se za pokrytý jen IBKR řádek přečtený po publikaci (`tasty/wideoi.stale_ibkr_before`, totéž kritérium jako `measured_values_for`). Stráž pak pustí i řádek s `captured_ts < publikace` (`WHERE (captured_ts IS NULL OR captured_ts < :pub) AND oi != excluded.oi`) a přepsaný řádek dostane `captured_ts` NULL: je z něj tasty řádek, invariant „původ = `captured_ts`“ platí dál. Snímkové sloupce (IV, greeks, `und_price`) zůstávají z IBKR čtení, jsou to měření v čase čtení a publikaci nese jen `oi`. Před první IBKR obnovou po publikaci (až 30 min) tasty IBKR řádky nemění, jinak by přepsal celou obálku a vrátil souboj zápisů. O víkendu a o svátku CME nepublikuje, předpublikační řádek je tam správně. Obě cesty zapisují řádky seřazené podle PK (stejné pořadí zámků → bez uváznutí na PG). Když IBKR strike doarchivuje (rozšíření obálky, `_archive_new_strikes`), tasty řádek přepíše a ten pak nese oba časy. Detektor finality (#463, `snapshot_by_class`) i srovnání OI IBKR × tasty (#664, `snapshot(…, ibkr_only=True)`) berou jen IBKR řádky — tasty řádek není předchozí IBKR čtení a kontrakt, který IBKR nikdy nezměřilo, finalitu neblokuje. Log enginu: „Široký OI z tasty (#828): N řádků zapsáno/obnoveno“. Do #1605 bral zapisovač za pokryté i vlastní řádky: zápis z 00:00 UTC (před publikací) se do konce dne neobnovil, ~55 % Σ OI 0DTE řetězu jelo na předchozí publikaci a publikace dne expirace mimo obálku se do archivu (R4) nezapsala. Dny před nasazením opravy to v archivu nesou dál, znovu je pořídit nejde.

**Nastavení připojení ze Settings UI** (#446, #950, #992): orchestrátor čte watchlist + runtime nastavení z DB každý `WATCHLIST_POLL_CYCLES`-tý cyklus nebo po `LISTEN/NOTIFY`; od #992 posílá NOTIFY i `PUT /settings/{key}` (stejný kanál `gexlens_watchlist` — po probuzení se čte obojí jedním průchodem) a **bez spojení k IBKR se DB čte každý cyklus** (`runtime_settings.should_poll_settings`), takže změna portu platí do sekund i v reconnect smyčce (dřív až za ≤ 5 min). Hodnota uložená v DB **přebíjí `.env`** — je to záměr #446, ale po `docker compose up -d engine` s přepsaným `.env` to jinak nešlo poznat (2. 9.: connect na 4001 a o sekundu později skok zpět na 7496); engine to od #992 při prvním cyklu hlásí `WARNING`em s návodem, co změnit. **Ruční přepojení** (#950): `POST /engine/reconnect {target: ibkr|tasty|both}` zapíše serverem generované razítko `reconnect_request_*` do `settings` (klíče schválně nejsou ve `WRITABLE_SETTINGS`, přes `PUT /settings` je podvrhnout nejde); engine reaguje na **změnu** razítka (`pending_reconnects`), výchozí stav si načte `seed_reconnects` jednou před hlavní smyčkou — chybějící klíč se pamatuje jako `None`, takže první požadavek po startu neshoří (#957). IBKR: `ConnectionManager.force_reconnect` (stav hned RECONNECTING) + supervisor, pipeline počkají na spojení nejvýš 60 s (#1884, kap. 8 Degradovaný start); tasty: `DxLinkStream.force_reconnect()` (zavře socket, standardní `run` smyčka udělá reconnect i resubskripci). Přepojení = 1–2 min díra ve sběru, UI si vyžádá potvrzení. **Denní roll expirace**: vypršelá pipeline se zastaví a další cyklus založí novou s čerstvou discovery (bezobslužný přechod přes víkend). **Retention purge** jednou denně v zavřeném trhu (#1337, `storage/retention.purge_day_due` nad `compute/marketclock.is_market_closed`): v pracovní dny v denní pauze CME 16:00–17:00 CT (léto 21:00–22:00 UTC, zima 22:00–23:00 UTC), o víkendu kdykoli; start jen s rezervou 15 min do otevření a jednou za kalendářní den CT. Dřívější klíč `GEXLENS_RETENTION_PURGE_TIME_UTC` (pevných 21:30 UTC = v zimě 15:30 CT, otevřený trh) zrušen, v `.env` se ignoruje. **Měření disku (#773) i purge běží na pozadí** (`background.BackgroundJob`, vlákno přes `asyncio.to_thread`): cyklus je jen odpálí a v další minutě vyzvedne doběhlý výsledek, nečeká na ně (měření přes bind mount až 121 s, purge ~2,5 min dřív vynechávaly minutové cykly); druhý běh se nespustí, dokud předchozí neskončil, výjimka se loguje jako `ERROR` „… selhal na pozadí“. Alert `disk_space` / `disk_limit` tak přichází o cyklus později.

Bary podkladu (#221): **Backfill 1min barů** při startu pipeline (aktuální den + retention okno, reqHistoricalData pod pacing guardem, upsert podle ts_min — živý stream a backfill se nedublují; od #1055 (v1.6) nese doplněný bar `source = ibkr_hist` a **změřenou minutu nepřepíše** — přednost původu `bar_source_rank`: měřený > `ibkr_hist` > `tasty_trades` > `tasty_candle`, živý zápis historickou hodnotu naopak nahradí vždy). Doplnění enginu (start, re-backfill, díra setupu) se zapisuje po souvislých blocích a blok musí sedět na měřené minuty téže seance po stranách v toleranci 0,3 %, i z večera předchozí partice (`deepbars.plan_engine_backfill`, totéž ověření jako `scripts/backfill_bars.py`). Medián přes celý den (do #1997) pustil partici bez měřených minut (neděle 29. 11. 2026 dostala po rollu hodinu H7) a den rollu s přepnutím ráno. Blok bez měřené minuty téže seance se zapíše, jen když seance leží po dni, od kterého je stažený kontrakt front podle pravidla rollu (`front_since`, okno `front_roll_days`; Rozhodnuto 22. 12.: B), takže start enginu po výpadku přes začátek seance noc doplní, den před rollem ne. Nezapsané bloky hlásí log `Backfill {sym} {den} ({původ}): nezapsáno N bloků`. **Bar minuty z tisků tasty za výpadku barů IBKR** (#1772, ADR-0025 dodatek 23. 11.): když dávka cyklu nemá bar IBKR minuty M−1, dostanou zápis do partice, push `price.{sym}`, detektor setupů, sondy T9 i paper bar z agregace tisků `TimeAndSale` front future (`compute/futures_bars`, `source = tasty_trades`) — jen úplný (spojení bez reconnectu od začátku minuty, první tisk streameru nejpozději v začátku minuty, tisk s časem za koncem minuty) a jen když stráž kontraktu nad posledními 30 páry IBKR × tasty (`contract_mismatch`, #1232) nehlásí jiný kontrakt; jinak mezera jako dřív. Pozdní bar IBKR minuty, kterou konzumenti už dostali z tasty, se nedoručí (log `Pozdní bar IBKR … nedoručen`). Bar z tasty přepíše v partici provizorní bar IBKR téže minuty zapsaný před výpadkem, takže partice nese tutéž minutu jako konzumenti (#1877). **Bar IBKR platí jen úplný** (#1876, ADR-0025 dodatek 23. 11., bod Úplnost baru IBKR): 5s bary musí minutu pokrýt od :00 do :55 bez díry. Jinak (start po reconnectu nebo `restart_bars`, useknutý konec, díra) jde minuta jako výpadek: bar z tasty, jinak mezera. Při mezeře se smaže i provizorní bar minuty v partici a díru doplní backfill z IBKR historical. Log `Neúplný bar IBKR {sym} HH:MM nepoužit (5s bary N/12, chybí …, objem V)` končí „minutu dodala tasty“ (INFO) nebo „minuta zůstává mezerou“ (WARNING). Každou celou hodinu log `Shoda barů {sym} IBKR × tasty za hodinu`, v `/status` `futures_bars.late_prints` a `spread_legs`. **Hlídač objemu barů** (#1919): když je medián poměru objemu tasty/IBKR za hodinu mimo 0,8–1,25 (`VOLUME_RATIO_BAND`, aspoň 10 minut s objemem IBKR), jde `WARNING` `Objem barů {sym} IBKR × tasty se liší` a na hraně upozornění `bar_volume_mismatch` do zvonku (Telegram ho zatím nemá, druh chybí v `PUSH_TOPICS`). Oba zdroje jsou tisky téže burzy a shodují se na 1,000. 30. 11. dal zdvojený stream `reqRealTimeBars` po reconnectu 0,500 šestnáct hodin bez upozornění. Stream barů a handler spotu má od #1919 jednoho vlastníka (`ibkr/underlying.UnderlyingSubscriptions`): start, `resubscribe` po reconnectu, vynucená obnova `resubscribe_now` i `restart_bars` po stall nejdřív zruší předchozí stream, takže pipeline má vždy nejvýš jeden. Hlídač `bars_stalled` sleduje dál jen stream IBKR; text upozornění řekne, že bar minuty dodává tastytrade. **Hlídání tiché ztráty barů** (`BarsStallDetector`): když ≥ `BARS_STALL_ALERT_MINUTES` (default 3) při otevřeném trhu nedorazí žádný 5s bar, odejde alert `bars_stalled` — i když stojí i spot (#1347: 3. 9. stál stream i spot 72 min bez alertu; text rozliší „spot přitom žije“ / „stojí i spot“) (typicky mrtvé TWS farmy po noční přestávce — pomáhá restart TWS); po návratu streamu alert `bars_recovered` + automatický re-backfill dnešního dne doplní díru. Při zavřeném trhu podle rozvrhu CME (pre-open, denní pauza) se detektor ani nekrmí (#1307). **Rekonstrukce děr z dxFeed Candle** (#617, v1.3): jednou po startu pipeline (`_candle_gap_backfill`, jen s běžící tasty větví) se pro aktuální seanci spočítají minuty, které IBKR historical nedodal, a doplní se z dxFeed `Candle` (historie od `fromTime`, bez pacing limitu) přes vlastní krátké spojení mimo živou datovou cestu — sdílený handshake `tasty/dxlink.py`. `backfill_gaps` výsledek ještě jednou filtruje na chybějící minuty, takže měřená minuta se nemá jak přepsat; selhání se jen zaloguje. ADR-0024 platí dál pro opční vrstvu (Greeks zpětně neexistují). Past z ADR-0027: streamer symbol se nesestavuje (`/ESU6:XCME` s hlubokým `fromTime` vrací rok 2016), bere se hotový z chain endpointu. UI doplněné minuty hlásí bannerem (sbírá se ze všech barů dne, ne jen z těch na ose snapshotů — večerní minuty Globexu na osu opcí nepadnou, #974). **Hlídka Greeks po settle** (#959): `greeks_watch_applies(expiry, now)` vypne `greeks_stalled` pro expirující řadu po jejím settle (`compute/settle.py`, DST-korektně) a detektor se nekrmí — vypořádaný řetěz se přestane kotovat legitimně (sekundární řada měla v téže vteřině plný počet) a pipeline nad ním běží až do půlnoci, kdy `expiry_expired` překlápí podle kalendářního dne. V tomhle okně nevznikají setupy (#1324): `SetupEngine._detect_new` se ptá `compute/setups.born_after_settle(runtime.expiry, now)`, jediného predikátu invariantu „setup se vztahuje k živé expiraci“. Hranice je settle expirace podle ADR-0039 bod 2 (`setup_settle_ts` → `expiry_settle_ts`: 16:00 ET, kvartální SOQ 9:30 ET), táž jako timeout setupu. Kromě okna šablony T3 (`minutes_to_expiry`) detektory expiraci nehlídají. Do rollu na settle tak na otevřeném Globexu v okně settle → 00:00 UTC 1–3 h denně žádný setup nevznikne (léto 20:00–24:00 UTC, zima 21:00–24:00 UTC, bez denní pauzy CME); skutečná oprava, roll expirace v settle, je #1331 — pipeline s ADR-0039 bod 2 zatím v souladu není (`expiry_expired` roluje běžnou expiraci podle UTC dne, sondy T9 `probes.probe_settle` a čas do expirace Dyn profilu počítají se `settle_ts`). Nečitelná `runtime.expiry` invariant vypne jen s `WARNING` v logu (1× za expiraci). Týž predikát vyřazuje historické řádky při čtení (`SetupsRepository`: `realized_since` pro brzdy a bránu, `closed_for_calibration`, `closed_since` pro sebekontrolu, `closed_between` pro kouče; souhrn je spočítá do `after_settle_count`) a replay `scripts/backtest_setups.replay` (backtest i walk-forward) v minutě po settle vlastní expirace nového kandidáta nevytvoří (minuty dál přehrává, otevřené setupy se vyhodnocují jako dřív; hranice `setup_settle_ts` místo dřívějších pevných 20:00 UTC). Zatím je nevyřazuje gamma útes `next_setups` (#1331). V DB řádky zůstávají.

**Vyhodnocení setupů po cestě ceny** (#1320, ADR-0004 dodatek 2026-09-30, čistá funkce `compute/setups.walk_setup_path`, sdílí ji živý `SetupEngine` i `scripts/recompute_setup_outcomes.py`): otevřený setup se uzavírá jen nad minutovými bary v pořadí, bez vynechané minuty; spot se nehodnotí nikdy (3. 9. 14:17–15:30 UTC stál stream i spot, engine 72 min „viděl“ rovnou čáru a první živý bar zapsal jako cíl místo stopu). **Cesta začíná za barem vstupu** — barem, jehož close je entry (poslední bar dávky cyklu: obvykle N−1, opožděný cyklus nese i bar N, NQ sbírá bary až po ES). Jeho ts jde do `context.entry_bar_ts`, odkud cestu po restartu začne engine i offline přepočet; řádky bez něj (před #1320, resp. vzniklé nad spotem do #1346) začínají za minutou N−1. **Dávka cyklu bez baru setup nevytvoří** (#1346): minuta jen vyhodnotí otevřené setupy, do historie detektoru ani feature logu nejde a toky (přírůstky volume) připadnou další minutě s barem; opožděný bar přijde v další dávce a detekce proběhne nad agregátem dávky (vstup = close posledního baru). Dřív se minuta sestavila ze spotu (O = H = L = C) a při zamrzlém spotu vznikaly setupy nad cenou, kterou trh neměl (ES 1004, NQ 1048, ES 1049). Takové historické řádky vyřazuje ze statistik trvalá značka `context.excluded` (kap. 12, `recompute_setup_outcomes.py --exclude`). Stop-first platí uvnitř jedné svíčky (#257), `closed_ts` = ts baru, který úroveň zasáhl. Když živá dávka cyklu na poslední vyhodnocený bar nenavazuje (výpadek streamu, restart, opožděné cykly), `SetupEngine` dotáhne bary z partic `derived/{sym}/bars` (`parquet_store.read_bars`, jen minuty do `now − 2`, rozdělanou minutu ne; běžná minuta partici nečte); táž minuta z živé dávky vyhrává. Chybí-li minuta běžícího trhu (`marketclock.is_market_closed`) a pozdější bar už existuje, je to **díra**: vyhodnocení čeká (log INFO „čeká na doplnění“) a engine si díru **sám vyžádá** (`request_bars` → `__main__.backfill_setup_gap`: IBKR historical UTC dnů díry přes zápisovou stráž `write_backfilled`, jedno doplnění naráz, jedna žádost na díru, log `Doplnění díry … pro vyhodnocení setupů: N barů`; bez spojení s IBKR se žádost odmítne bez pokusu o historical a zopakuje se příští cyklus, odpojení tedy v logu nedělá traceback, #2099). Re-backfill stall detektoru na to nestačí — bez pohybu spotu nečítá, takže při zamrzlém spotu (3. 9.) nepřijde; při výpadku celého IBKR díru plní doplnění z tasty. Na **každou** díru čeká engine nejdéle `PATH_GAP_WAIT` = 15 min (posun cesty čekání nuluje, další díra dostane vlastní čekání i žádost), pak ji přejde s `WARNING` „bary … se nedoplnily … výsledek neověřený“; přepočet takový výsledek později opraví nebo označí. Bez jediného dalšího baru setup jen čeká, nic se nevymýšlí. **Timeout** po settle vlastní expirace (`settle.expiry_settle`) = close baru, který v settle končí (v létě 19:59 UTC), `closed_ts` = settle. Důvod: výstupní cena platí v okamžiku settle a čas nezávisí na cyklu ani restartu, takže setup zůstane v seanci a obchodním týdnu své expirace (1031 se dřív uzavřel v pondělí po Labor Day a spadl do brzd dalšího týdne). Chybí-li bary až k settle, čeká se jako u díry, pak close posledního známého baru; bez jediného baru 0 R s `WARNING`. Víc setupů uzavřených v jednom kroku (dohnání díry, restart) se zapisuje **v pořadí barů**, ne vzniku — série stopů směru (#302) i cooldown kontra-setupu (#252 C) na pořadí závisí. Po restartu se cesta aktivních setupů přehraje od baru vstupu z partic, MFE/MAE tak zahrnou i minuty výpadku. Verze mechaniky se nemění (v5 měla takto hodnotit od začátku), historii srovná `scripts/recompute_setup_outcomes.py` (kap. 12). Svátky a zkrácené seance zná rozvrh od #1308 (ADR-0046); díru dělá jen mimořádné zavření. **Týmž krokem** (`walk_setup_path`) hodnotí od #1345 i sondy T9 (`probes.py`: cesta od baru vstupu, díra z partic `bar_reader` + čekání `PATH_GAP_WAIT`, timeout v settle expirace sondy, `closed_ts` = bar zásahu nebo settle), paper účet (`paper.py`: spot se nehodnotí nikdy, cesta orderu od vzniku / baru fillu, díra z partic + čekání, v settle seance výstup za close baru končícího v settle s `closed_ts` = settle, čekající order se v settle zruší) a replay backtestu i walk-forwardu (`scripts/backtest_setups.replay` a `replay_probes`: timeout v settle místo `active` #1369, díra v datech se přejde a spočítá ve sloupci `gaps`). Výsledky se se setupy srovnávají 1:1.

Odolnost: **reconnect nesmí umlknout** (#770): `_supervise()` je odolná smyčka nad `_try_connect()` — výjimka v iteraci (padlý odběratel stavu, selhaná resubskripce) se zaloguje a jede se dál, selhaná resubskripce jde rovnou na reconnect; **watchdog běží záměrně mimo supervisora** a křísí mrtvou smyčku (čítač `ConnectionManager.supervisor_restarts` — nenulová hodnota je nález, do logu jde jako vzkříšení supervisora), po `RECONNECT_STALL_ALERT_S` hlásí `connection_stall` (18. 8. byl engine 8 h offline bez jediného řádku). ConnectionManager watchdog (heartbeat 30/15 s + exponenciální reconnect + plná resubskripce — **vč. spot tickeru a realtime barů podkladu** přes `on_resubscribe`), spot fallback last → marketPrice → close (start i o víkendu), discovery s timeoutem a retry (sec-def farm výpadky), výjimka v cyklu nikdy neshodí smyčku, pacing guard historical requestů (≤60/10 min, dedup, priorita).

### Role stroje: aktivní a prohlížení (#1847, #1848, ADR-0063 body 2, 3 a 12)

Každý stroj (PC, server) má roli **aktivní** (sbírá a zapisuje) nebo **prohlížení** (jen
čtení). Stav i nastavení stroje leží v `data/local/`. Ten adresář patří stroji: úplná záloha
ho vynechává a obnova ho nepřepisuje (kap. 6).

| Soubor | Obsah | Zapisuje | Čte |
|---|---|---|---|
| `instance.json` | `role` (`active` \| `viewer`), `epoch` (celé číslo ≥ 0), `changed_at` (UTC ISO 8601 se `Z`) | bootstrap serveru (kap. 14), API `PUT /instance/role` | engine, news-engine, API, CLI |
| `instance_settings.json` | adresa IBKR `ibkr_host`, `ibkr_port` (1–65535), `ibkr_client_id` (0–999); `ibkr_on_server` (true/false, služba Gateway #1850); `peer_url` (adresa UI druhého stroje `http(s)://…`, jeho API je pod `/api/`) | API `PUT /settings/{klíč}`, migrace z PG při prvním startu API | engine (adresa IBKR), API, úloha aktualizace PC (`{peer_url}/api/instance`, #2006, kap. 13.6) |
| `engine_stopped.json` | `stopped_at`, `epoch`, `role_changed_at`, `last_written_minute` (symbol → minuta), `flushed` | engine při přechodu do prohlížení a po SIGTERM (#1849) | orchestrace přepnutí (#1808), `/status` v prohlížení |
| `versions/<služba>.json` | `service`, `build_sha` (revize image, `dev` = lokální build), `started_at` | engine, API, news-engine a frontend (#1807) při startu procesu (v obou rolích); `ops` revizi nehlásí, běží krátkodobě v image API (dodatek ADR-0063 bod 13 z 22. 12.) | `GET /instance` |
| `requests/<druh>.json` | poslední požadavek z UI: `id`, `kind` (`update_pc` \| `ibkr_login` \| `sync_snapshot`), `state` (`pending` → `running` → `done` \| `failed`), `requested_at`, `updated_at`, `detail` (u `sync_snapshot` ve stavu `done` id snímku) | API `POST /instance/requests`, výsledek `PUT /instance/requests/{druh}` | úlohy hostitele: `update_pc` úloha GEXLens update-pc na PC (#2006, kap. 13.6), `ibkr_login` služba Gateway serveru (#1992, kap. 14), `sync_snapshot` služba snímku serveru (F19b #2067, kap. 14); `GET /instance` |
| `gateway_state.json` | stav IB Gateway serveru (#1850, #1976): `state` (`running` \| `stopped`), `reason` (`active` = role aktivní a přepínač zapnutý, Gateway přihlášená; `login` = služba Gateway spustila login a čeká na potvrzení pushe IB Key; `awaiting_login` = po 3 nepotvrzených pushích Gateway stojí a čeká na přihlášení; `unresponsive` = kontejner běží, API Gateway neodpovídá (#1992), od kdy říká `changed_at`; `viewer`; `ibkr_off` = přepínač „IBKR na serveru“ vypnutý; `error` = stav stroje nejde přečíst nebo zásah selhal, Gateway zůstala, jak byla), `detail` (důvod chyby, `push IB Key 2/3`), `pushes` (počet startů Gateway v kole loginu, každý = jeden push), `push_at` (UTC, poslední start; po loginu zůstává kvůli nedělnímu loginu), `alerted` (upozornění „čeká na přihlášení“, u `unresponsive` „restart nepomohl“ odešlo), `liveness_at` (UTC, restart kvůli živosti, po kterém API ještě neodpovědělo; první odpověď ho vymaže, #1992), `changed_at` (UTC, poslední změna; beze změny se soubor nepřepisuje) | služba Gateway serveru (`scripts/gateway-control.ps1` přes `python -m gexlens_engine.instance gateway-state`, kap. 14) | `GET /instance` (přeposílá beze změny) |
| `idle.json` | stav nečinnosti (F9b #2011); tvar určí ta fáze | hlídač serveru (F9b) | `GET /instance` (přeposílá beze změny) |

**Bez `instance.json` je role aktivní** a PC se chová přesně jako před #1847. Engine
i news-engine čtou roli **na začátku každé minuty**.

**Engine aktivní** běží jako dřív. `/status` nese navíc `role`, `epoch`
a `last_written_minute`, tedy minutu posledního doběhlého cyklu po symbolech. Při zavřeném
trhu nebo bez dat ta minuta nemusí mít řádek v partici.

**Engine v prohlížení:**
- nepřipojuje IBKR ani tasty, nespouští sweep ani joby;
- nic nezapisuje do `data/` ani PG (kromě revize služby `data/local/versions/engine.json` při startu procesu, #1848), neposílá upozornění ani Telegram;
- každou minutu publikuje `/status` s poli `engine: viewer`, `connection: null`,
  `last_tick_ts: null`, `role`, `epoch`, `last_written_minute` a `stopped_at`
  (poslední dvě z `engine_stopped.json`).

`connection` je schválně `null`: API bere každý text kromě `connected` jako výpadek IBKR
a při otevřeném trhu by poslalo upozornění i na Telegram (`AlertEngine.observe_connection`).

UI od F21a (#1853) ukazuje ve stavové liště „Prohlížení“ a `IBKR: —` místo „Stale“, nad hlavičkou
banner s poslední zapsanou minutou a odkazem na `peer_url` a zápisové prvky vypnuté (kap. 8
„Režim prohlížení v UI“). Status s `role: viewer` API
**nahradí celým snímkem** (`StatusStore.replace`, #1848), takže čísla posledního aktivního běhu
(greeks, tasty, lines…) z `/status` zmizí. Aktivní engine posílá jen změněná pole a ta se
slučují jako dřív.

**Přechod aktivní → prohlížení** se projeví na začátku další minuty (≤ 60 s):
1. rozběhnutá minuta je v tu chvíli dopsaná, partice se zapisují hned (kap. 6);
2. engine dopíše recordery s vlastní periodou (tisky tasty, stín CumΔ), strop 30 s;
3. odpojí IBKR;
4. zapíše `engine_stopped.json` (`flushed: false` = dopsání selhalo, detail v logu);
5. nahradí se novým procesem (`os.execv`), který naběhne v prohlížení. PID ani kontejner se
   nemění a `RestartCount` neroste.

Nový proces je jediná cesta, po které z aktivního běhu nic nezůstane: supervisor IBKR by se
sám znovu připojil, hlídače by hlásily výpadek a úlohy na pozadí by zapisovaly.

**Přechod prohlížení → aktivní** je start jako dnes v témže procesu. Bez IBKR proběhne
degradovaný start z cache discovery přes tasty (#1153) a na IBKR engine přejde sám.

**news-engine** v prohlížení nezaloží nic: žádné schéma, collectory, klasifikaci, push ani
zápis do PG. Aktivní běh skončí do minuty po přepnutí do prohlížení (`instance.watch_role`),
SIGTERM funguje jako dřív.

**Poškozený soubor** se nehádá:
- při startu engine i news-engine skončí chybou (engine kódem 1 přes `_guarded_main`). Restart
  policy je zkouší znovu a důvod je v logu;
- za běhu platí poslední přečtená role a chyba jde do logu každou minutu;
- neplatná hodnota v `instance_settings.json` (prázdný host, port mimo 1–65535, clientId mimo
  0–999) je chyba stejně.

**Nastavení stroje** přebíjí `.env` i hodnoty ze Settings v PG (past #446/#992), takže obnova
DB z druhého stroje adresu IBKR nepřepíše. Engine ho čte při startu a při každém čtení
nastavení z PG. Bez souboru se nic nemění (adresa IBKR z PG jako dřív).

Od #1848 (Rozhodnuto 2. 12. v #1094, body 1 A a 3 A):
- **Se souborem stroje se adresa IBKR z PG nebere vůbec.** Klíč, který v souboru chybí, má
  hodnotu z `.env` (u enginu v compose `GEXLENS_IBKR_HOST: host.docker.internal`), ne z DB.
  Obnova DB z druhého stroje by jinak doplnila cizí hodnotu: PC má v PG `ibkr_port 4001`,
  server nic, takže při migraci PC → server by engine serveru šel na port TWS PC.
- **Settings UI zapisuje** `ibkr_host`, `ibkr_port`, `ibkr_client_id`, `ibkr_on_server`
  (bez klíče zapnuto; čte ho služba Gateway serveru, kap. 14) a `peer_url` stávajícím `PUT /settings/{klíč}` do souboru, ne do PG, a probudí engine
  (NOTIFY jako u ostatních nastavení). `GET /settings` je ukazuje ze souboru. Neplatná hodnota
  je 422 a soubor se nezmění; `null` klíč odebere (pak platí `.env`).
- **Jednorázová migrace:** bez souboru ho API založí při startu (a při prvním čtení Settings
  nebo `/instance`) z adresy IBKR v PG, převedené stejně jako ji engine z PG používal
  (`runtime_settings.connection_values`: text a desetinné číslo převede, port a clientId sevře
  do mezí, prázdný host vynechá). Vznik souboru je značka, že migrace proběhla: PC dostane
  `{"ibkr_port": 4001}`, server prázdný soubor, kam se engine připojuje, se nezmění. Obnova
  na cíl bez souboru stroje založí prázdný soubor (kap. 14), aby API při startu nepřevzalo
  adresu z obnovené DB zdroje.
- **Zápis ze Settings je přísnější než dřív:** port mimo 1–65535, clientId mimo 0–999, text
  místo čísla nebo prázdný host vrátí 422 a nic se neuloží. Dřív se hodnota uložila do PG
  a engine ji tiše sevřel do mezí (port 0 z prázdného pole jako 1), tedy připojení jinam, než
  ukazovaly Settings.
- **API a engine se nasazují i vracejí spolu** (pin `GEXLENS_IMAGE_TAG`, kap. 3): API s #1848
  a engine bez #1847 by změny adresy IBKR ze Settings psalo do souboru, který engine nečte;
  API bez #1848 s enginem #1848 by je psalo do PG, kterou engine se souborem stroje nebere.
- **Revize služeb:** engine, API a news-engine při startu zapíšou `versions/<služba>.json`. Je to
  jediný zápis enginu v prohlížení a patří stroji, ne datům. Frontend (#1807) zapisuje
  `versions/frontend.json` skriptem `docker/frontend-version.sh`, který image nginx spouští
  z `/docker-entrypoint.d/`; frontend k tomu má mount jen `data/local/versions` a selhání zápisu
  jeho start nezastaví. `ops` revizi nehlásí (`null`): nemá stálý proces a noční záloha ho pouští
  v image běžícího API, takže jeho revize je revize API. Stálý proces nevznikne ani se
  synchronizací: snímek teď spustí požadavek (dodatek ADR-0063 bod 13 z 22. 12., F19b #2067).

**Dotaz na roli** pro úlohy hostitele (#1857):

```
docker compose exec engine python -m gexlens_engine.instance role   # vypíše active nebo viewer
python -m gexlens_engine.instance role --data-dir data               # mimo kontejner
```

Exit 0 s rolí na výstupu, exit 2 s chybou na stderr. Výchozí adresář je `GEXLENS_DATA_DIR`,
jinak `./data`.

**Úlohy hostitele podle role** (#1857; Rozhodnuto 3. 12. v #1094, body 1 A a 2 A; tabulka
v kap. 13.6). Skripty se ptají funkcí `Get-MachineRole` a `Resolve-RoleAction`
ze `scripts/lib/DockerHost.ps1`:
- Role se čte příkazem výše Pythonem z `.venv` repa (`--data-dir <repo>/data`), stejně jako
  rozvrh trhu v `Test-MarketClosed`. Parser je jen v Pythonu. Do kontejneru (`docker exec`)
  se nechodí, protože hlídač roli potřebuje právě tehdy, když Docker neodpovídá, a engine
  s poškozeným souborem neběží.
- Walk-forward a záloha PG běží jen v roli aktivní. V prohlížení skončí s hláškou v logu
  (exit 0), záloha ještě před hlídkou „dump starší než 36 h“.
- Hlídač Dockeru čte roli jen při výpadku. V prohlížení Docker restartuje a upozorní
  (Noční údržba), ale na spojení enginu s IBKR nečeká a „sběr dat stojí“ nehlásí. Brána
  zavřeného trhu (`is_market_closed`) zůstává.
- Úklid, kompaktace VHDX a update-offhours roli nečtou.
- **Roli nejde přečíst** (poškozený `instance.json`, chybí `.venv`, Python spadne nebo do
  60 s neodpoví): upozornění Noční údržba s důvodem a úloha běží jako na aktivním stroji.
  Hlídač chybu zapíše do logu a připojí ji k upozornění na výpadek, takže na Telegram jde
  jen s ním (otevřený trh, jednou za incident).
  Na aktivním stroji tak noční záloha PG nevypadne. Na stroji v prohlížení proběhne nanejvýš
  zbytečný dump nebo report.
- Nanečisto: `pwsh -File scripts/docker-watchdog.ps1 -DryRun` vypíše roli a co hlídač při
  výpadku udělá. `-DataDir <adresář>` čte roli z `<adresář>/local/instance.json` jinde než
  v `data/`, takže roli stroje nemění.

**Změna role** jen na výzvu vlastníka; orchestraci přepnutí přidá #1808:

```
curl -X PUT http://127.0.0.1:8010/instance/role -H "X-GEXLens-Token: $GEXLENS_API_TOKEN" \
     -H "Content-Type: application/json" -d '{"role": "active", "peer_epoch": 0}'
```

- aktivace (z prohlížení) nastaví epochu na max(vlastní, `peer_epoch`) + 1, tedy nad poslední
  známou epochu druhého stroje (ADR-0063 bod 6);
- přechod do prohlížení epochu nemění, táž role nic nezapíše (`"changed": false`);
- bez tokenu 401; poškozený `instance.json` je 500 s textem chyby a opravuje se ručně;
- engine roli převezme na začátku další minuty, API hned (`/status` a WS `status`).

Když API neběží, zapisuje se soubor celý najednou (dočasný soubor a `mv`) jako vlastník souborů
`data/` (uid 10001) a epocha se při aktivaci zvedá. API ruční změnu uvidí do 5 s.

**API v prohlížení je jen pro čtení** (ADR-0063 bod 2, #1848). Zápisové metody (`POST`, `PUT`,
`PATCH`, `DELETE`) vrátí **409** `{"detail": "Tento stroj je v režimu prohlížení — zapisuj na
aktivním stroji", "role": "viewer", "active_url": <peer_url nebo null>}`. Projdou jen:
- `/instance*` (stav stroje, požadavky z UI), `/sync*`, `/switch*` (#1851, #1808), `/backup*`;
- `POST /internal/status` (engine v prohlížení publikuje stav);
- nastavení stroje `PUT /settings/{klíč}` s klíčem z tabulky výše.

Ostatní `/internal/*` v prohlížení vrací 409 (engine v prohlížení stejně nepíše), stejně jako
`POST /news/{id}/explain` (volá Gemini a zapisuje cache). Čtení a WebSocket se nemění.
Inventura všech zápisových endpointů s rozhodnutím je v `api/tests/test_instance_api.py`
(`WRITE_ENDPOINTS`): nový endpoint bez zařazení test shodí. Poškozený `instance.json` při
startu API odmítne nevyjmuté zápisy s 503; za běhu platí poslední přečtená role jako v enginu.

**Server:** bootstrap mu založil roli prohlížení (kap. 14). Engine před #1847 roli nečetl
a server sbírá jako test (ADR-0063 bod 12). **Do migrace má server roli `active`** jako
výjimku testu (vlastník 2. 12., Rozhodnuto 2. 12. v #1094, varianta A dodatku ADR-0063
bod 12). **Před nasazením enginu s #1847 na server** se jeho `instance.json` po dotazu
vlastníka přepíše na `active` s epochou o 1 vyšší: s API z #1848 přes `PUT /instance/role`
(viz výše), jinak celý soubor najednou přes dočasný soubor a `mv` jako uid 10001. Jinak
engine na serveru po nasazení přestane sbírat a hrozí nečinnost instance Oracle.

### Řádné zastavení a navázání denního stavu (#1849, #1943, #1944, dodatky ADR-0024 2026-12-03 až 2026-12-05)

**SIGTERM** (`docker stop`, nasazení, `docker compose up -d` se změnou služby) je řádné
zastavení aktivního běhu:
1. signál jen nastaví příznak a probudí čekání smyčky (log WARNING „SIGTERM: engine dopíše
   minutu a recordery a skončí“), rozběhnutá minuta doběhne a dávky OI archivu se už nespustí;
2. na začátku další iterace týž `stop_active` jako přechod do prohlížení dopíše recordery
   (strop 30 s), odpojí IBKR a zapíše `engine_stopped.json`; se změnou role ho páruje
   `role_changed_at`, takže ho orchestrace přepnutí (#1808) nesplete s potvrzením přepnutí;
3. proces skončí kódem 0 bez teardownu asyncio (`instance.exit_process`, #779), log WARNING
   „Engine ukončen po SIGTERM“.

`compose.yml` (i `compose.dev.yml`) dává enginu `stop_grace_period: 120s`: cyklus ES + NQ trvá
až ~55 s a dopsání recorderů má strop 30 s. Výchozích 10 s by engine zabilo SIGKILL uprostřed
minuty. Kontejner má `init: true`: PID 1 je tini a SIGTERM předá Pythonu. Bez něj by Python
jako PID 1 signál bez vlastní obsluhy ignoroval (kernel) a do #1849 končil až SIGKILLem po
10 s. Před vstupem do minutové smyčky (start, discovery) a v roli prohlížení platí výchozí
SIGTERM a proces skončí hned, protože denní stav ještě nevznikl nebo se nezapisuje. Na Windows
mimo kontejner smyčka signály neobsluhuje (log WARNING při startu). Změna compose znamená, že
první nasazení s #1849 kontejner enginu znovu vytvoří, což `up -d --no-deps engine` dělá i tak.

**Navázání denního stavu.** Samostatný soubor se stavem dne nevzniká (Rozhodnuto 3. 12.
v #1094, 1 A): checkpoint jsou dnešní partice a PG. Pipeline založená uprostřed seance
(restart, pád, OOM, přepojení IBKR, změna spojení v Nastavení) navazuje vždy stejně a jen
z téže seance (okno `session_bounds`, obě UTC partice, #1002, #1390):
- CumΔ a CVD podkladu z `flow`, pod v5 i net objem z `netflow` (#638, #232, #1460, #1603;
  pod v6 se netflow nepíše, #1667), stín CumΔ z `cumdelta_dx` (#1070);
- **denní obálku striků** aktivní i sekundární expirace (#1940): striky poslední minuty,
  kterou pipeline v seanci zapsala (minuta s řadou `levels`; snímky extended větve tasty se
  nepočítají). Log INFO „Pásmo ES 20261203 navázáno z partic seance: 7215–7615 (81 striků)
  místo 7125–7525 kolem spotu“. Bez minuty v seanci (start seance, nová expirace), při obálce
  širší než `GEXLENS_STRIKE_RANGE_MAX_POINTS` (WARNING) a při chybě čtení (ERROR s tracebackem)
  zůstává spot ± `GEXLENS_STRIKE_RANGE_POINTS`. Roll v settle s předáním sekundáru (#1460)
  se nemění. Změna šíře obálky v Nastavení (`strike_range_points`, pipeline se překlopí)
  obálku nenaváže: nová šíře platí hned kolem spotu jako dřív. Dřív restart uprostřed seance
  postavil obálku znovu kolem spotu a levels skočily bez tržní příčiny (3. 12. ES total_gex 0DTE +61 → −340, put wall 7250 → 7175).
- **stav detektoru setupů** (#1943), jednou při založení pipeline mimo minutový cyklus:
  - historii detektorů (až 400 minut) z feature logu `derived/<symbol>/features` aktivní
    expirace. První živá minuta vidí celou historii seance, takže podmínky bez CumΔ (průraz
    a reclaim, ATR, EMA, pin) nečekají na zaplnění lookbacku. Podmínky nad CumΔ (divergence
    T1, momentum T6, konfluence kontra-režimu) čekají, až jejich okno přejde restart: tisky
    okna restartu chybí, takže první živá minuta nese mezeru CumΔ (ADR-0057). Log INFO
    „Setupy ES 20261218: historie detektorů navázána z feature logu seance (128 minut,
    18:00–20:07 UTC, čtení 31 ms, #1943)“. Po rollu začíná historie prázdná, nová expirace
    v seanci řádky nemá;
  - z PG `setups` cooldown šablon, 45min cooldown po stopu kontra-režimu (#252 C), sérii stopů
    a 90min blokaci směru (#302), jen ze setupů aktivní expirace: roll v settle začíná od
    nuly jako dosud a jako přehrání backtestu, restart v pauze naváže setupy nové expirace
    z hodiny po rollu (Rozhodnuto 4. 12. A v #1094). Log INFO „Setupy ES: stav seance
    navázán ze setupů (#1943) — cooldown šablon failed_break 20:00, série stopů long 3,
    blokace směru long do 21:30“ (časy UTC);
  - ohlášené brzdy (#1185): denní nebo týdenní brzda se po startu znovu neohlásí, když ji
    symbol v seanci už ohlásil, tedy když platila při vzniku jeho setupu nebo po uzavření jeho
    obchodovatelného setupu (Rozhodnuto 4. 12. B v #1094). Jinak se ohlásí u první takové
    události po startu, stejně jako bez restartu. Log INFO „upozornění na brzdu daily_brake
    v seanci už odešlo — znovu se nepošle“;
  - obnovené otevřené setupy nesou `tradeable` a kontra-režim (z `gex_regime` kontextu
    jako při vzniku), takže jejich uzavření spustí kontrolu brzd a cooldown po stopu jako
    v živém běhu.

  Chyba čtení feature logu nebo PG se ohlásí jako ERROR s tracebackem („…nejde přečíst —
  historie detektorů začíná prázdná“, „…cooldowny, série stopů a blokace směru začínají
  prázdné“, „…upozornění na brzdu se po startu může zopakovat“). Dotčená část pak začne
  prázdná jako před #1943 a pipeline běží dál.
- **maximum objemu seance, tendenci, stav mapy a sondy T9** (#1944, `daystate.restore_day_state`),
  jednou při založení pipeline mimo minutový cyklus. Řady expirace se berou jen z minut
  pipeline: po settle od minuty po settle, protože před rollem novou expiraci psal sekundár.
  - Maximum denního kumulativu objemu per kontrakt (#1602) ze `snapshots` minut s `levels`
    dostanou tracker CumΔ, setupy i tendence. Restart je mezera: první hodnota kontraktu jen
    založí stav a propad feedu pod maximum z doby před restartem tok nedá. Přehrání backtestu
    počítá totéž (Rozhodnuto 5. 12. A v #1094).
  - Tendence (pravidla v5): hystereze pásma z PG `tendency` téže seance i v rollu, okno
    10 min z `flow` a cen minut, okno 30 min (zdi, ATM IV) z `levels` a `snapshots`. Cena
    minuty je close baru minuty před ní (Rozhodnuto 5. 12. A). Sklon CumΔ po restartu
    uprostřed seance dál 10 minut chybí, protože CumΔ přes restart je mezera.
  - Stav mapy: start uprostřed US RTH dostane vzorky minut RTH před startem, takže agregát
    po settle nese celý den.
  - Sondy T9: aktivní sondy z PG `setup_probes` se dohodnotí z barů v particích do zásahu
    nebo timeoutu v settle své expirace. Sonda bez čitelné expirace se uzavře stavem
    `closed_void` bez výsledku (Rozhodnuto 5. 12. A). Log INFO „Sondy T9 ES: převzato
    3 aktivních sond z DB“ a WARNING „sonda 10 bez čitelné expirace … uzavřena closed_void“.

  Log INFO „ES 20261204: stav seance 2026-12-04 navázán z partic a PG (#1944) — maximum
  objemu 202 kontraktů, okna tendence 12/12/31/31 minut (tok/cena/zdi/IV), hystereze …
  minut, vzorky stavu mapy 340, okno expirace od 2026-12-03 23:00 UTC, čtení … ms“.
  Čtení trvá v kontejneru 0,3–0,6 s, první v procesu ~2,4 s (`scripts/measure_day_restore_1944.py`).
  Chyba čtení partic nebo PG je ERROR s tracebackem („…denní stav z partic seance nejde
  přečíst“, „…tendence seance nejde přečíst“, „…aktivní sondy nejde převzít z DB“). Dotčená
  část začne prázdná a pipeline běží dál.

Díra zůstává dírou: minuty mezi poslední zapsanou a první novou se nedokreslují a první
minuta po startu nese `catch_up` (popisek „od HH:MM“ v UI). Nenavazuje se deduplikace hranových
alertů (po restartu nejvýš jeden alert navíc na druh) a rozpracovaný průchod OI archivu (start
ho přečte znovu, zápis je idempotentní). První živá minuta po startu má toky opcí 0, protože
restart je mezera i s navázaným maximem objemu (#1602, #1774). Celá inventura je v dodatcích
ADR-0024 2026-12-03 až 2026-12-05.

### Provozní upozornění při zavřeném trhu (#1307)

Engine běží i o víkendu, v denní pauze CME (po–čt 16:00–17:00 CT) a o svátcích:
sweep, OI archiv i hlídače. Mimo seanci ale TWS nedodává Greeks ani kompletní
kotace, IBKR po páteční uzávěrce neposílá cenu a CME nepublikuje OI. To není
porucha. Do #1307 to hlídače nerozlišovaly: 26. 9. 2026 chodilo
`oi_refresh_failed` pro ES i NQ à 30 min, `spot_fallback` po nočním reconnectu
DXLink a `strikes_stalled` po sobotním rollu.

Všechny hlídače níže berou jeden predikát „očekávají se data?" z rozvrhu
`compute/marketclock.is_market_closed` (ADR-0023, DST-korektně; stejný vzor
jako signály #968 a hlídač tasty streamu #1228). Od #1308 (ADR-0046) zná rozvrh
i svátky a zkrácené seance z pravidel NYSE (`compute/settle`: `us_market_holidays`,
`is_early_close`): o Vánocích, Novém roce a Velkém pátku je Globex zavřený,
o ostatních svátcích obchoduje do 12:00 CT, zkrácená seance (den po Thanksgiving,
Štědrý den, 3. 7.) končí v 12:15 CT a settle i US RTH v 13:00 ET. O Vánocích tak
neodejde ~26 upozornění `feed_crosscheck`, o Thanksgivingu ~12. Hranu zavřeno → otevřeno
zjišťuje pipeline jednou v `run_minute`, před sweepem.

| Upozornění | Při zavřeném trhu | Po otevření (neděle / po pauze 17:00 CT) |
| --- | --- | --- |
| `wide_oi_stale` (#1611) | Nepočítá se: o víkendu a o svátku CME nepublikuje (`wide_oi_published` null) a v denní pauze brána trhu alert nepustí. | V obchodní den po 07:00 CT + 60 min, jen při otevřeném trhu a nejvýš jednou za den; křídla, která tasty obnoví později, už znovu nehlásí. |
| `oi_refresh_failed`, `oi_missing` | Obnova ani retry neběží, selhání jde jen do logu. Zůstává jediné čtení na začátku nového UTC dne: runtime čte OI podle UTC dne, víkendová mapa by jinak OI neměla. | Chybějící OI (nebo nefinální snímek po okně) se čte hned — hrana otevření natáhne čítač retry. Upozornit smí jen obchodní den CME po publikačním okně: v neděli CME nepublikuje, snímek neděle se neobnovuje a selhání jde do logu. První upozornění po víkendu tak přijde nejdřív v pondělí po 07:00 CT. |
| `spot_fallback` | Nepřepíná se. Fallback z doby před uzávěrkou drží do návratu IBKR. | Ticho IBKR se měří od okamžiku otevření, ne od pátečního ticku. |
| `greeks_stalled`, `strikes_stalled` | Detektory se nekrmí. | Hrana otevření vynuluje repair kola a backoff scheduleru (aktivní i sekundární řetěz) a stav obou detektorů. Čítače BS fallbacku zůstávají: kontrakt bez TWS greeks dostane BS dopočet z čerstvých kotací hned prvním sweepem. |
| `bars_stalled` + obnova streamu | Detektor se nekrmí (pre-open: indikativní kotace se hýbou, TRADES bary nevznikají). Stav se nenuluje. | Stall ze seance skončí `bars_recovered` a re-backfillem díry. |
| `bar_volume_mismatch` (#1919) | Jen log. Rozhoduje poslední minuta hodinového souhrnu: souhrn ve 22:00 UTC patří k hodině před denní pauzou a upozornit smí. | První souhrn po otevření (00:00 UTC po neděli i po denní pauze) se počítá jen z minut seance. |
| `greeks_bs_fallback` + remediace (#877, #1309) | Hodiny epizody se pozastaví (`BsFallbackWatcher.observe(market_closed=True)`): bez alertu, bez hodinových připomínek a bez resubscribe/reconnectu — TWS mimo seanci model greeks nepočítá. Epizoda nekončí: ohlášení i počet remediačních pokusů nuluje jen skutečný návrat za otevřeného trhu, takže trvalá porucha dostane nejvýš 2 zásahy za celou epizodu, ne každý Globex večer (#877 C). Podíl pro `/status` se měří dál. | Nový otevřený úsek: připomínka nejdřív po 15 min otevřeného trhu (první sweepy jedou z BS, než TWS model naběhne), délka v textu = součet otevřených úseků („… min otevřeného trhu“); zbývající pokus remediace nejdřív 30 min × pořadí pokusu od otevření. Epizoda ohlášená před zavřením skončí zprávou o návratu, pokud greeks chodí. |
| `vol_concentration` (#208, #1309) | Nehledá se. Objem kotací je zmrzlý z poslední seance a po sobotním rollu se nový sekundární řetěz plní postupně (26. 9. 00:05 UTC „7900C 19,7× medián" nad 10 snímky s páteční volume). Sekundární sweep běží dál. | Beze změny, první minutou po otevření. |
| `feed_silent` (#1228, #1604) | Hlídač celého streamu ani hlídač opčního univerza nezasahují (ticho není porucha) a epizoda končí. | Ticho univerza instrumentu se měří nejdřív od openu seance, takže poslední event z pátku nebo z pauzy zásah nespustí; univerzum nové expirace po rollu od okamžiku změny. Prahy jsou stejné jako v seanci. |
| `feed_crosscheck`, `chain_fallback`, `feed_probe` | Křížová kontrola vrací `quiet` a nuluje série. dxFeed posílá snímek posledních hodnot při resubskripci i přechodu seance, takže „tasty čerstvé" tu nic nedokazuje. | Série od nuly, prahy beze změny. |
| `tasty_grant_invalid` (#2103) | **Výjimka, hlásí se** (rozhodnutí vlastníka 27. 12. 2026, jako hlídka RSS #1451): reaguje na výslovné odmítnutí grantu `400 invalid_grant`, ne na ticho, a grant je potřeba vyměnit před otevřením. Při vzniku a pak nejvýš jednou za 24 h, dokud stav trvá. Přechodné chyby obnovy (5xx, síť) alert nedávají. | Beze změny: otevření alert neopakuje, připomínka jde 24 h po předchozím. |
| `connection_stall`, `disconnect` (API) | Jen log (watchdog enginu), API hranu výpadku nenatáhne. | Trvá-li výpadek, `connection_stall` nese celou délku a `disconnect` odejde s prvním statusem po otevření. |
| `competing_session`, `subscription_error` | Chyby 10197 a 354 jdou do diagnostiky (`/status`), do alertovacího prahu ne, takže nespotřebují ani cooldown. | Práh se plní od nuly; drží-li mobil feed i po otevření, ohlásí se to do pár minut. |
| `degraded_start`, `instrument_error` | Jen log. Sobotní roll v 00:00 UTC se kryje s denním odpojením IBKR. | Trvající výpadek ohlásí `disconnect`; setup instrumentu se po cooldownu zkusí znovu a jeho selhání se ohlásí. |

**Při otevřeném trhu se nic neumlčuje** („Otevřený trh = vidět vše"). Jediná
změna v seanci jsou OI alerty. Jsou **hranové**: jednou za (symbol, den) a znovu
až po úspěšném čtení. A čekají na **publikační okno**: v noci před 07:00 CT
dodává IBKR předpublikační čísla, takže selhání jde jen do logu. Kdyby se
ohlásilo, spotřebovalo by hranu dne a skutečná porucha „okno proběhlo, OI pořád
nedorazilo" by se neohlásila. Retry běží à 30 min dál, další selhání jdou do logu.

**Svátky rozvrh nezná** (ADR-0023 bod 4): v den celodenního zavření CME vypadá
trh jako otevřený. Tam platí datové proxy (spot fallback nepřepne, když mlčí
i tasty; křížová kontrola je `quiet`, když mlčí oba) a hranové alerty. OI, Greeks
a striky tak stojí nejvýš jedno upozornění na druh. **Dvě cesty ale svátek
nepokrývá:**

- `feed_crosscheck` „Oba zdroje mlčí … uvnitř US RTH" (#1228) se opakuje po
  cooldownu 15 min, protože `outside_us_rth` svátky nezná. Celodenní svátek
  (Vánoce 25. 12.) to je ~26 upozornění. Thanksgiving 26. 11. (pauza od
  12:00 CT) dá ~12 a 27. 11. (uzavření ve 12:15 CT) ~11.
- `spot_fallback` přepne, když DXLink po reconnectu pošle snímek posledních
  hodnot a tasty tím vypadá živě.

Řešení čeká na rozhodnutí v #1307.

Log: `Trh ES otevřel (rozvrh CME) — repair a backoff stav ze zavřeného trhu
vynulován`, `oi_refresh_failed ES: trh je zavřený (rozvrh CME) — bez upozornění,
jen log: …`, `oi_missing ES: CME pro tento den OI ještě nepublikoval (před oknem
nebo víkend) — bez upozornění, jen log: …`, `degraded_start ES: trh je zavřený
(rozvrh CME) — bez upozornění, jen log: …`, `IBKR spojení chybí N min, trh je ale
zavřený (rozvrh CME) — bez upozornění`. Testy: `engine/tests/test_instruments.py`
(minutové sekvence pátek → pondělí po okně, neděle 16:59 a 17:00 CT, denní pauza,
konec DST 1. 11., Vánoce), `test_scheduler.py`, `test_subscription.py`,
`test_spot_fallback.py`, `test_crosscheck.py`, `test_connection.py`,
`api/tests/test_crud_alerts.py`.

### Obchodní den místo kalendářního (#1309)

`trading_session_date` vrací v sobotu a v neděli před otevřením Globexu
kalendářní den bez seance a OI archiv i partice mají klíče podle UTC dne včetně
víkendu. Kdo na den váže US open, settle, publikaci OI nebo srovnání „proti
předchozímu dni", ptá se jediného predikátu `compute/settle.is_trading_session`
(po–pá mimo svátky NYSE; frontendový protějšek `instrument/tz.isTradingSessionIso`;
kalendář svátků z pravidel, #1308, ADR-0046). Sdílí ho epizody sentimentu (ADR-0037), scénáře a verdikty
dne, publikace OI (`_oi_published`), backfill EM respect, pokrytí hlubokých barů
(`deepbars.task_is_covered`), PDC verdiktu dne a scénáře (`scenario_auto._settle_close`,
hranice `settle_ts` — po zkrácené seanci 13:00 ET, #1595), okno
remediace BS (`marketclock.outside_us_rth`), dny Forward GEX
(`gexforward.trading_days_until_friday`) a ve frontendu EOM expirace
(`expiry.ts`), termín scénáře a „včerejšek" Briefingu, grafu a deníku (`tz.previousTradingSessionIso`,
PDC v `api/briefing.previousSessionRange` s hranicí `settleMs` — protějšek `_settle_close`, #1596):

- **ΔOI** (`GET /oidelta`, `/chain`, `/replay` → `oi_prev`, T6): základem je
  poslední archivovaný **obchodní** den (`OIEodRepository.latest_trading_day_before`),
  pondělí se srovnává s pátkem. Víkendové klíče archivu jsou kopie pátku
  (sobota, neděle před otevřením) nebo už pondělí (neděle po otevření), takže
  pondělí proti neděli dávalo 21. 9. 2026 u většiny expirací ΔOI = 0 a hlas ΔOI
  ve verdiktu dne ES (0DTE) „převaha put" místo „převaha call". `/oidelta`
  navíc počítá změnu jen na stranách, které nesou oba archivy (obálka se liší:
  sekundár 160 striků, aktivní ~560); součty OI jsou z aktuálního archivu celé.
  O víkendu ukazuje pátek proti čtvrtku.
- **FA validace a ranní kalibrace α** (#232) běží jen v obchodní den a párují
  volume/netflow posledního obchodního dne s ΔOI do dneška. Den se řeže začátkem
  denní přestávky 16:00 CT (`marketclock.daily_close_utc`: v létě 21:00 UTC,
  od konce US letního času 22:00 UTC; do #1460 pevně 21:00 UTC, takže v zimě by
  poslední hodina Globexu vypadla). Sobotní běh dřív
  ukládal bod „pátek → sobota" (ΔOI ≈ 0) a dedup dne pak zablokoval poctivý bod
  „pátek → pondělí". Starší bod `fa_validation` s víkendovým `next_day`
  (19 řádků od 24. 7. 2026, naposledy 25. → 26. 9.) dedup nepočítá
  (`FaValidationRepository.exists`), takže pondělní běh bod pátku přepočítá
  a upsert víkendový řádek přepíše; ostatní zůstávají jako audit (tabulku nic
  jiného nečte). `fa_alpha_history` `next_day` nemá, víkendový bod (18. a 25. 9.
  2026, medián 0 → α beze změny, #1172) proto dál blokuje bod téhož pátku.
- **Platný den a dopočet FA validace** (#1544, #1668, `collect_fa_validation`):
  ranní job projde posledních 5 obchodních dnů (`fa_validation.recent_sessions`,
  `CATCH_UP_SESSIONS`) a dopočítá seance, které bod nemají. Den, kdy job neběžel
  (výpadek enginu, archiv bez finality), tak dopočítá další běh (bod NQ 8. → 9. 10.
  2026 chyběl). Bod seance D páruje objem D s ΔOI archivů D → další obchodní den;
  chybí-li archiv jednoho z nich, bod nevznikne (dřív se objem D pároval s ΔOI
  přes dvě seance). Objem a platný den bere ze snímků stejně jako kalibrace ρ
  (`fa_validation.snapshot_session_volumes`, ADR-0061 bod 3):
  - objem strany = maximum kumulativu v seanci do řezu ze dvou UTC partic (dřív
    poslední hodnota v partici dne D, NULL jako 0);
  - den, jehož snímky končí víc než 5 min před koncem obchodu nebo mají mezeru
    nad 10 min, bod nedá ani nezamkne (log „FA validace … snímky končí 14:18,
    obchod do 21:00 UTC — den bez bodu (#1668)“; 9. 10. 2026 dal useknutý den
    open-ratio NQ 4,9);
  - strana se snímkem bez objemu v posledních 5 min před koncem obchodu je
    „nevíme“, ne tichá strana s objemem 0 (NQ 29. 9. 2026: objem NULL
    18:16–21:33 UTC); log bodu ji počítá jako „bez objemu u řezu“.

  Body uložené před #1668 v tabulce zůstávají; přehrát je jde
  `scripts/recompute_fa.py` (níže).
- **FA validace a kalibrace α jen nad finálním OI snímkem** (#1314,
  `InstrumentPipeline._run_fa_jobs`): dřív běžely hned po prvním archivu dne
  v 00:00 UTC, tedy nad OI před publikací CME (07:00 CT) — ΔOI ≈ 0
  (`doi_abs_sum` 0 u ES/NQ 22.–24. 9.) a denní dedup pak bod zamkl. Teď se
  počítají až nad snímkem se dvěma shodnými čteními po publikačním okně
  (`oi_final`); do té doby se jen propíše uložená α do runtime. Symbol bez
  kalibrace po bodu s mediánem ≤ 0 už nedostane `fa_alpha` s α 0 (jen řádek
  historie s `alpha_after` 0 = nekalibrováno) — tak vznikla NQ α = 0 a FA vrstva
  NQ byla vypnutá. Historii opraví `scripts/recompute_fa.py` (dry-run → report
  `{data}/reports/recompute-fa-*.md`, `--apply` po potvrzení): přehraje tytéž
  funkce den po dni nad finálními archivy (filtr stran níže tedy zdědí), dny se
  snímkem pořízeným před publikací přeskočí jako neověřitelné, nic nemaže.
  Report má u α starý/nový počet stran a sekci „Body v produkci bez nového
  přepočtu“ (body, které přehrání nevytvoří — `--apply` je nechá beze změny);
  logy vyřazených stran vypisuje na INFO. Přehrání počítá zdrojem mechaniky
  kódu, proto srovnává jen body a stav α téhož zdroje (`source`, #1590): body
  midpointu po bumpu v6 nejsou „staré body“ tiskové α.
- **Jen strany změřené po publikaci** (#1605, `measured_oi_pair`,
  `OIEodRepository.measured_values_for`; varianta B+, vlastník 19. 10. 2026):
  finalita potvrzuje jen univerzum IBKR čtení, proto kalibrace α i FA validace
  berou jen strany, jejichž všechny řádky (přes série) jsou změřené po
  publikačním okně svého dne, a to v obou dnech:
  - **strana D+1** jen z IBKR měření po publikaci D+1 (`captured_ts ≥
    oi_publication_utc(D+1)`);
  - **strana D** z IBKR měření po publikaci D, nebo z tasty řádku
    (`captured_ts` NULL) s `tasty_captured_ts ≥ oi_publication_utc(D)`
    (`include_tasty`). Tasty obnoví hodnotu i čas jen při změně OI, takový řádek
    tedy nese publikaci D. Tasty řádky s časem před publikací D (07:00 CT =
    12:00 UTC v létě, 13:00 UTC v zimě) vypadnou. **Limit (#1626, varianta A,
    vlastník 19. 10. 2026):** `Summary.openInterest` nese publikaci D už kolem
    01:45–01:55 UTC dne D (měřeno 19. 10. 2026: hodnota po 02:10 UTC = IBKR po
    publikaci ve všech porovnaných kontraktech) a po 12:00 UTC se obvykle nemění,
    takže se znovu nezapíše. Strana D z tasty proto projde jen výjimečně (změna
    OI přes den) a B+ v praxi dává totéž co B — data se nekazí, strana bez
    měření je „nevíme“. Na
    straně D+1 by stejné pravidlo znamenalo „ΔOI ≠ 0“: vypadly by skutečné nuly
    a α by se vychýlila nahoru. FA validace navíc vyřadí stranu D z tasty, která
    nemá řádek ve snímku D (leží mimo univerzum IBKR, volume je neznámý, ne 0);
    log ji počítá jako „D tasty bez volume“.

  Strana se smíšenými sériemi se počítá, jen když je změřená každá série.
  Strana, kterou archiv nese z tasty bez obnovy po publikaci nebo z IBKR čtení
  před publikací, je „nevíme“, ne ΔOI 0 (#1172): klíče se zužují na průnik obou
  dnů (u FA validace volume i OI před/po), takže chybějící hodnota nedá ΔOI =
  −oi_before. U IBKR řádku se `tasty_captured_ts` nečte: IBKR razítkuje
  začátkem cyklu, ne časem zápisu, a řádek tasty → IBKR nese oba časy; IBKR
  řádek chrání stráž v SQL. Log bodu uvádí počet stran s |net| ≥ 25 a kolik
  jich vypadlo bez měření po publikaci (rozpad D+1 / D) a kolik započtených
  stran nese D z tasty („D tasty“; FA validace obdobně obchodované strany).
  Expirace bez takových stran se neukládá ani nezamyká (log „bez stran
  změřených po publikaci v obou dnech“) a zkusí se znovu — bod se tak častěji
  dopočítá až při rollu v settle (nová pipeline má `oi_final=False`, finalita večer znovu spustí FA
  joby nad archivem rozšířeným o doarchivaci obálky); `recompute_fa.py`
  přehrává archiv z konce dne, shodne se proto s večerním bodem. Do #1605 nesly
  takové strany předchozí publikaci a ΔOI přesně 0: NQ měl od 5. 10. 2026
  medián přesně 0 v 7 z 8 bodů.
- **FA od mechaniky v6: `OI + ρ·objem seance`** (#1665, ADR-0061; bump #1403).
  Pod v5 se nic z toho nemění (`OI + α·net`, kalibrace α výše).
  - **Odhad:** `OI_est = OI_ráno + ρ·V`. V je objem strany za seanci, tedy maximum
    denního kumulativu IBKR (`SessionVolumes` v `CumDeltaTracker`, #1602): pokles
    a návrat feedu ho nezvětší, restart ho převezme z prvního kumulativu a roll
    v settle drží maximum sekundáru. Znaménko toku nevstupuje, odhad je na každé
    obchodované straně ≥ měřené OI (zavírání pozic model nevidí). Jediná funkce
    zůstává `compute/flowoi.oi_estimate` (FA levels, FA Dyn GEX, řada `oiest`).
    FA se píše jen v minutě, kdy řetěz nesl objem IBKR. Mezera trade větve ji nezastaví,
    fallback řetězu na tasty (`volume` NULL) je mezera FA místo zmrzlého V (ADR-0061
    doplněk 24. 10., ADR-0057 bod 4).
  - **Kalibrace ρ** (`storage/fa_calibration._collect_rho`) po finálním OI archivu
    jako α: řetěz, který byl **celou seanci D sekundárem** (první expirace po D,
    #1580; D+2 ho nenahradí), ΔOI jen ze stran změřených po publikaci v D i D+1
    (#1605), V = maximum kumulativu strany ze snímků `snapshots/{sym}/{exp}/`
    v seanci D (17:00 CT předchozího dne → řez 16:00 CT, dvě UTC partice). Bod =
    medián ΔOI/V přes strany s V ≥ 25 (aspoň 5 stran), dál EMA λ 0,3 a sevření
    do [0, 1]; medián ≤ 0 ρ ani počet dnů nemění (bod jde do historie). Řada
    `netflow` pod v6 nevzniká a značka `netgap` je zrušená (#1667).
  - **Platný den ze snímků** (`compute/facalibration.session_volume_coverage`,
    ADR-0061 bod 3). Bod nedá seance, jejíž snímky řetězu:
    - chybí;
    - končí víc než 5 min před koncem obchodu (`SNAPSHOT_END_TOLERANCE_MIN`; konec
      = řez, při zkrácené seanci a svátku začátek zavřeného trhu, 12:15 / 12:00 CT);
      příklad 9. 10. 2026 s daty do 14:18 UTC;
    - mají za otevřeného trhu mezeru delší než 10 min (`SNAPSHOT_GAP_MAX_MIN`).
      Sekundár píše jen každý `GEXLENS_NEXT_EXPIRY_SWEEP_EVERY`. cyklus (3 → běžná
      mezera 2 min, občas 3–7).

    Strana, jejíž poslední objem (ne-NULL) je starší než 5 min před koncem obchodu,
    je „nevíme“ (#1668): strana z tasty fallbacku bez objemu i strana, která vypadla
    z pásma. Nebere se 0 ani starší maximum (NQ 29. 9. 2026, 30 640 C: objem 24
    v 18:09 UTC, pak bez objemu až do řezu). Log bodu: „Kalibrace ρ ES 20261023
    2026-10-22: N stran s V ≥ 25, vyřazeno … bez měření po publikaci, … bez objemu
    u řezu“, den bez bodu „… — den bez bodu (ADR-0061 bod 3)“.
  - **Archiv bez publikace** (`archive_without_publication`, #1952 a #1965, pro ρ i α):
    rozhodují strany řetězu s IBKR měřením v archivu D proti týmž kontraktům
    předchozího obchodního dne (`OIEodRepository.ibkr_vs_previous_day`, víkend se
    přeskočí). Když CME OI za D−1 nevydá, ΔOI D+1 − D sčítá tok dvou seancí proti
    objemu jedné. Stráž „archivy shodné“ hlídá jen dvojici D a D+1.
    - **Částečná publikace** (#1965): seance D bod nedá, když se ze stran do 1 %
      od podkladu (`NEAR_UNDERLYING`; podklad = medián `und_price` řádků expirace
      dne) změnilo méně než 15 % (`MIN_NEAR_CHANGED_SHARE`). Platí, pokud je takových
      společných stran aspoň 10 (`MIN_NEAR_SIDES`). NQ 4. 12. 2026: u podkladu 0 z 96
      změněných, na křídlech 18 ze 116. V historii 4. 8.–9. 12. 2026 stráž vyřadí
      NQ 14. 8., 18. 8. a 4. 12. a ES 20. 8. a 4. 12.; nejnižší propuštěný podíl má
      NQ 17. 9. (23 %) a ES 14. 10. (71 %). Log „Kalibrace ρ NQ 20261207 2026-12-04: archiv
      2026-12-04 nenese novou publikaci OI u podkladu (IBKR strany do 1 % od podkladu
      změněné proti 2026-12-03 ve 0/96, práh 15 %, #1965) — bod se neukládá“.
    - **Žádná změna** (#1952): pod 10 stranami u podkladu (den bez `und_price`)
      seance bod nedá, když se strany řetězu nezměnily ani jednou (ES 4. 12. 2026:
      archiv 12-04 = 12-03 ve 2 032 z 2 032 řádků, běžně se shoduje 43 %). Log
      „… nenese novou publikaci OI (IBKR strany shodné s 2026-12-03 ve N/N, #1952)“.
    - Bez předchozího dne nebo bez společných stran se nerozhoduje. Zpětný dopočet
      (`scripts/recompute_fa_rho.py`) volá tutéž funkci. Značka `ibkr_oi_published`
      ve `/status` (#1952 C) rozhoduje touž funkcí `archive_carries_publication`
      (#1981), chip proto ukáže i částečnou publikaci.
  - **Dopočet promeškaných dnů** (`pending_rho_sessions`, #1668): ranní job projde
    seance po posledním bodu symbolu (`last_history_day`, bod jakéhokoli zdroje)
    až do předchozí seance, v pořadí dnů (EMA), nejvýš 5 (`CATCH_UP_SESSIONS`,
    společné s FA validací).
    Den starší než poslední bod se nedopočítá (EMA by šla mimo pořadí), starší
    mezeru dorovná zpětný dopočet. Dedup `history_exists` zůstává.
  - **Stav a historie** v `fa_alpha` a `fa_alpha_history` se `source = 'volume'`
    (`ratio_buy` a `ratio_sell` NULL). Sloupec `source` je aditivní ADD COLUMN přes
    `ensure_schema` enginu i API (na PostgreSQL `IF NOT EXISTS`; NULL = midpoint).
    Stav jiného zdroje (α z midpointu, α z tisků) se bere jako nekalibrovaný: první
    bod ρ jde přímo a historie zůstává. Stav s 0 dny bere první bod přímo i pod v5.
  - **FA vrstva jede až po 5 dnech ρ** (`FA_MIN_DAYS`, `fa_calibration.live_alpha`),
    do té doby 0, i bez stavu. Výchozí `GEXLENS_FLOW_OI_ALPHA` platí jen pod v5;
    pod v6 bez nastaveného ρ (start před prvním obnovením, chyba DB) platí 0
    (`EngineRuntime.fa_alpha`). Log „FA ES vypnutá do kalibrace ρ z objemu:
    n/5 dnů (ADR-0061)“. Stavová lišta ukáže „FA nekalibrováno n/5“ z `/fa/alpha`
    (`source`, `min_days`), s kalibrací badge „FA ρ=… · n dní“ (#1666). Frontend v režimu FA kreslí
    minutu se snímkem bez FA řad (oiest, levelsfa, gexprofilefa) jako mezeru —
    nedrží poslední FA profil ani nepřejde na měřené OI (ADR-0057 bod 4).
  - **Zpětný dopočet ρ** `scripts/recompute_fa_rho.py` (ADR-0061 bod 5): přehraje
    tutéž kalibraci den po dni od `--from` (výchozí 25. 9. 2026) do paměťové DB,
    takže FA jede hned od bumpu.
    - Dry-run píše report do `--out` (mimo `data/`), PostgreSQL čte v read-only
      transakci. Report má body po dnech, pokrytí seance (poslední snímek,
      nejdelší mezera, strany bez objemu u řezu), medián bez pravidla mezery,
      srovnání s #1612 a body, které `--apply` přepíše.
    - `--apply` (po potvrzení `ano` nebo `--yes`) zapíše body do `fa_alpha_history`
      (upsert podle symbolu a dne, takže bod midpointu téhož dne přepíše; Rozhodnuto
      24. 10. = a) a stav `fa_alpha` se `source = 'volume'`. Opakovaný běh zapíše totéž.
    - **Pořadí v pauze s bumpem:** záloha PG (`scripts/backup-postgres.ps1`) →
      nasazení enginu v6 → `--apply`. Dřív ne: engine pod v5 zdroj stavu nečte,
      vzal by ρ jako α pro `α·net` a ranní job v5 by na něj navázal EMA a stav
      přepsal zdrojem midpoint. Návrat na v5 po `--apply` (pin image): stav
      `fa_alpha` z dumpu před bumpem.
    - Spuštění z hostitele (URL se skládá z `GEXLENS_PG_PASSWORD`, nikdy se
      nevypisuje, vzor `walkforward-nightly.ps1`): `python -I
      scripts/recompute_fa_rho.py --data data --from 2026-09-25 --out <adresář>`
      s `GEXLENS_HOST_DATABASE_URL=postgresql+psycopg://gexlens:…@127.0.0.1:55432/gexlens`.
    - Dry-run 24. 10. 2026: NQ ρ 0,314 (16 bodů z 21 seancí, průměr denních
      mediánů 0,329, rozbor #1612 0,339), ES ρ 0,236 (16 z 21, 0,259 proti 0,255).
      Bez bodu: 29. 9. (strany bez objemu u řezu), 8. 10. (mezera 20:42 UTC),
      9. 10. (useknutý), 13. 10. (výpadek 03:10–08:01 UTC).
  - **Roll v settle mezeru netu nedělá** (varianta C, ADR-0057 doplněk 20. 10.; týká
    se CumΔ a netu v trackeru, řada `netflow` pod v6 nevzniká, #1667):
    - Řetěz D+1 si nechá tracker sekundáru. Nová pipeline ho převezme v další
      iteraci orchestrátoru. Do té doby do něj tečou tisky přes trasy, které pod
      tisky nesou tracker svého řetězu, a plán tasty subskripcí drží TimeAndSale
      D+1 dál (čekající předání).
    - Pásmo nového aktivního D+1 pokryje i striky sekundáru (přes roll jen roste,
      výjimka z ADR-0002 bod 3), takže tisky chodí na všech stranách, které sekundár
      měřil. Širší pásmo drží celou seanci D+1; delší je jen sweep křídel.
    - Net navazuje bez mezery, včetně tisků od posledního cyklu sekundáru (každý
      N-tý cyklus). První minuta aktivního D+1 je měřená, když vzorky pokryjí
      hranici; výpadek v neuzavřeném okně sekundáru udělá mezeru z prvního řádku.
    - CumΔ symbolu navazuje z flow aktivního řetězu a nese tok až od vzorku minuty
      rollu. Mezera rollu v CumΔ pod v6 zaniká. Maximum objemu seance (V) předání
      drží (`CumDeltaTracker.promote`).
    - Log předání: „Roll ES: aktivní řetěz 20261020 převzal tracker sekundáru
      (net N stran) — tisky bez mezery (#1460)“.
    - Nevznikne-li pipeline hned po rollu (spojení, chyba setupu, cooldown), tracker
      propadá s varováním „pipeline nevznikla hned po rollu — tracker sekundáru …
      propadá“. První minuta nového trackeru je mezera (NULL ve `flow`), stejně jako po
      restartu procesu; V pak naváže z prvního kumulativu.
- **Verdikty dne** (#1091, #1595, ADR-0035 dodatek 2026-10-17): zapisuje **jen engine** —
  `DayVerdictWriter` (`verdict_writer.py`) v minutovém cyklu každého symbolu s pipeline,
  v obchodní seanci od jejího začátku (17:00 CT předchozího dne) do US openu: do
  open − 15 min každých 5 min (minuty :00, :05, …), v [open − 15 min, open) každou minutu.
  `BriefingVerdictRepository.upsert_verdict` drží jeden řádek (`session_date`, `symbol`;
  `ON CONFLICT` na `uq_briefing_verdicts_session_symbol`): `created_at` = první zápis,
  `updated_at` = poslední, přepis mění jen `verdict`, `score`, `votes`, `rules_version`,
  `updated_at`; platí poslední stav před openem. Jediná stráž `settle.verdict_writable(session,
  now)` = `is_trading_session` ∧ now < `us_open_ts` (9:30 ET — táž hranice jako základ pohybu
  ve vyhodnocení, #1585); ověřuje ji úložiště **skutečným časem zápisu**, ne minutou cyklu —
  cyklus 9:29, který doběhne po openu, dostane `VerdictFrozenError` (log info) a nezapíše.
  Víkend a svátek NYSE: žádný řádek; `BriefingVerdictCollector` o víkendu neběží a víkendový
  verdikt nevyhodnocuje. Neúplný výpočet (selhalo čtení API, runtime nemá levels nebo
  tendenci — první minuta po restartu; tendenci jen při `GEXLENS_TENDENCY_ENABLED`) uloží
  seznam chybějících vstupů do `missing` (např. `["gamma útes: HTTP 500"]`) a přepíše jen
  neúplný řádek — úplný nikdy (#1595 e1). Engine, API a frontend se nasazují i vracejí
  společně (ADR-0035 dodatek bod 9).
  Bez platné ceny (≤ 0, NaN) se minuta nezapíše. Pod mechanikou v6 (#1600) pipeline místo
  staré ceny předá None: hlas overnight je „bez dat“, řádek neúplný (`missing`: „spot: poslední
  cena … stará N s“) a automatický scénář nevznikne (oddíl „Degradovaný start a co ještě přebírá tasty“, ADR-0057 doplněk 23. 10.). Čtení vstupů z API má strop 20 s
  (`VERDICT_READ_TIMEOUT_S`, běžně ~2,4 s na symbol) — po něm se minuta nezapíše (log warning),
  aby visící API nezdrželo minutový cyklus sběru dat. Vstupy (PDC = RTH close, spot enginu,
  aktivní expirace, svíčky) a řez verze 3 podle data viz ADR-0035 dodatek.
  `POST /briefing/verdicts` (zápis z Briefingu do seance 16. 10. 2026) je odstraněn.
  Scénáře dne viz #1173 v kap. 4.

Testy: `engine/tests/test_instruments.py` (archiv pá–po, vol koncentrace),
`test_runtime.py` a `test_bsfallback.py` (BS hlídka: víkend, pauza, nedělní
otevření, max 2 remediace přes denní pauzy), `test_favalidation.py` (víkendový
řádek neblokuje pondělí), `test_facalibration.py`, `test_marketclock_rth.py`,
`test_gexforward.py`, `test_scenario_auto.py`,
`test_briefing_verdicts.py` (upsert verdiktu a stráž: od openu, víkend, svátek, řádek
s výsledkem), `test_verdict_writer.py` (kadence, stráž časem zápisu, neúplný výpočet, cena,
víkend a svátek, zimní čas), `test_settle.py` (`verdict_writable`), `test_dayverdict_golden.py` (parita
s dosavadní TS implementací), `api/tests/test_api.py` (`/oidelta` pondělí proti
pátku), `test_briefing_api.py`.

### Plán opce QQQ ze scénáře dne (ADR-0062, epika #1738)

**Snímky řetězu QQQ** (`tasty/plan_chain.py`, ADR-0062 K4 C) pořizuje engine každou obchodní
seanci (`is_trading_session`, víkend a svátek NYSE ne) úlohou `plan_chain_loop` v tasty větvi.
Jsou dva: **9:15 ET** pro vznik plánu se scénářem dne (F1c #1768) a **9:31 ET** pro přecenění
(F1a #1740, F2c #1769). Nové IBKR market data lines nebere žádné.

**Snímek 9:31 ET:**

- **9:30:30 ET** načte řetěz QQQ z REST a odebere podklad QQQ.
- **9:31:00 ET** vezme mid QQQ a spot NQ ze spotu pipeline (IBKR → 5s bar → tasty). To je stav
  na konci minuty 9:30, tedy poměr NQ/QQQ z poslední uzavřené minuty před hranicí.
- Expirace: **0DTE** = dnešní, dokud žije (`equity_expiry_open`). **1DTE** = nejbližší expirace
  po seanci, která je obchodní seancí (pátek → pondělí, svátek se přeskočí).
- Pásmo **±3 %** kolem ceny QQQ v obou expiracích (~170 kontraktů) se odebere jako účel
  `plan_chain` z rezervy ad-hoc (kap. 2, `GEXLENS_TASTY_ADHOC_RESERVE_ENTRIES`).
- Snímek čeká, až je úplný, nejdéle 40 s od hranice (ADR-0062 K4 bod 7, rozhodnuto 9. 11.).
  Úplnost se posuzuje podle toho, co plán z řetězu čte:
  - 0DTE: ATM straddle na strike nejbližším ceně QQQ má zaplacený call i put (EM);
  - 1DTE: pro call i put má kontrakt s |delta| nejblíž 0,25 oba sousední striky pásma s kotací
    (hlavní a záložní varianta);
  - OI má aspoň 90 % kontraktů pásma v každé expiraci.
  Podíl kotací za celé pásmo jde jen do logu: 9. 11. v 9:15 chyběla jen ITM, kterou plán nečte.
  Snímek 9:31 přesto čeká i na 90 % kotací pásma, protože jeho partice 1DTE drží Σ profil QQQ
  do konce dne. Snímek 9:15 na ně nečeká: kotace z náběhu by mezitím stárly k limitu 90 s.
- Kotace přijaté před US openem se nepočítají. OI musí nést publikaci dne seance: cache tasty
  stavy nemaže a dnešní 0DTE byla včera 1DTE, takže Summary přijaté před openem může nést starší
  publikaci. Počítá se OI ze Summary přijatého po openu, nebo ze Summary s `dayId` = den seance
  i před openem (#2082). Kontrakty, které trvale odebírá jiný účel (ad-hoc pohled QQQ z watchlistu,
  extended), totiž Summary po openu nedostanou, protože OI se od rána nezměnilo; na serveru tak byl
  snímek od 8. 12. neúplný. Jiné OI dostane řádek jako chybějící. Důvod neúplnosti zní
  „OI dne seance n/N“ (do 22. 12. „OI po openu“).

**Snímek 9:15 ET** (opce QQQ se od 19.–20. 10. obchodují i v ranní seanci 7:30–9:25 ET) má
stejné expirace, pásmo, pravidlo úplnosti a limit 40 s. Liší se pravidly čerstvosti (Rozhodnuto 5. 11.
v #1738):

- Feed čas kotace nenese (`bidTime` a `askTime` = 0, sonda `scripts/probe_qqq_quote_time_1768.py`).
  DXLink při odběru pošle poslední známý stav, před openem i ten z close. Kotace a greeks se proto
  počítají, jen když se po odběru změnily aspoň dvakrát: event z odběru plus aktualizace
  (`TastyContractState.quote_changes` a `greeks_changes`). Event se stejnými hodnotami, například
  po reconnectu, se nepočítá. Greeks bez aktualizace nahradí IV z mid (#547).
- **9:13:30 ET** načte řetěz, odebere podklad a z první živé ceny QQQ hned i pásmo. Na aktualizace
  tak zbývá 90 s do hranice, tedy limit stáří kotace. **9:15:00 ET** vezme mid QQQ a spot NQ.
- OI se počítá jen ze Summary s `dayId` = den seance (pole `dayId` v odběru Summary). Že nese
  dnešní publikaci, ukázalo srovnání s OI po openu v 9:31: na PC 9. 11.–22. 12. stejná hodnota
  u všech společných kontraktů v 55 párech snímků (#2082).

Oba snímky:

- Řádky obou expirací vzniknou v jednom okamžiku, až potom se zapisují, takže `stale_age` není
  záporné. Řádky (štítek minuty 9:15, resp. 9:31) zapíše `build_snapshot_rows` do standardních
  partic
  `snapshots/QQQ/{expirace}/{den}.parquet`, OI bez hodnoty do `oimissing`. Partice se nemažou
  (ADR-0029). Pak se subskripce uvolní. Otevřený ad-hoc pohled QQQ píše tutéž partici 0DTE,
  zápis jedné partice je proto pod zámkem (`_PartitionBuffer`).
- Ad-hoc pohled QQQ tak má každou obchodní seanci v seznamu dní a 1DTE s minutami 9:15 a 9:31.
  Σ profil (`/profile/QQQ/aggregate`) sčítá poslední minutu každé expirace, takže 1DTE v něm
  od 9:31 do konce dne drží OI vážené deltou z 9:31, mezi 9:15 a 9:31 z 9:15 (stáří Σ profil
  neukazuje, #1760).

Log enginu: „Snímek řetězu QQQ 9:15 ET pro plán (#1740, #1768) seance …“ (a totéž s 9:31 ET)
s kotacemi, OI a řádky obou expirací, cenami, poměrem a stavem `úplný`. Kontrakty pásma bez řádku
jsou v závorce podle důvodu, např. `(bez řádku: 1 změna po odběru (< 2) 642P 643P; starší 90 s
650P)`:

- 9:15: „bez změny po odběru“, „1 změna po odběru (< 2)“ (obvykle jen event z odběru se stavem
  z close; odebírá-li kontrakt i ad-hoc pohled QQQ, je to skutečná aktualizace),
  „starší 90 s“;
- 9:31: „bez kotace“, „kotace před openem“, „starší 90 s“;
- oba: „kotace bez řádku“ (bid, ask nebo IV z mid).

`NEÚPLNÝ: důvod` jde jako warning jen při otevřeném trhu: řetěz nebo podklad chybí, chybí ATM
straddle 0DTE nebo soused kontraktu |delta| 0,25 v 1DTE (např. „1DTE 20261110: call |delta|
0,25 = 673: soused 674 bez kotace s IV a delta do 40 s od 9:15 ET“), OI pod 90 % do limitu
(u 9:15 „OI dne seance“), žádný platný řádek, spot NQ chybí, probuzení po hranici (uspaný
hostitel). Zmeškaný snímek se nedohání: start enginu mezi 9:15 a 9:31 ET pořídí jen snímek 9:31, start po 9:31 ET žádný.
Hned při startu zaloguje „seance … v tomto běhu bez snímku 9:15 ET (a 9:31 ET)“, warning jen při
otevřeném trhu. Nasazení v pauze Globexu tak dá INFO. Naměřené řádky se zapíšou i z neúplného
snímku. Výsledek `PlanChainSnapshot` nese snímek (`slot`), řádky, ceny, poměr, čas, podíl kotací
a OI a chybějící kontrakty podle důvodu. Snímek 9:15 jde do vzniku plánu (níže, F2b #1742),
snímek 9:31 do přecenění (níže, F2c #1769). Ověření: partice
1DTE dne nese minuty 9:15 a 9:31 a `/status.tasty_symbol_breakdown.plan_chain` je po snímku 0.

Čistá funkce `compute/option_plan.build_option_plan` (#1741) převede auto-scénář NQ na plán
opce QQQ 1DTE. Volá ji vznik plánu v 9:15 ET (níže, F2b #1742) a sestavení plánu bez opce
v 9:31 ET (F2c #1769). Po close ji volá i vyhodnocení (F3 #1748, „Vyhodnocení plánu po close“ níže). Pravidla verze 1 (`RULES_VERSION`, ADR-0062 K3 A, K6 B, K11 A):

- **Vstupy:** scénář (`dayverdict.AutoScenario`) a úrovně NQ v minutě vzniku
  (`dayverdict.LevelInputs`: flip, call/put wall, těžiště, ONH/ONL, PDH/PDL, PDC). Dál poměr
  NQ/QQQ z poslední uzavřené minuty obou před vznikem, spot QQQ, řádky řetězu QQQ 0DTE a 1DTE
  (tvar `SnapshotRow`), parametry účtu (`AccountParams`, bez výchozí hodnoty v kódu), čas
  a volitelně 1m bary QQQ po vzniku.
- **Převod:** úrovně, vstup a cíle se dělí poměrem. Směr = směr scénáře (long → call,
  short → put). EM = `emrespect.straddle_em` nad 0DTE.
- **Varianty:** hlavní = strike 1DTE s |delta| nejblíž 0,25, záložní = sousední strike dál od
  peněz. Každá nese bid/ask/IV/delta se zdrojem a časem kotace a model ceny v TP1/TP2
  (`gexfield.bs_price` s IV kontraktu, štítek „model z naměřené IV“).
- **Vstup A:** úroveň = nejbližší z {flip, ONH/ONL, PDH/PDL, call/put wall} proti směru
  do 1 EM od vstupu scénáře. Spoušť = 5min close za úrovní (test), pak první 5min close zpět.
  Okno trvá od prvního 5min close po US openu do exitu (settle − 15 min). SL = extrém od testu
  + 0,05 EM. Hledá se jednou a vstup B hlavní plán nemá. Vstupem jsou jen uzavřené 1m bary
  a 5min bar se použije, až je uzavřený.
- **P3 a P4 při spoušti:** SL i TP1 se oceňují v čase cíle 1 podle cesty, nejdřív ve vstupu
  a nejpozději v exitu (K11 A). „Přísně“ znamená SL v čase exitu. P4 = čerpání na SL + 0,2 EM
  v exitu, v $ i v % účtu. R:R < 2 = `neobchodovat`, čerpání nad `max_loss_usd` = `nad rozpočtem`.
  Při vzniku (bez barů) R:R ani SL ještě nejsou, protože SL závisí na extrému po testu (K12 A).
  Varianty tehdy čekají („čeká na vstup A“).
- **Verdikt varianty:** `obchodovat`, `neobchodovat — důvod` (rozpočet nenastaven, vstup A není,
  bez vstupu do exitu, P3, P4) nebo `čeká`. Plán obchoduje, když aspoň jedna varianta.
- **Mezery:** chybějící úroveň, řetěz 0DTE (EM, P1), řetěz 1DTE, záložní strike, poměr
  a spot jdou do `missing`, ne do odhadu (K4 a). Verdikt `neobchodovat` dají jen ty, bez kterých
  vstup nebo opce nejde: poměr, spot, EM, úroveň A a řetěz 1DTE. Plán nese i čas nejnovější
  kotace 0DTE (`chain_0dte_ts`, stáří EM a P1). `ValueError` dostane volající mimo obchodní
  seanci, s expirací 1DTE, která není následující obchodní seancí, a s kotací řetězu po čase
  vzniku plánu (pohled dopředu).
- **Stíny K10 B** jsou parametry téže funkce: `SHADOW_B` (vstup B = první 5min close za
  vstupem scénáře ∓ 0,05 EM a SL za nejbližší úrovní; P1 ho vyřadí, když největší kladná
  GEX QQQ 0DTE leží proti směru do 1 EM od spotu) a `SHADOW_WICK` (test úrovně knotem).
- **P5:** text doporučení podmíněného příkazu v TWS (cena QQQ → prodat opci).

Golden 2. 11. 2026: `engine/tests/golden/option_plan_1741.json`, test
`test_option_plan_golden_1741.py`. Dataset generuje `scripts/build_option_plan_golden_1741.py`
z partic a GET API. Řetěz 1DTE je v něm rekonstrukce (popis `readme_1dte`). Očekávaná čísla
počítá nezávisle skript přehrání #1756. Výsledek: vstup A 16:35 SEČ za 697,99, SL 699,66,
TP1 691,99, TP2 690,59, put 687 / 686. Při IV 31,4 % (ATM IV NQ 1DTE, AC) vychází R:R 4,45
(přísně 2,69) a P4 −70 $, při IV fixture 30 % R:R 4,61 (2,82) a P4 −65 $.

Naměřený golden (F6 #1750, Rozhodnuto 19. 11.): `engine/tests/golden/option_plan_measured_*.json`,
jeden soubor na uložený plán, test `test_option_plan_measured_1750.py` projde všechny. Dataset
generuje `scripts/build_option_plan_golden_measured.py --plan N` z `GET /option-plans/{id}`,
`GET /scenarios` a partic. Obsahuje naměřený řetěz 0DTE a 1DTE snímku 9:15, 1DTE snímku 9:31
a bary a kotace kontraktů od US openu do posledního rozhodnutí hlavního plánu i stínů,
nejpozději do exitu. Test zamyká vznik, přecenění, vyhodnocení F3 a živý stav F3b proti
uloženému řádku v PG. Pole závislá na účtu (verdikty variant a plánu při vzniku, třída
rozpočtu, `*_pct`) v datasetu nejsou. Verdikty a třídu rozpočtu test ověří se syntetickými
parametry, „% účtu“ plán ani výsledek nenese (#1842). Model ceny opce (SL, TP1, TP2,
přísné R:R, čerpání P4) skript přepočítá vlastním Black–Scholes, P&L výstupů přímo z kotací.
Shoda s PG je podmínka zápisu. Plán sestavený až v 9:31 ET skript zatím nezná a odmítne ho
výslovnou chybou. Den, kdy běžel F3b, test porovná přehraný živý stav s odeslanými
`live_alerts`. Den 16. 11. (plán #2, short, put 659 / 658): vstup A 15:50 SEČ za 670,56 pod PDL 671,69,
TP1 16:00, TP2 16:01. Obě varianty vyřadilo P3 (ask 2,55 a 2,34, R:R 0,61 a 0,58), hypoteticky
+44 $ na TP1 a +92 $ na TP2 na kontrakt hlavní varianty. Okno má 31 barů a 62 kotací (85 KB).
Den 24. 11. (plán #5, short, put 623 / 622, F6b #1859) je první naměřený den s odeslanými
`live_alerts` (F3b) a s kotací při vstupu. Vstup A 16:10 SEČ za 639,50 od call wall 640,94, TP1 16:20, TP2 16:29. Test
porovná přehraný živý stav s odeslanými přechody vstup, TP1 a TP2. Obě varianty vyřadilo P3
(ask 2,38 a 2,14, R:R 0,32 a 0,48), hypoteticky +41 $ na TP1 a +108 $ na TP2 na kontrakt
hlavní varianty. Okno má 59 barů a 118 kotací (92 KB).

**Vznik plánu v 9:15 ET** (`option_plan_job.OptionPlanMaker`, F2b #1742, ADR-0062 K2 A a K4 C
body 5 a 8) spojí dva vstupy, které přicházejí nezávisle:

- auto-scénář NQ po zápisu. Generátor NQ (`ScenarioGenerator.on_created`) předá id, scénář,
  úrovně NQ téže minuty a štítek minuty. 10. 11. měl scénář štítek 9:15 ET a zapsal se v 9:16:08 ET;
- ranní snímek 9:15 ET z `plan_chain_loop`, hotový nejpozději v 9:15:40 ET (10. 11. v 9:15:01 ET).
  Snímek 9:31 slouží přecenění (níže).

Spojení běží v samostatné úloze, minutový cyklus NQ na něj nečeká (#1337). Úloha čeká na snímek
nejdéle do **9:16:40 ET** (hranice + 40 s + 60 s rezervy, `snapshot_deadline`).

- **Úplný snímek a scénář se štítkem 9:15 ET:** čistá funkce z řádků snímku sestaví hlavní plán
  a stíny `SHADOW_B` a `SHADOW_WICK` (K10 B). Spot QQQ a poměr jsou z hranice 9:15:00. R:R, P3,
  P4 a rozpočet se při vzniku nepočítají, varianty čekají na vstup A (K12 A).
- **Bez opce s důvodem** (K4 bod 5, v 9:31 ho sestaví celý F2c #1769):
  - ranní snímek je neúplný („ranní snímek 9:15 ET neúplný: …“ s důvody snímku);
  - snímek nedorazil do limitu („… nedorazil do 14:16:40 UTC“), například po startu enginu po
    hranici nebo bez tasty;
  - pozdní scénář se štítkem jiným než 9:15 ET („pozdní scénář: štítek 09:17 ET …“). Plán by
    jinak míchal úrovně jiné minuty s řetězem 9:15;
  - restart: generátor po restartu v okně skončí na `exists_auto`, takže auto-scénář seance bez
    plánu najde `recover` při startu enginu („engine restartoval po vzniku scénáře …“). Po exitu
    seance (settle − 15 min) už plán nezakládá, nasazení v pauze Globexu proto plán ke
    scénáři za termínem obchodu nepřidá;
  - sestavení spadlo („plán se nesestavil (typ chyby: text)“), například při výpadku čtení
    `settings` z PG. Mezera je tak v tabulce, ne jen v logu.
- **Parametry účtu** jsou klíče `option_plan_account_usd` (jen pro „% účtu“)
  a `option_plan_max_loss_usd` (rozpočet P4 v $ na obchod) v tabulce `settings`. Čtou se
  v okamžiku plánu. Chybějící, prázdná nebo neplatná hodnota (ne kladné konečné číslo,
  `compute/option_plan.account_value`) = nenastaveno, varianty pak mají
  `neobchodovat — rozpočet nenastaven` a výchozí hodnota v kódu není (Q3 B). Zapisuje je
  `PUT /settings/{key}` se stejnou validací (#1743, kap. 4), v UI sekce Settings → Plán opce QQQ — účet (F5a #1746).
  Hodnoty se nelogují.
- **Uložení** jde do tabulky `option_plans` (kap. 6). Jeden plán na scénář, `create` při
  existujícím plánu nic nepřepíše. Pak přijde alert `option_plan_created` (symbol QQQ,
  `plan_id`, `scenario_id`) do zvonku. Na Telegram jde pod přepínačem „Plán opce QQQ“
  (`push_telegram_topic_option_plan`) s fotkou plánu a popiskem (F4c #1745, kap. 5).

Log enginu:

- INFO, např. z dat testu (řetěz 2. 11.) „QQQ: Plán QQQ #1 ke scénáři dne #35 (PUT, 9:15 ET):
  hlavní put 687 (3. 11.) 1,81/1,83, záložní put 686 (3. 11.) 1,57/1,59. Stav: čeká — čeká na
  vstup A (flip 698,21)“ (bid/ask, stav podle hlavního plánu);
- „QQQ: Plán QQQ #N ke scénáři dne #M bez opce (9:15 ET): důvod“ jako WARNING při otevřeném
  trhu, při zavřeném INFO;
- „Plán opce QQQ ke scénáři #M už existuje — nic se nemění“, „… selhal — ukládám plán bez
  opce“ (s tracebackem; „… ani plán bez opce se neuložil — dnes chybí“, když selže i zápis),
  „Plán opce QQQ: Settings option_plan_max_loss_usd je neplatné (důvod) — bere se jako
  nenastavené“ (bez hodnoty, #1743) a „Plán opce QQQ: kontrola
  scénáře dne bez plánu po startu selhala“.

Ověření v PG (jen čtení):
`SELECT id, scenario_id, day, created_at, status, verdict FROM option_plans ORDER BY id DESC LIMIT 5;`
a `plan->'chain'->'zero_dte'` (podíl kotací u P1). Testy: `test_option_plans_store.py`,
`test_option_plan_job.py` (obě pořadí vstupů, neúplný a chybějící snímek, pozdní scénář, restart,
parametry účtu, sobota a pátek s 1DTE v pondělí), `test_scenario_auto.py` (předání scénáře),
`test_option_plan_golden_1741.py` (`plan_to_json`).

**Přecenění v 9:31 ET** (`OptionPlanMaker.reprice`, F2c #1769, ADR-0062 K4 C body 2, 4–6
a bod 10). Snímek 9:31 ET z `plan_chain_loop` spustí úlohu přecenění plánů seance
(`plans_of_day`) a minutový cyklus na ni nečeká. Každý plán dostane klíč `plan.repricing`
jednou. Zápis `record_repricing` běží v transakci se zámkem řádku, takže restart enginu druhé
přecenění nevytvoří. Část JSON z 9:15 ET se nemění. Sloupce `status` a `verdict` popisují
aktuální stav plánu (vlastník 11. 11., #1738), mění se proto jen u plánu bez opce, který
se v 9:31 sestaví celý.

- **Úplný plán (`sestaven`):** čistá funkce `compute/option_plan.reprice_variants` přecení
  kontrakty variant z 9:15, hlavní plán i oba stíny. Do `repricing.prices` (`main`,
  `entry_b`, `wick_test`) jde bid/ask, IV, delta, čas kotace a model v TP1/TP2 v čase
  přecenění. Strike, úrovně, poměr, vstup A, EM ani stav se nemění, takže zpráva „ZMĚNA“
  nenese. R:R, P3, P4 a rozpočet se nepočítají (K12 A).
- **Ceny se nezapíšou** (`prices` je null, důvod je v `repricing.reasons` a platí ceny
  z 9:15), když:
  - snímek 9:31 je neúplný („snímek 9:31 ET neúplný: …“);
  - kontrakt plánu ve snímku nemá kotaci s IV a deltou („záložní put 686 bez kotace s IV
    a delta“). Výběr v 9:31 může vzít jiný strike (#1768);
  - výpočet spadl („přecenění se nesestavilo (…)“), například kvůli kotaci po 9:31, tedy
    pohledu dopředu.
- **Plán bez opce z 9:15** (i plán z restartu) se v 9:31 sestaví celý z 9:31 (K4 bod 5,
  stejně jako golden K9 A) do `repricing.plan` (`levels_nq`, `main`, `shadows`). Z 9:15 se
  nebere nic. Vstupy:
  - scénář z řádku `scenarios` (směr v `rationale.verdict`);
  - flip, zdi a těžiště z úrovní NQ minuty 9:31. Pipeline NQ je předá po scénáři
    (`on_levels`) a plán na ně čeká nejdéle do 9:34 ET (`levels_deadline`), tedy před prvním
    5min close v 9:35;
  - ONH/ONL (dnešní bary do openu) a PDH/PDL/PDC z API funkcí
    `scenario_auto.gather_day_levels`, tou, kterou čte i scénář (strop 20 s);
  - poměr, spot a řetěz ze snímku 9:31 a parametry účtu ze `settings` v 9:31.
  Řádek pak má `status` `sestaven` a `verdict` hlavního plánu z 9:31, stav z 9:15 zůstane
  v `plan.reasons`. Zpráva začíná „ZMĚNA“, když hlavní plán přejde na `čeká`. Plán bez nastaveného rozpočtu
  zůstane `neobchodovat` (jen s jiným důvodem), takže zpráva „ZMĚNA“ nenese (K4 bod 4).
- **Plán zůstane bez opce s důvodem**, když:
  - je neúplný i snímek 9:31;
  - úrovně NQ minuty 9:31 nedorazily do 9:34 ET. Úrovně z 9:32 by byly pohled dopředu;
  - čtení ONH/ONL a PD z API selhalo („ONH/ONL a PDH/PDL/PDC z API: bars dnes: HTTP 503“);
  - scénář dne byl smazán.
- **Snímek 9:31 v tomto běhu nedorazil:** hlídač `_watch_repricing` zapíše důvod, ne mlčení.
  Spustí ho první minuta úrovní NQ od 9:31 do exitu. Při chybě snímku nebo bez tasty zapíše
  po limitu snímku (9:32:40 ET) „snímek 9:31 ET nedorazil do … UTC“. Při startu enginu po
  9:31 hned zapíše „engine startoval po 9:31 ET — snímek přecenění se v tomto běhu
  nedohání“. Plán s už zapsaným přeceněním nemění.
- **Alert** `option_plan_repriced` jde do zvonku (symbol QQQ, `plan_id`, `scenario_id`, `ts`
  9:31 ET, po restartu čas startu). Na Telegram jde pod přepínačem „Plán opce QQQ“, fotka
  jen u plánu sestaveného celého v 9:31 (F4c #1745, kap. 5).

Log enginu:

- INFO, např. „QQQ: Plán QQQ #1 ke scénáři dne #35 přeceněn v 9:31 ET: hlavní put 687
  1,91/1,95 (v 9:15 1,81/1,83), záložní put 686 … Stav beze změny: čeká — čeká na vstup A
  (flip 698,21)“;
- INFO „QQQ: ZMĚNA: Plán QQQ #1 ke scénáři dne #35 sestaven z 9:31 ET (PUT): hlavní put 687
  (3. 11.) … Stav: neobchodovat — bez opce (důvod z 9:15) → čeká — čeká na vstup A (…)“;
- „QQQ: Plán QQQ #N: přecenění 9:31 ET se nezapsalo — důvod. Platí ceny z 9:15 ET“
  a „… zůstává bez opce (9:31 ET): důvod“ jako WARNING při otevřeném trhu, při zavřeném INFO;
- „Přecenění plánu opce QQQ #N už je zapsané — nic se nemění“, „Přecenění plánu opce QQQ
  #N selhalo“ (s tracebackem, důvod jde do plánu), „Přecenění plánu opce QQQ 9:31 ET seance …
  selhalo — plán nese ceny z 9:15 ET“ a „Plán opce QQQ: hlídač přecenění seance … selhal“
  (pád čtení PG, s tracebackem).

Ověření v PG (jen čtení):
`SELECT id, status, verdict, plan->'repricing'->'reasons' AS duvody, plan->'repricing'->'prices'->'main' AS ceny_9_31, plan->'repricing'->'plan'->'main'->>'verdict' AS stav_9_31 FROM option_plans ORDER BY id DESC LIMIT 3;`.
Testy: `test_option_plan_reprice.py` (čistá funkce), `test_option_plan_job.py` (golden 2. 11.
se „ZMĚNA“, bez rozpočtu bez „ZMĚNA“, úplný plán, neúplný snímek, chybějící kontrakt, pohled
dopředu, úrovně NQ, výpadek API, plán z restartu, hlídač, start po 9:31, víkend, svátek
a pondělí proti pátku, minutový cyklus nečeká), `test_option_plans_store.py`,
`test_instruments.py` (předání úrovní minuty) a `test_scenario_auto.py` (`gather_day_levels`
v `gather_context` beze změny chování).

**Odběr kontraktů plánu a podkladu do close** (`tasty/plan_quotes.PlanQuoteRecorder`, F1b
#1747, ADR-0062 K2 A). Vyhodnocení plánu (F3 #1748) potřebuje naměřené kotace vybraných
kontraktů v minutě spouště, SL a TP (vstup za ask, výstup za bid, K3 bod 9) a 1m bary QQQ.
Řetěz QQQ se jinak odebírá jen ve snímcích 9:15 a 9:31 ET, proto tuto část drží celý den
úloha v tasty větvi vedle `plan_chain_loop`. Minutový cyklus na ni nečeká, PG i Parquet jdou
ve vlákně.

- **Okno:** od hranice ranního snímku (9:15 ET) do `settle_ts` seance (16:00 ET, ve zkrácené
  seanci 13:00 ET), jen když seance má plán v `option_plans`. Plány seance (`plans_of_day`)
  čte každých 30 s. Mimo okno, tedy před 9:15, po close, o víkendu a ve svátek NYSE
  (`is_trading_session`), PG nečte a nic neodebírá.
- **Kontrakty** jsou sjednocení variant platného plánu řádku (`effective_plan`) přes hlavní
  plán a oba stíny. Stíny mají stejné kontrakty (K10 B, výběr varianty pravidla nečte), takže
  jde o hlavní a záložní variantu. Plán sestavený celý v 9:31 ET přepne odběr na kontrakty
  z `plan.repricing.plan` do 30 s po zápisu, tedy před prvním 5min close v 9:35. Plán z 9:15
  bez opce kontrakty nemá a odebírá se jen podklad, protože plán z 9:31 potřebuje bary od openu.
- **Restart enginu** obnoví odběr z plánu dne v PG při prvním tiku.
- **Živý stav plánu:** po každé minutě odběr zavolá `on_minute` hlídače `option_plan_live`
  (F3b #1757, níž).
- **Rozpočet:** účel `plan_quotes` (Quote + Greeks) z rezervy ad-hoc (kap. 2,
  `tasty/budget.py`). 2 kontrakty a podklad dávají 6 položek, pokrytí extended se nemění.
  `/status.tasty_symbol_breakdown.plan_quotes` je v okně 3 (u plánu bez opce 1, jen podklad),
  mimo něj 0. IBKR lines 0.
- **Zápis za dokončenou minutu:** štítek je minuta, vzorek leží těsně po jejím závěru (tik
  à 5 s a 50 ms po hranici minuty).
  - `derived/QQQ/option_quotes/{den}.parquet` (kap. 6) má řádek na kontrakt. Ceny jsou jen
    z kotace nejvýš 90 s staré s ask ≥ bid ≥ 0 a kladným ask, jinak NULL se stářím
    `quote_age_s` (NULL = kotace v tomto běhu nepřišla). Forward-fill se nedělá. IV a delta
    jsou jen z dxFeed Greeks nejvýš 90 s starých, dopočet z mid si udělá čtenář.
  - Stáří se měří k závěru minuty, ne k okamžiku vzorku. Kotace přijatá až po závěru (vzorek
    se zpozdil) má stáří záporné. Pohled dopředu je tak vidět v datech a vyhodnocení ho může
    odmítnout.
  - `derived/QQQ/bars/{den}.parquet` dostane bar z mid podkladu (vzorek à 5 s z kotace nejvýš
    90 s staré), objem 0, stejným zápisem jako ad-hoc pohled. Otevřený ad-hoc pohled QQQ píše
    tutéž partici a minutu pak nese pozdější zápis. Oba měří mid téže kotace, ad-hoc ale
    zapíše i neúplnou první minutu pohledu, obvykle až po odběru. V minutě, kdy se pohled QQQ
    v RTH otevře, tak může přepsat úplný bar užším high a low (nález #1794).
  - Kotace se zapíše i v minutě, ve které odběr kontraktu začal, protože je to stav v závěru
    minuty se stářím. U plánu z 9:31 je to často minuta 9:34, tedy stav v prvním 5min close.
    Bar minuty, ve které začal odběr podkladu, se nezapíše: neúplný vzorek by dal falešné
    high a low. Upsert podle klíče zajistí, že opakovaný zápis ani restart řádek nezdvojí.
  - Vzorek víc než 10 s po závěru minuty by nesl stav z doby po ní (uspaný hostitel, smyčka
    stála). Minuta se pak nezapíše a mezeru ohlásí hlídač.
- **Po close** se zapíše poslední minuta (15:59 ET) a odběr se uvolní.

Log enginu:

- INFO „Odběr plánu QQQ (#1747) seance 2026-11-03: kontrakty 686P, 687P, podklad QQQ, do 21:00
  UTC“ a „Odběr plánu QQQ (#1747) seance … uvolněn“;
- „Odběr plánu QQQ (#1747): minuta 15:02 UTC bez kotace — 686P (bez kotace), 687P (stáří
  100 s)“, případně „podklad QQQ (bez kotace)“ nebo „minuta (vzorek 181 s po jejím závěru)“.
  Hlásí jen změnu množiny mezer, jako WARNING při otevřeném trhu, při zavřeném INFO
  (`plan_chain.missing_data_level`, brána `is_market_closed`). Návrat hlásí INFO „… od minuty
  15:04 UTC kotace zase tečou“;
- se stejnou úrovní „řetěz z tasty selhal (…) — zkusí se za 30 s“ a „kontrakty … v řetězu tasty
  nejsou — minuty bez cen“ (zapíšou se řádky bez cen);
- „Odběr plánu QQQ (#1747) selhal — další tik jede dál“ (s tracebackem).

Ověření: v RTH roste `derived/QQQ/option_quotes/{den}.parquet` o 2 řádky za minutu (hlavní
a záložní varianta) a `derived/QQQ/bars/{den}.parquet` o bar za minutu. Testy:
`test_tasty_plan_quotes.py` (minuta, idempotence a restart, obnova z PG, close, přepnutí
na plán z 9:31, mezera se stářím, pozdní vzorek, hlídač o víkendu, v denní pauze a při
nedělním otevření, sobota, neděle a pondělí proti pátku, rozpočet).

**Vyhodnocení plánu po close** (`option_plan_eval.OptionPlanCollector`, čistá funkce
`compute/option_plan.evaluate_option_plan`, F3 #1748, ADR-0062 K3 a K10 B, Rozhodnuto 16. 11.
v #1738).

- **Kdy:** v úlohách po settle pipeline NQ (#1701), jednou za seanci 15 min po settle (16:15 ET,
  ve zkrácené seanci 13:15 ET), stejně jako vyhodnocení scénářů. O víkendu a ve svátek NYSE nic
  (`is_trading_session`). Projde plány bez výsledku ze seancí do dnešní včetně (`pending`),
  takže večer bez běžícího enginu doběhne další večer z partic té seance. Minutový cyklus na
  nic nečeká, partice i PG se čtou ve vlákně.
- **Vstupy:** platný plán řádku (`effective_plan`), hlavní plán i oba stíny. 1m bary QQQ
  z `derived/QQQ/bars` za celou seanci od otevření Globexu (17:00 CT předchozího dne, tedy
  i z UTC partice D−1, `read_bars`); RTH si vybere čistá funkce. Kotace z
  `derived/QQQ/option_quotes/{seance}.parquet` (`read_option_quotes`). Rozpočet P4
  (`option_plan_max_loss_usd`) se čte v okamžiku vyhodnocení jen pro třídu varianty, hodnota
  se neukládá ani neloguje. Velikost účtu vyhodnocení nečte.
- **Spoušť** hledá táž funkce jako plán (`_entries` nad 5min bary od prvního 5min close po
  vzniku plánu do exitu, K3 bod 5, K6 B). **Průběh po vstupu:** TP na dotyk v 1m baru
  (událost v závěru minuty), SL na 5min close, po TP1 se SL posune na vstup. Bez rozhodnutí
  do exitu (`settle_ts` − 15 min = 15:45 ET, ve zkrácené seanci 12:45 ET) je výstup v exitu
  za close poslední minuty. V minutě se kontroluje TP1, pak TP2, pak 5min close, stejně jako
  zpětné přehrání #1756. Průběh: `SL`, `TP1` (plán s jedním cílem), `TP2`, `TP1→vstup`,
  `TP1→exit`, `exit`, `cíl 1 za vstupem`.
- **Opce (K3 bod 9):** kotace události je řádek minuty, která okamžikem události končí
  (vzorek v jejím závěru). Záporné stáří do 10 s (zpožděný vzorek F1b) se přijme a uloží.
  - Vstup za ask v minutě spouště. P3 a P4 počítá táž funkce jako plán (`_pricing`) se
    zaplacenou cenou = ask: R:R = (model při TP1 − ask) / (ask − model při SL), model BS s IV
    téže kotace v čase cíle 1, nejpozději v exitu (K11 A), vedle něj přísné `rr_strict` (SL
    v exitu). P4 = model na SL + 0,2 EM v exitu − ask (K3 bod 7). Ceny při SL, TP a P4 jsou
    modelové se štítkem `model_label`, % účtu se nepočítá. Všechno $ na 1 kontrakt.
  - Výstup za bid: noha `exit_tp1` (TP1, bez TP1 SL nebo exit) a `exit_hold` (držení do TP2
    se stopem na vstupu).
- **Stavy části plánu** (hlavní plán a každý stín zvlášť):
  - `spuštěno`. Varianta je `obchod` (R:R z kotace ≥ 2), `vyřazeno P3` (hypotetický výsledek
    zvlášť), nebo `bez kotace` (v minutě spouště chybí ask nebo IV, mezera). Bez kotace
    v minutě výstupu je P&L té nohy null s důvodem v `gaps`;
  - `bez vstupu`: spoušť do exitu nenastala, nebo úroveň A do 1 EM není. Track record
    „nespuštěno“, ne ztráta;
  - `bez opce`: plán bez variant;
  - `mezera`: plánu chybí EM nebo vstup scénáře, nebo chybí 1m bar QQQ mezi US openem
    a rozhodnutím (minuta mohla nést spoušť, cíl nebo SL). Nic se neodhaduje.
  - Třída `budget` varianty: `v rozpočtu`, `nad rozpočtem` (čerpání P4 nad rozpočtem ze
    Settings), nebo `nenastaven`. Obchod nad rozpočtem zůstává obchodem, track record ho
    ukáže ve vlastní skupině.
- **Zápis:** `option_plans.result` a `evaluated_at` jednou (`record_result`, UPDATE
  s podmínkou `evaluated_at IS NULL`), druhý běh ani restart nic nezmění. Vadný JSON plánu
  nebo partice = ERROR s tracebackem, výsledek se nezapíše a plán se zkusí po dalším close.
  Alert `option_plan_result` (symbol QQQ, `plan_id`, `scenario_id`) jde do zvonku a pod
  přepínačem „Plán opce QQQ“ na Telegram, bez fotky (F4c #1745).
- **Track record** (`GET /option-plans/stats`, kap. 7) počítá jen plány od
  `compute/option_plan.TRACK_RECORD_SINCE`, tedy od první seance s nasazenými #1774,
  #1653 + #1599 a #1610 (Rozhodnuto 10. a 16. 11.). Dokud je `None`, vyhodnotí se každý plán,
  track record je prázdný a vyhodnocené plány jsou v `outside`. Datum nastaví samostatný PR.

Log enginu:

- INFO „Plán opce QQQ #1 (2026-11-17) vyhodnocen: spuštěno (SL), barů 15/15“ (barů od US openu
  do rozhodnutí: uložených / očekávaných), „Plán opce QQQ #N už je vyhodnocený — nic se
  nemění“;
- ERROR „Vyhodnocení plánu opce QQQ #N (den) selhalo“ s tracebackem, „Vyhodnocení plánu opce
  QQQ selhalo — pokračuji“ (úlohy po settle) a „Plán opce QQQ #N: alert výsledku do zvonku
  neodešel“.

Zpráva ve zvonku, např. z dat testu „Plán QQQ #1 (17. 11.) vyhodnocen: vstup A 09:40 ET za
599,50, SL 600,85 → SL (SL 09:45 ET); hlavní put 590: obchod (R:R 3,17), SL −25 $; záložní put
589: obchod (R:R 3,18), SL −22 $. Do track recordu se nepočítá.“ Při TP1 nese obě nohy („výstup
v TP1 +157 $, držení do TP2 +157 $“), u varianty nad rozpočtem „nad rozpočtem“ (bez hodnoty).
Poslední věta je tam, dokud plán do track recordu nepatří.

Ověření: po 16:15 ET nese `GET /option-plans?limit=1` `evaluated_at` a `result.main.status`,
`GET /option-plans/stats` počet `outside`. Read-only PG:
`SELECT id, day, evaluated_at, result->'main'->>'status' AS stav, result->'main'->>'outcome' AS prubeh FROM option_plans ORDER BY id DESC LIMIT 3;`.
Testy: `test_option_plan_result_1748.py` (golden 2. 11. se syntetickými kotacemi
`option_plan_result_1748.json`, všechny stavy, zkrácená seance, mezery, P3, track record),
`test_option_plan_eval_1748.py` (kolektor: settle, víkend a svátek, partice D−1, pondělí
proti pátku, doběhnutí, idempotence, alert) a `test_option_plans_api.py`.

**Živý stav plánu a upozornění** (`option_plan_live.OptionPlanLiveWatcher`, F3b #1757,
ADR-0062 K5 B, Rozhodnuto 18. 11.). Po každé minutě, kterou odběr F1b zapíše, spočítá živý
stav hlavního plánu táž čistá funkce jako F3. `evaluate_plan` s `now` = závěr zapsané minuty
vidí jen bary, které před ním skončily, a mezery hledá do `now`. Přechody
(`compute/option_plan.live_transitions`) jdou do zvonku a pod přepínačem „Plán opce QQQ“ na
Telegram jako alert `option_plan_state` (symbol QQQ, `plan_id`, `scenario_id`, `event`), bez
fotky.

- **Spouštění:** `PlanQuoteRecorder` po zápisu minuty zavolá `on_minute(seance, závěr minuty)`,
  i když se minuta nezapsala (pozdní vzorek = mezera). Hlídač pustí úlohu na pozadí. Když
  předchozí ještě běží, minuta se přeskočí (INFO) a stav dožene další. PG i Parquet jdou ve
  vlákně, takže tik odběru ani minutový cyklus NQ nečekají. Upozornění přijde asi 1 s po
  závěru minuty a nezávisí na IBKR ani na pipeline NQ.
- **Brány:** obchodní den (`is_trading_session`), US RTH od openu do settle a otevřený trh
  (`is_market_closed`, AGENTS.md). Odběr minutu ohlásí jen ve dnech s plánem. Sleduje se jen
  hlavní plán s opcí a úrovní vstupu A (`live_part`), stíny K10 B upozornění nemají. Čte se
  partice barů QQQ od US openu a kotace seance. Rozpočet P4 ze Settings jen určí třídu
  varianty.
- **Přechody:** vstup (spoušť vstupu A), TP1, TP2, SL, stop na vstupu, exit, bez vstupu do exitu
  a mezera. Konečné jsou TP2, SL, stop na vstupu, exit, bez vstupu, mezera, TP1 bez druhého cíle
  a vstup za cílem 1. Po konečném přechodu se plán nesleduje.
  - Chybějící 1m bar QQQ dá jedno upozornění „mezera“ a sledování končí, stejně jako F3 (4a A).
    Restart enginu v RTH proto sledování dne ukončí.
  - Verdikt varianty ve zprávě vstupu (`compute/option_plan.trigger_verdict`) jde podle P3, P4
    a parametrů účtu stejně jako verdikt plánu (K2, K12 A). Nad rozpočtem nebo bez nastaveného
    rozpočtu je to „neobchodovat — důvod“ i u varianty, která projde P3. Třída `budget` zůstává
    pro track record F3.
  - Když se žádná varianta neobchoduje, průběh se hlásí dál jako hypotetický (4b B): po
    vyřazení P3 „hypoteticky (vyřazeno P3)“, z jiného důvodu „hypoteticky (neobchodovat)“.
  - Za den nejvýš 3 zprávy (vstup, TP1, konec), nebo jedna (bez vstupu, mezera).
- **Idempotence:** přechod se zapíše do `option_plans.live_alerts` před odesláním
  (`claim_live_alert`: zámek řádku a kontrola v jedné transakci). Restart ani souběh ho nepošle
  dvakrát, selhané odeslání se neopakuje (nejvýš jednou). Výsledek F3 po close je konečný stav
  téže funkce.

Log enginu:

- INFO „Plán opce QQQ #N: přechod vstup (15:35 UTC), upozornění 1 s po závěru minuty“ (změřené
  zpoždění) a „Živý stav plánu QQQ: předchozí kontrola běží — minuta HH:MM UTC se přeskočí“;
- ERROR „Živý stav plánu QQQ v HH:MM UTC selhal“ s tracebackem (další minuta to zkusí znovu;
  text zprávy se sestaví před zápisem přechodu, takže chyba textu přechod nespotřebuje) a „Odběr
  plánu QQQ: živý stav plánu se nespustil“;
- výpadek API při odeslání dá jen WARNING „Publish alerts do API selhal: …“ (`HttpPublisher`).
  Přechod je už zapsaný a znovu se neposílá.

Zprávy z golden 2. 11. mají časy v ET i v Praze, parametry účtu ani hodnotu rozpočtu nenesou:
- „Plán QQQ #N · VSTUP A 10:35 ET (16:35 Praha) za 697,99, odmítnutí od flip 698,21, SL 699,66
  (5min close). Hlavní put 687: ask 1,19, R:R z kotace 4,41 → obchodovat (v rozpočtu). Záložní
  put 686: ask 1,02, R:R z kotace 4,48 → obchodovat (v rozpočtu). TP1 691,99, TP2 690,59, exit
  15:45 ET. TWS: když QQQ ≥ 699,66 → prodat put 687.“
- „Plán QQQ #N · TP1 691,99 v 12:31 ET (18:31 Praha). Hlavní put 687 bid 2,63 (+143 $/kontrakt),
  záložní put 686 bid 2,30 (+128 $/kontrakt). SL posunut na vstup 697,99.“
- „Plán QQQ #N · TP2 690,59 v 12:45 ET (18:45 Praha). … Plán končí.“

Nadpis přechodu stojí hned za číslem plánu, protože dedup Telegramu porovnává prvních 80 znaků
za 10 min.

Ověření (read-only PG):
`SELECT id, day, live_alerts FROM option_plans ORDER BY id DESC LIMIT 3;`.
Rozdíl `sent_at` − `ts` je zpoždění upozornění.

Testy:
- `test_option_plan_live_1757.py`: golden 2. 11. po minutách, shoda s F3, stavy a texty, mezera,
  chybějící kotace, P3 hypoteticky, restart, brány (víkend, svátek, denní pauza), práce dne;
- `test_option_plans_store.py`: migrace `live_alerts`.

**PNG plánu a záložní graf NQ** (`api/plan_chart.py`, `api/chart_render.py`, F4b #1744,
ADR-0062 K1 A). Obrázek kreslí API; engine jen při startu migruje sloupec `option_plans.image_bytes` (`ensure_schema`, kap. 6). Závislost `matplotlib` má jen balík API
(`api/pyproject.toml`), ve sdíleném image `gex-python` je i pro engine a news-engine, ty ji
ale neimportují. Proces API ji neimportuje taky. V image přidá matplotlib 3.11.2 s pillow,
contourpy, fonttools, kiwisolver, cycler a pyparsing +95 MiB v `site-packages` (numpy už
v image byl; `du` v kontejneru 13. 11.).

- **Podproces:** `plan_chart.render_png` spustí `python -m gexlens_api.chart_render`, pošle
  mu popis grafu (JSON) na stdin a PNG čte ze stdout. Backend je Agg, nejvýš jedno kreslení
  naráz a limit 60 s. Měření v kontejneru z image `gex-python` (13. 11.,
  `scripts/measure_matplotlib_png_1738.py --render`): jedno kreslení trvá 2,3–2,5 s včetně
  startu interpretu a importu, špička paměti podprocesu je 145 MB (celý proces s numpy,
  matplotlib a obrázkem). První import v novém kontejneru staví cache fontů matplotlib
  (v kontejneru 2,2 s, na Windows 8,5 s). Paměť se po skončení podprocesu vrátí a pád
  kreslení neshodí API.
- **Jen uložená data:** popis grafu sestaví čisté funkce `plan_chart_spec`
  a `scenario_chart_spec`. Čtou platný plán řádku z `option_plans_store.effective_plan`
  (táž funkce jako `GET /option-plans` a vyhodnocení) a uložené 1m bary
  `derived/{sym}/bars` (`parquet_store.read_bars`) do okamžiku kreslení. Nepřepočítávají
  nic, jen vybírají hodnoty a dávají jim popisky.
- **Graf plánu QQQ** ukazuje cenu QQQ z barů (od 30 min před vznikem plánu), cestu scénáře
  v cenách QQQ (vstup scénáře a cíle v časech cesty) a převedené úrovně. Úroveň, která je
  zároveň cílem, má popisek `TP1 = ONL`. Dál úroveň vstupu A (vstup B je jen stín a nekreslí
  se, K6 B), po spoušti vstup A a SL, TP1/TP2, GEX top QQQ (P1), spot při vzniku a exit.
  Pod grafem jsou varianty opce s kotací, časem, zdrojem, IV, deltou, modelem v TP a verdiktem.
  P&L na kontrakt je tam až po spoušti (K12 A), dál přecenění z 9:31 ET, mezery z 9:15
  a 9:31 a P5. Plán bez opce ukáže důvody a bary, úrovně nemá. Časy jsou v čase Praha.
  Šířka je 1200 px, výška roste s počtem řádků pod grafem (1200 × 820 px s 9 řádky), PNG má
  100–130 kB (103 kB v kontejneru, 108–130 kB u skutečných plánů lokálně).
- **Záložní graf NQ** (`scenario_chart_png`) má stejný styl: bary NQ od otevření Globex seance
  do okamžiku kreslení, vstup, cíle s názvy z `rationale.targets`, cesta a úrovně NQ
  z `plan.levels_nq` plánu ke scénáři. Scénář bez plánu je ukáže bez úrovní. Volá ho Telegram
  (F4c #1745), když heatmapa z aplikace nedorazí do 3 min; endpoint nemá a neukládá se.
- **Snímek stavu plánu** (vlastník 12. 11., #1738, varianta A): `GET /option-plans/{id}/image`
  (kap. 7) nebo fotka plánu na Telegram (F4c #1745) PNG nakreslí při prvním dotazu a uloží do
  `data/scenarios/QQQ/{den}/plan-{id}-{stav}.png`. Stav (`plan_chart.image_state`) je `0915`,
  `0931` po přecenění (klíč `plan.repricing`) a `vyhodnoceno` po vyhodnocení (F3 #1748).
  Znovu se kreslí jen po změně stavu, PNG předchozího stavu se smaže, jinak se čte z disku.
  `image_path` a `image_bytes` jdou do `option_plans` (kap. 6). Velikost se sčítá se
  snímky scénářů pod jeden limit 1 GB a ruční úklid `DELETE /scenarios/images` maže i PNG
  plánů (kap. 4). Smazaný PNG se při dalším dotazu nakreslí znovu z uložených hodnot.
- **Selhání** kreslení (časový limit, chyba matplotlib, neplatný popis) je odpověď 500
  s důvodem ze stderr podprocesu a ERROR v logu API „PNG plánu QQQ #… (stav …) se
  nenakreslil: …“. Prázdný obrázek se neukládá. Úspěch loguje INFO „PNG plánu QQQ #… (stav …):
  … B, barů …“.

Ověření: `curl -s -o plan.png -w "%{http_code} %{size_download}\n"
http://localhost:8010/option-plans/<id>/image` dá 200 a PNG, druhý dotaz už bez řádku INFO
v logu. Testy: `test_option_plan_image.py` (popis grafu na golden plánu 2. 11., plán sestavený
v 9:31, plán bez opce, záložní graf NQ, chyba a časový limit podprocesu, kreslení
matplotlibem, které se bez matplotlib přeskočí, snímek stavu, úklid, společný limit)
a `test_option_plans_store.py` (migrace `image_bytes`).

**Fotky na Telegram** (`api/push_photos.py`, `api/push_telegram.py`, F4c #1745,
ADR-0062 K4 bod 14). Rozsah rozhodl vlastník 16. 11. (#1738 Rozhodnuto,
„1. B, 2. A, 3. A, 4. A“).

- **Tok:** `TelegramPush.handle` (posluchač kanálu `alerts`) rozhodne o textu a ve vlákně
  odeslání pošle text, pak se zeptá zdroje fotek `push_photos.AlertPhotos`, jestli k alertu
  patří snímek (`Photo`: PNG s popiskem, nebo důvod, proč PNG není). Fotka jde `sendPhoto`
  multipart (`photo` = PNG, `chat_id`, `caption` do 1 024 znaků) se stejným tokenem z `.env`,
  3 pokusy a 4xx bez opakování, limit 30 s na pokus.
- **Pojistky fotky (1 B):** o fotce se rozhoduje znovu ve chvíli odeslání
  (`TelegramPush.decide_photo`): hlavní vypínač a přepínač druhu, tiché hodiny, dedup
  10 min podle jména snímku (`scenario-{id}.png`, `plan-{id}-{stav}.png`) a denní strop,
  do kterého se fotka počítá jako zpráva (`sent_today` v `GET /push/status`). Text, který
  neodešel (přepínač, tiché hodiny, dedup, strop), fotku vůbec nespustí.
- **Scénář dne NQ (4 A, jen NQ):** po `scenario_created` čeká API až 3 min
  (`IMAGE_WAIT_S`, krok 5 s čtením řádku `scenarios`) na heatmapu z aplikace
  (`PUT /scenarios/{id}/image`). Když dorazí, jde ze souboru snímku, jinak se nakreslí
  záložní graf NQ `plan_chart.scenario_chart_png` s úrovněmi z plánu QQQ ke scénáři
  (neukládá se). Heatmapa, která přijde až po záložním grafu, se už neposílá. Scénář ES
  fotku nemá.
- **Plán opce QQQ (2 A):** při `option_plan_created` vždy, při `option_plan_repriced` jen
  u plánu sestaveného celého v 9:31 (`plan.repricing.plan`, `push_photos.rebuilt_at_reprice`),
  k `option_plan_result` ne (PNG stavu „vyhodnoceno“ zatím neukazuje průběh, #1822), k živému
  průběhu `option_plan_state` také ne (F3b #1757, Rozhodnuto 18. 11.: 3 A). PNG
  jde přes `option_plan_routes.PlanImages`, tutéž instanci jako `GET /option-plans/{id}/image`:
  nakreslí se jednou ke stavu, uloží se do `data/scenarios/QQQ/…` a `image_bytes`
  a endpoint ho pak čte z disku.
- **Popisek plánu (3 A, `push_photos.plan_caption`):** jen uložené hodnoty platného plánu
  (`effective_plan`): plán a slot, směr a opce, vstup A od úrovně (5min close), TP1/TP2,
  exit v ET a v čase Praha, „SL a R:R při spoušti vstupu A“ (K12 A) a stav. Parametry účtu,
  rozpočet ani „% účtu“ nenese. Engine ani text zvonku se nemění.
- **Selhání:** snímek, který nejde nakreslit, přečíst nebo odeslat, nahradí text
  „📷 Snímek se nepodařilo poslat — důvod“ s popiskem pod ním. Důvod je chyba kreslení
  (`ChartRenderError`, 500 z `PlanImages`), typ výjimky sítě s počtem pokusů nebo
  `HTTP 4xx: description` z odpovědi Bot API, nikdy text výjimky httpx (nese URL s tokenem).
  Loggery `httpx` a `httpcore` drží `create_app` na WARNING: httpx na INFO vypisuje plnou
  URL Bot API i s tokenem (vzor news-engine, S10 #362).
  V logu API je WARNING „Push: snímek … se nepodařilo poslat — …“ (WARNING je v logu vidět,
  INFO zatím ne, #1818).

Ověření: `GET /push/status` po 15:15 SEČ v den s plánem: `last_error` null a `sent_today`
vyšší aspoň o 4 (text a fotka scénáře NQ, text a fotka plánu; text scénáře ES a další
alerty přidají); `option_plans.image_path`
plánu dne vyplněné; v logu API žádné WARNING „snímek … se nepodařilo poslat“. Testy:
`test_push_telegram.py` (multipart, pojistky fotky, selhání viditelně, token v textu
ani logu) a `test_push_photos.py` (heatmapa do 3 min, záložní graf po 3 min, ES bez fotky,
plán při vzniku a sestavený v 9:31, popisek bez parametrů účtu).

### Denní setup „Slabý závěr“: úloha na pozadí a záznam (#2055, #2056, #2126, ADR-0064 body 5, 7 a 9)

Měřený denní setup (#2039) mimo intradenní šablony: pravidlo a metriky jsou v
`docs/research/2039-denni-setup-slaby-zaver.md`, čisté funkce v `compute/daily_setups.py`.
Podle pravidla se neobchoduje a úloha nic neposílá (žádný push, alert ani zvonek); jen loguje
a píše záznam.

- **Zapnutí:** `GEXLENS_DAILY_SETUPS_ENABLED=true`. Výchozí je vypnuto do prvního výpočtu ve
  fázi 5 (#2060): engine tabulky nezaloží a úlohu nespouští. Před zapnutím na produkci záloha PG
  (`pwsh scripts/backup-postgres.ps1`).
- **Kde běží:** hlavní smyčka enginu spouští `DailySetupJob.run` (`daily_setups.py`) při každém
  průchodu přes `BackgroundJob("Denní setupy (#2039)")`, i bez spojení s IBKR a při zavřeném
  trhu. Běh je ve vlákně a čte jen partice `derived/` (minuty `bars`; pro pravidla v2 řádky
  `levels` a log `features`) a PG. Minutový cyklus na něj
  nečeká; dokud běh neskončil, další se nespustí. Smyčka mu předává dva snímky z paměti: běžící
  pipeline (stav startovního doplnění a kontraktní měsíc, `pipeline_views`) a minutovou historii
  kontraktů staženou do té chvíle.
- **Uzavření dne:** nejdřív 15 minut po konci obchodování (17:15 ET, zkrácená seance 13:30 ET).
  Úloha načte minuty úseku dne (od konce předchozího obchodního dne: běžně dva dny UTC, přes
  víkend čtyři, se svátkem u víkendu pět), přečte hodiny a den uzavře ze stavu po uzavření
  předchozího dne. Bar, řádky signálů a stav řady zapíše jednou transakcí; uzavřený den se už
  nemění, ani když se minuty doplní později.
- **Pravidla v2 (#2126):** definice je v `docs/research/2039-denni-setup-slaby-zaver-v2.md`,
  čisté funkce v `compute/daily_setup_positioning.py`. Uzavře-li úloha den se signálem v1
  (čekající i hned neprovedený), vyhodnotí tři podmínky a zapíše je se signálem jednou
  transakcí do `daily_setup_trades.positioning`; později se nemění. Pravidla vlastní řádky
  obchodů nemají: obchod pravidla je obchod v1, jehož podmínka má stav `holds`.
  - `v2_gamma`: řádek `levels` řetězu dalšího obchodního dne ke konci obchodování (17:00 ET,
    zkrácená seance 13:15 ET); `v2_put_wall`: řádek `levels` řetězu dne před US openem (9:30 ET).
    Čte se poslední řádek se štítkem nejpozději minutu před časem čtení, platný nejvýš 15 minut,
    z partice UTC dne času čtení. Na čase uzavření dne nezáleží.
  - `v2_max_pain`: den s časem uzavření čte archiv OI (`oi_eod`, řetěz dalšího dne pod klíčem
    dne signálu, `OIEodRepository.values_for`, součet přes série). Úloha ho čte u každého
    uzavíraného dne s časem ještě před přečtením hodin pro čas uzavření a čas přečtení ukládá
    (`read_at`), takže je vždy dřívější než čas uzavření dne (jeden dotaz na den a symbol, mimo
    minutový cyklus). Den bez času uzavření
    (zpětný dopočet) čte řádek logu `features` řetězu dalšího dne stejným pravidlem jako
    `levels`; archiv se u něj nečte a u dne s časem uzavření se nečte log.
  - Stav `no_data` nese důvod: `no_chain` (složka řetězu není, typicky týden rollu),
    `no_partition`, `no_row`, `stale` (řádek starší než 15 minut), `empty_profile` (nulový nebo
    chybějící `total_gex`), `no_level` (řádek bez put wall nebo bez max pain), `no_archive`
    (archiv řetěz nenese nebo z něj max pain nejde spočítat), `roll` (řádek nebo řetěz archivu
    a závěr dne jsou z různých kontraktů). U řádku rozhoduje hranice rollu mezi jeho štítkem
    a závěrečnou minutou; u archivu hranice rollu po začátku UTC dne jeho klíče a nejpozději na
    závěrečné minutě (restart v den rollu před settle). U logu `features` důvod `no_chain`
    nevzniká, chybějící řetěz dá `no_row`.
  - Sloupec `positioning` zakládá `create_all` jen spolu s tabulkou. Na stroji, kde tabulka
    `daily_setup_trades` vznikla před #2126 (jen vývojová DB se zapnutým příznakem; na PC ani na
    serveru tabulka 28. 12. 2026 není), zápis signálu spadne s chybou chybějícího sloupce
    a tabulky je potřeba založit znovu.
  - Chyba čtení archivu nebo partice je chyba symbolu (`halted` / `error`): den se neuzavře
    a další běh to zkusí znovu.
  - Popisný běh tří pravidel na historii 20. 7. až 25. 11. 2026 (#2059) proběhl jednou mimo
    engine: `scripts/describe_v2_rules_2059.py` jen čte `data/derived`, výstup a výhrady jsou
    v `docs/research/2059-slaby-zaver-v2-popisny-beh.md`. Je to popis, ne kritérium; pravidla
    se podle něj nemění.
- **Zpětný dopočet:** po řadě všechny skončené dny bez řádku. Řada začíná 29. 10. 2026 (dvacet
  dnů historie ATR, jen bary), první den s rozhodnutím je 27. 11. 2026. Dny, které skončily před
  prvním během úlohy (`daily_setup_state.started_at`), čas uzavření nemají a jejich signál se
  bere jako včasný; později uzavřený den nese skutečný čas, a je-li až ve vstupní minutě nebo po
  ní, je signál neprovedený (`late`).
- **Neuzavřený den:** s čekajícím signálem nebo otevřeným obchodem počítá úloha náhled nejvýš
  jednou za 5 minut, pokaždé znovu od stavu po uzavření předchozího dne. Prozatímní řádek je
  v `daily_setup_state.preview`; řádky v `daily_setup_trades` mění až uzavření dne. Bez signálu
  a bez obchodu úloha mezi uzavřeními partice nečte.
- **Startovní doplnění barů:** po založení pipeline (start enginu, roll expirace opcí, přepojení)
  úloha s uzavřením dne počká, až její startovní doplnění barů skončí nebo selže
  (`InstrumentPipeline.startup_backfill_done`). Bez doplnění uzavírá jen v posledním průchodu
  smyčky před vstupní minutou, z minut uložených v tu chvíli. Naběhne-li engine až po vstupní
  minutě, čeká na konec doplnění dál (rozhodnutí vlastníka z 26. 12. 2026); strop potom dá až
  další vstupní minuta, před kterou uzavře po řadě všechny skončené dny. V 50 startech enginu
  9. 11. až 25. 12. 2026 skončilo doplnění vždy, ES do 96 a NQ do 145 sekund
  (`scripts/measure_startup_backfill_2055.py`).
- **Přepnutí kontraktu (zjištění):** bary nenesou kontrakt, proto úloha při každém běhu porovná
  kontraktní měsíc pipeline symbolu (`InstrumentPipeline.front_expiry`, ať ho určil IBKR, cache
  discovery nebo definice tastytrade) s posledním řádkem `daily_setup_rolls`. Novější měsíc
  zapíše řádek (starý a nový kontrakt, čas zjištění), stejný nezapíše nic. První řádek symbolu
  je výchozí stav bez starého kontraktu: řada začíná dnem zjištění. Prosincové přepnutí 2026
  (ES 10. 12. ve 21:01:10 UTC, NQ ve 21:01:17 UTC) úloha nezjistila, engine ho proto při
  zavedení schématu doplní sám, jednou a jen symbolu bez řádku (`DECEMBER_2026_ROLLS`).
- **Ověření přepnutí:** od zjištění do konce ověřování se každý skončený den před uzavřením
  ověří proti minutové historii obou kontraktů z IBKR (`compute/daily_setup_rolls.py`). Uložená
  minuta sedí na kontrakt, když se její close liší od close téže minuty v historii nejvýš
  o 0,3 %. Hranice je první minuta nového kontraktu za dělením s nejméně minutami na špatné
  straně, mezera medián rozdílů close obou kontraktů přes posledních 60 společných obchodovaných
  minut před hranicí. Minuty jiného kontraktu se nepoužijí a bar nese jejich počet a příznak
  `incomplete`. Ověřování končí prvním dnem, který skončil po zjištění a má hranici; potom se
  hranice a mezera nemění. Do té doby se den vyhodnocuje až po svém skončení (náhled neuzavřeného
  dne se nepočítá).
- **Historie kontraktů z IBKR:** čte ji úloha asyncio pod sdíleným `PacingGuard` s prioritou pod
  doplněním barů (`ibkr/contract_history.py`, klient `adapters.IbContractHistoryClient`, kontrakt
  po expiraci s `includeExpired`). Market data lines nečerpá. Běh úlohy řekne, které dny UTC
  kterého kontraktu potřebuje, čtení začne hned po jeho doběhu a další průchod historii dostane;
  po konci ověřování se nedrží nic. Na den po posledním obchodním dni kontraktu se klient
  neptá. Naživo jsou to 4 až 6 dotazů na symbol a roll. Zpětný
  dopočet při prvním zapnutí ověří jeden den na průchod smyčky (30 obchodních dnů, asi 150
  dotazů za oba symboly), tedy zhruba půl hodiny. Dokud IBKR historii nevydá (odpojení, výpadek
  farmy, dotaz ukončený chybou), symbol čeká s důvodem `roll_verification` a další průchod to
  zkusí znovu; nic se neposílá, v logu je řádek INFO.
- **Když záznam stojí** (`halted` / `roll`): důvod je v `daily_setup_rolls.halt_reason` a úloha
  ho sama nemaže. Nastane jen dvakrát: mezeru nejde změřit (oba kontrakty se za 96 hodin před
  hranicí nepotkaly ani v pěti minutách; po výpadku enginu delším než zhruba 26 dnů ode dne
  rollu), nebo pipeline sleduje starší kontrakt než poslední zapsaný (snížení
  `GEXLENS_FRONT_ROLL_DAYS` v týdnu rollu). Záznam se sám nerozjede a cesta bez zásahu se nestaví
  (rozhodnutí vlastníka z 26. 12. 2026, ADR-0064 bod 5). Push ani alert k tomu není: stav je
  vidět v `daily_setup_state`, v `GET /daily-setups`, v záložce „Denní setupy“ (#2113)
  a v logu (WARNING). Ven vede jen
  zásah na výslovnou výzvu vlastníka: dohledat příčinu, rozhodnout o dotčených dnech a potom
  `update daily_setup_rolls set halt_reason = null where symbol = … and new_contract = …`.
  Samotné smazání důvodu nestačí, dokud příčina trvá: úloha ho zapíše znovu (pipeline dál
  sleduje starší kontrakt, nebo nové ověření téhož dne mezeru zase nezměří). Minuty uložené
  v době, kdy pipeline sledovala starší kontrakt, jsou z jiného kontraktu, než říká záznam; proto
  se záznam po návratu pipeline sám nerozjede.
- **Bez běžící pipeline se symbol nevyhodnocuje** a druhá cesta ke kontraktu (z cache discovery
  nebo z definic tastytrade) se nestaví (rozhodnutí vlastníka z 26. 12. 2026). Naběhne-li engine
  bez spojení s IBKR mezi časem rozhodnutí a vstupní minutou a pipeline vznikne až po ní, je
  signál toho dne neprovedený s důvodem `late`.
- **Stav symbolu** (`daily_setup_state.status`, `reason`, `detail`):

  | `status` | `reason` | Kdy |
  |---|---|---|
  | `running` | — | symbol se vyhodnocuje |
  | `waiting` | `no_pipeline` | pipeline symbolu neběží druhý běh po sobě; neví se, který kontrakt se měří (ADR-0064 bod 5). Minutu bez pipeline při rollu expirace opcí v settle úloha nezapisuje |
  | `waiting` | `no_contract` | pipeline symbolu nezná expiraci svého front kontraktu, takže se neví, který kontrakt se měří |
  | `waiting` | `roll_verification` | ověřování přepnutí kontraktu den ještě neprošlo (čeká na historii z IBKR; `detail` nese poslední chybu čtení nebo „spojení s IBKR není“), nebo kvůli němu stojí náhled neuzavřeného dne |
  | `waiting` | `startup_backfill` | běží startovní doplnění barů pipeline |
  | `halted` | `roll` | záznam stojí, důvod z `daily_setup_rolls.halt_reason` je v `detail`; tabulku čte úloha při každém běhu |
  | `halted` | `error` | vyhodnocení symbolu spadlo; text chyby je v `detail` a jednou v logu, další běh to zkusí znovu a druhý symbol běží dál |

- **Log:** `Denní setup ES 2026-11-27 uzavřen: bar z N minut, …`, změna stavu
  `Denní setup ES: waiting (startup_backfill)`. Den bez baru se loguje jako „mezera dat“ na
  úrovni INFO. Přepnutí: `Denní setup ES: přepnutí kontraktu 202612 → 202703, hranici a mezeru
  změří ověření` a po konci `… ověřeno dnem 2026-12-10, hranice … UTC, mezera … b`. Vyřazené
  minuty jdou do logu jako WARNING s rozsahem (`N minut jiného kontraktu se nepoužije`), stejně
  jako důvod, proč záznam stojí.
- **Jak ověřit:** `select symbol, status, reason, detail, closed_day, evaluated_to from
  daily_setup_state`, poslední řádky `daily_setup_bars` a `select symbol, old_contract,
  new_contract, detected_at, boundary_ts, gap, verified_through, verified_at, halt_reason from
  daily_setup_rolls`; délka minutového cyklu se zapnutím nemění. Kontrola prvního běhu (fáze 5):
  hranice ES 2026-12-10T21:01 UTC a NQ 2026-12-10T21:02 UTC, mezera blízko +63,50 b a +276,75 b.
  Stav podmínek signálu: `select symbol, signal_day, positioning from daily_setup_trades`.
  Testy `engine/tests/test_daily_setup_job.py` a `test_daily_setup_roll_job.py` (syntetické
  partice, sqlite a historie z mock vrstvy), `test_daily_setups.py` a `test_daily_setup_rolls.py`
  (čisté funkce), `test_daily_setup_positioning.py` (pravidla v2: čisté funkce, čtení partic
  a archivu OI, úloha, výběr obchodů pravidla).
- **Čtení záznamu:** `GET /daily-setups` (kap. 7) vrací stav symbolu, výhrady k datům, přepnutí
  kontraktu, kartu řady v1, karty tří pravidel v2 se srovnáním skupin a knihovnu obchodů se
  stavem podmínek u signálu; součty počítá při čtení čistými funkcemi
  `compute/daily_setups.py`. Dokud úloha neběžela a tabulky nejsou, vrací `recorded: false`.
  Čte ho záložka „Denní setupy“ na stránce Setupy (#2113, #2127, kap. 8).
- **Karty pravidel v2 a srovnání (#2127):** pravidla vlastní řádky nemají, API je počítá při
  čtení z řádků v1 a z jejich sloupce `positioning`. `trades_by_state`
  (`compute/daily_setup_positioning.py`) rozdělí obchody v1 podle stavu podmínky u signálu:
  `holds` = pravidlo obchod vzalo, `fails` = vynechalo, `no_data` = bez dat. Karta pravidla
  jsou `daily_values` a `card_metrics` karty v1 nad skupinou `holds`, takže denní řada pravidla
  má mimo jeho obchody 0 $; součty skupin srovnání dává táž `card_metrics`. Srovnání počítá
  uzavřené obchody jako karta v1 (otevřený obchod výsledek nemá a přibude po uzavření),
  neprovedený a čekající signál není v kartě ani ve skupině. Karta pravidla nenese počet
  neprovedených signálů, Sharpe z měření ani kontrolní body: pravidla verdikt nemají
  (definice v2, oddíl Měření).

## 6. Datové formáty a persistence

### Parquet (`GEXLENS_DATA_DIR`; retence — ADR-0029)

Od ADR-0029 (v1.2) se **`snapshots/` a `derived/` nemažou nikdy** (`GEXLENS_KEEP_LEARNING_DATA_FOREVER=true`, default) — jsou to nenahraditelná učicí data samoučící smyčky (#794); IBKR historii řetězce zpětně nedá. Noční purge (`RETENTION_DAYS`, ADR-0022: 90 dní) tak reálně maže jen `ticks/`. Objem keep-forever režimu: snapshots ES+NQ měřené 25.–30. 10. 2026 231 MB za seanci (≈ 58 GB/rok, z 92 % extended expirace), po ADR-0058 odhad 186 MB (≈ 47 GB/rok), přeměřeno 1.–23. 11. 2026 snapshots 194 MB a všechny parquety ~200 MB za seanci (≈ 4,2 GB/měs., ≈ 50 GB/rok, #1855); komprese zstd 1 + BYTE_STREAM_SPLIT přijata 25. 11. 2026 (dodatek ADR-0029, #1855). **Od nasazení C1 engine zapisuje partice se zstd úrovně 1 a BYTE_STREAM_SPLIT u všech float sloupců bez slovníku, včetně prvků seznamů čísel** (profil, pole, forward, žebřík; `parquet_store.partition_write_options`, #1338 C1, dodatek ADR-0029 2026-12-04): proti snappy o ~25 % menší a zápis o ~15 % rychlejší (kontejner, bind mount). Do nasazení zapisuje snappy. Partice zapsané snappy převádí skript rekomprese (#1338 C5, „Rekomprese starých partic“ níže); jeho opakovaný běh dorovná, co engine mezitím zapsal snappy. Smíšený adresář snappy + zstd čtou všichni čtenáři beze změny. Ostatní zapisovače (news-engine `sentindex_job.py`, `scripts/fix_*`, `scripts/repair_*`) zapisují snappy. Archiv mimo D: řeší #1338. `GEXLENS_DISK_LIMIT_GB` (default 40) je alert na revizi, volné místo hlídá #773.

| Partice | Schéma |
|---|---|
| `snapshots/{sym}/{expiry}/{YYYY-MM-DD}.parquet` | ts_min, strike, right, bid, ask, last, volume, iv, delta, gamma, theta, vega, oi, stale_age |
| `ticks/{sym}/{YYYY-MM-DD}.parquet` | ts, conId, price, size, side |
| `derived/{sym}/{expiry}/levels/{date}.parquet` | ts_min, flip, call_wall, put_wall, centroid, total_gex |
| `derived/{sym}/{expiry}/levelsband/{date}.parquet` | **Obálka striků levels** (#1940): ts_min, band_lo, band_hi = nejnižší a nejvyšší strike profilu, nad kterým minuta spočítala flip a zdi. Vlastní řada, protože `LEVELS_SCHEMA` se nerozšiřuje (ADR-0008); stejná pole nese i WS zpráva kanálu `levels.*`. Frontend podle ní přidá do cenovky zdi a flipu „⚠ u okraje“, když úroveň leží do 25 b od krajního striku (`ENVELOPE_EDGE_POINTS`). Minuta bez použitelné kotace ji nezapíše (#1784), dny před nasazením ji nemají. |
| `derived/{sym}/flow/{date}.parquet` | ts_min, flow_delta, cum_delta, futures_cvd* (CVD podkladu #829: kumulativ od open seance, NULL = instrument bez registrovaného front future nebo mezera — minuta, ve které `DxLinkStream.subscribed_at` při uzávěrce není táž hodnota jako při minulé uzávěrce (reconnect, spojení bez subskripce, první uzávěrka po registraci nebo rollu kontraktu); tisky mezery se zahodí a další měřená minuta navazuje od poslední měřené úrovně, konvence ADR-0057 bod 3, #2077; po restartu uprostřed seance, i v pauze Globexu, navazuje z posledního ne-null řádku seance a tisk po openu přijatý před prvním cyklem nové seance patří do její první minuty, #1603), **source** (v1.4, ADR-0032/ADR-0057: `midpoint` do mechaniky v5, `aggressor` od v6 (#1403); NULL = partice před #615 fází 3 = midpoint), od #1071 (v1.6) **pokrytí trade větví za minutu**: `printed_volume`, `unknown_volume`, `structured_volume`, `fallback_volume`, `dropped_no_delta` (NULL = trade větev neběžela nebo partice před #1071; měří se i v režimu midpoint — říká, co by dxFeed pokryl; `/status.cumdelta_coverage` je totéž od startu enginu). Čte `scripts/compare_cumdelta_sources.py` (sloupce „pokrytí tisky“ a „fallback RTH“; jen řádky midpoint, i net hybridu z `netflow`, #1590) a replay backtestu a walk-forwardu (zdroj podle mechaniky, kap. 12) |
| `derived/{sym}/{expiry}/printvol/{date}.parquet` | **Podíl objemu mimo tisk** (#1007, v1.4): per kontrakt a bar `volume_delta`, `printed` (Σ tisků TimeAndSale od minulého baru), `structured` (zbytek bez tisku — nohy spreadů, bloky). **NULL** = trade větev pro instrument neběžela (tasty odpojené, symbol bez univerza); nula by lhala „100 % struktura“. Jen řádky s přírůstkem. Od v6 je přírůstek objem nad maximem seance (#1602). Bar bez přírůstku tisky nespotřebuje; jde o kotaci z cache mezi sweepy křídel, zamrzlou kotaci, pokles kumulativu nebo návrat k maximu. `printed` je Σ tisků od posledního baru, který počítadla vyprázdnil. To je bar s přírůstkem, nebo bar, který stav objemu zakládá (první bar seance, po restartu, po nekrmeném cyklu, po předání v rollu). Tisky se počítají až do okamžiku baru po sweepu, tedy i tisky po řezu vzorku. Je-li mezerou trade větve minuta baru nebo minuta baru bez přírůstku mezi tím, je řádek NULL; výpadek mezi vzorkem a barem téže minuty ale řádek nezneplatní (`printed` nižší, `structured` vyšší) — metrika kvality dat, ne vstup obchodního rozhodnutí (ADR-0057 doplněk 18. 10.); push `printvol.{sym}.{exp}`, sekce `printvol` v `/replay` |
| `derived/{sym}/bars/{date}.parquet` | ts_min, open, high, low, close, volume, **source** — **z purge vyňaté, drží se navždy** (`GEXLENS_KEEP_BARS_FOREVER=true`); ES i NQ mají ~2 roky historie od 2024-07-28 (backfill `scripts/backfill_bars.py`). `source` (#617): `NULL` = partice před #617, `ibkr` = živá cesta, `ibkr_hist` = **doplněno z IBKR historical** (#1055, v1.6 — platná cena, ale engine v tu minutu neměřil; do 8. 9. 2026 se zapisovalo jako `ibkr`), `tasty_candle` = **rekonstruováno** z dxFeed, `tasty_trades` = **bar z tisků tasty za výpadku barů IBKR** (#1772, změřený živě, jiným zdrojem než IBKR); pyarrow čte starší šestisloupcové soubory novým schématem s `NULL` (ověřeno). Frontend z něj staví historii přes hranici dne (#788, `GET /bars?date=` den po dni, 404 = víkend, 5 děr v řadě = konec archivu). **Partice = UTC den baru** (#1002, v1.3): do 3. 9. 2026 engine zapisoval půlnoční bar 23:59 i rekonstruovaný blok 22:00–23:59 dne D−1 do partice sousedního dne → minuta dvakrát, objem dvojnásobný v oknech přes půlnoc; staré partice opraví `scripts/fix_bar_partitions.py --apply` (spouštět při zastaveném enginu; bez `--apply` jen vypíše plán), API a news-engine navíc deduplikují obranně |
| `derived/QQQ/option_quotes/{date}.parquet` | **Kotace kontraktů plánu opce QQQ** (ADR-0062 K2 A, F1b #1747, kap. 5 „Plán opce QQQ ze scénáře dne“): `ts_min` (štítek minuty, vzorek v jejím závěru), `expiry` (YYYYMMDD), `strike`, `right`, `bid`, `ask`, `mid`, `iv`, `delta` (dxFeed Greeks), `quote_age_s` (stáří kotace ve vzorku). Řádek na minutu × kontrakt (hlavní a záložní varianta platného plánu) od vzniku plánu do close, upsert podle `ts_min`, `expiry`, `strike`, `right`. Ceny NULL = mezera (kotace chybí nebo je starší 90 s). `quote_age_s` je stáří k závěru minuty, záporné = kotace přišla až po něm (vzorek se zpozdil, nejvýš o 10 s), NULL = kotace v běhu enginu nepřišla. Den = seance plánu. Čte je vyhodnocení po close (F3 #1748, `read_option_quotes`). Bary QQQ k plánu jdou do `derived/QQQ/bars/` (z mid kotace tasty, objem 0, `source` = `ibkr` jako u ad-hoc pohledu, tedy živá cesta; souběh s ad-hoc pohledem viz #1794) |
| `derived/{sym}/{expiry}/oiwalls/{date}.parquet` | **OI zdi** (#851): oi_call_wall / oi_put_wall + `share` (podíl na OI strany; frontend pod 0,2 nekreslí) |
| `derived/{sym}/features/{date}.parquet` | **Minutový feature log** (#796): vstupní vektor setup detektoru + ATR + band metriky — trénovací matice smyčky #794; minuta, jejíž dávka cyklu nemá bar, řádek nemá (#1346; dřív O = H = L = C ze spotu) |
| `trades/{sym}/{YYYY-MM-DD}.parquet` | **Surové opční TimeAndSale printy z dxFeed** (#795): ts, streamer_symbol, price, size, aggressorSide, spread_leg, eth. Mimo retenci; podklad budoucí klasifikace agresora (#615). Flag `GEXLENS_TASTY_TRADES_RECORD` (default true) |
| `derived/{sym}/{expiry}/netflow/{date}.parquet` | Kumulativní klasifikovaný net objem per strana; sloupec `source` nese zdroj znaménka jako `flow/` (`midpoint` v5, `aggressor` v6, NULL = partice před #1460 = midpoint), navázání po restartu bere jen řádky zdroje běžícího enginu (#1460) — podklad FA odhadu OI a ranní kalibrace α pod v5. **Píše se jen pod v5** (#1667, doplněk ADR-0061 30. 12. 2026): pod v6 ji nic nečte (FA bere objem seance, kalibrace ρ snímky), čistý tok strany jde spočítat z tisků v `trades/`. Partice `aggressor` z doby od nasazení v6 do nasazení #1667 zůstávají jako historie a nemají řádky minut s mezerou trade větve (ADR-0057 bod 3). Řádek má každá sledovaná strana, i s netem 0 (#1582): explicitní 0 = naměřená nula, chybějící řádek = strana se nesleduje. Píše **aktivní i sekundární řetěz** (#1182): aktivní ES/NQ je vždy 0DTE bez ΔOI do D+1, kalibrace proto bere netflow sekundáru (expirace po dni netflow, od mechaniky v6 jen řetěz, který byl sekundárem celou seanci D, #1580); `fa_alpha_history.expiry` říká, ze kterého řetězu bod vznikl. |
| `derived/{sym}/{expiry}/netgap/{date}.parquet` | **Historická řada, od #1667 se nepíše** (doplněk ADR-0061 30. 12. 2026). Minuty mezery trade větve řetězu (#1460, ADR-0057 bod 6; mechanika v6 do nasazení #1667): `ts_min` cyklu, ve kterém aktivní nebo sekundární řetěz za otevřeného trhu neměřil tisky. Den bez mezery partici nemá. Do ADR-0061 podle ní kalibrace α z tisků vynechávala den s mezerou, dnes ji nic nečte. Mezeru aktivního řetězu ukazuje NULL v `flow`. |
| `derived/{sym}/{expiry}/oiest/{date}.parquet` | FA odhad OI (#232): v5 OI + α·netflow, v6 OI + ρ·objem seance (ADR-0061); pod v6 jen minuty, kdy řetěz nesl objem IBKR |
| `derived/{sym}/{expiry}/gexprofile(fa)/…` + `gexfield(fa)/…` | Dyn profily/pole; `…fa` varianty nad FA odhadem |
| `derived/{sym}/{expiry}/charmprofile/…`, `vannaprofile/…` (+ `…field`) | Dyn Charm/Vanna plochy (#204) |
| `derived/{sym}/{expiry}/greekssource/{date}.parquet` | Zdroj greeks per minutu (model/computed, #547) |
| `derived/{sym}/{expiry}/oimissing/{date}.parquet` | Striky bez OI (šrafura, #465) |
| `derived/{sym}/catchup/{date}.parquet` | Příznak dohánění po startu (#518) |
| `derived/{sym}/gexforward/{date}.parquet` | **Forward GEX** (#519): bloky per budoucí obchodní den (day, grid, values, dropped_expiries, dropped_share, iv_fallback_share); jen poslední stav, přepočet po OI archivu. Po finalitě dne ho přepočítá i obnova tasty křídel mimo obálku IBKR (`wide_oi_pass` zapsal aspoň jeden řádek, až po dokončení jobů po archivu; #1607), jinak by po výpadku tasty přes publikaci zůstal do rollu na předchozí publikaci |
| `derived/sentiment/{SYM}/{date}.parquet` | 1min řada SentIndexu per symbol (ADR-0026; ploché soubory bez symbolu = ES legacy) |

Zápis je **atomický** (temp + rename) — po pádu procesu nikdy nezůstane částečný soubor; osiřelé `.tmp` se uklízí při dalším zápisu. Writer po restartu navazuje na rozepsaný den.

### Rekomprese starých partic (#1338 C5)

`scripts/recompress_partitions.py` přepíše partice zapsané snappy do formátu zápisu enginu
(`partition_write_options` podle schématu souboru: zstd 1 + BYTE_STREAM_SPLIT). Obsah zůstane
bitově shodný. Výsledek běhů je v dodatku ADR-0029 2026-12-06.
- **Rozsah:** `snapshots/`, `trades/` a `derived/` kromě `derived/sentiment/` (ten píše news-engine snappy).
  Vynechá se:
  - partice UTC dne ≥ dni začátku poslední nebo běžící seance (`protected_from`; o víkendu čtvrtek, kdy začala páteční seance, protože engine o víkendu přepisuje partice dneška);
  - prázdné partice;
  - soubory, které už jsou zstd. Opakovaný běh je tak jen dorovnání.
- **Režimy:**
  - bez přepínače **dry-run**: jen čte a vypíše hranici dne, stav brány trhu, kandidáty po kořenech a odhad po rekompresi ze vzorku (`--sample-every`, 0 = bez vzorku). `--list-out` uloží seznam kandidátů;
  - `--apply --manifest SHA256SUMS`: přepíše jen soubory ze zálohy, jejichž bajty sedí s hashem manifestu. Soubor změněný od zálohy přeskočí;
  - `--verify-backup DIR --manifest SHA256SUMS`: porovná každý soubor manifestu se zálohou bitově (tabulka, schéma s metadaty, plovoucí čísla podle bitů, NaN i −0,0) a zkontroluje, že je soubor zstd. Soubor, který má dál bajty zálohy (běh zastavený bránou, soubor vynechaný), je nehotový a ověření skončí kódem 1 (`NEHOTOVO`). Rozložení BSS kontroluje `--apply` u každého souboru před nahrazením.
- **Přechod souboru:**
  1. bajty se porovnají s hashem SHA-256 v manifestu;
  2. zápis do paměti volbami enginu a bitová kontrola proti originálu;
  3. dočasný soubor `<jméno>.c5-<pid>.tmp` s `fsync`, jeho přečtené bajty se rovnají zapsaným;
  4. originál se mezitím nezměnil (mtime a velikost);
  5. dočasný soubor dostane mtime originálu a `os.replace` ho dá na místo originálu.

  Každá chyba nechá originál beze změny a vypíše řádek `CHYBA`; běh skončí kódem 1.
- **Brána trhu:** `is_market_closed` teď i za 15 min, před startem a před každým souborem. Ostrý běh
  za otevřeného trhu skript odmítne (kód 2). Otevření během běhu ho zastaví, zbytek dorovná další běh.
- **mtime** přepsaného souboru zůstává čas posledního zápisu dat enginem (Rozhodnuto 6. 12. 3 A v #1094).
  Jinak by úplná záloha brala přepsané soubory za živé a kopírovala je do `backup/tmp`. Přes bind mount
  Docker Desktop se mtime zachová na sekundu.
- **Kdy:** jen při zavřeném trhu a bez restartu enginu během běhu. Skript se spouští v image produkce
  nad bind mountem, protože Řízený přístup ke složkám blokuje zápis pwsh do `data/` a pyarrow
  hostitele nemusí odpovídat image. Záloha jde na PC jen na `D:\Downloads` (ne na T7), na serveru
  do domovského adresáře.
- **Po společném nasazení C1** je potřeba druhý průchod. Engine do nasazení píše snappy a při startu
  nebo rollu přepíše bary až 14 dní zpět.

Postup na PC v Git Bash z kořene hlavního checkoutu. Na serveru totéž bez `MSYS_NO_PATHCONV`, s cestami
`/srv/gexlens` a zálohou v domovském adresáři. Entrypoint image tam přepne proces na uid 10001, proto
adresáři `$B/log`, kam kontejner píše seznam kandidátů a log, dej předem `sudo chown 10001:10001 "$B/log"`,
jinak skončí `Permission denied`; manifest a kopii zálohy píše hostitel. Na PC Docker Desktop vlastnictví neřeší. Před během zkontroluj
`wsl -d docker-desktop -e free -m` (na serveru `free -m`).
```bash
B=/d/Downloads/gex-c5 ; mkdir -p "$B/data" "$B/log"     # záloha a log mimo data/
IMG=$(docker inspect gex-engine-1 --format '{{.Image}}')  # image běžícího enginu, ne lokální latest
run() { MSYS_NO_PATHCONV=1 docker run --rm --init --cpus 1 --memory 1g --memory-swap 1g --network none \
  -v "$PWD:/src:ro" -e PYTHONPATH=/src/engine/src -v "D:/Downloads/gex-c5:/c5" "$@"; }
# 1. dry-run (jen čtení) a seznam kandidátů, ~7 min
run -v "$PWD/data:/data:ro" "$IMG" python /src/scripts/recompress_partitions.py \
  --data /data --sample-every 0 --list-out /c5/log/kandidati.txt
# 2. manifest, kopie, kontrola kopie (PC 15 GB: ~2 + ~6 + ~4 min)
(cd data && xargs -d '\n' sha256sum < "$B/log/kandidati.txt" > "$B/SHA256SUMS" \
  && xargs -d '\n' cp --parents -p -t "$B/data" < "$B/log/kandidati.txt")
(cd "$B/data" && sha256sum -c --quiet ../SHA256SUMS)
# 3. ostrý běh odpojený od terminálu, průběh v $B/log/apply.log
run -d -v "$PWD/data:/data" "$IMG" sh -c 'python -u /src/scripts/recompress_partitions.py --data /data \
  --apply --manifest /c5/SHA256SUMS > /c5/log/apply.log 2>&1; echo "exit $?" >> /c5/log/apply.log'
# 4. ověření proti záloze
run -v "$PWD/data:/data:ro" "$IMG" python /src/scripts/recompress_partitions.py \
  --data /data --verify-backup /c5/data --manifest /c5/SHA256SUMS
```
Zálohu smaž až po ověření a se souhlasem vlastníka. Při chybě se soubor vrátí ze zálohy
(`cp -p "$B/data/<cesta>" data/<cesta>` z Git Bash nebo z kontejneru, ne z pwsh).

### PostgreSQL

| Tabulka | Účel |
|---|---|
| `oi_eod(symbol, expiry, trading_class, strike, right, date, oi, iv, delta, gamma, theta, vega, close_prem, und_price, captured_ts, tasty_captured_ts)` | **Věčný** denní snímek řetězce — od #519 nese vedle OI i IV/greeks/závěrečnou prémii/ref. spot z ranního průchodu (NULL = model nedodal). Od #736 je v klíči **`trading_class`** (série se neslévají — E4C/EW4/EW…; `''` = souhrn/legacy, historie čitelná dál; čtení Σ přes série dává konzumentům stejná čísla jako dřív, `values_for(trading_class=…)` pro kalendář #513). `captured_ts` = čas IBKR čtení (finalita #463), `tasty_captured_ts` = čas poslední změny hodnoty z tasty (#828; nezměněná hodnota ho neposouvá, čerstvost nedokazuje). Původ hodnoty určuje jen `captured_ts`: vyplněný = IBKR (i když řádek předtím zapsal tasty — IBKR zápis `tasty_captured_ts` nemaže, řádek pak nese oba časy), `captured_ts` NULL a `tasty_captured_ts` vyplněný = tasty řádek; oba NULL = IBKR řádek z doby před #463 (srpen 2026) bez času čtení; tasty nepřepíše řádek s `captured_ts` (#1605), kromě IBKR čtení před publikací po první IBKR obnově po publikaci (#1610 a; řádek pak dostane `captured_ts` NULL). Žádná retence, žádné delete API |
| `gamma_cliff` | Denní odpad gammy po expiraci + metriky následující seance (#576, fáze měření): `next_range_atr`, `next_setups` a od #1115 `next_outside_share` = podíl minut následující Globex seance (do settle) s `band_depth ≤ 0` (třídy outside/no_zone, totéž pravidlo jako stínová brána #1060) z feature logu `derived/{sym}/features/`; NULL = feature log seance chybí, doplňuje se při dalším běhu |
| `map_state` | Stav „tenká mapa" per (seance, symbol) (#1245, fáze měření): medián a p10 \|total_gex\|, medián gammy u ceny a dominance zdí v US RTH, `thin_share` = podíl minut ve stavu thin, `sample_minutes`, `version`. Historie pro **relativní prahy** (25. percentil 20 seancí téhož symbolu); backfill z `levels`/`walldom`/`gexprofile`/`bars` partic při prvním běhu (gamma u ceny jen kde je profil). Vypnutí `GEXLENS_MAP_STATE_ENABLED=false` |
| `em_respect` | Respektování pásma EM per (seance, symbol) (#872, ADR-0028 vzor): zdroj EM (straddle / close prémie), close a dotyky vůči pásmu, `range_vs_em`. `negative_gamma_share` = podíl minut se spotem pod flipem **aktivního řetězu** (expirace ≥ seance s nejvíc minutami levels v seanci do settle, #1452; dřív první expirace s jakýmkoli souborem — NQ 17. 9. 2026 tak měl NULL místo podílu z 1 286 minut), `negative_gamma_minutes` = z kolika minut (spot i flip) podíl vznikl (0 = žádná společná minuta: levels chybí, aktivní řetěz nemá flip nebo bary — podíl NULL; NULL = nevyhodnoceno: nečitelná partice, nebo řádek před #1452 mimo okno backfillu 45 dní, ~36 seancí na symbol z 19. 7.–7. 9.). Sloupec přidává `EmRespectRepository.ensure_schema` ALTERem při startu enginu; startovní backfill přepočte řádky bez počtu minut jednou (první start po #1452: 66 řádků, ~2 min v minutovém cyklu — nasazovat v pauze Globexu nebo při zavřeném trhu, engine dřív než API). |
| `briefing_verdicts` | Verdikt dne per (seance, symbol) (#1090, #1091, ADR-0035 §3 a dodatek 2026-10-17): `verdict` (long / short / none / wait_news), `score`, `votes` JSON `[{name, vote, reason}]`, `rules_version`, `missing` JSON (chybějící vstupy výpočtu: `[]` úplný, NULL řádek z Briefingu před #1595; aditivní sloupec přes `ensure_schema` enginu i API, #1595 e1), `created_at` (první zápis), `updated_at` (poslední, vždy před US openem seance); unikátní `uq_briefing_verdicts_session_symbol`. `rules_version` 4 = mechanika v6 (#1403): pravidla jako v3, vstup tendence verze 5 z CumΔ jen z tisků (ADR-0057 bod 8); statistiky se čtou podle verze. Zapisuje **jen engine** před US openem (kap. 5 „Verdikty dne", #1595); po settle + 15 min doplní `outcome_*` (`open`, `us_open`, `close`, `move_pts`, `move_em`, `hit`, `computed_at` — aditivní sloupce přes `ensure_schema`). `outcome_close` je close posledního baru před settle: bar začínající v okamžiku settle má tisky po settle a nepočítá se. Jedinou konvenci `compute/settle.before_settle` sdílí PDC scénáře a verdiktu, `em_respect` a t6 (#1597, řádky do 27. 12. 2026 mohly brát bar 16:00 ET). Řádky do seance 16. 10. 2026 psal Briefing s jinými vstupy pod touž `rules_version` 3; pět řádků zapsaných po openu před #1585 (id 1, 2, 4, 7, 11) zůstává |
| `feed_comparison` | Shadow porovnání IBKR × tastytrade per (minuta, kontrakt, pole) — jen po dobu sběru M7 fáze 1 (#613). **Historie do 22. 8. smazána 1. 9.** (#965) |
| `feed_comparison_daily` | Zhuštěné souhrny shadow sběru (#965): denní řádky + celkové řádky (`session_date IS NULL`) per symbol × pole s `n`, mediánem a p95 |d| — 40 kB místo 2,5 GB |
| `sentiment_daily`, `sentiment_waves`, `sentiment_episodes`, `news_*`, `signals`, `signal_outcomes`, `track_record` | SentimentLens (per symbol od ADR-0026). `signal_outcomes` (okna 1/5/15/60 min) se od #1796 měří touž funkcí jako reakce zprávy (`signal_job.signal_window_return` → `compute_reactions`): základ je close baru minuty před signálem, konec close posledního baru okna, zápis až minutu po konci okna. Signál v první minutě po otevření nebo po díře v barech výsledek nemá (ADR-0020 dodatek 2026-12-23). `sentiment_episodes` (#565, ADR-0037) = korekční epizody pokus/negace, plně derivované — WavesJob je přepočítává full-replace z `close_z`; sloupec `params_version` nese verzi prahu D / horizontu H (v1 = placeholder 1 σ / 10 dní), změna parametrů = nová verze v `gexlens_engine.compute.sentwaves` a přepočet při příštím běhu jobu. Přeměření: `uv run python scripts/measure_sentiment_episodes.py --era both --out …` (prod DB jen čtení; URL z `GEXLENS_PG_PASSWORD`, port 55432). `news_reactions` je od #998 (ADR-0031) **jeden řádek per event × symbol** se sloupci per okno (`ret_<w>`, `range_<w>`, `vol_z_<w>` jen minutová okna, `cont_<w>`) a per fázi (`deferred_*`, `regime_*`, `computed_at_*`) — 268 → ~56 MB, bez retence (učicí data). Starý tvar (řádek per okno) news-engine při startu odmítne s odkazem na `scripts/migrate_news_reactions_wide.py` (jednorázově, po záloze PG; `--dry-run` napřed); stará tabulka zůstane jako `news_reactions_legacy_<datum>` a maže se ručně až po ověření provozu |
| `release_moves`, `release_previews`, `release_hypotheses` | Ohlášené releasy (#1296, ADR-0044), news-engine. `release_moves` PK (`cluster_ts`, `symbol`) = naměřená fakta za shluk USD releasů (FF High/Medium ve stejné minutě) × ES/NQ: `family` (CPI, NFP, FOMC, PPI, PCE, RETAIL, ISM_SERVICES), `headline` + `headline_event_id`, `surprise_sign` (NULL = actual/forecast chybí), `vol_ref_bp` (medián denního rozsahu 20 seancí před seancí releasu / close před ním), `exc_15m_bp`, `ret_15m_bp`, `ret_60m_bp`, `tod_med_15m_bp` (jen releasy od registrace hypotéz, pro M1), `measured_at`; ~320 řádků za 26 měsíců, +~10 za měsíc, píše jen `ReleaseMovesJob` (upsert). `release_previews` PK (`cluster_ts`, `symbol`, `stage` T60/T15) = každý odhad v upozornění před releasem (`n`, `expected_p50_bp`, `expected_p75_bp`, `vol_now_bp`, `sent`; `sent = false` = etapa přeskočená po pozdním startu) a zároveň dedup etap přes restart. `release_hypotheses` PK (`hypothesis`, `symbol`) = stav registru (H1, H3, M1): `n`, `hits`, `wilson_lb/ub`, `status` testing/verified/rejected, `decided_at_n`, `outcomes` JSON; přepisuje se po každé změně živého řádku, ale **vyhodnocený úsek** (releasy do posledního kontrolního bodu, u rozhodnuté hypotézy do rozhodnutí, a stav) se přebírá z předchozího řádku — rozhodnutí se zpětně nemění. **Tabulku nemazat ručně** (zmrazení by se ztratilo). Definice a kritéria hypotéz v DB nejsou (kód `gexlens_news/release_hypotheses.py` + ADR-0044). Založí je `ensure_sentiment_schema` (jen aditivně) — **před nasazením záloha PG** |
| `setups` | Setupy vč. `context` JSON (od #575 nese band_sharpness/band_sharpness_pct/band_depth; od #952 i `band_metrics_version` = 2 — hloubka pásma nad Major se mapuje na (1, 2] místo saturace na +1, v1 a v2 se nesmí sdružovat; po rebuildu spustit `scripts/backfill_band_metrics.py`, idempotentní podle verze) a `mechanics_version` (v5 od #859: setupy z doby zamrzlého Max Painu (#826) se nehodnotí — nemažou se, jen se verzí vyřazují ze statistik; v6 od #1403: dávkový bump — CumΔ z tisků, objem proti maximu seance, FA ρ, spot se stářím, brána nad čistým R, obsah v ADR-0034 doplňku 31. 10. 2026; řádky v5 zůstávají s verzí 5). Od #1403 nese `context.confidence_band_adjust` 0 ve všech třídách polohy (verdikt #1064), starší řádky svůj posun |
| `paper_accounts`, `paper_events`, `paper_orders`, `paper_order_changes` | Paper účet (#1187 fáze 1, ADR-0040): účet 1 (start 50 000 $ v jednotkách plného kontraktu, `halted` = kill switch), události (vklad/výběr/poznámka), ordery (side, qty, typ, entry/stop/cíl, status `working/open/closed/cancelled`, fill/exit ceny a čas, `exit_reason` stop/target/manual/settle/kill, `pnl_usd`, `fees_usd`, `r_multiple`, `risk_usd`, `context` JSON, `journal_entry_id`). Fily dělá engine per symbol po cyklu pipeline (`gexlens_engine.paper.PaperBroker`) proti 1min barům; `fees_usd` = kontrakty × poplatek podle instrumentu orderu (ES a NQ `fee_per_contract_usd`, MES a MNQ `fee_per_micro_contract_usd`) z platné verze parametrů setupů — novou verzi převezme za běhu spolu se `SetupEngine` (#1402; dřív jen při startu enginu); uzavřený obchod zapíše do `journal_entries`/`journal_trades` (typ `obchod`, tag `paper`). |
| `setup_params` | Verzované prahy šablon setupů (#794 fáze 2, ADR-0033): append-only, poslední řádek platí; `created_by` (`engine` seed / `ui` / `script`), povinná `note`, `mechanics_version`, `params` JSON. Engine při prvním startu založí seed z `.env` + defaultů (od té chvíle **store přebíjí `.env`** klíče `GEXLENS_SETUP_*`), novou verzi přečte po NOTIFY nebo v k-tém cyklu. Setupy nesou `params_version` (NULL = před store). |
| `adhoc_view` | Most UI → engine pro ad-hoc pohled (#521 C), viz kap. 12 |
| `option_plans` | Plán opce QQQ ke scénáři dne NQ (ADR-0062 K2 A, #1742, kap. 5 „Plán opce QQQ ze scénáře dne“). Řádek vznikne jednou v 9:15 ET a JSON z 9:15 se zpětně nepřepisuje: `scenario_id` (unikátní, bez cizího klíče, protože scénář smí uživatel smazat), `day`, `created_at` (štítek minuty scénáře, u restartu čas startu), `rules_version`. `status` je `sestaven` (z ranního snímku, nebo celý z 9:31 — pak nese `plan.repricing.plan`), nebo `bez opce`. `verdict` je hlavní slovo verdiktu hlavního plánu (`čeká` / `neobchodovat`, K12 A), u plánu bez opce NULL. Sloupce popisují aktuální stav plánu (vlastník 11. 11., #1738), stav z 9:15 zůstává v JSON. Platný plán řádku je `plan.repricing.plan`, když existuje (pak je `plan.main` null), jinak `plan.main` a `plan.shadows` (ADR-0062 K4 bod 10). Vybírá ho jediná čistá funkce `storage/option_plans_store.effective_plan` (API #1743, vyhodnocení F3, obrázek F4b). JSON `plan` nese `slot`, `reasons`, `levels_nq` (úrovně scénáře), `chain` (zdroj, čas, spot, poměr a pokrytí obou expirací; `zero_dte.quoted_share` patří k P1 stínu B, Rozhodnuto 10. 11.), `main` (celý plán, `compute/option_plan.plan_to_json`) a `shadows` (`entry_b`, `wick_test`). Přecenění v 9:31 ET (#1769) přidá jednou klíč `repricing`: `slot`, `reasons` (proč se ceny nezapsaly, nebo proč plán zůstal bez opce), `chain` (snímek 9:31), `prices` (sady cen úplného plánu podle klíčů `main`, `entry_b`, `wick_test`: bid, ask, IV, delta, `quote_ts`, `at_targets`) a `plan` (celý plán z 9:31 u plánu bez opce z 9:15: `levels_nq`, `main`, `shadows`). `evaluated_at` a `result` zapíše jednou vyhodnocení po close (F3 #1748, kap. 5): `result` = `rules_version`, `main` a `shadows` (`entry_b`, `wick_test`), každá část se `status`, `reasons`, `entry`, `trigger_b`, `outcome`, `events` (druh, čas, cena QQQ), `bars` / `bars_expected` a `variants` (`kind`, `entry_quote`, `pricing` = P3 a P4 při spoušti se zaplacenou cenou z ask a modelem s IV kotace: `paid`, `at_stop`, `at_tp1`, `at_tp2`, `rr`, `rr_strict`, `loss_at_stop_usd`, `drawdown_usd`, `model_label`; `budget`, `exit_tp1` a `exit_hold` s naměřeným bid a `pnl_usd`, `gaps`); schéma se tím nemění. `image_path` a `image_bytes` zapisuje API s PNG plánu (F4b #1744, kap. 5): cesta `scenarios/QQQ/{den}/plan-{id}-{stav}.png` a velikost pro hlídání místa. Sloupec `image_bytes` přidá dopředná migrace v `ensure_schema` (`ALTER TABLE … ADD COLUMN`, výchozí 0), proto před nasazením F4b záloha PG. `live_alerts` (JSON, NULL = žádný) nese odeslané přechody živého stavu `[{event, ts, sent_at, final}]` (F3b #1757, `claim_live_alert`, kap. 5). Přidá ho táž dopředná migrace, proto před nasazením F3b záloha PG. API ho přepošle beze změny v `GET /option-plans` (F4d #1841). Tabulku zakládá engine při startu (`ensure_schema`), před prvním nasazením záloha PG. API ji čte (`GET /option-plans`, kap. 7) a zapisuje jen sloupce PNG; `ensure_schema` volá i API při prvním dotazu, kdyby startovalo před enginem |
| `daily_setup_bars` | Denní bary denního setupu „Slabý závěr“ (#2055, ADR-0064 bod 7), PK (`symbol`, `day`): řádek za každý uzavřený obchodní den. Ceny `open`/`high`/`low`/`close` jsou upravené o mezery rollů (`gap_sum` = součet mezer v minutě závěru, skutečný závěr = `close + gap_sum`); `minutes`, `excluded` (minuty vyřazené při ověření rollu), `first_ts`, `close_ts`, `incomplete`, `computed_at`. Den bez baru (mezera dat) má pole baru NULL. Bez delete API; uzavřený den se nepřepisuje |
| `daily_setup_trades` | Signály a obchody denního setupu, PK (`variant`, `definition`, `symbol`, `signal_day`): `decided_at` = čas uzavření dne signálu (NULL = zpětný dopočet před prvním během úlohy), `ibs`, `atr`, `stop`, `status` (`pending` čeká na vstupní minutu, `open`, `closed`, `unfilled`), `entry_ts`/`entry`/`cost`, `exit_ts`/`exit`, `reason` (obchod `stop`/`rule`/`time`; neprovedený signál `late`/`missing`/`stop`, u něj je `entry_ts` vstupní minuta a `entry` její open jen u důvodu `stop`), `rolls` JSON (hranice rollů uvnitř obchodu), `positioning` JSON (kontext positioningu signálu pro pravidla v2, #2126: `close` = závěr dne signálu ve skutečné ceně, `rules` s klíči `v2_gamma`, `v2_put_wall`, `v2_max_pain` a u každého `definition`, `state` `holds`/`fails`/`no_data`, `reason` u `no_data`, `values` = přečtené hodnoty, `row_ts` = štítek přečteného řádku, `read_at` = čas přečtení archivu OI; zapisuje se s novým řádkem a nemění se), `computed_at`. Ceny jsou upravené; USD a R se neukládají, počítají se při čtení z `compute/daily_setups`. Řádek se mění jen dopředu (`pending` → `open` → `closed`), skončený a neprovedený nikdy |
| `daily_setup_rolls` | Přepnutí kontraktu pro denní setup, PK (`symbol`, `new_contract` = kontraktní měsíc `YYYYMM`): `old_contract` (NULL = výchozí stav, ne přepnutí), `detected_at`, `boundary_ts` a `gap` (první minuta nového kontraktu a mezera; zapisují se spolu), `excluded` JSON (vyřazené minuty), `assigned` JSON (úseky přiřazených minut ověřených dnů: kontrakt, počet, první minuta; ověření dalšího dne z nich pokračuje), `verified_through` (poslední ověřený den), `verified_at` (konec ověřování; hranice a mezera se potom nemění), `halt_reason` (proč záznam stojí; úloha ho sama nemaže). Řádek zapisuje úloha denního setupu: zjištění přepnutí a výsledek ověření každého dne spolu s jeho uzavřením, jednou transakcí (#2056); prosincové přepnutí 2026 doplní engine při zavedení schématu. Bez delete API |
| `daily_setup_state` | Stav řady denního setupu, PK `symbol`; není to záznam, přepisuje se: `started_at` (první běh úlohy, zapisuje se jednou), `closed_day` a `checkpoint` JSON (stav po posledním uzavřeném dni, ze kterého úloha po restartu pokračuje), `status` (`running`/`waiting`/`halted`), `reason` a `detail` (důvod čekání nebo stání), `evaluated_to` (poslední vyhodnocená minuta), `preview` JSON (prozatímní řádek neuzavřeného dne), `updated_at` |
| `watchlist`, `alerts`, `annotations`, `settings` | CRUD přes API |

### Úplná záloha jedním balíčkem (#1799, epika #1094)

Jeden tar se vším, co po pádu stroje nejde pořídit znovu: aplikace přijde z GitHubu,
zbytek z balíčku (zadání vlastníka 12. 11. 2026). Formát a klasifikace tajemství
jsou v kap. 14 „Formát balíčku úplné zálohy“.

- **Obsah:** `pg_dump -Fc` **celé** databáze (žádný seznam tabulek, nová data se zálohují
  sama), celé `data/` kromě dopočitatelných `ticks/` (ADR-0029), `logs/`, pracovního
  `backup/tmp/`, rozpracovaných `*.tmp` a `local/` (stav a nastavení stroje, #1847/#1848),
  konfigurace bez tajemství, `manifest.json` a `RESTORE.md`. Heslo IB Gateway
  (`secrets/ibkr_password`) leží mimo `data/` a do balíčku se nedostane.
- **Spuštění:** tlačítko Settings → Záloha → „Úplná záloha“ (F4 #1801, uživatelský manuál
  kap. 13), `GET /backup/full` s hlavičkou `X-GEXLens-Token`, nebo CLI v kontejneru API.
  Nativní stažení prohlížečem (prohlížeč bez File System Access API, např. Firefox) hlavičku poslat
  neumí a token do URL nesmí: UI si vyžádá jednorázový lístek `POST /backup/full/ticket`
  (za tokenem) a stáhne `GET /backup/full?ticket=…`. Lístek platí 5 min, spotřebuje se prvním
  použitím (i neúspěšným) a drží se v paměti procesu API (jeden proces uvicornu); restart API
  ho zneplatní. CLI:
  `docker compose exec -u gexlens api python -m gexlens_api.full_backup --out /app/data/local/zaloha.tar`
  (`-u gexlens`, ať výstup nepatří rootu; API běží jako uid 10001, #542). Kontejner zapisuje
  jen do `/app/data`, takže balíček vzniká v `data/local/` (CLI adresář založí). Tam se počítá
  do `disk_limit_gb` a ubírá místo na disku dat: hned po vzniku ho přesuň mimo `data/`.
  `--meta-dir <adresář>` zapíše jen dump, konfiguraci, manifest a `RESTORE.md` (noční záloha
  F7a #1804 a snímek synchronizace #1851; `data/` zálohuje restic přímo, bez kopie ~13 GB).
  Cíl uvnitř zálohovaných částí `data/` CLI odmítne, protože by se další záloha zabalila
  sama do sebe. Povolené jsou `data/local/…` a cesty mimo `data/`.
- **Průběh:** `pg_dump` jde do `data/backup/tmp/full-<čas>-<pid>/`, soubory změněné za
  posledních 24 h (dnešní partice, průběžně doplňované JSONL) se zkopírují tamtéž a teprve
  potom začne stream. Velikosti jsou tak známé předem a `Content-Length` přesně sedí.
  Engine dnešní partice dál přepisuje (`os.replace`), ale do taru jdou z kopie. Do prvního
  bajtu proběhne dump, výpis `data/` a kopie živých souborů (nginx má `proxy_read_timeout`
  3600 s; doba na PC se změří při ostré záloze, #1799). Stream běží po 1 MiB, paměť API nezávisí na velikosti dat.
- **Za otevřeného trhu** záloha nic neblokuje (čte jen soubory a PG, minutový cyklus enginu
  na ni nečeká). Manifest nese `market_open` a u souborů z kopie `live: true`: dnešní partice
  mohou být neúplné. Změní-li se během streamu starší soubor mimo kopii, stream skončí chybou
  v logu API („se změnil během zálohy“) a klient dostane neúplný soubor (méně bajtů než
  `Content-Length`). Zálohu pak stačí spustit znovu.
- **Souběh a úklid:** naráz běží jen jedna úplná záloha (jinak 409). Přerušené stahování
  i odpojení během přípravy ukončí `pg_dump` a smaže pracovní adresář. Adresáře
  `full-*` starší 24 h (pád API uprostřed streamu) uklidí další běh.
- **Obnova:** jedním příkazem `scripts/restore.ps1` (PC) nebo `scripts/restore.sh` (server),
  kap. 14 „Obnova ze zálohy“ (#1800).
- **Gzip:** odpověď nese `Content-Encoding: identity`, `GZipMiddleware` ji tak nebalí. Parquety
  i dump jsou komprimované a komprese by zahodila `Content-Length`. Totéž platí od #1799 pro
  `GET /backup/postgres`.

## 7. API reference

Interaktivní dokumentace: `http://127.0.0.1:8010/docs` (OpenAPI; dev stack `:8011`).

### REST

| Endpoint | Popis |
|---|---|
| `GET /health`, `GET /status` | Liveness; agregovaný stav pipeline (`lines_utilization` je od #630 měřená špička; `symbols` = symboly s pipeline, např. „ES,NQ“ — Briefing podle něj ukáže „Engine pro tento symbol verdikt nepočítá“, #1595). Pole `chain_source` / `spot_source` nesou aktivní zdroj dat (#614), `feed_crosscheck*` verdikt křížové kontroly (#517 A), `connection_offline_for_s` délku výpadku IBKR (#770), `role`, `epoch` a `ibkr_on_server` ze souborů stroje (#1848; přepínač „IBKR na serveru“ #1977: `false` = stavová lišta `IBKR: vypnuto`, `null` = soubor stroje nejde přečíst), `tasty_rate_limited` / `tasty_heals` / `tasty_budget` stav DXLink subskripce (#863, #936, #982), `tasty_kpi` KPI stability streamu per seance (#1214: výpadky, rate limit, RTH minuty bez eventu, tasty mrtvá strana, podíl greeks; uzavřené seance v `data/reports/tasty-kpi.jsonl` a v logu `tasty KPI …`), `cumdelta_source` (`midpoint`, od mechaniky v6 `aggressor`, ADR-0057) + `cumdelta_coverage[symbol]` (v1.4, ADR-0032: `printed_volume`, `unknown_volume`, `structured_volume`, `fallback_volume`, `dropped_no_delta`, `printed_share`; `fallback_volume` = přírůstek kontraktů bez jediného tisku s deltou (tisk bez delty nese jen počet v `dropped_no_delta`), od #1618 kontrakt jen s tiskem bez strany nese jeho objem v `unknown_volume` a zbytek baru ve `structured_volume`, dřív celý bar navíc ve fallbacku — podíly před nasazením a po něm nejsou srovnatelné; od #1460 `printed_share_total` = podíl tisků se stranou z celého přírůstku objemu včetně struktury; od v6 oba podíly jen z tisků spárovaných s měřeným přírůstkem objemu, `printed_volume` nese všechny tisky včetně minut bez baru kontraktu, a bez spárovaného objemu (start do fallbacku řetězu) je podíl `null` = neměří se, ne 0 (pod midpointem 0 jako dřív; ADR-0057 doplněk 18. 10.); a `trade_branch` = stav trade větve aktivního řetězu podle ADR-0057 bod 3: `running` / `gap` (otevřený trh, stream odpojený, univerzum mlčí nad práh hlídače 3 min RTH / 10 min Globex nebo od minulého vzorku uplynulo víc než týž práh (zamrzlý proces, #1774), nebo trasy tisků patří předchozímu řetězu — od v6 minuta s NULL CumΔ; od v6 rozhoduje tracker, pro který se trasy stavěly, takže po rollu s předáním běží aktivní D+1 hned, ADR-0057 doplněk 20. 10.) / `closed` / `off` = bez tasty větve), `map_state[symbol]` stav „tenká mapa" (v1.10, #1245: `thin`, podmínky `thin_gamma`/`weak_walls`/`fused` jako true/false/null = bez dat, `reasons`, `gex_abs`, `gamma_abs`, `spread_pct`), `wide_oi_last_change_ts[symbol]` a `wide_oi_published[symbol]` = stáří tasty křídel OI aktivní expirace mimo obálku IBKR (#1611, jen s `GEXLENS_TASTY_WIDE_OI`): čas poslední ZMĚNY křídla (tasty zapisuje jen změněnou hodnotu) a zda nese dnešní publikaci CME = liší se od téže expirace předchozího obchodního dne aspoň u jednoho křídla (pondělí proti pátku; Rozhodnuto 26. 10., a — tasty nese publikaci už ~01:45–02:30 UTC, #1626, za pátek přes víkend — 24.–25. 10. 2026 až v neděli —, takže čas změny o ní nic neřekne); `null` = publikaci dne nečekáme (před oknem 07:00 CT, víkend, svátek NYSE; po rollu v settle, kdy aktivní je expirace dalšího dne) nebo není s čím srovnat (den bez křídel: ad-hoc pohled, tasty mlčí od půlnoci; expirace bez předchozího obchodního dne). Srovnání (~9 ms) běží jen při nové změně křídel, každou minutu jen dotaz na čas změny (~1,5 ms, index PK). `false` = OI zdi, Max Pain a P/C z poloviny na předchozí publikaci; po 60 min po okně alert `wide_oi_stale` (Telegram přepínač Chybí OI); `ibkr_oi_published[symbol]` = protějšek pro strany uvnitř obálky (#1952, každá pipeline, i bez tasty): nese IBKR archiv aktivní expirace dnešní publikaci podle téhož pravidla jako stráž kalibrace ρ (`archive_carries_publication`, #1981): strany s IBKR měřením proti téže expiraci předchozího obchodního dne (`OIEodRepository.ibkr_vs_previous_day`); při aspoň 10 společných stranách do 1 % od podkladu se jich musí změnit aspoň 15 % (částečná publikace NQ 4. 12. 2026: u podkladu 0/96, na křídlech 18/116 = `false`), jinak stačí jedna změněná strana; `null` = publikaci dne nečekáme (před oknem, víkend, svátek), po okně ještě nebylo IBKR čtení (čtení z 00:00 UTC nese z principu předchozí publikaci) nebo není s čím srovnat; srovnání jen po novém IBKR čtení, jinak dotaz na verzi archivu (`archive_version`). `false` u kteréhokoli z obou klíčů ukáže v hlavičce chip „OI z předchozí publikace“; alert IBKR strana nemá (Rozhodnuto 5. 12.: #1952 A + C). **Chybějící klíč znamená „neměří se"**, ne „je to v pořádku" — od #756 chodí status i bez jediné pipeline a `connection` nese skutečný stav spojení |
| `GET /push/status` | Push na Telegram (#1175, #1284), bez tokenu: `configured`, `quiet_hours`, `daily_cap`, `sent_today`, `last_sent_at`, `last_error`, `enabled` (hlavní vypínač), `master` {`setting`, `label`, `help`} a `groups[]` {`key`, `label`, `topics[]` {`key`, `setting`, `label`, `help` = řádky tooltipu, `enabled` = efektivní hodnota po dědění}}. Token bota ani chat id nevrací. Čte ho Settings → Notifikace i `scripts/lib/OpsAlert.ps1` |
| `POST /engine/reconnect` `{"target": "ibkr"\|"tasty"\|"both"}` | Ruční přepojení (#950): zapíše razítko do `settings`, engine ho vyřídí při nejbližším pollu (kap. 5). Bez tokenu jako `/settings` — nová třída expozice nevzniká, kdo dosáhne na port, může spojení rozbít už přes `PUT /settings/ibkr_port` |
| `GET /gexforward/{symbol}` | Forward GEX bloky per budoucí den (#519) |
| `GET /search?q=`, `POST /adhoc/{symbol}` | Našeptávač: CME katalog + akcie/ETF/indexy (`kind` futures/equity) + volný ticker mimo katalog (#206); `/adhoc` přijme kořen i akcii (gramatika ADR-0041) a pošle `pg_notify(gexlens_adhoc)`, engine pohled založí do sekundy (dřív poll à 30 s) |
| `GET /bars/{symbol}?date=` | Lehké 1min OHLCV bary seance (#674/#678) — bez /replay balíku |
| `GET /news?from&to&category&importance&kind&limit&symbol` | Feed zpráv pro obrazovku **News**: nejnovější první, `limit` 1–1000 (výchozí 200, UI 100) — strop uřízne nejstarší. Karta nese `reactions_bp` a `reaction_contaminated` (symbol = `symbol`) a `significance` (stupeň významnosti, ADR-0045) a `topic_value` (index tématu k okamžiku zprávy; výpočet je O(řádky × eventy kategorie) za 2 dny zpět, 100 řádků ~1 s, 6h okno ~12 s — pro velká okna nepoužívat). Graf ho od #1290 nečte Řádek nese i `content_tier` (tier obsahu 1–3 / null, ADR-0059; totéž `/news/upcoming` a `/news/{id}`). |
| `GET /news/markers?from&to`, `GET /news/markers?ids=` | **Zprávy pro markery grafu** (#1290). Rozsah `[from, to)` **bez stropu počtu**; délka nejvýš 26 h (okno seance má 24 h, v den přechodu DST 25 h), delší, chybějící `from`/`to` nebo `from ≥ to` = 422 — frontend načítá po seancích [17:00 CT D−1, 17:00 CT D). `ids` = 1–100 id čárkou (proklik z upozornění), neexistující id se vynechá; `ids` spolu s rozsahem = 422. Kompaktní sloupce `id, ts_event, kind, category, importance, title, summary, sentiment_dir, sentiment_score, forecast, previous, actual, surprise_z` + `surprise_direction` u scheduled + `significance` (stupeň významnosti 0–3 / null z `compute/news_significance.py`, #1305, ADR-0045 — i u `ids`, proklik vrací i nevýznamné zprávy; frontend podle něj filtruje „Významné“ a řadí dialog, pravidla nekopíruje); bez `body`, `raw`, reakcí a `topic_value`; řazení vzestupně. Odpověď jde přímo přes `JSONResponse` (řádky jsou po převodu čisté JSON typy). Frontend (`useChartNews`): den jedním dotazem, cache per datum seance (ES i NQ sdílí); živý den WS `news` (dávky po 2 s) + každou minutu `from = poslední úspěšné dotažení − 30 min` (zacelí i výpadek REST delší než okno); celý den znovu po reconnectu i po (znovu)zahájení odběru (vypnutí/zapnutí News, návrat z Daily či z jiného dne); historické dny (#788) líně po jednom. Chyby per den, maže je úspěch téhož dne; dotažení nebo push beze změny nemění stav (žádný re-render), „teď" pro nadcházející se posune jen s vydaným plánovaným eventem. Markery uzavřených seancí se cachují per den (`closedDayMarkers`), při živé změně se přestaví jen živý den. Měřeno 25. 9. 2026 na produkčních datech (read-only, `scripts/measure_news_markers.py`): špičková seance 16. 9. 4 971 zpráv → PG 22 ms, odpověď ~0,3 s, JSON 1,9 MB / gzip 0,43 MB; běžná seance (~3 tis.) ~0,2 s a 0,3 MB; `ids` ~12 ms |
| `GET /news/breaking?at&hours&limit` | **Karta Breaking news** (E-6.28b, ADR-0059 bod 4 a 8): významné zprávy za `hours` (1–72, výchozí 12), nejnovější první, nejvýš `limit` (1–200, výchozí 50). Výběr `gexlens_news.breaking.is_breaking` při čtení: efektivní tier 1–3 z prvního doručení a kopií `news_event_sources` viditelných v čase, článek (tier 3) jen s příjmem ≤ 60 min po publikaci. Položka: `id`, `ts_event`, `title`, `confirmed` (tier 1–2), `is_key`, `group`, `theme`, `sources` (první doručení + kopie, `delay_s` = příjem − `ts_event`) a `impact.{ES,NQ}` = `state` (`running` do uzávěru posledního baru okna, bary minut M … M+4 od minuty zprávy, zpráva v 14:30:20 do 14:35:00 (#1502 = V2, dřív 14:36:00) / `fixed` / `closed` zpráva při zavřeném trhu nebo těsně před ním bez barů po zprávě či s odloženou reakcí / `no_data` mezera v barech při otevřeném trhu), `elapsed_min`, `ret_bp` (změna od close posledního uzavřeného baru před zprávou, okno 5 min, `compute_reactions`), `range_bp`, `excursion_bp` + `excursion_direction` (ADR-0043 od minuty zprávy, okno roste do 5; bez hodiny barů pro σ `null`), `contaminated` (K1 v měřeném úseku od close základu do konce posledního baru okna, i event mezi základem a zprávou, #1502 = a; jen eventy známé v čase). **Počítá API** z `derived/{ES,NQ}/bars` (`api/src/gexlens_api/breaking_card.py`): partice v paměti podle mtime (nejvýš 24), bary jen kolem zpráv (hodina před, okno 5 min; pětidenní základ přes zavření jen u zprávy v první minutě po otevření, kdy ještě není uzavřený bar po otevření), zafixované dopady v paměti podle obsahu barů (přepsaný bar = přepočet). Měřeno v kontejneru 10. 10. nad produkčními daty: 50 položek ~90–110 ms, první dotaz po startu ~1,8 s (načtení partic). Bez `at` živě včetně rozpracované minuty; `at` (ISO s pásmem, jinak 422) = replay z dat dostupných v `at` (uzavřené minuty, příjem i kopie ≤ `at`); kategorie a importance jsou ale dnešní (klasifikace nemá čas v `news_events`). Top-level `market_closed` = trh zavřený v `as_of` |
| `GET /oidelta/{symbol}/{expiry}` | ΔOI posledních dvou archivovaných **obchodních** dnů + top movers (#674; víkend se přeskakuje a změna se počítá jen na stranách obou archivů — #1309) |
| `GET /journal`, `POST/PATCH/DELETE /journal/*` | Deník tradera (#673, fáze A) |
| `GET /setups/params`, `POST /setups/params` `{params, note, created_by?}` | Parameter store setupů (ADR-0033): platná verze + historie + defaulty + `mechanics_version` a `net_r_gate` (#1402: brána a Knihovna nad čistým R po nákladech mikra, tedy mechanika v6 — popisky UI se ptají jeho, ne prahu mechaniky); POST založí novou verzi (jen změněné klíče, zbytek defaulty; neznámý klíč/typ nebo záporný poplatek = 422, `note` 3–500 znaků po ořezu mezer, jinak 422) a probudí engine NOTIFY. Autonomie stupeň 1: zapisuje člověk, ne smyčka. **Stádia buněk (#1323) tudy neměnit:** vynechané `shadow_cells` / `trial_cells` se převezmou z platné verze, jiná hodnota = 422 s odkazem na `POST /setups/stage` (typicky starý snímek parametrů — načíst znovu). `trial_budget_setups` 1–20, `trial_budget_r` 0,5–6, jinak 422. Settings → Risk management posílá parametry bez klíčů stádií a bez náhradního důvodu. |
| `POST /setups/stage` `{cell, stage, budget_setups?, budget_r?, note, created_by?}` | Knihovna setupů (#1323, ADR-0038 dodatek 2026-10-01): změna stádia **jedné** buňky `TICKER:šablona` (ticker instance v kanonickém tvaru, ADR-0041: `NQ`, pinovaný `NQZ6` je jiná buňka) na `auto` / `shadow` / `trial` → nová verze `setup_params` + NOTIFY. Server čte platnou verzi a mění jen tuto buňku; **začátek zkoušky nastaví sám** (teď) a orazí ji svou `SETUP_MECHANICS_VERSION` — opakované `trial` = obnovení s rozpočtem od nuly. Engine zkoušku uplatní až od `started_at` (cyklus s časem zaokrouhleným na minutu ji tak převezme v příští minutě) a jen na téže mechanice; zvednutí mechaniky zkoušku ukončí (Auto, bez zápisu). `budget_setups` (celé číslo 1–20) a `budget_r` (0,5–6) jen u `trial`, chybí = `trial_budget_*` z parametrů. 422: špatný formát buňky, neznámá šablona, rozpočet mimo meze nebo u jiného stádia, krátký `note`, neplatné `stage`. 409: stádium se nemění (Auto → Auto, Stín → Stín) nebo store ještě nemá verzi. 201 = tělo jako POST `/setups/params`. Volá UI Setupy → Knihovna (dialog s povinným důvodem). |
| `GET /setups/{symbol}?date&status` | Stránka tabulky setupů: posledních 200 podle `created_ts DESC, id DESC` (id rozhodne shodný čas vzniku — 31 dvojic v produkci) + `total_count` = všechny řádky se stejnými filtry (`count_for`; null při nedostupné DB). Řádek nese `after_settle` (#1324, `born_after_settle`) a `excluded` (#1346, důvod značky `context.excluded`, např. `vstup_mimo_bary`, jinak null): UI takový řádek ztlumí se štítkem („po settle, mimo souhrn“ / „vstup mimo bary, mimo souhrn“) a filtr „Jen obchodovatelné“ ho skryje. **Není podklad statistik** — agregace nad stránkou je klouzavé okno (#1319). `date` = UTC den vzniku (Deník jím hledá setup u zapisované minuty). |
| `GET /setups/summary?symbols=ES[,NQ]&all_versions&sim_account_usd&sim_risk_pct` | Souhrn setupů z **celé historie** (#1319): čistá funkce `compute/setup_summary.py` nad `SetupsRepository.summary_facts` (bez stropu, jen potřebné sloupce + `context`). Skupiny `all` / `tradeable` / `shadow` / `unruled` (podle `context.tradeable`; bez `tradeable`+`contracts` = před pravidly): `count`, `active`, `closed`, `wins`, `win_rate`, `sum_r`, `avg_r`, `gross_usd` / `fees_usd` / `net_usd` na 1 kontrakt (R × stop × `paper.POINT_VALUES`; poplatky = Σ uzavřených podle instrumentu, `setup_summary.contract_fee_usd`: ES a NQ `fee_per_contract_usd`, mikra `fee_per_micro_contract_usd`, #1402), `ev_r`, `ev_usd`. Dále `shadow_reasons` (podle `trade_block`), `account` (jen tradeable: R × `max_loss_usd` − `fee_usd`, `net_pct`, max DD chronologicky podle uzavření; null bez risk kontextu), `today` (seance `trading_session_date`; uzavřený dle `closed_ts`, aktivní dle vzniku), `band_gates` (#1060), `regimes` (šablona × `gex_regime`, cíl vs. stop), `performance` (denní ΣR, Sharpe celkem/30, max DD v R, volitelná USD simulace mikro kontrakty #679 při obou `sim_*` > 0; náklad mikra jako `avg_net_r` níž), `legacy_count`, `total_count`, `unpriced_symbols`, `after_settle_count` (#1324: setupy zvolených verzí vzniklé po settle vlastní expirace, `compute/setups.born_after_settle`; ze všech čísel souhrnu jsou vyřazené, v DB zůstávají), `excluded_count` (#1346: setupy zvolených verzí se značkou `context.excluded` a ne po settle — vznik nad zamrzlým spotem; vyřazené stejně). Obojí drží jeden predikát `compute/setups.counts_in_stats` (`SetupFact.in_stats`), který čtou souhrn, Knihovna (`cells`) i `SetupsRepository`. Výchozí jen `SETUP_MECHANICS_VERSION`, `all_versions=true` přidá starší; poplatky (`fee_per_contract_usd`, `fee_per_micro_contract_usd`, obě pole jsou v odpovědi) a účet z platné verze parametrů setupů. Prázdné `symbols` = 422, nedostupná DB = 503 (souhrn se nevydává za prázdný). Čtou ho Setupy (1 symbol) a Stats (portfolio watchlistu pro Výkon, aktivní symbol pro režimy). **Knihovna (#1323):** skupina `trial` (obchodovatelné s `gate_overridden` — podmnožina `tradeable`, ne další sčítanec), v `shadow_reasons` důvod `user`; `cells` = buňky ticker × šablona (`compute/setup_library.library_cells`, vždy jen aktuální mechanika bez ohledu na `all_versions`): tickery z `symbols`, které mají setup v okně brány, plus **vždy** tickery s nastaveným stádiem (`configured_tickers`, i mimo `symbols` — jejich řádky API dočte, souhrn sám zůstává jen pro `symbols`), šablony `TEMPLATE_REGISTRY` bez `disabled_templates`; pole `cell`, `ticker`, `template`, `template_number`, `stage` (nastavené), `effective_stage` (vyčerpaná zkouška nebo zkouška jiné mechaniky = `auto`), `trial` (`started_at`, `budget_setups`, `budget_r`, `mechanics_version`, `setups` vč. otevřených, `sum_r`, `spent` = rozpočet vyčerpán), verdikt brány **teď** `gate_verdict` / `gate_n` / `gate_lb` (`risk.affordable_rows` + `template_gate`, okno `gate_window_start`, vstup `setup_library.gate_results` — do v5 hrubé R, od v6 čisté R jako `avg_net_r`; táž cesta jako engine), `avg_r`, `avg_net_r` (R − round-trip mikra ADR-0030 / (stop × bod mikra), `setup_summary.net_r`; round-trip `round_trip_cost_usd`: do v5 konstanty MES 2,49 $ a MNQ 1,74 $, od v6 poplatek mikra z parametrů + skluz 1 tick na stranu, MES 3,72 $ a MNQ 2,22 $, ADR-0030 dodatek 2026-10-30), `net_usd` (Σ čistý P/L vzorku brány v reálných mikro dolarech: kontrakty × (R × stop × bod mikra − round-trip), kontrakty z `context.contracts`, starší řádky dopočte `position_size`; `setup_library.cell_net_usd`), `n_needed` (`risk.samples_needed`: ((1,645 + 0,84) · σ / 0,2)², nikdy pod `template_gate_min_samples`; null pod 2 vzorky nebo při σ = 0 pod minimem brány), `sessions`, `per_session`, `window_capacity` (⌊`per_session` × `template_gate_days`⌋ — víc vzorků okno brány při dnešním tempu nepojme), `sessions_to_decision` (0 = stačí, null = nejde odhadnout nebo `window_capacity` < `n_needed`); řazeno podle `gate_n / n_needed` sestupně, bez odhadu na konci. `brakes` = stav brzd účtu teď (`library_brakes`: `brake_state` nad `realized_since(week_start)` aktuální mechaniky, **napříč symboly** — nezávisí na `symbols`): `session`, `day_r`, `week_r`, limity `daily_brake_r` / `weekly_brake_r` / `max_template_stops_per_day`, `block` (`daily_brake` / `weekly_brake` / null), `template_stops` (stopy šablony za seanci, jen nenulové). Knihovna posílá všechny tickery watchlistu + aktivní symbol. |
| `GET /daily-setups` | Blok „Denní setupy“ (#2057, ADR-0064 bod 1; `daily_setup_routes.py`): záznam denního setupu „Slabý závěr“ pro ES a NQ, bez parametrů, jen čtení PG (`DailySetupRepository`; partice nečte, zápisový endpoint není). `recorded` = tabulky `daily_setup_*` existují (zakládá je engine se zapnutým `GEXLENS_DAILY_SETUPS_ENABLED`); bez nich jsou řady prázdné a odpověď je 200. Nedostupná DB = 503. `measurement_start` = první den s rozhodnutím. `symbols[]`: `symbol`, `micro`, `point_usd` (MES 5 $, MNQ 2 $), `error` (null; text chyby, když záznam symbolu nejde vyhodnotit — řádek bez povinného pole, nekonečná hodnota, řada jiné varianty nebo verze definice: symbol pak má jen `status` a prázdné řady, druhý symbol se vrací dál a chyba je v logu API), `status` (`status`, `reason`, `detail`, `evaluated_to` = poslední vyhodnocená minuta, `updated_at`; null, dokud úloha o symbolu nic nezapsala), `closed_day` (poslední uzavřený den), `days` (délka denní řady od `measurement_start`), výhrady k datům `incomplete_days` (bar s příznakem: `day`, `minutes`, `excluded` = minuty vyřazené při ověření rollu) a `missing_days` (den bez baru), `rolls[]` (řádky `daily_setup_rolls`: kontrakty, `detected_at`, `boundary_ts`, `gap`, `excluded_minutes`, `verified_through`, `verified_at` — null = hranice a mezera jsou prozatímní, `halt_reason`), `series[]` a `trades[]`. **`series[]`** = řada varianta × verze definice (v1 vždy, i bez obchodu): `card` (`compute/daily_setups.card_metrics` nad `daily_values`: `trades` = uzavřené obchody, `unfilled` zvlášť, `win_rate`, `sum_r`, `mean_r`, `sum_usd`, `days`, `max_drawdown`, `worst_day`, `sharpe` s `error` a `t`), `open_trades`, `pending_signals`, `value_usd` (hodnota řady po posledním uzavřeném dni, otevřený obchod oceněný závěrem), `hold_usd` (měřítko držení 1 mikra, `hold_values`), `measured_sharpe` a `checkpoints[]` (`day`, `sessions`, `verdict`, `state` z `checkpoint_results`: `open` / `collapse` / `proven` / `rejected`; null = bod ještě nenastal nebo řada má konečný verdikt z dřívějšího bodu; stav je výpočet z denní řady a jako verdikt platí, až má každá výhrada k datům zapsanou příčinu — definice v1, Meze verdiktu). **`trades[]`** = řádky signálů od nejnovějšího: uložená pole (`signal_day`, `decided_at`, `ibs`, `atr`, `stop`, `status` `pending` / `open` / `closed` / `unfilled`, `entry_ts`, `entry`, `cost`, `exit_ts`, `exit`, `reason`, `rolls[]`) a k uzavřenému obchodu `usd` a `r` (`trade_usd`, `trade_r`; za 1 mikro po nákladech). U neprovedeného signálu je `entry_ts` vstupní minuta a `entry` její open (jen u důvodu `stop`), ne vstup. Ceny jsou upravené o mezery rollů, jak je drží záznam (skutečná cena = upravená + součet mezer k danému času). `provisional: true` = náhled neuzavřeného dne z `daily_setup_state.preview`: nahrazuje řádek téhož signálu, do uzavření dne se může změnit a do karty nevstupuje (karta je jen z uzavřených dnů). Čtení stavu, barů, obchodů, kontextů positioningu a přepnutí nejsou jeden snímek: uzavře-li úloha den mezi nimi, může odpověď nést stav o den napřed proti řádkům a další požadavek to srovná. **`rules[]`** (#2127) = karty tří pravidel v2 v pořadí `v2_gamma`, `v2_put_wall`, `v2_max_pain` (vždy, i bez obchodu): `variant`, `definition`, `card` (tytéž `daily_values` a `card_metrics` jako u v1, jen nad obchody v1, u jejichž signálu podmínka pravidla platila; bez `unfilled`), `open_trades` (otevřené obchody, které pravidlo vzalo), `value_usd` (hodnota řady pravidla po posledním uzavřeném dni; ve dnech mimo jeho obchody se nemění), `hold_usd` (stejné měřítko držení jako u v1) a `comparison` se skupinami `holds` (vzalo), `fails` (vynechalo) a `no_data` (bez dat), každá `trades`, `sum_r`, `mean_r` uzavřených obchodů v1 se stavem podmínky u signálu; počty tří skupin dávají `series[].card.trades` řady v1. Pravidla nemají `checkpoints` ani `measured_sharpe` (karta je popis bez verdiktu). **`trades[].positioning`** = kontext positioningu signálu ze sloupce `daily_setup_trades.positioning`, u obchodu i u neprovedeného signálu a u náhledu ze záznamu téhož signálu: `close` (závěr dne signálu ve skutečné ceně kontraktu, ne v upravené) a `rules[]` v témže pořadí s `variant`, `definition`, `state` (`holds` / `fails` / `no_data`), `reason` (kód důvodu jen u `no_data`, kap. 5), `values` (přečtené hodnoty: `flip` a `total_gex`, `put_wall`, `max_pain`; null, když se žádný řádek nepřečetl), `row_ts` (štítek přečteného řádku) a `read_at` (čas přečtení archivu OI). Vadný kontext (chybí pravidlo, jiná verze definice, nekonečná hodnota) je `error` symbolu. Součty jsou výjimka z pravidla „API nepočítá“ (ADR-0064 bod 1) a do `GET /setups/summary` nevstupují; součty pravidel v2 nevstupují ani do řady v1. Testy `api/tests/test_daily_setups_api.py`. |
| — risk parametry (#1185) | Součást téže verze parametrů: `account_equity_usd` (50000), `risk_pct` (1), `risk_max_pct` (2), `fee_per_contract_usd` (4,48 — ES a NQ za kontrakt a obchod, reálně bez ×10, IBKR 2 × 2,24 $; do #1402 10 = „1 $ na mikro × 10“), `fee_per_micro_contract_usd` (1,22 — MES a MNQ, 2 × 0,61 $; od v6 i náklad brány; oba poplatky ≥ 0, ADR-0038 a ADR-0030 dodatky 2026-10-30), `daily_brake_r` (3), `weekly_brake_r` (6), `max_template_stops_per_day` (2), `template_gate_enabled` (true; od #1323 bez zaškrtávátka v UI, jen nouzově přes API), `template_gate_min_samples` (30), `template_gate_days` (60), stádia buněk (#1323) `shadow_cells` ([]), `trial_cells` ({buňka: {started_at, budget_setups, budget_r, mechanics_version}}) a výchozí rozpočet zkoušky `trial_budget_setups` (10), `trial_budget_r` (3). Engine u každého setupu zapíše do `context`: `risk_rules_version`, `contracts`, `risk_budget_usd`, `max_loss_usd`, `fee_usd` (kontrakty × poplatek instrumentu setupu), `affordable`, `tradeable`, `trade_block` (`stop_over_budget` / `stop_over_cap` / `daily_brake` / `weekly_brake` / `template_stops` / `gate`), `template_gate` (+ `_n`, `_lb`), `realized_day_r`, `realized_week_r`. Brzdy čtou uzavřené setupy napříč symboly (`tradeable` = true). `_load_realized` čte širší okno (týden, nebo okno brány ≈ 84 dní) a `brake_state` si z něj vymezí den (`session_bounds`, do otevření Globexu 17:00 CT) i týden (od `week_start` = neděle 17:00 CT, #1322). `realized_since` vynechá setupy mimo statistiky (`counts_in_stats`: vznik po settle vlastní expirace #1324, značka `context.excluded` #1346) — do brzd, `n` brány ani čerpání zkoušky nevstupují. Brána šablon má klíč šablona × symbol (#1325, ADR-0038 dodatek): `affordable_results` bere jen setupy vlastního symbolu (ticker instance, ADR-0041 bod 3: pinovaný `ESZ6` má vlastní buňku a začíná na n = 0) se stopem v rozpočtu za `template_gate_days` seancí; starší řádky bez kontextu dopočítá z entry/stop a hodnoty bodu vlastního symbolu (`runtime.multiplier`). `risk_rules_version` 2 = brána per šablona × symbol, 1 = do #1325 (brána míchala řádky obou symbolů); 4 = mechanika v6 (#1402, `NET_R_GATE`): `template_gate` (+ `_lb`), `template_gate_n_needed` a `template_gate_avg_net_r` nad čistým R po nákladech mikra (poplatek mikra z parametrů + skluz 1 tick na stranu, vstup `setup_library.gate_results`), do v5 brána nad hrubým R. Alert `risk_brake` (přepínač Telegramu „Brzda ztráty"), setup alert nese `tradeable` — stín do pushe nejde. UI: Settings → Risk management (POST téže cesty). **Stádia (#1323, `risk_rules_version` 3):** pořadí bloků sizing → brzdy → `user` (buňka ve Stínu) → `gate`; aktivní Zkouška přebije jen verdikt `block` / `insufficient` (`gate_overridden` = true), sizing ani brzdy ne. Čerpání `risk.trial_usage` (setupy buňky s `gate_overridden` od `started_at`: uzavřené z `realized_since`, otevřené z paměti instance — po restartu z kontextu), vyčerpaná zkouška = Auto bez zápisu; selže-li čtení výsledků, zkouška bránu nepřebije. `_load_realized` čte i od začátků zkoušek tickeru. Kontext navíc: `user_stage`, `gate_overridden`, `template_gate_avg_r`, `template_gate_avg_net_r`, `template_gate_n_needed`, u buňky se zkouškou `trial_started_at`, `trial_budget_setups`, `trial_budget_r`, `trial_setups`, `trial_sum_r`; `trade_block` může být `user`. Alert `setup_stage` / `trial_spent` (přepínač „Konec zkoušky setupu", skupina Setupy a burza) jen na přechodu do vyčerpání — jednou na zkoušku i po restartu; payload `symbol`, `template`, `message`, `trial_*`, `ts`. Setup alert `created` nese `template`, `user_stage`, `gate_overridden`, `trial_*` a text má šablonu jako `T7 trend_continuation`, stádium (AUTO / STÍN / ZKOUŠKA k/N) a řádek `Důkaz: ØR … (čistě …) · n a/b · brána …` — při dolní mezi ≤ 0 nebo bez ní (vždy u přebité brány) začíná `edge neprokázán:`; od `risk_rules_version` 4 (#1402, mechanika v6) nese brána `(LB čistě …)`, protože dolní mez je nad čistým R, ne vedle hrubého ØR. Zkouška platí od `started_at` a jen na mechanice, na které začala (`TrialCell.in_force`): `gate_overridden` ⇒ `created_ts` ≥ `started_at`, takže každý přebitý setup se do čerpání započte. UI: Setupy → Knihovna (zvonek `setup_stage` prokliká tamtéž). |
| `GET /gammacliff/{symbol}` | Dnešní odpad gammy + historie útesů (#576) |
| `GET /briefing/verdicts?symbol&days`, `GET /briefing/verdicts/stats?symbol&days` | Verdikt dne (#1090, #1091, ADR-0035 §3). Zapisuje **jen engine** (kap. 5 „Verdikty dne", #1595); `POST /briefing/verdicts` je odstraněn → **405** (starý bundle v otevřené kartě ho spolkne). GET vrací `{"verdicts": [...]}` — řádky posledních `days` dní (výchozí 30) včetně výsledku `outcome_*` (engine po settle + 15 min); Briefing z nich bere řádek seance `session_date` aktivního symbolu při každé obnově (à 60 s); `/stats` (výchozí 120 dní) hit-rate per verdikt a per složka hlasování, Wilsonova dolní mez, brána n ≥ 30 — **jen aktuální verze pravidel** (`rules_version` v odpovědi, `VERDICT_RULES_VERSION`: 3 do bumpu v6, pak 4; verze se nesčítají, ADR-0057 bod 8) a **jen řádky s `updated_at` před US openem své seance** (#1588). Řádky zapsané po openu před #1585 (id 1, 2, 4, 7, 11; 9. 9.–2. 10. 2026) zůstávají v DB i ve výpisu, do statistiky nejdou. |
| `GET /option-plans?limit`, `GET /option-plans/{id}` | **Plán opce QQQ ke scénáři dne** (ADR-0062, #1743), jen čtení tabulky `option_plans` (kap. 6), plán zakládá engine. Seznam: nejnovější podle seance a `id`, `limit` 1–500 (výchozí 50). Řádek nese sloupce `id`, `scenario_id`, `day`, `created_at`, `rules_version`, `status`, `verdict`, `evaluated_at`, `result`, `has_image` (`image_path` není NULL), `live_alerts` (odeslané přechody živého stavu `[{event, ts, sent_at, final}]` v pořadí zápisu, prázdný seznam = žádný; F3b #1757, F4d #1841) a `effective` = platný plán řádku (ADR-0062 K4 bod 10, `option_plans_store.effective_plan`): `slot` (`9:15`, nebo `9:31` u plánu sestaveného v 9:31), `levels_nq`, `main` (null = bez opce), `shadows`, `prices` (ceny z 9:31 u plánu z 9:15, jinak null), `reasons` (mezery z 9:15) a `repricing_reasons` (mezery z 9:31, null = přecenění ještě neproběhlo). Detail navíc nese celý uložený JSON `plan` (9:15 i `repricing`, pokrytí snímků); neexistující id = 404. Parametr `symbol` není, plán je jen pro QQQ (Rozhodnuto 12. 11. v #1738: tvar B, `symbol` A) |
| `GET /option-plans/stats` | **Track record plánu opce QQQ** (F3 #1748, ADR-0062 bod 7), tenký obal `OptionPlansRepository.stats` podle vzoru `/scenarios/stats`: jen `rules_version` aktuálních pravidel, plány od `since` (`TRACK_RECORD_SINCE`; null = track record nezačal), `outside` = vyhodnocené plány mimo něj. `main`, `shadows.entry_b` a `shadows.wick_test` zvlášť (K10 B): `plans` (posouzené plány: `spuštěno` a `bez vstupu`), `preliminary` (`plans` < 30), `by_status` (všechny stavy) (`spuštěno`, `bez vstupu`, `bez opce`, `mezera`) a `variants.hlavní` / `variants.záložní` s `trades` (projde P3), `rejected_p3` (hypotetický výsledek) a `no_quote`. Skupina nese `n`, `preliminary`, `outcomes` (`SL`, `TP1`, `TP2`, `TP1→vstup`, `TP1→exit`, `exit`, `cíl 1 za vstupem`), `pnl_tp1` a `pnl_hold` (`n`, `sum_usd`, `mean_usd`, `wins`; $ na kontrakt) a `by_budget` (`v rozpočtu`, `nad rozpočtem`, `nenastaven`, Rozhodnuto 16. 11.) |
| `GET /option-plans/{id}/image` | **PNG plánu opce QQQ** (F4b #1744, ADR-0062 K1 A, kap. 5 „Plán opce QQQ ze scénáře dne“): snímek stavu plánu (9:15, přecenění 9:31, vyhodnocení). Při prvním dotazu ke stavu ho API nakreslí v podprocesu z uložených hodnot plánu a barů QQQ (~2 s) a uloží do `data/scenarios/QQQ/{den}/`, další dotazy čtou soubor. `image/png`; neexistující plán 404; selhání kreslení 500 s důvodem v `detail` (časový limit, stderr podprocesu), prázdný obrázek nikdy |
| `GET /coach/summary?symbol&days` | Shrnutí kouče (`compute/coach_summary.py`): `lines` (4–6 vět z weekly + hours + setups) a `watch` (max 4 body pro Briefing). |
| `GET /coach/setups?days&symbol`, `GET /coach/hours?days&symbol` | Kouč v2 (#1201, `compute/coach_setups.py`): setupy aktuální mechaniky za N dní (`closed_between`) → příznaky (`counter_regime`, `outside_band`, `unaffordable`, `low_rr`, `timeout`, `bad_window`), profil denní doby (hodiny Europe/Prague + segmenty seance z ET hranic), doporučení avoid/focus (n ≥ 30, Wilson LB); `/coach/hours` totéž zvlášť pro obchody deníku a setupy. Setupy nově nesou v kontextu `session_segment` a `hour_local`. |
| `GET /coach/review?date&symbol`, `GET /coach/weekly?date&symbol` | Kouč v1 (#933, `compute/coach.py`): obchody deníku typu `obchod` (ruční i paper) s příznaky (`no_stop`, `after_brake`, `revenge`, `big_loss`, `no_setup`, `low_rr`, `early_exit` — z barů po výstupu, `overtrading`), cenou v R, skóre disciplíny, shrnutím; týdenní report po–pá s cenou příznaků, rozpadem po hodinách UTC a 1–3 pravidly. Čte `journal_between` + `bars_session`; nic nezapisuje. |
| `GET /paper/account`, `GET /paper/orders?symbol&status&limit`, `POST /paper/orders`, `DELETE /paper/orders/{id}`, `POST /paper/kill`, `POST /paper/resume`, `POST /paper/events`, `GET /paper/events` | Paper účet (#1187, ADR-0040). `POST /paper/orders` `{symbol, side, qty, order_type market/limit/stop, entry_price (u market referenční cena), stop_price, target_price?, setup_key?, setup_id?, note?, context?}` → 201 `working`; **409** `{block, reason, max_contracts?}` při `kill_switch`, `position_exists` (jedna pozice/order na symbol), `daily_brake`/`weekly_brake` (z realizovaných paper obchodů, prahy z parametrů setupů) a `stop_over_budget`/`stop_over_cap` (equity × risk_pct, strop risk_max_pct); 422 u neplatných úrovní / neznámého symbolu (hodnoty bodu v `compute.paper.POINT_VALUES`). `PATCH /paper/orders/{id}` `{stop_price?, target_price?, clear_target?}` posune úrovně (validace, rozpočet → 409) a zapíše `paper_order_changes` (kouč: `stop_widened_points` v kontextu deníku). `DELETE` nastaví `close_requested` — engine zruší čekající / zavře pozici na open dalšího baru. `POST /paper/kill` zastaví účet a zavře vše; `POST /paper/resume` odblokuje. Alerty `kind=paper` (placed/filled/closed/cancelled/kill; přepínač Telegramu „Paper účet"), WS `paper.{symbol}`. |
| `GET /calendar/expiry?date=` | Kalendář expirací (#1189): fáze kvartálního týdne (`normal`/`roll`/`opex_week`/`expiry_day`/`post_opex`), `quarterly_expiry`, `roll_date`, `soq_ts` (9:30 ET), `vix_expiry`, značky do grafu (`markers`: roll, quarterly_expiry, monthly_opex, vix_expiry). Čistá kalendářní matematika bez DB. Engine posílá alert `expiry_calendar` (roll date 9:30 ET, pondělí OPEX týdne 8:00 ET, 5 min po SOQ; přepínač Telegramu „Kalendář expirací"). Standardní kvartální třída propadá v SOQ (`compute.settle.expiry_settle_ts`); týdenní série nového kontraktu na kvartální datum (EW3/QN3) až v 16:00 ET (#1366). |
| `GET /fa/alpha` | Kalibrovaná α FA odhadu per symbol (#232): `{"min_days": 5, "alphas": [{symbol, alpha, days, source, updated_at}]}`. `source` = zdroj kalibrace (`midpoint` = α z netu; `volume` = ρ z objemu seance pod v6, ADR-0061; stav před #1460 bez zdroje = `midpoint`, ADR-0057 bod 8), `min_days` = `FA_MIN_DAYS` — pod tisky (v6, `/status.cumdelta_source` = `aggressor`) jede FA až od tolika dnů kalibrace zdroje `volume` (#1588; texty ρ v UI #1666). |
| `GET /gexplane/{...}` | Dyn Charm/Vanna plochy (#204) |
| `GET /sentiment/*?symbol=` | Sentiment per symbol (ADR-0026): index/daily/state/waves |
| `GET /stats/releases/hypotheses` | Předem registrované hypotézy o reakci na releasy (#1296, ADR-0044): `registered_at`, `criteria` (kontrolní body, hranice) a `hypotheses[]` {`id`, `label`, `rule`, `in_preview` testing/verified/never, `symbols{ES,NQ}` {`historical` {hits, n}, `hits`, `n`, `wilson_lb`, `wilson_ub`, `status`, `decided_at_n`, `next_checkpoint`, `outcomes[]`, `computed_at`}}. Jen čte `release_hypotheses` a registr v kódu; bez řádku = `testing` s n = 0 (čerstvá DB není chyba). Čte ho Stats → Releasy |
| `GET /instruments`, `GET /instruments/{sym}/expiries` | Dostupné symboly/expirace (ze storage); expirace nesou `detail` (trading classes) a `multiplier` opčního kontraktu (#1400): futures z `ticker.FUTURES_MULTIPLIERS` (ES 50, NQ 20, …), akcie/ETF/index 100, neznámý futures kořen `null`. Jediný zdroj hodnot pro prémie v $ ve frontendu i pro `paper.POINT_VALUES` |
| `GET /instruments/{sym}/days` | Uložené dny s expirací per den (Daily pohled) |
| `GET /profile/{sym}/aggregate?date` | Σ profil: OI/volume sečtené přes všechny expirace dne per strike (registrováno PŘED /profile/{sym}/{expiry}) |
| `GET /snapshots/{sym}/{expiry}?date&mode&scale&norm&from&to&raw` | Heatmap matice jako **Arrow IPC stream**; `raw=true` = surová partice |
| `GET /levels/{sym}/{expiry}?date` | Časová řada flip/walls/centroid |
| `GET /profile/{sym}/{expiry}?date&ts&variant&oi_weight&spot` | Strike profil k okamžiku; s `from`/`to` místo `ts` (#483) okenní profil: objem okna per kontrakt = Σ přírůstků proti průběžnému maximu přes (from, to] (`window_volumes`, #1631, vzorec `volume_increments`), ne rozdíl dvou snímků — NULL ani chybějící řádek v `from` nejsou báze 0, kontrakt bez měření do `from` první hodnotou jen založí stav; `from` před prvním snapshotem = od začátku seance (celý kumulativ do `to`). **Hranice v minutě bez měřeného objemu** (rozhodnutí B 27. 10., `measured_bounds`): báze se posune na první měřenou minutu okna, konec na poslední měřenou; `from_ts`/`to_ts` v odpovědi vrací měřenou část, `volume_measured: false` = okno bez měřeného objemu (objem 0 není klid). Klient počítá totéž z 1m matic (`rangeselect.windowVolumes`) a chip okna posun přizná. |
| `GET /flow/{sym}?date` | CumΔ + OptVol + Vol řady (OptVol = přírůstky proti průběžnému maximu kontraktu, `volume_increments`, #1602); s `from`/`to` (#483) i okenní souhrn `window`. Minuta bez tisků (`cum_delta` NULL, ADR-0057 bod 3) dá v okně (from, to] `window.cum_delta: null` — rozdíl přes mezeru je neúplný; hranice okna v mezeře bere poslední měřenou úroveň (#1588). `window.opt_vol` nepočítá catch-up minuty (#518, ADR-0024, #1631), shodně s panelem Opt Vol, a s hranicí v mezeře objemu sčítá jen měřenou část (`opt_vol_from_ts`/`opt_vol_to_ts`, rozhodnutí B 27. 10.). Pravidlo panelu pro minutu po mezeře v objemu kontraktu ani pro časovou díru `/flow` zatím nezná (nález #1785). |
| `GET /replay/{sym}/{expiry}/{date}` | Kompletní denní balík (levels/flow/bars JSON + snapshoty base64 Arrow + `oi_prev` pro ΔOI vs. včera) |
| `GET /replay/{sym}/{expiry}/{date}?resolution=daily` | Daily pohled (#1206): snapshoty jen poslední minuty, řady zredukované na poslední stav a pole `daily` (denní OptVol / Δ Flow / Evo OI / CumΔ + OHLC, stejné vzorce jako UI kromě minuty po mezeře v objemu, viz níž) — stovky kB místo 20–40 MB. `daily.cum_delta` = poslední **měřená** úroveň seance (`null`, když seance nic neměřila), `daily.cum_delta_gap_minutes` = počet minut bez tisků (NULL, ADR-0057 bod 3; pod v5 0), `daily.futures_cvd` = tok CVD podkladu za seanci (součet `futures_cvd_delta` = úroveň z konce obchodování; restart enginu uprostřed seance ani v pauze ho neposune, `null` = den bez CVD; balík v3, #1633) — dřív NULL na konci seance shodil balík na HTTP 500 uložené v cache až do restartu (#1588). **OptVol / Δ Flow** (`daily_totals`, #1602) = přírůstky denního kumulativního volume proti **průběžnému maximu** kontraktu v seanci (`volume_increments`): IBKR kumulativ kmitá (862 ↔ 863) i propadá (pauza Globexu, výjimečně přes noc) a přírůstek proti poslední hodnotě započítal návrat znovu; NULL (tasty fallback) ani chybějící strike nejsou 0 a první výskyt kontraktu jen založí stav. Počítá se při čtení ze snímků, takže oprava platí i zpětně (ES 15. 10. Opt Vol C+P 501 501 → 349 944, 7. 10. 1 623 419 → 305 961). Catch-up minuta (#518), minuta po mezeře v objemu (strike bez objemu v předchozí minutě osy: NULL z tasty fallbacku, díra ve sběru; rozhodnutí B 21. 10., #1632) i minuty po časové díře do první změny objemu strike (minuta se snímkem, které nepředchází snímek minuty − 1, kromě catch-up; #1774, A+) se do Daily počítají (objem výpadku), minutový panel (`ensureDerived`) je kreslí jako 0 a přírůstek jen posune maximum; minuta, ve které objem nenese žádný strike strany, je v panelu mezera (`null`, „—“, #1635) a koš TF s ní taky — Daily tak za den s mezerou nese víc než součet panelu. Engine počítá totéž pravidlo pod mechanikou v6 (`CumDeltaTracker.add_volume`, `setups._flows`, `tendency._flows`, replay; kap. 5 krok 4, ADR-0057 doplněk 22. 10.), minutu po mezeře tam jako 0. **Verze v URL:** frontend volá `?resolution=daily&v=N` (`DAILY_BUNDLE_VERSION` v `frontend/src/replay/loader.ts` a v `api/src/gexlens_api/main.py`, shodu hlídá pytest) — uzavřený den jde s `Cache-Control: immutable` na rok a prohlížeč ho drží podle URL, takže **každá změna obsahu Daily balíku** (součty, `cum_delta`, řady) **verzi zvedá**. API odpoví `immutable` a uloží do `_DAILY_BUNDLE_CACHE` jen dotaz se svou verzí; jiná nebo chybějící verze (otevřený starý frontend, návrat jen jedné služby) dostane `no-cache`. API bez této stráže (před #1602) ji neumí: při nasazení jde **API před frontendem** (pořadí deploy skriptu i `depends_on`) a návrat API pod #1602 jen spolu s frontendem, jinak si prohlížeč staré součty uloží pod novou URL na rok |
| CRUD `/watchlist`, `/alerts`, `/annotations?symbol&date`, `/settings` | PostgreSQL persistence; nastavení stroje (`ibkr_host`, `ibkr_port`, `ibkr_client_id`, `ibkr_on_server`, `peer_url`) jde do `data/local/instance_settings.json` (#1848, kap. 5 Role stroje); `GET /settings` je ukazuje ze souboru, při jeho chybě nese `machine_error` |
| `GET /instance` | Stav stroje (#1848, kap. 5 Role stroje), bez tokenu: `role`, `epoch`, `changed_at`, `role_file` (false = bez `instance.json`, výchozí aktivní), `versions` {`engine`, `api`, `news-engine`, `frontend`, `ops`: {`build_sha`, `started_at`} nebo `null` = služba revizi nehlásí}, `engine` a `last_written_minute` (ze statusu enginu), `peer_url`, `ibkr_on_server` (přepínač ze souboru stroje, bez klíče `true`, `null` = soubor nejde přečíst; #2027), `gateway_state`, `idle` (beze změny ze souborů služeb hostitele), `last_request` (nejnovější požadavek) a `errors` (soubor → text chyby; ostatní pole platí dál) |
| `PUT /instance/role` `{"role": "active"\|"viewer", "peer_epoch"?: int}` | Za tokenem: změna role; aktivace = epocha max(vlastní, `peer_epoch`) + 1, deaktivace epochu nemění, táž role `changed: false` |
| `POST /instance/requests` `{"kind": "update_pc"\|"ibkr_login"\|"sync_snapshot"}`, `PUT /instance/requests/{kind}` `{id, state, detail?}` | Za tokenem: požadavek z UI pro úlohu hostitele do `data/local/requests/` (201; čekající požadavek téhož druhu vrátí 200 beze změny). `sync_snapshot` v roli prohlížení 409 „snímek pro synchronizaci dělá jen aktivní stroj“ a nic nezapíše; otevřený `sync_snapshot` opakovaný POST přepíše týmž obsahem, aby ho služba snímku vzala znovu (F19b #2067, kap. 14). Úloha hostitele zapíše průběh `running` a výsledek `done`/`failed` (404 cizí `id`, 409 uzavřený požadavek); `sync_snapshot` má v `detail` stavu `done` id snímku |
| `POST /internal/status`, `POST /internal/publish` | **Ingest z enginu** — vyžaduje hlavičku `X-GEXLens-Token` (#542). Od #949 tu API vyhodnocuje **provozní alerty** `AlertEngine.observe_connection` / `observe_disk` (výpadek spojení s IBKR, obsazení disku přes limit) — ze **snímku** statusu, ne z těla requestu (engine posílá jen změněné klíče); obě hlášky jsou hranové. Výpadek spojení se při zavřeném trhu podle rozvrhu CME nehlásí a hrana se nenatahuje — trvá-li i po otevření, ohlásí ho první status po otevření (#1307, kap. 5). Stejně při vypnutém přepínači „IBKR na serveru“ (`ibkr_on_server: false` ve snímku, #1977): Gateway stojí záměrně; po zapnutí se výpadek ohlásí, dokud se Gateway nepřihlásí. Nečitelný soubor stroje (`null`) výpadek neskrývá. Změnu přepínače hlídač i stavová lišta převezmou s dalším stavem z enginu (do minuty, `PUT /settings` stav nepublikuje). Hlídač enginu `_watch_connection_stall` („IBKR nedostupné už X min“) přepínač zatím nečte (#2052). Do té doby byl `AlertEngine` mrtvý kód; pravidla `price_cross` / `cum_delta_jump` / `dominant_strike_change` odstraněna jako překonaná (`LevelProximityWatcher`), `POST /alerts` je přestává přijímat, CRUD `/alerts` zůstává |
| `PUT /settings/{key}` | Zápis nastavení + `pg_notify` na kanál watchlistu (#992) — engine se probudí do sekund. Jen klíče z `WRITABLE_SETTINGS`, jinak 422. Validace podle klíče: přepínače Telegramu bool, seznamy zdrojů zpráv seznam řetězců, parametry účtu plánu QQQ kladné číslo nebo `null` (kap. 4, #1743). **Nastavení stroje** (#1848) jde do `data/local/instance_settings.json`, ne do PG: `ibkr_host` neprázdný text, `ibkr_port` celé číslo 1–65535, `ibkr_client_id` 0–999, `ibkr_on_server` bool, `peer_url` `http(s)://…`; `null` klíč odebere, neplatná hodnota 422 a soubor beze změny (kap. 5 Role stroje) |
| `GET /backup/postgres` | Stream `pg_dump -Fc` — vyžaduje `X-GEXLens-Token` (#542) |
| `GET /backup/full` | Úplná záloha jedním balíčkem jako tar s přesným `Content-Length` (#1799, kap. 6 a 14): celá PG, `data/` bez `ticks/`, `logs/`, `local/`, `backup/tmp/`, `*.tmp`, konfigurace bez tajemství, manifest, `RESTORE.md`. Vyžaduje `X-GEXLens-Token`, nebo `?ticket=` z lístku níže; 409 při běžící záloze |
| `POST /backup/full/ticket` | Jednorázový lístek pro `GET /backup/full?ticket=…` (#1801): `{ticket, filename}`, platí 5 min a jednou, jen s `X-GEXLens-Token`; neplatný, použitý nebo prošlý lístek = 401 |
| `GET /backup/status` | Stav noční zálohy restic tohoto stroje (#1804, kap. 14 „Noční záloha restic“), bez tokenu: `machine`, `result` (`ok` / `skipped` / `error`, `null` = zatím žádný běh), `reason`, `last_run`, `duration_s`, `since`, `last_success`, `snapshot_id`, `added_bytes`, `total_bytes`, `warning`, `stale` (víc než 72 h bez snapshotu); 503 = poškozený `data/local/backup_status.json` |

### WebSocket `/ws/live`

Protokol: klient pošle `{"action":"subscribe","channels":["status","price.ES","levels.*"]}` (podpora trailing wildcard), server vrací ack a pushuje `{"channel":..., "data":...}`. Backpressure: fronta 100 zpráv per klient, při zaplnění se zahazují nejstarší framy. Kanály: `status`, `price.{sym}`, `snapshot.{sym}.{expiry}`, `levels.*`, `flow.*`, `alerts`, `news`. Upozornění na zprávy (`news_anomaly`, `news_preopen`, #1291; `release_preview`, #1296) nesou navíc `ts_event` (začátek shluku, otevření Globexu, resp. čas releasu) a `event_ids`; zvoneček z nich dělá proklik do grafu přes `GET /news/markers?ids=` (#1290). Fronta 100 framů může při dávce klasifikace zprávy zahodit — graf to dohání minutovým dotažením od posledního úspěšného dotažení − 30 min.

Handshake kontroluje hlavičku `Origin` (#542): CORS se na WebSocket nevztahuje, takže bez téhle kontroly by živý positioning četla libovolná stránka otevřená v prohlížeči. Povolen je same-origin (Host stránky za nginx), localhost v libovolném portu a cokoli v `GEXLENS_ALLOWED_ORIGINS`. Klienti bez hlavičky `Origin` (engine, curl) projdou. Stropy: 64 souběžných spojení, 256 kanálů na spojení.

## 8. Frontend

- **Heatmapa**: data → offscreen bitmapa (překreslení jen při změně dat/módu), pan/zoom = GPU `drawImage`; výkonové cíle a jejich měření měřičem #1409 jsou v ADR-0047 bod 6 (baseline `docs/research/1381-vykon-baseline.md`); overlay canvas kreslí vektory (cena/svíčky, levels, walls, sessions, crosshair, anotace). Měřená vrstva a Dyn podklad mají každá vlastní rastr, přepočítá se jen ta, které se změnily vstupy: Mode s podkladem přepočítá jen měřenou (#1420). Kontury počítá web worker, hladiny i flip jednou úlohou nad sdíleným blurem; úloha odchází před kresbou overlay, overlay se kreslí hned s daty a po doručení kontur jednou znovu (#1420).
- **Replay**: `/replay` se stáhne jednou, `apache-arrow` dekóduje snapshoty, celý den se předpočítá v paměti (vč. profilu per minuta) — přetáčení je čisté krájení typed arrays. Timestampy se normalizují (`canonicalTs` — Arrow epoch vs. JSON ISO).
- **Stav**: React kontexty `AppState` (status z WS + REST initial fetch, view, téma, alerty) a `Crosshair` (sdílený všemi panely).
- **Režim prohlížení v UI** (#1853, ADR-0063 bod 2): roli bere klient ze `/status` a WS `status` (`AppState` ji předá modulu `state/role.ts`), `peer_url` z `GET /instance` jen pro banner; čas v banneru je nejstarší z `last_written_minute` po symbolech, aby nenadsadil zaostávající symbol. Každý zápis do API jde přes obal `api/write.ts` `apiWrite`: odpověď 409 s `role: viewer` z middlewaru (#1848) přepne klienta hned do prohlížení a vyhodí `ViewerWriteError` s hláškou „Tento stroj jen prohlíží — zapisuj na aktivním stroji“ místo chyby HTTP; jiná 409 jde volajícímu beze změny. Další stav z API (do minuty) roli zase určí ze souboru stroje. Zápisové prvky berou `disabled` a tooltip z hooku `useCanWrite()`, celé skupiny obaluje `WriteGuard` (`fieldset` s `display: contents`). Neznámá role (API před #1848, nečitelný soubor) zápis nevypíná. Ad-hoc pohled (`POST /adhoc`) ani snímek automatického scénáře (`PUT /scenarios/{id}/image`) se v prohlížení nežádá; graf nedostane handlery kreslení, gumy a přesunu anotací a Ctrl+Z nic nedělá. Klienti, kteří chybu nevracejí (deník, PlayBook), berou text z `writeFailureText`: po odmítnutí už platí role prohlížení. Test `api/write.test.ts` drží seznam souborů se zápisem: nový zápis mimo `apiWrite` nebo mimo seznam ho shodí. Připomínku novějších dat přidá F20 #1852.
- **Settings → IBKR na serveru** (#2027, kap. 14 Služba Gateway): `components/IbkrServerSettings.tsx`, sekce jen při `gateway_state` ≠ `null` v `GET /instance` (server). Klient `/instance` je jediný (`api/instance.ts` `fetchInstance`, banner bere z něj `peer_url`). Stav se čte při otevření Settings (do první odpovědi opakovaně po 5 s) a na stroji s Gatewayí každých 5 s, dokud jsou otevřené (Rozhodnuto 18. 12. v #1094: 1 A; služba Gateway píše soubor na hostiteli a API se o změně nedozví). Přepínač je `PUT /settings/ibkr_on_server` s potvrzením, přihlášení `POST /instance/requests` `{"kind": "ibkr_login"}` s tokenem z `api/apiToken.ts` přes `apiWrite`; API obojí pouští i v prohlížení, proto sekce neleží ve `WriteGuard` (ve `write.test.ts` „bez strážce“). Tlačítko Přihlásit jde jen při `login`, `awaiting_login`, `unresponsive` a `error` (2 A) a bez otevřeného požadavku `ibkr_login` (API by vrátilo týž otevřený požadavek, nové kolo by nezačalo, kap. 14), jinak je vypnuté s důvodem v tooltipu; průběh ukazuje `last_request` druhu `ibkr_login`. Stavová lišta bere `ibkr_on_server` ze `/status`: `false` mimo prohlížení = `IBKR: vypnuto` bez portu.
- **Probuzení zařízení** (#1784): `LiveSocket` (`api/ws.ts`) hlídá každých 5 s nástěnné hodiny. Ve spánku časovače prohlížeče stojí, takže první tik po probuzení uvidí mezeru; nad 90 s (Chrome skrytému panelu pouští časovač až jednou za minutu) socket vymění za nový, protože starý může viset polootevřený. Po jeho otevření si konzumenti `onReconnect` dočtou data (balík dne, zprávy) a `AppState` znovu načte `/status`. Do dočtení balíku živého dne ukáže graf banner „Zařízení spalo — dočítám data, zatím zobrazen stav z HH:MM“ (`useDayData` `waking`). Uzavřenou seanci probuzení nezneplatní.
- **Setupy → Denní setupy** (#2113, #2127, ADR-0064 bod 1): `components/DailySetups.tsx`, klient, typy a texty `api/dailySetups.ts`, hook `hooks/useDailySetups.ts`; třetí hodnota `daily` podzáložky `SetupsTab` (`gexlens.setupsTab`). Čte jen `GET /daily-setups` (kap. 7) při otevření a pak každých 60 s (WS kanál denní setup nemá), ES i NQ naráz bez vazby na zobrazený symbol; nic nesčítá, čísla jsou ze serveru. `recorded: false` = věta „záznam na tomto stroji ještě není“, `symbols[].error` = chyba místo karty, `status` = stav s časem `evaluated_to` (kódy kap. 5; u `halted` / `roll` text říká, že se záznam sám nerozjede). Když obnova selže, drží poslední záznam a ukáže, že server neodpovídá. Pod kartou v1 jsou tři karty pravidel v2 z `rules[]` (#2127): dlaždice jako u v1 bez neprovedených signálů a Sharpe z měření, bez kontrolních bodů, a tabulka srovnání vzalo × vynechalo × bez dat. Knihovna má sloupec „Pravidla v2“ se stavem tří podmínek z `trades[].positioning`: stav, u „bez dat“ důvod slovy definice v2, přečtené hodnoty a čas řádku nebo přečtení archivu OI jsou text (na mobilu se tooltip neukáže), tooltip dává plný výpis odrážkami. Kód stavu, důvodu nebo pravidla, který UI nezná, ukáže doslova. Chybí-li v odpovědi `rules` nebo `positioning` (API starší než frontend), ukáže větu „Karty pravidel v2 server nedodal“ a u signálu „server stav podmínek nedodal“; s prvním výpočtem (#2060) se proto API a frontend nasazují z téže revize. Testy `components/dailySetups.test.tsx` nad syntetickou odpovědí; naživo se ověří s prvním výpočtem (#2060).
- **OI fallback**: při nulovém OI staví heatmapu z volume (engine mezitím posílá alert `oi_missing`).
- **Měřič výkonu grafu** (`frontend/src/perf/meter.ts`, #1409, E-2a.1a): ve výchozím stavu vypnutý a vypnutý nic nealokuje (neběží rAF ani `PerformanceObserver`; instrumentovaná místa jen větví, ~35 ns na operaci). Zapnutý sbírá délku snímku (fps, p50, p95), dlouhé úlohy ≥ 50 ms (počet a maximum za minutu), operace `drawStatic`, `drawDynamic`, `buildModeGrid`, `renderGrid`, flush minuty (`minuteFlush` = výběr minut v timeru, bez appendu), fáze dne (`dayFetch`, `dayDecode`, `dayBuild`), vlastní čas renderu komponent `renderApp`, `renderHeatmap`, `renderPanels`, `renderProfile` (hooky a memo výpočty těla komponenty bez potomků — rozpad renderu Reactu bez profiling buildu, #1419) a spany do vykreslení: `dayLoad` (fetch → mřížka dne), `symbolSwitch` (klik → mřížka nového symbolu se skutečnými daty; `useDayData.dataSymbol` musí sedět na symbol, první render po přepnutí nese ještě stará data), `modeScale` (přepnutí → rastr i hotové kontury nové mřížky), `minuteUpdate` (flush → mřížka s novou minutou, včetně appendu a sestavení dne) a `gestureFrame` (krok panu nebo zoomu → vykreslení obou vrstev overlay; gesto zapisuje pohled nejvýš jednou na snímek přes rAF a zoom X a pásmo Y persistuje jednou na konci gesta — puštění tlačítka, 200 ms klidu kolečka, #1419). fps se počítá z délek snímků; pauza rAF ve skryté záložce se do snímků nezapočítá. Drží kruhový buffer 30 s se záznamy s pohledem (symbol, timeframe, Mode). Počty od zapnutí jsou deterministické (výkonový rozpočet v CI, E-2a.13). UI nemá (overlay, Diagnostika ani „Seklo to“ nevznikají, vlastník 12. 10., #1411); ovládá se z konzole prohlížeče: `gexlensPerf.setPerfEnabled(true)`, po měření `copy(JSON.stringify(gexlensPerf.perfExport()))`, jen souhrn pro komentář na GitHubu `gexlensPerf.perfExport(undefined, { records: false })`. Export nese verzi buildu `build` = commit z CI image (build arg `VITE_BUILD_SHA`), lokální build `dev`. Režie zapnutého: ~0,3 µs na operaci a ~0,1 µs na snímek; export 30 s je ~17 ms.
- Wiki/manuál: statické HTML v `frontend/public/manual/` (generované z MD, viz níže) — servíruje ho vite dev i nginx.

## 9. Vývojové prostředí

Prerekvizity: [uv](https://docs.astral.sh/uv/) (stáhne Python 3.12 sám), Node.js ≥ 20, Docker (pro PG integrační test lokálně volitelně).

```powershell
uv sync --all-packages                      # Python workspace (engine + api)
uv run ruff check .; uv run ruff format .   # lint/format
uv run mypy engine/src engine/tests api/src api/tests
uv run pytest                               # PG integrační test se přeskočí bez GEXLENS_TEST_PG_DSN

cd frontend; npm ci; npm run lint; npm test; npm run build
```

Dev servery: `make run-api` (uvicorn :8000), `make run-frontend` (vite :5173), `make run-engine` (vyžaduje TWS). CORS povoluje i :5173.

Regenerace manuálů (MD → HTML pro in-app wiki → PDF): `powershell scripts/build-manual.ps1` (vyžaduje Edge; PDF vzniká headless tiskem).

Konvence: feature branch `feat/{issue}-slug` / `fix/...`, PR s `Closes #N`, merge po zeleném CI. Výpočty vždy s golden testy v `engine/tests/golden/` (ručně spočtené hodnoty, výpočet dokumentovaný v `description`).

### Oddělená prostředí DEV a PROD (#568)

Vedle produkčního stacku (`compose.yml`, :8080) existuje dev stack (`compose.dev.yml`, projekt `gexdev`, :8081) s vlastním PG volume (`gexdev_pgdata`) a vlastní kopií parquet dat (`data-dev/`). Cíl: vývoj se nikdy nedotkne produkčních dat, která nejdou znovu pořídit (věčný OI archiv, setupy, track record).

| Skript / ikona | Co dělá | Souběh s prod |
| --- | --- | --- |
| `scripts/start-prod.ps1` (ikona **GEXLens**) | produkce; shodí dev-live, pokud běží | — |
| `scripts/start-dev.ps1` (ikona **GEXLens DEV**) | dev bez enginu: PG + API + frontend nad kopií dat | **povolen** — market data účtu se nedotkne, prod dál sbírá |
| `scripts/start-dev.ps1 -Live` (ikona **GEXLens DEV+Engine**) | plný stack proti TWS | **zakázán** — skript nejdřív shodí produkci (jeden účet); po dobu běhu prod nesbírá |
| `scripts/start-dev.ps1 -LiveTasty` (`start-gexlens-dev-live-tasty.cmd`) | dev engine **jen s tastytrade** (#623): IBKR vypnuto, žádné výpočty ani zápisy — stream chainu do cache s minutovým heartbeatem v logu enginu | **povolen** — tasty snese souběžné streamy (ADR-0027), produkce nepřijde o minutu; news-engine se nestartuje (mluví s TWS) |
| `scripts/seed-dev.ps1` | obnoví dev PG z čerstvého dumpu běžící produkce PC (`backup-postgres.ps1` do dočasné složky, #1854) a hned zrcadlí `data/` → `data-dev/`. Partice jsou novější než PG o ověření dumpu (~1 min) a dobu kopie: první seed kopíruje celé `data/`, další jen změny. `-Backup <soubor>` obnoví zadaný dump | povolen, doporučeně mimo RTH: pg_dump a jeho ověření (~1 min) zatíží `gex-postgres-1`, dev postgres paměť VM Dockeru |

Pravidla:

- **Produkce pouští výhradně `main`.** `start-prod.ps1 -Build` odmítne stavět z jiné větve nebo ze špinavého stromu (`-Force` = vědomé obejití). Bez `-Build` se jen startují dřív postavené image. Dev pouští libovolnou rozpracovanou větev.
- **Image se staví v CI, ne doma (#1139, 13. 9. 2026):** po mergi do `main` workflow *Images* postaví `ghcr.io/kechicz/gex-python` (engine, api, news-engine) a `ghcr.io/kechicz/gex-frontend` (tagy `latest` + `sha-<7>`, label `org.opencontainers.image.revision`). Od #1798 pro **amd64 i arm64**: každý image × architektura se staví nativně na vlastním runneru (`ubuntu-latest`, `ubuntu-24.04-arm`, bez QEMU), před pushem projde smoke (importy nativních wheelů, zápis a čtení parquetu, `pg_dump` 16, `nginx -t`) a pushne se jen podle digestu; job `manifest` oba digesty spojí do jednoho indexu pod tagy a ověří, že má obě architektury. Selže-li jedna architektura image, nový tag toho image nevznikne (oba stroje tak běží na stejné revizi); `gex-python` a `gex-frontend` se tagují navzájem nezávisle jako dřív. `latest` vzniká jen z `main` — ruční spuštění z jiné větve (`gh workflow run images.yml --ref <větev>`, zkouška workflow) dostane jen `sha-<7>` své revize. Doma se image jen stahují (`docker compose pull`), lokální build zůstává nouzový (`deploy-engine-offhours.ps1 -Build`, `start-prod.ps1 -Build`). Balíčky jsou **veřejné** (repo je veřejné, veřejné balíčky jsou zdarma bez limitu; soukromé by narazily na 500 MB) — stažení nevyžaduje přihlášení. Jednorázově po prvním pushi: na stránce balíčku (GitHub → Packages → gex-python / gex-frontend → Package settings → Change visibility → Public). Do image jde jen to, co Dockerfile kopíruje; `.env*`, `data/`, `docs/` vylučuje `.dockerignore`.
- **Nasazení po mergi:** `git checkout main && git pull`, pak `.\scripts\deploy-engine-offhours.ps1` (stáhne image, počká na revizi HEAD, v okně restartuje engine, API, news-engine a frontend a ověří je z `docker inspect`, kap. 3); server z PC jedním příkazem `pwsh scripts/deploy-server.ps1` (kap. 14). Starší cesta `.\scripts\start-prod.ps1 -Build` staví lokálně. Před nasazením, které sahá na schéma DB, vždy `.\scripts\backup-postgres.ps1` — izolace dev to nenahrazuje, je to druhá vrstva. Výchozí cíl záloh je od #439 (26. 8.) `D:\Programy\GEX\zalohy-pg` (dumpy zabíraly 3,6 GB na systémovém C:), vlastní složka přes `-Target`. Každý dump skript ověří celým čtením `pg_restore --file=/dev/null` (~1 min CPU kontejneru); při selhání ho přejmenuje na `.invalid` (mimo rotaci) a skončí chybou. Denně ho pouští úloha GEXLens backup-postgres (kap. 13.6, #1566).
- Dev frontend nese v sidebaru oranžový badge **DEV** (build arg `VITE_GEXLENS_ENV`), ať se okna prohlížeče nespletou.
- Dev stack je jednorázový: rozbitý dev = `docker compose -f compose.dev.yml down -v`, smazat `data-dev/`, `seed-dev.ps1` znovu.
- Dev engine má výchozí `clientId 2` (`GEXLENS_DEV_IBKR_CLIENT_ID`), aby se v TWS nepotkal s produkční jedničkou.
- `-LiveTasty` si bere konzervativní strop 2 000 subskripcí (`GEXLENS_TASTY_MAX_SUBSCRIPTIONS`; měřeno 6 008 bez degradace, ADR-0027) — kapacita je pravděpodobně per účet, dev nesmí ujídat produkci. Vyžaduje dev tasty grant v `.env.dev` (#696). Pozor: cross-feed logika (shadow #613, fallback #614) se v tomto režimu ověřit nedá — potřebuje oba feedy vedle sebe.

## 10. Testy a CI

- **Python** (~160): jednotkové + golden (GEX, levels, heatmap módy, walls, CumΔ, profil), mock-based integrační (scheduler, hot zóna, runtime), PG integrační (v CI přes service kontejner), **e2e smoke** — deterministický referenční den přes celou pipeline engine→storage→API proti golden hodnotám.
- **Frontend** (~58): jednotkové (geometrie, barvy, contours, slice), komponentové (jsdom + testing-library, PointerEvent polyfill), Arrow round-trip loaderu, **e2e render smoke** (App nad /replay balíkem), vizuální regresní snapshoty renderu.
- **CI** (GitHub Actions, na každý PR): python job (ruff, mypy strict, pytest + PostgreSQL service; klient PG 16 pro test obnovy ze zálohy, #1800), python-arm64 job (celá sada pytest na `ubuntu-24.04-arm` pro server Oracle A1, #1798 — golden testy výpočtů a nativní wheely na aarch64), frontend job (eslint, prettier, vitest, build). Povinné checky ruleset `main` jsou `python`, `python-arm64` (od 19. 11. 2026, vlastník v #1094), `frontend`, `security`; `scripts/merge-when-green.sh` navíc čeká na zelené **všechny** checky commitu. Výkonnostní testy s tvrdým limitem běží jen lokálně (`CI` env skip).

### Bezpečnostní kontroly v CI

Job **`security`** na každém PR: gitleaks (celá historie — pozor, test
s realisticky vypadajícím tajemstvím spadne i po přepsání souboru, dokud je
v historii větve), pip-audit, npm audit. Lokálně `pwsh scripts/security-scan.ps1`.
npm audit posuzuje `scripts/npm-audit-gate.mjs` (CI i lokální prověrka). High a critical
blokují jako `--audit-level=high`. Výjimku do data smí mít jen advisory bez opravené verze
upstream, každá s issue (`EXCEPTIONS` ve skriptu). Po datu advisory zase blokuje a výjimka,
kterou už nic nepotřebuje, dá varování. Dnes žádná: výjimka GHSA-fc5q-39xc-vjpf (picomatch,
#1837) je od 16. 12. smazaná, audit ji už nehlásí (#2024).

---

## 11. Známé limity účtu a otevřené body

Z [ADR-0001](../adr/0001-ibkr-account-limits.md) (měřeno živě na účtu):

| Limit | Hodnota | Dopad |
|---|---|---|
| Tick-by-tick streamy | **5** | Bez použití od ADR-0032 (3. 9. 2026): klasifikaci agresora dodá dxFeed `TimeAndSale` bez limitu; IBKR tick-by-tick zóna zrušena. |
| Market data lines | **100** | Přidělení IBKR pro API (TWS „Maximum Allowed“, 9. 10. 2026, #1479; sonda #1477 dostala krátkodobě tick i u 250 linek, spolehlivé to není). Původní údaj „≥ 150" v ADR-0001 neplatí — dávka 80 jede blízko stropu (~95–100/100), **`batch_size` proto nezvyšovat**. Strukturální řešení přinese #616. |
| **FOP OI** | **tick 588 nedodává nikdy; tick 101 funguje** | **VYŘEŠENO (issue #65, ADR-0001 v3):** `IbOIFetcher` používá generic tick 101 pro OPT i FOP a čte hodnotu podle strany kontraktu (opačná strana = validní 0.0). Retry à 30 min + volume fallback zůstávají jako pojistka. |

[ADR-0002](../adr/0002-strike-band-expansion.md): obálka strikes je grow-only (křídla se neztrácejí), strop šířky s alertem. [ADR-0003](../adr/0003-multi-instrument.md): multi-instrument orchestrace řízená watchlistem.

### Sekundární datový zdroj — tastytrade/dxFeed (M7)

Naměřené limity a pasti feedu: **ADR-0027** (6 000+ symbolů na subskripci,
REST ≥ 6 req/s, povinné KEEPALIVE, dekádová kolize futures candle symbolů).
Přístup výhradně **OAuth2 scope `read`** — nikdy `/sessions`, nikdy `trade`
(ADR-0025); granty oddělené pro dev, PC a server (#2098). Shadow mód (#613) porovnává
oba feedy do `feed_comparison`, nic nepublikuje; vyhodnocení
`scripts/feed_comparison_report.py`.

**Konfigurace je jen přes `.env`, v Settings tastytrade není.** Od fáze 2
(#614) se ale aktivní fallback **ukazuje v hlavičce** jantarovým chipem —
tiché přepnutí zdroje zakazuje ADR-0025 pravidlo 5.

**Pozor na klíče, které engine nečte.** Model `Settings` má `extra="ignore"`,
takže neznámý klíč se **tiše zahodí**. `GEXLENS_TASTY_CLIENT_ID`
z `.env.example` nepoužívá nikdo (refresh flow posílá jen `refresh_token`
+ `client_secret`) a `GEXLENS_DEV_TASTY_*` čte napřímo z prostředí jen sonda
`scripts/tasty_probe.py`. Když nastavení „nezabírá", ověř nejdřív, že ten klíč
engine vůbec zná — seznam je v kapitole 4.

#### Vydání a odvolání grantu (#620)

Granty jsou **tři na jednom účtu**: dev, PC a server (ADR-0025, od 25. 12. 2026
#2098). **Každý stroj má vlastní refresh token, client secret aplikace je pro
všechny tři společný.** Granty jde odvolat nezávisle, takže zabití dev přístupu
nebo grantu jednoho stroje nechá ostatní běžet dál.

**Vydání**

1. V tastytrade **Manage → Create Grant**, potvrdit druhým faktorem.
2. Zaškrtnout **výhradně scope `read`**. `trade` se nezaškrtne **nikdy** — nejde
   o důvěru v kód, ale o to, že právo, které aplikace nemá, nelze zneužít.
   `openid` jen tehdy, pokud ho autorizační tok vyžaduje.
3. **Client secret se ukáže jen jednou.** Kdo ho v tu chvíli neuloží, musí vydat
   grant znovu — zpětně se přečíst nedá. Secret patří aplikaci, ne grantu: kdo ho
   přegeneruje, zapisuje nový na **všechny tři** stroje.
4. Hodnoty zapsat do `.env` stroje, pro který grant je (PC a server mají každý
   svůj), resp. `.env.dev` (dev), pod klíči `GEXLENS_TASTY_CLIENT_SECRET`
   a `GEXLENS_TASTY_REFRESH_TOKEN`. Refresh token jednoho stroje se na druhý
   nekopíruje. Nikdy do repa ani natvrdo do compose. Před zápisem ověř, že soubor
   **končí novým řádkem** — append bez něj přilepí klíč k předchozí hodnotě.
5. Restartovat engine dotčeného stroje (na produkci se svolením vlastníka).
   Refresh token neexpiruje, access token (15 min) si engine obnovuje sám.

**Ověření, že grant platí**

| co | kde | očekávané |
|---|---|---|
| spojení | `GET /status` | `tasty_connected: true` |
| subskripce | log enginu | `DXLink subskripce kompletní: N symbolů` |
| politika přístupu | `pwsh scripts/security-scan.ps1` | sekce *tastytrade přístup* bez nálezů |

**Odvolání**

V **Manage** odvolat příslušný grant. Engine tím přijde o obnovu access tokenu,
tastytrade větev přestane fungovat a s ní i křížová kontrola (#517 A), oba
fallbacky (#614) a OI fill (#664) — IBKR cesta běží dál. Jantarový chip
v hlavičce svítí jen při **aktivním fallbacku**, tedy při výpadku IBKR. Ztrátu
tasty při zdravém IBKR ukáže `/status` (`tasty_connected: false`) a alert
křížové kontroly „Mrtvá tastytrade záloha“. Ten 24. 12. 2026 přišel jen 2× za
40 h výpadku, proto má neplatný grant od #2103 vlastní alert (níže).

**Hlídač neplatného grantu (#2103).** Odmítne-li `/oauth/token` obnovu s `400`
a kódem `invalid_grant`, drží `TastySession` stav `grant_error` (od kdy, popis
z těla odpovědi) a zaloguje jednou ERROR `tasty grant neplatný: HTTP 400
invalid_grant (Grant deactivated) — sám se nespraví …`. Jiné odmítnutí
obnovy (5xx, jiný kód, 401) stav nevytvoří, jen WARNING `tasty OAuth obnova
odmítnuta: HTTP <status> <kód> (<popis>)`. Z těla se čtou jen pole
`error_code` (`error`) a `error_description`, tokeny v logu nejsou. Hlídač
`tasty/grant_watch.GrantWatch` v minutovém cyklu pošle alert
`tasty_grant_invalid` (Telegram „Neplatný grant tastytrade“, provozní, výchozí
zapnuto, i v tichých hodinách) při vzniku a pak nejvýš jednou za 24 h, dokud
stav trvá, **i při zavřeném trhu** (rozhodnutí vlastníka 27. 12. 2026, výjimka
z brány trhu jako hlídka RSS #1451). Platná obnova tokenu stav nuluje. Stav
„ohlášeno“ je v paměti: po restartu enginu se trvající neplatný grant ohlásí
znovu první obnovou tokenu. Engine obnovu zkouší dál každou minutu, ale
traceback volajících (`Shadow symbols refresh selhal`, `DXLink spojení spadlo`)
zůstává.

**Po vynuceném resetu hesla tastytrade** (23. 12. 2026, #2098) tastytrade granty
deaktivuje. Obnova access tokenu pak vrací `400` s tělem
`{"error_code": "invalid_grant", "error_description": "Grant deactivated"}`.
V logu enginu je `HTTPStatusError: Client error '400 Bad Request' for url
'https://api.tastytrade.com/oauth/token'` s tracebackem každou minutu a od #2103
při vzniku ERROR `tasty grant neplatný` a alert `tasty_grant_invalid`. Běžící
stream DXLink dodává data dál, dokud nevyprší quote token z posledního připojení
(na PC 23. 12. ve 22:00 grant neplatný, stream stál od 24. 12. 01:00). Starý
grant se neobnoví, postup je:

1. Změnit heslo účtu (tastytrade ho po incidentu vynutí při přihlášení).
2. Přegenerovat client secret aplikace: po resetu je potřeba nový secret i nové granty.
3. Vydat nové granty pro dev, PC a server, každý jen se scope `read` (výše
   „Vydání“, body 1–3).
4. Na každý stroj zapsat nový `GEXLENS_TASTY_CLIENT_SECRET` (společný) a jeho
   vlastní `GEXLENS_TASTY_REFRESH_TOKEN`.
5. Restartovat engine na PC i na serveru, na produkci se svolením vlastníka.
6. Ověřit podle tabulky výše na obou strojích. V logu nového kontejneru nesmí
   být `400` na `/oauth/token`.

**Rotace při podezření na únik:** nejdřív **odvolat**, teprve pak vydávat nový.
Opačné pořadí nechává uniklý token platný po celou dobu, kdy se vyplňuje `.env`.

**Trvalé × dočasné je od #763 rozdělené.** Do té doby hlídal jeden flag
`GEXLENS_TASTY_SHADOW` obojí, takže nejpřirozenější možná úvaha — „měření
doběhlo, vypínám ho" — tiše vypnula i křížovou kontrolu, oba fallbacky, OI fill
a publikaci ceny bez pipeline. Nově:

* `GEXLENS_TASTY_ENABLED` drží **trvalou** větev (default `true`),
* `GEXLENS_TASTY_COMPARISON_WRITE` jen **dočasný** zápis do `feed_comparison`.

Až doběhne vyhodnocení M7 fáze 2, vypíná se **druhý** z nich. Monitor běží dál
a dodává tally detektoru i fallbackům; ověřuje to test, který porovnává tally
se zapisováním a bez něj — musí vyjít shodně, jinak by se aplikace po konci
měření začala rozhodovat jinak.

Provozní stav tasty větve (reconnecty DXLink, handshake, počet sledovaných
symbolů, zapsané řádky) končí **jen v logu kontejneru** a v tabulce
`feed_comparison`; v `/status` je z něj `chain_source` a `spot_source`.
Samostatná obrazovka je zadaná v #706.

### Křížová kontrola feedů (#517 fáze A)

Heartbeat testuje jen TCP spojení a stall detektory (ADR-0015) měří pasivně
stáří dat — incident 26.–27. 7. (15 h zmrzlé ATM greeks při tekoucích cenách)
nezachytila ani jedna vrstva. Chyběla **nezávislá reference**: mlčí data, nebo
mlčí trh? Běžící tasty větev ji dodává zadarmo, takže detektor nedělá **žádný
request na IBKR a nebere žádnou market data line** — jen čte, co `compare_minute`
stejně počítá.

Rozhoduje se z rozpadu kontraktů podle čerstvosti obou stran:

| Situace | Verdikt | Chování |
| --- | --- | --- |
| IBKR mlčí ∧ tasty data má | `ibkr_suspect` | **alert** — tasty vylučuje „tichý trh"; farmu od mrtvých subskripcí rozliší až sonda fáze B |
| oba mlčí | `quiet` | ticho — nikdo neobchoduje, není co hlásit |
| tasty mlčí ∧ IBKR data má | `tasty_suspect` | **jen stav a log, bez alertu** — viz níže |
| oba dodávají | `ok` | — |

**Proč zrovna 70 % / 3 minuty.** Sweep obchází kontrakty po dávkách
`batch_size`, takže **každou třetí minutu** vyskočí podíl „IBKR mlčí" na ~58 %
a hned zase spadne — rotační artefakt, ne porucha. Okamžitý podíl je proto jako
signál nepoužitelný a naivní práh by alertoval 24/7. Měření na 3 016 minutách
čisté shadow historie (13.–16. 8. 2026) — nejdelší souvislá série minut nad
prahem:

| práh | nejdelší série | počet epizod |
| --- | --- | --- |
| 50 % | 2 min | 696 |
| 60 % | 2 min | 42 |
| **70 %** | **2 min** | **2** |
| 80 % | 1 min | 1 |

Série tří minut v řadě nenastala při žádném prahu ani jednou. Podmínka „M minut
v řadě" tedy rotaci odfiltruje úplně; `_MINUTES` snížené na 2 by naopak plašilo.

**Proč `tasty_suspect` nealertuje.** Přehrání téže historie detektorem dalo
41 epizod „tasty mlčí ∧ IBKR data má" — všechny v hodinách **21–06 UTC**.
Příčina je konstrukční: dxFeed je **event-driven** (v klidu neposílá nic, okno
stáří vyprší), IBKR sweep **poll-driven** (vrací poslední kotaci pořád dokola).
V noci a v denní pauze CME (16:00–17:00 CT) je to normální stav, ne porucha —
v alert kanálu by z toho bylo 41 planých poplachů. Stav se proto jen poznamená
do `/status` a jednou na začátku epizody do logu.

Kontrolní měření po téhle úpravě: **3 053 minut čisté historie → 0 alertů.**

Při zavřeném trhu podle rozvrhu CME (víkend, denní pauza) je verdikt vždy `quiet`
a série se nulují (#1307): dxFeed po resubskripci a při přechodu seance pošle snímek
posledních hodnot, takže „IBKR mrtvé ∧ tasty čerstvé“ tam vzniká i bez poruchy.

Stav je v **Settings → Stav enginu** (řádek *Křížová kontrola feedů*) a v
`/status` jako `feed_crosscheck`. Když tasty větev neběží, pole ve statusu **chybí**
— UI to ukáže jako „neměří se", což je jiný stav než `ok`.

### Fallback na tastytrade (#614 fáze 2a a 2b)

Když IBKR přestane posílat data, přebírá je tastytrade. Typická příčina není
porucha, ale **souběh s mobilem**: market data jsou per uživatel, takže
přihlášení do IBKR aplikace v telefonu přetáhne feed k sobě (error 10197) a
engine zůstane připojený — jen mu přestanou chodit ticky.

| Co | Kdy nastoupí tasty | Kdy se vrátí IBKR |
| --- | --- | --- |
| **Spot podkladu** (2a) | 30 s bez ticku | 60 s souvislých dat |
| **Opční řetěz** — kotace, greeks, OI (2b) | verdikt `ibkr_suspect`, tedy 3 min | 5 čistých minut v řadě |

Při zavřeném trhu podle rozvrhu CME se spot nepřepíná a po otevření se ticho IBKR
měří od okamžiku otevření (#1307, kap. 5 „Provozní upozornění při zavřeném trhu“).

Řetěz se spouští **verdiktem křížové kontroly**, ne vlastním prahem — dědí tak
kalibraci měřenou na 3 016 minutách místo nového odhadu. Návrat počítá jen
minuty, kdy IBKR dodává (`ibkr_healthy` verdiktu): obě strany čerstvé, nebo mlčí
jen tasty (#1604). Samotné `ok` nestačí, protože detektor ho vrací i pro minutu
s IBKR nad prahem, která zatím nenaplnila sérii do alertu. Stavy `quiet`
a `insufficient` sérii jen nulují — tichý trh není důkaz uzdravení.

**Co fallback vědomě NEdodá: kumulativní denní objem.** Tasty ho ve stejné
sémantice nemá, a dosadit nulu by znamenalo skokový záporný přírůstek přes celý
řetěz. Ve snímcích je objem `NULL` — díra, kterou je vidět, místo čísla, které
lže. Pod mechanikou v5 (zdroj `midpoint`) proto po dobu fallbacku řetězu
**stojí CumΔ a net objem**. Od v6 (ADR-0057, zdroj `aggressor`) jdou CumΔ i net
objem z tisků tastytrade dál a chybí jen rozklad objemu na tisky (printvol,
pokrytí). Text alertu `chain_fallback` se řídí stejnou podmínkou. Heatmapa, GEX
profil, zdi i flip běží dál.

Přepnutí se hlásí alertem a jantarovým chipem v hlavičce; `/status` nese
`chain_source` a `spot_source` (`ibkr` | `tasty`). `spot_source` se agreguje
pesimisticky — stačí jeden instrument na fallbacku a status hlásí `tasty`,
protože výpadek market data je vlastnost účtu.

Slepé místo „mrtvá tasty větev selže tiše" uzavřelo #764: `tasty_suspect`
sám o sobě dál nealertuje (41 planých epizod v noci), ale rozlišovač
`GEXLENS_CROSSCHECK_CHANGE_THRESHOLD` (kap. 4) pozná, že se trh hýbe (IBKR
hodnoty se mění) a tasty přitom mlčí → alert `feed_backup_dead`. Záloha, která
umřela za běhu, se tak pozná dřív než při výpadku IBKR.

#### Degradovaný start a co ještě přebírá tasty (v1.17, #1153, ADR-0025 dodatek 14. 9.)

Fallback výše řešil jen **běžící** pipeline. Od 14. 9. přechod na tasty platí
i tehdy, když IBKR vypadne dřív, než se pipeline založí (Error 1100 = TWS bez
spojení s IBKR, nebo Gateway vyhozená souběhem s mobilem — API port odmítá):

- **Cache discovery** `data/derived/discovery_cache.json` — per symbol front
  futures kontrakt + všechny expirace a striky z posledního úspěšného IBKR
  discovery (přepisuje se při každém úspěchu). Při selhání discovery nebo bez
  API socketu se z ní pipeline založí („degradovaný start", alert
  `degraded_start`, log `Degradovaný start ES (#1153): …`), úvodní spot dá
  tasty, řetěz/OI/svíčky fallbacky. Záznam se nepoužije, když je starší než
  14 dní, front kontrakt je za roll date nebo nemá nevypršenou expiraci.
  Cache nese jen jeden front kontrakt a řetěz jeho opcí, takže od roll date
  (čtvrtek 8 dní před kvartální expirací) je k ničemu.
- **Definice z tastytrade** (#1986, ADR-0025 dodatek 14. 12.) — když cache nejde
  použít, sestaví se podklad a řetěz z dat, která tasty větev už stahuje
  (`/instruments/futures`, nested řetěz): podklad podle téhož roll pravidla, řetěz
  z expirací s `underlying-symbol` = podklad, třída = `option-root-symbol`. Log
  `IBKR discovery ES nedostupné — beru kontrakt ESH7 z definic tastytrade (…)`
  a `řetěz z definic tastytrade (…)`. Podklad nemá IBKR `conId`: po návratu IBKR
  ho `resubscribe` kvalifikuje (`Podklad ES ESH7 z definic tastytrade kvalifikován
  v IBKR`), do té doby jdou spot a bary z tasty. Na pozadí pak IBKR discovery ověří
  třídu aktivní expirace (`Řetěz ES z definic tastytrade odpovídá IBKR` / varování
  `… IBKR nezná …`) a obnoví cache. Bez cache i bez tasty definic (čistá instalace
  s vypnutou tasty) pipeline čeká na IBKR.
- **Po záměrném odpojení** (Přepojit IBKR #950, změna spojení ze Settings #446)
  se degradovaný start odkládá. Odpojení jde přes `ConnectionManager.force_reconnect`,
  takže stav je hned RECONNECTING. Pipeline čekají na spojení nejvýš 60 s
  (`RECONNECT_GRACE_S`, #1884) a vzniknou hned po stavu CONNECTED s plnou discovery
  a backfillem, protože CONNECTED i vypršení odkladu probudí smyčku. Když se IBKR
  do 60 s nevrátí, platí degradovaný start z cache nebo z definic tastytrade. Odklad neplatí, když bylo API
  dole už před kliknutím (Gateway vyhozená souběhem s mobilem). Symbol, který
  minutu v plném běhu už zapsal, ji po novém založení v téže minutě nezapisuje
  znovu. Dřív vznikly pipeline degradovaně ve stejné iteraci jako odpojení
  (24. 11. řetěz ES 302 → 160 kontraktů na hodiny, backfill přeskočen, minuta
  08:36 ve `flow` dvakrát).
- **Cyklus pipeline bere spot z tasty** (`spot_override`), takže GEX ani hlídač
  barů nepočítají nad cenou z doby výpadku. Pod mechanikou v6 (#1600, ADR-0057 doplněk
  23. 10.) má spot cyklu stáří (`compute/spot.resolve_spot`): IBKR `ticker.last` (tick ≤ 30 s,
  mid ne) → close posledního 5s baru (≤ 60 s) → tasty mid hlášený jako čerstvý (poll ≤ 30 s,
  jen s `GEXLENS_TASTY_SPOT_FALLBACK`). Když není živý žádný zdroj, verdikt dne je neúplný
  (`missing`: „spot: poslední cena … stará N s“), automatický scénář nevznikne a tendence
  nehlasuje z polohy ceny. Stav mapy té minuty je neznámý: `map_state` ve `/status` chybí,
  `thin_map` je null a minuta se nepočítá do statistik seance. T6 zkouší živou cenu každou minutu
  nejdéle do US openu, pak je den bez kandidáta (log `T6 ES …: trigger splněn, ale bez živé ceny
  do US openu`) (#1657, ADR-0057 doplněk 26. 10.). GEX výpočet běží s nejčerstvější známou cenou. Log `Spot ES: žádný
  zdroj nemá živou cenu` (jen při otevřeném trhu a ne v prvních 2 min po startu a otevření)
  / `živá cena zpět`. Pod v5 platí override jako dosud.
- **Svíčky podkladu**: při stall (3 min bez real-time barů při živém spotu)
  engine každou minutu doplní chybějící minuty z dxFeed Candle
  (`source = tasty_candle`, banner „doplněno" v UI); jedno pomocné DXLink
  spojení naráz (souběžný fetch ES+NQ nechával druhý bez svíček).
- **Tasty subskripce řetězu** se plánují z kontraktů, které pipeline drží,
  a pro symboly z konfigurace i watchlistu bez pipeline; kontrakt bez IBKR
  kotace je pro křížovou kontrolu mrtvá IBKR strana (jinak by po restartu
  bez IBKR hlásila „sledováno 0 kontraktů" a fallback řetězu se nezapnul).
- **Stáří tasty hodnot = živost univerza řetězu** (`GEXLENS_TASTY_CHAIN_MAX_AGE_S`
  je práh posledního eventu opcí produktu, #1604): dxFeed posílá jen změny, deep
  OTM strike nezměněný 20 min je při živém univerzu aktuální. Do #1604 se měřil
  poslední event celého streamu. Front future ale jde týmž streamem a tiká dál,
  takže mlčící opce dostaly stáří ~0 s a do snímku šly zmrzlé kotace. Mlčící
  univerzum teď dá mezeru ve snímku. Kontrakt bez dxFeed Greeks
  dostane BS greeks z mid (`greekssource = computed`), bid 0 zůstává ve snímku
  (limitně nulové greeks) — jinak ze strike profilu mizelo OI těch striků.
- **Návrat na IBKR** po `GEXLENS_TASTY_CHAIN_RECOVER_MINUTES` minutách, kdy IBKR
  dodává (`ibkr_healthy` verdiktu křížové kontroly): obě strany čerstvé, nebo mlčí
  jen tasty (#1604). Jinak by mlčící opce obou instrumentů držely fallback, a tedy
  mezeru, i po návratu IBKR. Série IBKR nad prahem, ticho obou ani málo kontraktů
  návrat nespustí.
- **IBKR volání mají stropy**: discovery podkladu 3×30 s, discovery řetězu
  30 s, kvalifikace kontraktu 20 s a po timeoutu 60 s fail-fast (do 14. 9.
  `qualifyContractsAsync` bez stropu držel OI archiv i celý orchestrátor).

Diagnostika: `/status.spot_source`, `chain_source`, `feed_crosscheck`,
`tasty_symbol_breakdown.chain` (má odpovídat počtu držených kontraktů, 0 =
fallback nemá z čeho brát); log `Cyklus ES …: N snapshotů` má za fallbacku
odpovídat obálce (ES 160, NQ 96; `greeks 0/160` v tomtéž řádku počítá jen
IBKR modelGreeks, tasty greeks jsou ve snímku).

### Start bez běžícího TWS (#756)

Engine na IBKR čeká **nejvýš `GEXLENS_STARTUP_CONNECT_WAIT_S`** (default 60 s)
a pak rozjede zbytek i bez něj. Do #756 tu bylo nekonečné čekání, za kterým
zůstalo úplně všechno — schéma DB, pipelines i tastytrade větev — takže po
startu Windows bez spuštěné TWS neběželo nic.

Co platí po vypršení stropu:

- pipeline se zakládá jen **degradovaně** z cache discovery + tasty spotu
  (v1.17, #1153 — viz výše); bez cache se nezakládá; existující se **neruší** —
  `plan.stop` se řídí watchlistem, ne spojením,
- tasty se odebírá i pro instrumenty **bez** pipeline, jinak by fallback neměl
  z čeho stavět,
- cenu publikuje samostatná smyčka, která pro symbol s běžící pipeline umlkne,
- `/status` chodí i bez pipelines a `connection` nese **skutečný** stav —
  „engine běží" a „IBKR je připojen" jsou dva různé stavy.

Pipeline se založí sama, jakmile se spojení objeví. Restart enginu není potřeba.

---

## 12. Diagnostika a údržba

| Situace | Postup |
|---|---|
| Engine offline | `docker compose logs engine` — hledej stav ConnectionManageru; ověř TWS (API zapnuté, port, Trusted IP). Warning 2110/2103 = výpadek TWS↔IB, vyřeší se sám. |
| Prázdné GEX/walls | Zkontroluj `oi_eod` pro dnešek: `docker compose exec postgres psql -U gexlens -c "select date, count(*) from oi_eod group by 1 order by 1 desc limit 5"` — pokud dnešek chybí, engine archiv opakuje à 30 min při otevřeném trhu (CME publikuje OI ráno; o víkendu a v denní pauze se neopakuje, #1307). |
| Ticker z watchlistu nesbírá | `docker compose logs engine | grep Setup` — ne-futures symbol nebo chybějící subskripce burzy (NYMEX/COMEX pro CL/GC); cooldown 30 min mezi pokusy. |
| Vysoké `Repair` / `Stale` | Konkrétní kontrakty bez dat — často nelikvidní křídla; zvyš `BATCH_TIMEOUT_S` nebo zmenši obálku. |
| Disk roste | Retention běží nočně; ručně: smaž staré partice v `./data` (nikdy `oi_eod`). |
| Panel Sentiment plochý na nule (ES/NQ) | Ověř váhy: `docker compose exec postgres psql -U gexlens -c "select symbol, category, predictor, round(weight::numeric,3) from news_weights order by 1,2,3"` — od ADR-0036 (#1150) je váha vždy v [0,25; 2,0], mince = 1,0; samé nuly znamenají image před #1150. Řadu zpětně spraví `docker compose exec news-engine python -m gexlens_news recompute-sentindex --from YYYY-MM-DD [--to YYYY-MM-DD]` (přepíše partice `derived/sentiment/{SYM}/` i svíčky `sentiment_daily` toutéž mechanikou jako živý job, σ/close_z od `--from` dál dopočte znovu; dnešek jen do „teď“). Bez eventů se skórem (`select count(*) from news_events where sentiment_score <> 0 and ts_event > now() - interval '1 day'`) je problém v klasifikaci, ne ve vahách. |
| Reset prostředí | `docker compose down`, smaž `./data` (přijdeš o 14denní okno, ne o OI archiv ve volume `pgdata`), `docker compose up -d --build`. |
| Málo dat po restartu | Writer navazuje na rozepsaný den — mezera zůstane jen za dobu výpadku. |
| Souběh s mobilem: graf stojí déle než ~4 min | `/status` → `spot_source`/`chain_source` mají být `tasty`, `tasty_symbol_breakdown.chain` > 0; log `grep -E "Degradovan\|Fallback řetězu\|Rekonstrukce\|Setup .* selhal"`. `Setup … nedorazila cena podkladu` = tasty nemá čerstvý spot symbolu (front future není v subskripci — od #1163 se odebírá i pro watchlist); `0 snapshotů` s `chain_source: tasty` = chybí tasty chain subskripce (`chain: 0`). Cache discovery: `python -c "import json;print(json.load(open('data/derived/discovery_cache.json')).keys())"`. Nerestartovat engine bez příčiny — restart během výpadku IBKR = degradovaný start (~2–3 min). |
| Potřebuju log enginu z doby PŘED restartem/deployem | Log kontejneru zmizí s jeho recreate. `scripts/deploy-engine-offhours.ps1` ho od #1056 (v1.6) ukládá sám do `data/logs/engine-<YYYYMMDD-HHMM>.log` (a `…-crashed.log` před rollbackem; bez uloženého logu se nenasazuje; retence 30 dní). Na serveru `data/logs` zakládá bootstrap s právy, přes která tam `gex` zapisuje (#1968); na PC zápis pwsh do `data/` blokuje Řízený přístup ke složkám, dokud vlastník nepovolí aktuální verzi pwsh (#1638). Při **ručním** `docker compose up -d engine` / `--force-recreate` udělej totéž předem: `docker logs gex-engine-1 > data/logs/engine-$(Get-Date -Format yyyyMMdd-HHmm).log 2>&1`. 7. 9. (#1054) se bez toho hodinu řešil falešný poplach. |
| Docker roste / disk D: dochází / Docker Desktop se nerozjede | `pwsh scripts/docker-cleanup.ps1` (rollback tagy a piny `sha-*`, build cache > 7 d, dangling; `-WhatIf` jen ukáže) → když VHDX zůstane velký, `pwsh -File scripts/compact-docker-vhdx.ps1` jako správce při zavřeném trhu (12. 9. 2026: 70,9 → 24,9 GB). Nikdy `docker volume prune` ani reset Docker Desktopu — Postgres je uvnitř VHDX. Podrobně kap. 13.4. **Kompaktace VHDX automaticky (24. 9. 2026, rozvrh #1277):** jako správce `pwsh scripts/register-compact-vhdx-task.ps1` (znovu po každé změně rozvrhu) → elevovaná úloha „GEXLens compact-vhdx“ (po/st/pá 23:05 v pauze Globexu + sobota 10:00, #1277; navíc ji spouští `docker-cleanup.ps1` po úklidu image, když je VHDX > 40 GB); skript `compact-docker-vhdx.ps1 -IfNeeded` sám hlídá práh ≥ 10 GB k vrácení a zavřený trh, po kompaktaci ověří, že 5 kontejnerů gex-* naběhlo (log `%LOCALAPPDATA%\GEXLens\logs\compact-vhdx.log`, do #1638 `data/logs/`). Kompaktace nic nemaže — retence: 3 rollback image na jméno (`-KeepTags`, #1825), 14 dumpů PG (`backup-postgres.ps1 -Keep`). |
| Díra ve snapshotech, ale bary v okně jsou | Podívej se na `source` barů v `derived/{sym}/bars/`: `ibkr_hist` = doplněno z IBKR historical při dalším startu → **engine v tu dobu neběžel** (vypnuté PC, zastavený kontejner), ne stall řetězu. Stall vypadá obráceně: bary `ibkr` tečou, snapshoty chybí. Do #1055 (8. 9. 2026) se backfill tvářil jako `ibkr` a 2,5 dne vypnutého PC vyvolalo falešný poplach (#1054). |
| `Čtení partice … selhalo při výměně souboru … pokus 2/3` v logu API nebo news-enginu | Engine (u SentIndexu news-engine) právě vyměnil partici přes `os.replace` a čtenář z jiného kontejneru to přes bind mount Docker Desktopu vidí jako chybu: `FileNotFoundError`, errno 61 „No data available“, „Page was smaller“ nebo „Couldn't deserialize thrift“ (#1528, #1562). Čtení se zopakuje po 0,2 a 0,5 s (`storage/partition_read.read_replaced`), ojedinělé řádky jsou normální. Selže-li i třetí pokus, projde výjimka: API vrátí 500, job news-enginu průchod ukončí a zopakuje v dalším cyklu. Do #1528 news-engine vracel místo dne prázdný seznam a ukládal ho do cache. |
| Změna portu TWS | Settings v aplikaci (platí do sekund i bez spojení, #992), **a zároveň** `.env` + `docker compose up -d engine` — hodnota v DB přebíjí `.env`, takže samotná změna `.env` skončí skokem zpět na starý port (engine to hlásí `WARNING: Nastavení připojení ze Settings UI (DB) přebíjí .env`). |
| Zaseknuté spojení, restart kontejneru nechci | Settings → Stav enginu → **Přepojit IBKR** / **Přepojit tastytrade** (#950) — 1–2 min díra, mimo US RTH. Uložení nastavení beze změny hodnot nepřepojuje. Když opční kotace a Greeks nechodí ani po přepojení, vrátí je až Reconnect nebo restart IB Gateway (NQ 24. 11. 2026, #1880). |
| Docker po samovolné aktualizaci WSL neběží / hlídač Dockeru (#1552) | Windows Update nainstaloval 13. 10. 2026 v 03:10 UTC WSL 3.0.3.0 mimo pauzu, VM WSL se restartovala a Docker Desktop zůstal zastavený 4 h 49 min. Prevence a náprava jsou dvě úlohy Task Scheduleru (kap. 13.4): **„GEXLens update-offhours“** aktualizuje WSL a Docker Desktop jen v pauze Globexu, **„GEXLens docker-watchdog“** každých 5 min restartuje zastavený Docker Desktop, hlídá API na `:8010` a volné místo na C: (#1813). Ručně: `docker desktop status`, `docker desktop restart`, pak `docker ps` (5 kontejnerů gex-*) a `/status` (engine online, connected). **Před záměrným ručním zastavením Dockeru** hlídače vypnout: `Disable-ScheduledTask -TaskName 'GEXLens docker-watchdog'` (potom `Enable-ScheduledTask`); deploy (příkazový řádek) a kompaktaci a aktualizaci (zámek údržby `%LOCALAPPDATA%\GEXLens\docker-maintenance.lock`) pozná sám. Logy obou úloh: `%LOCALAPPDATA%\GEXLens\logs`. |
| Po restartu Docker Desktop frontend vrací 502 (Settings nejde uložit, watchlist prázdný) | Do #993 nginx držel starou IP služby api; nově se resolvuje za běhu (do ~10 s). U staršího image `docker compose restart frontend`, trvale rebuild frontendu. |
| Upozornění o výpadku dat o víkendu nebo v denní pauze (`oi_refresh_failed` à 30 min, `spot_fallback`, `strikes_stalled`, `connection_stall`, `disconnect`, `competing_session`, `degraded_start`) | Do #1307 hlídače zavřený trh nerozlišovaly. Od #1307 se při zavřeném trhu podle rozvrhu CME jen loguje (kap. 5 „Provozní upozornění při zavřeném trhu“). Chodí-li i tak, ověř čas v CT (DST) a jestli není svátek. Ten rozvrh nezná: OI, Greeks a striky se ohlásí nejvýš jednou, `feed_crosscheck` „Oba zdroje mlčí … uvnitř US RTH" ale à 15 min. |
| Alert `greeks_stalled` každý den po settle | Do #959 hlídka běžela i nad expirující řadou, která se po settle přestane kotovat (93 % chybějících Greeks, sekundární řada plná). Nově se po settle dané expirace nehlásí. |
| `subscription size is too big` v logu / `tasty_budget.size_exceeded` roste | Strop 25 000 položek `symbol × event` na spojení (#982, kap. 4). Zkontroluj `/status.tasty_budget` — které složky se ořezaly; ad-hoc pohled má rezervu `GEXLENS_TASTY_ADHOC_RESERVE_ENTRIES`. Heal se na tuhle chybu záměrně nespouští. |
| Reddit 404 v logu news-engine / upozornění „Feed … (reddit_rss) selhává“ | Reddit ukončil RSS 13. 11. 2026 a každá adresa `.rss` vrací 404 (ADR-0014 dodatek, #1845). Vypni zdroj „Reddit RSS“ v záložce News → Zdroje zpráv a restartuj news-engine; jiná adresa feedu nepomůže. |
| Reddit 429 v logu news-engine | Limit per IP napříč subreddity (#941) — kolektor jede round robin, jeden subreddit za cyklus à 300 s, retry při 429. Ojedinělé 429 jsou normální; trvalé = zkrátil se `GEXLENS_NEWS_REDDIT_RSS_FEED_DELAY_S` nebo interval. |
| Signály vznikají mimo obchodní dobu / bez outcomes | Do #968 vznikaly i se zavřeným trhem (21 z 39, žádný neměl outcome — bez barů není z čeho měřit). Generování je vázané na `compute/marketclock.is_market_closed`; expirace a dopočet outcomes běží dál. Latentní past: `_evaluate_outcomes` čte jen 3 dny zpět. |
| Databáze roste, `pg_database_size` v GB | Největší tabulky vypisuje alert `disk_space` (#773). `feed_comparison` je od #965 zhuštěná (kap. 3); `trades/` a `snapshots/` v parquetu jsou keep-forever záměrně (ADR-0029). |
| PostgreSQL na 100–200 % CPU, API pomalé, `pg_stat_activity` ukazuje 3 backendy s týmž dotazem | Jeden dotaz + 2 paralelní workery. 23. 9. 2026 (#1257) to byl job news-engine s `NOT IN (SELECT event_id FROM news_classifications)`: s `work_mem` 4 MB se hash ~260 k řádků nevešel, plánovač spadl na nehashovaný SubPlan (`EXPLAIN` bez slova `hashed`) a běh trval 23 min. Dotazy jsou od #1257 `NOT EXISTS`, `compose.yml` dává postgresu `-c work_mem=64MB`; runaway dotaz zruš `select pg_cancel_backend(<pid>)` (jen SELECT). Při „něco je pomalé" nejdřív `docker stats` + `pg_stat_activity`, ne tipovat. |
| Graf zamrzl, engine hlásí connected | Souběh s mobilem (error 10197) — market data jsou per uživatel. Od #614 přebírá data tastytrade: do 30 s cena, do 3 min celý řetěz; v hlavičce svítí jantarový chip. Zamrzne-li i tak, ověř tasty větev: `docker compose logs engine | grep -i tasty`. |
| CumΔ stojí, zbytek jede | Očekávané chování při fallbacku řetězu (#614) — tasty denní objem v sémantice IBKR nedodává, tak se nevymýšlí. Skončí návratem na IBKR. |
| V logu není ani řádek `tasty` | Chybí grant v `.env` (`GEXLENS_TASTY_CLIENT_SECRET`, `_REFRESH_TOKEN`) nebo je vypnutý `GEXLENS_TASTY_ENABLED` (od #763; zastaralý `GEXLENS_TASTY_SHADOW`, je-li nastaven, ho přebíjí a engine to hlásí varováním), viz kap. 11. |
| Alert „Neplatný grant tastytrade“ (`tasty_grant_invalid`), v logu enginu ERROR `tasty grant neplatný: HTTP 400 invalid_grant …` a každou minutu `HTTPStatusError: Client error '400 Bad Request' for url 'https://api.tastytrade.com/oauth/token'` | Grant je neplatný (`invalid_grant`, např. po vynuceném resetu hesla tastytrade 23. 12. 2026). Sám se nespraví: nový client secret a nové granty podle „Vydání a odvolání grantu (#620)“, pak restart enginu. Stream DXLink běží do vypršení quote tokenu, pak tasty stojí (#2098, #2103). Alert přijde při vzniku a pak jednou denně i při zavřeném trhu. Samotné `400` bez ERROR `tasty grant neplatný` má jinou příčinu, kód a popis jsou ve WARNING `tasty OAuth obnova odmítnuta`. |
| `Error 200, reqId 5/6` po startu | Známé (#734): `BRFUPDN` a `DJ` nemají celofeedovou pásku. Není to porucha, zprávy tečou z `BRFG` a `DJNL`. |
| Zvonek `greeks_bs_fallback` / vysoké `greeks_bs_share` ve /status | TWS přestala dodávat model greeks a engine je dopočítává BS modelem z mid (#547) — data tečou dál, jen z jiného modelu (přesně bouře #862: 29 h na BS, vyléčil až restart TWS). `/status.greeks_bs_share` nese podíl per symbol; alert přijde po 15 min epizody nad 20 %. Při plném fallbacku (>80 % ≥ 30 min) zasáhne engine sám (#877, varianta C): 1. pokus vynucená obnova subskripcí (bez díry), 2. pokus reconnect — **výhradně mimo US RTH**; každý pokus hlásí zvonek. Vypnutí zásahů: `GEXLENS_BS_FALLBACK_RECONNECT=false` (alert zůstává). Nepomůže-li ani reconnect, restartuj TWS. |
| `Hlídač tasty streamu (#1228)` nebo `Hlídač opčního univerza (#1604)` v logu, alert `feed_silent` | Při otevřeném trhu mlčí tastytrade nad práh (US RTH 3 min, Globex 10 min, `GEXLENS_TASTY_SILENT_WATCHDOG`). **Celý stream** včetně podkladu (`symbol` `*`): vynucené přepojení, backoff 5 min. **Jen opční řetěz jednoho instrumentu**, podklad tiká (`symbol` ES/NQ, #1604): napřed `DXLink: cílená resubskripce N symbolů` jen univerza aktivního řetězu (bez díry ve futures a druhém instrumentu); když při dalším tiku pořád mlčí, vynucené přepojení; pak backoff 5 min. Alert jen na začátku epizody; epizoda končí, až eventy univerza chodí aspoň práh po posledním zásahu (snímek po resubskripci nestačí). Měří se poslední event univerza (`TastyChainCache.last_event_among`, týž predikát `watchdog.universe_silence` jako trade větev CumΔ) od openu seance, po rollu od změny expirace a po (re)connectu až od dokončení plné subskripce (`DXLink subskripce kompletní`, během ní se eventy neodbavují). Mlčí-li i podklad, zasahuje jen hlídač #1228 (i v jeho backoffu). Po přepojení v tiku další instrumenty nezasahují; zastaralé trasy po rollu se přeskočí do obnovy plánu. Po 2 vynucených přepojeních bez důkazu života hlídač v epizodě dál nezasahuje a jednou zaloguje `… mlčí i po 2 přepojeních — další zásah až s novou epizodou (#2062)`; žebřík se obnoví s důkazem života, po zavřeném trhu nebo se změnou expirace (roll). 18. 12. 2026 mlčela třída vypořádaná v SOQ a bez stropu šlo 55 přepojení do rollu. Kontrakt se na streamer symbol mapuje podle trading class (`ChainSymbols.by_class`, #2062): třída, kterou tasty na dané datum nemá, je mezera, ne jiný kontrakt. Zkontroluj `tasty_symbol_breakdown` a odmítnutí ve `tasty_stream_last_error`. |
| `DXLink ERROR … subscription rate is too high` v logu | Server odmítl dávku subskripcí a odmítnuté symboly by tiše mlčely. Od #863 se engine léčí sám: rozestup dávek se zdvojí (0,25 s → strop 2 s) a po 10 s klidu pošle znovu — od #936 **jen mlčící symboly** (`cache.silent_symbols`, event starší 10 min nebo žádný; typicky jednotky dávek), plný resubscribe jen když mlčí většina (výpadek); plný heal za RTH trhal limit znovu a nekonvergoval (79 healů / 2 h, 5 881 rate limitů / den). Rozestup se po 120 s klidu vrací k základu. `/status.tasty_rate_limited` počítá odmítnutí, `tasty_heals` healy; roste-li trvale i s pomalým tempem, je problém jinde (kapacita účtu — nebo strop položek, viz `size_exceeded`). Transportní `ping_timeout` je 120 s (#916): default 20 s byl kratší než plná subskripce na stropu rozestupu (~44 dávek à 2 s ≈ 90 s) a klient spojení zabil dřív, než doběhla → smyčka reconnectů a fallback #614 bez dat; mrtvé spojení hlídá protokolový KEEPALIVE (60 s) + backoff. |
| `tasty_symbols` výrazně nad plán ADR-0025 | `/status.tasty_symbol_breakdown` nese rozpad per účel (`chain` / `extended` / `wide` / `underlying` / `adhoc` / `plan_chain` / `plan_quotes` / `total`; `plan_chain` je mimo snímky v 9:15 a 9:31 ET nula, #1740, #1768; `plan_quotes` mimo okno plánu (9:15 ET až close) nula, v okně 3, u plánu bez opce 1, #1747) — podle něj se pozná, která složka přerostla (typicky souběh řetězů více expirací během dne; v noci klesá). |
| Chyby 354/300 s `neznámý kontrakt` v subscription_error_recent | Do 27. 8. anonymní: náhrobky reqId vzorkovaly jen `mktData`, kdežto tick-by-tick hot zóny se registruje pod `AllLast`/`BidAsk`. Nově nesou popisek i `[tickType]` — podle něj poznáš rotaci hot zóny (ATM se pohnul) od výpadku kotací. |
| Stínové CumΔ z TimeAndSale (#615 fáze 3) | Paralelní měřicí řada z dxFeed `aggressorSide` — živé CumΔ ani detektory se NEmění. Minutové řádky v `derived/{sym}/cumdelta_dx/` (od ADR-0032 doplňku 4. 9. celý sbíraný řetěz bez zón; `flow_hot` zůstává 0), `/status.tasty_dx_shadow` nese denní `trades`, `volume`, `unknown_side_share`, `dropped_no_context` (od první uzávěrky po startu součet řádků partice seance + otevřená minuta; od #1616 i tisky od startu enginu do první uzávěrky a od openu do uzávěrky, která seanci roluje — dřív v nich po každém startu a na hranici seance chyběly, pod v5 až 60 s po openu) a od #1070 (v1.6) `seeded_from_ts` — po restartu uprostřed seance se kumulativ **navazuje z posledního řádku partice** (do 8. 9. 2026 začínal od nuly a den měl tolik řetězů, kolikrát engine startoval; řádky téže minuty se upsertují). **Štítek řádku** N = stav k N: od v6 (#1586) se minuta uzavírá na hranici podle nástěnných hodin, obsah je [N−1, N) (živý flow totéž posunuté o fázi cyklu 10 s, #1713) a hranice bez řádku hlásí warning „Stín CumΔ: … min bez řádku“; pod v5 perioda 60 s + doba zápisu driftuje (obsah posunutý o 0–60 s, co 2–5 h chybí jeden štítek — doplní se posledním kumulativem, ADR-0057 bod 7). **Živá trade větev** (#615 fáze 3, v1.4): `CumDeltaTracker.add_dx_trade` přijímá tytéž tisky; pod mechanikou v5 (zdroj `midpoint`) jen měří pokrytí (`/status.cumdelta_coverage`: `printed_share`, `structured_volume`, `fallback_volume`); od v6 (#1403, ADR-0057, zdroj `aggressor`) dávají znaménko toku i čistého objemu jen tisky se stranou a bar větev znaménko nedává (objem bez tisku, tisk bez strany i bez delty jdou mimo tok). Zdroj určuje mechanika, klíč `GEXLENS_CUMDELTA_SOURCE` je zrušen (#1460), návrat jen pinem image; řada `flow/` nese sloupec `source`. Spread legy se nerozlišují (3. 9. 2026, ADR-0027 doplněk): CME příznak `spreadLeg` pro FOP nenese, řada „outright“ a `spread_volume_share` zrušeny. Vypínání: `GEXLENS_TASTY_DX_CUMDELTA=false`. |
| Kandidát T9 „strop nad hlavou“ (#577, fáze 1) | Tichý sběr výskytů do PG `setup_probes`: vstup do tlumící zóny zespodu (t9_ceiling, hypotetický LONG hrana→střed) a výpad dolů (t9_exit, SHORT o šířku zóny); kotvy z geometrie pásma #575 (žádné body/ATR — poučení #434), akceptace 5 min, vyhodnocení **po cestě ceny** týmž `walk_setup_path` jako živé setupy (#1345: díra z partic, timeout za close baru končícího v settle expirace sondy). Rozhoduje čistá funkce `compute/setups.detect_damping_ceiling` (mimo `detect_all`, regresní zámek `test_setups_regression.py`); tutéž spouští `python scripts/backtest_setups.py --probes --data <kořen dat>` nad historií (bary + `gexprofile/`, bez DB) — report per instrument, šablona a směr. Do `setups`, alertů ani track recordu nejde nic; fáze 2 při ≥ 30 výskytech na instrument. |
| Ad-hoc pohled (#521 C) | Tabulka `adhoc_view` (PG) je most UI→engine; frontend prodlužuje `requested_ts` à 1 min, engine bez prodloužení pohled po ~3 min uklízí a subskripce vypadnou diffem. Data jdou výhradně z tastytrade (žádné IBKR linky); `/status.tasty_adhoc` nese aktivní produkty, rozpad subskripcí má složku `adhoc`. Od v1.4 pohled **ustoupí produktu s plnou pipeline** (`refresh` ho uklidí i s řádkem `adhoc_view`) a UI nepinguje, dokud nezná watchlist — 4. 9. vznikl ad-hoc NQ po restartu enginu (pipelines ještě prázdné) a přežíval díky pingům při každém otevření stránky. Partice ad-hoc symbolu uklízí běžná 14denní retence. Symbol mimo futures z watchlistu drží engine bez TTL a bez řádku `adhoc_view` (`AdhocViewer.pinned`, #2065); po odebrání z watchlistu ho uklidí příští `refresh`, pokud ho UI neprodlužuje. |
| Upozornění na zprávy (#1291, ADR-0043) | Dva joby v news-engine ve smyčce reakcí (à `GEXLENS_NEWS_REACTION_INTERVAL_S`, po klasifikaci), oba do kanálu `alerts`. **`AnomalyJob`** → `news_anomaly` (shluk s významnou zprávou × mimořádná výchylka, per ES/NQ): nic nezapisuje, `news_reactions` nečte; bary čte z `derived/{ES,NQ}/bars`, zprávy z `news_events`; významnost ze sdílené čisté funkce `gexlens_engine/compute/news_significance.py` (#1293, ADR-0045) nad `kind`, `importance`, `category` — FF impact podle měny i strop nekurátorovaných sociálních sítí nese už importance z klasifikátoru v2, `raw.impact` ani `raw.curated` job nečte. Konstanty v `gexlens_news/clusters.py` a `reactions.py` (shluk 2 min, okno 5 min, p97 denní doby ± 30 min z 20 seancí a p97 po normalizaci σ poslední hodiny, cooldown 15 min, lookback 30 min), nová env proměnná není. Log: `Baseline výchylek ES (seance …): N seancí, … vzorků` 1× za seanci a symbol (studený běh ~3 s na hostiteli + ~20 ms/partici v kontejneru), `Reakce na zprávy ES: N shluků při otevřeném trhu nejde změřit` (chybí bary nebo baseline — v prvních ~45 min po otevření normální), `Reakce na zprávy: N upozornění (…)`. Dedup a watermark jen v paměti: po restartu se shluky hotové před startem nehlásí. **`PreopenJob`** → `news_preopen` (zprávy za víkend, per ES/NQ) 4 h a 15 min před otevřením Globexu (neděle 17:00 CT; léto i zima 20:00 a 23:45 Praha, týden nesouladu DST 19:00 a 22:45); mimo tyto etapy nic nečte. Poslední bar (začátek zavření, close) z `derived/{sym}/bars`, úrovně z `derived/{sym}/{expirace}/levels/{den}.parquet` nejbližší expirace ≥ příští seance (pondělní 0DTE). Stav etap a ohlášených zpráv v PG `settings` klíč `news_preopen_state` (píše jen news-engine, API ho zapsat nedovolí; zapisuje se před publikací → restart v neděli večer souhrn nezopakuje, riziko je ztráta, ne duplicita). Log: `Předobchodní upozornění (otevření …, etapy main): N upozornění`, bez barů WARNING `… zavření podle rozvrhu`. Do výčtu a sklonu jdou jen zásadní zprávy (`news_significance.is_key`: kalendář nebo zpráva s importance 3, ADR-0045), ostatní významné a šum jen počtem; bez zásadní zprávy nic. Svátek uprostřed týdne upozornění nemá a svátek s celodenním zavřením v pondělí (Vánoce/Nový rok v pondělí, poprvé 12/2028) dostane souhrn k nedělnímu otevření, které nenastane (rozvrh svátky nezná, ADR-0023; ADR-0043 bod 5). Oba payloady nesou navíc `ts_event` (začátek shluku / otevření, ISO UTC) a `event_ids` (významné zprávy) pro proklik (#1290). Přeměření včetně simulace víkendů: `uv run python scripts/measure_news_anomaly.py --days 14 --out … [--preopen-weeks 8]` (replay skutečných jobů, prod DB jen čtení; URL z `GEXLENS_PG_PASSWORD`, port 55432) |
| Klasifikace zpráv v2 a reklasifikace historie (#1293, #1305, ADR-0045) | **Klasifikátor** `gexlens_news/classifier.py` (čisté funkce, golden test `news-engine/tests/test_classifier.py` — 45 typických makro titulků, vzory falešných shod): importance a kategorie jen z titulku, 3 jen pro události, 2 téma jako předmět, zmínka/názor 1; strop podle feedu `feed_of(source, raw)` — Bluesky bez `raw.curated` a Reddit 1, agregátory (`rss_news` s `raw.feed` na Yahoo — headline feedy `^GSPC` a `^IXIC`, do 23. 9. 2026 `rssindex` — nebo MarketWatch, `rss_user`) o stupeň níž; kalendář `scheduled_importance` (USD/All High 3, Medium 2, EUR/GBP/JPY rozhodnutí CB s High 2, jinak 1 — tutéž funkci volá collector i `ffhistory`); `fed_rss` FED/3 statement/projekce/minutes, jinak FED/2 (i svědectví v Kongresu); `ecb` 2 jen rozhodnutí o sazbách (tisková zpráva „Monetary policy decisions“, statement a tisková konference jako v kalendáři, ADR-0045 bod 3), jinak 1, kategorie z titulku jako u zpráv o ECB odjinud (FED → OTHER, FED je americký); `whitehouse` pravidla v2 bez stropu (ADR-0059 bod 5, #1515); téma cel (`TARIFF_TOPIC`, 2 a téma karty Cla) i z úředních formulací aktů bez slova tariff — uložená `additional duties` (`imposing …`, `subject to the …`, `… on`, `… imposed`), `from importation into the United States`, `adjusting imports of`; úzké vzory, „assume additional duties“ ani „FDA bars importation“ clo nejsou (#1518; na událost 3 je nezvedá — reakce n = 2 čisté shluky nebyla výrazně nad mediánem hodiny, `range_5` 0,5–1,3×); `bls` podle feedu releasu (`feed_of` → `bls:{release}`): CPI a PPI MACRO_INFLATION/3, zaměstnanost MACRO_LABOR/3, JOLTS a ECI MACRO_LABOR/2, směr 0 — směr releasu nese řádek kalendáře konvencí řady (#1516); `bea` podle řady v titulku (`BEA_RELEASE_CLASSES`): „GDP (…“ MACRO_GROWTH/3, „Personal Income and Outlays“ MACRO_INFLATION/3, ostatní vydání 1 s kategorií z titulku — roční i obchodní bilance a běžný účet, které kalendář FF hodnotí Low impact (vlastník 11. 10.), směr 0 jako u BLS (#1517); „Personal Income and Outlays“ je i předmětem inflace v `INFLATION_SUBJECT` (téma karty `inflation` a kategorie zpráv z jiných zdrojů, #1719). Job čte `raw.feed/link/curated/impact/impactName` (`classification_job.RAW_COLUMNS`) a do WS dávky přidá `significance`. **Kadence (#1496, E-6.28a):** nové zprávy klasifikuje smyčka à 1 s (`classification_loop`, `RuleClassificationJob.run_new`) dotazem `id > watermark` přes PK bez anti-joinu — kategorie a importance do ~1 s od zápisu ze všech cest (collectory news-enginu i IBKR pásky z enginu); watermark po startu = `max(id)`. Pojistka `run` (anti-join, ~0,5 s na produkci) zůstává v `reaction_loop` à `GEXLENS_NEWS_REACTION_INTERVAL_S` a dojede řádky commitnuté s nižším `id` po posunu watermarku i vše před startem. Obě cesty zapisují pod zámkem a event s jakoukoli klasifikací přeskočí, souběh tedy nedá druhou pravidlovou verzi. Push `news` nese skutečný `ts_ingested`. Log à 10 min: `Rychlá klasifikace: N eventů, od příjmu medián … s, p90 … s, max … s`; chyba smyčky → `Rychlá klasifikace selhala` a další pokus za 30 s. Před #1496 byl medián od příjmu 203 s (p90 407 s). **Slovník režimu** (`ACTORS`, předseda Fedu ve `FED_TOPIC`, úřední formulace cel v `TARIFF_TOPIC`) stárne — po změně režimu upravit a doplnit golden test. **Významnost** jediná čistá funkce `gexlens_engine/compute/news_significance.py` (stupeň 0–3 / None, `is_key` = stupeň ≤ 2); volají ji shluky, předobchodní souhrn, WS dávky a API. **Kontaminace K1** (`reactions.contaminates`): okno kazí jen jiný event s importance ≥ 2 a jinou kategorií, od #2093 jen se známým časem zveřejnění (ADR-0065). U odložené reakce (okna od `closure_open_ts`) leží kontaminující zpráva v (zpráva, otevření + okno), tedy kdekoli v uzavírce nebo v okně po otevření (#1659 = A, #1679, ADR-0045 dodatek 27. 10.). Neodložené okno hlídá od #1502 (= a) měřený úsek [close základu, konec posledního baru okna) kromě eventů ve stejném čase jako zpráva, tedy i event mezi základem a zprávou (`reactions.reaction_contaminated`, ADR-0043 dodatek 13. 11.); hodinový přepočet proto čte eventy od `since` minus `CLOSURE_LOOKBACK_DAYS` a základ i poslední bar okna dohledá z `ts_min` partic (`FirstBars`). Příznak `cont_*` zapisuje `ReactionJob` při měření z eventů, které už jsou v DB. Event zapsaný později (pozdní příjem Finnhub a IBKR, první stažení nového zdroje) dožene **hodinový přepočet reakcí posledních 7 dní** (`gexlens_news/contamination.py`, `ContaminationJob` v `reaction_loop` po reakcích, #1522). Používá tytéž funkce jako fáze `contamination` skriptu reklasifikace a přepočítává úplně, takže chytí i změnu kategorie (True → False). Log: `Kontaminace K1 (#1522): N řádků reakcí od …, změněno M (… s)`; na produkci ~27 tis. řádků za ~2 s. Starší historii (backfill) přepočte skript `--phase contamination`. **Jedno měření = jeden vzorek** (`model_stats`, #1293): vzorky téhož bucketu se stejným `ts_event` (řádky FF jednoho releasu — CPI m/m, Core CPI m/m, y/y) se v `news_model_stats` slučují do jednoho (směr = převaha, remíza se neposuzuje); job čte reakce seřazené podle času eventu. **Váhy `news_weights`** berou outcomes z klouzavého okna 90 dní podle **času zprávy** (`news_events.ts_event`), ne podle `computed_at` — reklasifikace jednorázově vyhodnotí i staré predikce, jejichž okno přestalo být kontaminované. Opačný přechod (okno se po vyhodnocení stane kontaminovaným: retro K1 #1679, hodinový K1 při pozdním příjmu zprávy #1522) outcome nemaže. Váhy (`PredictionJob.load_hit_counts`) i outcomes v `GET /news/{id}` ho při čtení vynechají podle aktuálního `cont_<w>` reakce (`storage/sentiment.outcome_window_clean`, #1708). Kontaminace se čte, nemaže se, a vrátí-li se okno na čisté, outcome se zase započte. Váhy se přepočítají v každém cyklu reakcí (à `reaction_interval_s` = 300 s, ve vlákně news-engine). Od #1962 je agreguje PG: dotaz vrátí jen počet vyhodnocení a tref per kategorie a predictor primárního okna (+5 min, nenulový předpovězený směr) a Python z nich spočítá Wilson LB a váhu; přepočet obou symbolů trvá ~1–2 s bez nárůstu paměti (7. 12. 2026 měřeno nad PG produkce: dřív načtení všech outcomes, 1,25 M řádků na symbol, +509 MB a 38 s; `scripts/measure_news_daily_jobs_memory_1960.py --job weights --as-of-stored` porovná výsledek s `news_weights` posledního cyklu). **Reklasifikace historie** `scripts/reclassify_news_rules.py` (jen `sentiment_source = rule`; LLM, ruční korekce a stín ngram beze změny): fáze `classify` = nová verze v `news_classifications` (max+1 přes všechny zdroje, směr/síla z poslední pravidlové verze, `created_at` = RUN_AT běhu) + UPDATE `news_events.category/importance`, jen při rozdílu; **kurátoři Bluesky** pro historii = autoři (`raw.did`) s aspoň jedním postem s příznakem `raw.curated` (collector ho zapisuje od #1291, 25. 9. 2026) ∪ aktuální seznam `news_bluesky_authors` v `settings` + `GEXLENS_NEWS_BLUESKY_CURATED_AUTHORS` (handly přes veřejné resolveHandle jako collector — potřebuje síť; report vypíše počty a nepřeložené handly); fáze `contamination` = `news_reactions.cont_1/5/15/60` pravidlem K1 (deferred od `closure_open_ts` přes celou uzavírku, #1679; starší řádek bez něj od prvního baru z `derived/{ES,NQ}/bars`, jen sloupec `ts_min`). **Postup na produkci** (mimo RTH, v pauze Globexu nebo o víkendu): 1) `pwsh scripts/backup-postgres.ps1`; 2) nový image news-engine; 3) `docker compose run --rm news-engine python scripts/reclassify_news_rules.py --dry-run --out /app/data/reports/reclass-dryrun.txt` (PG spojení `read only`, ~4 min; matice importance, feedy, kurátoři, změny kategorií, objemy za 28 dní, důvody importance 3 s ukázkami, kontaminace per okno — dry-run 26. 9. 2026 **před opravami z recenze**: 52 500 ze 184 397 eventů, w5 kontaminace 48 % → 24 %; před ostrým během přeměřit); 4) `docker compose stop news-engine` a ostrý běh bez `--dry-run` (dávky `--batch` 5 000 v transakci; report vypíše **RUN_AT** pro rollback); 5) druhý `--dry-run` musí mít 0 změn v obou fázích; 6) `docker compose up -d news-engine` — první smyčka přepočte `news_model_stats` a gate (log přepočtu model stats; offline simulace finálním kódem: živé gate v0 se zavřou, otevřené zůstanou jen odložené buckety GEOPOLITICS, ADR-0045 Důsledky), `news_weights` v každém cyklu reakcí (à 300 s); 7) `docker compose exec news-engine python -m gexlens_news recompute-sentindex --from <nejstarší partice derived/sentiment>`; 8) vzorek H1 (#1264) začíná znovu, drift hlídka může ohlásit posun. **Pořadí nasazení**: api a news-engine (s reklasifikací) nejpozději současně s frontendem — frontend bez pole `significance` z API ukáže s filtrem Významné jen připnuté zprávy upozornění. **Rollback**: `… reclassify_news_rules.py --rollback <RUN_AT>` (nová pravidlová verze s hodnotami před během, obnoví denormalizaci; pozdější LLM/ruční verze přeskočí; opakování nic nemění), pak `--phase contamination` a kroky 6–7. Obě fáze jdou spustit i zvlášť (`--phase classify|contamination`). Měření přesnosti proti ohodnoceným vzorkům je mimo repo (analýza #1293) |
| Vyhodnocení predikcí zpráv (#1996, varianta A) | `PredictionJob.evaluate` zapisuje `news_prediction_outcomes` (jedno pravidlo `pending_outcomes`: změřené okno reakce, ne kontaminované, ještě bez outcome; PK brání duplicitě). **Denní cesta** v každém cyklu reakcí (300 s) bere jen predikce zpráv z posledních 21 dní nebo predikce založené za posledních 21 dní (`EVALUATE_RECENT_DAYS`: nejdelší okno 10 dní + rezerva na svátky a odklady), po dávkách 5 000 predikcí (`EVALUATE_BATCH`). Z dávky jdou z PG jen řádky reakcí, které mají okno k zápisu (předfiltr v SQL, #2002); o zápisu dál rozhoduje `pending_outcomes`. Měřeno 13. 12. 2026 nad produkční PG jen čtením: 66 712 z 345 172 predikcí, 7 s a vrchol +8 MB (bez předfiltru 15–16 s a +45 MB, do #1996 ~110 s a 3,7 M hotových klíčů v paměti). **Noční průchod** (`evaluate(full=True)`) jednou denně po model stats, track recordu a drift hlídce projde celou historii po dávkách (38 s, +26 MB; bez předfiltru 99–102 s a +56 MB) a dožene okna staré zprávy, která přestala být kontaminovaná (retro K1, #1679) nebo se změřila zpětně. Log „Noční vyhodnocení predikcí: N oken navíc proti denní cestě“ je počítadlo úplnosti: trvale nad ~0 znamená rozšířit `EVALUATE_RECENT_DAYS`. Měření bez zápisu: `python scripts/measure_news_daily_jobs_memory_1960.py --job evaluate [--full]`. |
| Reakce na releasy a upozornění před releasem (#1296, ADR-0044) | Dva joby v news-engine. **`ReleaseMovesJob`** ve smyčce reakcí (po předobchodním upozornění): shluky USD releasů (`news_events` scheduled, FF `raw.impact`/`raw.impactName` High/Medium, headline podle `releases.SERIES_RANK`, jen rodiny CPI, NFP, FOMC, PPI, PCE, Retail Sales, ISM Services; dohánějící položka kalendáře — řada bez odhadu minutu před releasem téže řady s odhadem, opožděný starší měsíc po výpadku úřadu — do shluku nejde, #1831) změří po uplynutí 60 min + 2 min zápisu barů, **jen když headline shluku má actual** (release bez actual se nekonal — fantom po přesunu releasu, #1298 — nebo ho FF ještě nevyplnil; po 24 h WARNING `Release … nemá ani po 24 h actual — neměří se`, jednou za proces): výchylka 15 min, výnos 15/60 min, `vol_ref` z `gammacliff.session_ranges` (od seance − 45 dní, cache do změny dne), od registrace hypotéz (1. 10. 2026) i medián denní doby pro M1 (20 seancí barů, ±30 min, ≥ 200 vzorků — zmrazené konstanty `M1_*` registru, ne konstanty news_anomaly; ~2–3 s na release). Živě 14 dní zpět; neúplné měření se opakuje nejvýš 1× za hodinu do 3 dní, překvapení se doplňuje do 7 dní. **Prázdná tabulka** `release_moves` se dopočítá sama od 28. 7. 2024 (~1 min v kontejneru, log `release_moves je prázdná — dopočítávám historii…`; zkouší se každý cyklus, dokud je prázdná, takže selhaný první běh se zopakuje). Ručně / po opravě kalendáře (#1298) nebo barů (#1299, #1300): `docker compose exec news-engine python -m gexlens_news backfill-release-moves [--from YYYY-MM-DD]` (idempotentní; přeměří jen shluky **před registrací hypotéz** 1. 10. 2026, živé jen s `--include-live` — WARNING v logu a vyhodnocený úsek hypotéz se ani tak nepřepíše; návratový kód 1 při chybě některého shluku). Log: `Reakce na releasy (od …): shluků N, změřeno …, bez výchylky …, bez vol_ref …, bez actual …, chyb …`, `Hypotézy releasů přepočteny: H1 ES k/n testing, …` a WARNING `Hypotéza … N releasů ve vyhodnoceném úseku by dnes dalo jiný výsledek — úsek je zmrazený` (oprava dat po rozhodnutí; nic nedělat, jen vědět). **`ReleasePreviewJob`** ve vlastní smyčce à 60 s → `release_preview` (kanál `alerts`) 60 a 15 min před shlukem s aspoň jedním High a rodinou s upozorněním, ES a NQ zvlášť: cena = poslední bar do 15 min, úrovně z `derived/{sym}/{expirace}/levels/{UTC den}.parquet` nejbližší expirace ≥ seance releasu, statistika velikosti z `release_moves` (cluster_ts < T, medián a p75 násobků, ≥ 8 releasů), stav H1/M1 z `release_hypotheses` (dovětek M1 jen u rodin M1, ne u slabších řad). Stav etap v `release_previews` zapsaný před publikací (restart nic nezopakuje; po pozdním startu odejde jen T−15). Log: `Upozornění před releasem CPI … (T60): 2 upozornění`; WARNING `málo historie (n = 0) — chybí backfill release_moves?`. Chybějící cena, úrovně či volatilita jsou vidět v textu, upozornění neblokují. Registr hypotéz a kritéria jsou konstanty v `gexlens_news/release_hypotheses.py` včetně vlastních kopií vstupů (řady H1, rodiny a baseline M1) — změna = nová hypotéza s novým ID a datem (ADR-0044), ne úprava. **Změna času releasu:** přesun v rámci dne UTC převezme živý zápis kalendáře, jakmile ho widget feed FF nese (#1830, řádek se přesune na čas FF). Shluk `release_moves`, jehož headline se přesunul, zůstává na staré minutě a news-engine to hlásí WARNING `… je headline N shluků release_moves na staré minutě … přeměř ho ručně (#1830)` (rodiny shluků se dosud neposunuly). Přesun na jiný den nechá fantomový řádek → falešné upozornění v původní čas, měření ho nezapočte (#2022). Výzkum a jeho přegenerování: `uv run python scripts/build_release_reactions.py --out-dir …` a `scripts/measure_release_predictability.py --out-dir …` (prod DB jen čtení) |
| Zdroje zpráv: registr + audit (#578) | Tabulka `news_sources` (tier core/extra/test, očekávaný denní objem, enabled, notes; seed nepřepisuje ruční editace). Audit: `GET /news/sources` — realita per zdroj včetně neregistrovaných. Nové zdroje 27. 8.: **bluesky** (Jetstream firehose bez klíčů, klientský filtr cashtags+makro+kurátoři přes `GEXLENS_NEWS_BLUESKY_CURATED_AUTHORS`, strop 30/min, vypínání `GEXLENS_NEWS_BLUESKY_ENABLED=false`) a **reddit_rss** (nativní RSS wsb+stocks hot à 300 s, `GEXLENS_NEWS_REDDIT_RSS_ENABLED=false` vypíná; od 19. 11. 2026 vypnutý v registru, protože Reddit RSS ukončil — ADR-0014 dodatek, #1845). **Bluesky po výpadku spojení (#1509):** reconnect posílá `cursor` = `time_us` poslední přijaté zprávy (µs unixového času, který zprávě přidělí Jetstream při příjmu). Jetstream přehraje zprávy od cursoru včetně a přejde na živý proud. Hraniční duplicitu (`time_us` ≤ cursor) zahodí stream. Přehrání sahá jen do retence instance; legacy Jetstream (host `jetstream2.us-east`) má výchozí `event-ttl` 24 h, veřejné instance hodnotu neuvádějí. Backoff 2 → 60 s roste jen opakovaným selháním připojení. Po pádu spojení, které doručilo data, jde první reconnect za 2 s. Strop 30/min se počítá v minutách podle `time_us`, ne podle hodin příjmu: přehrání se rozloží do původních minut, takže ho strop ořízne jen tam, kde by ořízl živý proud téže minuty (minuta s víc než 30 posty, které prošly filtrem, se ořízne i při přehrání). Log `Bluesky Jetstream připojen (…) s cursorem — výpadek N s, přehrává se`, po dohnání živého proudu `Bluesky: přehrání dohnáno — výpadek N s, přehráno N zpráv, filtrem prošlo M, zapsáno W, nad strop D` (M = prošlo filtrem i stropem, D = zahozeno stropem); při pádu nebo stopu uprostřed přehrání `přehrání nedokončeno (pád nebo stop)` s dosavadními počty. Cursor je jen v paměti procesu: restart news-enginu začíná živým proudem a posty z doby restartu chybí. **Zdroje tier 1 (ADR-0059 bod 5, #1515):** `fed_rss` (feedy `press_monetary`, `speeches` a od E-6.25a `testimony`), `ecb` (tiskové zprávy ECB), `whitehouse` (zprávy a prezidentské akty Bílého domu) a od E-6.25c `bls` (feedy releasů `empsit`, `cpi`, `ppi`, `jolts`, `eci`, Atom; jen s `GEXLENS_NEWS_UA_CONTACT`, #1516) a od E-6.25d `bea` (`www.bea.gov/news/rss`; feed drží jen nejnovější vydání každé řady, první stažení tedy historii releasů nedá — `docs/research/1517-bea-uplnost-feedu.md`; `pubDate` = čas releasu, `ts_source = item`; `apps.bea.gov` zakazuje robots.txt, #1517), vše à 60 s s conditional GET, vypínání v registru. **Čas zveřejnění** (`ts_event`) zdroje tier 1 má původ v `raw.ts_source`: `item` = čas položky v UTC, je-li věrohodný (rok ≥ 2000 a ne po stažení), jinak `fetch` = čas prvního stažení položky (stabilní po dobu běhu procesu). **BLS** čas položky nebere nikdy (předbíhá release o 39 min): `calendar` = čas řádku kalendáře FF (`source = forexfactory`) téhož dne v ET s **přesným** titulkem podle mapování `collectors/bls.py` (`cpi` → `USD CPI m/m`, `ppi` → `USD PPI m/m`, `empsit` → `USD Non-Farm Employment Change`, `jolts` → `USD JOLTS Job Openings`, `eci` → `USD Employment Cost Index q/q`; ADP ani Core CPI se nespárují); den releasu z času položky v ET; bez shody nebo bez věrohodného času položky `fetch` se stejnými pojistkami (den stažení zálohou není — stará položka bez času by v den releasu dostala dnešní čas). Čas z kalendáře se pro položku dotazuje jednou za běh a pak platí do konce běhu. Položka bez věrohodného času, kterou feed nesl už v prvním úspěšném stažení po startu, se nezapíše (WARNING `položka bez věrohodného času … se nezapisuje`, jednou za běh; testimony nese 3 položky s rokem 1899). Jednou přidělený čas stažení platí do konce běhu. Položku zdroje tier 1, kterou zdroj už zapsal (`source`, `source_uid`), `NewsWriter` znovu nezapíše, ani když se jí po restartu změní čas. Ostatní RSS beze změny (`published or fetched_at`). Při prvním nasazení se zapíše historie feedů s jejich časy (karta Breaking news i shluky upozornění vybírají podle `ts_event`, takže se jako čerstvá neukáže). Log startu vypisuje běžící collectory (`news-engine běží: N collectorů: …`), ne klíče v konfiguraci. |
| Tier obsahu zpráv (ADR-0059, #1486) | Sloupec `news_events.content_tier`: 1 oficiální zdroj (`fed_rss`, `ecb`, `whitehouse`, `bls`, `bea`), 2 headline feed (Alpaca s autorem Benzinga Newsdesk, Bluesky s kurátorem), 3 článek (ostatní Alpaca, `rss_news`, `finnhub`, `ibkr_*`, `rss_user`), NULL mimo tiery (kalendář, Reddit, Bluesky bez kurátora). Není to role zdroje z registru (`news_sources.tier`). Zapisuje se při ingestu z čisté funkce `gexlens_engine/compute/news_tier.py` (news-engine `NewsWriter` i engine `newsticks`); sloupec přidává při startu `ensure_sentiment_schema` (news-engine, API i engine), takže na pořadí nasazení nezáleží; zprávy zapsané starým kódem po přidání sloupce mají NULL — **ostrý backfill až po nasazení news-engine i enginu**. Historie: z hostitele `uv run python scripts/backfill_content_tier.py` (výchozí dry-run jen čtením, počty zdroj × tier; `--apply` zapíše jen rozdílné hodnoty, druhý běh 0 změn; URL `--db`, jinak `GEXLENS_NEWS_DATABASE_URL`/`GEXLENS_HOST_DATABASE_URL`/`GEXLENS_PG_PASSWORD`; před `--apply` záloha PG). Kurátor Bluesky před prvním postem s `raw.curated` podle ADR-0045 bod 8 (`GEXLENS_NEWS_BLUESKY_CURATED_AUTHORS` + seznam v `settings`, handly přes síť). Nový zdroj musí v `news_tier.py` dostat výslovné rozhodnutí (test pokrytí registru `NEWS_SOURCE_SEED`). |
| Zdroje u duplicit zpráv (ADR-0059 bod 3, #1489) | Tabulka `news_event_sources`: kopie téže zprávy z **jiného** zdroje, než má první doručení v `news_events` — `event_id` (první doručení), `source`, `source_uid`, `content_tier` kopie, `published_at` (`ts_event` kopie), `fetched_at` (kdy kopie přišla, od té chvíle je viditelná). PK `(event_id, source)`: zápis je idempotentní a drží nejdřívější kopii zdroje. Zapisují ji všechny cesty přes jednu funkci `record_news_copy` (`storage/sentiment.py`): rolling dedup news-enginu (exaktní i Jaccard, kopie se přiřadí podle `dedup_hash` prvního výskytu v okně, i po restartu z DB), konflikt na unikátním `dedup_hash` v `NewsWriter` (týž titulek téhož dne mimo 6h okno) a engine `newsticks` (IBKR páska, kterou rolling dedup nevidí). Kopie téhož zdroje je duplicita bez záznamu; payload kopie se neukládá; `ts_event` prvního doručení se nepřepisuje. Efektivní tier a nejdřívější publikace se počítají při čtení (`compute/news_tier.py`: `effective_tier`, `earliest_published`; viditelnost od `fetched_at`). Kopie bez prvního doručení v DB (jeho zápis selhal) se nezapíše — WARNING `Kopie zprávy bez prvního doručení v DB`. Engine loguje `IBKR headlines: N nových, M kopií zprávy z jiného zdroje`. Tabulku zakládá `ensure_sentiment_schema` (aditivně, **před nasazením záloha PG**); historie kopií neexistuje (dřív se zahazovaly). Objem hrubě ~140 MB za rok (ADR-0059), skutečnost změří E-6.29. `raw.merged_sources` z ADR-0016 se nepoužívá. |
| Výběr karty breaking news (ADR-0059 bod 4, #1491) | Čisté funkce `news-engine/src/gexlens_news/breaking.py`, počítané při čtení, nic se neukládá: `is_breaking` = efektivní tier 1–3 v čase *t* (`compute/news_tier.effective_tier`) ∧ `is_significant` (ADR-0045) ∧ článek (tier 3) jen čerstvý, příjem ≤ 60 min po publikaci (`ARTICLE_MAX_INGEST_DELAY`, varianta C, revize 10. 10.); `is_confirmed` = efektivní tier 1–2 — čerstvá zpráva tier 3 jde na kartu hned se štítkem „článek, zatím nepotvrzeno“, který zmizí s první viditelnou kopií tier 1–2 (kopie = táž zpráva, jiný titulek o téže události potvrdí až shluk); `card_group` mapuje `category` (+ zdroj `ecb`) na skupinu `macro`/`central_banks`/`geopolitics`/`companies`/`other`; `theme` = první shoda slovníku `THEMES` (jen vzory klasifikátoru, aktéři režimu z `REGIME_ACTORS`) v předmětu titulku, pak v celém titulku. Výsledky firem na kartu nejdou ani u mega caps (předregistrované měření nesplnilo kritérium, `docs/research/1491-mega-caps-earnings.md`). `card_impact` + `fixed_at` skládají dopad karty z `compute_reactions` a `measure_excursion`. Volá je `GET /news/breaking` (E-6.28b, kap. API) a skripty; UI karty staví E-6.28c. Šum karty: z hostitele `uv run python scripts/measure_breaking_noise.py [--days 30] [--as-of …]` (jen čtení PG; denně potvrzené × nepotvrzené, později potvrzené, náskok karty, zdroje a varianty zpřísnění; report `docs/research/1491-sum-karty-breaking.md`, přeměření #1492). Měření mega caps: `uv run python scripts/measure_megacap_earnings.py`. URL obou `--db`, jinak `GEXLENS_NEWS_DATABASE_URL`/`GEXLENS_HOST_DATABASE_URL`/`GEXLENS_PG_PASSWORD`. |
| Doplnění minutové fáze reakcí (#1494) | Běžná minutová fronta `ReactionJob` měří event jednou (pending = event bez jakéhokoli řádku `news_reactions`, ochrana #655). Do #1494 tak řádek bez minutové fáze (`computed_at_min` NULL) zůstal navždy. Vznikalo to dvěma cestami: (1) denní fronta (eventy starší 16 dní) zapsala řádek eventu, který minutová fronta ještě neměřila (backfill zpráv 17. 8., 27 968 párů doplněno 10. 10.); (2) symbol bez barů v T+60 min (výpadek feedu, restart enginu), díru v barech pak doplní `ibkr_hist`. **Od #1494 (A + D) obě cesty zavírá job sám** jednou metodou `ReactionJob.complete_minute` (doměří jen symboly bez minutové fáze, nic nepřepisuje): **D** — `_run_daily` doměří minutovou fázi eventům, které zapisuje (pojistka i pro vše starší, cesta 2 po 16 dnech); **A** — `run` jednou za hodinu (`MINUTE_RETRY_EVERY`) vezme eventy posledních 3 dní s neúplnou minutovou fází (`MINUTE_RETRY_LOOKBACK`, limit `MINUTE_RETRY_LIMIT` 200, nejnovější první, až po nových eventech), takže výpadek symbolu se doplní do hodiny od backfillu barů; pár bez barů se tak zkusí nejvýš ~72× (past #655), pak ho převezme D. Doměřování drží partice jen po dobu průchodu (`bars.CachedBars`), filtr na eventy jde už do agregace nad `news_reactions`; chyba jednoho páru se zaloguje a průchod pokračuje. Log: `Minutová fáze doměřena (#1494, výpadek symbolu|denní fáze): N oken pro M eventů` a `… N eventů stále bez barů symbolu`. **Skript pro historii** — potřeba jen tam, kde denní fáze proběhla dřív, než bary existovaly (bary dodané víc než 16 dní po zprávě, události před #1494); z hostitele `uv run python scripts/backfill_minute_reactions.py` (výchozí dry-run jen čtením: páry event × symbol bez minutové fáze po měsících, kolik jde doplnit a kolik je stále bez barů), pak `--apply` (před ním záloha PG). Doplní jen chybějící minutovou fázi touž metodou jako job (`reaction_job.minute_gaps` + `ReactionJob.complete_minute`), existující měření nepřepisuje, nic nemaže, `market_closed` opraví ze všech změřených symbolů (deferred minutová fáze zapíše i `closure_open_ts`, na týchž barech tutéž hodnotu); baseline `vol_z` k obchodnímu dni eventu; druhý běh nic nedoplní. Trvá ~0,15 s na event (~35 min na 15 tis. kandidátů, dry-run stejně jako `--apply`), výstup až na konci; `--batch` = velikost dávky dotazu. `--data-dir` (výchozí `data/`), URL `--db`, jinak `GEXLENS_NEWS_DATABASE_URL`/`GEXLENS_HOST_DATABASE_URL`/`GEXLENS_PG_PASSWORD`. **Odložená reakce až po uzavření oken (#1574):** zpráva z uzavírky (víkend, denní pauza, svátek) měří okna od prvního obchodovaného baru po otevření. Do #1574 ji úloha brala jako zralou podle času zprávy, takže okna po otevření usekl poslední bar v době měření (16. 10.: 23 060 z 52 580 odložených minutových reakcí). Výběr `_pending_events` teď vynechá zprávy uzavírky, od jejíhož otevření ještě neuplynulo nejdelší okno (`reactions.immature_closure_start` z rozvrhu `marketclock`, krok 15 min), a to i 5 min před ní, protože zpráva těsně před close je podle barů taky odložená. `compute_reactions(now=…)` je pojistka pro neplánovaný halt: okno změří až minutu po konci nejdelšího okna (`SETTLE_MARGIN`, poslední bar může být ještě provizorní, ADR-0005); od #1502 i neodložené, výběr `_pending_events` a hodinové doměření proto berou zprávy o minutu později. Kontaminace K1 odložené zprávy počítá zprávy z celé uzavírky i z okna po otevření, v úloze i v hodinovém přepočtu (#1659 = A, #1679, ADR-0045 bod 7 a dodatek 27. 10.). **Přeměření historie** (se zálohou PG a se svolením vlastníka): 1) `uv run python scripts/backfill_minute_reactions.py --truncated-deferred` jako dry-run (páry s `deferred_min` a `computed_at_min` < `closure_open_ts` + 60 min + minuta rezervy — `SETTLE_MARGIN` jako v úloze, poslední bar okna mohl být provizorní — po měsících, plus počet odložených řádků bez `closure_open_ts`), pak `--apply`. Přepíše minutovou fázi jen těchto párů celým oknem z archivu barů (kontaminace týmž pravidlem jako úloha) a druhý běh už nic nenajde; 2) buckety přepočítá noční `ModelStatsJob`. |
| Hlídka RSS feedů (#1451) | `RssCollector` drží stav selhání **per feed** (`feed_failures`: od kdy, poslední chyba — HTTP status, síť, nečitelné XML); 304 i úspěšné parsování ho mažou. Výjimku pro runner (degradace zdroje, backoff) hází jen selhání **všech** stažených feedů — mrtvý feed vedle 304 ostatních už nezpomaluje zdravé feedy. `FeedWatch` (`gexlens_news/feed_watch.py`, smyčka à 60 s) pošle `news_feed_error`, když feed selhává bez přerušení ≥ 1 h, a `news_feed_recovered` po prvním úspěchu; stav „ohlášeno“ je v paměti, po restartu se trvající výpadek ohlásí znovu po hodině. Bez brány zavřeného trhu: RSS publikuje i o víkendu a hlídka reaguje na chybu stažení, ne na ticho. Telegram téma „Feed zpráv nefunguje“ v kategorii zpráv (výchozí zapnuto, respektuje tiché hodiny; zvonek bez otevřeného tabu alert neudrží). Zpráva začíná krátkým jménem feedu (`feed_label`), protože Telegram slučuje alerty se shodnými prvními 80 znaky. Spouštěč: Yahoo `rssindex` vracel od 23. 9. 2026 HTTP 404 dva týdny bez upozornění (−94 % `rss_news`); nahrazen headline feedy `^GSPC` a `^IXIC` (`config.NEWS_RSS_URLS`). |
| Walk-forward parametrů setupů (#794 fáze 3, ADR-0034) | `pwsh scripts/walkforward-nightly.ps1` — registrováno v Task Scheduleru jako úloha **„GEXLens walk-forward“** (po–pá 23:30 místního času — spouštěče všech úloh GEXLens se zakládají přes `scripts/lib/LocalTrigger.ps1`, jinak by je Windows ukotvil na UTC a po konci letního času běžely o hodinu dřív, #1278; zmeškaný start se dožene, `scripts/register-walkforward-task.ps1`; log `%LOCALAPPDATA%\GEXLens\logs\walkforward-nightly.log`, do #1638 `data/reports/`; URL databáze jde Pythonu prostředím v `GEXLENS_HOST_DATABASE_URL`, ne argumentem, aby heslo nebylo ve výpisu procesů, #2105; bez běžícího `gex-postgres-1` se tiše přeskočí, stejně tak při otevřeném trhu podle `compute/marketclock.is_market_closed` — replay je ~12–15 min plného CPU vedle enginu; v týdnech posunu letního času je 23:30 = 17:30 CT, po–čt se proto přeskočí a report vznikne jen v pátek, #1568; vědomý ruční běh za otevřeného trhu `-Force`; v roli prohlížení se přeskočí vždy, kap. 5, #1857) → `data/reports/walkforward-<datum>.md`: replay archivu produkčním detektorem pro kandidáty z `configs/walkforward_grid.json` (baseline = platná verze `setup_params`), IS 20 / OOS 5 seancí, zábrany (≥ 20 OOS seancí, ≥ 50 % foldů, Ø Δ ≥ 0,1 R/den, Bonferroni p). **Nic nezapisuje** — případný návrh je tělo pro `POST /setups/params`, odesílá člověk. **Zdroj CumΔ replaye podle mechaniky** (#1590, ADR-0057 bod 7; `--mechanics 5|6`, výchozí mechanika kódu, tentýž přepínač má `replay_parity.py`): v5 čte midpoint řadu `flow` (jen řádky midpoint); v6 tisky — seance, která má za otevřeného trhu řádek `flow.source = aggressor`, čte živou 1A (hranici nesou řádky, ne datum; řádky z denní pauzy se nepočítají, takže při nasazení v pauze čte seance D stín a 1A až D + 1), seance od 21. 9. 2026 do nasazení v6 stín `cumdelta_dx` a starší seance jsou mezera, takže v6 bere seance až od 21. 9. (`--from`, dřívější odmítne). Stín: štítek L patří rozhodnutí v minutě L + 1 (obsah štítku driftuje o 0–60 s, štítek L by pustil budoucí tisky, #1586), jeden přeskočený štítek = poslední kumulativ, díra ≥ 2 štítky za otevřeného trhu je mezera i s prvním řádkem po ní (restart) a štítek, jehož obsah [L − 1, L + 1) (po přeskoku i L − 1) zasáhla minuta bez trade větve, je mezera — sémantika živé 1A podle enginu, který minutu zapsal: minuta v5 `flow.printed_volume` nebo `printvol.printed` NULL, minuta s řádkem `aggressor` jen `flow.cum_delta` NULL (`printvol` NULL nese pod tisky až bar s přírůstkem, #1071). Mezera jde do detektoru jako None (dřív NaN, bez řady `flow` 0,0), minuta bez řádku bere pod v6 poslední hodnotu seance jako živý `last_flow` (pod v5 je mezerou jako dřív) a `cum_gap_before` nese mezeru mezi řádky historie a pod v6 i hranici seance 17:00 CT. **Seance = okno aktivního řetězu** (#1464, ADR-0034 doplňky 22. a 25. 10. 2026): replay přehraje expiraci E jen v rozhodovacích minutách (settle předchozí expirace, settle E] — předchozí expirace = předchozí obchodní den (`is_trading_session`, pondělí → pátek), shodně s živým rollem od #1331: cyklus minuty settle je poslední cyklus vypršelé pipeline a nová vzniká až po něm. Minuta settle E nese bar končící v settle (19:59 v letním čase): nový setup v ní nevznikne, otevřený skončí timeoutem za close tohoto baru (`closed` = settle). Cesta ceny hodnotí bar rozhodovací minuty N s jeho razítkem N − 1 jako živý engine (#1641; dřív o minutu posunutě, takže poslední bar dne se nehodnotil). Minuty, kdy E psal jen sekundární runtime (kadence 3 min), ani minuty po settle se nepřehrávají; totéž okno má replay sond `--probes` (#1642). Okna před nasazením #1331 (7. 10. 2026) začínají až první souvislou kadencí levels (`live_start`): živý řetěz tehdy roloval s novým dnem UTC nebo restartem a večer po settle nad E nehledal. Expirace, jejíž settle proti okamžiku běhu v UTC ještě nenastal, se vynechá (rozhoduje okamžik, ne datum), takže report D končí posledním OOS dnem D a uzavřený fold se v dalším reportu nepřepočítá. Hlavička reportu uvádí mechaniku, zdroj CumΔ, první seanci a mechaniku baseline ze store a per symbol počet minut vynechaných mimo okno a seznam expirací bez settle k času běhu (JSON: `run_at`, `skipped`). **Brána parity stín ↔ 1A** (≥ 5 seancí po bumpu): `scripts/replay_parity.py --mechanics 6 --cum-source stin --date D1,D2,…` postaví CumΔ ze stínu touž transformací jako historii (po bumpu jsou štítky zarovnané, #1586, posun o 1 min je tedy horní mez zpoždění historie) a proti živému feature logu změří 10min přírůstky (r, shoda znaménka) a minuty s mezerou jen v jedné řadě; NaN × NaN shoda není. Práh (ADR-0057 doplněk 21. 10. 2026, varianta B): medián r ≥ 0,85, žádná seance pod 0,75, shoda znaménka ≥ 80 % v každé seanci, mezera jen v jedné řadě ≤ 2 % minut; skript pod souhrnem vypíše „Brána … PROŠLA“, nebo důvody neprošlé brány. Neprojde-li, walk-forward v6 jede jen nad živou 1A (`--from` = den nasazení v6). Dopad přepnutí na setupy před bumpem: `scripts/compare_mechanics_v5_v6.py` (v5 × v6 nad 21. 9.–15. 10., per šablona, produkční parametry i všechny šablony zapnuté; nic nezapisuje). Přímo z hostitele: `uv run python scripts/walkforward_setups.py --db "postgresql+psycopg://gexlens:<heslo>@127.0.0.1:55432/gexlens" [--json]` (heslo = `GEXLENS_PG_PASSWORD`; URL z `.env` míří do compose sítě a z hostitele neplatí). |
| Přepočet výsledků setupů z barů (#1320) | Z hostitele: `uv run python scripts/recompute_setup_outcomes.py --data data [--symbols ES,NQ] [--ids 1003,1004]` (URL `--db`, jinak `GEXLENS_HOST_DATABASE_URL`, jinak `GEXLENS_DATABASE_URL`; z hostitele `postgresql+psycopg://gexlens:<heslo>@127.0.0.1:55432/gexlens`, URL z `.env` míří do compose sítě). Přehraje uzavřené setupy aktuální mechaniky týmž `walk_setup_path` jako engine nad `derived/{sym}/bars`, od baru vstupu (`context.entry_bar_ts`; u starších řádků bar N−2 … N+3 s close = entry, jinak setup nad spotem za minutou N−1), a zapíše report `data/reports/recompute-setup-outcomes-<čas>.md` + `.csv`: verdikty **opravit** (jiný status nebo R, Δ R a Δ USD na 1 kontrakt), **opravit čas** (výsledek sedí, jen `closed_ts`), beze změny, **vstup mimo bary**, **neověřitelný** a po settle (`born_after_settle`, přeskočí). Vstup mimo bary = entry neleží v rozsahu barů minuty vzniku ani není close baru vstupu: setup vznikl nad zamrzlým spotem (důvod ukáže bar, jehož close entry je, a jeho stáří; ES 1004 3. 9.), nad mid kotací nebo nad jiným kontraktem — nezapisuje se, návrh je v reportu jen pro rozhodnutí uživatele. Neověřitelný = díra v barech (návrh přes díru jen v reportu), v rozhodující cestě bar z rekonstrukce tasty `tasty_candle` (jiný zdroj než IBKR; živý `ibkr` i `ibkr_hist` jsou týž zdroj), skok ceny na jiný kontrakt (#1232), nejednoznačný bar vstupu, na kterém výsledek závisí, nebo expirace ještě běží a bary úroveň nezasáhly. Kvartální datum (#1366): settle podle `context.trading_class`, u řádků před #1366 dovozený z tickeru (kořenový ticker = týdenní série 16:00 ET, pinovaný expirující kontrakt = SOQ) — důvod řádku to uvede. Výchozí je **dry-run**. `--apply` zapíše po napsání `ano` verdikty opravit a opravit čas přes `SetupsRepository.correct_outcome`: přepíše `status`, `closed_ts`, `outcome_r` a MFE/MAE ze stejné cesty ceny, původní hodnoty uloží do `context.outcome_correction` (`old_status`, `old_outcome_r`, `old_closed_ts`, `old_mfe`, `old_mae`, `corrected_ts`, `reason`; opakovaná oprava drží první původní hodnoty), zbytek kontextu nechá, nic nemaže; opakovaný běh už nic nezmění. `--apply` přepočítá znovu: interaktivně zapíše to, co ukazuje report téhož běhu; neinteraktivně (`--yes`) jen spolu s `--approved <CSV schváleného dry-runu>` a jen při shodě zapisovaných řádků — mezitím doplněné bary by jinak zapsaly něco, co nikdo neviděl (rozdíly vypíše, návratový kód 1). Před `--apply` `pwsh scripts/backup-postgres.ps1`. Oprava mění vstup brány šablon, brzd a kalibrace confidence (čtou `outcome_r` z DB), proto po zápisu zkontrolovat verdikt brány dotčených buněk šablona × symbol. **Vyřazení ze statistik (#1346, `--exclude`, rozhodnutí uživatele 6. 10. 2026):** verdikt „vstup mimo bary“ se kontroluje i na kvartální expiraci (vstup na settle nezávisí) a `--exclude` (vzájemně výlučné s `--apply`) mu zapíše trvalou značku `context.excluded` = `{reason: "vstup_mimo_bary", detail: <důvod z reportu>, ts}` přes `SetupsRepository.exclude`. Výsledek, časy ani zbytek kontextu se nemění, nic se nemaže; aktivní řádek se neoznačí, řádek se značkou se nemění (idempotentní, drží první čas). Potvrzení, `--yes` jen s `--approved` a shoda řádků „vstup mimo bary“ se schváleným CSV platí jako u `--apply`. Proč značka, ne výpočet při čtení: kritérium stojí na barech v partici, které API ani engine při čtení historie nečtou (bind mount ~20 ms/soubor); predikát nad řádkem (`counts_in_stats` = ne `born_after_settle` a bez značky) pak čtou všichni čtenáři — souhrn (`excluded_count`), Knihovna, brzdy, brána, čerpání zkoušky, kalibrace confidence, sebekontrola a kouč; tabulka řádek ztlumí se štítkem. Gamma útes (`next_setups`) a drift news-engine je nevyřazují stejně jako vznik po settle (#1331). Postup: dry-run → schválení CSV → `pwsh scripts/backup-postgres.ps1` → `--exclude --yes --approved <CSV>`. Zápis 6. 10. 2026: ES 1004, 1049, NQ 1048, 1184, 1203. |
| Oprava barů dne z IBKR historical (#1320) | Když přepočet hlásí setup jako neověřitelný kvůli díře nebo `tasty_candle` v cestě: z hostitele při běžící IB Gateway / TWS `uv run python scripts/backfill_bars.py --days 2026-09-10,2026-09-14 [--symbols ES,NQ] [--replace-tasty] [--replace-wrong-contract] --dry-run`, výpis zkontrolovat, pak týž příkaz bez `--dry-run`. Bez `--replace-tasty` doplní jen chybějící minuty, s ním nahradí i minuty `tasty_candle`. S `--replace-wrong-contract` přepíše i dřívější doplnění `ibkr_hist`, jehož close se od ověřeného staženého baru liší o víc než `BACKFILL_CONTRACT_TOLERANCE` (bar jiného kontraktu zapsaný před stráží #1232, např. 9. 9. 2026 Z6 mezi měřenými U6; výpis ukáže bloky a odchylku, `ibkr_hist` v toleranci zůstává). Živé minuty (`ibkr`) nepřepíše nikdy, dřívější doplnění (`ibkr_hist`) bez této volby také ne; zápis jde upsertem `SnapshotWriter.write_bars` (přednost původu `bar_source_rank`), nic nemaže. Doplněné bary nesou `source = ibkr_hist`, stejně jako backfill enginu; hluboký backfill bez `--days` je do #1320 zapisoval jako `ibkr`. Kontrakt dne vybírají měřené bary partice, ne kalendář: nejdřív front podle expirace, pak další kvartál. Bary musí sedět na měřené minuty v toleranci `BACKFILL_CONTRACT_TOLERANCE` (stráž #1232), a to i po blocích: každý zapisovaný souvislý blok minut se porovná s nejbližší měřenou minutou téže seance po každé straně. Seance začíná 17:00 CT předchozího dne (22:00 UTC v letním čase, 23:00 v zimním), takže stranu před blokem od půlnoci UTC ověří jen měřená minuta ve večeru předchozí partice. Má-li předchozí partice měřené minuty seance dne (běžně večer), stáhne skript z ověřeného kontraktu i předchozí den: jeden request a 11 s navíc na den a symbol; do předchozí partice nic nezapíše (#1390). Engine mohl během dne přepnout kontrakt (roll se projeví až novým discovery — restart, nová seance) a medián dne by takovou partici pustil; měřená minuta za denní pauzou je jiná seance a kontrakt bloku neověří. Doplnění díry nebo `tasty_candle` stačí jedna strana, přepis `ibkr_hist` potřebuje obě (engine mohl za jedinou ověřenou stranou přepnout kontrakt a bary v partici by byly správné). Den bez měřených minut, den, kde nesedí žádný kandidát, blok bez měřené minuty téže seance, blok, vedle kterého měřil engine jiný kontrakt, ani přepis s ověřenou jen jednou stranou se nezapíše (vypíše se s důvodem, návratový kód 1). Dnešek a včerejšek skript odmítne: jejich partice drží engine v paměti (`BUFFER_KEEP_DAYS`) a pozdním zápisem by opravu přepsal. Port je z `GEXLENS_IBKR_PORT` (IB Gateway 4001, přebije `--port`), clientId 997, mezi requesty 11 s. Před zápisem zkopírovat dotčené partice `data/derived/{sym}/bars/{den}.parquet` stranou a zkontrolovat počet kopií. Pak přepočet setupů v dry-runu. **Neúplné měřené minuty (#1885):** `--replace-minutes ES:2026-11-24T05:26,NQ:2026-11-24T05:26 [--dry-run]` (čas UTC, místo `--days`) přepíše jen vyjmenované minuty barem `ibkr_hist` bez ohledu na původ, i měřené `ibkr`: první minutu po reconnectu (#1876) nebo provizorní bar IBKR, který přebil bar z tasty (#1877). Minuta se přepíše, jen když ji partice má, stažený bar se liší objemem a jeho close sedí na uloženou minutu v `BACKFILL_CONTRACT_TOLERANCE`; kontrakt dne se ověří jako u `--days`. Díra, minuta bez historie nebo close o basis jinde se nezapíše (návratový kód 1). `--dry-run` vypíše každou minutu před a po (OHLCV a původ); druhý běh vyjde „objem se shoduje“. Dnešek a včerejšek odmítne stejně jako `--days`. |
| Sken skoků v archivu barů (#1390) | Z hostitele: `uv run python scripts/scan_bar_jumps.py --data data [--symbols ES,NQ] --db "postgresql+psycopg://gexlens:<heslo>@127.0.0.1:55432/gexlens" > report.md` (heslo = `GEXLENS_PG_PASSWORD`, URL z `.env` míří do compose sítě; na Windows s `PYTHONUTF8=1`; zprávy se čtou v transakci read-only, partice jen čtení). Hlásí každý skok ≥ `JUMP_BP` (60 bp) mezi po sobě jdoucími minutovými bary uvnitř seance i přes její hranici: obchodní den (`trading_session_date`, den bez US seance s poznámkou), čas, bp, mezera v minutách (`zavřeno` = jen pauza, víkend nebo svátek podle `is_market_closed`; `díra N min` = chybí N minut otevřeného trhu), zdroj baru před a po a pravděpodobnou příčinu. Pořadí příčin: **špatný kontrakt** (skok vrácený opačným skokem v téže seanci, zbytek ≤ 10 % většího skoku a medián |minutového pohybu| 30 barů před blokem i v něm ≤ 5 bp — blok jiného kontraktu, 9. 9. 2026 Z6 mezi U6), **díra v datech** (chybí víc než 20 min otevřeného trhu, čas pohybu nejde určit), **roll** (kladný skok na hranici seance v týdnu rollu `_roll_window`; další kontrakt je v contangu výš; přepnutí při restartu enginu uvnitř seance se jako roll nepozná), **zpráva** (nejvýznamnější zpráva podle `news_significance` v okně −20/+2 min, po delší mezeře od posledního baru před ní; zpráva z jiného dne nese datum), jinak **skutečný pohyb bez zprávy**. Práh a týden rollu sdílí s `scripts/measure_hard_data_1381.py`. Skript nic nepíše; nález „špatný kontrakt“ nebo „díra“ se opravuje `backfill_bars.py` (řádek výše) po svolení vlastníka. |
| Ukázka výstupu MCP nad REST (E-3.1, #1432) | Z hostitele: `uv run python scripts/mcp_sample_1432.py --api http://127.0.0.1:8010 [--symbols ES,NQ] > ukazka.json` (na Windows s `PYTHONUTF8=1`). Jen `GET` na API, nic nezapisuje, žádný MCP server. Skládá prototyp nástrojů `levels_now`, `session_context`, `vol_context` a `setup_library` (#1407): každé číslo nese `value`, `unit`, `as_of`, `age_s`, `market_open`, `source`, `scope` a vedlejší čísla jednotku v `units`; chybějící hodnota je `null` s `reason`, pole bez REST jsou v `omitted` s ID úkolu, tendence `calibrated: false`. Minutová hodnota starší než 180 s při otevřeném trhu = `error: stale`; při zavřeném trhu čte poslední seanci s bary bez chyby. Vzdálenosti `distance_pt` a `distance_em` počítá čistá funkce `level_distance` (převezme ji MCP server E-3.7); `distance_em` je zatím `null`, protože EM dnešní seance REST nevrací. Rozbor zkreslení nad ukázkou je v #1246. |
| Zprávy bez známého času zveřejnění (#2093, ADR-0065) | **Příčina:** Alpaca News WS od 21. 10. 2026 12:43 UTC bez ohlášení posílá místo zpráv Benzinga tiskové zprávy (fiscal.ai, globenewswire…) v půlhodinových dávkách. `created_at` je čas doručení, ne zveřejnění: zpoždění bývá hodiny, medián aspoň 9 h. Zprávu Benzinga pozná odkaz `raw.benzinga_url` na benzinga.com. Do 21. 10. ho měly skoro všechny zprávy, od 21. 10. žádná. **Pravidlo** na jednom místě: čistá funkce `gexlens_engine/compute/news_published.publication_time_known(source, raw)`, kde čas je známý, když zdroj není `alpaca` nebo odkaz vede na benzinga.com. SQL protějšek pro čtení je `storage/sentiment.publication_time_known_sql()` a shodu hlídá test ekvivalence. Sloupec se nezakládá. **Sběr:** `collectors/alpaca.py` (i `scripts/alpaca_news_backfill.py`) zprávu bez známého času neuloží. Log news-enginu jednou za hodinu: `Alpaca WS: za 60 min zahozeno N zpráv bez známého času zveřejnění (odkaz mimo benzinga.com, #2093)`. Tenhle řádek potvrzuje, že stream žije: audit `GET /news/sources` (záložka News → Zdroje zpráv) ukazuje u Alpaca ~0 za den, dokud Benzinga nepřijde, a výpadek to není. Výpadek spojení hlásí `Alpaca WS spadlo …`. Kdyby Alpaca zase posílala Benzinga se správným časem, zprávy se uloží samy. **Historie** od 21. 10. (82 853 zpráv) zůstává v PG a v seznamu zpráv. Čtení ji vyřadí ze všeho, co měří od času zprávy: `news_model_stats` a brány signálů, váhy predikcí, drift, ngram (trénink i vyhodnocení), SentIndex (živý i `recompute-sentindex`), značky v grafu (`/news/markers` v rozsahu; výčet `ids` vrací zprávu dál). V kontaminaci K1 taková zpráva okna jiných zpráv nekazí (měření reakce, hodinový přepočet, skript reklasifikace i karta Breaking news). Vlastní reakce se jí měří dál, jen se nečte. Minulé partice SentIndexu a `sentiment_daily` se bez výzvy vlastníka nepřepočítávají. **Retro kontaminace** (jednorázově při nasazení #2093, jen na PC): 1) `pwsh scripts/backup-postgres.ps1`; 2) nový image news-engine a API; 3) `docker compose run --rm news-engine python scripts/reclassify_news_rules.py --phase contamination --since 2026-10-17 --dry-run --out /app/data/reports/k1-2093-dryrun.txt` (měření 26. 12.: 129 012 řádků reakcí, okna přecházejí True → False); 4) totéž bez `--dry-run`; 5) druhý `--dry-run` má 0 změn. `--since` přepočítá jen reakce zpráv od toho dne a kontaminující zprávy bere z celé historie. 17. 10. je den, od kterého pravidlo mění výsledek, protože základ reakce leží nejvýš 4 dny před zprávou. Noční vyhodnocení predikcí doplní outcomes oken, která přestala být kontaminovaná (#1679). Na serveru se nezapisuje. **Měření dopadu** (jen čtení): `python scripts/measure_publication_time_2093.py --parts 12345 --changes k1.json` (heslo v `GEXLENS_PG_PASSWORD`, části 2 a 4 trvají ~7–8 min, raději po jedné). Části: shoda SQL a čisté funkce v PG, brány s pravidlem a bez, váhy, retro K1 a brány po retro K1. |
| Backfill zpráv | `python scripts/alpaca_news_backfill.py --dry-run` (změří objem), pak `--from 2024-07-28` — historie headlines z Alpaca s filtrem relevance (indexové ETF + mega caps; bez něj je ~85 % zpráv small caps bez vazby na index). |
| Oprava HTML entit v titulcích zpráv (#1500) | Alpaca do 10. 10. 2026 ukládala titulek a perex HTML-kódované (`Fed&#39;s`, `S&amp;P`), Bluesky boti píšou entity doslova. Nové řádky dekóduje collector a klíč dedupu (`normalize_title`) entity dekóduje sám, obojí přes `compute/newstext.unescape_entities`: pojmenovaná entita jen se středníkem, číselná i bez něj. Holý `&` zůstane, takže `S&P` i odkaz s `&region=US` se nezmění. Bluesky tím propustí i posty s `S&amp;P 500`, které dřív filtr klíčových slov minul. Historii srovná jednorázově `uv run python scripts/fix_news_html_entities.py` (dry-run jen čtením, URL `--db`, jinak `GEXLENS_NEWS_DATABASE_URL` / `GEXLENS_HOST_DATABASE_URL` / `GEXLENS_PG_PASSWORD`). Pak **záloha PG** a `--apply`: dekóduje `title` a `summary` u `alpaca` a `bluesky`, u Bluesky i `body`, a přepočte `dedup_hash`. Kde přepočtený hash už má jiný řádek (kopie, kterou dedup minul), zůstane starý hash a řádek se nemaže; `raw` se nemění. Je idempotentní. Spustit **hned po nasazení news-enginu s #1500, v téže pauze**. Nová verze počítá v okně dedupu hash už z dekódovaného titulku, takže restart není potřeba. Do doběhnutí skriptu se ale kopie k řádkům s entitou nezapíšou (WARNING `Kopie zprávy bez prvního doručení`). Se starší verzí news-enginu by se po skriptu restartovat musel. |
| Klíč kalendáře FF s minutou releasu (#1298) | Položka kalendáře (`kind = scheduled`) má v `dedup_hash` normalizovaný titulek a **minutu releasu v UTC** (`compute/newstext.scheduled_key`), ostatní zprávy dál titulek a den. Do 17. 11. 2026 nesl klíč jen den, takže druhá hodnota téže řady v jeden den se zahodila (dohánění po shutdownu 2025: FF uvádí dohánějící release o minutu dřív, NFP 16. 12. 2025 13:29 bez forecastu a aktuální 13:30; dva projevy FOMC denně). Rolling dedup má u kalendáře týž klíč. **Posun času** (FF po zveřejnění posune čas položky, i ve widget feedu; ~6 týdně, hlavně tentative releasy, aukce, BOJ, čínská data) nový řádek nezaloží: ve skupině řada + den UTC se položka páruje s řádkem podle FF `id`, pak podle minuty, a zbude-li jeden řádek, který ve feedu není, a jedna nová položka, je to posun 1:1 (`gexlens_news/ffcalendar`, ADR-0018 dodatek 17. 11.). **Od #1830 živý zápis řádek přesune na čas FF** (ADR-0018 dodatek 16. 12.): v jedné transakci dostane čas, `dedup_hash` a `source_uid` položky FF, `daily_uncomputable` se vrátí na NULL a smažou se reakce události a outcomes jejích predikcí (predikce zůstávají). Reakci přeměří `ReactionJob` (událost bez reakce), outcomes vyhodnocení predikcí, K1 sousedních reakcí hodinový přepočet (7 dní). Log: `Kalendář FF: <řada> posunut z <den čas> na <čas>, řádek <id> přesunut (smazáno reakcí N, outcomes M; #1830)`. Nepřesunutý posun (novou identitu už nese jiný řádek, nebo řádek mezitím změnil čas) je WARNING jednou za proces s důvodem. Hodinový refresh actual z historické stránky čas nemění, jen doplní actual spárovanému řádku: kdyby se stránka a widget na čase chvíli neshodly, dva zdroje by řádek přetahovaly a pokaždé mazaly reakci. **Historii srovná** `uv run python scripts/move_rescheduled_ff_1830.py --cache-dir <adresář> --data-dir data` (dry-run jen čtením, PG jako u skriptu #1298 níže): stáhne týdny historické stránky FF od nejstaršího řádku živého sběru, vezme posuny 1:1 starší než 8 dní (`--min-age-days`; aktuální týden drží živý zápis), spočítá K1 sousedních reakcí se starými a novými časy řádků s importance ≥ 2 a vypíše tabulku posunů. Pak **záloha PG** a `--apply`: zapíše K1 jen u oken, která přesun mění, a přesune řádky stejnou funkcí jako živý zápis. Je idempotentní; dry-run 16. 12. 2026: 120 posunů (12 High), 240 řádků reakcí, 1 496 outcomes, K1 ve 178 řádcích sousedů (174 oken uvolněno, 68 nově kontaminovaných). **Pořadí:** zastavit news-engine, záloha PG, `--apply`, spustit news-engine s #1830. První noc po opravě hlásí `Noční vyhodnocení predikcí` přes tisíc oken navíc (outcomes přesunutých releasů starších 21 dní), to je očekávané. Před #1830 zůstával řádek na původním čase, reakce a K1 se měřily od minuty, kdy nic nevyšlo. Historii srovná jednorázově `uv run python scripts/backfill_ff_scheduled_1298.py --cache-dir <adresář>` (dry-run jen čtením, URL `--db`, jinak `GEXLENS_NEWS_DATABASE_URL` / `GEXLENS_HOST_DATABASE_URL` / `GEXLENS_PG_PASSWORD`; stáhne týdny historické stránky FF à 2 s a uloží je do cache). Pak **záloha PG** a `--apply`: (1) přepočte `dedup_hash` řádků `scheduled`, (2) doplní položky historie, které v DB chybí (týmž párováním; posun 1:1 se nezapisuje, jen vypíše; dry-run 17. 11. 2026: 16 481 řádků, 172 chybějících položek, z toho 12 USD High, 103 posunů), (3) přepočte `surprise_z`. Nic nemaže ani nepřepisuje kromě `dedup_hash`. Je idempotentní. **Pořadí:** zastavit news-engine, záloha PG, `--apply`, spustit news-engine s #1298 — starší news-engine po přepočtu klíče zapisuje kalendář týdne znovu. **Návrat na starší image:** zastavit news-engine, `--revert --apply` (nejstarší řádek každé skupiny řada + den dostane denní klíč, doplněný druhý release si nechá minutu), spustit starší image. Reakce, klasifikaci a predikce doplněných řádků dopočítá běžící news-engine sám. |

## 13. Zprovoznění od nuly — IBKR účet, TWS/Gateway

Jednorázový onboarding pro nové prostředí (převzato z issue #1, kde vznikl a byl
odškrtán při prvním zprovoznění 16. 7. 2026). Bez těchto kroků se engine
nepřipojí, nebo dostane jen delayed data, která záměrně odmítá (SPEC 3.1 —
Greeks z delayed dat nejsou spolehlivé).

### 13.1 Market data subskripce (Client Portal)

1. <https://www.interactivebrokers.com> → **Log In → Portal** (IBKR login + IB Key).
2. **Settings → User Settings → Market Data Subscriptions** → Configure (ozubené kolo).
3. **North America → Futures → CME Real-Time (NP,L2)** — pokrývá ES/NQ futures
   i futures opce (FOP). Levná subskripce (~1,55 USD/měs.) prokazatelně stačí
   (ověřeno živě, ADR-0001).
4. Zkontroluj status **Non-Professional** (jinak výrazně vyšší poplatky).
5. *(Až pro SPY/SPX — sekundární scope)*: **OPRA (US Options Exchanges)**,
   pro SPX index navíc **Cboe Streaming Market Indexes**.
6. Vývoj proti **paper účtu**: Settings → Account Settings → Paper Trading
   Account → *Share real-time market data with paper account* — jinak paper
   účet subskripce nevidí.

### 13.2 TWS nebo IB Gateway (musí běžet lokálně)

Engine se připojuje socketem na lokální TWS/Gateway (z kontejneru přes
`host.docker.internal`), ne přímo na servery IBKR.

**Varianta A — stávající TWS (nejrychlejší):**
Edit → Global Configuration → API → Settings → ✅ *Enable ActiveX and Socket
Clients*, port **7496** live / **7497** paper, Trusted IPs `127.0.0.1`
(vypne potvrzovací dialog), *Read-Only API* nechat **zapnuté** — GEXLens jen
čte, nic neobchoduje.

**Varianta B — dedikovaný IB Gateway (doporučeno pro trvalý provoz, #461):**

1. Stable Windows 64-bit: <https://www.interactivebrokers.com/en/trading/ibgateway-stable.php>
2. Login obrazovka: režim **IB API** (ne IB Trader Workstation), Live/Paper,
   přihlášení s IB Key. Pozor: přihlášení se stejným username **odhlásí
   běžící TWS** (a naopak, kap. 13.3) — přepojovat mimo seanci.
3. Configure → Settings → API → Settings:
   - port nechat **4001** live / **4002** paper (nepřepisovat na 7496 — po
     #737 poběží TWS vedle Gateway a port by kolidoval);
   - **Read-Only API** zapnuté;
   - **Allow connections from localhost only** **vypnout** — engine se
     připojuje z kontejneru přes `host.docker.internal`, ne z `127.0.0.1`;
     s výchozím nastavením se nepřipojí;
   - **Trusted IPs** zkopírovat z dnešní TWS (Edit → Global Configuration →
     API → Settings) — samotná `127.0.0.1` nestačí, spojení z Dockeru přichází
     z jiné adresy a bez trusted IP Gateway vyhodí potvrzovací dialog při každém
     reconnectu. U Docker Desktop (WSL2) je to `192.168.65.254` — přesnou
     adresu ukáže log enginu (`Connect call failed ('192.168.65.254', 4001)`)
     nebo potvrzovací dialog Gateway;
   - Master API client ID nechat prázdné.
4. Configure → Settings → Lock and Exit → **Auto restart**, čas mimo seanci
   (např. 23:00).
5. Přepojit engine — obojí, jinak se po příštím vytvoření kontejneru vrátí
   starý port:
   - v aplikaci Settings → IBKR → Port `4001`, uložit (engine se přepojí bez
     restartu a pipeline založí v nejbližším cyklu, #455);
   - v `.env` `GEXLENS_IBKR_PORT=4001`, pak `docker compose up -d engine` (předtím uložit log kontejneru, kap. 12 / 13.5 — #1056)
     (restart kontejneru nestačí, env se čte při jeho vytvoření). Host v `.env`
     neměnit — compose ho přepisuje na `host.docker.internal`. News-engine
     vlastní socket k TWS nemá, nic dalšího se nepřepojuje. Pořadí je jedno,
     ale **obojí je nutné**: hodnota ze Settings (DB) `.env` přebíjí — kdo
     změní jen `.env`, uvidí connect na 4001 a o sekundu později skok zpět
     na 7496 (#992; engine to od té doby hlásí `WARNING`em při startu).
6. Ověřit: `Test-NetConnection 127.0.0.1 -Port 4001`, stavová lišta
   `connected :4001` a `● Live`; v logu enginu zkontrolovat, že chodí broker
   news pásky (`reqMktData` broad tape).

**Naměřená zátěž (2. 9. 2026, 55 min po startu, Globex před US RTH, ES+NQ,
3 × 60 s přes `Get-Process ibgateway`):**

| | TWS (4. 8.) | IB Gateway | rozdíl |
|---|---|---|---|
| CPU klid (1 jádro = 100 %) | 16 % | 19 % medián, špičky ~38 % | srovnatelné |
| RAM | 1 003–1 087 MB | 651 MB | −40 % |
| CPU při konfliktu session (error 10197) | 244 % | — | Gateway neřeší, jen druhý username (#737) |

Gateway tedy šetří paměť, ne procesor; hlavní zdroj zahřívání PC (souběh
loginů na jednom username) odstraní až druhý username. Provozní důvody
(bez GUI, auto-restart, žádné okno na ploše) platí dál.

**Denní a týdenní reautentizace (TWS i Gateway stejně):** *Auto restart*
restartuje aplikaci denně bez zadávání hesla. Týdenní cyklus IBKR začíná
každé pondělí — po víkendovém resetu serverů se auto restart sám nepřihlásí a
aplikace čeká na ruční login (potvrzení IB Key push); v logu
`Login failed = Soft token=0 received instead of expected permanent`. Není to
vlastnost Gateway, ale session na straně IBKR
([dokumentace IBKR](https://www.interactivebrokers.com/docs/tws-api/doc/tws-settings/daily-weekly-reauthentication)).
U TWS to není vidět, protože se do ní během týdne přihlašuje kvůli obchodování
tak jako tak. **V neděli po auto-restartu (nebo v pondělí ráno před seancí)
potvrdit IB Key push**, jinak engine v pondělí nasbírá díru až do přihlášení.

**Ověřeno v provozu (7. 9. 2026, #1016):** týdenní cyklus platí přesně takhle —
pondělní ruční přihlášení s IB Key bylo potřeba, zatímco denní auto restart
ve 23:00 (4. → 5. 9.) i nedělní start seance (6. 9. 22:00) proběhly bez zásahu
(bary ES 3.–7. 9. kompletně z IBKR, žádný `tasty_candle` fallback). Výpadek
z noci 3. → 4. 9. (Gateway skončila ve stavu `PRELOGON`, engine 9 h na
tastytrade) se neopakoval — byl jednorázový, ne vlastnost auto restartu.
Provozní rutina je tedy **jednou týdně, v pondělí ráno před seancí**: otevřít
okno Gateway, potvrdit IB Key push, zkontrolovat `connected :4001` (kap. 13.5).

### 13.3 Konflikt jednoho přihlášení ⚠️

IBKR povoluje jedno přihlášení na username: Gateway + TWS (či mobil s trading
permission, druhé PC) se stejným loginem současně = Gateway spadne. Řešení:
druhý user v Client Portal (Settings → Account Settings → Users & Access
Rights) — pozor, market data subskripce se platí per user. Pro start stačí
varianta A.

### 13.4 Software na PC

- **Docker Desktop** s WSL2 backendem — celý stack (PostgreSQL, api, engine,
  frontend) běží přes `docker compose up -d` (kap. 3). Bez Dockeru: Python
  3.12, Node.js ≥20, PostgreSQL 16 + `make run` (kap. 9).
- Volné místo: ~1 GB pro 14denní datové okno; WSL2 limit paměti viz
  `C:\Users\<user>\.wslconfig` (`[wsl2] memory=6GB` — pojistka proti
  nafouknutí vmmem). Od 9. 9. 2026 (#1105) navíc `autoMemoryReclaim=gradual`
  (VM vrací nevyužitou cache Windows, jinak vmmem sedí trvale na stropu)
  a `sparseVhd=true` (virtuální disk uvolňuje smazaná data); platí po
  `wsl --shutdown` nebo restartu PC.
- **Paměť procesů (#1105):** engine i news-engine logují RSS každých 10 min
  (`engine: RSS 1234 MB`) a engine ho hlásí do `/status.memory_rss_mb`
  (Settings → „Paměť enginu"). Při hledání viníka nastav
  `GEXLENS_MEMORY_TRACE=1` (tracemalloc, top-10 řádků kódu podle přírůstku;
  dražší běh, jen dočasně). Hloubka zásobníku `GEXLENS_MEMORY_TRACE_FRAMES`
  má default **1** (jen řádek alokace) — s 25 rámci engine 16./17. 9. 2026
  neběžel (RSS 1,9 → 3,8 GB za 8 min, cykly > 240 s) a news-engine držel celé
  jádro; hlubší stack jen na devu. Trace platí pro engine i news-engine, po
  měření flag z `.env` odstranit a **oba** kontejnery recreatnout. Noc 10./11. 9. 2026 ukázala, že RSS roste mimo
  Python heap (glibc drží uvolněné bloky v arénách) — hlídka proto po každém
  vzorku volá `malloc_trim(0)` a loguje, kolik MB vrátila (`malloc_trim vrátil
  N MB`, vypnutí `GEXLENS_MALLOC_TRIM=0`), a compose nastavuje
  `MALLOC_ARENA_MAX=2` pro engine i news-engine. Vyhodnocení 15. 9.: u
  news-engine to stačilo (trim vrací ~280 MB na vzorek, RSS z 3,1 GB na
  0,4–0,7 GB), engine drží ~3 GB nezávisle na trimu (~45 MB na vzorek) —
  proto hlídka od 15. 9. po každém vzorku loguje i **Arrow pool** pyarrow
  (`Arrow pool (mimalloc) alokováno N MB, max M MB; release_unused vrátil
  K MB`), volá `release_unused()` před glibc trimem a podíl hlásí do
  `/status.memory_arrow_mb`; vypnutí `GEXLENS_ARROW_RELEASE=0`. Čtení:
  velký `release_unused` = cache Arrow (partice), malý = paměť drží Python
  objekty a numpy pole. **CPU a teplota** (11. 9.
  2026, notebook i5-10300H přes 90 °C při špičkách): `.wslconfig`
  `processors=4` v sekci `[wsl2]` (VM dostane polovinu vláken, Docker buildy
  a testy nesaturují celý procesor), compose `cpus: 2.0` engine / `1.5`
  news-engine (tlumí jen nárazy, v klidu služby berou jednotky %), vitest
  `maxWorkers: 2`; testovací sady a buildy pouštět po jednom, ne paralelně ve
  více worktree. **Pozor na sekce `.wslconfig`:** `autoMemoryReclaim=gradual`
  a `sparseVhd=true` patří do `[experimental]` — v `[wsl2]` je WSL 2.7 hlásí
  „Neznámá klávesa“ a ignoruje (12. 9. 2026 se tak zjistilo, že bod B z #1105
  doteď neplatil; ověření: `wsl -d docker-desktop -e true` nesmí vypsat
  varování). Změny platí po `wsl --shutdown` (= restart stacku, jen v okně).
  Hygiena: dev stack (`compose.dev.yml`) nikdy nenechávat běžet vedle
  produkce, prohlížeč s heatmapou na jednom tabu — PC s 16 GB má po 6 GB pro
  Docker a IB Gateway málo rezervy.

**Disk Dockeru (VHDX) a úklid (#1127).** Datový disk Docker Desktopu
(`docker_data.vhdx` v Settings → Resources → Advanced → Disk image location, na tomto PC
`D:\Programy\Docker\DockerDesktopWSL\disk\`; skripty čtou cestu z nastavení Docker Desktopu,
klíč `CustomWslDistroDir` v `%APPDATA%\Docker\settings-store.json`, jinak výchozí
`%LOCALAPPDATA%\Docker\wsl`, `Find-DockerVhdx`, #1567) **jen roste**: každý build přidá vrstvy
do build cache, každý deploy rollback tag `gex-*:pre-<issue>` a každý pin revize značku `sha-*`. 12. 9. 2026 měl 71 GB (43 GB
build cache, 36 rollback tagů), build zaplnil disk D: na 0 B, containerd ve VM
spadl a Docker Desktop se nerozjel („Reset to factory defaults“ NIKDY — pgdata
je uvnitř VHDX). Proto:
- `scripts/docker-cleanup.ps1` maže jen rollback tagy `gex-*:pre-*` i `ghcr.io/kechicz/gex-*:pre-*`
  a piny `sha-*` (nechá 3 nejnovější image na jméno přes obě značky a nikdy image, ze kterého
  je kontejner, i zastavený; do #1825 rollback tagy z registru nepoznal, do #1567 piny nemazal,
  na PC jich 9. 12. 2026 leželo ~10 GB; revize jsou dál v GHCR a návrat přes pin si je stáhne),
  build cache starší 7 dnů a osiřelé image; volumes se nedotýká. Běží po
  každém úspěšném deployi (`deploy-engine-offhours.ps1` krok 5d) a týdně v
  sobotu 08:00 (Task Scheduler „GEXLens docker úklid“,
  `scripts/register-docker-cleanup-task.ps1`, log `%LOCALAPPDATA%\GEXLens\logs\docker-cleanup.log`).
  Při < 15 GB volných na disku s VHDX nebo VHDX > 40 GB pošle alert
  `disk_low` do zvonku a skončí s exit 2; když VHDX nenajde, jen to zapíše do logu (upozornění pošle kompaktace).
  Na Linux serveru (#1567) hlídá volné místo disku s datovým adresářem Dockeru (`docker info`
  DockerRootDir, `df`), VHDX ani Task Scheduler tam nejsou; spouští ho časovač systemd (kap. 14).
  Kompaktace, které chybí VHDX, pošle upozornění Noční údržba a skončí exit 1.
- Smazaná data VHDX **sám nevrátí** — místo uvolní až kompakce:
  `pwsh -File scripts/compact-docker-vhdx.ps1` **jako správce** (diskpart),
  Docker při ní 2–5 min stojí → jen při zavřeném trhu; stack naběhne sám.
  Automaticky ji spouští elevovaná úloha „GEXLens compact-vhdx“ po/st/pá 23:05
  a v sobotu 10:00 (#1277, místní čas) a `docker-cleanup.ps1` po deployi; běží jen
  nad prahem (`-IfNeeded`), při zavřeném trhu s ≥ 20 min do otevření a počká,
  až doběhne deploy / walk-forward / záloha PG a aktualizace v pauze (zámek údržby
  `%LOCALAPPDATA%\GEXLens\docker-maintenance.lock`, #1552 — drží ho i kompaktace, takže ji
  pozná hlídač Dockeru). Nanečisto: `-IfNeeded -DryRun`.
  Před zastavením si zapamatuje běžící služby projektu `gex`; když po kompaktaci Docker nenaběhne
  (volání `docker` mají časový limit) nebo některá z nich neběží, zkusí jeden restart Docker Desktopu
  a `docker start` (jen spustí existující kontejnery, nic nerecreatuje; záměrně zastavenou službu
  nechá být) a pak upozorní **mimo Docker** (#1279, `scripts/lib/OpsAlert.ps1`) na Telegram, jsou-li
  v `.env` `GEXLENS_PUSH_TELEGRAM_TOKEN` a `_CHAT_ID` (token se nevypisuje) a povolí-li to Nastavení →
  Notifikace: hlavní vypínač a přepínač **Noční údržba selhala** (`maintenance`, #1284). Nastavení si
  skript přečte z `GET /push/status` ještě **před** zastavením Dockeru (`Get-OpsAlertPolicy`, výsledek
  je v logu a v `-DryRun`); když API neodpoví, Telegram se pošle (fail-open). Upozornění je vždy
  v logu úlohy (`%LOCALAPPDATA%\GEXLens\logs\compact-vhdx.log`); okno na ploše (`msg.exe`) #1284 zrušil, takže vypnutý
  nebo nenastavený Telegram = jen log. Totéž upozornění pošle `deploy-engine-offhours.ps1` po
  rollbacku (API běží, nastavení čte až v tu chvíli).
  Chybu diskpartu pozná podle návratového kódu a VHDX odpojí. Limit úlohy je 60 min.
- Lokální build image jen nouzově a **po jedné službě** (`docker compose build engine`,
  pak `frontend`), nikdy všechny naráz, a před buildem zkontrolovat volné místo;
  standardně image dodává CI (#1139, kap. 3).

**Aktualizace WSL a Docker Desktopu, hlídač Dockeru (#1552).** Balík WSL (MSI) instaluje automatický
sken Windows Update (klient `MoUpdateOrchestrator`, služba DCat Flighting Prod — stejnou cestou jako
ovladače), ne Microsoft Store; zásada Store „Turn off Automatic Download and Install of updates“ ho proto
nezastaví. Instalace restartuje VM WSL a Docker Desktop se sám nerozjede (13. 10. 2026: výpadek
03:11–08:00 UTC). Vlastník rozhodl (13. 10., varianta V3) instalaci mimo pauzu neblokovat; místo toho:
- **„GEXLens update-offhours“** — elevovaná úloha denně 23:10 místního času (registrace jako správce
  `pwsh scripts/register-update-offhours-task.ps1`), skript `scripts/update-wsl-docker-offhours.ps1`.
  Běží jen při zavřeném trhu s ≥ 30 min do otevření (`Get-GlobexClock`) a nejvýš 20 min počká na deploy,
  walk-forward, zálohu PG a kompaktaci; pak drží zámek údržby (kompaktace a hlídač na něj čekají).
  `wsl --update`; když se verze WSL změní, `docker desktop restart` a kontrola stacku (daemon,
  `docker start` chybějících služeb, engine online a connected). Docker Desktop:
  `docker desktop update --check-only`; je-li novější verze, nejdřív záloha PG (`backup-postgres.ps1`)
  a `pg_restore --list` nad dumpem, přesné počty řádků všech tabulek (read-only),
  `docker desktop update --quiet`, čekání na novou verzi, kontrola stacku a znovu počty řádků — žádná
  tabulka nesmí zmizet ani ztratit polovinu řádků (menší pokles přepočítávaných tabulek jen do logu).
  Bez úspěšné zálohy se Docker Desktop neaktualizuje. Problém = upozornění **Noční údržba selhala**
  (`maintenance`, stejně jako kompaktace) a exit 1. Jen do logu: Docker neodpovídá už před aktualizací
  (výpadek hlásí hlídač) a engine bez spojení s IBKR víc než hodinu před otevřením (o víkendu je
  IB Gateway běžně odhlášená). Limit úlohy 120 min. Log
  `%LOCALAPPDATA%\GEXLens\logs\update-offhours.log` (mimo repo kvůli Řízenému přístupu ke složkám).
  Nanečisto `-DryRun`; přepínače `-SkipWsl` a `-SkipDockerDesktop`. Ručně bez UAC:
  `Start-ScheduledTask -TaskName 'GEXLens update-offhours'`.
- **„GEXLens docker-watchdog“** — úloha každých 5 min bez elevace a bez okna (registrace
  `pwsh -File scripts/register-docker-watchdog-task.ps1`), skript `scripts/docker-watchdog.ps1`.
  Soudí podle dvou signálů (#1813, Rozhodnuto 12. 12., 1 A): CLI (`docker info` do 20 s) a API
  produkce z hostitele (`GET :8010/status` do 10 s). CLI samo nestačí: při nedostatku paměti
  neodpoví, ač Docker běží (17. 11. 2026 pět planých restartů, #1834, #1565), a se zastaveným
  enginem odpoví, ač nic neběží (12. 11. 2026, #1813). Pravidla (`Resolve-WatchdogAction`):
  - API odpovídá → nic; když CLI přitom neodpovídá, jen řádek do logu „CLI Dockeru neodpovídá,
    API běží“, bez restartu a bez upozornění;
  - CLI odpovídá, `docker ps` ne (engine Dockeru stojí) → restart;
  - CLI i `docker ps` odpovídají, API ne (kontejnery běží, porty hostitele ne, 10. 11. 2026, #1779)
    → jen upozornění, restart by přerušil sběr;
  - CLI ani API neodpovídají → podle `docker desktop status`: `stopped` restart hned, `unknown`
    (CLI bez odpovědi) restart až na druhém průchodu (po 5 min), přechodový stav (`starting`…)
    po 10 min, `running` jen upozorní (restart jen při stavu ≠ running).

  Deploy (příkazový řádek) a kompaktace či aktualizace (zámek údržby — příkazový řádek elevovaného
  procesu neelevovaný hlídač nepřečte) se nechají být. Restart = `docker desktop restart`, čekání na
  daemon (≤ 5 min), výpis kontejnerů gex-*, které neběží (`unless-stopped` spustí Docker sám, ručně
  zastavené hlídač nespouští), a spojení enginu (≤ 5 min; jen v roli aktivní, v prohlížení ne,
  kap. 5, #1857), pak upozornění s výsledkem. Každý průchod navíc měří volné místo na systémovém
  disku (C:): pod 5 GB (`-MinFreeGB`) jedno upozornění na epizodu (při plném C: Docker Desktop
  vypne engine), stav epizody `%LOCALAPPDATA%\GEXLens\host-disk-low.json`.
  Upozornění jde jen při otevřeném trhu podle `compute/marketclock.is_market_closed`
  (Python z `.venv` repa, zná svátky CME; bez něj náhradou `Get-GlobexClock` s varováním v logu), při
  zavřeném se jen loguje (AGENTS.md „Zavřený trh = žádná upozornění“), jedno na výpadek. Nastavení
  notifikací čte z API; když API s Dockerem neodpovídá, Telegram se pošle (fail-open). Limit úlohy
  30 min, incident se ukládá před restartem. Stav výpadku `%LOCALAPPDATA%\GEXLens\docker-watchdog.json`, log
  `%LOCALAPPDATA%\GEXLens\logs\docker-watchdog.log` (zapisuje jen při výpadku, při pomalém CLI
  a na začátku a konci epizody málo místa). Nanečisto `-DryRun`.
  Před ručním zastavením Dockeru: `Disable-ScheduledTask -TaskName 'GEXLens docker-watchdog'`.
- Zbývající riziko V3: vydání WSL, které Windows Update nainstaluje dřív než úloha v pauze, shodí
  Docker kdykoli; hlídač výpadek zkrátí na ~5–10 min, mezeře v datech nezabrání. Stalo se znovu
  10. 11. 2026 (WSL 3.0.5.0, #1779): kontejnery běžely, porty hostitele neodpovídaly 14:44–17:29 UTC
  a hlídač to tehdy nepoznal (`docker info` odpovídal). Vlastník rozhodl 12. 12. (#1813, 2 a) V3
  ponechat; tento stav dnes hlídač ohlásí jako „API neodpovídá, Docker běží“.

### 13.5 Ověření a denní provoz

```powershell
Test-NetConnection 127.0.0.1 -Port 7496   # TcpTestSucceeded: True = API poslouchá (Gateway: 4001)
```

Každé pondělí ráno: potvrdit IB Key push v Gateway (týdenní reautentizace,
kap. 13.2). Každý obchodní den: TWS/Gateway běží a je přihlášený **před startem enginu**;
stavová lišta aplikace ukazuje `connected :7496` (Gateway `:4001`) a `● Live` (ne Offline).
Diagnostika problémů: kap. 12.

Restart nebo nasazení enginu: vždy `pwsh scripts/deploy-engine-offhours.ps1`
(pauza Globexu, rollback, **uložení logu před recreate** — #1056). Ruční
`docker compose up -d engine` jen s předchozím `docker logs gex-engine-1 >
data/logs/engine-<YYYYMMDD-HHMM>.log 2>&1`; jinak důkazy o předchozím běhu zmizí.

### 13.6 Úlohy hostitele — při přenosu na jiný PC nebo server

Úlohy Task Scheduleru nejsou v Dockeru ani v gitu. Jsou zaregistrované ve Windows tohoto PC a jejich akce
mají absolutní cesty ke složce repa, k `pwsh.exe` a k logům. Skripty navíc obsahují napevno některé cesty
tohoto PC (krok 2 postupu). Proto se úlohy musí **znovu zaregistrovat**, když se aplikace přenese na jiný PC,
když se přesune složka repa nebo po reinstalaci Windows. Na Linux serveru (#1094) se nahrazují jinak
(poslední sloupec tabulky). Stav k 15. 10. 2026 (`Get-ScheduledTask -TaskName 'GEXLens*'`), backup-postgres od #1566 (23. 10.), update-pc od #2006 (registrace až s prohlížením),
logy compact-vhdx, docker úklid a walk-forward mimo repo od jejich přeregistrace po #1638 (starší historie zůstává
v `data\logs\` a `data\reports\walkforward-nightly.log`):

| Úloha | K čemu | Rozvrh (místní čas) | Role stroje (#1857) | Registrace | Log | Linux server (#1094) |
|---|---|---|---|---|---|---|
| GEXLens docker-watchdog | restart zastaveného Docker Desktopu, upozornění na výpadek (#1552, kap. 13.4) | každých 5 min | obě; v prohlížení jen Docker (restart, upozornění Noční údržba), bez kontroly spojení enginu s IBKR a bez „sběr dat stojí“ | `pwsh -File scripts/register-docker-watchdog-task.ps1` | `%LOCALAPPDATA%\GEXLens\logs\docker-watchdog.log` (jen při výpadku) | `scripts/systemd/gexlens-watchdog.{service,timer}` se skriptem `scripts/server-watchdog.ps1` (#1806, kap. 14 „Hlídač serveru“): po 5 min Docker, kontejnery a stav enginu; spadlý Docker restartuje systemd, zaseknutý hlídač (`sudo` jen na `systemctl restart docker`); instaluje a zapíná `bootstrap.sh`. Server celý dole hlídá alarm Oracle |
| GEXLens update-offhours | WSL a Docker Desktop aktualizovat jen v pauze Globexu, před aktualizací Docker Desktopu záloha PG (#1552, kap. 13.4) | denně 23:10 | obě, role se nečte | **jako správce** `pwsh -File scripts/register-update-offhours-task.ps1` (cíl zálohy PG `-BackupTarget`) | `%LOCALAPPDATA%\GEXLens\logs\update-offhours.log` | ne (WSL ani Docker Desktop tam nejsou); automatické aktualizace systému nastavit tak, aby Docker nerestartovaly mimo pauzu |
| GEXLens compact-vhdx | kompaktace VHDX Docker Desktopu nad prahem (VHDX ≥ 40 GB a ≥ 10 GB k vrácení; #1127, #1277, kap. 13.4) | po, st, pá 23:05 a so 10:00 | obě, role se nečte | **jako správce** `pwsh -File scripts/register-compact-vhdx-task.ps1` | `%LOCALAPPDATA%\GEXLens\logs\compact-vhdx.log` | ne (VHDX má jen Docker Desktop) |
| GEXLens docker úklid | rollback tagy a piny `sha-*` (3 image na jméno, image kontejneru nikdy, #1825, #1567), build cache starší 7 dnů, osiřelé image; alert `disk_low` do zvonku (#1127, kap. 13.4) | so 08:00 | obě, role se nečte | `pwsh -File scripts/register-docker-cleanup-task.ps1` | `%LOCALAPPDATA%\GEXLens\logs\docker-cleanup.log` | `scripts/systemd/gexlens-docker-cleanup.{service,timer}` (so 08:00 Europe/Prague, týž skript, hlídka místa přes `df`, log `journalctl -u gexlens-docker-cleanup`); instaluje a zapíná `bootstrap.sh` (#1567) |
| GEXLens walk-forward | noční walk-forward parametrů setupů, jen report (ADR-0034, kap. 12) | po–pá 23:30 | jen aktivní; v prohlížení tichý konec (report v `data/reports/` by přepsala synchronizace) | `pwsh -File scripts/register-walkforward-task.ps1` (účet s `docker` a `uv`) | `%LOCALAPPDATA%\GEXLens\logs\walkforward-nightly.log` | `scripts/systemd/gexlens-walkforward.{service,timer}` (`OnCalendar` v Europe/Prague bez ohledu na pásmo serveru, `PATH` s `/usr/local/bin` pro `uv`; uživatele `gex` ve skupinách `docker` a `gexlens` zakládá `bootstrap.sh`, report do `data/reports` 2775 `10001:10001` píše přes skupinu `gexlens`, kap. 14 „Služba Gateway“); jednotku instaluje `bootstrap.sh`, časovač zapne až migrace F12 #1809 (Rozhodnuto 9. 12. v #1094, 2 A); role a rozvrh trhu z `.venv`, který zakládá `bootstrap.sh` (`uv sync --all-packages --no-dev --frozen`, #1850) |
| GEXLens backup-postgres (na PC odregistrovaná 9. 12. 2026, nahradila ji backup-nightly, Rozhodnuto 9. 12. v #1094) | noční záloha PostgreSQL: `backup-postgres.ps1` (dump, hlavička PGDMP, celé čtení `pg_restore`, rotace 14 dumpů v `D:\Programy\GEX\zalohy-pg`) s limitem 20 min; čeká na zámek údržby (kompaktace, aktualizace), deploy a ruční zálohu; selhání dumpu = upozornění Noční údržba, přeskočení (aplikace vypnutá, Docker neodpovídá) jen při dumpu starším 36 h (#1566) | denně 23:50 | jen aktivní; v prohlížení tichý konec ještě před hlídkou stáří dumpu (PG je kopie ze synchronizace) | `pwsh -File scripts/register-backup-postgres-task.ps1` (cíl dumpů `-Target`) | `%LOCALAPPDATA%\GEXLens\logs\backup-postgres.log` | potřeba: timer systemd s `pg_dump` a kopie mimo server (#1094) |
| GEXLens backup-nightly | noční záloha restic do repa na T7 (#1804, kap. 14 „Noční záloha restic“): čeká na zámek údržby a deploy, repo připojí jen s hotovým repem, tj. se souborem `config` (`Get-BackupRepoState`; repo je bez hesla, Rozhodnuto 6. 12. B), spustí kontejner `ops` v revizi image běžícího API; řádky `ALERT:` a selhání = upozornění Noční údržba. Jediný spouštěč bez dohánění zmeškaných nocí (Rozhodnuto 19. 11. v #1094) | denně 23:15 | rozhoduje `ops`: jen aktivní, v prohlížení stav „přeskočeno — prohlížení“ | `pwsh -File scripts/register-backup-nightly-task.ps1` | `%LOCALAPPDATA%\GEXLens\logs\backup-nightly.log` | časovač systemd se stejným `docker compose run` (F7b #1805) |
| GEXLens update-pc (od #2006; **registruje se až při prvním přechodu PC do prohlížení**, nácvik F11 #1808 nebo migrace F12 #1809, Rozhodnuto 14. 12. 2 A v #1094) | aktualizace PC na verzi serveru z požadavku `update_pc` (tlačítko v bloku Stroj F20 #1852, do té doby `POST /instance/requests`), `scripts/update-pc-to-peer.ps1`: `git pull --ff-only` hlavního checkoutu (jen `main` bez změn sledovaných souborů; změní-li pull skript nebo `scripts/lib/`, spustí se znovu); cíl = revize, kterou hlásí všechny čtyři služby v `{peer_url}/api/instance`; nejdřív stáhne image `sha-<7>` všech služeb, pak `up -d --no-deps` (postgres nikdy, tag jen po dobu volání compose, bez pinu v `.env`) a ověří image a revizi z `docker inspect`; průběh a výsledek `PUT /instance/requests/update_pc`. Neúplné nebo nejednotné revize serveru, nedostupný server, chybějící `peer_url`, pin v `.env`, checkout mimo `main` nebo se změnami a selhané stažení = `failed` s důvodem a kontejnery beze změny. Nanečisto i na aktivním PC: `pwsh -File scripts/update-pc-to-peer.ps1 -WhatIf` | každou 1 min, další běh až po doběhnutí předchozího, limit 30 min; bez otevřeného požadavku hned konec (~0,9 s CPU, měřeno 14. 12. 2026) | jen prohlížení; v roli aktivní nebo s nečitelnou rolí požadavek `failed` s důvodem, nic se nemění | `pwsh -File scripts/register-update-pc-task.ps1` (předtím `Get-ScheduledTask -TaskName 'GEXLens*'` a nastavený `peer_url`) | `%LOCALAPPDATA%\GEXLens\logs\update-pc.log` (jen s požadavkem) | ne: server je zdroj verze, nasazuje se z PC `deploy-server.ps1` (kap. 14) |

Jen na serveru běží navíc **služba Gateway** (`scripts/systemd/gexlens-gateway.{path,service,timer}`, #1850, #1976):
IB Gateway podle role stroje a přepínače „IBKR na serveru“ s nejvýš 3 pushi IB Key za kolo loginu, nedělní login
22:30 Europe/Prague, požadavek přihlášení `ibkr_login` z UI, hlídání živosti API Gateway a krok každých 5 min
(kap. 14). Na PC protějšek nemá, TWS přihlašuje vlastník. Jen na serveru je také **služba snímku**
(`scripts/systemd/gexlens-sync-snapshot.{path,service}`, F19b #2067): snímek teď do repa serveru z požadavku
`sync_snapshot` (kap. 14 „Snímek teď z požadavku“).
Úlohy hostitele na serveru běží jako `gex` a do `data/local` a `data/reports` zapisují přes skupinu `gexlens`
(gid 10001), protože kontejnery vracejí `data/` na `10001:10001` (#542).

Jednorázové úlohy `GEXLens-deploy-engine` a `GEXLens-deploy-engine-600` ze srpna 2026 (odložený deploy
přes `scripts/deploy-engine-offhours.cmd`) už proběhly a vlastník je 15. 10. 2026 smazal; nepřenášejí se. Pravidelnou zálohu PG dělá od #1566
úloha GEXLens backup-postgres; před přenosem přesto spusť `pwsh scripts/backup-postgres.ps1`, ať je dump čerstvý.
Dumpy leží na D:, stejně jako VHDX — selhání disku D: přežije jen kopie jinam (varianta B v #1566, s přenosem #1094).

**Postup na novém Windows PC** (Docker a stack podle kap. 13.4, ověření podle kap. 13.5):
1. Repo dej na konečné místo. Registrační skripty berou cesty ze svého umístění (`$PSScriptRoot`)
   a úloha si je uloží natvrdo. Po každém přesunu složky registraci zopakuj (`-Force` úlohu přepíše).
2. Cesty tohoto PC ve skriptech (#1567):
   - VHDX Docker Desktopu: kompaktace i úklid čtou cestu z nastavení Docker Desktopu (Settings → Resources
     → Advanced → Disk image location), jinak výchozí `%LOCALAPPDATA%\Docker\wsl`; nic se nenastavuje.
     Když VHDX nenajdou, kompaktace pošle upozornění Noční údržba a úklid alert `disk_low` do zvonku.
   - Cíl záloh PG `D:\Programy\GEX\zalohy-pg` (výchozí `-Target` v `backup-postgres.ps1`
     a `backup-postgres-nightly.ps1`, `-BackupTarget` v `update-wsl-docker-offhours.ps1`). Bez D: ho zadej
     při registraci úplnou cestou: `register-backup-postgres-task.ps1 -Target …`
     a `register-update-offhours-task.ps1 -BackupTarget …`. Bez zapisovatelné složky záloha selže,
     noční úloha upozorní a update-offhours Docker Desktop neaktualizuje.
   - Docker Desktop v `C:\Program Files\Docker\Docker` (kompaktace ho po sobě spouští touto cestou).
3. PowerShell 7: úloha volá `%LOCALAPPDATA%\Microsoft\WindowsApps\pwsh.exe` (alias instalace
   z Microsoft Store, přežije aktualizaci verze); když chybí, použije `pwsh` z PATH v okamžiku registrace.
   Spustitelný soubor akce Task Scheduler v PATH uživatele nehledá, proto plná cesta; skripty pak PATH
   uživatele vidí (`uv` v `~\.local\bin` stačí). Hlídač, update-offhours a backup-postgres volají pwsh přes
   `conhost.exe --headless` (bez okna).
4. `uv sync --all-packages` (na serveru ho dělá `bootstrap.sh` bez dev závislostí, #1850): hlídač Dockeru bere rozvrh trhu se svátky z Pythonu v `.venv` repa
   (bez něj náhradou `Get-GlobexClock` bez svátků, s varováním v logu). Hlídač, walk-forward a backup-postgres
   z něj čtou i roli stroje (kap. 5, #1857); bez `.venv` upozorní a běží jako na aktivním stroji.
   Update-pc roli čte také, ale bez `.venv` požadavek uzavře `failed` a nic nezmění.
   Walk-forward potřebuje `uv`.
5. Proměnné v `.env`:
   - hlídač, update-offhours, compact-vhdx a backup-postgres posílají upozornění na Telegram mimo Docker
     (`scripts/lib/OpsAlert.ps1`), když jsou `GEXLENS_PUSH_TELEGRAM_TOKEN`
     a `GEXLENS_PUSH_TELEGRAM_CHAT_ID` a v Nastavení → Notifikace je zapnutý přepínač **Noční údržba
     selhala**; když API neodpoví, pošle se i tak. Bez proměnných se jen zapíše do logu;
   - docker úklid posílá `disk_low` do zvonku přes API (`GEXLENS_API_TOKEN`), update-pc s ním
     zapisuje výsledek požadavku;
   - walk-forward čte `GEXLENS_PG_PASSWORD`.
6. Defender → **Řízený přístup ke složkám**: když je zapnutý a repo leží v chráněné složce (Dokumenty,
   Plocha), proces mimo povolené aplikace do repa nezapíše (`Could not find file`, událost 1123). Povolení
   platí pro přesnou cestu a pwsh ze Store má cestu s číslem verze
   (`C:\Program Files\WindowsApps\Microsoft.PowerShell_<verze>_x64__…\pwsh.exe`), takže každá aktualizace
   pwsh povolení zruší (19.–24. 10. 2026 tak neběžel walk-forward, kompaktace ani docker úklid, #1638).
   Store novou verzi nejdřív připraví a aktivuje ji až později (7.6.7 stažena 14. 10., blok od 19. 10.).
   Proto pwsh do repa
   nezapisuje: **všechny úlohy logují do `%LOCALAPPDATA%\GEXLens\logs`** (`Get-OpsLogDir`) a do `data\reports\`
   zapisuje jen Python walk-forwardu (report i retence `--keep-days`). Mezi povolenými aplikacemi musí být
   `uv.exe` a skutečný `python.exe` interpretu, ze kterého je `.venv` (u uv
   `%APPDATA%\uv\python\cpython-3.12.<patch>-windows-x86_64-none\python.exe`; po nové patch verzi Pythonu
   přidat i ji). Nový pwsh povolovat netřeba. Ruční skripty, které pwsh do repa píšou (např.
   `deploy-engine-offhours.ps1` do `data\logs\`, `build-manual.ps1` do `docs\manual\` (#1683),
   `init-secrets.ps1` do `.env`, `start-dev.ps1` do `data-dev\`), povolení dál potřebují, nebo je spusť
   přes bash či Windows PowerShell 5.1. Update-pc píše do repa jen přes `git pull`, proto musí být
   mezi povolenými aplikacemi `git.exe`. Kontrola registrací: `engine/tests/test_ops_task_registration.py`.
7. Bez správce zaregistruj docker-watchdog, docker úklid, walk-forward a backup-postgres (update-pc až při
   přechodu PC do prohlížení). V terminálu **jako správce**
   (Win+X → Terminál (správce)) update-offhours a compact-vhdx.
8. Úlohy běží pod účtem, který je zaregistroval, a jen když je ten účet přihlášený
   (`LogonType Interactive`). Po restartu se tedy PC musí přihlásit.
9. Rozvrh je v místním čase (`scripts/lib/LocalTrigger.ps1`, #1278) a počítá s pásmem Praha (pauza
   Globexu 23:00–24:00). Zavřený trh si ověřují compact-vhdx, update-offhours a walk-forward (#1568): v jiném
   pásmu nebo v týdnech posunu letního času (pauza 22:00–23:00 SEČ, AGENTS.md) běh přeskočí. Walk-forward
   v těch týdnech dá report jen v pátek (23:30 SEČ je už víkendová zavírka); docker úklid v sobotu bránu
   nepotřebuje. Backup-postgres bránu trhu nemá (`pg_dump` sběr nezastaví), v těch týdnech zálohuje
   v otevřeném trhu.
   Čas změníš parametrem `-At` (u compact-vhdx `-At` = sobota a `-WeekdayAt` = po, st, pá; hlídač
   `-EveryMinutes`).
10. Kontrola hned po registraci: `Start-ScheduledTask -TaskName 'GEXLens docker-watchdog'` (při běžícím
    Dockeru nic nedělá) a `Start-ScheduledTask -TaskName 'GEXLens walk-forward'` (jen report; za otevřeného trhu jen řádek
    „walk-forward se přeskakuje“ v logu, #1568) a `Start-ScheduledTask -TaskName 'GEXLens backup-postgres'` (nový dump
    v `D:\Programy\GEX\zalohy-pg`, řádek „Noční záloha PG hotová“ v `%LOCALAPPDATA%\GEXLens\logs\backup-postgres.log`).
    Za minutu `Get-ScheduledTask -TaskName 'GEXLens*' | Get-ScheduledTaskInfo`: `LastTaskResult` 0
    (267011 = ještě neběžela) a vyplněný `NextRunTime`; u walk-forwardu i nový čas změny logu (hlídač
    zapisuje log jen při výpadku). Elevované úlohy zkontroluj ráno po první pauze. Konzolový `-DryRun`
    akci úlohy neověří (cesta pwsh, přesměrování logu, Řízený přístup ke složkám), jen rozhodnutí skriptu:
    `docker-watchdog.ps1 -DryRun`, `update-wsl-docker-offhours.ps1 -DryRun`,
    `compact-docker-vhdx.ps1 -IfNeeded -DryRun`, `docker-cleanup.ps1 -WhatIf`.
11. **Starý PC**, jakmile produkce běží jinde:
    1. v terminálu **jako správce** vypni všechny úlohy
       (`Get-ScheduledTask -TaskName 'GEXLens*' | Disable-ScheduledTask`). Bez elevace zůstanou zapnuté
       compact-vhdx a update-offhours. Docker Desktop totiž znovu spustí nejen hlídač (do 5 min), ale
       i kompaktace, která ho po sobě startuje vždy;
    2. `docker compose stop`: kontejnery s `restart: unless-stopped` pak při případném startu Docker
       Desktopu nenaběhnou. Jinak by se spustil druhý engine na témž IBKR účtu;
    3. ukonči Docker Desktop a zkontroluj, že je vypnuté Settings → General → Start Docker Desktop when
       you sign in.

---

## 14. Bezpečnost a nasazení na server

Výchozí stav aplikace počítá s tím, že běží na jednom PC za NATem. Přesun na
VPS s veřejnou IP (#539) tenhle předpoklad ruší, proto proběhla prověrka #542.
Tahle kapitola je její provozní výstup.

### Tajemství

Dvě hodnoty musí být v lokálním `.env` (do repa nepatří, `.gitignore` je drží venku):

| Proměnná | K čemu |
|---|---|
| `GEXLENS_PG_PASSWORD` | Heslo k PostgreSQL. Compose bez něj **nenastartuje** — žádný slabý default už neexistuje. |
| `GEXLENS_API_TOKEN` | Sdílené tajemství pro `/internal/*` (engine i news-engine → API) a `/backup/*` (dump PG, úplná záloha a její lístek, #1801). |

Vygeneruje je `pwsh scripts/init-secrets.ps1` — skript je idempotentní, existující
hodnoty nepřepisuje a heslo rovnou přepíše i v běžícím PostgreSQL (`ALTER USER`).
To je nutné: `POSTGRES_PASSWORD` se uplatní jen při prvním `initdb`, takže na
existujícím volume by samotná změna v `.env` znamenala, že se služby k DB
nepřipojí.

Token do UI patří jen kvůli stažení záloh — vkládá se do pole **Settings →
Záloha → API token** a zůstává v localStorage prohlížeče. V image
frontendu být nesmí, ten si stáhne kdokoli.

### Síť

`compose.yml` nepublikuje nic na `0.0.0.0`. Adresu řídí `GEXLENS_BIND_ADDR`
(default `127.0.0.1`); na serveru zůstává loopback a UI zpřístupní v tailnetu
`tailscale serve` (ADR-0063 bod 9). **Nikdy `0.0.0.0`** —
Docker zapisuje publikaci do řetězce `DOCKER`, který se na Linuxu vyhodnocuje
před UFW, takže port publikovaný bez adresy je veřejný i se „zapnutým firewallem".

Prohlížeč mluví jen s nginx (`:8080`), který proxuje `/api` → `api:8000` včetně
WebSocketu. Port API i PostgreSQL zůstávají publikované na loopback jen pro
nástroje na hostiteli (zálohy, sondy) — pro provoz je potřeba nemá.

### Checklist před nasazením na VPS

1. `pwsh scripts/init-secrets.ps1` na serveru; ověřit, že `.env` má práva 600.
2. `GEXLENS_BIND_ADDR` zůstává loopback; UI v tailnetu přes `tailscale serve` (ADR-0063 bod 9).
3. `GEXLENS_ALLOWED_ORIGINS` = adresa UI, pod kterou se bude otevírat (jinak
   prohlížeč zablokuje fetch a WS handshake skončí na kontrole Origin).
4. Firewall: na veřejném rozhraní nepouštět nic, ani 22 (SSH jen přes Tailscale, ADR-0063 bod 9);
   na Oracle iptables image + prázdný ingress Security Listu, jinde UFW (`bootstrap.sh`).
   Ověřit `nmap -Pn -p-` zvenku, že žádný port (ani 22/2222/8080/8010/55432) není vidět
   (kontrolovat zvenčí, ne `ufw status` / `iptables -S` — viz past s DOCKER chainem).
5. SSH: klíče, `PasswordAuthentication no`, root login zakázaný.
6. IB Gateway: **VNC nikdy veřejně**, jen přes tunel.
7. Zálohy: za aktivním strojem podle ADR-0063 bod 7 (restic, služba `ops` #1804, na serveru
   repo z F19a #1851 a časovač s F7b #1805); do té doby `scripts/backup-postgres.ps1` (nebo cron
   s `pg_dump`) mimo server, šifrovaně — dump obsahuje celý OI archiv a historii setupů.
8. `docker compose up -d --build`, pak ověřit, že engine publikuje (`/status`
   ukazuje `engine: online`) — chybějící token se pozná tak, že UI zůstane bez
   živých dat a engine loguje chybu hned při startu.

### Linux server: IB Gateway v kontejneru a rozdíly proti PC (#1094)

Provoz na dvou strojích (PC a server Oracle Cloud ARM, vždy jeden aktivní, synchronizace
a přepnutí tlačítkem, zálohy za aktivním strojem) určuje **ADR-0063**; fáze a postup
zprovoznění serveru jsou v epice #1094 (bootstrap #1802). Co k tomu má repo dnes:

| Co | Kde | Poznámka |
|---|---|---|
| IB Gateway jako služba | `compose.server.yml` | vždy `-f compose.yml -f compose.server.yml`; image `ghcr.io/gnzsnz/ib-gateway:stable` (IBC + Xvfb), **API na `ib-gateway:4003`** (socat relay — 4001 je uvnitř kontejneru jen localhost), nic nepublikuje, VNC vypnuté |
| Username a heslo | `.env` → `IBKR_DATA_USERID`; `secrets/ibkr_password` (mimo git; práva 644 v `secrets/` s právy 700) | **druhý (datový) username** účtu (#737), nikdy hlavní — souběh s PC nebo mobilem by shodil Gateway. Do zaplacení subskripce druhého username IBKR market data nedodá (354, zpožděná engine odmítá) a server bere data z tasty fallbackem (kap. 11): dočasná odchylka od R5 a R1, konec po #1856 (ADR-0063 bod 8). Heslo zapisuje vlastník přes SSH bez ozvěny: `read -rs P; printf '%s' "$P" > secrets/ibkr_password; unset P`, pak `chmod 644` — Gateway v kontejneru čte jako uid 1000 (ne `gex`) a compose mimo Swarm `uid`/`mode` secretu ignoruje, takže s 600 skončí na Permission denied (#1803); soubor na hostiteli chrání adresář 700 |
| Založení druhého username | Client Portal hlavním uživatelem: Settings → Users & Access Rights → **+** u Users | druhý username je nový **uživatel** k obchodnímu účtu, ne nový účet a ne reset hesla. Na „Is this a secondary user for the primary account holder?“ odpovědět **Yes** (údaje převezme z účtu). Práva: User Settings — nechat Market Data a Subscriber Status (k tomu Security Question Changes, IP Restrictions), zbytek vypnout; **Trading Access → TWS zapnuté** (IB Gateway bez obchodního přístupu nepřihlásí, objednávky blokuje `READ_ONLY_API`); Funding Access a Account Settings Access vše vypnout (výchozí stav je vše zaškrtnuté; poplatky za data platí účet, právo vkladu netřeba). Pak hlavní uživatel potvrdí v Pending Items **Trader Authorization**, nový uživatel se poprvé přihlásí do Client Portalu (potvrzení e-mailu, **změna hesla** — do secretu jde až nové heslo, status Non-Professional, nic nekupovat). IBKR žádost zpracuje do dalšího pracovního dne (přijetí do 11:00 ET). IB Key pro nového uživatele: IBKR Mobile → More → Two-Factor Authentication → Add User (Android), na iPhonu z přihlašovací obrazovky IB Key Authentication → Add User. **Před prvním startem Gateway se nový uživatel jednou přihlásí do Client Portalu na webu** (push IB Key + jednorázové ověření e-mailem): do té doby push pro login Gateway nechodil vůbec, přihlášení v mobilní aplikaci nestačilo (#1803, 24. 11.). Druhým username se pak nepřihlašovat do TWS ani k obchodování v mobilu (shodí Gateway na serveru) |
| Reautentizace | `AUTO_RESTART_TIME` „04:05 PM“ v pásmu America/Chicago (tvar přesně `hh:mm AM/PM`, jinak ho IBC odmítne) (`TZ` kontejneru a `TimeZone` v `jts.ini`, který při každém `up` srovná `ib-gateway-init`; denně bez hesla a bez pushe, vždy v pauze Globexu i v týdnech posunu času, #1976), plný login v neděli 22:30 Europe/Prague dělá služba Gateway (`TWS_COLD_RESTART` prázdné: časovač IBC žije v JVM a 6. 12. v zaseklé JVM neproběhl, #1985) | IB Key push potvrzuje vlastník na telefonu. IBC se sám znovu nepřihlašuje (`RELOGIN_AFTER_TWOFA_TIMEOUT=no`, `TWOFA_TIMEOUT_ACTION=exit`, `restart: "no"`), start Gateway řídí jen služba: každý start = jeden push, bez potvrzení další nejdřív za 15 min, po 3. pushi Gateway stojí a server jede přes tasty (ADR-0063 bod 11, Rozhodnuto 10. 12. v #1094, 2 A; „Služba Gateway“ níže). Přihlášení druhého username jinde (web, mobil) odhlásí běžící Gateway: „Re-login is required“, IBC se znovu přihlásí a přijde nový push |
| Past host/port v DB | Settings UI → host `ib-gateway`, port `4003` | hodnota z DB přebíjí `.env` i compose (#446/#992); po obnově dumpu z PC tam zůstal domácí `4001`. Trvale řeší nastavení stroje mimo synchronizaci (ADR-0063 bod 3, #1847, #1848) |
| Název projektu | `compose.yml` → `name: gex` | kontejnery `gex-*` a image `gex-engine` nezávisle na názvu adresáře (`/srv/gexlens`) — deploy skript a rollback tag s nimi počítají |
| Deploy | z PC `pwsh scripts/deploy-server.ps1 [-Tag sha-<7>]` (#1807); na serveru `pwsh scripts/deploy-engine-offhours.ps1 -Server` | `deploy-server.ps1` zkontroluje tag a pauzu Globexu **před** připojením (mimo pauzu bez `-Force` se server nezmění; zavřený trh podle `Test-MarketClosed`, tedy `marketclock` se svátky CME, takže o Vánocích, Velkém pátku a Novém roce `-Force` netřeba, stejně v `deploy-engine-offhours.ps1`, #2100), pak přes `ssh` (`GEXLENS_SERVER_SSH`, negitované nastavení) `cd /srv/gexlens && git pull --ff-only && pwsh scripts/deploy-engine-offhours.ps1 -Server -Tag …`; kód návratu je kód skriptu na serveru. `-Server` přidá override; IB Gateway se nedotkne (služby s `--no-deps`). Mění-li PR jednotky, balíky nebo `bootstrap.sh`, nejdřív bootstrap (kap. 14, krok 3). Log enginu jde do `data/logs` (2775 `10001:10001` z bootstrapu, #1968); zóna Chicago se hledá jako `America/Chicago` i `Central Standard Time` |
| Walk-forward | `scripts/systemd/gexlens-walkforward.{service,timer}` | náhrada Task Scheduleru; po–pá 23:30 Europe/Prague, `Persistent=true`; instaluje `bootstrap.sh`, časovač zapne až migrace F12 #1809 (`sudo systemctl enable --now gexlens-walkforward.timer`; `.venv` zakládá `bootstrap.sh`) |
| Úklid Dockeru a hlídka místa | `scripts/systemd/gexlens-docker-cleanup.{service,timer}` | `docker-cleanup.ps1` jako `gex` v sobotu 08:00 Europe/Prague; málo místa = alert `disk_low` do zvonku a jednotka `failed`; instaluje a zapíná `bootstrap.sh` (#1567); ruční běh nanečisto `sudo -u gex pwsh -File /srv/gexlens/scripts/docker-cleanup.ps1 -WhatIf`, stav `systemctl list-timers 'gexlens-*'` |
| Gateway podle role a přepínače | `scripts/systemd/gexlens-gateway.{path,service,timer}`, `scripts/gateway-control.ps1` | viz „Služba Gateway“ níže (#1850, #1976) |
| Snímek teď z požadavku | `scripts/systemd/gexlens-sync-snapshot.{path,service}`, `scripts/sync-snapshot.ps1` | viz „Snímek teď z požadavku“ níže (F19b #2067) |
| Hlídač serveru | `scripts/systemd/gexlens-watchdog.{service,timer}`, `scripts/server-watchdog.ps1` | viz „Hlídač serveru“ níže (#1806); celý server dole hlídá alarm Oracle |
| Ostatní úlohy hostitele | kap. 13.6 | co z Task Scheduleru PC na serveru odpadá a co chybí (záloha PG #1566) |
| Přístup k UI | `tailscale serve --bg --https=443 http://127.0.0.1:8080` (nastaví `bootstrap.sh`; na PC `scripts/tailscale-serve-pc.ps1`, viz „PC v tailnetu“ níže) | `GEXLENS_BIND_ADDR` zůstává loopback, `GEXLENS_ALLOWED_ORIGINS=https://<host>.<tailnet>.ts.net` (bootstrap ho doplní do `.env`); na veřejném rozhraní nic dovnitř, SSH přes Tailscale |
| Docker × firewall | řetězec `DOCKER-USER` zahazuje vše z veřejného rozhraní do kontejnerů; Oracle v `/etc/iptables/rules.v4`, jinde v `/etc/ufw/after.rules` (`bootstrap.sh`) | druhá pojistka vedle loopback bindu; kontrola vždy `nmap` zvenčí |
| Swap | `zram-tools`, `ALGO=zstd`, `PERCENT=25` (`bootstrap.sh`) | naměřeno 5,3 GB (kap. 13.2 + `docker stats` 9. 9. 2026): Oracle A1 12 GB (~44 %), plán B 8 GB; zram kryje špičky RTH, práh pro větší plán je 85 % (brána F6, ADR-0063 bod 11) |

#### Služba Gateway (#1850, #1976, ADR-0063 body 2, 8 a 11)

IB Gateway běží jen na aktivním stroji se zapnutým přepínačem **IBKR na serveru** (nastavení stroje
`ibkr_on_server` v `data/local/instance_settings.json`, bez klíče zapnuto). Server jede na druhém username,
takže TWS na PC ani mobil neruší; v roli prohlížení by ale Gateway zbytečně držela relaci a paměť
a po každém odhlášení posílala žádost o IB Key.

| Role | Přepínač | Gateway | `gateway_state.json` |
|---|---|---|---|
| aktivní | zapnuto (i bez klíče) | běží; přihlášená se kvůli zápisu role nebo nastavení **nerestartuje** (nový login = push IB Key) | `running` / `active`, během loginu `running` / `login`, po 3 pushích `stopped` / `awaiting_login`, API neodpovídá `running` / `unresponsive` |
| aktivní | vypnuto | `docker compose stop ib-gateway`, engine jede přes tasty (degradovaný start #1153); API výpadek IBKR nehlásí a stavová lišta ukáže `IBKR: vypnuto` (#1977) | `stopped` / `ibkr_off` |
| prohlížení | cokoli | `docker compose stop ib-gateway` | `stopped` / `viewer` |

- **Spouštění:** `gexlens-gateway.path` sleduje `data/local/instance.json`, `instance_settings.json`
  a `requests/ibkr_login.json` (#1992; API je zapisuje přes přejmenování, `PathChanged=` to zachytí, adresář
  `requests/` zakládá API prvním požadavkem) a spustí `gexlens-gateway.service`
  (`scripts/gateway-control.ps1`); `gexlens-gateway.timer` ji spouští každých 5 min (`*:0/5:30`, mimo začátek
  minuty enginu; běh ~1,6 s, se sondou živosti až o 10 s déle, když API neodpovídá; Rozhodnuto 12. 12.
  v #1094, 2 A). Služba běží i po startu systému, takže **po
  rebootu a po restartu Dockeru se stav Gateway řídí souborem**: kontejner má `restart: "no"` a spustí ho jen
  služba (#1976). Změna role nebo přepínače během zásahu = další kolo (nejvýš 5).
- **Kolo loginu a limit pushů (#1976, ADR-0063 bod 11):** IBC se sám znovu nepřihlašuje, takže každý start
  Gateway = právě jeden push IB Key. Každý běh služby je jeden krok stavového automatu `Resolve-GatewayStep`
  (`scripts/lib/DockerHost.ps1`) nad `gateway_state.json`, stavem kontejneru a logem IBC od posledního startu:
  - Gateway stojí a cíl je running (první start, reboot, pád Dockeru, změna role na aktivní) → start, `login`, push 1/3;
  - v logu `IBC: Login has completed` → `active`, počítadlo 0 (z logu se nic nekopíruje, titulky oken nesou číslo účtu);
  - bez loginu se další start smí až po zavření dialogu 2FA předchozího pushe (řádek IBC `Second Factor
    Authentication; event=Closed` od posledního startu) a nejdřív 15 min po něm; když řádek nepřijde, po 25 min
    (#1995, Rozhodnuto 14. 12. v #1094, 3 A: dialog visel 11,6–17,1 min, 13. 12. ho stop po 3. pushi zastihl
    otevřený): restart (`stop` + `up -d`, nová JVM) = push 2/3, pak 3/3; krok běží každých 5 min, takže
    rozestup je 15–30 min a od 1. pushe do „čeká na přihlášení“ uplyne 45–90 min;
  - stav kola (`login`, `pushes`, `push_at`) se zapíše **před** startem Gateway: když zápis selže, služba
    Gateway nespustí (jinak by každý krok poslal znovu push 1/3);
  - po 3. pushi (také až po zavření jeho dialogu) `stop` a `awaiting_login`: server jede přes tasty, Gateway se nespustí ani po rebootu nebo zápisu role;
  - chyba Dockeru při startu počítadlo nevynuluje (stav `error` s `pushes` > 0 kolo drží).
- **Ven z „čeká na přihlášení“:** nedělní login, ručně `sudo -u gex pwsh -NoProfile -File
  /srv/gexlens/scripts/gateway-control.ps1 -Login` (push 1/3 i u přihlášené Gateway), nebo přepínač
  „IBKR na serveru“ vypnout a zapnout (Settings → IBKR na serveru, `PUT /settings/ibkr_on_server`), nebo
  požadavek `ibkr_login` (níže).
- **Požadavek přihlášení `ibkr_login` (#1992):** tlačítko „Přihlásit IBKR na serveru“ v Settings (F21b #2027,
  jen když Gateway přihlášená není; kap. 8 „Settings → IBKR na serveru“), ručně `POST /api/instance/requests`
  s `{"kind": "ibkr_login"}` a tokenem; zapíše `data/local/requests/ibkr_login.json`.
  Služba ho vyzvedne hned (`.path`, záchranou časovač) a začne nové kolo s plným loginem jako `-Login`, i u
  přihlášené Gateway a i během běžícího kola (push 1/3, předchozí push propadne; Rozhodnuto 14. 12., 4 A).
  Požadavek splní jen kolo, které začalo po něm (`push_at` = čas po `up` ≥ `requested_at`); stav kola se
  zapisuje před startem Gateway, takže druhé kolo nezačne, ani když zápis průběhu selže. Opakovaný
  požadavek během kola, které spustil požadavek, nové kolo nezačne: API vrátí ještě otevřený požadavek (#1848). Průběh a výsledek zapisuje
  služba přes `PUT /instance/requests/ibkr_login` (`requests/` patří kontejnerům a pro `gex` je jen ke čtení,
  #1850; token `GEXLENS_API_TOKEN` čte z `.env` a nevypisuje): `running` s `push IB Key n/3`, `done` po
  loginu, `failed` po 3 pushích bez potvrzení, při chybě služby a hned v roli prohlížení nebo s vypnutým
  přepínačem (Gateway se nespustí). Zápis jen při změně stavu nebo detailu.
- **Živost (#1992, nález #1985; Rozhodnuto 14. 12. v #1094, 1 A a 2 C):** stav kontejneru `running` nestačí,
  od 1. 12. byla JVM zaseklá (160–190 % CPU, žádný řádek IBC, engine 1 234× za den `TimeoutError`) a jádro
  spojení přijímá dál. U běžící Gateway mimo kolo loginu a mimo „čeká na přihlášení“ služba
  v každém kroku pošle z hostitele na IP kontejneru `:4003` úvod připojení přes TWS API (`API\0` a rozsah
  verzí jako ib_async, `Test-GatewayApi`) a čeká nejvýš 10 s na verzi serveru; bez clientId a přihlašovacích
  údajů, IBC nic nezaloguje (pokus 13. 12.: verze 178 za 8 ms). Výsledek je v řádku journalu (`API: ok`,
  `timeout`, `refused`, `closed`, `error`). Bez odpovědi stav `unresponsive` (od kdy = `changed_at`, soubor
  se beze změny nepřepisuje), odpověď ho vrátí na `active`. Po 10 min bez odpovědi (3. krok časovače po
  sobě; práh 9,5 min kryje zpoždění zápisu, krok z `.path` mezi kroky časovače tak restartuje nejdřív
  v 9,5. minutě) při otevřeném trhu restart = push 1/3 (kolo loginu s limitem, token denního restartu se smí použít)
  a Telegram; při zavřeném trhu jen stav a řádek v logu, restart v prvním kroku po otevření. Sonda, která
  neproběhla (Docker nedal IP), stav nemění. Denní restart 16:05 CT (engine odpojený ~22 s) práh přečká.
  **Jeden restart na výpadek** (Rozhodnuto 14. 12., 5 A): čas restartu kvůli živosti drží `liveness_at`
  napříč stavy (kolo loginu, přihlášení, chyba služby), dokud API neodpoví. Když neodpoví ani po něm,
  další restart nepřijde: stav `unresponsive` a jedno upozornění „restart nepomohl“ (`alerted`, při
  zavřeném trhu po otevření); cesta ven je požadavek `ibkr_login`, `-Login` nebo nedělní login.
- **Nedělní login:** v neděli 22:30–23:00 Europe/Prague restartuje přihlášenou Gateway jednou (poslední start
  před 22:30) a začne kolo 1/3; čekající Gateway spustí. Zmeškané okno (server dole) se nedohání restartem
  při otevřeném trhu; po startu serveru Gateway startuje tak jako tak.
- **Plný login:** nedělní login a `-Login` před startem smažou ve svazku nastavení soubory `autorestart`
  (`docker compose run --rm --entrypoint find ib-gateway-init … -name autorestart -delete`), jinak by IBC
  naběhl s tokenem denního restartu bez plného přihlášení (`ibcstart.sh`, „autorestart file found …
  authentication will not be required“); v logu má být „autorestart file not found: full authentication will
  be required“. Ostatní starty (reboot, pád Dockeru, další push v kole) token použít smějí: bez pushe je
  login hotový a kolo skončí.
- **Upozornění:** `awaiting_login` jde jednou na Telegram (`Send-OpsAlert`, téma IBKR spojení `ibkr_connection`),
  jen při otevřeném trhu (`Test-MarketClosed`): když Gateway zastaví o víkendu nebo v neděli před otevřením,
  odejde při prvním kroku po otevření; při zavřeném trhu jen řádek v logu (AGENTS.md). Restart kvůli
  živosti jde na Telegram vždy (nastává jen při otevřeném trhu a roli aktivní) se stejným tématem.
- **Zdroj pravdy:** roli a přepínač čte parser enginu `python -m gexlens_engine.instance gateway` z `.venv`
  repa (Rozhodnuto 10. 12. v #1094, 2 A; `.venv` zakládá `bootstrap.sh`), stav zapisuje týž modul
  (`gateway-state`). Poškozený soubor stavu stroje = Gateway se nemění, stav `error` s důvodem, jednotka `failed`.
- **Práva:** služba běží jako `gex` se skupinami `docker` a `gexlens` (doplňkové skupiny bere systemd
  při každém startu z databáze skupin). `data/local` i `data/reports` mají 2775 `10001:10001`:
  `docker/entrypoint.sh` při každém startu kontejnerů vrací vše v `data/` na `10001:10001` (#542),
  takže `gex` do nich zapisuje přes skupinu `gexlens` s gid 10001, kterou zakládá `bootstrap.sh`
  (Rozhodnuto 11. 12., A; skupina `gex` z 10. 12. po restartu kontejnerů zmizela a stav Gateway
  nešel zapsat). Kontrola: `id gex` obsahuje `gexlens`, `stat -c '%a %u:%g %n'
  /srv/gexlens/data/local /srv/gexlens/data/reports` = `2775 10001:10001` (`ls -l` ukáže skupinu
  jménem `gexlens`). Kontejnery docker socket nemají (#542).
- **Nasazení:** `bootstrap.sh` jednotky instaluje a `gexlens-gateway.path` i `gexlens-gateway.timer` zapíná
  (Rozhodnuto 10. 12., 4 A; 12. 12., 2 A); první stav zapíše `sudo systemctl start gexlens-gateway.service`.
  Změnu kontejneru Gateway (`compose.server.yml`) převezme až nový start: běžící přihlášenou Gateway služba
  nerestartuje, proto po `git pull` a bootstrapu `gateway-control.ps1 -Login` nebo požadavek `ibkr_login`
  (= push, vlastník s telefonem). Stack se na serveru nasazuje vždy
  s `--no-deps` a výčtem služeb (`up -d --no-deps engine api news-engine frontend`): samotné `up -d`
  nebo `up -d engine` by zastavenou Gateway spustilo (engine na ni má `depends_on`).
- **Kontrola:** `journalctl -u gexlens-gateway | grep -vE "ScriptBlock_Compile_Detail|Command_Health"` (řádek
  `Role …, IBKR na serveru … → Gateway …; uloženo: …; kontejner: …; akce: … → stav/důvod`; pwsh píše do
  journalu i bloky skriptu, #1987), `systemctl list-timers 'gexlens-*'`,
  `python scripts/prod.py --target server api instance` (`gateway_state`), nanečisto
  `sudo -u gex pwsh -NoProfile -File /srv/gexlens/scripts/gateway-control.ps1 -WhatIf` (nic nemění, ani Telegram).

#### Hlídač serveru (#1806; Rozhodnuto 14. 12. v #1094: 1 A, 2 A, 3 B, 4 A)

Protějšek hlídače Dockeru z PC (kap. 13.4 a 13.6). `gexlens-watchdog.timer` spouští každých 5 min
(`*:2/5:30`, mimo krok služby Gateway) `gexlens-watchdog.service`, která jako `gex` volá
`scripts/server-watchdog.ps1`. Pravidla jsou čisté funkce v `scripts/lib/DockerHost.ps1`
(`Resolve-ServerDockerAction`, `Get-ServerProblems`, `Resolve-ServerIncident`, testy
`engine/tests/test_server_watchdog_lib.py`).
- **Docker:** `docker info` do 20 s a API `GET :8010/status` do 10 s. Docker Engine je služba systemd
  s `Restart=always`, spadlý daemon tedy restartuje systemd sám. Zaseknutý daemon (neodpovídá CLI ani API
  2 průchody za sebou, #1565) restartuje hlídač `sudo -n systemctl restart docker`, nejvýš jednou za 30 min.
  Pravidlo sudo `/etc/sudoers.d/gexlens-watchdog` povoluje `gex` jen tento příkaz a zakládá ho `bootstrap.sh`
  po kontrole `visudo -c`. Kontejnery s `restart: unless-stopped` naběhnou samy. IB Gateway má `restart: "no"`,
  takže ji do 5 min spustí služba Gateway a **přijde push IB Key** (výjimka pravidla Gateway, 2 A). Sám hlídač
  na `gex-ib-gateway-1` ani na postgres nesahá. CLI bez odpovědi při živém API je jen řádek v logu (#1565).
- **Kontejnery:** `postgres`, `api`, `engine`, `news-engine` a `frontend` musí běžet. Stav `restarting`
  (smyčka restartů), `exited` nebo chybějící kontejner je výpadek. `ib-gateway` se počítá, jen když ho služba
  Gateway drží v běhu (`gateway_state.json` `state: running`). Prohlížení, vypnuté IBKR a čekání na přihlášení
  ji zastavují úmyslně (#1850). `ops` běží jen jako úloha (`docker compose run`) a hlídaný není. API, které
  neodpovídá při běžícím kontejneru `api`, je také výpadek (#1779). Pád s restartem pozná hlídač podle
  nárůstu `RestartCount` od minulého průchodu. Stav `restarting` smyčku skoro nikdy neukáže, protože
  Docker po ≥ 10 s běhu prodlevu restartu nuluje. Upozornění přijde po pádech ve dvou pětiminutových
  oknech za sebou; nový kontejner po nasazení má počet 0 a výpadkem není.
- **Stav enginu:** jen na aktivním stroji a při otevřeném trhu. Výpadek je, když engine běží, ale stav
  do API neposlal přes 3 min (`updated_at` v `/status`, engine ho posílá každou minutu).
- **Upozornění:** téma Noční údržba (`Send-OpsAlert`), text začíná „Server:“. Odejde jedno na incident,
  až po 2 průchodech za sebou, tj. do 10 min, a jen při otevřeném trhu (`Test-MarketClosed`). Při zavřeném
  trhu jen řádek v logu a problém, který trvá přes otevření, se ohlásí po otevření. Kdo dostal upozornění
  na výpadek, dostane i jeho konec, i při zavřeném trhu. Zpráva o konci není upozornění na chybějící data
  a výpadek ohlášený před zavírkou by jinak zůstal bez konce celý víkend. **Telegram ze serveru jde až s tokenem v `.env` (migrace F12 #1809,
  Rozhodnuto 14. 12. 1 A).** API serveru nemá bránu role a s tokenem by zdvojilo obchodní upozornění PC.
  Do té doby je v logu „Telegram není nastavený — upozornění jen v logu“ a jednotka skončí `failed`
  (exit 1 = potvrzený výpadek).
- **Role:** čte ji `python -m gexlens_engine.instance gateway` z `.venv` repa. V prohlížení se stav enginu
  nekontroluje a text dostane „Server je v prohlížení“. Roli, kterou nejde přečíst, hlídač hlídá jako aktivní
  a chybu uvede v textu.
- **Stav incidentu:** `/var/lib/gexlens-watchdog/state.json` (`StateDirectory`, vlastník `gex`; incident,
  počet průchodů bez Dockeru a čas posledního restartu).
- **Kontrola:** `journalctl -u gexlens-watchdog | grep -vE "ScriptBlock_Compile_Detail|Command_Health"`
  (pwsh píše do journalu i bloky skriptu, #1987), `systemctl list-timers 'gexlens-*'`
  a nanečisto `sudo -u gex pwsh -NoProfile -File /srv/gexlens/scripts/server-watchdog.ps1 -DryRun`
  (nic nerestartuje, neposílá ani neukládá).
- **Záměrné zastavení Dockeru** (ruční aktualizace v pauze, údržba): nejdřív
  `sudo systemctl stop gexlens-watchdog.timer`, po návratu `sudo systemctl start gexlens-watchdog.timer`.
  Jinak hlídač po 10 min Docker restartuje. Nasazení (`deploy-server.ps1`) hlídač nevypíná, protože
  krátký restart kontejnerů dvě kola po sobě nepřetrvá.
- **Server celý dole** (Oracle instanci zastavil, výpadek VM nebo sítě): hlídač na serveru nic nepošle.
  Zvenku proto hlídá **alarm Oracle bez cizí služby** (Rozhodnuto 14. 12. 3 B). Nastavený je od 16. 12. 2026
  (#2013), v kódu nic. Při novém účtu nebo instanci ho vlastník založí znovu v konzoli, nebo session
  přes OCI CLI s dočasným API klíčem (bod 1 v „Oracle Cloud — založení serveru“, klíč pak smazat):
  1. Notifications → Topics → téma `gexlens-server` → Create subscription: protokol Email, adresa
     vlastníka; potvrzovací e-mail odkliknout (CLI `oci ons topic create`, `oci ons subscription create`).
  2. Monitoring → Alarm Definitions → alarm `gexlens-server bez metriky CPU`: metrika `CpuUtilization`
     z `oci_computeagent` (agent Oracle Cloud Agent na serveru běží), závažnost Critical, cíl = téma
     z kroku 1. Dotaz v Advanced Mode `CpuUtilization[1m]{resourceId = "<OCID>"}.groupBy(resourceId).absent(5m)`
     a Trigger delay 10 min (CLI `oci monitoring alarm create … --pending-duration PT10M`). Výchozí doba
     nepřítomnosti je 2 h, proto `absent(5m)`. E-mail přijde asi 15 min po výpadku, i když instanci zastaví Oracle.
  3. Pravidlo Events na akce instance (zastavení, start, reset) **na účtu Always Free založit nejde**: limit
     `rule-count` je 0 (`oci limits value list --compartment-id <tenancy> --service-name events`, ověřeno
     16. 12. 2026). Zastavení instance zachytí alarm z kroku 2. O navýšení limitu se nežádá, účet zůstává
     Always Free.
  4. Doručení e-mailu ověří zkušební zpráva (Notifications → téma → Publish Message, CLI
     `oci ons message publish`). Stav alarmu ukazuje Alarm Definitions (CLI
     `oci monitoring alarm-status list-alarms-status`). Vypnutí VM kvůli zkoušce jen s výslovným svolením vlastníka.
  Na nečinnost Always Free (prohlížení ≥ 5 dní a paměť < 20 %) upozorní hlídač až s F9b #2011.

#### PC v tailnetu (#1850)

Když je aktivní PC, otevře se jeho UI z mobilu přes `https://<stroj>.<tailnet>.ts.net` a server přes tuto
adresu čte stav PC (pojistka dvou aktivních, F11 #1808). Agenta PC nepotřebuje, TWS přihlašuje vlastník.

1. **Krok vlastníka (jednou):** Tailscale na PC přihlášený (`tailscale up`); v admin konzoli tailnetu
   zapnuté MagicDNS a HTTPS Certificates (už platí pro server).
2. `pwsh -NoProfile -File scripts/tailscale-serve-pc.ps1` (nanečisto `-WhatIf`): idempotentně
   `tailscale serve --bg --https=443 http://127.0.0.1:8080`; `tailscale.exe` hledá v PATH, pak vedle
   služby Tailscale (instalace mimo Program Files). Je to `serve`, ne `funnel`: nic mimo tailnet, porty PC
   na veřejné síti se nemění.
3. `GEXLENS_ALLOWED_ORIGINS` na PC netřeba: `tailscale serve` předá Host stránky, nginx ho pošle API
   a kontrola `Origin` u WebSocketu (#542) projde jako same-origin. Ověřeno 10. 12. 2026 (#1850):
   `/api/ws/live` přes ts.net adresu s vlastním Origin 101, s cizím 403.
4. **Kontejner na PC → server přes tailnet** (podmínka #1851): z kontejneru na PC musí projít
   `GET https://<server>.<tailnet>.ts.net/api/instance` a spojení na SSH (22) a sftp restic (2222)
   serveru (banner `SSH-2.0-…`). Ověření z image API (jen standardní knihovna), v Git Bash:
   ```bash
   docker run --rm --entrypoint python ghcr.io/kechicz/gex-python:latest -c "import socket, sys, urllib.request as u; h = sys.argv[1]; print(u.urlopen(f'https://{h}/api/instance', timeout=10).status); [print(p, socket.create_connection((h, p), 5).recv(64)) for p in (22, 2222)]" <server>.<tailnet>.ts.net
   ```
   Výsledek naživo je v #1850.

#### Naměřeno při prvním startu na serveru (24. 11. 2026, #1803)

Co IBKR dodá na druhém username **bez subskripce** (otevřený trh, Gateway arm64, ES + NQ):

| Co | Výsledek |
|---|---|
| Login přes IBC, API `ib-gateway:4003`, režim jen pro čtení | ✅ — ib_async po připojení žádá objednávky a dostane warning 321 (#1881) |
| Contract details front future (ESZ6, NQZ6) | ✅ |
| Discovery opčního řetězu | ✅ zapíše `data/derived/discovery_cache.json` — podmínka migrace přes roll (#1809) |
| Zprávy brokera | ✅ BRFG a DJNL (BRFUPDN a DJ bez tape kontraktu, #734) |
| Kotace FUT a FOP | ❌ 354 u každého požadavku (~320–640 za minutu při sweepu), 5s bary 420 „No market data permissions for CME FUT“, u FOP navíc 10090 |
| OI | ❌ archiv OI z IBKR 0 % pokrytí; OI na serveru je z tasty Summary (#664, #828) |
| Zpožděná data | engine je nežádá; v particích jsou jen data z tasty |

- Hlídač shluku 354 (#417) upozorní nejvýš jednou za 15 minut (práh 5× za 60 s,
  `GEXLENS_SUBSCRIPTION_ERROR_COOLDOWN_S` 900). Telegram na serveru není, upozornění končí ve zvonku UI.
- **Zátěž** (tasty jako fallback, IBKR bez subskripce, 10:45 SEČ mimo RTH): paměť hostitele
  1,95 GB z 11,9 GB (16,4 %; bez dat 12,6 %, Oracle konzole 12,5 % — cache nepočítá), CPU hostitele
  19 % ze 2 OCPU (průměr za 2 min). Gateway ~25 % jednoho jádra v průměru, okamžitě ve sweepu
  až ~92 % (`docker stats`), engine ~7 %, news-engine ~3 %, Postgres ~2 %. Role prohlížení
  (postgres, api, frontend, prázdná DB): 7,0 % paměti.
- **Halda Gateway:** RSS ~510 MB při `JAVA_HEAP_SIZE` 768 — stačí **bez subskripce** (sweep
  naprázdno); s market daty ji přeměří #1856. **Limity `cpus:`** z `compose.yml`: engine 2.0 na
  2 OCPU neomezuje, news-engine 1.5 strop 75 % hostitele (naměřeno ~3 %); `ib-gateway` limit nemá.
  Beze změny do kroku B #1803 (RTH na tasty) a #1856 (IBKR se subskripcí) — jedno 2min měření
  mimo RTH na rozhodnutí nestačí. Krok B je níže a nic z toho neměnil.
- **Pasti prvního startu** (řeší `compose.server.yml`): svazek nastavení patří rootovi a Gateway
  (uid 1000) padá na `jts.ini: Permission denied` → jednorázová služba `ib-gateway-init`;
  prázdné `EXISTING_SESSION_DETECTED_ACTION` = ruční volba → `primary`.

#### Seance RTH na tasty (30. 11. 2026, krok B #1803)

Brána F6 (ADR-0063 bod 11) na jedné celé seanci RTH (390 minut). Server bral data z tasty,
IB Gateway běžel na druhém username bez subskripce a `feed_comparison` byl vypnutý (#1902).
PC zůstalo beze změny, obě relace tasty běžely souběžně a KPI tasty na PC se nezhoršily.

| Brána | Naměřeno | Práh |
|---|---|---|
| cyklus celého řetězce (konec posledního cyklu po štítku minuty) | p50 19 s · p95 32,6 s · max 46 s | ≤ 90 s ✅ |
| přetažené / ztracené minuty ES a NQ | 0 / 0 (390/390 cyklů) | 0 ✅ |
| CPU hostitele, konzole Oracle (P95 po hodinách) | 33–80 % | ≤ 85 % ✅ |
| RAM hostitele | 36–43 % (max 5,15 GB z 11,9 GB), swap 0 | ≤ 85 % ✅ |
| IB Gateway | bez restartu a pádu | ✅ |

- **Služby** (`docker stats`, p50 · p95 · max):
  - engine: CPU 12 · 19 · 46 % jádra, RAM max 1,6 GiB;
  - ib-gateway: CPU 2 · 104 · 172 %, špičky ze záplavy 354 při sweepu; RAM 1,25 GiB bez růstu;
  - news-engine: CPU p95 21 %, max 102 %; RAM 0,36 GiB;
  - api: RAM 1,1 GiB; postgres: 0,25 GiB;
  - steal ≤ 1,9 %.
- **Rezerva CPU je 5 p. b.** Oracle počítá P95 z kratších vzorků než minutový průměr
  z `/proc/stat` (ten má p95 46,6 %). Rezerva platí bez market dat IBKR; sweep přes IBKR se
  subskripcí přeměří #1856 stejným skriptem.
- **`JAVA_HEAP_SIZE` 768 a limity `cpus:` beze změny.** Halda stačí (RSS stabilní, žádné OOM).
  Souboj o CPU data neukazují (0 přetažených minut, steal ≤ 1,9 %). Zátěž se změní se
  subskripcí (#1856).
- **Kvalita dat téže seance, server (tasty) × PC (IBKR)** (detail v #1803):
  - 0 chybějících minut na obou strojích;
  - spot shodný, GEX po strikech s korelací 0,999;
  - OI shodné v 99,7–100 % řádků, zdi shodné v 85–98 % minut;
  - zero gamma shodná v mediánu, ale p95 rozdílu je 31 b u ES a 92 b u NQ, protože flip je
    citlivý na plochý profil gammy;
  - bez subskripce serveru chybí kotace, denní kumulativní objem, greeks a archiv OI z IBKR.
- **Měření znovu:**
  - `scripts/server/measure-rth.sh` zapisuje po minutě CPU z `/proc/stat`, `free`, zram,
    `/status` a `docker stats` a průběžně čte log enginu a Gateway. Spuštění přes
    `systemd-run` je v hlavičce skriptu, výstup jde do `~/rth-<den>-*` uživatele `gex`.
    Délku cyklu a přetažené minuty počítej z řádků „Cyklus …“ v logu enginu. Vzorek
    `/status` jednou za minutu slouží jen ke kontrole.
  - Porovnání s PC (jen čtení z API obou strojů, server přes `GEXLENS_SERVER_SSH`, kap. 14
    „Claude Code a server“): `uv run python scripts/compare_server_pc_1803.py --date <den>`.
- **Cílový stav** (Rozhodnuto 1. 12. v #1094, dodatek ADR-0063 připraví F15 #1847): server bude
  jediný sběr a zapisovatel a PC jen prohlížení. Migrace #1809 proběhne až po zaplacení
  subskripce druhého username a splnění brány #1856. Do té doby sbírá PC z IBKR jako dnes
  a server běží jako test bez Telegramu.

### Oracle Cloud — založení serveru (#1802)

Server je **Always Free bez PAYG** (`VM.Standard.A1.Flex` 2 OCPU / 12 GB, Ubuntu 24.04 aarch64,
boot volume 200 GB, home region Frankfurt). Běží-li ještě Free Trial, zakládají se jen zdroje
označené *Always Free-eligible*: při konci trialu Oracle vypne A1 instance nad limit a placené
zdroje z kreditu smaže. Odhad ceny v konzoli Always Free nezapočítává (ukáže cenu i za 200 GB boot).
Kroky v konzoli a přihlášení dělá vlastník; hesla ani klíče nejdou do chatu, issue ani repa
(OCID a adresy jen do `~/.oci/` a negitovaného `CLAUDE.local.md`).

1. **API klíč (vlastník):** profil vpravo nahoře → *User settings* → *Tokens and keys* →
   *API keys* → *Add API key* → *Generate API key pair* → *Download private key* → *Add*.
   Soukromý klíč přesunout do `~/.oci/oci_api_key.pem` a do správce hesel, z okna
   *Configuration file preview* zkopírovat blok `[DEFAULT]` do `~/.oci/config` s řádkem
   `key_file=~/.oci/oci_api_key.pem`. Na Windows práva jen pro uživatele:
   `icacls <soubor> /inheritance:r /grant:r "<uživatel>:F"` (`oci setup repair-file-permissions`
   z Git Bash selže, viz bod 2). OCI CLI bez admin práv: `uv tool install oci-cli`.
2. **VM:** konzole u A1 často hlásí „Out of capacity“ ve všech AD (20. 11. 2026 AD-1 až AD-3).
   Založení pak opakuje `scripts/server/oci-launch-retry.sh` (Git Bash na PC):
   - idempotentně založí VCN `gex-vcn` (10.0.0.0/16), internet gateway, route 0.0.0.0/0,
     veřejnou podsíť `gex-subnet` a ve výchozím security listu nechá jen **TCP 22 z adresy PC /32**
     (bez ICMP 3/4 pro Path MTU Discovery, Rozhodnuto 20. 11.; zasekávají-li se spojení, přidat
     pravidlo ICMP typ 3 kód 4, žádný port neotevírá);
   - před každým pokusem jedním vyhledáváním v celé tenancy ověří, že tam není jiná instance,
     boot ani block volume (jinak skončí chybou, Always Free by se překročil);
   - pokus po 60 s přes AD dokola, „Out of host capacity“ = další AD, 429 = pauza 5 min,
     výpadek spojení = další pokus, jiná chyba = konec; jedno volání OCI CLI stojí na PC
     ~2,4 s CPU, proto 2 volání na pokus;
   - log s časem pokusu `~/.oci/oci-launch-retry.log`, na konci veřejná IPv4; další spuštění
     s existující VM jen vypíše IP a síť nemění. Proměnné prostředí jsou v hlavičce skriptu.

   Na pozadí (přežije zavření terminálu), zastavení přes PID v `~/.oci/oci-launch-retry.log.lock/pid`:
   ```powershell
   Start-Process 'C:\Program Files\Git\bin\bash.exe' -WindowStyle Hidden -ArgumentList `
     "-l -c `"'/d/<repo>/scripts/server/oci-launch-retry.sh' >> ~/.oci/oci-launch-retry.out 2>&1`""
   ```
   Past na Windows: OCI CLI kontroluje práva klíče přes `powershell.exe` 5.1 a zděděný
   `PSModulePath` z PowerShellu 7 mu rozbije `Get-Acl`; skript ho proto na Windows ruší.
3. **Bootstrap** `scripts/server/bootstrap.sh` (idempotentní, amd64 i arm64, druhý běh hlásí
   `Hotovo: změn 0`): první běh přes dočasné veřejné SSH. Skript běží jako systemd jednotka
   na serveru, takže přežije výpadek spojení nebo ukončení klienta na PC (`--wait` jen čeká na
   konec); výstup jde do `/var/log/gex-bootstrap.log`, na konci souhrn změn a řádky `ZBÝVÁ:`.
   ```bash
   ssh ubuntu@<IP> uname -m        # aarch64
   scp scripts/server/bootstrap.sh ubuntu@<IP>:bootstrap.sh
   ssh ubuntu@<IP> sudo systemd-run --wait --collect --unit=gex-bootstrap \
     -p StandardOutput=append:/var/log/gex-bootstrap.log -p StandardError=inherit \
     /bin/bash /home/ubuntu/bootstrap.sh
   ssh ubuntu@<IP> sudo tail -n 8 /var/log/gex-bootstrap.log
   ```
   Další běhy stejně, se skriptem z klonu `/srv/gexlens/scripts/server/bootstrap.sh` (po
   `git pull` uživatelem `gex`); parametry (`--close-public-ssh`) za cestu skriptu, proměnné
   prostředí přes `-E NAZEV=hodnota`. První běh trvá ~20 min (`apt full-upgrade`, Docker),
   po něm `sudo reboot` kvůli jádru (bootstrap to hlásí v `ZBÝVÁ:`).
   Co skript nastaví, je v jeho hlavičce (Docker z oficiálního repa, Tailscale, firewall,
   zram, unattended-upgrades bez rebootu a bez Dockeru, PowerShell 7 a uv se sha256, uživatel
   `gex` ve skupinách `docker` a `gexlens` (gid 10001 = uživatel kontejnerů, #542), `/srv/gexlens`
   s `data/local`, `data/reports` a `data/logs` 2775 `10001:10001` a `data/local/versions` 755,
   `data/local/instance.json` s rolí prohlížení,
   jednotky systemd ze `scripts/systemd/` se zapnutým úklidem Dockeru, #1567).
   Po změně jednotek v repu (po `git pull`) se na server dostanou dalším během bootstrapu v pauze Globexu.
   Tajemství nezakládá: `.env` (600) a `secrets/` (700) zůstanou prázdné.
4. **Tailscale (vlastník):** Tailscale na PC a mobilu, na serveru
   `sudo tailscale up --ssh --hostname=gex-server` a odkaz z výpisu otevřít v prohlížeči
   přihlášeném do tailnetu (*Connect*). V admin konzoli Tailscale:
   - *DNS*: *MagicDNS* zapnuté, *HTTPS Certificates* → *Enable*;
   - *Machines* → `gex-server` → ⋯ → *Disable key expiry* (jinak po 180 dnech odhlášení a server
     bez veřejného SSH nedostupný);
   - *Access controls* → *Tailscale SSH*: pravidlo `autogroup:member` → `autogroup:self`, uživatelé
     jen `autogroup:nonroot`, akce **`accept`** (Rozhodnuto 20. 11.; výchozí `check` chce každých
     12 h ověření v prohlížeči a neinteraktivní SSH ze session by stálo).

   Pak bootstrap znovu (bod 3): doplní Tailscale SSH, `tailscale serve` a `GEXLENS_ALLOWED_ORIGINS`.
   První požadavek na `https://gex-server.<tailnet>.ts.net` trvá ~15 s (vydání certifikátu).
5. **Zavření veřejného SSH** (Rozhodnuto 19. 11., před vložením tajemství), až `ssh ubuntu@gex-server`
   i `ssh gex@gex-server` přes Tailscale fungují z PC:
   - bootstrap s `--close-public-ssh` (bod 3, přes `ssh ubuntu@gex-server`)
     odebere dočasný klíč PC (komentář `gex-pc`) z `authorized_keys` a pravidlo 22 z iptables;
   - v konzoli Oracle smazat ingress 22 (*Networking* → *Virtual cloud networks* → `gex-vcn` →
     *Security* → *Default Security List* → *Security rules* → *Delete*), nebo dokud platí API
     klíč `oci network security-list update --security-list-id <id> --ingress-security-rules '[]' --force`
     (egress zůstane);
   - na PC smazat `~/.ssh/id_ed25519` a `id_ed25519.pub`, v konzoli smazat API klíč
     (*Tokens and keys* → ⋮ → *Delete*) a `~/.oci/oci_api_key.pem`;
   - `nmap -Pn -p- <veřejná IP>` z jiné sítě (mobilní hotspot): 0 otevřených TCP portů (bez `-p-`
     jen top 1000, sshd ale poslouchá i na 2222). Bez `nmap` stačí TCP connect na všech 65 535
     portů z PC (20. 11. 2026: 0 otevřených, všechny zahozené už Security Listem).
6. **Uživatel `restic`** (sftp z PC pro synchronizaci a kopii záloh, #1805, #1851): na adrese
   tailnetu obsluhuje port 22 Tailscale SSH a `sshd_config` tam neplatí, proto má restic vlastní
   **port 2222** v OpenSSH: `ForceCommand internal-sftp`, chroot `/srv/restic` (repo
   `/srv/restic/repo`), bez shellu a bez skupiny `docker`, jen klíč. Veřejné rozhraní port
   nepustí, v tailnetu projde. Klíč PC: bootstrap s `GEX_RESTIC_PUBKEY='<veřejný klíč>'`;
   repo z PC `sftp://restic@gex-server:2222//repo`. Restic je ve skupině `gexlens` (gid 10001)
   a repo má 2770 `restic:gexlens`, protože do něj zapisuje i `ops` serveru (F19a #1851,
   níže „Repo serveru a sftp z PC“).
7. **Ověření** (po bodech 3–6, přes `ssh gex@gex-server`):
   - `docker run --rm hello-world` vypíše `(arm64v8)`; `cat /srv/gexlens/data/local/instance.json`
     má `"role": "viewer"`;
   - UI bez stacku: `docker run -d --rm --name gex-test-nginx -p 127.0.0.1:8080:80 nginx:alpine`,
     `https://gex-server.<tailnet>.ts.net` z PC i mobilu ukáže stránku nginx, pak
     `docker rm -f gex-test-nginx`;
   - restic: s klíčem z `GEX_RESTIC_PUBKEY` projde `sftp -P 2222 restic@gex-server` a `put`
     do `/repo`; zápis do `/`, `ls /etc`, `ssh -p 2222 restic@gex-server` (shell) a `-W`
     (přeposlání portu) skončí odmítnutím.

**Aktualizace Dockeru** (jen ručně v pauze Globexu, restart daemonu = výpadek sběru): bootstrap
drží balíky Dockeru přes `apt-mark hold`, takže je nezmění ani `apt full-upgrade`, ani
unattended-upgrades. Postup: `sudo apt-mark unhold docker-ce docker-ce-cli docker-ce-rootless-extras
docker-buildx-plugin docker-compose-plugin containerd.io`, `sudo apt-get install --only-upgrade`
týchž balíků, pak bootstrap (hold vrátí).

**Plán B (jiný poskytovatel):** stejný `bootstrap.sh` na čistém Ubuntu 24.04. Bez image Oracle
skript použije UFW (nic dovnitř kromě `tailscale0`, `DOCKER-USER` v `/etc/ufw/after.rules`);
první běh přes veřejné SSH potřebuje `GEX_SSH_CIDR=<IP PC>/32`, jinak by zapnutí UFW SSH
zavřelo. Poskytovatel bez cloudového firewallu (netcup) má jen UFW, proto `nmap` zvenku vždy.
Větev UFW zatím na serveru neběžela (ověřená jen `shellcheck` v CI).

### Claude Code a server (#1854)

Session na PC pracuje se serverem **jen ke čtení** a jen přes tailnet; zápisy, restarty
a nasazení platí stejně jako na PC (AGENTS.md „Prostředí a porty“). Který stroj je produkce,
říká AGENTS.md: do migrace #1809 PC, i když `GET /instance` serveru vrací `role: "active"`
(test s epochou 2 od ověření F21a #1853 17. 12., Rozhodnuto 2. 12. v #1094).

Adresy patří do negitovaného `CLAUDE.local.md` v kořeni repa (Claude Code ho načte sám, jiný
nástroj potřebuje svůj lokální soubor). Repo je veřejné: adresy, jméno tailnetu ani IP do gitu
a issues nepatří. Šablonu doplní vlastník:

```markdown
# GEXLens — lokální specifika tohoto PC (negitované)
- Server: `ssh gex@<hostname>` (čtení, docker), správa `ssh ubuntu@<hostname>`, repo `/srv/gexlens`.
- Server UI: `https://<hostname>.<tailnet>.ts.net`, API pod `/api/` (např. `/api/status`).
- PC: UI `http://127.0.0.1:8080`, API `http://127.0.0.1:8010`.
- Restic repo serveru: `sftp://restic@<hostname>:2222//repo`.
```

**Cílová instance (#1858, Rozhodnuto 8. 12. v #1094):** produkci PC i serveru čte jeden příkaz
`scripts/prod.py --target pc|server`, výchozí je `pc`. Na PC jde přímo (API `127.0.0.1:8010`,
místní docker), na server přes `ssh` na jeho loopback: API, docker i PG jednou cestou, bez
hesla PG serveru na PC. SSH cíl serveru je jen v proměnné **`GEXLENS_SERVER_SSH`**
(`gex@<hostname>`). Pro Claude Code ji drží negitovaný `.claude/settings.local.json`:
`{"env": {"GEXLENS_SERVER_SSH": "gex@<hostname>"}}`. V PowerShellu mimo Claude Code ji nastav
`setx GEXLENS_SERVER_SSH gex@<hostname>`. Bez proměnné skončí `--target server` chybou s návodem,
nic se nehádá. Pomocníka importuje i `compare_server_pc_1803.py` (`from prod import api_get`).

Příkazy jsou pro Git Bash (nástroj Bash v Claude Code). Git Bash přepíše argument začínající `/`
na cestu Windows, proto se cesta API píše bez úvodního lomítka (`api status`). Cestu přepsanou
na `C:/…` příkaz odmítne. Ruční `ssh "…"` má v PowerShellu jiné uvozovky.

| Co | Příkaz ze session na PC (Git Bash, z kořene repa) |
|---|---|
| Role a revize stroje | `python scripts/prod.py --target server api instance` → `role`, `epoch`, `versions` |
| Stav enginu a feedů, záloha | `python scripts/prod.py --target server api status`, `… api backup/status` |
| Co běží | `python scripts/prod.py --target server revize`: běžící služby projektu `gex` bez one-off kontejnerů, image, revize (`org.opencontainers.image.revision`), stav, start, počet restartů |
| Logy služby | `python scripts/prod.py --target server logy engine --since 15m --tail 50` (`engine`, `api`, `news-engine`, …; stderr kontejneru je ve výstupu) |
| Dotaz do PG | `python scripts/prod.py --target server psql "select …"`, celé spojení jen pro čtení |
| Snímek UI | ve `frontend/` (jednou `npm ci` a `npx playwright install chromium`): `npx playwright screenshot --viewport-size=1600,900 --wait-for-timeout=8000 https://<host>.<tailnet>.ts.net/ <soubor mimo repo>.png` |

Bez `--target` míří každý řádek tabulky na PC. `prod.py` potřebuje jen standardní knihovnu,
stačí libovolný Python ≥ 3.11 (`python` v Git Bash). `compare_server_pc_1803.py` potřebuje
balíčky repa, takže jde přes `uv run`. Chyba spojení nebo dotazu skončí kódem 1 a hláškou
na stderr.

**Které skripty míří kam** (Rozhodnuto 8. 12. 3 A v #1094, inventura 46 skriptů v PR #1969):
vzdálený cíl má jen `prod.py` a `compare_server_pc_1803.py` přes něj (jen čtení), `deploy-server.ps1`
(#1807, nasazení na server přes týž `GEXLENS_SERVER_SSH`, jen v pauze po dotazu vlastníka) a úloha
`update-pc-to-peer.ps1` (#2006, jen čte `/api/instance` serveru přes `peer_url`, kap. 13.6). Ostatní skripty
v `scripts/` pracují se strojem, na kterém běží: úlohy hostitele, deploy (`-Server` vybírá
compose serveru při běhu na serveru) a `scripts/server/`. Měření a přepočty nad PG `:55432`
a `data/` běží jen na PC. Hlavička skriptu to neopakuje.

- `ssh` jde bez hesla a bez dotazu: Tailscale SSH s pravidlem `accept`. `prod.py` volá
  `ssh -o BatchMode=yes`, ověřeno 8. 12.: API ~1 s, `psql` ~0,6 s.
- `PGOPTIONS` drží celé spojení jen pro čtení: zápis skončí chybou `cannot execute … in
  a read-only transaction`. Platí i pro dotaz do PG na PC (`gex-postgres-1` přes `docker exec`).
- `docker compose config` se nevypisuje ani na serveru (rozvine `.env`). Mounty se čtou přes
  `--format json` a `jq` jen na `.services.<služba>.volumes`.
- Testovací sada, build ani `docker compose pull` mimo nasazení se na serveru nepouští. Testy a měření
  nad reálnými daty patří na PC. Data serveru na PC přenese až „Stáhnout data ze serveru“ (#1851).

### Formát balíčku úplné zálohy (#1799)

`gexlens-zaloha-<RRRR-MM-DD_HHMM>-<sha7>.tar` (čas UTC, `sha7` revize image, u lokálního
buildu `dev`): nekomprimovaný tar ve formátu PAX, který přečte `tar.exe` ve Windows i GNU tar.
Členy v pořadí:

| Člen | Obsah |
|---|---|
| `RESTORE.md` | Návod k obnově česky (šablona `api/src/gexlens_api/restore_template.md`) s hodnotami z manifestu a seznamem tajemství k doplnění |
| `config/env.template` | Klíče `.env` z prostředí API (`env_file: .env`) s hodnotami. Tajemství mají prázdnou hodnotu, klíče nastavované compose (`*_DATABASE_URL`, `*_DATA_DIR`, `*_API_BASE`, `GEXLENS_IBKR_HOST`) jsou jen komentář |
| `config/secret-keys.txt` | Jen jména tajemství, která jsou na zdroji nastavená; hodnoty patří do správce hesel (Rozhodnuto 12. 11. v #1094) |
| `postgres/gexlens.dump` | `pg_dump -Fc --no-owner --no-privileges` celé databáze |
| `data/…` | Datový adresář (kap. 6) |
| `manifest.json` | **Poslední člen**. sha256 se počítá během streamu, takže se data čtou jen jednou. Hash má pevnou délku, a tak je velikost manifestu známá předem |

`manifest.json`: `format` (`gexlens-zaloha`), `format_version` (1), `mode` (`full` | `meta`),
`created_utc`, `source_host`, `image_sha`, `image_tag`, `pg_server_version`, `market_open`,
`live_window_hours` (24), `live_note`, `day_ranges` (rozsah dní podle data v názvu souboru
po adresářích první úrovně `data/`), `files` (`path`, `size`, `sha256`, `live`). V režimu
`meta` manifest vyjmenovává i soubory `data/` s hashem v okamžiku zálohy. Restic je ale
zálohuje až potom, takže soubor s `live: true` se mezitím může změnit; obnova (#1800) bere
nesoulad u nich jako upozornění, ne jako chybu.

- **Klasifikace klíčů:** jediná konstanta `full_backup.ENV_KEY_KINDS` zařazuje každý klíč
  `.env.example`, i zakomentovaný, jako tajemství, konfiguraci, nebo klíč nastavovaný compose.
  Test shodí nový klíč bez zařazení i zařazení klíče, který z `.env.example` zmizel. Klíč
  v prostředí, který v konstantě není, se bere jako tajemství a jeho hodnota se vynechá.
  Jako tajemství se kromě hesel a tokenů vedou i osobní údaje (`IBKR_DATA_USERID`,
  `GEXLENS_NEWS_UA_CONTACT`, `GEXLENS_PUSH_TELEGRAM_CHAT_ID`).
- **Jméno stroje** (`source_host`) je hostname kontejneru API: na PC `${COMPUTERNAME}`
  (`compose.yml`), na serveru `${GEX_HOSTNAME:-gex-server}` (`compose.server.yml`, táž proměnná jako v `bootstrap.sh`). Služba `ops`
  (F7a #1804) má v obou souborech totéž `hostname`; restic podle něj hledá předchozí snapshot.
- **Cache hashů režimu `meta`** (#1893, Rozhodnuto 6. 12. 3 A v #1094):
  `data/local/full_backup_hashes.json` drží pro každý soubor `data/` velikost, `mtime_ns`
  a sha256. Soubor se stejnou velikostí i `mtime_ns` se nečte znovu; do cache jde jen soubor,
  který se během hashování nezměnil, smazané z ní vypadnou. Změřeno 6. 12. 2026 na PC
  v kontejneru s 1 CPU: 16 539 souborů / 11,30 GB, výpis 68 s, hashování všeho 418 s;
  s cache se čtou jen soubory změněné od minulé noci. Chybějící nebo poškozená cache
  znamená hashovat vše. Soubor změněný se stejnou velikostí i časem by nesl starý hash,
  obnova ho pak ohlásí jako nesoulad (nestane se to potichu).
- **Revize image** (`image_sha`) jde z build-argu `GEXLENS_BUILD_SHA` workflow Images
  (`docker/python.Dockerfile`, smoke test ji vyžaduje), lokální build nese `dev`.
  `image_tag` je pin z `GEXLENS_API_TAG` / `GEXLENS_IMAGE_TAG`, jinak `latest`.

### Obnova ze zálohy (#1800)

Obnova jedním příkazem z balíčku úplné zálohy (výše), nebo z adresáře se stejným rozložením
(rozbalený balíček, `--meta-dir` s `data/` po `restic restore`, F7a #1804). Kód
`api/src/gexlens_api/restore.py` běží v image `gex-python` na serveru i na PC; obaly jen
zastaví služby a připojí zdroj do kontejneru:

| Stroj | Příkaz (z kořene repozitáře) |
|---|---|
| PC (Docker Desktop) | `.\scripts\restore.ps1 -Source <balíček.tar nebo adresář> [-Overwrite]` |
| Server (Linux) | `scripts/restore.sh <balíček.tar nebo adresář> [--overwrite]` (`COMPOSE_FILE`, výchozí `compose.yml:compose.server.yml`) |
| Dev stack na PC | `.\scripts\restore.ps1 -Source … -ComposeFile compose.dev.yml` (`data-dev/`, API :8011); jen se sestavenými image dev stacku (`gexdev-api`, `gexdev-frontend`, build v pauze Globexu), jinak skončí kontrolou buildu níž. Ověření zálohy bez dev stacku: zkušební obnova ze snapshotu (Noční záloha restic) |
| Přímo | `docker compose run --rm --no-deps -T -v <zdroj>:/restore/x:ro api python -m gexlens_api.restore /restore/x [--overwrite] [--swap-db]`; bez `--swap-db` musí engine, news-engine a api stát |

**Obnova nikdy nebuildí (#1971).** Obal nejdřív z `docker compose config` a image na stroji
zjistí, které služby s `build:` nemají image na stroji. `run api` i závěrečné `up -d` by je
stáhly, a když stažení selže, sestavily. Na produkčním daemonu se mimo pauzu Globexu nebuildí,
proto obal image s `image:` (nový stroj, pin `GEXLENS_IMAGE_TAG`) stáhne sám přes
`docker compose pull <služby>`, který nikdy nebuildí. Co chybí i potom (stažení selhalo, služba
bez `image:` jako celý dev stack `compose.dev.yml` s jménem `<projekt>-<služba>`), obnovu zastaví
chybou se jmény služeb dřív, než nastartuje postgres nebo zastaví služby: cíl i služby zůstanou
beze změny. Dev image se sestavují v pauze.

Obal zastaví běžící zapisující služby (engine, news-engine, api; postgres a IB Gateway běží
dál), spustí obnovu přes `docker compose run --rm` se zdrojem jen pro čtení, po úspěchu
nastartuje stack (`up -d`) a ověří `/status`. Služby stojí po celou dobu obnovy včetně
ověření zdroje a zastaví se i tehdy, když obnova hned skončí kvůli chybějícímu
`--overwrite`. Na stroji, který sbírá data, proto obnovu spouštěj jen při zavřeném trhu nebo
v pauze Globexu; synchronizace bez zastavení API je režim `--swap-db`. Návratový kód obnovy: **0** hotovo, **1** cíl beze
změny (obal vrátí služby do stavu před obnovou), **2** PG je obnovená a `data/` jen zčásti
(obal nechá služby zastavené, obnovu je potřeba spustit znovu s `--overwrite`; shodné soubory
se přeskočí).

Kroky obnovy, každý až po úspěchu předchozího:
1. **Pojistka cíle (jen čtení):** PG s tabulkami nebo soubor v `data/` mimo `local/`, `logs/`,
   `ticks/`, `backup/tmp/` = cíl s daty. Bez `--overwrite` obnova skončí hned, ještě před
   čtením zdroje.
2. **Ověření celého zdroje** proti `manifest.json`: formát a verze, jména členů (jen ta, která
   záloha vytváří; `..`, absolutní cesta, `data/local/` nebo `*.tmp` = konec), velikost
   a sha256 každého souboru, u taru i `manifest.json` jako poslední člen (useknuté stažení
   = konec). Změněný bajt kdekoli = konec s výpisem, nic se nezapíše. V režimu `meta` je
   nesoulad u souboru s `live: true` a soubor v `data/` navíc (vznikl po manifestu)
   upozornění; takový soubor se obnoví bez kontroly sha256.
3. **Revize image:** jiná revize image než zálohy = upozornění s návrhem
   `GEXLENS_IMAGE_TAG=sha-<revize zálohy>`. Starší kód nemusí znát novější schéma DB.
4. **Pojistný dump:** s `--overwrite` a PG s tabulkami nejdřív `pg_dump` cíle do
   `data/local/pred-obnovou/<RRRRMMDD_HHMMSS>.dump` (čas UTC, ověřený celým čtením
   `pg_restore`). Patří stroji, nezálohuje se ani nesynchronizuje a nic ho nemaže.
5. **PG:** `pg_restore --clean --if-exists --single-transaction --no-owner --no-privileges`
   celé DB. Selhání = rollback, DB zůstane, jak byla. U balíčku jde dump nejdřív do
   `data/backup/tmp/restore-*/` (kontrola sha256), po obnově se pracovní adresář smaže;
   adresáře zabitých obnov starší 24 h uklidí další běh.
6. **`data/`:** soubor po souboru přes `*.restore.tmp` a `os.replace` s kontrolou sha256 proti
   manifestu a s mtime ze zálohy. Bez zachovaného mtime by příští úplná záloha brala celý
   archiv jako živé soubory a kopírovala ho do `backup/tmp`. Shodný soubor (velikost
   i sha256) se přeskočí. Změněný soubor se přepíše bez kopie (pojistku má jen PG),
   `data/local/` se nikdy nepřepisuje. Člen `data/` před dumpem v taru = konec při ověření
   (PG se obnovuje dřív, než se začne psát `data/`).
7. **Karanténa** (Rozhodnuto 19. 11. v #1800, ADR-0063 bod 4, varianta A): soubor cíle, který
   ve zdroji chybí (zdroj ho třeba přesunul do `quarantine/` jako podezřelý), se nemaže ani
   nenechá na místě, ale přesune do `data/quarantine/sync-<RRRR-MM-DD>/` se stejnou cestou
   (druhá obnova téhož dne přidá k jménu čas). Výpis přesunuté soubory jmenuje. Už přesunuté
   soubory v `quarantine/` a části, které záloha nebere (`local/`, `logs/`, `ticks/`,
   `backup/tmp/`, `*.tmp`), se nepočítají. Obnova staršího balíčku na stroji s novějšími
   daty tak přesune novější partice do karantény, nesmaže je. Synchronizace (#1851) volá
   týž krok (`restore.quarantine_missing`) po `restic restore`.
8. **Výpis:** doby kroků, chybějící tajemství cíle jen jmény (`config/secret-keys.txt`
   proti prostředí kontejneru, tedy `.env` cíle) a řádek, když cíl neměl
   `data/local/instance_settings.json`. Obnova ho pak založí prázdný (#1848): engine bere
   adresu IBKR přednostně z něj (kap. 5, Role stroje), a bez souboru by API při startu
   převzalo host a port z obnovené DB zdroje (past #446/#992). Adresa IBKR cíle tak platí
   z jeho `.env`, dokud ji někdo nenastaví v Settings (zapisují do souboru stroje).

**Režim výměny DB** (`--swap-db`, jediná implementace pro synchronizaci #1851): `CREATE
DATABASE <db>_sync_<čas>`, `pg_restore` do ní a pak v jedné transakci ukončení spojení
klientů, `<db>` → `<db>_pred_<čas>` a nová → `<db>`. Klient, který se připojí mezi
odpojením a přejmenováním, přejmenování shodí, transakce se vrátí a výměna se zkusí znovu
(3×). Přerušení před přejmenováním nechá cíl beze změny a vlastní `_sync_` DB se smaže
(nedokončené `_sync_` přerušených běhů smaže i další výměna). Naráz běží jedna výměna
(`pg_advisory_lock`). Pojistný dump se v tomto režimu nedělá, pojistkou je přejmenovaná DB.
**Pojistné `<db>_pred_*` obnova neodstraňuje.** Uklízí je noční záloha restic (F7a #1804,
„Noční záloha restic“ níž): 2 nejnovější zůstanou vždy, starší jdou nejdřív jako dump
do repa s tagem `pred-obnovou`, dump se ze snapshotu celý přečte a teprve pak `DROP DATABASE`.
Výpis obnovy je jmenuje všechny, místo na disku hlídá úklid Dockeru (kap. 13.4, na serveru časovač `gexlens-docker-cleanup`).

**Ověřeno 25. 11. 2026:** test v CI (`api/tests/test_restore.py`, služba `postgres:16`, klient
PG 16): fixtura → balíček CLI F2 → obnova do prázdné DB a prázdného `data/` dá shodné počty
řádků všech tabulek a sha256. Testuje se i druhá obnova bez `--overwrite` (konec)
a s ním (pojistný dump, nic se nepřepíše), výměna DB (3× za sebou, všechny pojistné DB
zůstanou) a výměna přerušená před přejmenováním (cíl beze změny). `restore.ps1` na PC proti
dev stacku (balíček 326 MB / 2 208 souborů, DB 87 MB): bez `-Overwrite` kód 1 a služby
v původním stavu. Do prázdného `data/`: ověření 16 s, pojistný dump 5 s, `pg_restore` 4 s,
zápis `data/` 110 s (~50 ms na soubor přes bind mount), celkem 163 s. Všech 2 208 souborů
mělo shodné sha256 i mtime se zdrojem. Do shodného `data-dev/` trvala obnova 78 s, protože
se vše přeskočilo. Produkční dump z ostré zálohy 25. 11. (243 MB, produkční DB 1 622 MB,
obnovená 1 385 MB, 55 tabulek) se klientem 16.16 v kontejneru obnovil do nové prázdné DB
dev postgresu na PC (`pg_restore --single-transaction --exit-on-error`, cena obnovy DB
v režimu `--swap-db`) za **62 s**. Dvě měření dala 62 s a 62,3 s, obě včetně ~1,3 s startu
kontejneru. Je to vstup pro mezeru ≤ 4 min v #1808.

**Klient PG musí být verze 16.** `pg_restore` 17 (třeba instalace PostgreSQL ve Windows)
pošle serveru 16 `SET transaction_timeout` a obnova v jedné transakci skončí chybou. Image
`gex-python` i CI mají klienta 16, obnova proto vždy běží v kontejneru.

**Postup bez skriptu** (např. rozbitý Docker Compose na cíli): rozbal balíček
(`tar -xf <balíček>.tar -C rozbaleny`), přesuň `rozbaleny/data` do kořene repozitáře
(soubory cíle, které balíček nemá, přesuň do `quarantine/sync-<datum>/`), spusť `docker compose up -d postgres`, pak
`docker compose cp rozbaleny/postgres/gexlens.dump postgres:/tmp/gexlens.dump` a
`docker compose exec postgres pg_restore --clean --if-exists --single-transaction --no-owner
-U gexlens -d gexlens /tmp/gexlens.dump`, nakonec `docker compose up -d`. Ruční postup
neověřuje manifest, sha256 zkontroluj sám (`sha256sum`, ve Windows `Get-FileHash`).

**Jiný poskytovatel (plán B) nebo nový server:** `bootstrap.sh` (výše), `git clone`,
`.env` z `config/env.template` a tajemství ze správce hesel (heslo IB Gateway do
`secrets/ibkr_password`), pak `scripts/restore.sh <balíček>`. Server po bootstrapu má jen
`data/local/instance.json` a prázdnou DB, takže `--overwrite` není potřeba. `restore.sh` na závěr
spustí stack bez IB Gateway (`up -d --no-deps` a výčet služeb) a o Gateway rozhodne služba Gateway
podle role a přepínače (#1850): server po bootstrapu je v prohlížení, Gateway tedy zůstane stát.

### Noční záloha restic (F7a #1804, ADR-0063 bod 7)

Aktivní stroj každou noc zálohuje přírůstkově do repa restic 0.20.0 (v image `gex-python`,
SHA-256 obou architektur ověřený při buildu, Rozhodnuto 6. 12. 4 A v #1094). PC zálohuje do
repa na T7; server do repa z F19a #1851 (kap. 14 „Repo serveru a sftp z PC“), časovač dostane
s F7b #1805 (do té doby „nenastaveno“).

**Průběh.** Úloha hostitele `GEXLens backup-nightly` (kap. 13.6) ve 23:15 počká na údržbu
Dockeru a deploy a spustí krátkodobý kontejner `ops` (`gexlens_api.ops`, Rozhodnuto
6. 12. 1 A): `docker compose -f compose.yml [-f compose.backup-repo.yml] run --rm --no-deps -T
--name gex-ops-nightly -e GEXLENS_BACKUP_SKIP_REASON=<důvod> ops` v revizi image běžícího
API (`GEXLENS_OPS_IMAGE` = `docker inspect -f '{{.Image}}' gex-api-1`). Kontejner:
1. `full_backup --meta-dir` do `/snapshot` (dump, `config/`, `RESTORE.md`, manifest; hashe
   z cache, výš), `data/` je pod ním jako bind mount `/snapshot/data`;
2. `restic backup /snapshot --ignore-inode --tag nightly` bez `data/ticks`, `logs`, `local`,
   `backup/tmp` a `*.tmp` (jako úplná záloha F2). `--ignore-inode`: Docker Desktop nedrží
   inode mezi kontejnery a restic by jinak četl celé `data/` znovu;
3. `restic forget --keep-daily 14 --keep-weekly 8 --keep-monthly 12 --keep-tag pred-obnovou`,
   v neděli navíc `--prune` a `restic check --read-data-subset=5%`;
4. úklid pojistných DB `<db>_pred_*` (Obnova ze zálohy výš);
5. stav do `data/local/backup_status.json`.

| Situace | Stav (`result` / `reason`) | Upozornění Noční údržba |
|---|---|---|
| aktivní stroj, repo připojené | `ok` | jen když úklid pojistných DB nechal DB (`warning`) |
| stroj v prohlížení | `skipped` / `prohlížení` | ne |
| `GEXLENS_BACKUP_REPO` prázdné | `skipped` / `nenastaveno` | ne |
| T7 odpojený, v adresáři chybí `config` repa | `skipped` / `nepřipojeno` | až po 72 h bez snapshotu, pak každou noc |
| relativní cesta nebo kořen disku v `GEXLENS_BACKUP_REPO` | `error` / `neplatná cesta` | hned |
| repo založené s heslem (restic kód 12) | `error` / `repo restic je založené s heslem…` | hned |
| chyba (plný disk, zamčené repo, pg_dump…) | `error` / text chyby | hned |
| `gex-api-1` neběží | stav se nemění, jen log úlohy | ne (výpadek hlásí hlídač Dockeru) |

V týdnech posunu letního času USA vs. EU (kap. 3) padne 23:15 do otevřeného trhu: záloha běží
vedle sběru (`cpus: 1.0`, pg_dump sběr nezastaví) a dnešní partice mohou být neúplné, další
noc je doplní. Neblokuje se to.

72 h se počítá od posledního snapshotu, nejdřív ale od první noci, kdy se zálohovat mělo
(`since`): přechod z prohlížení nebo z „nenastaveno“ tak starý snapshot nehlásí hned.
`GET /backup/status` (bez tokenu, jen čtení) vrací `machine`, `result`, `reason`, `last_run`,
`duration_s`, `since`, `last_success`, `snapshot_id`, `added_bytes` (přírůstek), `total_bytes`
(velikost snapshotu), `warning` a `stale` (72 h). Zobrazení v Settings → Záloha a v bloku Stroj
je #1852.

**T7 a hranice zápisu (Rozhodnuto 19. 11. v #1094, dodatek ADR-0063 2026-12-06).** Repo
připojuje jen `compose.backup-repo.yml`, který úloha přidá, až když adresář
z `GEXLENS_BACKUP_REPO` už obsahuje soubor `config` (zapíše ho jen `restic init`). Docker
Desktop totiž chybějící zdroj bind mountu založí
i s `create_host_path: false` (ověřeno 6. 12. 2026; chybí-li celé písmeno disku, skončí
chybou). Stálé služby T7 nevidí, stack naběhne bez disku. Repo kód nikdy nezakládá.

**Repo na T7 je bez hesla** (Rozhodnuto 6. 12. B v #1094, dodatek ADR-0063 bod 13): kdo má
T7, přečte `data/` i dump PG (deník, anotace, setupy, verdikty); tajemství v záloze nejsou
(`secrets/` leží mimo `data/`). Každé volání restic nad tímto repem potřebuje
`--insecure-no-password` (`gexlens_api.ops` ho přidává sám; proměnnou prostředí na to restic
nemá) a nesmí dostat heslo (`RESTIC_PASSWORD*`), jinak restic skončí chybou. Repo založené
s heslem záloha odmítne (tabulka výš).

**Založení repa na PC (vlastník, jednou):**
1. Na T7 založ adresář repa, např. `E:\gex-restic`, a do `.env` (končí-li newline) přidej
   `GEXLENS_BACKUP_REPO=E:\gex-restic`. pwsh do složky repa zapisovat nemusí (Řízený
   přístup ke složkám).
2. `restic init` v image běžícího API (PowerShell v kořeni repa):
   `$img = docker inspect -f '{{.Image}}' gex-api-1; docker run --rm --mount "type=bind,src=E:\gex-restic,dst=/repo" -e RESTIC_REPOSITORY=/repo $img restic init --insecure-no-password`.
   Repo serveru (F19a #1851, bez hesla) se pak zakládá s `--copy-chunker-params` z tohoto
   repa, ať `restic copy` (F7b #1805) deduplikuje; postup níže „Repo serveru a sftp z PC“.
3. `pwsh -File scripts/register-backup-nightly-task.ps1`, zkouška
   `pwsh -NoProfile -File scripts/backup-nightly.ps1 -DryRun` (vypíše důvod a příkaz) a pak
   `Start-ScheduledTask -TaskName 'GEXLens backup-nightly'`; stav `curl -s http://127.0.0.1:8010/backup/status`.

**Obnova ze snapshotu:** `restic restore --insecure-no-password latest:/snapshot --path /snapshot --target <adresář>`
(`--path`: nejnovější snapshot repa může být pojistný dump `pred-obnovou` s cestou `/<db>.dump`; v kontejneru
`ops` s `compose.backup-repo.yml` a připojeným cílovým adresářem) dá rozložení balíčku F2:
meta nahoře a `data/` pod ním. To je vstup `restore.ps1 -Source <adresář>` (výš).

**Zkušební obnova ze snapshotu** (ověřeno 9. 12. 2026 v #1804, bez dev stacku a bez zásahu do
produkce, mimo RTH kvůli paměti VM Dockeru). Kroky 1, 3 a 4 běží v image běžícího API
(`$img = docker inspect -f '{{.Image}}' gex-api-1`), krok 2 v `postgres:16` souběžně s krokem 3.
Každý kontejner s `--cpus 1` a `--memory` 0,25–0,75 GiB (9. 12.: 768m restic i obnova, 640m PG):
1. `restic --no-lock --no-cache restore --insecure-no-password latest:/snapshot --path /snapshot --target /out`
   s repem jen pro čtení (`--mount type=bind,src=<repo>,dst=/repo,readonly`, `-e RESTIC_REPOSITORY=/repo`,
   `--network none`) do adresáře mimo `data/`, např. `D:\Downloads\…`. Díky `--no-lock` test do repa
   nezapíše ani zámek. 9. 12.: 21 248 souborů a adresářů (11,1 GiB) za 15 min.
2. Zkušební `postgres:16` v síti z `docker network create --internal <síť>`, pod jiným jménem než
   `postgres` a s jednorázovým heslem: k produkční DB z ní nevede cesta.
3. `python -m gexlens_api.restore /restore/zdroj` v téže síti: `GEXLENS_DATABASE_URL` na zkušební PG,
   `GEXLENS_DATA_DIR` na prázdný adresář, zdroj jen pro čtení. 9. 12.: ověření 428 s, `pg_restore`
   81 s, `data/` 1 038 s (16 910 souborů). Seznam chybějících tajemství je tu očekávaný.
4. Počty řádků: `count(*)` všech tabulek obnovené DB proti řádkům COPY přímo z dumpu
   (`pg_restore -f - --data-only <dump>` a součet řádků mezi `COPY` a `\.`). 9. 12.: shoda
   54 z 54 tabulek, 6 450 752 řádků.
5. Úklid: zkušební PG `docker rm -fv <jméno>`, `-v` smaže i její anonymní volume (`postgres:16`
   má `VOLUME`, bez `-v` zůstane ve VHDX), pak síť a oba adresáře.

Úloha `GEXLens backup-postgres` (#1566, 23:50) běží dál souběžně; odregistruje se až se
souhlasem vlastníka po ověření nočních záloh (#1804).

### Repo serveru a sftp z PC (F19a #1851, ADR-0063 bod 4 a 13)
Repo restic serveru `/srv/restic/repo` je kanál synchronizace (snímek teď F19b #2067, stažení
F19c #2068, opačný směr F19d #2069) a zdroj kopie snapshotů na T7 (F7b #1805). Je **bez
hesla** jako repo na T7 (Rozhodnuto 22. 12. v #1094, 1 A): kdo má na serveru root nebo klíč
uživatele `restic`, přečte zálohu, ale stejně tak už teď přímo `data/` a PG serveru.
- **Server:** `compose.server.yml` připojí repo do `ops` jako `/repo` (`RESTIC_REPOSITORY`),
  `ops` zapisuje jako uid 10001.
- **PC:** čte a zapisuje přes sftp v tailnetu `sftp://restic@<host z peer_url>:2222//repo`
  (`gexlens_api.ops.peer_restic`). Adresa serveru má jediný zdroj, nastavení stroje
  `peer_url` (#1848). `compose.peer-sftp.yml` připojí do `ops` jen pro čtení adresář
  `secrets/peer-sftp/` se dvěma soubory: `id_ed25519` (klíč PC pro uživatele `restic`)
  a `known_hosts` (klíč hostitele portu 2222). Ostatní `secrets/` kontejner nevidí.
  `ssh` běží s `BatchMode=yes` a `StrictHostKeyChecking=yes`, takže dotaz na heslo nebo
  neznámý klíč hostitele skončí chybou místo čekání. `ServerAliveInterval=15` × 4 ukončí
  spojení do ~1 min po výpadku sítě. Chybějící soubor nebo `peer_url` je chyba s důvodem
  ještě před voláním ssh (Docker Desktop chybějící zdroj mountu založí jako prázdný adresář).
- **Práva:** `ops` serveru (uid 10001 = skupina `gexlens`) a `restic` (sftp z PC) čtou
  a zapisují soubory toho druhého. Repo má 2770 `restic:gexlens`, setgid dává novým
  souborům skupinu repa a `restic` je ve skupině `gexlens` (bootstrap). Restic ≥ 0.14 podle
  práv souboru `config` zakládá nové soubory čitelné pro skupinu (dokumentace restic
  „Group accessible repositories“). `restic init` ale založí všechno jen pro sebe, proto
  bootstrap po založení srovná skupinu a práva: adresáře g+rwx se setgid, soubory g+r.
  Mění jen odchylky.

**Založení (jednou; repo kód sám nezakládá):**
1. **Vlastník na PC** (Git Bash v kořeni repa) vytvoří klíč bez hesla, protože synchronizace
   běží bez obsluhy. Chrání ho `secrets/` mimo git a na serveru uživatel `restic` s chrootem,
   bez shellu a bez přeposílání:
   `mkdir -p secrets/peer-sftp && ssh-keygen -t ed25519 -N "" -C gex-pc-restic -f secrets/peer-sftp/id_ed25519`.
2. **Bootstrap serveru s klíčem**, po dotazu vlastníka v pauze Globexu nebo při zavřeném
   trhu (bootstrap dělá i `apt full-upgrade`). Spouští se z klonu `/srv/gexlens` v revizi F19a
   nebo novější (`deploy-server.ps1` dělá `git pull`):
   `ssh ubuntu@<host> sudo systemd-run --wait --collect --unit=gex-bootstrap -p StandardOutput=append:/var/log/gex-bootstrap.log -p StandardError=inherit -E "GEX_RESTIC_PUBKEY='$(cat secrets/peer-sftp/id_ed25519.pub)'" /bin/bash /srv/gexlens/scripts/server/bootstrap.sh`.
   Vnější dvojité uvozovky rozbalí klíč na PC, vnitřní jednoduché ho drží jako jeden argument
   i ve vzdáleném shellu (ssh argumenty spojí mezerami). Výsledek je v logu
   `ZMĚNA: restic do skupiny gexlens` a `adresář /srv/restic/repo (2770 …)`.
3. **`known_hosts`** se jménem hostitele přesně jako v `peer_url`:
   `ssh-keyscan -p 2222 -t ed25519 <host> > secrets/peer-sftp/known_hosts`.
   Otisk `ssh-keygen -lf secrets/peer-sftp/known_hosts` porovnej s otiskem čteným jiným
   kanálem, přes Tailscale SSH: `ssh gex@<host> ssh-keygen -lf /etc/ssh/ssh_host_ed25519_key.pub`.
   Nesedí-li, soubor smaž a nic dál nedělej.
4. **`restic init` z PC** (Rozhodnuto 22. 12. v #1094, 2 A: z PC kvůli parametrům chunkeru).
   Repo záloh PC (adresář z `GEXLENS_BACKUP_REPO`, dnes na T7; místo v aplikaci #2080) je
   připojené jen pro čtení (`:ro`), takže do něj nic nezapíše. Běží v image s `openssh-client` (revize F19a nebo novější); PowerShell v kořeni repa:
   `$env:GEXLENS_OPS_IMAGE = 'ghcr.io/kechicz/gex-python:sha-<7>'; docker compose -f compose.yml -f compose.peer-sftp.yml --profile ops run --rm --no-deps -T -v "<adresář repa záloh PC>:/t7:ro" ops python -m gexlens_api.ops peer-restic init --from-repo /t7 --from-insecure-no-password --copy-chunker-params; Remove-Item Env:GEXLENS_OPS_IMAGE`.
5. **Bootstrap znovu** (bez proměnné, ve stejném okně): srovná skupinu a práva založeného repa
   (`ZMĚNA: repo restic /srv/restic/repo: skupina gexlens …`). Druhý běh = 0 změn.
6. **Ověření:**
   - z PC `… ops python -m gexlens_api.ops peer-check` (příkaz jako v kroku 4, bez `-v`) vypíše
     `id`, `chunker_polynomial` a počet snímků. Polynom se musí shodovat s repem záloh PC
     (`restic cat config --no-lock` nad `/t7`);
   - zápis z obou stran: z PC `peer-restic snapshots` a na serveru
     `docker compose -f compose.yml -f compose.server.yml --profile ops run --rm --no-deps -T ops restic --insecure-no-password snapshots`
     (zámek, uid 10001 čte soubory od `restic`). Pak v `/srv/restic/repo/locks` nic nezůstane;
   - nový soubor přes sftp: z PC `peer-restic key add --new-insecure-no-password` (zapíše
     soubor do `keys/`). Na serveru má `stat -c '%G %a' /srv/restic/repo/keys/*` skupinu
     `gexlens` a právo čtení pro skupinu, `ops … restic --insecure-no-password key list` ho
     vypíše (uid 10001 ho přečte). Pak z PC `peer-restic key remove <id nového klíče>`.

### Snímek teď z požadavku (F19b #2067, ADR-0063 body 4 a 13)
Synchronizace (F19c #2068) potřebuje čerstvý snímek aktivního serveru v jeho repu. Stálý proces
`ops` na to není: stálý Python kontejner by držel ~290–330 MiB (Rozhodnuto 22. 12. v #1094, 2 A;
dodatek ADR-0063 bod 13). Snímek proto spustí požadavek přes jednotku systemd:
1. PC nebo vlastník pošle s tokenem API serveru `POST /api/instance/requests`
   `{"kind": "sync_snapshot"}`. V roli prohlížení API odmítne 409 s důvodem a nic nezapíše.
   Jinak zapíše `data/local/requests/sync_snapshot.json` (`pending`). Na čekající nebo běžící
   požadavek vrátí týž požadavek (200), takže druhý snímek souběžně nevznikne, a soubor přepíše
   týmž obsahem: službu spouští jen zápis souboru, takže požadavek, který služba nedokončila (pád,
   vypršení, zápis výsledku během restartu API), opakovaný POST znovu předá službě.
2. `gexlens-sync-snapshot.path` zápis zachytí a spustí `gexlens-sync-snapshot.service`
   (`scripts/sync-snapshot.ps1`, jako `gex`). Druhý běh téže služby systemd nepustí, spuštění
   během běhu sloučí. `StartLimitIntervalSec=0`: službu spouštějí i její vlastní zápisy stavu,
   výchozí limit startů by `.path` natrvalo vyřadil.
3. Služba počká na API (`GET /health`, nejvýš 5 min; po startu systému naběhne až po Dockeru),
   jinak stav nejde zapsat a požadavek zůstane otevřený pro další POST.
4. Odmítne snímek (`failed` s důvodem, repo beze změny), když běží noční záloha
   (`gex-ops-nightly`, F7b #1805 se stejným jménem jako na PC) nebo jiný snímek
   (`gex-ops-snapshot`). Požadavek `running` na startu služby znamená přerušený běh (restart
   serveru, pád služby): kontejner `gex-ops-snapshot` odstraní a požadavek uzavře jako `failed`.
   Proto služba běží i po startu systému.
5. Jinak zapíše `running` a spustí
   `docker compose -f compose.yml -f compose.server.yml run --rm --no-deps -T --name gex-ops-snapshot ops python -m gexlens_api.ops snapshot`.
   Image je revize běžícího API (`GEXLENS_OPS_IMAGE` z `docker inspect gex-api-1`, #1939). `ops`
   zkontroluje roli (snímek jen na aktivním stroji) a zapíše meta (dump PG, konfigurace,
   manifest). Pak `restic backup /snapshot --tag snapshot` zapíše snímek do `/repo` se stropem
   `cpus: 1.0`.
6. Výsledek: `done` s id snímku (64 hex) v `detail`, jinak `failed` s důvodem z `ops` (řádek
   „Snímek selhal: …“). Po 60 min skončí `failed` „nedoběhl“ a kontejner odstraní. Zapisuje přes
   `PUT /instance/requests/sync_snapshot` (6 pokusů po 10 s, API se může restartovat), protože
   `requests/` je pro `gex` jen ke čtení.
7. Nový požadavek z doby mezi výsledkem a koncem služby vezme týž běh (nejvýš 2 požadavky za běh).
   `TimeoutStartSec=140min` pokryje 2 snímky po 60 min a čekání na API, výsledek tak zapíše skript,
   ne systemd.

Stav požadavku sleduj přes `GET /instance` (`last_request` = nejnovější požadavek ze všech
druhů), ne opakovaným `POST`: ten po uzavření založí nový snímek. Každý snímek nese nový dump PG.
Retence snímků v repu serveru přijde s noční zálohou serveru (F7b #1805), do té doby snímky
přibývají.

**Snímek v RTH:** `ops` má strop jednoho jádra ze dvou, `pg_dump` ale čte přes proces kontejneru
`postgres`, který strop nemá. Že enginu nepřeteče ani jedna minuta, se ověřuje z logu sweepů enginu
serveru, naživo a jen po dotazu vlastníka (AC F19b).

**Kontrola a ruční zásahy (na serveru):**
- log: `journalctl -u gexlens-sync-snapshot | grep -E 'pwsh\[[0-9]+\]: \['` (pwsh píše do journalu
  i bloky skriptu, #1987);
- ruční běh jen `sudo systemctl start gexlens-sync-snapshot.service`: skript spuštěný přímo (bez
  `INVOCATION_ID` od systemd) odmítne, protože běžící snímek by vzal jako přerušený;
- nanečisto: `sudo -u gex pwsh -NoProfile -File /srv/gexlens/scripts/sync-snapshot.ps1 -WhatIf`
  vypíše rozhodnutí a příkaz `ops`, stav požadavku nemění;
- snímky v repu:
  `docker compose -f compose.yml -f compose.server.yml run --rm --no-deps -T ops restic --insecure-no-password snapshots --tag snapshot`.

### Návrat zpět (rollback)

Rotace hesla nesahá na data — mění jen přihlašovací údaj, `pgdata` volume ani parquety se nedotkne. Vrátit ji lze kdykoli:

```powershell
docker exec $(docker compose ps -q postgres) psql -U gexlens -d gexlens `
  -c "ALTER USER gexlens PASSWORD 'gexlens';"
```

Funguje vždy, i když se heslo v `.env` rozejde s databází nebo `.env` ztratíš: `psql` uvnitř kontejneru chodí přes unix socket, který heslo nevyžaduje. Stejným příkazem se dá nastavit i nová hodnota, když je potřeba sladit `.env` s běžícím serverem. Po změně restartovat stack (`docker compose up -d`) — běžící kontejnery drží spojení se starým heslem.

**Při revertu změn #542 na tohle nezapomenout.** Starší `compose.yml` má `POSTGRES_PASSWORD: gexlens` natvrdo, takže po návratu ke starému kódu se služby k databázi s rotovaným heslem nepřipojí. Pořadí: nejdřív vrátit heslo příkazem výše, pak revertovat kód.

### Opakovaná prověrka

`pwsh scripts/security-scan.ps1` spustí gitleaks (celá historie), pip-audit
a npm audit; s `-Images` navíc trivy nad postavenými images. První tři běží
i v CI jako job `security` na každý PR. Nálezy trivy jsou zpravidla OS balíky
base image — řeší je rebuild s čerstvou bází, ne zásah do kódu, proto v CI nejsou.

---

*Interní dokument. Uživatelská příručka: `UZIVATELSKY-MANUAL.md` (dostupná i v aplikaci jako Wiki).*

### 14.9 Přepnutí repozitáře na soukromé — co se rozbije a co udělat

Repo je od září 2026 veřejné a část provozu na tom stojí (13. 9. 2026, #1139).
Před přepnutím na *Private* (Settings → General → Danger Zone → Change
visibility) projít tento seznam; body 1–3 jsou povinné, jinak přestane
fungovat nasazení nebo ochrana `main`.

| co | dnes (veřejné) | po přepnutí (soukromé, plán GitHub Free) | co udělat |
|---|---|---|---|
| **Image v GHCR** (`gex-python`, `gex-frontend`) | veřejné balíčky, zdarma, pull bez přihlášení | balíček navázaný na repo **zůstane veřejný** (viditelnost balíčku je nezávislá) — pokud ho přepneš na private, platí limit **500 MB úložiště + 1 GB přenosu/měs.**, což dva image (~360 MB komprimovaně) s tagy `sha-*` přerostou během týdne | **1.** Buď nechat balíčky veřejné (kód je z image stejně dohledatelný jen jako bytecode; tajemství v nich nejsou, kap. 14.1), nebo při private: přidat do workflow *Images* krok `actions/delete-package-versions` (nechat `latest` + 3 poslední `sha-*`) a na každém stroji, který táhne image, `docker login ghcr.io` (PAT classic s **jen** `read:packages`, uložit do `.env` jako `GHCR_TOKEN`, nikdy do repa; `echo $env:GHCR_TOKEN \| docker login ghcr.io -u kEchiCZ --password-stdin`) |
| **GitHub Actions** (CI + Images) | minuty zdarma bez limitu | **2 000 min/měs.** zdarma; minuty se počítají za každý job zvlášť: CI ~16 min na PR (`python`, `python-arm64`, `frontend`, `security`, měřeno 19. 11. 2026) + Images ~10 min na merge (4 buildy amd64/arm64 + 2 manifesty, #1798) ⇒ ~25 min na PR, tj. cca 80 PR/měs. v limitu. Runnery `ubuntu-24.04-arm` jsou v soukromém repu standardní, ale jen se 2 vCPU (ve veřejném 4) a počítají se do minut (GitHub changelog 29. 1. 2026) | **2.** Sledovat Settings → Billing → Actions; při přiblížení limitu vypnout Images pro PR (dnes běží jen na main — OK) a sloučit CI joby |
| **Ruleset `main`** (PR + zelené CI + jen squash, žádný force push) | vymáhá GitHub | **rulesety a branch protection na soukromém repu vyžadují GitHub Pro** — na Free se přestanou vymáhat (zůstanou uložené, ale neaktivní) | **3.** Buď GitHub Pro (~4 $/měs.), nebo se spolehnout na `scripts/merge-when-green.sh` (merguje jen po zeleném CI) a na kázeň: nikdy `git push origin main` přímo. Automatické mazání větví po merge funguje dál |
| Dependabot, gitleaks, pip-audit, npm audit | běží | běží stejně (Dependabot i CI jsou na Free pro soukromá repa) | nic |
| Odkazy na soubory/obrázky v issues a wiki | veřejné URL `raw.githubusercontent.com` | fungují jen přihlášeným | nic (wiki v aplikaci má obrázky u sebe v `frontend/public/manual/img`) |
| `gh` CLI v tomto počítači | token `repo` stačí | totéž; pro balíčky navíc `read:packages` (bod 1) | `gh auth refresh -s read:packages` jen při private balíčcích |

Co se **nemění**: tajemství zůstávají výhradně v `.env` (kap. 14.1), image je
neobsahují, `docker compose pull` + deploy skript fungují beze změny, pokud
zůstanou balíčky veřejné. Pořadí při přepnutí: nejdřív rozhodnout bod 1
(balíčky), pak bod 3 (ochrana `main`), teprve pak přepnout viditelnost repa
a ověřit `docker compose pull frontend` na produkci.
