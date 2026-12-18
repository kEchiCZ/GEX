# Slabý závěr v2: audit dat positioningu k okamžiku rozhodnutí a kandidáti pravidla (#2046)

> Fáze 4a z #2039, 18. 12. 2026. Varianta v2 denního setupu „Slabý závěr“ má k signálu v1 přidat
> podmínku z opčního positioningu. Tady je audit: jaká data o řetězu dalšího obchodního dne jsou ve
> chvíli rozhodnutí k dispozici, jak často by která podmínka platila a kolik slabých závěrů by
> nechala. **Žádný obchod a žádný výnos.** Stav „slabý závěr“ (IBS < 0,2) se počítá jen do
> 25. 11. 2026, tedy na datech, na kterých se v1 už měřila, a jen k počtu. Výnos podmíněný
> positioningem se spočítá až po volbě vlastníka a zápisu pravidla do `main` (fáze 4b).

## Shrnutí

- **Po slabém závěru jsou podmínky kandidátů skoro předem dané.** Ze 17 (ES) a 18 (NQ) slabých
  závěrů mezi 20. 7. a 25. 11. 2026 je trh v kladném gamma režimu po 1 z 15 a po 2 z 15, nad put
  wall dne zavřel 5 ze 16 a 2 z 18, max pain dalšího dne je nad závěrem u 14 ze 17 a 18 z 18.
- **Filtr z kandidátů A, B nebo C by proto nechal jednotky obchodů ročně** (odhad 2 až 12 na
  instrument). Max pain naopak nefiltruje skoro nic.
- **Kandidát C je skoro totéž co B.** Gamma režim a max pain hlasují většinou proti sobě, takže
  o výsledku „dva ze tří“ rozhodne put wall dne: v 62 z 86 dnů ES a v 74 z 85 dnů NQ.
- **Původní kandidát (b) „závěr drží nad put wall dalšího dne“ není podmínka:** put wall je
  z definice strike pod cenou, platí v 97 až 100 % dnů. Nahrazuje ho put wall řetězu téhož dne,
  jak byla známá při US openu.
- **Data jsou.** Platný řádek `levels` řetězu dalšího dne je k rozhodnutí v 96 ze 107 dnů v settle
  a v 94 (ES) a 92 (NQ) na konci seance. Max pain má dva zdroje: log `features` (jen konec seance,
  souvisle od 7. 10. 2026) a archiv OI (103 ze 107 dnů).
- **Doporučení:** varianta D. Pravidlo v2 zatím nevolit jako jeden filtr; u každého signálu v1
  ukládat tři štítky positioningu a filtr vybrat, až bude signálů dost. Varianty jsou v oddíle
  Kandidáti.

## Co se měřilo

