# Slabý závěr v2: popisný běh tří pravidel na historii 20. 7. až 25. 11. 2026 (#2059)

> Fáze 4c z #2039, 30. 12. 2026. Tři pravidla v2 (`v2_gamma`, `v2_put_wall`, `v2_max_pain`) jsou
> výběry z obchodů v1 a jsou zapsaná předem v `docs/research/2039-denni-setup-slaby-zaver-v2.md`.
> Tady je jejich jediný běh na historii: které obchody v1 které pravidlo vzalo, vynechalo
> a u kterých data chyběla.
> **Popis, ne kritérium.** Žádná skupina nemá dost obchodů na závěr a pravidla se podle běhu
> nemění; úprava je nová verze definice s vlastní řadou.
> **Běh proběhl jednou**, 30. 12. 2026 ve 03:28 SEČ. Z dat po 25. 11. 2026 nečte nic.
> **Podle těchto pravidel se neobchoduje:** v1 je jen měřený setup.

## Shrnutí

- **Obchody v1 za 92 obchodních dnů:** ES 14 obchodů, ΣR +0,07, +365 $ na 1 MES; NQ 16 obchodů,
  ΣR +1,82, +5 082 $ na 1 MNQ. Žádný stop, žádný neprovedený signál, na konci dat nic otevřeného.
- **`v2_gamma` vzalo 1 ze 14 (ES) a 2 ze 16 (NQ) obchodů.** Po slabém závěru je trh skoro vždy
  v záporné gammě, jak ukázal audit #2046. Není co srovnávat.
- **`v2_put_wall` vzalo 3 (ES) a 2 (NQ) obchody.** U ES dopadly vzaté obchody hůř než vynechané
  (průměr R −0,10 proti +0,09), u NQ lépe (+0,36 proti +0,08). Směr je u obou instrumentů opačný
  a stojí na dvou až třech obchodech.
- **`v2_max_pain` nevynechalo nic.** Kde log `features` data má, leží max pain nad závěrem vždy
  (4 obchody ES, 7 NQ). U 10 (ES) a 9 (NQ) obchodů data chybějí: log nese řetěz dalšího dne
  souvisle až od 7. 10. 2026.
- **Běh žádné pravidlo nepodporuje ani nevyvrací.** Největší skupina „vzalo“ má 7 obchodů.
  Měřený rozdíl čistého R, který by doložil setup třídy A, tu není u žádného pravidla.

## Co běh dělá

- Skript `scripts/describe_v2_rules_2059.py` jen čte `data/derived` na PC. Nic nezapisuje
  a archiv OI ani IBKR nečte.
- **Obchody v1** skládá den po dni čistými funkcemi `compute/daily_setups` (`build_daily_bar`,
  `evaluate_day`) z minut, které čte čtečka úlohy (`daily_setups.partition_reader`). Dny uzavírá
  bez času uzavření, jako zpětný dopočet úlohy: každý signál se bere jako včasný.
- **Stav tří podmínek** u každého signálu v1 počítají funkce `compute/daily_setup_positioning`
  (`gamma_condition`, `put_wall_condition`, `max_pain_log_condition`) z řádků
  `read_levels_partition` a `read_features_max_pain`. Max pain se čte z logu `features`, jak
  definice v2 určuje pro den bez času uzavření.
- **Skupiny:** podmínka platí = pravidlo obchod vzalo; neplatí = vynechalo; bez dat = třetí
  skupina (rozhodnutý detail 1 definice v2). Součty počítá `card_metrics`, R a USD `trade_r`
  a `trade_usd`.
- Skript odmítne běh bez souboru definice v2 a s posledním dnem po 25. 11. 2026. Minuty od
  konce obchodování 25. 11. 2026 dál nečte.
- Shodu s enginem hlídá test `engine/tests/test_describe_v2_rules_2059.py`: na syntetických
  particích dává skript stejné obchody i stejný stav podmínek jako zpětný dopočet úlohy.

Konvence běhu, které zadání neurčuje:

- **Řada začíná 20. 7. 2026 bez pozice**, stejně jako dopředná řada 27. 11. 2026. Bary 18. 6. až
  17. 7. 2026 (20 obchodních dnů) jsou jen historie ATR.
- **Konec dat je 25. 11. 2026.** Obchod otevřený na konci a signál čekající na vstup by výsledek
  neměly a do skupin by se nepočítaly. V tomto běhu žádný takový není.
- **Zářijový roll:** hranice je první minuta seance 17. 9. 2026 (16. 9. ve 22:00 UTC) a mezera se
  měří ze sousedních uložených minut (oddíl Výhrady).
- **Náklad obchodu** je z výchozích parametrů: 3,72 $ (MES) a 2,22 $ (MNQ).

## Výsledek

Obchody v1 (1 mikro, po nákladech):

| | ES (1 MES) | NQ (1 MNQ) |
|---|---|---|
| Signálů v1 | 14 | 16 |
| Uzavřených obchodů | 14 | 16 |
| Ziskových | 9 | 10 |
| ΣR · průměr R | +0,07 · +0,01 | +1,82 · +0,11 |
| USD | +365,42 | +5 081,76 |
| Výstup pravidlem · časem · stopem | 10 · 4 · 0 | 15 · 1 · 0 |
| Nejlepší · nejhorší obchod (USD) | +703,78 · −512,47 | +2 227,78 · −1 078,22 |

