# Slabý závěr v2: audit dat positioningu k okamžiku rozhodnutí a kandidáti pravidla (#2046)

> Fáze 4a z #2039, 18. 12. 2026. Varianta v2 denního setupu „Slabý závěr“ má k signálu v1 přidat
> podmínku z opčního positioningu. Tady je jen audit: jaká data o řetězu další seance jsou ve chvíli
> rozhodnutí k dispozici, jak jsou stará a jak často by která podmínka platila. **Žádný obchod, žádný
> stav IBS a žádný výnos** — skript o pravidle v1 neví nic. Výnos podmíněný positioningem se spočítá
> až po volbě pravidla vlastníkem a jeho zápisu do `main` (fáze 4b), jedním popisným během.

## Shrnutí

- **Data jsou.** Řádek `levels` řetězu další seance je k rozhodnutí dostupný ve 103 ze 107 seancí
  (96 %), s mediánem stáří 0 až 2 minuty. Čtyři chybějící seance jsou týden prosincového rollu.
- **Původní kandidát (b) „závěr drží nad put wall“ není podmínka.** Put wall je z definice strike
  pod cenou, takže závěr je nad ní v 97 až 100 % seancí. Stejný záměr jde splnit put wall řetězu
  téže seance, jak byla známá při US openu: závěr nad ní je v 78 % seancí ES a 72 % NQ.
- **Flip chybí ve víc než polovině seancí** (55 až 58 ze 103). Gamma režim proto musí číst jedinou
  definici aplikace `gex_regime` (flip, a bez něj znaménko total GEX); ta jde vyhodnotit ve 101 až
  103 seancích. Kladný je jen ve 21 % seancí ES a 39 % NQ.
- **Max pain řetězu další seance** je k rozhodnutí jen na konci seance Globexu (17:00 ET), ne v settle,
  a souvisle až od 7. 10. 2026: 45 seancí. V settle ho log má ve 2 seancích ze 107.
- **Historie na výběr z výsledků nestačí.** 107 seancí je asi 15 signálů v1 na instrument, 45 seancí
  s max pain asi 7. Kandidát se proto volí podle mechanismu a dostupnosti dat, ne podle výnosu.
- **Doporučení:** kandidát B („závěr nad put wall dne“). Varianty jsou v oddíle Kandidáti.

## Co se měřilo