- Období: obchodní dny 20. 7. až 17. 12. 2026 (107 dnů podle `is_trading_session`), ES a NQ.
- Pro den D je „řetěz dalšího dne“ expirace v nejbližším dalším obchodním dni.
- Dvě zvažované chvíle rozhodnutí (ADR-0064 bod 3, návrh v PR k #2045, čeká na volbu vlastníka):
  **settle** (16:00 ET, zkrácená seance 13:00 ET) a **konec** obchodování seance (17:00 ET,
  zkrácená seance 13:15 ET). Návrh ADR rozhoduje nejdřív v 17:15 ET; čte se stav ke konci
  obchodování a stáří řádku se měří k němu.
- K rozhodnutí v čase T se čte poslední řádek se štítkem minuty ≤ T − 1 minuta; stáří je
  T − (štítek + 1 minuta). Cyklus enginu se štítkem minuty M začíná asi 10 sekund po jejím začátku
  a čte tehdejší kotace, takže řádek se štítkem T − 1 minuta nenese nic z doby po T.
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
| 2026-10 | 22 | 21 / 20 | 1 / 0 | 12 / 14 | 0 / 15 | 22 |
| 2026-11 | 20 | 19 / 19 | 1 / 0 | 11 / 10 | 0 / 18 | 20 |
| 2026-12 | 13 | 9 / 7 | 1 / 0 | 7 / 4 | 1 / 7 | 9 |
| **Celkem** | 107 | 96 / 92 | | 50 / 50 | 2 / 42 | 103 |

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
| log `features` | 2 v settle; 43 (ES) a 42 (NQ) na konci seance | jen na konci seance: log má max pain aktivního řetězu a řetěz dalšího dne se aktivním stává minutu po settle (#1331, souvisle od 7. 10. 2026) | krátká historie; stáří řádku medián 0, nejvíc 13 minut |
| archiv OI (`oi_eod`, `compute/setups.max_pain_strike`) | 103 ze 107 (chybí 11., 14., 15. a 16. 12.) | v settle i na konci seance | archiv drží jeden stav na den; čas pořízení je známý u 92 dnů a před rozhodnutím leží jen u 22 (settle) a 31 až 33 (konec). Dnešní čtení tedy může nést i pozdější zápis téhož dne |

Kde jsou oba zdroje (konec seance), dávají stejný max pain ve 41 ze 43 dnů (ES) a 41 ze 42 (NQ).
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

První čísla jsou přes všechny dny („platí / jde vyhodnotit“), poslední sloupec přes slabé závěry
do 25. 11. 2026 („nechá / jde vyhodnotit“). Slabých závěrů je 17 z 92 dnů u ES a 18 z 92 u NQ.
Hodnoty jsou pro konec seance; v settle se liší nejvýš o jednotky dnů.

| Podmínka | ES: všechny dny | ES: ze slabých závěrů nechá | NQ: všechny dny | NQ: ze slabých závěrů nechá |
|---|---|---|---|---|
| Kladný gamma režim řetězu dalšího dne (`gex_regime`) | 21 z 94 (22 %) | 1 z 15 | 36 z 92 (39 %) | 2 z 15 |
| Závěr nad put wall dne | 72 z 94 (77 %) | 5 ze 16 | 67 z 95 (71 %) | 2 z 18 |
| Max pain dalšího dne nad závěrem (archiv OI) | 55 ze 103 (53 %) | 14 ze 17 | 57 ze 103 (55 %) | 18 z 18 |
| Dva ze tří | 44 z 86 (51 %) | 3 ze 14 | 55 z 85 (65 %) | 3 z 15 |
| Závěr nad put wall dalšího dne (původní kandidát b) | 91 z 94 (97 %) | 14 z 15 | 89 z 91 (98 %) | 13 ze 14 |

Shoda tří vstupů ve dnech, kde jsou všechny (konec seance):

| Dvojice | ES (86 dnů) | NQ (85 dnů) |
|---|---|---|
| gamma režim × put wall dne | 33 | 50 |
| gamma režim × max pain | 26 | 14 |
| put wall dne × max pain | 31 | 27 |
| „dva ze tří“ = „závěr nad put wall dne“ | 62 | 74 |

Co z toho plyne:

- Podíl přes všechny dny není odhad pro signály. Slabý závěr znamená, že cena spadla, a tím se
  podmínky posouvají: gamma režim je po něm skoro vždy záporný, závěr většinou pod put wall dne
  a max pain skoro vždy nad cenou.
- Gamma režim a max pain se shodují jen ve 26 z 86 dnů (ES) a 14 z 85 (NQ). Nejsou to dvě
  nezávislá potvrzení téhož; „dva ze tří“ je u NQ prakticky put wall dne.
- Počty po slabém závěru stojí na 14 až 18 dnech. Řád ukazují, přesný podíl ne.

## Kandidáti pravidla v2

Odhad obchodů ročně = 37 signálů v1 ročně × podíl slabých závěrů, které podmínka nechala.

| Varianta | Co dělá | Odhad obchodů ročně (ES / NQ) | + | − |
|---|---|---|---|---|
| A kladný gamma režim řetězu dalšího dne | vezme signál v1 jen v kladné gammě (dealeři pohyb tlumí) | 2 / 5 | jediná definice režimu, kterou aplikace má; data v settle i na konci seance | prakticky žádné obchody; běh K1 v #1909 přínos gamma režimu nedoložil |
| B závěr nad put wall dne | vezme signál v1 jen po dni, který udržel úroveň s největší put pozicí dne (výprodej zastavený na podpoře) | 12 / 4 | čitelný mechanismus; nezávisí na chvíli rozhodnutí; data od 20. 7. 2026 | u NQ prakticky žádné obchody; podmínka je hlavně „den nespadl o víc než půl procenta“, vyřadí tedy právě velké poklesy, po kterých může být návrat největší |
| C dva ze tří: gamma režim, put wall dne, max pain nad závěrem | shoda aspoň dvou čtení | 8 / 7 | jeden chybný vstup pravidlo nepřeklopí | tři vstupy a tři způsoby, jak data chybí; výsledek je většinou stejný jako B |
| **D tři štítky místo jednoho filtru (doporučeno)** | u každého signálu v1 uloží všechny tři stavy; knihovna ukáže obchody v1 rozdělené podle každého štítku; pravidlo v2 se vybere, až bude aspoň 60 signálů na instrument | — (všechny obchody v1) | nic se neztratí: po čase jde porovnat obě strany každého štítku, i opačný směr (nákup pod put wall dne); žádná druhá řada s pár obchody ročně; skoro žádná práce navíc proti v1 | v aplikaci zatím není druhý setup jako samostatná karta; pozdější výběr z výsledků je jen popis, ne důkaz |

Proč D:

- **Relevance dat:** A, B i C by v2 nechaly 2 až 12 obchodů ročně. Z takové řady se nedá poznat nic
  ani za několik let, a směr vlivu předem neznáme (#2039: v kladné gammě se pohyb tlumí, ve stresu
  je odměna za nákup slabosti největší).
- **Rychlost a výkon:** stejné u všech variant; čte se jeden až tři řádky dat jednou denně.
- **Jednoduchost:** štítky jsou tři hodnoty v kontextu obchodu v1. Samostatná řada v2 se zápisem
  pravidla, popisným během a vlastní kartou by přibyla až s pravidlem, které má obchody.

Kdo chce druhou kartu hned, volí B (má z kandidátů A až C nejvíc obchodů na ES a nejčitelnější
mechanismus) s vědomím, že na NQ to budou asi čtyři obchody ročně.

Otevřené detaily pro fázi 4b (zapíšou se před prvním výpočtem):

- **Chybějící data.** Když vstup chybí nebo je neplatný: (a) v2 signál nevezme a zapíše důvod,
  nebo (b) v2 ho vezme jako v1. U varianty D je štítek „neznámý“. V týdnu rollu chybí data 4 až
  5 dnů a put wall dne 5 dnů.
- **Chvíle rozhodnutí.** Gamma režim a put wall dne jdou číst v settle i na konci seance. Max pain
  z logu jen na konci seance, z archivu OI v obou chvílích.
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