Devět dnů signálu je u obou instrumentů stejných (20. 7., 29. 7., 5. 8., 17. 8., 28. 8., 2. 11.,
5. 11., 16. 11. a 19. 11.); řady spolu souvisejí.

Srovnání pravidel. V buňce je počet obchodů, ΣR, průměr R a USD:

**ES**

| Pravidlo | Vzalo | Vynechalo | Bez dat |
|---|---|---|---|
| `v2_gamma` | 1 · +0,08 · +0,08 · +96,28 $ | 12 · −0,28 · −0,02 · −32,14 $ | 1 · +0,27 · +0,27 · +301,28 $ |
| `v2_put_wall` | 3 · −0,30 · −0,10 · −178,66 $ | 10 · +0,90 · +0,09 · +955,30 $ | 1 · −0,53 · −0,53 · −411,22 $ |
| `v2_max_pain` | 4 · +0,13 · +0,03 · +128,87 $ | 0 | 10 · −0,06 · −0,01 · +236,55 $ |

**NQ**

| Pravidlo | Vzalo | Vynechalo | Bez dat |
|---|---|---|---|
| `v2_gamma` | 2 · 0,00 · 0,00 · +19,56 $ | 12 · +1,82 · +0,15 · +5 077,64 $ | 2 · +0,01 · 0,00 · −15,44 $ |
| `v2_put_wall` | 2 · +0,73 · +0,36 · +1 953,34 $ | 14 · +1,09 · +0,08 · +3 128,42 $ | 0 |
| `v2_max_pain` | 7 · +0,89 · +0,13 · +2 577,46 $ | 0 | 9 · +0,93 · +0,10 · +2 504,30 $ |

Proč data chyběla:

| Pravidlo | ES | NQ |
|---|---|---|
| `v2_gamma` | 20. 7.: řádek starší než 15 minut | 20. 7. a 24. 7.: řádek starší než 15 minut |
| `v2_put_wall` | 8. 9.: žádný řádek před časem čtení | — |
| `v2_max_pain` | 5× bez partice dne, 5× žádný řádek před časem čtení | 6× bez partice dne, 3× žádný řádek před časem čtení |

Log `features` má první partici 22. 8. 2026 a řetěz dalšího dne nese ke konci obchodování
souvisle až od 7. 10. 2026 (definice v2, oddíl Kdy data chybějí). Starší signály proto max pain
nemají.

## Co z běhu plyne a co ne

- **Gamma režim:** kladný je po slabém závěru u 1 ze 13 (ES) a 2 ze 14 (NQ) obchodů s platným
  řádkem. Pravidlo by nechalo jednotky obchodů ročně; jeho přínos z toho změřit nejde.
- **Put wall dne:** nad zdí zavřely 3 ze 13 (ES) a 2 ze 16 (NQ) dnů signálu s platným řádkem.
  Rozdíl průměru R mezi vzatými a vynechanými má u ES a NQ opačné znaménko. Ze dvou vzatých
  obchodů NQ jeden drží přes hranici rollu (oddíl Výhrady).
- **Max pain:** podmínka platila u všech 11 obchodů, kde data byla. Skupina „bez dat“ jsou
  obchody z července až září a 5. 11.; srovnání „vzalo“ proti „bez dat“ tedy srovnává dvě období,
  ne pravidlo.
- **Stop** v období nezasáhl ani jednou. Běh neříká nic o tom, jak pravidla dopadnou ve dnech,
  kdy stop zasáhne.
- **v1 samotné:** čtyři měsíce jsou popis jedné části období, které už měřilo #2029 na denní
  řadě Yahoo. Nová informace o hraně v1 to není.
- Počty odpovídají auditu #2046 a definici v2: signálů v1 je méně než slabých závěrů (17 ES,
  18 NQ), protože slabý závěr při otevřeném obchodu signálem není.

## Výhrady

- **Krátká historie, málo obchodů.** 92 obchodních dnů, 14 a 16 obchodů. Skupiny „vzalo“ mají
  1 až 7 obchodů. Šest skupin na instrument (tři pravidla × vzalo a vynechalo) dává víc šancí
  na planý rozdíl. Kdyby z popisu později vzešel jeden filtr, je to nové rozhodnutí vlastníka
  s vlastním zápisem předem a dopředným měřením (definice v2, oddíl Měření).
- **Max pain jen z logu `features`.** Běh je den bez času uzavření, archiv OI se nečte (volba
  vlastníka z 27. 12. 2026, varianta E). Živý záznam bude max pain číst z archivu OI při
  uzavření dne, takže pokrytí dopředné řady bude jiné než tady.
- **Týden rollu.** Prosincový týden rollu (10. až 16. 12. 2026), kdy se řetěz dalšího dne
  nesleduje, leží po hranici dat. V září 2026 chyběla v týdnu rollu jen partice řetězu dne
  17. 9. (definice v2, oddíl Kdy data chybějí) a na ten den žádný signál nepřipadl. Důvod
  „řetěz se nesleduje“ se v běhu neobjevil.
