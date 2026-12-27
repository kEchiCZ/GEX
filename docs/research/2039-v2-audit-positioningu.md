# Slabý závěr v2: audit dat positioningu k okamžiku rozhodnutí a kandidáti pravidla (#2046)

> Fáze 4a z #2039, 18. 12. 2026. Varianta v2 denního setupu „Slabý závěr“ má k signálu v1 přidat
> podmínku z opčního positioningu. Tady je audit: jaká data o řetězu dalšího obchodního dne jsou ve
> chvíli rozhodnutí k dispozici, jak často by která podmínka platila a kolik slabých závěrů by
> nechala. **Žádný obchod a žádný výnos.** Stav „slabý závěr“ (IBS < 0,2) se počítá jen do
> 25. 11. 2026, tedy na datech, na kterých se v1 už měřila, a jen k počtu. Vlastník 19. 12. 2026
> zvolil variantu D (tři pravidla vedle sebe). Výnos podmíněný positioningem se spočítá až po
> zápisu těchto pravidel do `main` (fáze 4b).

## Shrnutí

- **Po slabém závěru jsou dvě ze tří podmínek skoro předem dané.** Ze 17 (ES) a 18 (NQ) slabých
  závěrů mezi 20. 7. a 25. 11. 2026 je trh v kladném gamma režimu po 1 z 15 a po 2 z 15 a max pain
  dalšího dne je nad závěrem u 14 ze 17 a 18 z 18. Nad put wall dne zavřelo 5 ze 16 (ES) a 2 z 18
  (NQ).
- **Filtr z kandidátů A, B nebo C by proto nechal málo obchodů:** odhadem 2 až 12 ročně na
  instrument. Odhad stojí na 14 až 18 dnech; 95% interval je u B na ES 5 až 21 obchodů ročně,
  u ostatních nejvýš 18. Max pain naopak nefiltruje skoro nic.
- **Kandidát C dává většinou totéž co B:** u NQ v 74 z 85 dnů, u ES v 62 z 86. Gamma režim a max
  pain hlasují většinou proti sobě, takže o „dvou ze tří“ rozhoduje put wall dne.
- **Původní kandidát (b) „závěr drží nad put wall dalšího dne“ není podmínka:** put wall je
  z definice strike pod cenou, platí v 97 až 100 % dnů. Nahrazuje ho put wall řetězu téhož dne,
  jak byla známá při US openu.
- **Data jsou.** Platný řádek `levels` řetězu dalšího dne je k rozhodnutí v 96 ze 107 dnů v settle
  a v 94 (ES) a 92 (NQ) na konci seance. Max pain má dva zdroje: log `features` (jen konec seance,
  souvisle od 7. 10. 2026) a archiv OI (103 ze 107 dnů).
- **Zvoleno (vlastník 19. 12. 2026): varianta D**, tři předem zapsaná pravidla vedle sebe místo
  jednoho. Původní zadání #2039 mluvilo o dvou setupech; v2 má teď tři podoby a tělo #2039 je na to
  upravené revizí z 19. 12. Varianty jsou v oddíle Kandidáti.
