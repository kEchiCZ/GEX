# GEXLens — AGENTS.md

Aplikace pro vizualizaci opčního positioningu (GEX/OI/Vol heatmapa) nad ES futures opcemi
s trading koučem (setupy, briefing, deník, sentiment zpráv). Primární datový zdroj IBKR
TWS/Gateway API, sekundární tastytrade/dxFeed (ADR-0025/0032).
**Tento soubor je jediný vstupní bod pro AI nástroje** (Claude Code, Copilot, Windsurf…);
`CLAUDE.md` na něj jen odkazuje a přidává specifika Claude Code.

## Zdroje pravdy (čti v tomto pořadí, jen relevantní části)
1. `docs/SPEC.md` (v2.0) — **zadání a závazná rozhodnutí R1–R6** (kap. 0). Popisuje jádro M1–M5;
   moduly přidané po červenci 2026 (sentiment, setupy, briefing, deník, paper, kouč) v něm nejsou.
2. `docs/adr/` — každá odchylka od SPEC a každé architektonické rozhodnutí. ADR má přednost
   před textem SPEC, na který se odkazuje (např. retence 90 dní z ADR-0022 místo R3 = 14).
3. `docs/manual/ADMIN-MANUAL.md` — **aktuální stav** architektury, konfigurace, API, provozu.
   `docs/manual/UZIVATELSKY-MANUAL.md` — chování UI a obchodní čtení.
4. GitHub issues — pracovní zadání; roadmapa #629, průběžná aktualizace manuálů #628.

Rozpor mezi zdroji = nález, ne volba: nahlas ho a navrhni opravu (ADR nebo úprava dokumentu).

## Stack
Python 3.12 (uv workspace: `engine/`, `api/`, `news-engine/`) · ib_async · FastAPI + WebSocket ·
PostgreSQL 16 · Parquet (pyarrow) · React 19 + TypeScript + Vite · canvas/WebGL heatmapa ·
Docker Compose. Vývoj na Windows (PowerShell), běh v Linux kontejnerech (mypy `platform = "linux"`).

## Build & validace
```powershell
uv sync --all-packages
uv run ruff check . ; uv run ruff format --check .
uv run mypy engine/src engine/tests api/src api/tests news-engine/src news-engine/tests
uv run pytest                                  # jeden test: uv run pytest engine/tests/test_gex.py::test_x
cd frontend; npm ci; npm run lint; npm run format; npm test; npm run build   # build = tsc -b + vite
```
POSIX: `make test`. CI (GitHub Actions) vyžaduje zelené joby `python`, `python-arm64`, `frontend`, `security`
(gitleaks celé historie, pip-audit, npm audit; lokálně `pwsh scripts/security-scan.ps1`; navíc `shellcheck`
skriptů serveru `scripts/server/*.sh` a `scripts/restore.sh`, lokálně `uvx --from shellcheck-py shellcheck` v Git Bash).
- Frontend ověřuj **`npm run build`**, ne jen `tsc --noEmit` — CI staví `tsc -b` a spadne jinde.
- IBKR se v testech **nikdy** nevolá živě — mock vrstva `engine/ibkr/mock.py`.
- Výpočty (GEX, levels, walls, CumΔ, profil…) mají golden testy v `engine/tests/golden/`;
  změna vzorce = změna golden datasetu ve stejném PR s odůvodněním.

## Prostředí a porty
| | PC (`compose.yml`) | Server (`compose.yml` + `compose.server.yml`) | Dev na PC (`compose.dev.yml`) |
|---|---|---|---|
| Frontend | :8080 | z PC `https://<host>.<tailnet>.ts.net` (`tailscale serve`) | :8081 |
| API (host → kontejner 8000) | :8010 | z PC `https://<host>.<tailnet>.ts.net/api/…`; na serveru :8010 | :8011 |
| PostgreSQL | :55432 | :55432 na loopbacku serveru; ze session `docker exec` přes `ssh` | :55433 |
| Data | `data/` | `/srv/gexlens/data/` | `data-dev/` |