- **Zářijový roll a jeho hranice.** Bary nenesou kontrakt. Hranice 16. 9. 2026 ve 22:00 UTC je
  první minuta seance 17. 9. a v barech je na ní skok +0,91 % (ES) a +1,03 % (NQ).
  - Mezeru skript měří jako `open` hraniční minuty − `close` poslední minuty před ní (20:59
    UTC): +68,75 b (ES) a +298,00 b (NQ). Mezi oběma minutami je hodinová pauza, takže mezera
    obsahuje i pohyb trhu v ní. Úloha enginu měří mezeru z minutové historie obou kontraktů
    v IBKR; tu skript nečte.
  - Řádová kontrola velikosti: záloha barů před opravou #1232 (`data/backup/bars-1232`) nese
    16. 9. mezi 13:34 a 14:34 UTC 61 minut prosincového kontraktu. Proti dnešním barům téže
    minuty je rozdíl +67,00 b u ES (66,25 až 67,50) a +294,25 b u NQ (291,50 až 297,00). Mezera
    skriptu je proti tomu o 1,75 b (ES) a 3,75 b (NQ) větší. Kontrolní minuty leží 7,5 hodiny
    před hranicí a rozdíl kontraktů se do 22:00 UTC mohl posunout; skutečnou mezeru na hranici
    z těchto dat nevím.
  - Koho se to týká: jediný obchod drží přes hranici, NQ ze signálu 15. 9. (+890,56 $,
    R +0,43). S mezerou 294,25 b by vyšel +898,06 $, R stále +0,43. U ES žádný obchod přes
    hranici nedrží.
  - ATR dvaceti barů po hranici nese TR ze 17. 9. posunutý nejvýš o tento rozdíl: stop se tím
    mění nejvýš o 0,22 b (ES) a 0,47 b (NQ).
  - Pipeline v týdnu rollu četla cenu téhož kontraktu, jaký nesou bary: `close` v logu
    `features` (cena, se kterou pipeline v té minutě počítala) sedí ve dnech 15. až 21. 9.
    s bary (medián rozdílu 0,00 b u ES i NQ). Řádky `levels` samy cenu podkladu nenesou, takže
    přímo se neměřily.
  - Červnový roll leží na první minutě baru 18. 6. 2026, kterým historie ATR začíná, a do
    čteného období nezasahuje.