- **Odchylka od zadání #2046:** skript počítá i stav slabého závěru (jen do 25. 11. 2026, jen
  k počtu). Zadání chtělo četnost přes všechny dny; ta se ukázala jako zavádějící (77 % proti
  5 ze 16). Vlastník odchylku potvrdil 18. 12. 2026 („5. A“, Rozhodnuto v #2039).

## Co se měřilo

- Období: obchodní dny 20. 7. až 17. 12. 2026 (107 dnů podle `is_trading_session`), ES a NQ.
- Pro den D je „řetěz dalšího dne“ expirace v nejbližším dalším obchodním dni.
- Audit měřil dvě chvíle rozhodnutí: **settle** (16:00 ET, zkrácená seance 13:00 ET) a **konec**
  obchodování seance (17:00 ET, zkrácená seance 13:15 ET). Vlastník 19. 12. 2026 zvolil rozhodnutí
  po konci obchodování (ADR-0064 bod 3, stavba baru B), takže platí čísla pro konec; čísla pro
  settle zůstávají pro srovnání. Rozhoduje se nejdřív v 17:15 ET; čte se stav ke konci obchodování
  a stáří řádku se měří k němu.
- K rozhodnutí v čase T se čte poslední řádek se štítkem minuty ≤ T − 1 minuta; stáří je
  T − (štítek + 1 minuta). Od #1713 (27. 10. 2026) začíná cyklus enginu se štítkem M asi 10 sekund
  po začátku minuty M; dřív jeho fáze klouzala.
- **Platný řádek** je nejvýš 15 minut starý a nemá nulový total GEX (prázdný profil). Neplatný se
  počítá jako chybějící.
- Čte se: `data/derived/{symbol}/{expirace}/levels/{den}.parquet` (flip, put wall, total GEX),
  `data/derived/{symbol}/features/{den}.parquet` (max pain aktivního řetězu), minutové bary (závěr
  dne, cena při US openu, stav slabého závěru podle definice v1) a export archivu OI z PG
  (`oi_eod`, jen čtení).
- Skript: `scripts/audit_positioning_v2_2046.py`, test `engine/tests/test_audit_positioning_v2_2046.py`.

## Pokrytí

Sloupce s lomítkem jsou settle / konec.

**ES**

| Měsíc | Dnů | Platný řádek `levels` | Stáří medián (min) | Flip chybí | Max pain z logu | Max pain z archivu OI |
|---|---|---|---|---|---|---|
| 2026-07 | 10 | 9 / 7 | 1 / 1 | 5 / 4 | 0 / 0 | 10 |
| 2026-08 | 21 | 20 / 20 | 2 / 1 | 9 / 8 | 0 / 0 | 21 |
| 2026-09 | 21 | 18 / 20 | 0 / 1 | 9 / 11 | 1 / 2 | 21 |
| 2026-10 | 22 | 21 / 21 | 1 / 0 | 12 / 12 | 0 / 16 | 22 |
| 2026-11 | 20 | 19 / 19 | 1 / 0 | 14 / 13 | 0 / 18 | 20 |
| 2026-12 | 13 | 9 / 7 | 1 / 0 | 5 / 3 | 1 / 7 | 9 |
| **Celkem** | 107 | 96 / 94 | | 54 / 51 | 2 / 43 | 103 |

**NQ**

| Měsíc | Dnů | Platný řádek `levels` | Stáří medián (min) | Flip chybí | Max pain z logu | Max pain z archivu OI |
|---|---|---|---|---|---|---|
| 2026-07 | 10 | 9 / 7 | 1 / 1 | 5 / 4 | 0 / 0 | 10 |
| 2026-08 | 21 | 20 / 19 | 2 / 1 | 8 / 8 | 0 / 0 | 21 |
| 2026-09 | 21 | 18 / 20 | 0 / 1 | 7 / 10 | 1 / 2 | 21 |
| 2026-10 | 22 | 21 / 20 | 1 / 0 | 12 / 14 | 0 / 16 | 22 |
| 2026-11 | 20 | 19 / 19 | 1 / 0 | 11 / 10 | 0 / 18 | 20 |
| 2026-12 | 13 | 9 / 7 | 1 / 0 | 7 / 4 | 1 / 7 | 9 |
| **Celkem** | 107 | 96 / 92 | | 50 / 50 | 2 / 43 | 103 |

Dny bez platného řádku `levels` řetězu dalšího dne:

| Důvod | Settle | Konec seance |
|---|---|---|
| týden prosincového rollu: řetěz dalšího dne se nesleduje nebo nemá partici dne | 11., 14., 15., 16. 12. | 11., 14., 15., 16. 12. |
| řádek starší než 15 minut | 24. 7., 18. 8., 4. 9., 10. 9., 9. 10., 4. 11. | 20. 7., 24. 7., 28. 7., 18. 8., 4. 9., 9. 10., 6. 11., 7. 12., 10. 12. |
| prázdný profil (total GEX 0) | 14. 9. | NQ: 3. 8., 8. 10. |

- **Týden rollu:** od dne rollu (10. 12.) jede pipeline na březnovém kontraktu a denní řetězy
  dobíhajícího kontraktu se nesledují (ADR-0039 bod 1). V září týden rollu úplný byl; pravidlo
  rollu osm dnů před expirací platilo poprvé v prosinci. Čeká se, že se to zopakuje každý kvartál
  (příště kolem 11. 3. 2027). Na konci seance k tomu patří i den rollu 10. 12.: poslední řádek
  řetězu 11. 12. je z 20:58 UTC, pak už pipeline sleduje jiný řetěz. Týden rollu tak stojí 4 dny
  při rozhodnutí v settle a 5 dnů na konci seance.
- **Řádky starší než 15 minut** mimo den rollu jsou výpadky sběru (stojí i aktivní řetěz).
- **Flip chybí**, když kumulativní profil řetězu neprochází nulou (`compute/levels._flip`). Není to
  výpadek dat.
- Závěr dne z barů nechybí v žádném dni.

### Max pain řetězu dalšího dne

| Zdroj | Dnů | Kdy je k dispozici | Výhrada |
|---|---|---|---|
| log `features` | 2 v settle; 43 na konci seance (ES i NQ) | jen na konci seance: log má max pain aktivního řetězu a řetěz dalšího dne se aktivním stává minutu po settle (#1331, souvisle od 7. 10. 2026) | krátká historie; stáří řádku medián 0, nejvíc 13 minut |
| archiv OI (`oi_eod`, `compute/setups.max_pain_strike`) | 103 ze 107 (chybí 11., 14., 15. a 16. 12.) | v settle i na konci seance | archiv drží jeden stav na den; čas pořízení je známý u 92 dnů a před rozhodnutím leží jen u 22 (settle) a 31 až 33 (konec). Dnešní čtení tedy může nést i pozdější zápis téhož dne |

Kde jsou oba zdroje (konec seance), dávají stejný max pain ve 41 ze 43 dnů (ES) a 42 ze 43 (NQ).
Engine při živém rozhodnutí čte archiv v tu chvíli, takže dopředně je hodnota bez výhrady; výhrada
platí pro zpětný popisný běh.

### Put wall dne

Put wall řetězu téhož dne, poslední platný řádek před US openem (9:30 ET):

- Platná v 94 (ES) a 95 (NQ) dnech ze 107. Chybí: 17. 9. a 11. až 17. 12. (řetěz dne bez partice),
  8. 9. (žádný řádek před openem), 4. 8., 7. 8., 26. 8. a 6. 11. (řádek starší než 15 minut),
  27. 7. a u ES 6. 10. (prázdný profil).
- Při US openu leží pod cenou o 0,30 / 0,47 / 0,86 % ceny u ES a 0,22 / 0,48 / 0,82 % u NQ (dolní
  kvartil / medián / horní kvartil). Podmínka „závěr nad put wall dne“ tedy hlavně říká, že den
  nespadl od ranní ceny o víc než zhruba půl procenta.

## Jak často podmínky platí

První čísla jsou přes všechny dny („platí / jde vyhodnotit“). Další sloupec je přes slabé závěry do
25. 11. 2026: kolik jich podmínka nechá a kolik vynechá, z těch, kde jde vyhodnotit. Slabých závěrů
je 17 z 92 dnů u ES a 18 z 92 u NQ. Hodnoty jsou pro konec seance (bar do 17:00 ET); v settle se
čísla přes všechny dny liší nejvýš o jednotky.

| Podmínka | ES: všechny dny | ES: slabé závěry nechá × vynechá | NQ: všechny dny | NQ: slabé závěry nechá × vynechá |
|---|---|---|---|---|
| Kladný gamma režim řetězu dalšího dne (`gex_regime`) | 21 z 94 (22 %) | 1 × 14 | 36 z 92 (39 %) | 2 × 13 |
| Závěr nad put wall dne | 72 z 94 (77 %) | 5 × 11 | 67 z 95 (71 %) | 2 × 16 |
| Max pain dalšího dne nad závěrem (archiv OI) | 55 ze 103 (53 %) | 14 × 3 | 57 ze 103 (55 %) | 18 × 0 |
| Dva ze tří | 44 z 86 (51 %) | 3 × 11 | 55 z 85 (65 %) | 3 × 12 |
| Závěr nad put wall dalšího dne (původní kandidát b) | 91 z 94 (97 %) | 14 × 1 | 89 z 91 (98 %) | 13 × 1 |

Shoda tří vstupů ve dnech, kde jsou všechny (konec seance):

| Dvojice | ES (86 dnů) | NQ (85 dnů) |
|---|---|---|
| gamma režim × put wall dne | 33 | 50 |
| gamma režim × max pain | 26 | 14 |
| put wall dne × max pain | 31 | 27 |
| „dva ze tří“ = „závěr nad put wall dne“ | 62 | 74 |

Co z toho plyne a co ne:

- Podíl přes všechny dny není odhad pro signály. Slabý závěr znamená, že cena spadla, a tím se
  podmínky posouvají: gamma režim je po něm skoro vždy záporný a max pain skoro vždy nad cenou.
  U put wall dne je posun menší na ES (5 ze 16) než na NQ (2 z 18).
- Gamma režim a max pain se shodují jen ve 26 z 86 dnů (ES) a 14 z 85 (NQ). Nejsou to dvě
  nezávislá potvrzení téhož.
- Počty po slabém závěru stojí na 14 až 18 dnech ze čtyř měsíců. Ukazují řád, ne přesný podíl.
- Slabý závěr je den, ne obchod. Pravidlo v1 bere signál jen bez pozice, takže slabý závěr, který
  přijde, když obchod běží, obchodem není. Ve čtyřech měsících auditu je slabých závěrů 47 až 49
  na rok, měření má 37 obchodů ročně.
- Max pain po slabém závěru je z archivu OI, který byl u většiny dnů pořízen až po rozhodnutí
  (oddíl Max pain). Kde je i log, hodnoty se shodují.

## Kandidáti pravidla v2

Všichni kandidáti jsou výběr z obchodů v1 (ADR-0064 bod 2, varianta A): pravidlo vezme signál v1,
jen když jeho podmínka platí. Odhad obchodů ročně = 37 obchodů v1 × podíl slabých závěrů, které
podmínka nechala; předpokládá stejný podíl u dnů i u obchodů. V závorce je 95% interval (Wilson).
Když se signál bez platných dat nebere, vyjdou odhady o jeden až dva obchody nižší.

| Varianta | Co dělá | Odhad obchodů ročně: ES · NQ | + | − |
|---|---|---|---|---|
| A kladný gamma režim řetězu dalšího dne | vezme signál v1 jen v kladné gammě (dealeři pohyb tlumí) | 2 (0–11) · 5 (1–14) | jediná definice režimu, kterou aplikace má; data v settle i na konci seance | skoro žádné obchody; běh K1 v #1909 přínos gamma režimu nedoložil |
| B závěr nad put wall dne | vezme signál v1 jen po dni, který zavřel nad put wall svého řetězu (strike pod cenou s nejzápornějším čistým GEX, stav při US openu) | 12 (5–21) · 4 (1–12) | čitelný mechanismus (výprodej zastavený na podpoře); nezávisí na chvíli rozhodnutí; data od 20. 7. 2026 | u NQ skoro žádné obchody; podmínka hlavně říká „den nespadl od rána o víc než zhruba půl procenta“, vyřadí tedy velké poklesy, po kterých může být návrat největší |
| C dva ze tří: gamma režim, put wall dne, max pain nad závěrem | shoda aspoň dvou čtení | 8 (3–18) · 7 (3–17) | jeden chybný vstup pravidlo nepřeklopí | tři vstupy a tři způsoby, jak data chybí; u NQ skoro totéž co B |
| **D všechna tři pravidla vedle sebe (zvoleno 19. 12.)** | fáze 4b zapíše předem tři pravidla (gamma režim, put wall dne, max pain nad závěrem); u každého signálu v1 se uloží tři stavy a knihovna ukáže u každého pravidla obchody, které vzalo a které vynechalo | jako A, B a max pain: 2 · 5, 12 · 4, 30 · 37; vynechané obchody jsou vidět také | žádný vstup se nezahodí a vidět je i opačná strana každého pravidla; pravidla jsou zapsaná před prvním výpočtem, takže to není výběr z výsledků; proti v1 přibudou tři hodnoty u obchodu a tři karty pravidel na instrument (ADR-0064 bod 1) | místo jedné karty v2 jsou tři malé; šest skupin obchodů na instrument znamená víc šancí na planý rozdíl; odchylka od zadání #2039 („dva setupy“) |
| E závěr pod put wall dne (opačný směr než B) | vezme signál v1 jen po dni, který zavřel pod put wall svého řetězu (nákup po průrazu podpory) | 25 (16–32) · 33 (25–36) | dost obchodů; odpovídá úvaze „ve stresu je odměna za nákup slabosti největší“ (#2039) | opačná hypotéza, než se kterou zadání počítalo; na NQ skoro celá v1 |

Proč D:

- **Relevance dat:** směr vlivu positioningu předem neznáme (#2039) a žádný z kandidátů nemá
  oporu v dřívějším měření. Jedno pravidlo je sázka na jednu ze tří hypotéz; tři zapsaná pravidla
  ukážou všechny tři i jejich opačné strany, bez pohledu na výsledky předem.
- **Rychlost a výkon:** stejné u všech variant; čtou se jeden až tři řádky dat jednou denně.
- **Jednoduchost:** tři stavy jsou tři hodnoty v kontextu obchodu v1; pravidla jsou filtry nad
  týmiž obchody, ne tři další stavové automaty.

Co D mění na zadání a na pravidlech linie:

- Zadání #2039 (Rozhodnuto 17. 12.) mluvilo o dvou setupech, v1 a v2. S D má v2 tři předem zapsané
  podoby a ADR-0064 bod 1 popisuje kartu pro každé pravidlo.
- Pravidlo „žádný výnos podmíněný positioningem před zápisem pravidla v2“ zůstává: všechna tři
  pravidla se zapíšou do `main` ve fázi 4b před prvním výpočtem.
- Žádné z pravidel nebude mít za rok dost obchodů na verdikt; rozdíly budou jen popis. Kdyby
  z nich později vzešel jeden filtr, je to nové rozhodnutí s vlastním dopředným měřením.

Jedna karta v2 by znamenala B (z A až C má nejvíc obchodů na ES, na NQ asi čtyři ročně) nebo E.
Vlastník 19. 12. 2026 zvolil D; jednu kartu podle A, B nebo C ani variantu E nezvolil.

Otevřené detaily pro fázi 4b (zapíšou se před prvním výpočtem). Vlastník je rozhodl 27. 12. 2026;
varianty, měření a zvolené znění jsou v `docs/research/2039-denni-setup-slaby-zaver-v2.md`
(#2058):

- **Chybějící data.** Když vstup chybí nebo je neplatný: (a) pravidlo signál nevezme a zapíše
  důvod, nebo (b) vezme ho jako v1. V týdnu rollu chybí řetěz dalšího dne 4 až 5 dnů a put wall
  dne 5 dnů.
- **Zdroj max pain.** Rozhoduje se po konci obchodování (ADR-0064 bod 3). Max pain řetězu dalšího
  dne má v tu chvíli dva zdroje, log `features` a archiv OI; který se čte a ke které minutě, zapíše
  fáze 4b.
- **Put wall dne:** přesná minuta čtení (US open, nebo stav z rozhodnutí předchozího dne) a ostrá
  nebo neostrá nerovnost.

## Co audit neříká

- Neříká nic o výnosu žádné varianty.
- Počty po slabém závěru jsou z 14 až 18 dnů na instrument a ze čtyř měsíců jednoho trhu.
- Čísla jsou z barů, úrovní a archivu OI na PC. Server sbírá zvlášť a jeho čísla se mohou lišit
  (do migrace #1809).
- Úrovně řetězu stojí na OI zveřejněném ráno (publikace do 7:00 CT); zda archiv v danou minutu nesl
  už publikaci dne, z dat úrovní poznat nejde.
- Rozdíl v2 proti v1 se za rok průkazně neukáže u žádné varianty: chyba ročního Sharpe je asi
  1 / √roky a počet obchodů ji nezmenší (definice v1, #2045).

## Reprodukce

```
python scripts/prod.py psql "<dotaz z docstringu skriptu>" > oi_eod.txt
uv run python scripts/audit_positioning_v2_2046.py --to 2026-12-17 --oi-export oi_eod.txt
```

Skript jen čte `data/derived` na PC a export archivu OI; nic nezapisuje. Bez `--oi-export` vynechá
zdroj „archiv OI“ a podmínku max pain počítá z logu. Bez `--to` vezme poslední den, který už na
Globexu skončil.
