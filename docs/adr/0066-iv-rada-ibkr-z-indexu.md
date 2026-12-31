# ADR-0066: Řada IV z IBKR z indexu SPX/NDX místo front future

- **Stav:** **přijato 31. 12. 2026.** Vlastník zvolil variantu A z #1905 („A, ano smíš pro
  tentokrát“, včetně jednorázové sondy proti IB Gateway na PC). Varianty jsou v #1905
  issuecomment-8207113713, výsledek sondy v #1905.
- **Souvisí:** #871 (IV Rank, rozhodnutí 26. 8. 2026: primární IVR je percentil z řady IBKR),
  #1905 (nález), ADR-0028 (rank a percentil bez dosazeného defaultu).

## Kontext
Kolektor IV ranku (`engine/ivrank.py`) bral 30d IV podkladu z IBKR přes
`reqHistoricalData(whatToShow="OPTION_IMPLIED_VOLATILITY")` nad front future ES a NQ.
Řada byla od začátku kvantovaná po √252/400 ≈ 0,0397 (ES měsíce za sebou 0,1587, úlety 0,000
a NQ 9,223). Primární IVR v UI bylo proto od 29. 11. 2026 skryté.

- Dokumentace TWS API (Historical Bar Data, tabulka „Available Data per Product“) má u
  `OPTION_IMPLIED_VOLATILITY` pro futures **N**. Podporu mají akcie, ETF a indexy. IBKR na dotaz
  u futures odpoví, ale hodnoty ničím neručí.
- Čtení vinu nemá: kolektor bere `bar.close` beze změny, ib_async ho čte jako `float`.
- Sonda 31. 12. 2026 (`scripts/iv_history_probe.py`, clientId 917, jen historická data):
  SPX 251 barů a 67 různých hodnot, NDX 251 a 84, krok √252/10000 (0,16 p. b.). ES future
  252 barů a jen 7 hodnot (na mřížce 252/252), NQ future 11 hodnot a maximum 1,23.
- Indexová IV jako zástupce IV opcí na futures (řady za 26. 8.–30. 12. 2026, obchodní dny):
  SPX × tasty ES korelace úrovní 0,989 a změn 0,965, NDX × tasty NQ 0,910 a 0,673. Medián poměru
  k vlastní ATM IV z `oi_eod` je 1,00 (ES) a 0,99 (NQ), takže úroveň odpovídá opcím na ES/NQ.

## Rozhodnutí
1. Řada IBKR se bere z indexu: **SPX (CBOE) pro ES, NDX (NASDAQ) pro NQ**
   (`ivrank.IBKR_IV_INDEX` podle kořene produktu, také pro pinovaný kontrakt). Stejný request,
   bez market data linky. Roll pravidlo front kontraktu se na IV rank už nevztahuje.
2. Nová řada má zdroj **`ibkr_index`**. Řádky staré řady `ibkr` z front future v tabulce
   `iv_rank` zůstávají a nikdo je nečte (UI, `latest`, MCP). Smazat je lze jen na pokyn vlastníka,
   se zálohou PG. Díky tomu nasazení nepotřebuje zápis do PG a nová řada se nemíchá se starou.
3. První běh po startu enginu stáhne rok zpět (backfill), další běhy dotahují 10 dnů. Primární
   IVR se v UI zase ukazuje a Prémie (IV − HV) se zase počítá.

## Důsledky
- Rank a percentil jsou z roční řady primárního zdroje hned po nasazení.
- IV opcí na index není IV opcí na future. U NQ je shoda s tasty slabší (korelace změn 0,67),
  rozdíl konstrukcí ukazuje dál křížová kontrola tasty v tooltipu a v logu.
- Server (druhý username bez market data, ADR-0063 bod 8): historickou IV indexu sonda na serveru
  neměřila. Ověří se po nasazení podle řádků `ibkr_index` v `iv_rank` serveru. Když IBKR index
  odmítne, IVR na serveru zůstane „bez dat“ (viditelná mezera, žádný default).
- Produkt bez indexu v `IBKR_IV_INDEX` IBKR nevolá a zaloguje varování.
