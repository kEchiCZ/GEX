# GEXLens — Kompletní funkční a technická specifikace
**Verze 2.0 · 16. 7. 2026 · Autor zadání: Roman (ROHOR Studio)**

> Cíl: **plně funkční, spustitelná aplikace** (nikoli MVP) pro vizualizaci opčního positioningu (GEX/OI/Vol heatmapa) nad ES futures opcemi, s primárním datovým zdrojem **Interactive Brokers TWS/Gateway API** (sekundární brokerský zdroj s daty zdarma připuštěn v roli rozšíření/fallbacku, viz ADR-0025).

> **Role tohoto dokumentu (rev. 23. 9. 2026):** SPEC je **zmrazené zadání v2.0** — závazná rozhodnutí
> R1–R6 (kap. 0) a jádro M1–M5 (kap. 1–9). Kapitoly 3–8 se udržují jen tam, kde se mění jádro;
> pozdější rozhodnutí je mění přes **ADR** (`docs/adr/`, ADR má přednost před textem, na který se
> odkazuje). Moduly přidané po červenci 2026 tu nejsou popsané — jsou v **kap. 11 (index rozšíření)**
> s odkazem na ADR, epic issue a kapitolu manuálu. **Aktuální chování** systému popisují manuály
> (`docs/manual/ADMIN-MANUAL.md`, `docs/manual/UZIVATELSKY-MANUAL.md`).

---

## 0. Klíčová rozhodnutí (závazná)

