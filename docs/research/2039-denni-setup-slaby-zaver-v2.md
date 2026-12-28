# Denní setup „Slabý závěr“ v2: tři pravidla nad obchody v1, definice a čtení dat (#2058)

> Zápis předem (fáze 4b z #2039), 27. 12. 2026. Varianta v2 přidává k signálu v1 podmínku z opčního
> positioningu. Vlastník 19. 12. 2026 zvolil tři pravidla vedle sebe (volba D, audit #2046). Tady je
> jejich definice: co která podmínka čte, k jaké minutě, kdy je řádek platný a co se stane, když
> data chybějí. Definice v1 je v `docs/research/2039-denni-setup-slaby-zaver.md`, místo v aplikaci
> popisuje ADR-0064.
> **Žádný obchod a žádný výnos.** Stav podmínky a stav „slabý závěr“ se pro tento zápis počítaly
> jen do 25. 11. 2026 a jen k počtu, stejně jako v auditu #2046.
> **Tři detaily z auditu rozhodl vlastník 27. a 28. 12. 2026** (oddíl Rozhodnuté detaily; Rozhodnuto
> v #2039): signál bez dat se vede zvlášť, max pain se naživo čte z archivu OI při uzavření dne
> a put wall dne před US openem.
> **Podle těchto pravidel se neobchoduje:** jsou to výběry z obchodů v1, který je jen měřený.

## Shrnutí

- **Tři pravidla, každé je výběr z obchodů v1** (ADR-0064 bod 2, varianta A). Pravidlo vezme
  signál v1, jen když jeho podmínka platí. Obchod pravidla je tentýž obchod jako ve v1: stejný
  vstup, stop, výstup i náklad.

| Pravidlo | Podmínka o dni signálu D | Čte |
|---|---|---|
| `v2_gamma` kladný gamma režim řetězu dalšího dne | závěr dne ≥ flip; bez flipu total GEX > 0 | řádek `levels` řetězu dalšího obchodního dne ke konci obchodování dne D |
| `v2_put_wall` závěr nad put wall dne | závěr dne > put wall | řádek `levels` řetězu dne D před US openem dne D |
| `v2_max_pain` max pain dalšího dne nad závěrem | max pain > závěr dne | naživo archiv OI řetězu dalšího obchodního dne ve chvíli uzavření dne D; u dnů bez času uzavření řádek logu `features` ke konci obchodování dne D |

- **Úrovně řetězu jsou uložené řádky se štítkem minuty.** Čte se poslední řádek se štítkem
  nejpozději minutu před časem čtení; platí, když je nejvýš 15 minut starý. Výsledek tak nezávisí
  na tom, kdy úloha den uzavřela, a zpětný dopočet čte totéž co živý běh.
- **Max pain má dvě čtení, daná předem.** Den s časem uzavření čte archiv OI ve chvíli uzavření
  a hodnotu uloží k signálu. Den bez času uzavření (zpětný dopočet od 27. 11. 2026 do nasazení
  a popisný běh) čte řádek logu `features` stejným pravidlem jako úrovně.
- **Podmínka má tři stavy:** platí, neplatí, bez dat (s důvodem). Ukládají se u každého signálu v1
  i s přečtenými hodnotami.
- **Bez dat pravidlo signál nevezme** a obchod se v jeho srovnání vede zvlášť, ne mezi
  vynechanými. Data chybějí hlavně v týdnu rollu (pět obchodních dnů za kvartál) a při výpadku
  sběru.
- **Pravidla nemají verdikt.** Karta každého pravidla je popis: které obchody v1 vzalo, které
  vynechalo a u kterých data chyběla.

## Označení

- Setup `slaby_zaver`, varianty `v2_gamma`, `v2_put_wall` a `v2_max_pain`, každá **verze
  definice 1**. Změna čehokoli v tomto zápisu po prvním výpočtu je nová verze definice dotčené
  varianty s vlastní řadou od svého začátku (ADR-0064 bod 7).
- Instrumenty, časy a obchodní den jako v definici v1: ES a NQ zvlášť, časy v ET, obchodní den
  podle `compute/settle.is_trading_session`.
- **D** je den signálu v1. **D⁺** je nejbližší další obchodní den.
- **Řetěz dalšího dne** je opční řetěz s expirací v den D⁺, tedy složka
  `data/derived/{symbol}/{D⁺ jako RRRRMMDD}`. **Řetěz dne** je řetěz s expirací v den D.
- **Konec obchodování** dne D je 17:00 ET, ve zkrácené seanci 13:15 ET (`konec(D)` z definice v1).
  **US open** je 9:30 ET (`compute/settle.us_open_ts`), i ve zkrácené seanci.

## Společná pravidla čtení

### Závěr dne

Všechny tři podmínky porovnávají úroveň řetězu se **závěrem dne** `C(D)`: close poslední
nevyřazené minuty s `ts_min < settle_ts(D)`, tedy stejné minuty, ze které bere závěr bar v1.

Úrovně řetězu jsou v cenách kontraktu, na kterém řetěz stojí. Závěr se proto bere ve skutečné
ceně té minuty, ne v upravené ceně z definice v1:

```
C(D) = C′(D) + G(ts závěrečné minuty)
```

`C′` a `G` jsou upravená cena a součet mezer rollů z definice v1 (oddíl Ceny přes roll).

Závěr a řádek řetězu musí být z téhož kontraktu. Leží-li mezi závěrečnou minutou a štítkem
čteného řádku hranice rollu (restart enginu v den rollu před settle: řádek z rána je na starém
kontraktu, závěr už na novém), má podmínka stav „bez dat“. Cena se přes mezeru nepřepočítává.
Totéž platí pro max pain z archivu OI: je-li závěrečná minuta dne D už z nového kontraktu a řetěz
dalšího dne stojí na starém, má podmínka stav „bez dat“.

### Řádek k času čtení

Pro čas čtení `T`:

```
řádek   = poslední řádek se štítkem minuty ≤ T − 1 min
stáří   = T − (štítek + 1 min)
platný  = stáří ≤ 15 min  a  řádek nese úroveň, kterou podmínka čte
```

- Řádek se štítkem `M` popisuje minutu `[M, M + 1 min)` a vzniká až po jejím začátku. Řádek se
  štítkem `T − 1 min` je tedy poslední, který může být v čase `T` celý; řádek se štítkem `T` se
  nečte nikdy.
- Při stejném štítku platí později zapsaný řádek.
- Čte se partice UTC dne času `T`. Řádek z předchozího UTC dne by byl starší než 15 minut ve
  všech časech čtení tohoto zápisu.
- Řádek `levels` s nulovým nebo chybějícím `total_gex` je prázdný profil a neplatí.
- Mez 15 minut i prázdný profil jsou stejné jako v auditu #2046. Od #1713 (27. 10. 2026) začíná
  cyklus enginu se štítkem `M` asi 10 sekund po začátku minuty `M`.
- **Bez pohledu do budoucna.** Rozhodnutí o dni D padá nejdřív v 17:15 ET (ADR-0064 bod 3)
  a vstup je nejdřív v 18:00 ET. Nejpozdější řádek, který pravidla čtou, má štítek 16:59 ET
  (po zkrácené seanci: rozhodnutí nejdřív ve 13:30 ET, nejpozdější štítek 13:14 ET). Archiv OI
  se čte jako součást výpočtu rozhodnutí, tedy nejpozději v čase uzavření dne; obchodem je signál
  jen tehdy, když byl den uzavřen před vstupní minutou.
- **Čas uzavření dne na čtení řádků nemá vliv.** Úloha, která den uzavře později (po výpadku, při
  zpětném dopočtu od 27. 11. 2026), čte stejné řádky jako úloha, která ho uzavřela v 17:15 ET.
  Výjimkou je max pain u dne s časem uzavření: ten se čte z archivu OI ve chvíli uzavření (oddíl
  `v2_max_pain`).
- Čte se řádek tak, jak je uložený při uzavření dne. Stavy podmínek jsou součást záznamu signálu
  a pozdější změna partic ani archivu je nezmění (ADR-0064 bod 7).

## Pravidla

### `v2_gamma`: kladný gamma režim řetězu dalšího dne

```
T        = konec(D)
řádek    = levels řetězu dalšího dne:  data/derived/{symbol}/{D⁺}/levels/{UTC den T}.parquet
platí    ⇔  gex_regime(C(D), flip, total_gex) = "positive"
```

- `compute/setups.gex_regime` je jediná definice režimu v aplikaci (#209): má-li řádek flip,
  režim je kladný při `C(D) ≥ flip`; bez flipu rozhoduje znaménko `total_gex` (kladné = kladný
  režim).
- Chybějící flip nejsou chybějící data: flip není, když kumulativní profil neprochází nulou
  (`compute/levels._flip`).
- Řetěz dalšího dne se stává aktivním řetězem pipeline minutu po settle dne D (#1331), takže ke
  konci obchodování má řádek každou minutu.
- Závěr dne je z minuty před settle (15:59 ET), řádek řetězu z konce obchodování (16:59 ET).
  Stejně to měřil audit #2046, podle kterého vlastník pravidlo volil: po volbě rozhodnutí po
  konci obchodování (ADR-0064 bod 3) platí jeho čísla pro konec. Čtení v settle by mělo řádek ze
  stejné minuty jako závěr, ale řetěz dalšího dne je v tu chvíli ještě vedlejší (nižší kadence)
  a log `features` jeho max pain v settle nenese (2 ze 107 dnů v auditu).

### `v2_put_wall`: závěr nad put wall dne

```
T        = us_open_ts(D)                                   9:30 ET dne D
řádek    = levels řetězu dne:  data/derived/{symbol}/{D}/levels/{UTC den T}.parquet
platí    ⇔  C(D) > put_wall
```

- Put wall je strike pod cenou s nejzápornějším čistým GEX (`compute/levels._put_wall`). Řádek ji
  nese k ceně minuty, ve které vznikl; podmínka ji porovnává se závěrem téhož dne.
- Řádek bez put wall (pod cenou není žádný strike profilu) neplatí.
- Nerovnost je ostrá: závěr přesně na zdi není „nad zdí“. Zeď sama je definovaná ostře (strike
  pod cenou).
- Minutu čtení a nerovnost zvolil vlastník (rozhodnutý detail 3).

### `v2_max_pain`: max pain dalšího dne nad závěrem

```
platí    ⇔  max_pain > C(D)

den s časem uzavření:
  max_pain = max_pain_strike(archiv OI řetězu dalšího dne pod klíčem dne D), čtený při uzavření dne

den bez času uzavření (zpětný dopočet, popisný běh):
  T        = konec(D)
  řádek    = log features, řádky s expiry = D⁺:  data/derived/{symbol}/features/{UTC den T}.parquet
  max_pain = max pain toho řádku
```

- **Který zdroj platí, je dané předem** tím, jestli den má čas uzavření (definice v1, oddíl
  Pravidlo), ne výpadkem. Druhý zdroj nenastupuje jako náhrada: den s časem uzavření, kterému
  archiv řetěz nenese, má stav „bez dat“ a log se u něj nečte.
- **Den s časem uzavření.** Úloha při uzavření dne (nejdřív 17:15 ET, ADR-0064 bod 3) přečte
  archiv OI (`oi_eod`) řetězu dalšího dne pod klíčem dne D a spočítá max pain stejným čtením
  a toutéž čistou funkcí jako zbytek aplikace (`OIRepository.values_for`, součet přes série, →
  `compute/setups.max_pain_strike`). Čtení je součást výpočtu rozhodnutí. Hodnotu uloží k signálu
  i s časem přečtení a později ji nemění.
  - Do budoucna se nedívá: vstup je nejdřív v 18:00 ET. Když úloha den uzavře až ve vstupní
    minutě nebo po ní, je signál neprovedený (pozdní rozhodnutí) a není obchodem žádného pravidla.
  - Archiv drží pod klíčem (řetěz, den) jediný stav a přes den ho přepisuje. Stav z chvíle
    uzavření proto později z uložených dat odvodit nejde; zdrojem je uložený záznam signálu,
    stejně jako u času uzavření dne ve v1.
  - Nenese-li archiv pod klíčem dne D pro řetěz žádný řádek, nebo z něj max pain nejde spočítat,
    je stav „bez dat“. Jinou podmínku platnosti (stáří nebo úplnost archivu) čtení nemá, stejně
    jako max pain jinde v aplikaci.
- **Den bez času uzavření** (zpětný dopočet od 27. 11. 2026 do nasazení a popisný běh fáze 4c).
  Archiv tam už nese i zápisy z doby po rozhodnutí (nejpozdější zápis klíče byl 177 minut po konci
  obchodování), proto se čte řádek logu `features` společným pravidlem čtení: poslední řádek
  řetězu dalšího dne se štítkem nejpozději 16:59 ET, nejvýš 15 minut starý.
  - Log `features` nese max pain aktivního řetězu pipeline. Počítá ho detektor setupů každou
    minutu z archivu OI (`setups._refresh_max_pain` → `compute/setups.max_pain_strike`): řádek
    logu je stav archivu v té minutě.
  - Řetěz dalšího dne je aktivní od minuty po settle (#1331, souvisle od 7. 10. 2026), takže
    řádek s `expiry = D⁺` existuje jen z hodiny mezi settle a koncem obchodování.
  - Řádek bez max pain (archiv řetěz v tu minutu neměl) neplatí.
- Nerovnost je ostrá, jako v auditu #2046.
- Max pain pro graf, tendenci a intradenní setupy se nemění: pravidlo archiv jen čte, jednou za
  den a mimo minutový cyklus.
- Zdroj a chvíli čtení zvolil vlastník (rozhodnutý detail 2, varianta E).

## Stav podmínky a výběr obchodů

Každá podmínka má u signálu jeden ze tří stavů:

| Stav | Kdy |
|---|---|
| platí | vstup je platný a nerovnost platí |
| neplatí | vstup je platný a nerovnost neplatí |
| bez dat | platný vstup není; stav nese důvod |

Platný vstup je platný řádek (oddíl Řádek k času čtení); u max pain z archivu OI archiv, který
řetěz nese a ze kterého jde max pain spočítat.

Důvody stavu „bez dat“:

| Důvod | Kdy |
|---|---|
| řetěz se nesleduje | složka expirace řetězu neexistuje |
| bez partice dne | složka řetězu je, partice UTC dne času čtení ne |
| žádný řádek před časem čtení | partice je, řádek se štítkem ≤ T − 1 min ne |
| řádek starší než 15 minut | poslední řádek je starší |
| prázdný profil | řádek `levels` má nulový nebo chybějící `total_gex` |
| řádek bez úrovně | řádek nenese put wall, nebo řádek logu nenese max pain |
| archiv OI řetěz nenese | u dne s časem uzavření nemá archiv pod klíčem dne D pro řetěz dalšího dne žádný řádek, nebo z něj max pain nejde spočítat |
| hranice rollu mezi řádkem a závěrem | řádek nebo řetěz archivu OI a závěr dne jsou z různých kontraktů (oddíl Závěr dne) |

- **Pravidlo vezme signál v1, jen když jeho podmínka platí.** Při stavu „neplatí“ je obchod v1
  pro pravidlo **vynechaný**. Při stavu „bez dat“ ho pravidlo také nevezme, ale ve srovnání se
  vede ve třetí skupině **bez dat**, ne mezi vynechanými (rozhodnutý detail 1).
- Obchod pravidla je obchod v1 se stejným vstupem, stopem, výstupem, důvodem a nákladem. Pravidlo
  nemá vlastní stav pozice: signál, který vynechá, nekoupí, a slabý závěr, který přijde, dokud
  obchod v1 běží, signálem není ani pro pravidlo (ADR-0064 bod 2).
- Neprovedený signál v1 (pozdní rozhodnutí, vstupní minuta chybí, open na stopu nebo pod ním)
  není obchod v1, tedy ani obchod žádného pravidla. Stavy podmínek se k němu ukládají také.
- Tři pravidla se vyhodnocují nezávisle. Žádné nehlasuje s jiným.

## Co se ukládá a počítá

- **U každého signálu v1** (obchod i neprovedený signál) kontext positioningu: závěr dne `C(D)`
  a pro každou ze tří podmínek stav, důvod (u „bez dat“), přečtené hodnoty (flip a total GEX; put
  wall; max pain) a štítek přečteného řádku; u max pain z archivu OI místo štítku čas přečtení.
  Ukládá se při uzavření dne signálu spolu se signálem a později se nemění (ADR-0064 bod 7).
- **Zpětný dopočet** (27. 11. 2026 až nasazení) čte řádky `levels` stejným pravidlem jako živý
  běh a max pain z logu `features`. Kde partice nebo řádek nejsou, je stav „bez dat“.
- **Karta pravidla** (pravidlo × instrument) počítá stejné metriky jako karta v1 (definice v1,
  oddíl Co se ukládá a počítá), jen přes obchody, které pravidlo vzalo. Denní řada pravidla nese
  v každém obchodním dni hodnotu jen těchto obchodů; ostatní dny mají 0 $.
- **Srovnání** u každého pravidla: počet, ΣR a průměr čistého R ve třech skupinách obchodů v1
  (vzalo, vynechalo, bez dat). Počty tří skupin dávají dohromady počet obchodů v1.
- Součty počítá při čtení tatáž čistá funkce jako u v1 (ADR-0064 bod 1).

## Měření

- Začátek řady je stejný jako u v1: první den s rozhodnutím 27. 11. 2026.
- **Pravidla nemají verdikt ani kontrolní body.** Žádné z nich nebude mít za rok dost obchodů
  (audit #2046: odhadem 2 až 12 ročně u gamma režimu a put wall dne) a rozdíl proti v1 se za rok
  průkazně neukáže (definice v1, oddíl Co rok umí a neumí rozhodnout). Karty a srovnání jsou
  popis. V kontrolních bodech v1 se k nim jen přiloží.
- Šest skupin obchodů na instrument (tři pravidla × vzalo a vynechalo) znamená víc šancí na planý
  rozdíl. Kdyby z popisu později vzešel jeden filtr, je to nové rozhodnutí vlastníka s vlastním
  zápisem předem a vlastním dopředným měřením (audit #2046).
- Čím by se rozdíl měřil, až bude co měřit: průměr čistého R obchodů, které pravidlo vzalo, proti
  průměru těch, které vynechalo, na týchž obchodech v1.

## Kdy data chybějí

Měření dostupnosti ke konci obchodování, 112 obchodních dnů 20. 7. až 24. 12. 2026
(`scripts/measure_v2_inputs_2058.py`, jen čte; první číslo ES, druhé NQ):

| Vstup | Platný řádek | Stáří platného řádku (min) | Kdy chybí |
|---|---|---|---|
| `levels` řetězu dalšího dne ke konci obchodování | 99 · 97 ze 112 | medián 0, nejvíc 2 · 4 | týden rollu 5 dnů (10. až 16. 12.); řádek starší než 15 minut 8 dnů; prázdný profil 0 · 2 dny |
| `levels` řetězu dne před US openem | 99 · 100 ze 112 | — | bez partice 6 dnů (17. 9. a 11. až 17. 12.); starší než 15 minut 4 dny; prázdný profil 2 · 1 den; žádný řádek před openem 1 den |
| max pain v logu `features` ke konci obchodování, dny od 7. 10. | 46 · 46 z 56 | medián 0, nejvíc 13 · 1 | týden rollu 5 dnů; starší než 15 minut 2 dny; žádný řádek řetězu 3 dny (9. 10., 30. 10., 5. 11.) |
| archiv OI řetězu dalšího dne pod klíčem dne (dnešní stav archivu) | 108 · 108 ze 112 | — | týden rollu 4 dny (11., 14., 15. a 16. 12.) |

- **Týden rollu.** Od dne rollu jede pipeline na novém kontraktu a denní řetězy dobíhajícího
  kontraktu se nesledují (ADR-0039 bod 1). Řetěz dalšího dne proto chybí pět obchodních dnů (den
  rollu ke konci obchodování a čtyři další dny: 10. až 16. 12.) a řetěz dne pět dnů (11. až
  17. 12.). Opakuje se to každý kvartál, příště kolem 11. 3. 2027: podmínka čtená z řádků má stav
  „bez dat“ asi 20 obchodních dnů ročně, všechny tři naráz asi 16. Archiv OI nese řetěz dalšího
  dne ještě v den rollu, takže max pain čtený naživo chybí při rollu v settle čtyři dny za
  kvartál (11., 14., 15. a 16. 12.), asi 16 ročně.
- **Výpadek sběru.** Řádek starší než 15 minut znamená, že v tu chvíli stál sběr (stojí i aktivní
  řetěz).
- **Log `features`** má proti `levels` navíc dva dny bez řádku (30. 10. a 5. 11. 2026): detektor
  setupů v hodině po settle řádky řetězu dalšího dne nepsal, ačkoli úrovně řetězu vznikaly. Od
  7. 10. má platný řádek `levels` 48 (ES) a 47 (NQ) dnů z 56, log 46 u obou.
- Ze slabých závěrů do 25. 11. 2026 (17 u ES, 18 u NQ; jen k počtu) má platný řádek `levels`
  řetězu dalšího dne 15 · 15, platnou put wall dne před US openem 16 · 18 a platný max pain
  v logu 5 ze 6 · 8 z 9 slabých závěrů od 7. 10. (přes všechny dny 6 ze 17 · 8 z 18).

## Rozhodnuté detaily

Tři detaily z auditu #2046 rozhodl vlastník 27. 12. 2026: **1 A, 2 E a 3 A** (Rozhodnuto v #2039).
Tabulky jsou ve znění, v jakém je session předložila; u bodu 2 doporučila A a po námitce
vlastníka doplnila variantu E (řádek E je shrnutí, doslovné znění je v #2039,
issuecomment-8129650807). Text pravidel výše odpovídá zvoleným variantám.

K variantě E vlastník 28. 12. 2026 potvrdil tři čtení session (#2039, issuecomment-8129782002):
když archiv OI řetěz nenese, log se jako náhrada nečte; archiv se čte stejně jako intradenní max
pain, bez další podmínky platnosti; závěr dne a řetěz archivu z různých kontraktů dají „bez dat“.

### 1. Signál s chybějícím nebo neplatným vstupem

Jak často: v týdnu rollu vždy (každá podmínka asi 20 obchodních dnů ročně) a při výpadku sběru; v měřených 112
dnech nemá platný řádek `levels` 12 až 15 dnů podle vstupu a instrumentu, log `features` 10 z 56
dnů od 7. 10.

| Varianta | Co pravidlo udělá | + | − | Kdo musí co dělat |
|---|---|---|---|---|
| **A nevezme a vede zvlášť (zvoleno)** | signál nevezme, zapíše důvod; ve srovnání je obchod ve třetí skupině „bez dat“ | odpovídá ADR-0064 bodu 2 („vezme signál v1, jen když platí podmínka“); skupiny „vzalo“ a „vynechalo“ obsahují jen obchody, u kterých se podmínka opravdu vyhodnotila | karta pravidla přijde o obchody z týdne rollu a z výpadků; tři skupiny místo dvou | nikdo |
| B vezme jako v1 | signál vezme, zapíše důvod | pravidlo nepřijde o žádný obchod | neodpovídá ADR-0064 bodu 2; do karty pravidla se dostanou obchody, které positioning nevybral. U gamma režimu nechá podmínka podle auditu 1 z 15 (ES) a 2 z 15 (NQ) slabých závěrů a další 2 a 3 slabé závěry platný řádek neměly: nevybraných slabých závěrů by bylo víc než vybraných | nikdo |
| C nevezme a počítá mezi vynechané | signál nevezme; ve srovnání je mezi vynechanými | dvě skupiny | skupina „vynechalo“ míchá obchody, kde podmínka neplatila, s obchody, kde se nevyhodnotila; srovnání vzatých a vynechaných tím ztrácí smysl | nikdo |

Stavy podmínek se ukládají ve všech variantách stejně. Volba mění jen to, do které skupiny obchod
patří.

### 2. Zdroj max pain řetězu dalšího dne a minuta čtení

Oba zdroje jsou tatáž data: log `features` je minutový otisk archivu OI.

- Archiv OI drží pod klíčem (řetěz, den) jediný stav a přes den ho přepisuje. Poslední zápis
  klíče dne D pro řetěz dalšího dne padl později než hodinu po konci obchodování v 56 (ES)
  a 57 (NQ) ze 108 dnů, do konce obchodování ve 32 a 35; u 11 dnů čas zápisu neznáme.
- Kde jsou oba zdroje, dávají stejný max pain ve 41 ze 43 dnů (ES) a 42 ze 43 (NQ; audit #2046,
  do 17. 12. 2026).

| Varianta | Co se čte | + | − | Kdo musí co dělat |
|---|---|---|---|---|
| A log `features` ke konci obchodování (původní doporučení session) | poslední řádek řetězu dalšího dne se štítkem ≤ 16:59 ET, nejvýš 15 minut starý | uložený řádek se štítkem: stejná hodnota naživo, při pozdním uzavření dne, ve zpětném dopočtu i v popisném běhu; stejné pravidlo čtení jako u dvou ostatních vstupů | řádek je jen z hodiny po settle a jen když detektor setupů běžel: od 7. 10. 2026 platný ve 46 z 56 dnů (o dva dny méně než `levels` u ES, o jeden u NQ); popisný běh (fáze 4c) pokryje jen 6 ze 17 (ES) a 8 z 18 (NQ) slabých závěrů, starší log řetěz dalšího dne skoro nenese; četnost podmínky v auditu (nechá 14 a vynechá 3 u ES, 18 a 0 u NQ) je z archivu OI, ne z logu | nikdo |
| B archiv OI ve chvíli uzavření dne | `oi_eod` s klíčem dne D pro řetěz dalšího dne v čase, kdy úloha den uzavírá (nejdřív 17:15 ET) | je k dispozici ve 108 ze 112 dnů (chybí jen týden rollu) a nezávisí na běhu detektoru | hodnota závisí na čase uzavření dne: ve zpětném dopočtu (27. 11. 2026 až nasazení) a v popisném běhu nese i zápisy z doby po rozhodnutí (nejpozdější zápis klíče byl 177 minut po konci obchodování), tedy pohled do budoucna; z uložených dat ji později nejde znovu odvodit; jiné pravidlo čtení než u ostatních vstupů | nikdo |
| C archiv OI, jen když byl naposledy zapsán do konce obchodování | jako B, ale platí jen s posledním zápisem ≤ konec(D) | bez pohledu do budoucna | platný jen ve 32 (ES) a 35 (NQ) ze 108 dnů | nikdo |
| D log, a když chybí, archiv | A s náhradou B | nejvíc dnů s hodnotou | dvě cesty k témuž údaji; kterou hodnotu signál dostal, závisí na výpadku; nevýhoda B zůstává u všech dnů bez logu | nikdo |
| **E naživo archiv OI při uzavření dne, zpětně log `features` (zvoleno)** | den s časem uzavření: archiv OI ve chvíli uzavření, hodnota uložená k signálu s časem přečtení; den bez času uzavření (zpětný dopočet od 27. 11. 2026 do nasazení, popisný běh 4c): řádek logu jako v A | živý záznam nezávisí na detektoru intradenních setupů (log od 7. 10. chyběl 30. 10. a 5. 11., i když archiv i úrovně řetězu byly v pořádku); archiv má řetěz ve 108 ze 112 dnů, chybí jen týden rollu; je to táž hodnota, ze které se max pain počítá jinde v aplikaci; do budoucna se nedívá, vstup je až v 18:00 ET | dvě pravidla čtení, ale které platí, je dané předem (má den čas uzavření, nebo ne), ne výpadkem jako u D; živou hodnotu nejde znovu odvodit z partic, zdrojem je uložený záznam; zpětné dny zůstávají jako v A (popisný běh pokryje 6 ze 17 a 8 z 18 slabých závěrů); jak často se archiv mezi 16:59 a 17:15 ET liší od řádku logu, z dat nevíme | nikdo |

Proč E místo A: log `features` je vedlejší produkt detektoru intradenních setupů a max pain
řetězu dalšího dne nese jen proto, že se ten řetěz po settle stane aktivním. Primární data jsou
archiv OI. Výhrada k archivu (přepisuje se, takže jeho stav z 17:15 ET později nejde zjistit)
platí jen zpětně; naživo ho úloha přečte při uzavření dne a hodnotu uloží. Kontrola 27. 12. 2026:
max pain v logu ke konci obchodování se shoduje s přepočtem z dnešního archivu OI ve všech šesti
obchodních dnech 17. až 24. 12. 2026 u ES i NQ. Minutové ukládání max pain všech sledovaných
řetězů session nenavrhla: byla by to práce navíc v minutovém cyklu a pravidlo potřebuje jednu
hodnotu denně.

### 3. Put wall dne: minuta čtení a nerovnost

Put wall je z definice strike pod cenou minuty, ve které řádek vznikl. Čtená ke konci dne by
proto ležela pod závěrem skoro vždy (původní kandidát z auditu platil v 97 až 100 % dnů); taková
minuta se nenabízí.

| Varianta | Co se čte | + | − | Kdo musí co dělat |
|---|---|---|---|---|
| **A před US openem dne D, ostrá nerovnost (zvoleno)** | poslední řádek řetězu dne se štítkem ≤ 9:29 ET; platí `C(D) > put wall` | takto ji měřil audit #2046, podle kterého vlastník pravidlo volil (ze slabých závěrů nechá 5 a vynechá 11 u ES, 2 a 16 u NQ); platný řádek v 99 (ES) a 100 (NQ) ze 112 dnů; řádek vzniká po ranním zveřejnění OI (do 7:00 CT) | publikaci OI engine ráno teprve dobírá (#463); jestli ji řádek v 9:29 ET už nesl celou, z dat úrovní poznat nejde | nikdo |
| B ke konci obchodování předchozího dne, ostrá nerovnost | řádek řetězu dne se štítkem ≤ 16:59 ET předchozího obchodního dne (tentýž řádek, který čte `v2_gamma` o den dřív) | jeden řádek slouží dvěma pravidlům; zeď je známá den předem | zeď stojí na OI o den starším a na ceně předchozího závěru, takže podmínka zahrne i noční pohyb; platný řádek v 98 (ES) a 95 (NQ) ze 112 dnů (první den měření 20. 7. předchozí den v datech nemá, bez něj ze 111); sdílí výpadky s `v2_gamma`; je to jiná úroveň než v auditu (ve dnech 20. 7. až 24. 12. s oběma úrovněmi stejná jen ve 29 z 92 u ES a 13 z 91 u NQ) a ze slabých závěrů nechá 4, vynechá 10 a u 3 nemá data (ES), u NQ 3, 12 a 3 | nikdo |
| C jako A, neostrá nerovnost | platí `C(D) ≥ put wall` | závěr přesně na zdi se počítá jako udržená zeď | odchylka od auditu; zeď sama je definovaná ostře (strike pod cenou) | nikdo |

Závěr přesně na zdi nenastal v žádném z 92 dnů se závěrem do 25. 11. 2026, v žádné z obou minut
čtení. Volba nerovnosti na těchto datech nic nemění.

## Co se nesmí

- Počítat výnos nebo výsledek podmíněný rysem positioningu dřív, než je tento zápis se zvolenými
  detaily v `main`.
- Měnit pravidla podle popisného běhu (fáze 4c) nebo podle dopředných výsledků. Úprava je nová
  verze definice s vlastní řadou.
- Vybírat z tří pravidel jedno „nejlepší“ bez nového zápisu předem.

## Reprodukce

```
python scripts/prod.py psql "<dotaz z docstringu skriptu>" > oi_times.txt
uv run python scripts/measure_v2_inputs_2058.py --to 2026-12-24 --oi-times oi_times.txt
```

Skript jen čte `data/derived` na PC a export časů zápisu archivu OI; nic nezapisuje. Stav podmínky
a slabý závěr počítá jen do 25. 11. 2026. Test: `engine/tests/test_measure_v2_inputs_2058.py`.
Čísla o četnosti podmínek jsou z auditu `docs/research/2039-v2-audit-positioningu.md`.