- **Produkce = aktivní stroj** (ADR-0063). Do migrace #1809 je produkce **PC**: server běží jako test
  s rolí `active` a epochou 2 (od ověření F21a #1853 17. 12.; výjimka, Rozhodnuto 2. 12. v #1094), takže `GET /instance` produkci
  dnes neurčí. Po migraci je produkce stroj s `role: "active"` a PC je `viewer`. Pravidla produkce
  níže platí na obou strojích.
- **Server ze session na PC čti přes tailnet** jen ke čtení: `python scripts/prod.py --target server`
  (`api status`, `api instance`, `revize`, `logy engine`, `psql "select …"` s `default_transaction_read_only`)
  jde přes `ssh` na `GEXLENS_SERVER_SSH` z negitovaného `.claude/settings.local.json` (#1858).
  Nasazení a zápisy platí jako na PC (níže: v pauze po dotazu, jinak jen na výslovnou výzvu).
  Detail ADMIN-MANUAL kap. 14 „Claude Code a server“; adresy jen v negitovaných souborech.
  Vzdálený cíl má jen `prod.py` (a `compare_server_pc_1803.py` přes něj), nasazení `deploy-server.ps1`
  (#1807, v pauze po dotazu), úloha `update-pc-to-peer.ps1` (#2006, jen čte `/api/instance` serveru
  přes `peer_url`) a `python -m gexlens_api.ops peer-check` / `peer-restic` v kontejneru `ops`
  (repo restic serveru přes sftp, #1851; `peer-check` jen čte, zápis jako `init` jen po dotazu).
  Ostatní skripty v `scripts/`
  pracují se strojem, na kterém běží: úlohy hostitele a deploy (`-Server` = compose serveru při běhu
  na serveru) a `scripts/server/`; měření a přepočty nad PG `:55432` a `data/` jen na PC.
- **Testy jen na PC:** unit testy, lint a build lokálně a v CI, testy a měření nad reálnými daty na PC,
  zapisující testy na dev stacku (`scripts/seed-dev.ps1`). Na serveru se testovací sada ani build
  nepouští (2 jádra drží engine).
- **Ověřuje se na produkci** (rozhodnutí 3b v #1385, ADR-0047): po merge se nasazuje v pauze Globexu
  (16:00–17:00 CT = 23:00–24:00 SELČ i SEČ; když mají USA letní čas a Evropa ne — od 2. neděle
  v březnu do poslední neděle v březnu a od poslední neděle v říjnu do 1. neděle v listopadu —
  22:00–23:00 SEČ; deploy skript hlídá `Get-GlobexClock`), mimo ni jen s výslovným svolením.
  **Před každým nasazením se zeptej vlastníka** (engine drží živá IBKR data a stav dne). Návrat
  přes pin tagu image (`GEXLENS_IMAGE_TAG`, ADMIN-MANUAL kap. 3). Dev stack je volitelný — pro testy,
  které by na produkci zapisovaly. Mimo nasazení (zápisy do PG, restarty, skripty nad daty) se na
  produkci sahá jen na výslovnou výzvu.
- Dev stack po testu **vždy** `docker compose -f compose.dev.yml down` (paměťový strop Dockeru).
- Před změnou schématu / migrací PG: `pwsh scripts/backup-postgres.ps1` — data v PG nejdou znovu pořídit.
- Konfigurace přes `.env` (viz `.env.example`, dev odchylky `.env.dev`). **Obsah `.env` se nikdy
  nevypisuje** do konzole ani logu; tajemství se referencují jen názvem proměnné.
  Před appendem do `.env` ověř, že soubor končí newline.

## Kritická pravidla
- **Závazná rozhodnutí R1–R6** (SPEC kap. 0) se neporušují: žádná MVP zjednodušení, plná klasifikace
  agresora, věčný OI archiv, IBKR jako primární zdroj.
- **Účet má 100 market data lines** (přidělení IBKR pro API, ADR-0001 bod 4). `batch_size` a počet instrumentů nezvyšovat.
- **Uživatelova data se nemažou.** Po testech mazat jen vlastní záznamy podle id, nikdy hromadný DELETE
  (anotace, deník, verdikty, setupy jsou nenahraditelné).
- **Otevřený trh = vidět vše.** Žádné gating setupů/signálů podle svátku, tenkého trhu nebo seance —
  když je něco špatně, hledej příčinu, ne filtr.
- **Zavřený trh = žádná upozornění na chybějící data.** Každý hlídač výpadku dat (IBKR, tasty,
  OI, greeks, striky, spojení) má bránu „očekávají se data?“ z `compute/marketclock.is_market_closed`
  a test na víkend, denní pauzu a nedělní otevření; při zavřeném trhu jen loguje (#968, #1228, #1307).
  Výjimky bez brány reagují na chybu, ne na ticho: hlídka RSS feedů zpráv (#1451), protože zprávy
  vycházejí i o víkendu, a hlídač neplatného grantu tastytrade (#2103): výslovné `400 invalid_grant`
  se samo nespraví, hlásí se při vzniku a pak nejvýš jednou denně; přechodné chyby (5xx, síť) výjimku nemají.
- **Obchodní den, ne kalendářní.** `trading_session_date` i UTC klíče partic a OI archivu mají
  sobotu a neděli. Kdo na den váže US open, settle, publikaci OI nebo srovnání „proti předchozímu
  dni", ptá se jediného predikátu `compute/settle.is_trading_session` (frontend: protějšek
  `instrument/tz.isTradingSessionIso`; svátky NYSE z pravidel, #1308, ADR-0046), žádné lokální `weekday() < 5`
  ani `getUTCDay()` jako test obchodního dne; test na sobotu, neděli a pondělí proti pátku
  (#1241, #1307, #1309). Seance začíná 17:00 CT předchozího dne, takže leží ve dvou UTC particích:
  kdo hledá minuty téže seance, čte i předchozí partici (#1002, #1390).
- **Podezřelá hodnota na produkci**: issue a příčina hned, neodkládá se „až se to bude opakovat";
  oprava podle „Pořadí práce" (hned jen tamní výjimky). Demo/mock data nesmí prosáknout do UI.
- **Ověřuj na tvrdých datech**: metriku dohledej v kódu, stav issue z `gh issue view`, ne z paměti;
  cenzurovaná/neúplná data neextrapoluj.
- Explicitní chyby, ne tiché selhání; pacing chyby IBKR nikdy neshodí engine (SPEC kap. 8).
- **Minutový cyklus nečeká na nic delšího než sweep** (#1337, #1646): přetažená iterace = ztracená
  minuta ES i NQ. IO bez IBKR přes `background.BackgroundJob` nebo task; čtení z IBKR po dávkách do
  zbytku minuty (`advance_oi_archives`), nikdy souběžně se sweepem (100 lines).
- Skripty: před založením nového fix/probe/measure skriptu prohledej `scripts/`; nový ulož tam.
- **`docs/lessons-learned.md`**: před laděním problému ho projít (vzorce chyb se opakují); po opravě
  s netriviální příčinou přidat záznam; opakující se poučení povýšit na pravidlo sem nebo na kontrolu.
- Na produkčním Docker daemonu se **nebuildí mimo pauzu Globexu** (viz Prostředí a porty) — build shazuje
  daemon; přes den jen mergovat. Po každém deployi ověřit čerstvost image/kontejneru, ne HTTP 200.
  Co běží a na co se vrací, ber z kontejneru (`docker inspect`), nikdy z lokálního tagu: `latest`
  po nasazení s pinem ukazuje na jinou revizi (#1939).

## Principy návrhu a vývoje
**Od prvních principů (first-principles):**
- Při návrhu funkce nebo refaktoringu nejdřív pojmenuj fundamentální **vstupy, výstupy a stavové
  přechody** — bez ohledu na to, jak to dělá stávající kód nebo historická konvence.
- Zpochybni překomplikované vzory. Existuje-li přímé, atomické řešení bez mezivrstvy nebo další
  závislosti, navrhni ho jako **primární** variantu; složitější jen s vyčísleným důvodem.
- Specifikaci osekej na **minimum metadat** nutné pro danou logiku. Sloupec, endpoint, parametr
  nebo konfigurační klíč, který nikdo nečte, se nezakládá (YAGNI).
- **Sokratovská spolupráce:** je-li zadání obecné nebo předpokládá složité řešení, nejdřív pojmenuj
  1–2 předpoklady v zadání, které jde zjednodušit nebo vypustit — a teprve pak navrhni řešení.
  Upozorňuj na balast a zastaralé abstrakce (legacy vrstvy, mrtvé konfigurační klíče, duplicitní
  cesty k témuž datu).

**Kód:**
- **KISS / YAGNI** — nejjednodušší řešení, které splní zadání a testy; žádné „pro budoucí použití".
- **DRY** — jeden zdroj každé konstanty, vzorce a konvence (obchodní den, settle, seance → ADR-0023,
  `compute/marketclock.py`). Než napíšeš helper, hledej existující.
- **SOLID v praxi:** výpočty v `engine/compute/` jsou **čisté funkce** nad daty (testovatelné bez IO,
  vyměnitelný model — např. znaménkový model GEX jako strategie); IO (IBKR, tasty, PG, Parquet) žije
  v adaptérech a `storage/`; API jen čte storage a přeposílá push, nepočítá.
  Výjimka jen s ADR: hodnota, která by uložená zastarala nebo přišla pozdě, se počítá při čtení
  voláním **téže čisté funkce** jako zapisující job, bez kopie vzorce — významnost zpráv
  (ADR-0045 bod 5), dopad na kartě Breaking news (ADR-0059 bod 8), součty bloku „Denní setupy“
  (ADR-0064 bod 1).
- **Žádné workaroundy** — opravuj příčinu, ne symptom. Workaround je přípustný jen jako dočasný
  s issue na skutečnou opravu, označený v kódu odkazem na issue.
- **Fail fast, viditelně**: chybějící data = viditelná mezera se stářím, ne zmrzlá čísla (SPEC 3.7, #306).
- **Idempotence** jobů a zápisů (retro přepočty, archiv OI, verdikty) — opakované spuštění nesmí duplikovat.
- Rozsah změny = rozsah issue. Žádné drive-by refaktory; nález mimo rozsah → issue `nalez` podle „Pořadí práce".
- Stop loss v setupech se **nezvětšuje**; poučení z nevyšlé teze = přísnější podmínky vstupu.

## Rozhodování
- SPEC/ADR něco nepokrývá → **ADR** v `docs/adr/` (číslo navazuje) + PR s labelem `needs-decision`.
  Nerozhoduj mlčky.
- Každý bod k rozhodnutí předkládej jako **varianty s výhodami/nevýhodami a doporučením**.
  Doporučení se řídí: **rychlost** (latence UI, „kliknu a je hotovo") · **výkon** (notebook 16 GB,
  WSL 6 GB, 100 lines) · **relevance dat pro obchodní rozhodnutí** (point-in-time, stáří viditelně,
  mezera místo zmrzlých čísel, měřené > odhadnuté).
- Nejasné zadání → zeptej se, nehádej. Rozpor stávající funkce × funkce převzaté odjinud (referenční
  aplikace, článek, screenshot) → zeptej se; chování, na které je vlastník zvyklý, nepřepisuj mlčky.
- Odložená práce = **issue s `prio:P0–P3`** a `epic:*` labelem, ne poznámka v kódu nebo dokumentu.

## Pořadí práce (vlastník 14. 10. 2026, #1385)
- **Co je na řadě**, určuje blok **„Teď"** nahoře v těle běžící epiky (1–3 issues a termíny dne:
  pauza Globexu, releasy, připomínky). „Další krok" ve Stavu cituje položku z bloku, jinak
  „mimo pořadí — důvod".
- **Brána fáze je tvrdá:** sub-issue fáze se neimplementuje, dokud neplatí její „Začíná po".
  Výjimku dává jen vlastník výslovně; zapíše se do Rozhodnuto spolu s revizí pořadí týž den.
- **Nález mimo rozsah** = issue s labelem `nalez`, odkazem na zdroj a `prio:P3` (`prio:P2`,
  zkresluje-li čísla pro obchodní rozhodnutí); práce na něm až po triáži. **Hned** jen: výpadek
  nebo stojící sběr dat, data se kazí nebo ztrácejí, demo data v UI. Drobnost ve stejném souboru
  a vrstvě (≤ ~30 min) jde do téhož PR.
- **Nové zadání** během epiky = issue s labelem `zadani` bez `prio` a jednovětým potvrzením;
  rozbor a zařazení až v triáži, výjimka na výslovné „hned".
- **Triáž každou neděli** (trh zavřený), komentář `### Triáž (D. M.)` v epice: zavřít hotové
  a duplicity, nálezy sloučit do položek plánu nebo jim dát `prio`, zadání zařadit, termíny
  připomínek do bloku Teď, přepočítat pořadí a odhady; metrika týdne — PR v pořadí × mimo
  pořadí × boční, nálezy založené × zavřené.

## Jazyk
Komentáře, docstringy, dokumentace, commit zprávy, UI texty, issues: **česky**.
Identifikátory v kódu: **anglicky**. Při úpravě souboru zachovej jazyk okolí.
Tooltipy v UI: odrážky a `\n`, ne odstavec (vzor `ivRankTooltip`).

## Architektura (přehled — detail ADMIN-MANUAL kap. 1–8)
```
TWS/IB Gateway ─► engine (python -m gexlens_engine, minutový cyklus)
tastytrade DXLink ┘   ├─ ibkr/ connection, discovery, scheduler, underlying, mock
                      ├─ tasty/ dxFeed TimeAndSale, kotace, ad-hoc pohledy
                      ├─ compute/ gex, levels, walls, cumdelta, profile, setups, coach, …
                      └─ storage/ parquet_store, oi_archive, *_store (PG), retention
news-engine (python -m gexlens_news) ─► sentiment, klasifikace zpráv, signály, SentIndex
        │ Parquet (data/snapshots, derived, trades) + PostgreSQL
        ▼ HTTP push /internal/*
api (FastAPI, host :8010 → kontejner :8000) — REST + WS /ws/live; jen čte storage, nepočítá (výjimky ADR-0045/5, ADR-0059/8, ADR-0064/1)
        ▼
frontend (nginx :8080, React SPA) — heatmapa, profil, panely, playback, briefing, deník, stats
```
- Balíky: `gexlens_engine`, `gexlens_api`, `gexlens_news`; frontend `src/{heatmap,panels,profile,
  replay,setups,journal,stats,state,api,components}`.
- Partice: `data/snapshots/{sym}/{exp}/{den}.parquet`, `data/derived/…`, `data/trades/{sym}/{den}.parquet`;
  ad-hoc (equity) pohledy píší do `snapshots/`, `levels` pro ně nejsou.
- Docker bind mount je pomalý (~20 ms/soubor): endpointy nad particemi cachovat, měřit v kontejneru.

## Git & workflow
- Jedno issue = jedna větev `feat/{N}-slug` (nebo `fix/`), PR s `Closes #N`; Conventional commits
  česky (`feat(engine): …`, `fix(api): …`, `docs(adr): …`).
- **Velké funkce a epiky** (víc PR, nové rozhodnutí, syrové zadání): postup
  `.claude/skills/epika/SKILL.md`; malé opravy jdou běžným tokem.
- `main` je chráněný: jen PR, jen **squash merge** po zeleném CI aktuálního SHA →
  `scripts/merge-when-green.sh <PR>` (po push počkat ~60 s, `gh pr checks` musí checky vidět).
  `gh pr checks --watch` samotné nestačí (vrací 0 i při failu).
- Delší texty do `gh issue/pr comment` **vždy `--body-file`** (české uvozovky usekávají inline body).
- **Značka `[AI Agent]`** (vlastník 26. 10. 2026, #1698): agent píše pod účtem vlastníka, takže všechno,
  co zapíše na GitHub, začíná `[AI Agent]` — titulek nového issue i jeho změna
  (`[AI Agent] fix(engine): …`), první řádek těla issue a každé jeho úpravy, komentáře k issue a PR,
  těla PR a review (`[AI Agent] <role> · <model> · <D. M.>`, např. `[AI Agent] session · Opus 5.5 · 26. 10.`).
  Titulek PR značku nenese (při squash merge je to první řádek commitu). Text bez značky napsal
  vlastník; u textů před 26. 10. značka chybí a autora nepoznáš.
- Milestones M1→M5 (SPEC kap. 9) a dále roadmapa #629: neimplementuj napřed věci z pozdějších fází.
- **Definition of done** pro feature PR:
  1. testy (golden při změně výpočtu), lint, mypy, build zelené;
  2. dokumentace ve stejném PR: ADR při rozhodnutí; manuál (#628) při změně chování UI/konfigurace;
     SPEC kap. 11 (index rozšíření) při novém modulu;
  3. roadmapa #629 odškrtnuta / doplněna;
  4. u změny enginu, API nebo frontendu po dotazu vlastníka nasazení na produkci v pauze Globexu
     a ověření naživo (čerstvost image a kontejneru, ne HTTP 200).
- Repo je **veřejné**: žádná tajemství, osobní údaje ani interní zdroje inspirace v kódu, docs, issues
  a commitech.
