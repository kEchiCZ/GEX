# ADR-0003: Multi-instrument podpora enginu

**Stav:** přijato (2026-07-17, na přímý požadavek product ownera)
**Kontext:** SPEC v2.0 popisuje pipeline nad ES futures opcemi a v UI počítá
s watchlistem a přepínáním tickerů (kap. 7.1, 7.5), ale engine-side chování
pro více instrumentů nespecifikuje.

## Rozhodnutí

1. **Cílová sada instrumentů = `GEXLENS_SYMBOLS` (základ, default `ES`) ∪ watchlist z DB.**
   Watchlist edituje uživatel v sidebaru (CRUD /watchlist); engine ho čte každý
   `watchlist_poll_cycles`-tý minutový cyklus a pipeline startuje/zastavuje za běhu.
   Odebrání z watchlistu zastaví sběr; základ z konfigurace běží vždy.

2. **Pipeline per instrument, sweepy sekvenčně.** Každý podklad má vlastní
   `InstrumentPipeline` (discovery, denní obálka, scheduler cache, CumΔ tracker,
   OI archiv, 1m bary). Minutové cykly běží za sebou, takže špička market data
   lines zůstává jedna dávka (`batch_size`) bez ohledu na počet instrumentů —
   limit účtu (ADR-0001) se nedělí. Cena: cyklus trvá ~0.5 s × počet instrumentů,
   což se do minutového rytmu vejde i při stropu.

3. **Strop `max_instruments` (default 3).** Persistentní subskripce podkladu
   (mkt data + realtime bary) a rotační dávky rostou s počtem instrumentů;
   strop chrání lines rozpočet. Symboly nad strop se logují a neběží
   (priorita = pořadí: základ z konfigurace, pak watchlist).

4. **Podporované podklady: futures s FOP řetězcem** (ES, NQ, RTY, CL, GC, …).
   Multiplikátor a burza se čtou z contract details (žádná statická mapa).
   Akcie/indexy (STK/IND → OPT) zatím nepodporujeme — discovery podkladu hledá
   jen futures; nepodporovaný symbol vyvolá alert `instrument_error` a cooldown
   30 cyklů. Rozšíření na akciové opce by vyžadovalo vlastní resolver podkladu
   a validaci subskripcí dat (samostatné ADR, až bude potřeba).

5. **Selhání jednoho instrumentu neshazuje ostatní.** Výjimka v cyklu jednoho
   symbolu se zaloguje a pokračuje se dalším; setup chyby mají cooldown.
   Status pipeline se agreguje (Greeks/repair součty, lines max, pole `symbols`).

## Důsledky

- API a frontend se nemění (cesty i kanály jsou už per symbol).
- Retence a noční purge zůstávají globální; `oi_eod` se dál nikdy nemaže (R4).
- Alert `oi_missing` chodí per symbol.
- Retention disk limit platí souhrnně — více instrumentů = rychlejší růst dat;
  případné navýšení `disk_limit_gb` je na uživateli.

## Dodatek 2026-12-22: symbol mimo futures ve watchlistu obstará tasty (#2065)

Rozhodnuto 22. 12. (vlastník v #1385, issuecomment-7948520633, bod 4): „Qqq a další
instrumenty mimo futures by mělo obstarat tasty jelikož tam nenarazíme na market data
lines. … Tak to jen oprav aby to tasty zvládal.“ Mění bod 4: na serveru byl ve watchlistu
řádek QQQ a engine každých 30 cyklů zkoušel IBKR setup `Future(symbol='QQQ')` s alertem
`instrument_error`.

1. **Symbol mimo futures** (akcie, ETF, index; `ticker.is_futures`, kořeny
   `CME_FUTURES_ROOTS`) IBKR pipeline nedostane. `plan_instruments` ho vrací v `tasty`,
   do stropu `max_instruments` se nepočítá. Žádný setup, cooldown ani `instrument_error`;
   market data lines (ADR-0001 bod 4) se nespotřebují.
2. **Obstará ho tasty jako ad-hoc pohled (#206)**, jen trvalý: `AdhocViewer.pinned` ho drží
   bez TTL, dokud je ve watchlistu. Po odebrání ho příští `refresh` uklidí, pokud ho UI
   zrovna neprodlužuje jako běžný ad-hoc pohled. Obsah je stejný jako u ad-hoc pohledu:
   nejbližší živá expirace, minutové snapshoty, bar podkladu z mid kotace, bez levels,
   flows a CumΔ; UI ukazuje chip „ad-hoc · tastytrade“.
3. **Stínová tasty větev drží jen futures** (`shadow_target_symbols`). Řetěz do extended,
   široký OI a tisky podkladu jsou pro futures pipeline. QQQ ve watchlistu serveru jimi
   do 22. 12. odebíral 10 expirací QQQ do extended (snapshoty ±3 %, bez baru podkladu)
   a tisky podkladu (~15 600 za minutu), které nikdo nezapisoval.
4. Futures kořen mimo `CME_FUTURES_ROOTS` jde touto cestou taky. Rozšíření seznamu je
   jedna konstanta (`ticker.py`), stejná jako pro ad-hoc pohled.