- **Vyřazené minuty se nezjišťují.** Ověření minut proti historii obou kontraktů (definice v1,
  oddíl Ceny přes roll) dělá jen úloha enginu. Kontrola nad čtenými minutami (17. 6. až 25. 11.):
  - Skoků ≥ 60 bp mezi sousedními uloženými minutami je 5 (ES) a 7 (NQ): víkendy, hranice rollu
    a u NQ denní pauza 17. 11. (21:59 → 23:00 UTC, 27 126,00 → 27 382,00, +0,94 %; ES ve stejné
    minutě +0,54 %, cena po skoku zůstala). Blok jiného kontraktu by měl skok tam i zpět; takový
    v období není.
  - Na první minutě po té pauze (17. 11. ve 23:00 UTC) se plnil výstup obchodu NQ ze signálu
    16. 11. (+132,28 $). Je to open dalšího baru, jak pravidlo určuje. Za poslední cenu před
    pauzou by obchod vyšel −379,72 $: výsledek jednoho obchodu tu stojí na pohybu přes pauzu.
  - Původ minut (ES · NQ): `ibkr` 57,6 % · 57,5 %, bez údaje o původu (starší partice) 35,0 % ·
    34,9 %, doplněné z historie IBKR (`ibkr_hist`) 7,1 % · 7,2 %, ze svíček tastytrade 0,3 %.
    Seance 14. až 16. 7. 2026 (díra #1300, uvnitř historie ATR) jsou z 89 % (ES) a 91 % (NQ)
    doplněné z historie IBKR.
  - Žádný den v období není bez baru a žádný bar není neúplný.
- **Řada začíná bez pozice.** Oba instrumenty mají první signál hned 20. 7. 2026. Řada v1
  počítaná od dřívějška mohla ten den držet obchod a signál by nevznikl; z tohoto běhu to nevím.
  Zjistilo by se to během v1 od dřívějšího dne.
- **Signál je vždy včasný.** Dny nemají čas uzavření. Naživo může být signál neprovedený, když
  úloha den uzavře až ve vstupní minutě nebo po ní.
- **Náklad** 3,72 $ a 2,22 $ je z výchozích parametrů. Všechny tři verze parametrů v PG produkce
  (z 8. 9., 30. 10. a 23. 11. 2026) dávají poplatek mikra 1,22 $, tedy stejný náklad.
- **Jiné bary než v měření #2029.** Obchody jsou z minut aplikace, ne z denní řady Yahoo
  (definice v1, oddíl Čím se v1 liší od měření).
- **Řádky `levels` jsou, jak je engine uložil.** Stojí na OI zveřejněném ráno; jestli řádek
  před US openem nesl už celou publikaci dne, z dat úrovní poznat nejde (audit #2046).
- Total GEX je ve výpisu v jednotkách řádku `levels`; pravidlo z něj čte jen znaménko a nulu.
- Čísla jsou z dat na PC. Server sbírá zvlášť a jeho čísla se mohou lišit (do migrace #1809).

## Co session četla ze skutečných dat mimo běh

Stav pravidla ani výsledek obchodu se mimo běh nepočítal. Kontroly z oddílu Výhrady (původ
minut, skoky, záloha barů, log proti barům) jsou jednorázová čtení partic bez skriptu v repu;
reprodukce níže kryje jen běh. Skoky a jejich příčiny měří `scripts/scan_bar_jumps.py`.

- Před během: bary 16. až 18. 6. a 8. až 18. 9. 2026 (poloha a velikost skoku rollu) a `close`
  v logu `features` proti barům 15. až 21. 9. 2026.
- Po běhu: původ minut a skoky ≥ 60 bp ve čteném období, minuty kolem denní pauzy 17. 11. 2026,
  záloha `data/backup/bars-1232` za 15. a 16. 9. 2026 a verze parametrů v PG (jen čtení přes
  `scripts/prod.py psql`).

## Výstup běhu

Doslova, jak ho skript vytiskl. Časy jsou UTC, ceny skutečné ceny minuty (upravená cena + součet
mezer rollů v té minutě); R a USD jsou z upravených cen.

```text
Popisný běh pravidel v2 denního setupu „Slabý závěr“, obchodní dny 2026-07-20 až 2026-11-25; definice v1 verze 1, pravidla v2: v2_gamma verze 1, v2_put_wall verze 1, v2_max_pain verze 1
Popis, ne kritérium: pravidla se podle tohoto běhu nemění.

== ES: obchodní dny 2026-07-20 až 2026-11-25 (92 dnů), historie ATR od 2026-06-18, 1 MES, náklad obchodu 3.72 $
  roll: hranice 2026-09-16 22:00 UTC, mezera +68.75 b (+0.91% ceny) = open hraniční minuty 7624.00 − close poslední minuty před ní 7555.25 (2026-09-16 20:59 UTC); obsahuje i pohyb trhu mezi oběma minutami
  dny bez baru: žádný
  neúplné bary: žádný
  první den s 21 bary (dřív signál vzniknout nemůže): 2026-07-20
  signály v1: 14, uzavřené obchody: 14, neprovedené signály: 0
  v1 celkem: počet 14, ziskových 9, ΣR +0.07, průměr R +0.01, +365.42 $
  Obchody v1 (den signálu; časy UTC, ceny skutečné):
    2026-07-20: vstup 2026-07-20 22:00 za 7484.00, stop 7260.97, výstup 2026-07-21 22:00 za 7545.00 (pravidlo), rollů uvnitř 0, R +0.27, +301.28 $
      závěr dne 7485.75, IBS 0.120, ATR 89.91
      v2_gamma: bez dat: řádek starší než 15 minut
      v2_put_wall: neplatí (put wall 7500.00; řádek 2026-07-20 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-07-29: vstup 2026-07-29 22:00 za 7338.00, stop 7130.78, výstup 2026-07-30 22:00 za 7479.50 (pravidlo), rollů uvnitř 0, R +0.68, +703.78 $
      závěr dne 7350.25, IBS 0.148, ATR 87.79
      v2_gamma: neplatí (flip —, total GEX -1.61e+03; řádek 2026-07-29 20:58)
      v2_put_wall: neplatí (put wall 7400.00; řádek 2026-07-29 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-08-05: vstup 2026-08-05 22:00 za 7756.75, stop 7503.69, výstup 2026-08-09 22:00 za 7776.75 (pravidlo), rollů uvnitř 0, R +0.08, +96.28 $
      závěr dne 7748.25, IBS 0.034, ATR 97.83
      v2_gamma: platí (flip 7594.31, total GEX +1.75e+03; řádek 2026-08-05 20:58)
      v2_put_wall: platí (put wall 7600.00; řádek 2026-08-05 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-08-17: vstup 2026-08-17 22:00 za 7766.00, stop 7550.41, výstup 2026-08-19 22:00 za 7733.00 (čas), rollů uvnitř 0, R -0.16, -168.72 $
      závěr dne 7768.50, IBS 0.082, ATR 87.24
      v2_gamma: neplatí (flip —, total GEX -537; řádek 2026-08-17 20:57)
      v2_put_wall: neplatí (put wall 7800.00; řádek 2026-08-17 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-08-20: vstup 2026-08-20 22:00 za 7669.00, stop 7455.00, výstup 2026-08-23 22:00 za 7693.50 (pravidlo), rollů uvnitř 0, R +0.11, +118.78 $
      závěr dne 7665.25, IBS 0.085, ATR 84.10
      v2_gamma: neplatí (flip —, total GEX -2.57e+03; řádek 2026-08-20 20:58)
      v2_put_wall: neplatí (put wall 7670.00; řádek 2026-08-20 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-08-28: vstup 2026-08-30 22:00 za 7723.50, stop 7558.94, výstup 2026-09-01 22:00 za 7645.00 (čas), rollů uvnitř 0, R -0.48, -396.22 $
      závěr dne 7722.75, IBS 0.155, ATR 65.53
      v2_gamma: neplatí (flip 7747.89, total GEX +1.95e+03; řádek 2026-08-28 20:58)
      v2_put_wall: platí (put wall 7700.00; řádek 2026-08-28 13:29)
      v2_max_pain: bez dat: žádný řádek před časem čtení
    2026-09-08: vstup 2026-09-08 22:00 za 7681.00, stop 7526.19, výstup 2026-09-10 22:00 za 7599.50 (čas), rollů uvnitř 0, R -0.53, -411.22 $
      závěr dne 7681.25, IBS 0.160, ATR 62.02
      v2_gamma: neplatí (flip —, total GEX -752; řádek 2026-09-08 20:58)
      v2_put_wall: bez dat: žádný řádek před časem čtení
      v2_max_pain: bez dat: žádný řádek před časem čtení
    2026-09-23: vstup 2026-09-23 22:00 za 7774.75, stop 7586.47, výstup 2026-09-24 22:00 za 7759.00 (pravidlo), rollů uvnitř 0, R -0.09, -82.47 $
      závěr dne 7773.75, IBS 0.178, ATR 74.91
      v2_gamma: neplatí (flip 7831.23, total GEX +489; řádek 2026-09-23 20:58)
      v2_put_wall: neplatí (put wall 7790.00; řádek 2026-09-23 13:29)
      v2_max_pain: bez dat: žádný řádek před časem čtení
    2026-09-30: vstup 2026-09-30 22:00 za 7719.50, stop 7519.88, výstup 2026-10-01 22:00 za 7724.00 (pravidlo), rollů uvnitř 0, R +0.02, +18.78 $
      závěr dne 7713.00, IBS 0.098, ATR 77.25
      v2_gamma: neplatí (flip —, total GEX -1.39e+03; řádek 2026-09-30 20:57)
      v2_put_wall: neplatí (put wall 7750.00; řádek 2026-09-30 13:29)
      v2_max_pain: bez dat: žádný řádek před časem čtení
    2026-10-23: vstup 2026-10-25 22:00 za 7690.00, stop 7459.97, výstup 2026-10-26 22:00 za 7715.00 (pravidlo), rollů uvnitř 0, R +0.11, +121.28 $
      závěr dne 7661.00, IBS 0.190, ATR 80.41
      v2_gamma: neplatí (flip —, total GEX -1.74e+03; řádek 2026-10-23 20:59)
      v2_put_wall: platí (put wall 7650.00; řádek 2026-10-23 13:29)
      v2_max_pain: platí (max pain 7750.00; řádek 2026-10-23 20:59)
    2026-11-02: vstup 2026-11-02 23:00 za 7584.00, stop 7357.59, výstup 2026-11-03 23:00 za 7610.25 (pravidlo), rollů uvnitř 0, R +0.11, +127.53 $
      závěr dne 7576.25, IBS 0.045, ATR 87.46
      v2_gamma: neplatí (flip —, total GEX -3.28e+03; řádek 2026-11-02 21:58)
      v2_put_wall: neplatí (put wall 7600.00; řádek 2026-11-02 14:29)
      v2_max_pain: platí (max pain 7685.00; řádek 2026-11-02 21:46)
    2026-11-05: vstup 2026-11-05 23:00 za 7359.00, stop 7098.31, výstup 2026-11-08 23:00 za 7371.00 (pravidlo), rollů uvnitř 0, R +0.04, +56.28 $
      závěr dne 7381.25, IBS 0.090, ATR 113.17
      v2_gamma: neplatí (flip —, total GEX -9.5e+03; řádek 2026-11-05 21:59)
      v2_put_wall: neplatí (put wall 7700.00; řádek 2026-11-05 14:29)
      v2_max_pain: bez dat: žádný řádek před časem čtení
    2026-11-16: vstup 2026-11-16 23:00 za 7442.25, stop 7097.81, výstup 2026-11-18 23:00 za 7340.50 (čas), rollů uvnitř 0, R -0.30, -512.47 $
      závěr dne 7441.50, IBS 0.110, ATR 137.47
      v2_gamma: neplatí (flip —, total GEX -2.9e+03; řádek 2026-11-16 21:59)
      v2_put_wall: neplatí (put wall 7500.00; řádek 2026-11-16 14:29)
      v2_max_pain: platí (max pain 7585.00; řádek 2026-11-16 21:59)
    2026-11-19: vstup 2026-11-19 23:00 za 7192.75, stop 6815.25, výstup 2026-11-23 23:00 za 7272.00 (pravidlo), rollů uvnitř 0, R +0.21, +392.53 $
      závěr dne 7194.00, IBS 0.096, ATR 151.50
      v2_gamma: neplatí (flip —, total GEX -1.2e+04; řádek 2026-11-19 21:59)
      v2_put_wall: neplatí (put wall 7300.00; řádek 2026-11-19 14:29)
      v2_max_pain: platí (max pain 7550.00; řádek 2026-11-19 21:59)
  Srovnání pravidel (uzavřené obchody v1 podle stavu podmínky u signálu):
    v2_gamma (verze definice 1):
      vzalo: počet 1, ziskových 1, ΣR +0.08, průměr R +0.08, +96.28 $ (2026-08-05)
      vynechalo: počet 12, ziskových 7, ΣR -0.28, průměr R -0.02, -32.14 $ (2026-07-29, 2026-08-17, 2026-08-20, 2026-08-28, 2026-09-08, 2026-09-23, 2026-09-30, 2026-10-23, 2026-11-02, 2026-11-05, 2026-11-16, 2026-11-19)
      bez dat: počet 1, ziskových 1, ΣR +0.27, průměr R +0.27, +301.28 $ (2026-07-20)
        důvody: řádek starší než 15 minut 1×
    v2_put_wall (verze definice 1):
      vzalo: počet 3, ziskových 2, ΣR -0.30, průměr R -0.10, -178.66 $ (2026-08-05, 2026-08-28, 2026-10-23)
      vynechalo: počet 10, ziskových 7, ΣR +0.90, průměr R +0.09, +955.30 $ (2026-07-20, 2026-07-29, 2026-08-17, 2026-08-20, 2026-09-23, 2026-09-30, 2026-11-02, 2026-11-05, 2026-11-16, 2026-11-19)
      bez dat: počet 1, ziskových 0, ΣR -0.53, průměr R -0.53, -411.22 $ (2026-09-08)
        důvody: žádný řádek před časem čtení 1×
    v2_max_pain (verze definice 1):
      vzalo: počet 4, ziskových 3, ΣR +0.13, průměr R +0.03, +128.87 $ (2026-10-23, 2026-11-02, 2026-11-16, 2026-11-19)
      vynechalo: počet 0
      bez dat: počet 10, ziskových 6, ΣR -0.06, průměr R -0.01, +236.55 $ (2026-07-20, 2026-07-29, 2026-08-05, 2026-08-17, 2026-08-20, 2026-08-28, 2026-09-08, 2026-09-23, 2026-09-30, 2026-11-05)
        důvody: bez partice dne 5×, žádný řádek před časem čtení 5×

== NQ: obchodní dny 2026-07-20 až 2026-11-25 (92 dnů), historie ATR od 2026-06-18, 1 MNQ, náklad obchodu 2.22 $
  roll: hranice 2026-09-16 22:00 UTC, mezera +298.00 b (+1.03% ceny) = open hraniční minuty 29271.00 − close poslední minuty před ní 28973.00 (2026-09-16 20:59 UTC); obsahuje i pohyb trhu mezi oběma minutami
  dny bez baru: žádný
  neúplné bary: žádný
  první den s 21 bary (dřív signál vzniknout nemůže): 2026-07-20
  signály v1: 16, uzavřené obchody: 16, neprovedené signály: 0
  v1 celkem: počet 16, ziskových 10, ΣR +1.82, průměr R +0.11, +5081.76 $
  Obchody v1 (den signálu; časy UTC, ceny skutečné):
    2026-07-20: vstup 2026-07-20 22:00 za 28778.25, stop 27002.38, výstup 2026-07-21 22:00 za 29310.75 (pravidlo), rollů uvnitř 0, R +0.30, +1062.78 $
      závěr dne 28785.50, IBS 0.157, ATR 713.25
      v2_gamma: bez dat: řádek starší než 15 minut
      v2_put_wall: platí (put wall 28700.00; řádek 2026-07-20 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-07-24: vstup 2026-07-26 22:00 za 28500.00, stop 26648.62, výstup 2026-07-28 22:00 za 27962.00 (pravidlo), rollů uvnitř 0, R -0.29, -1078.22 $
      závěr dne 28283.25, IBS 0.135, ATR 653.85
      v2_gamma: bez dat: řádek starší než 15 minut
      v2_put_wall: neplatí (put wall 28550.00; řádek 2026-07-24 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-07-29: vstup 2026-07-29 22:00 za 27202.00, stop 25673.06, výstup 2026-07-30 22:00 za 28317.00 (pravidlo), rollů uvnitř 0, R +0.73, +2227.78 $
      závěr dne 27336.75, IBS 0.138, ATR 665.48
      v2_gamma: neplatí (flip —, total GEX -3.15; řádek 2026-07-29 20:58)
      v2_put_wall: neplatí (put wall 27900.00; řádek 2026-07-29 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-08-05: vstup 2026-08-05 22:00 za 29569.50, stop 27859.66, výstup 2026-08-06 22:00 za 29514.25 (pravidlo), rollů uvnitř 0, R -0.03, -112.72 $
      závěr dne 29607.50, IBS 0.141, ATR 699.14
      v2_gamma: platí (flip —, total GEX +3.88; řádek 2026-08-05 20:58)
      v2_put_wall: neplatí (put wall 29640.00; řádek 2026-08-05 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-08-10: vstup 2026-08-10 22:00 za 29764.50, stop 28062.81, výstup 2026-08-12 22:00 za 29825.00 (pravidlo), rollů uvnitř 0, R +0.03, +118.78 $
      závěr dne 29744.25, IBS 0.096, ATR 672.58
      v2_gamma: neplatí (flip 29891.20, total GEX +6.19; řádek 2026-08-10 20:58)
      v2_put_wall: neplatí (put wall 29750.00; řádek 2026-08-10 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-08-17: vstup 2026-08-17 22:00 za 30077.00, stop 28600.44, výstup 2026-08-19 22:00 za 29561.50 (čas), rollů uvnitř 0, R -0.35, -1033.22 $
      závěr dne 30090.50, IBS 0.125, ATR 596.02
      v2_gamma: neplatí (flip 30176.63, total GEX +3.5; řádek 2026-08-17 20:57)
      v2_put_wall: neplatí (put wall 30160.00; řádek 2026-08-17 13:29)
      v2_max_pain: bez dat: bez partice dne
    2026-08-28: vstup 2026-08-30 22:00 za 29540.00, stop 28361.75, výstup 2026-08-31 22:00 za 29518.25 (pravidlo), rollů uvnitř 0, R -0.02, -45.72 $
      závěr dne 29496.00, IBS 0.159, ATR 453.70
      v2_gamma: neplatí (flip 29546.52, total GEX +15.3; řádek 2026-08-28 20:58)
      v2_put_wall: neplatí (put wall 29620.00; řádek 2026-08-28 13:29)
      v2_max_pain: bez dat: žádný řádek před časem čtení
    2026-09-15: vstup 2026-09-15 22:00 za 28978.25, stop 27939.56, výstup 2026-09-17 22:00 za 29723.75 (pravidlo), rollů uvnitř 1, R +0.43, +890.56 $
      závěr dne 28959.00, IBS 0.143, ATR 407.77
      v2_gamma: neplatí (flip —, total GEX -6.42; řádek 2026-09-15 20:59)
      v2_put_wall: platí (put wall 28800.00; řádek 2026-09-15 13:29)
      v2_max_pain: bez dat: žádný řádek před časem čtení
    2026-10-12: vstup 2026-10-12 22:00 za 30876.00, stop 29742.56, výstup 2026-10-13 22:00 za 30791.50 (pravidlo), rollů uvnitř 0, R -0.08, -171.22 $
      závěr dne 30896.50, IBS 0.117, ATR 461.57
      v2_gamma: neplatí (flip —, total GEX -9.13; řádek 2026-10-12 20:59)
      v2_put_wall: neplatí (put wall 30950.00; řádek 2026-10-12 13:29)
      v2_max_pain: platí (max pain 31100.00; řádek 2026-10-12 20:59)
    2026-10-14: vstup 2026-10-14 22:00 za 30154.75, stop 28987.25, výstup 2026-10-15 22:00 za 30089.00 (pravidlo), rollů uvnitř 0, R -0.06, -133.72 $
      závěr dne 30186.00, IBS 0.133, ATR 479.50
      v2_gamma: neplatí (flip —, total GEX -7.75; řádek 2026-10-14 20:59)
      v2_put_wall: neplatí (put wall 30350.00; řádek 2026-10-14 13:29)
      v2_max_pain: platí (max pain 30960.00; řádek 2026-10-14 20:59)
    2026-10-16: vstup 2026-10-18 22:00 za 29227.00, stop 28100.78, výstup 2026-10-19 22:00 za 29745.50 (pravidlo), rollů uvnitř 0, R +0.46, +1034.78 $
      závěr dne 29379.50, IBS 0.116, ATR 511.49
      v2_gamma: neplatí (flip —, total GEX -11.3; řádek 2026-10-16 20:59)
      v2_put_wall: neplatí (put wall 30000.00; řádek 2026-10-16 13:29)
      v2_max_pain: platí (max pain 30275.00; řádek 2026-10-16 20:59)
    2026-10-22: vstup 2026-10-22 22:00 za 29116.50, stop 27818.09, výstup 2026-10-26 22:00 za 29480.50 (pravidlo), rollů uvnitř 0, R +0.28, +725.78 $
      závěr dne 29146.25, IBS 0.118, ATR 531.26
      v2_gamma: neplatí (flip —, total GEX -36.4; řádek 2026-10-22 20:59)
      v2_put_wall: neplatí (put wall 29400.00; řádek 2026-10-22 13:29)
      v2_max_pain: platí (max pain 30100.00; řádek 2026-10-22 20:59)
    2026-11-02: vstup 2026-11-02 23:00 za 28201.00, stop 26584.38, výstup 2026-11-03 23:00 za 28410.00 (pravidlo), rollů uvnitř 0, R +0.13, +415.78 $
      závěr dne 28137.25, IBS 0.045, ATR 621.15
      v2_gamma: neplatí (flip —, total GEX -2.11; řádek 2026-11-02 21:58)
      v2_put_wall: neplatí (put wall 28500.00; řádek 2026-11-02 14:29)
      v2_max_pain: platí (max pain 29080.00; řádek 2026-11-02 21:58)
    2026-11-05: vstup 2026-11-05 23:00 za 26640.25, stop 24878.16, výstup 2026-11-08 23:00 za 26878.50 (pravidlo), rollů uvnitř 0, R +0.13, +474.28 $
      závěr dne 26744.00, IBS 0.083, ATR 746.34
      v2_gamma: neplatí (flip —, total GEX -22.9; řádek 2026-11-05 21:59)
      v2_put_wall: neplatí (put wall 28200.00; řádek 2026-11-05 14:29)
      v2_max_pain: bez dat: žádný řádek před časem čtení
    2026-11-16: vstup 2026-11-16 23:00 za 27314.75, stop 25136.66, výstup 2026-11-17 23:00 za 27382.00 (pravidlo), rollů uvnitř 0, R +0.03, +132.28 $
      závěr dne 27291.50, IBS 0.054, ATR 861.94
      v2_gamma: platí (flip 27090.00, total GEX -4.56; řádek 2026-11-16 21:59)
      v2_put_wall: neplatí (put wall 27500.00; řádek 2026-11-16 14:29)
      v2_max_pain: platí (max pain 28175.00; řádek 2026-11-16 21:59)
    2026-11-19: vstup 2026-11-19 23:00 za 26600.00, stop 24306.44, výstup 2026-11-23 23:00 za 26888.00 (pravidlo), rollů uvnitř 0, R +0.13, +573.78 $
      závěr dne 26589.75, IBS 0.110, ATR 913.33
      v2_gamma: neplatí (flip —, total GEX -25; řádek 2026-11-19 21:59)
      v2_put_wall: neplatí (put wall 27550.00; řádek 2026-11-19 14:29)
      v2_max_pain: platí (max pain 28000.00; řádek 2026-11-19 21:59)
  Srovnání pravidel (uzavřené obchody v1 podle stavu podmínky u signálu):
    v2_gamma (verze definice 1):
      vzalo: počet 2, ziskových 1, ΣR -0.00, průměr R -0.00, +19.56 $ (2026-08-05, 2026-11-16)
      vynechalo: počet 12, ziskových 8, ΣR +1.82, průměr R +0.15, +5077.64 $ (2026-07-29, 2026-08-10, 2026-08-17, 2026-08-28, 2026-09-15, 2026-10-12, 2026-10-14, 2026-10-16, 2026-10-22, 2026-11-02, 2026-11-05, 2026-11-19)
      bez dat: počet 2, ziskových 1, ΣR +0.01, průměr R +0.00, -15.44 $ (2026-07-20, 2026-07-24)
        důvody: řádek starší než 15 minut 2×
    v2_put_wall (verze definice 1):
      vzalo: počet 2, ziskových 2, ΣR +0.73, průměr R +0.36, +1953.34 $ (2026-07-20, 2026-09-15)
      vynechalo: počet 14, ziskových 8, ΣR +1.09, průměr R +0.08, +3128.42 $ (2026-07-24, 2026-07-29, 2026-08-05, 2026-08-10, 2026-08-17, 2026-08-28, 2026-10-12, 2026-10-14, 2026-10-16, 2026-10-22, 2026-11-02, 2026-11-05, 2026-11-16, 2026-11-19)
      bez dat: počet 0
    v2_max_pain (verze definice 1):
      vzalo: počet 7, ziskových 5, ΣR +0.89, průměr R +0.13, +2577.46 $ (2026-10-12, 2026-10-14, 2026-10-16, 2026-10-22, 2026-11-02, 2026-11-16, 2026-11-19)
      vynechalo: počet 0
      bez dat: počet 9, ziskových 5, ΣR +0.93, průměr R +0.10, +2504.30 $ (2026-07-20, 2026-07-24, 2026-07-29, 2026-08-05, 2026-08-10, 2026-08-17, 2026-08-28, 2026-09-15, 2026-11-05)
        důvody: bez partice dne 6×, žádný řádek před časem čtení 3×
```

## Reprodukce

Běh z 30. 12. 2026 (03:28 SEČ, 17 s) na commitu `209cae8` větve
`feat/2059-slaby-zaver-v2-popisny-beh`, z worktree bez vlastních dat, v Git Bash. Skript se od
běhu do sloučení nezměnil; v `main` je ve squash commitu PR k #2059.

```
PYTHONPATH="engine/src;api/src;news-engine/src" PYTHONIOENCODING=utf-8 \
  "<hlavní checkout>/.venv/Scripts/python.exe" scripts/describe_v2_rules_2059.py \
  --derived-dir "<hlavní checkout>/data/derived"
```

Z checkoutu s vlastními daty stačí:

```
uv run python scripts/describe_v2_rules_2059.py --derived-dir data/derived
```

- Výchozí období je 20. 7. až 25. 11. 2026, instrumenty ES a NQ.
- Skript jen čte `data/derived`. Nad stejnými particemi dá stejný výstup; partice barů se mění
  jen doplněním nebo opravou minut.
- Test: `engine/tests/test_describe_v2_rules_2059.py` (syntetické partice: bod v minulosti,
  chybějící data, hranice rollu, pátek proti pondělí a svátku, shoda s úlohou enginu).
- Čísla o dostupnosti vstupů jsou z `docs/research/2039-denni-setup-slaby-zaver-v2.md`, čísla
  o četnosti podmínek z `docs/research/2039-v2-audit-positioningu.md`.