| # | Rozhodnutí |
|---|---|
| R1 | Žádná MVP zjednodušení — všechny moduly ve finální podobě — *dočasná výjimka jen pro server Oracle do zaplacení subskripce druhého IBKR username: bez denního objemu a zpráv IBKR, konec po #1856, viz ADR-0063 bod 8* |
| R2 | Cum Δ s **plnou klasifikací agresora**: tok i čistý objem **jen ze strany agresora od burzy** (dxFeed `TimeAndSale`) pro aktivní i sekundární řetěz; objem bez tisku se stranou jde mimo tok, výpadek tastytrade větve = viditelná mezera, ne odhad — *revize ADR-0057 (16. 10. 2026; midpoint test zrušen, verdikt #1018); předtím ADR-0032 (3.–4. 9. 2026) s midpoint fallbackem, původně IBKR tick-by-tick hot zóna ATM ±15* |
| R3 | Retence intraday dat a tick dat: **14 dní** (denní Parquet partice, noční purge job) — *okno prodlouženo na 90 dní, viz ADR-0022* |
| R4 | **Výjimka: EOD snapshot Open Interest se archivuje bez časového limitu** (řádově KB/den, nenahraditelná data) |
| R5 | Datový zdroj výhradně IBKR (účet existuje); žádné placené externí feedy — *rozšířeno na brokerské účty s daty zdarma, primární zdroj zůstává IBKR, viz ADR-0025; dočasně na serveru Oracle do zaplacení subskripce druhého username data z tasty, konec po #1856, viz ADR-0063 bod 8* |
| R6 | Stack: Python 3.12 + ib_async (data engine), FastAPI + WebSocket (API), PostgreSQL (metadata + OI archiv), Parquet (snapshoty), React + TypeScript (frontend), canvas/WebGL heatmapa |

---

## 1. Účel a uživatelské scénáře

Aplikace odpovídá intradennímu traderovi ES/0DTE opcí na otázky:

1. **Kde jsou call/put walls** — dominantní koncentrace positioningu působící jako rezistence/support/magnet.
2. **Kde je zero-gamma (flip)** — hranice mezi režimem komprese (dealer long gamma) a expanze (short gamma) volatility.
3. **Jak se positioning vyvíjí v čase** — build-up/unwind během seance, viditelné v heatmapě čas × strike.
4. **Jaký je živý tok** — opční volume a kumulativní delta flow vs. statický OI.
5. **Replay** — přetočení celého dne zpět a přehrání vývoje.

Primární instrument: ES (E-mini S&P 500) futures opce, všechny weekly/EOM expirace. Sekundárně akciové/indexové opce (SPY, SPX, jednotlivé akcie z watchlistu) — architektura musí být instrument-agnostická.

---

## 2. Architektura

```
┌────────────────────────────────────────────────────────┐
│ TWS / IB Gateway (localhost:7496 live / 7497 paper)    │
└──────────────┬─────────────────────────────────────────┘
               │ ib_async (jediné socket připojení, clientId konfig.)
┌──────────────▼─────────────────────────────────────────┐
│ DATA ENGINE (Python, asyncio, samostatný proces)       │
│  • ConnectionManager (watchdog, reconnect, backoff)    │
│  • ChainDiscovery (řetězce, trading classes, expirace) │
│  • SubscriptionScheduler (rotace dávek, repair queue)  │
│  • DxTradeClassifier (TimeAndSale, celý řetěz, ADR-0032)│
│  • SnapshotWriter (1min konsolidace → Parquet)         │
│  • OIArchiver (EOD, PostgreSQL, bez retence)           │
│  • ComputeEngine (GEX, levels, walls, profily, CumΔ)   │
│  • RetentionJob (purge >90 dní, mimo OI archiv)        │
└──────────────┬─────────────────────────────────────────┘
               │ Parquet (snapshoty) + PostgreSQL (meta, OI)
┌──────────────▼─────────────────────────────────────────┐
│ API SERVER (FastAPI)                                   │
│  REST: /instruments /chains /snapshots /levels /replay │
│  WS:   /ws/live (push snapshotů, ceny, stavů)          │
└──────────────┬─────────────────────────────────────────┘
┌──────────────▼─────────────────────────────────────────┐
│ FRONTEND (React + TS, Vite)                            │
│  Heatmapa (canvas/WebGL) · Strike profil · Spodní      │
│  panely · Playback · Watchlist · Settings · Console    │
└────────────────────────────────────────────────────────┘
```

Engine a API server běží jako dva procesy (nebo jeden proces se dvěma asyncio task groupami — rozhodnutí v implementaci), frontend je SPA servírovaná FastAPI nebo samostatně.

---

## 3. IBKR datová vrstva

### 3.1 Připojení
- `ib_async`, host/port/clientId z konfigurace; `reqMarketDataType(1)` (live). Delayed data (typ 3) engine odmítne s chybovým stavem — Greeks z delayed dat nejsou spolehlivé.
- Watchdog: heartbeat, automatický reconnect s exponenciálním backoff (2→60 s), po reconnectu plná resubskripce. UI indikátor `Connected/Reconnecting/Disconnected` + port.
- Všechny API chyby logované do IBKR Console (viz 8.7) s error kódem a kontraktem.

### 3.2 Discovery opčního řetězce
- `reqSecDefOptParams` na podklad (ES futures → FOP, exchange CME/GLOBEX; akcie/indexy → OPT, SMART).
- ES weekly trading classes: `E1A–E5A` (po), … `E1E–E5E`? — **implementační úkol: enumerovat skutečné tradingClass z API**, minimálně denní weeklies (styl E1C–E5C), EOM (`EW`), kvartální (`ES`). Selektor expirace v UI zobrazuje tradingClass + datum.
- Rozsah strikes: konfigurovatelné pásmo ±X bodů od spotu (default ±200 pro ES, tj. ~180 strikes), s automatickým rozšířením, pokud se spot přiblíží k okraji na < 25 % pásma.

### 3.3 Rotační scheduler subskripcí (celý řetězec)
- Limit market data lines (default ~100) → řetězec se streamuje **v dávkách** (velikost dávky konfigurovatelná, default 80 kontraktů).
- Cyklus dávky: subskribuj → čekej na kompletní sadu (bid, ask, last, volume, tickOptionComputation s Γ/Δ/IV) nebo timeout (default 4 s) → ulož do in-memory cache → odsubskribuj → další dávka.
- **Repair queue:** kontrakty, které v dávce nedodaly kompletní data, jdou do fronty s retry (max N pokusů/sweep, pak označeny `stale` se stářím). UI zobrazuje `Greeks X/Y` a `Repair: retrying N incomplete strikes`.
- Priorita: ATM ± 30 strikes se sweepují každý cyklus, křídla každý k-tý cyklus (konfig.). Cíl: kompletní sweep řetězce ≤ 90 s.
- Vytížení lines zobrazováno ve stavové liště (`Greeks NN %`).

### 3.4 Klasifikace agresora per trade — dxFeed TimeAndSale (R2, ADR-0032, ADR-0057)
- Rozsah: **celý sbíraný řetěz** aktivní i sekundární expirace (obálka strikes podle `strike_range_points`) — žádná zóna; počet striků by byl mezi symboly nesymetrický (ES krok 5 b, NQ 10/5 b) a dxFeed nemá limit streamů (ADR-0032 doplněk 4. 9., ADR-0057 bod 6).
- Zdroj: dxFeed `TimeAndSale` přes tastytrade DXLink (ADR-0025/0027) — každý outright trade nese `aggressorSide` **od burzy** (CME tag 5797), `size`, `price`; bez limitu počtu streamů, pokrytí strany 99,95 % (měřeno #615).
- **Midpoint test se nepoužívá** (ADR-0057, verdikt #1018: jde proti ceně). Mimo tok jde tisk bez určené strany, tisk bez delty a objem bez tisku (kontrakt bez tisků v minutě s přírůstkem objemu, nohy spreadů, bloky); objem se dál měří jako rozklad (`printvol`, pokrytí). Výpadek tastytrade větve = viditelná mezera (4.5), ne odhad.
- Nohy spreadů v `TimeAndSale` nejsou: CME pro legy spread tradů nevysílá Trade Summary, jen objem. CumΔ je tedy čistě outright agrese; strukturovaný objem se měří zvlášť (#1007). Rozsah řady je proto 0,2–0,4× dřívější midpoint řady (#1018).
- Původní návrh (IBKR `reqTickByTickData` hot zóna, limit 5 streamů dle ADR-0001) se nikdy nenapojil a byl 3. 9. 2026 nahrazen — ADR-0032.

### 3.5 Open Interest
- FOP: generic tick `588` (futures OI, tickType 86); akciové opce: generic tick `101` (tickTypes 27/28). Chování 588 na FOP ověřit na účtu (issue) — fallback EOD hodnota z burzy přes reqMktData snapshot ráno.
- OI se mění 1× denně → engine ukládá **EOD/ranní OI snapshot per strike per expirace do PostgreSQL, navždy (R4)**. Intradenní vrstva „změny positioningu" = volume, ne OI.

### 3.6 Podkladová data
- ES kontinuální/aktivní kontrakt: `reqRealTimeBars` (5 s) agregované na 1 min + `reqHistoricalData` backfill 1min barů pro aktuální den a 14 dní zpět.
- Pacing guard: globální rate limiter historical requestů (≤ 60/10 min, identické requesty deduplikované, fronta s prioritou).

### 3.7 Stavové indikátory datového pipeline (UI kontrakt)
- `Greeks X/Y`, `OHLC X/Y` (progres backfillu), `Repair: retrying N…`, `Opts: a/b  All: c/d` (subskripční kanály), `Greeks NN %` (vytížení lines), obsazení disku, `● Live HH:MM:SS` / `Stale`.

---

## 4. Výpočetní jádro

### 4.1 GEX
Pro strike K, stranu s ∈ {C, P}, multiplikátor M (ES=50, MES=5, akciové opce=100), spot S:

```
GEX_1pt(K,s)  = Γ(K,s) · OI(K,s) · M                 [$ delta-hedge / 1 bod]
GEX_1pct(K,s) = Γ(K,s) · OI(K,s) · M · S² · 0.01     [$ / 1 % pohyb]
NetGEX(K)     = GEX(K,C) − GEX(K,P)                  [naivní dealer model]
TotalGEX      = Σ_K NetGEX(K)
```
Naivní model (dealeři long call gamma, short put gamma) je default; rozhraní ComputeEngine musí umožnit výměnu znaménkového modelu (strategy pattern) pro budoucí flow-based odhad.

### 4.2 Levels
- **Flip (zero gamma):** kumulativní NetGEX od nejnižšího striku; nulový průchod lineárně interpolován mezi sousedními strikes.
- **Call Wall:** argmax_K NetGEX(K) pro K nad spotem; **Put Wall:** argmin_K NetGEX(K) pod spotem.
- **Centroid (HVL):** Σ(K·|NetGEX(K)|)/Σ|NetGEX(K)|.
- Levels se přepočítávají každý snapshot a ukládají jako časová řada (pro vykreslení jejich vývoje v heatmapě — „GEX Levels" checkbox).

### 4.3 Heatmap metriky (Mode)
Per snapshot t, strike K (vol = kumulativní denní volume do času t; ΔVol = přírůstek za minutu):

| Mód | Definice |
|---|---|
| OI | OI(K,C), OI(K,P) — dvě barevné vrstvy |
| Vol OTM | vol(K,C) pro K>S; vol(K,P) pro K<S |
| Vol ITM | doplněk OTM |
| Vol ± | vol(K,C) − vol(K,P) (znaménko → barva) |
| OI+OTM | normalizované w₁·OI + w₂·volOTM (w default 0.6/0.4, konfig.) |
| OI−ITM | OI(K,s) − volITM ekvivalent (odečtení uzavíraného ITM toku) |
| OI±All | OI(K,C) − OI(K,P) |

Škály (Scale): `Linear v · √v · ln(1+v) · v^(1/3)`; normalizace na p99 hodnotu viditelného okna (robustní vůči outlierům), přepínatelně na globální max.

### 4.4 Walls módy (linie)
- **Peak:** per t argmax_K metriky, zvlášť call/put vrstva.
- **Center:** vážené těžiště per t a vrstva.
- **Smooth:** EMA(Peak, span 15 min).
- **Flip:** zero-gamma řada z 4.2.
- **Ridge:** lokální maxima profilu per t (prominence filtr), spojená mezi sousedními t nejbližším strikem → více souběžných hřebenů.

### 4.5 Cum Δ — plná klasifikace agresora (R2, ADR-0057)
```
Celý sbíraný řetěz (dxFeed TimeAndSale, ADR-0032, ADR-0057):
  za každý trade: sign = aggressorSide (BUY → +1, SELL → −1, jinak mimo tok)
  flowΔ += sign · size · Δ(K,s) · M
  net(K,s) += sign · size              (čistý objem; FA odhad OI ho od v6 nečte — ADR-0061)

Objem bez tisku se stranou (1min, ΔVol(t,K,s) = vol(t) − vol(t−1)):
  jen rozklad objemu (printvol, pokrytí), do flowΔ ani net nevstupuje

CumΔ(t) = Σ_{τ≤t} flowΔ(τ)     (reset na začátku obchodního dne, konfig. session start)
```
Δ(K,s) se bere z posledního platného Greeks snapshotu daného kontraktu (u tisku z tasty greeks). Minuta bez tisků za běžící trade větve má flowΔ = 0. Minuta, ve které trade větev neběžela po celou minutu (výpadek tastytrade; i částečná minuta je prázdná celá), má flowΔ i CumΔ prázdné (mezera, ne nula ani poslední hodnota); po mezeře CumΔ pokračuje od poslední měřené úrovně a mezera zůstává vidět (ADR-0057 bod 3). Panel Cum Δ vykresluje řadu jako plochu nad/pod nulou.

### 4.6 Strike profil (pravý panel)
```
Profile(K) = [volC(K)·|ΔC(K)| + w·OIC(K)·|ΔC(K)|] − [volP(K)·|ΔP(K)| + w·OIP(K)·|ΔP(K)|]
```
Skládané pruhy: složka Vol a složka OI Δ vizuálně odlišené odstínem; dropdown `Vol + OI Δ` přepíná varianty (jen Vol / jen OI Δ / kombinace). Call doprava (teal), Put doleva (červená), symetrická osa, zoom 1×/2×/4×. Tooltip: strike, OI C/P, vol C/P, NetGEX, vzdálenost od spotu.

---

## 5. Storage a retence

### 5.1 Parquet snapshoty
- Partice `data/snapshots/{symbol}/{expiry}/{YYYY-MM-DD}.parquet`, řádek = (ts_min, strike, right) se sloupci: bid, ask, last, volume, iv, delta, gamma, theta, vega, oi, stale_age.
- Trade printy z dxFeed: `data/trades/{symbol}/{YYYY-MM-DD}.parquet` (ts, streamer_symbol, price, size, aggressor, spread_leg, eth) — #795; původní `data/ticks/` z IBKR hot zóny zrušeno (ADR-0032).
- Odvozené řady (levels, walls, CumΔ, flowΔ): `data/derived/…` — počítané při zápisu, replay je nečte znovu z raw dat.

### 5.2 Retence (R3, R4)
- Noční job (konfig. čas po zavření US): smaž partice `snapshots/`, `ticks/`, `derived/` starší **90 kalendářních dní** (ADR-0022; původní R3 mělo 14 — prodlouženo kvůli backtestům prahů a prohlížení starších dnů v UI).
- Rozsah startovního backfillu barů je samostatný (`bars_backfill_days`, 14 dní) — nezávislý na retenci, viz ADR-0022.
- **OI archiv v PostgreSQL se NIKDY nemaže** (tabulka `oi_eod(symbol, expiry, strike, right, date, oi)`).
- Stavová lišta zobrazuje obsazení disku; konfigurovatelný hard limit s alertem.

### 5.3 PostgreSQL
Tabulky: `instruments`, `expiries`, `oi_eod`, `watchlist`, `alerts`, `annotations`, `settings`, `engine_status_log`.

---

## 6. API (FastAPI)

### REST
- `GET /instruments` · `GET /instruments/{sym}/expiries`
- `GET /snapshots/{sym}/{expiry}?date=&from=&to=&mode=&scale=` — matice pro heatmapu (binárně/Arrow pro výkon)
- `GET /levels/{sym}/{expiry}?date=` — časové řady flip/walls/centroid
- `GET /profile/{sym}/{expiry}?ts=` — strike profil k okamžiku
- `GET /flow/{sym}?date=` — Vol, OptVol, CumΔ řady
- `GET /replay/{sym}/{expiry}/{date}` — kompletní denní balík pro playback
- `GET /candles/{sym}?tf=W|D|240|60|15&limit=` — svíčky vyšších timeframů z 1min barů (D = Globex seance, W z denních, intradenní koše od otevření seance; ADR-0035, #1089)
- `GET /news/reactions/typical?symbol=` — medián |ret_bp| naměřených reakcí per kategorie scheduled eventů (okna 5/15/60 min, n ≥ 10; #1090)
- `GET /briefing/verdicts?symbol=&days=` — uložený verdikt dne per seance × symbol; zapisuje jen engine před US openem (stráž #1585, #1595), `POST` odstraněn; podklad vyhodnocení #1091; ADR-0035
- `GET /briefing/verdicts/stats?symbol=&days=` — track record verdiktů: zásah per verdikt a souhlas per složka hlasování, Wilson LB, brána n ≥ 30 (#1091)
- `GET /status` — stav pipeline (greeks progress, repair, lines, disk)
- CRUD `/watchlist`, `/alerts`, `/annotations`, `/settings`

### WebSocket `/ws/live`
Kanály: `price.{sym}` (tick), `snapshot.{sym}.{expiry}` (1min delta update heatmapy — jen změněné buňky), `levels.*`, `flow.*`, `status`, `news`, `alerts`. Klient subskribuje kanály zprávou; server pushuje.

---

## 7. Frontend

### 7.1 Layout
Levý sbalitelný sidebar (Dashboard, Watchlist s % změnami, IBKR Console, Theme, Settings, Sign out, verze) · hlavička instrumentu (ticker, název, last + změna, selektor expirace, datum, Live indikátor, notifikační zvonek s badge) · řádek timeframe (Intraday/Daily, 1m/5m/15m) · řádek přepínačů (Dyn GEX, GEX Levels, Sessions, Vol/Opt Vol/Delta, Vol+OI Δ, News) · hlavní plocha.

### 7.2 Heatmapa (canvas/WebGL)
- Render ~180 strikes × 1440 min při 60 fps pan/zoom; barevné vrstvy call (zelená) / put (červená), styl **Gradient** (bilineární interpolace) / **Blobs** (gaussovský kernel kolem koncentrací). *(Rev. 2026-10, ADR-0047 bod 6: „60 fps“ nahrazují měřitelné cíle — p95 snímku ≤ 33 ms při pan/zoom na 1m, medián ≤ 16,7 ms na 5m jako cíl; měří měřič #1409.)*
- **Contours Off/Major/All:** marching squares nad vyhlazeným polem, **obě strany zvlášť** (kladná i záporná struktura, #570). Prahy jsou **podíl síly, ne kvantily**: Major = 2 izolinie na 65 % a 95 % z p99 absolutní hodnoty strany, All = 40 % a 70 %; jmenovatel p99 se počítá **per strana** (při dominanci jedné strany by slabší jinak neměla čáru) a **nad transformovaným polem** (po aplikaci škály), takže kontury sedí na barvy. Konstanty `CONTOUR_MAJOR`/`CONTOUR_ALL`; bílé přerušované, záporná strana stejným stylem. *(Rev. 2026-08-12, #571 + #570: původní kvantilové prahy p75/p90 + 5 úrovní odpovídaly na „kolik buněk je slabších", ne „jak silná je brzda" — práh plaval mezi dny a All kreslilo 5 čar, viz #238.)*
- Overlay: 1m cenová křivka (up/down tick barevně), sessions markery (konfig. seznam světových seancí s popisky), GEX Levels linie, Walls linie dle módu, značka aktuální ceny na pravé ose, timestamp dat.
- Crosshair synchronizovaný se spodními panely a strike profilem; tooltip buňky (čas, strike, hodnoty metrik).

### 7.3 Strike profil, spodní panely, playback
- Dle 4.6; spodní panely Vol / Opt Vol (C/P barevně) / Cum Δ, individuálně vypínatelné, sdílená osa X.
- Playback: slider přes celý den + ▶ s rychlostmi 1×/5×/20×; tažení synchronně přetáčí heatmapu, profil i panely; doraz vpravo = návrat na live stream.

### 7.4 Anotace
Nástroje šipka / linie / freehand, výběr barvy, mazání; persistence per instrument+den (API `/annotations`).

### 7.5 Ostatní obrazovky
- **Dashboard:** karty watchlistu (cena, %, mini NetGEX profil, vzdálenost k walls, stav dat).
- **IBKR Console:** log API událostí a chyb, správa připojení (host/port/clientId, reconnect tlačítko), přehled subskripcí a repair fronty. *(Samostatná obrazovka zrušena — sloučeno do Settings, viz uživatelský manuál kap. 12.)*
- **Settings:** IBKR parametry, rozsah strikes, velikost dávky, retence/disk limit, výchozí módy vizualizace, seznam seancí + časová zóna, definice alertů, téma Dark/Light, jazyk (CZ/EN).
- **Notifikace/News:** alert engine (cena × flip/wall cross, změna dominantního striku, skok CumΔ o konfigurovatelný práh, výpadek spojení, disk limit); news headline feed (zdroj: IBKR news subscription, je-li na účtu — jinak modul skrytý).

---

## 8. Nefunkční požadavky

| Oblast | Požadavek |
|---|---|
| Latence | Změna módu/škály < 100 ms včetně kontur (data v paměti klienta); minutový update jako jedna úloha < 250 ms; live tick < 250 ms end-to-end; načtení dne a přepnutí symbolu podle ADR-0047 bod 7 *(Rev. 2026-10, ADR-0047)* |
| Sweep | Kompletní řetězec ≤ 90 s; trade printy celého řetězu real-time (dxFeed) |
| Integrita | Každá buňka heatmapy nese stáří dat; stale > 5 min vizuálně odlišeno |
| Odolnost | Reconnect bez ztráty intraday dat; pacing chyby nikdy neshodí engine |
| Objem | ~30–60 MB/den; 14denní okno < 1 GB; OI archiv růst ~KB/den |
| Bezpečnost | Vše lokální; žádná telemetrie; API bind na localhost (konfig.) — *na serveru přístup jen v tailnetu, loopback bind beze změny, viz ADR-0063 bod 9* |
| Testy | Jednotkové testy výpočtů proti golden datasetu; integrační test enginu proti ib_async mocku; e2e smoke |
| Provoz | Jeden příkaz start (docker compose nebo `make run`); engine schopný headless běhu u IB Gateway |

---

## 9. Fáze dodávky (milestones)

1. **M1 Datová vrstva** — připojení, discovery, scheduler+repair, OI archiv, storage+retence (hot zóna z původního plánu nahrazena dxFeed — ADR-0032). Výstup: data tečou a ukládají se, CLI status.
2. **M2 Výpočty** — GEX, levels, walls, metriky, CumΔ s klasifikací, profily. Výstup: testovaný ComputeEngine + golden testy.
3. **M3 API** — REST+WS, replay endpoint.
4. **M4 Frontend** — layout, heatmapa, profil, panely, playback, sessions.
5. **M5 Provozní celek** — dashboard, console, settings, alerty, anotace, packaging, dokumentace.

## 10. Otevřené technické ověřovací body (řešené jako první issues)
1. Skutečné tradingClass ES weeklies z `reqSecDefOptParams`.
2. Chování generic ticku 588 (OI) na FOP na Romanově účtu.
3. Limit souběžných tick-by-tick streamů na účtu — změřeno 5 (ADR-0001); po ADR-0032 bez použití.
4. Limit market data lines na účtu (velikost dávky).

---

## 11. Index rozšíření po v2.0 (rev. 26. 9. 2026)

Moduly, které zadání v2.0 neobsahuje. SPEC je pro ně jen rozcestník; **zdroj pravdy je uvedené ADR
(rozhodnutí) + kapitola manuálu (aktuální chování) + epic issue (zadání a stav)**. Nový modul =
nový řádek v této tabulce ve stejném PR (viz `AGENTS.md`, Definition of done).

| Modul | Rozhodnutí (ADR) | Zadání / epic | Aktuální popis |
|---|---|---|---|
| Multi-instrument (ES, NQ, …), pásmo strikes, ticker vs. kontrakt | 0002, 0003, 0041 | #629 | ADMIN kap. 4–5 |
| tastytrade / dxFeed jako sekundární zdroj; klasifikace agresora celého řetězu (R2) | 0025, 0027, 0032, 0057 | #610, #615, #1459 | ADMIN kap. 5, 11 |
| Equity ad-hoc pohled (SPY, QQQ, akcie) přes tastytrade | 0025 | #206 | ADMIN kap. 5 |
| Konvence obchodního dne a settle; kvartální roll a SOQ; pozdní start | 0023, 0024, 0039 | — | USER kap. 6, 8b |
| Retence 90 dní; věčný archiv učicích dat; rozlišení sběru extended expirací | 0022, 0029, 0058 | #437, #1338 | ADMIN kap. 5, 6 |
| Zmrzlé kotace (stáří dat v každé buňce) | 0015 | #306 | USER kap. 15 |
| Dyn GEX pole, projekce do settle, sekundární zeď, dominance zdí, flow-adjusted GEX | 0006, 0008, 0009, 0010, 0011, 0061 | #629 | USER kap. 5, 18 |
| Volatilitní režim (bez VIX), IV rank, tendence, gamma útes, EM respect, stav „tenká mapa" | 0028 | #394, #576, #1245 | USER kap. 4, 11f, 18 |
| Setup detektor, signály, track record, parameter store, walk-forward, risk framework | 0004, 0020, 0021, 0030, 0033, 0034, 0038 | #794, #453 | USER kap. 11d; ADMIN kap. 12 |
| SentimentLens: news-engine, zdroje (IBKR news, ForexFactory, Reddit, CNN F&G), dedup, vlny, SentIndex, per-symbol, reakce trhu, klasifikace v2 a jedna definice významnosti | 0012–0014, 0016–0019, 0026, 0031, 0036, 0037, 0043, 0045, 0059 | #561, #566, #740, #1293 | USER kap. 11c, 14; ADMIN kap. 12 |
| Ohlášené releasy: očekávaný pohyb ES/NQ před releasem, registr předem stanovených hypotéz a jejich živý track record | 0044 | #1296 | USER kap. 14, 11d; ADMIN kap. 6, 7, 12 |
| Briefing: trend napříč TF, verdikt dne, ranní checklist | 0035 | #1089–#1091, #1241, #1585, #1595 | USER kap. 11f, 11g; ADMIN kap. 5 „Verdikty dne“ |
| Plán opce QQQ 1DTE ze scénáře dne (vstup, SL a TP podle podkladu, graf, Telegram, track record) | 0062 | #1738 | ADMIN kap. 5 „Plán opce QQQ ze scénáře dne“ (snímky řetězu QQQ v 9:15 a 9:31 ET `tasty/plan_chain.py`, #1768, #1740; čistá funkce, #1741; vznik v 9:15 ET `option_plan_job.py` a tabulka `option_plans`, #1742; přecenění v 9:31 ET, #1769; odběr kontraktů plánu a podkladu do close `tasty/plan_quotes.py`, #1747; vyhodnocení po close `option_plan_eval.py` a `compute/option_plan.evaluate_option_plan`, #1748; živý stav a upozornění `option_plan_live.py` a `compute/option_plan.live_transitions`, #1757), ADMIN kap. 6 (partice `derived/QQQ/option_quotes`, #1747; `option_plans.result`, #1748; `option_plans.live_alerts`, #1757), ADMIN kap. 7 (`GET /option-plans`, parametry účtu v `/settings`, #1743; `live_alerts` v `GET /option-plans`, #1841; `GET /option-plans/{id}/image`, #1744; `GET /option-plans/stats`, #1748), ADMIN kap. 5 (PNG plánu a záložní graf NQ v podprocesu API `api/plan_chart.py` a `api/chart_render.py`, matplotlib, #1744), USER kap. 10 „Plán opce QQQ — vyhodnocení a track record“ (#1748), ADMIN kap. 5 „Fotky na Telegram“ (`api/push_photos.py`, `sendPhoto` v `api/push_telegram.py`, #1745), USER kap. 14 „Fotky“ (#1745) a tabulka alertů „Průběh plánu opce QQQ“ (#1757), USER kap. 10 a 11d „Plán opce — track record“ ve Stats (`components/OptionPlanStatsSection.tsx`, #1749), USER kap. 10 „Plán opce QQQ — karta v Briefingu“, 11f a 13 (karta plánu v Briefingu `components/OptionPlanCard.tsx`, účet plánu v Settings `components/OptionPlanAccountSettings.tsx`, #1746); naměřené goldeny 16. 11. (#1750) a 24. 11. s porovnáním odeslaných `live_alerts` (#1859) v `test_option_plan_measured_1750.py` (ADMIN kap. 5) |
| Denní setupy „Slabý závěr“ (měřený setup mimo intradenní mechaniku: vlastní záznam a záložka na stránce Setupy) — **zatím rozhodnutí, definice v1, čisté funkce pravidla, úložiště, úloha na pozadí (vypnutá do prvního výpočtu) a zjištění přepnutí kontraktu s ověřením hranice rollu, čtecí endpoint bloku a záložka nad ním, definice tří pravidel v2, stav jejich podmínek u signálu v1 (`compute/daily_setup_positioning.py`), jeden popisný běh pravidel na historii 20. 7. až 25. 11. 2026 (`docs/research/2059-slaby-zaver-v2-popisny-beh.md`) a karty tří pravidel v2 se srovnáním vzalo × vynechalo × bez dat v endpointu a záložce; první výpočet přijde s fází 5** | 0064 | #2039, #2054, #2094, #2055, #2056, #2057, #2113, #2058, #2126, #2059, #2127 | `docs/research/2039-denni-setup-slaby-zaver.md`; čisté funkce `compute/daily_setups.py` (bar dne, pravidlo, plnění, denní řada, verdikt); vstup jen na první minutě dalšího baru podle rozvrhu a jen když byl den signálu uzavřen před ní, jinak neprovedený signál s důvodem; záznam v PG `daily_setup_*` (`storage/daily_setups_store.py`) a úloha `daily_setups.py` nad uloženými minutami (`GEXLENS_DAILY_SETUPS_ENABLED`); přepnutí kontraktu zjišťuje úloha z kontraktu běžící pipeline a hranici s mezerou měří z minutové historie obou kontraktů v IBKR (`compute/daily_setup_rolls.py`, `ibkr/contract_history.py`), minuty jiného kontraktu se nepoužijí; blok čte `GET /daily-setups` (`api/daily_setup_routes.py`, ADMIN kap. 5 a 7) a ukazuje ho záložka „Denní setupy“ (`frontend/src/components/DailySetups.tsx`, ADMIN kap. 8); pravidla v2 jsou výběry z obchodů v1 (`trades_by_state`), jejich karty a srovnání skupin počítá API při čtení funkcemi karty v1, bez verdiktu |
| Deník tradera, Traders mode, paper účet v aplikaci | 0040 | #1187 | USER kap. 11e |
| Trading kouč (vyhodnocení chyb, smyčka zlepšování setupů) | 0030, 0033, 0034 | #1187, #1244 | USER kap. 11d–11e |
| Persistence UI voleb, provizorní bar, deep-linky | 0005, 0007 | — | USER kap. 13, 16 |
| Autopilot M8 (exekuce strategií) — **zatím jen zadání** | *ADR čeká (#925)* | #924–#934 | — |
| Provoz: dev/prod stack, zálohy, bezpečnostní CI; dva stroje (PC a Oracle Cloud ARM), vždy jeden aktivní — synchronizace, přepnutí, zálohy za aktivním strojem | 0063 | #696, #542, #1094, #1799, #1800, #1804, #1847, #1848 | ADMIN kap. 3, 4, 5, 6, 7, 9, 10, 13, 14 |
| Měřič výkonu grafu (snímky, dlouhé úlohy, počítadla vykreslení, export) | 0047 | #1385, #1386, #1274 | ADMIN kap. 8 |