- Období: obchodní seance 20. 7. až 17. 12. 2026 (107 seancí podle `is_trading_session`), ES a NQ.
- Pro seanci D je „řetěz další seance“ expirace v nejbližší další obchodní seanci.
- Dvě zvažované chvíle rozhodnutí (ADR-0064 bod 3, návrh v PR k #2045, čeká na volbu vlastníka):
  **settle** (16:00 ET, zkrácená seance 13:00 ET) a **konec** seance Globexu (17:00 ET, zkrácená
  seance 13:15 ET).
- Řádek se štítkem minuty vzniká až po jejím konci. K rozhodnutí v čase T se proto čte poslední řádek
  s časem ≤ T − 1 minuta; jeho stáří je T − (čas řádku + 1 minuta).
- Čte se: `data/derived/{symbol}/{expirace}/levels/{den}.parquet` (flip, call wall, put wall, total
  GEX), `data/derived/{symbol}/features/{den}.parquet` (max pain, jen pro aktivní řetěz) a závěr
  seance z minutových barů (close poslední minuty před settle).
- Skript: `scripts/audit_positioning_v2_2046.py`, test `engine/tests/test_audit_positioning_v2_2046.py`.

## Pokrytí

Sloupce s lomítkem jsou settle / konec.

**ES**

| Měsíc | Seancí | S řádkem `levels` | Stáří řádku medián (min) | Stáří nejvíc (min) | Starší než 15 min | Flip chybí | S max pain |
|---|---|---|---|---|---|---|---|
| 2026-07 | 10 | 10 / 10 | 1 / 2 | 54 / 114 | 1 / 3 | 6 / 5 | 0 / 0 |
| 2026-08 | 21 | 21 / 21 | 2 / 1 | 382 / 442 | 1 / 1 | 10 / 9 | 0 / 0 |
| 2026-09 | 21 | 21 / 21 | 0 / 1 | 352 / 412 | 2 / 1 | 11 / 11 | 1 / 2 |
| 2026-10 | 22 | 22 / 22 | 1 / 0 | 341 / 401 | 1 / 1 | 12 / 12 | 0 / 16 |
| 2026-11 | 20 | 20 / 20 | 1 / 0 | 18 / 19 | 1 / 1 | 14 / 14 | 0 / 19 |
| 2026-12 | 13 | 9 / 9 | 1 / 0 | 2 / 61 | 0 / 2 | 5 / 5 | 1 / 8 |
| **Celkem** | 107 | 103 / 103 | | | 6 / 9 | 58 / 56 | 2 / 45 |

**NQ**

| Měsíc | Seancí | S řádkem `levels` | Stáří řádku medián (min) | Stáří nejvíc (min) | Starší než 15 min | Flip chybí | S max pain |
|---|---|---|---|---|---|---|---|
| 2026-07 | 10 | 10 / 10 | 1 / 2 | 54 / 114 | 1 / 3 | 6 / 6 | 0 / 0 |
| 2026-08 | 21 | 21 / 21 | 2 / 1 | 383 / 443 | 1 / 1 | 9 / 10 | 0 / 0 |
| 2026-09 | 21 | 21 / 21 | 1 / 1 | 352 / 412 | 2 / 1 | 10 / 11 | 1 / 2 |
| 2026-10 | 22 | 22 / 22 | 1 / 0 | 341 / 401 | 1 / 1 | 12 / 15 | 0 / 16 |
| 2026-11 | 20 | 20 / 20 | 1 / 0 | 21 / 20 | 1 / 1 | 11 / 10 | 0 / 19 |
| 2026-12 | 13 | 9 / 9 | 1 / 0 | 2 / 61 | 0 / 2 | 7 / 6 | 1 / 8 |
| **Celkem** | 107 | 103 / 103 | | | 6 / 9 | 55 / 58 | 2 / 45 |

Co v tabulkách je:

- **Chybějící seance (4 na symbol):** 11., 14., 15. a 16. 12. 2026, týden prosincového rollu. Od dne
  rollu (10. 12.) jede pipeline na březnovém kontraktu a denní řetězy dobíhajícího kontraktu se
  nesledují (ADR-0039 bod 1). U ES má řetěz 16. 12. složku, ale ne partici dne 15. 12. V září týden
  rollu úplný byl; pravidlo rollu osm dnů před expirací platilo poprvé v prosinci. Čeká se, že se to
  zopakuje každý kvartál (příště kolem 11. 3. 2027).
- **Řádky starší než 15 minut** jsou výpadky sběru (například 18. 8., 4. 9. a 9. 10. 2026, stáří
  hodiny). V settle jich je 6, na konci seance 9.
- **Flip chybí**, když kumulativní profil řetězu neprochází nulou (`compute/levels._flip`). Není to
  výpadek dat.
- **Max pain** má log `features` jen pro aktivní řetěz. Řetěz další seance se aktivním stává minutu
  po settle (#1331, souvisle od 7. 10. 2026), proto je max pain k dispozici až na konci seance. Od
  8. 10. ho má 42 ze 46 seancí s řádkem `levels` (chybí 9. 10., 30. 10., 5. 11. a 10. 12.). Medián
  stáří je 0 minut, nejvíc 48.
- **Put wall dne** (řetěz téže seance při US openu) chybí v 7 seancích: 8. 9., 17. 9. a 11. až
  17. 12. 2026.
- Závěr seance z barů nechybí v žádné seanci.

## Jak často podmínky platí

Přes všechny seance, ne jen po slabém závěru. „Jde vyhodnotit“ je počet seancí ze 107, kde jsou
všechny vstupy podmínky.

| Podmínka | Čte | Jde vyhodnotit: ES / NQ | Platí: ES | Platí: NQ |
|---|---|---|---|---|
| Kladný gamma režim řetězu další seance | řádek `levels` další seance k rozhodnutí, `gex_regime(závěr, flip, total GEX)` | 103 / 101 (konec), 102 / 102 (settle) | 21 % (22 ze 103) | 39 % (39 ze 101) |
| Závěr nad put wall řetězu další seance (původní kandidát b) | tentýž řádek | 103 / 100 (konec) | 97 % | 97 % |
| Závěr nad put wall dne | řádek `levels` řetězu téže seance při US openu (9:30 ET) | 100 / 100 | 78 % | 72 % |
| Max pain řetězu další seance nad závěrem | řádek `features` další seance na konci seance | 45 / 45 (jen konec) | 56 % (25 ze 45) | 67 % (30 ze 45) |
| Dva ze tří (gamma režim, put wall dne, max pain) | všechny tři | 43 / 42 (jen konec) | 53 % (23 ze 43) | 67 % (28 ze 42) |

- Čísla gamma režimu v settle jsou 21 % (21 ze 102) pro ES a 40 % (41 ze 102) pro NQ, tedy stejná.
- Po slabém závěru (cena u minima seance) budou podíly jiné: gamma režim a put wall dne nejspíš
  platí méně často, max pain nad cenou častěji. To je očekávání, ne měření; audit stav IBS nečte.

## Kandidáti pravidla v2

Společné pro všechny: signál v1 se vezme, jen když podmínka platí. Když vstup podmínky chybí nebo
je starší než 15 minut, v2 signál nevezme a zapíše důvod „bez dat positioningu“. V týdnu rollu
tak v2 většinou neobchoduje. Stav všech tří vstupů se ukládá u každého signálu v1 (#2039; ADR-0064
bod 2, návrh), takže po čase půjde popsat i kandidáty, kteří zvoleni nebyli.

Odhad obchodů ročně počítá s 37 signály v1 na instrument a s tím, že podmínka na slabém závěru
nezávisí (horní odhad pro A a B, viz výše).

| Kandidát | Mechanismus | Data | Odhad obchodů ročně (ES / NQ) | + | − |
|---|---|---|---|---|---|
| A kladný gamma režim řetězu další seance | v kladné gammě dealeři pohyb tlumí a cena se spíš vrací | od 20. 7. 2026, 96 % seancí; funguje v settle i na konci seance | 8 / 14 | jediná definice režimu, kterou aplikace už má | na ES zbude asi 8 obchodů ročně, rozdíl proti v1 nepůjde léta poznat; běh K1 v #1909 přínos gamma režimu nedoložil; směr vlivu není jistý (ve stresu může být odměna za nákup slabosti větší) |
| **B závěr nad put wall dne (doporučeno)** | slabý závěr, který udržel úroveň s největší put pozicí dne, je výprodej zastavený na podpoře; závěr pod ní je průraz | od 20. 7. 2026, 93 % seancí; nezávisí na chvíli rozhodnutí | 29 / 27 | mechanismus sedí přímo na pravidlo (nákup slabosti u podpory); zbude dost obchodů na měření | vyřadí jen čtvrtinu seancí, rozdíl proti v1 bude malý; put wall se během dne posouvá, čte se stav při US openu |
| C dva ze tří: gamma režim, put wall dne, max pain nad závěrem | shoda aspoň dvou nezávislých čtení positioningu | max pain souvisle až od 7. 10. 2026 (45 seancí) a jen na konci seance | 20 / 25 | jeden chybný vstup pravidlo nepřeklopí; využije i max pain | tři vstupy a tři způsoby, jak data chybí; krátká historie; vyžaduje rozhodnutí na konci seance (ADR-0064 bod 3 varianta B) |

Doporučení B podle tří kritérií z AGENTS.md:

- **relevance dat:** čte měřený stav řetězu s čerstvým ranním OI, v čase, kdy seance teprve začíná;
- **měřitelnost:** nechá asi tři čtvrtiny signálů, takže v2 bude mít po roce kolem 27 až 29 obchodů
  na instrument a ne 8;
- **jednoduchost:** jedna podmínka, jeden řádek dat, žádná závislost na chvíli rozhodnutí.

Otevřené detaily, které zapíše fáze 4b před prvním výpočtem: přesná minuta čtení put wall (US open,
nebo snímek z rozhodnutí předchozí seance), ostrá nebo neostrá nerovnost a nejvyšší povolené stáří
řádku.

## Co audit neříká

- Neříká nic o výnosu žádného kandidáta. Podíly jsou přes všechny seance.
- Počty jsou z barů a úrovní PC. Server sbírá zvlášť a jeho čísla se mohou lišit (do migrace #1809).
- Úrovně další seance stojí na OI zveřejněném ráno; večer je to stav pozic k předchozímu settle.
- Rozdíl v2 proti v1 se za rok průkazně neukáže u žádného kandidáta: chyba ročního Sharpe je asi
  1 / √roky a při 27 až 37 obchodech ročně ji počet obchodů nezmenší (definice v1, #2045).

## Reprodukce

```
uv run python scripts/audit_positioning_v2_2046.py --to 2026-12-17
```

Skript jen čte `data/derived` na PC a nic nezapisuje. Bez `--to` vezme poslední seanci, která už
na Globexu skončila.
