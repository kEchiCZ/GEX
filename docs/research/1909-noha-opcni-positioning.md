# Noha K1 nad opčním positioningem ES a knihy MES / MNQ: předregistrace k cíli Sharpe ≥ 2 (#1909)

> Rozhodnutí vlastníka: 28. 11. 2026 varianta **C** z `1901-portfolio-sharpe2-holdout.md` (nová hypotéza nad
> opčním positioningem, zadání #1909). 30. 11. 2026: cíl je Sharpe 2 a víc **pro NQ a pro ES zvlášť**, kniha
> jednoho instrumentu smí mít víc setupů a Sharpe se hodnotí za knihu (varianta A; varianta B, Sharpe 2 pro
> jeden setup sám, je #1917); obchodují se jen futures MNQ a MES, opční data jsou jen vstup pravidla; výsledek
> kolem 1,9 bere vlastník jako přijatelný. 1. 12. 2026: hlavní pravidlo K1 se dvěma vedlejšími variantami,
> v #1909 žádná nová noha MNQ (noha MNQ bez opčních dat je zadání #1925).
> Zapsáno po skončení seance 1. 12. 2026 (17:00 ET) a sloučeno před rozhodovacím časem K1 první dopředné
> seance 2. 12. 2026 (15:30 ET = 20:30 UTC); čas sloučení je v historii gitu. Do zápisu nebyl spočítán žádný
> výnos pravidla K1 ani jeho variant; co bylo vidět dřív, je v oddíle „Co už bylo vidět“.
> Doplněno 1. 12. 2026 po sloučení: oddíl „Běh na historii 20. 7. – 1. 12. 2026“ a odrážka o něm ve Shrnutí.
> Ostatní text předregistrace se nezměnil.
> Jednotky: čisté USD po nákladech (MES 0,744 b = 3,72 $, MNQ 1,11 b = 2,22 $ za round-trip), denní řada přes
> všechny obchodní dny včetně nul, Sharpe = Ø / σ × √252.
> **Podle těchto pravidel se neobchoduje.**

## Shrnutí

- **Hypotéza K1** (1 MES, nejvýš 1 obchod denně): v 15:30 ET, je-li řetěz 0DTE na ES v kladném gamma režimu,
  vstup proti pohybu od předchozího close; stop 10 b (50 $), jinak výstup v 16:00 ET. Dvě vedlejší varianty
  se vykazují vždy: (a) totéž v záporném režimu, (b) totéž bez podmínky režimu.
- **Hlavní testy cíle** jsou dva, každý zvlášť: **kniha MES** = 2× `a1_ES` + w× K1 a **kniha MNQ** =
  5× `fomc_night_NQ` + 1× `s1_NQ`. Obě jsou nové hypotézy s měřením od 2. 12. 2026. Společná kniha `K3v`
  z #1901 běží beze změny a tady se uvádí jen doplňkově.
- **Hypotéza je post-hoc.** Vznikla po pohledu na tabulku z #1901, kde reverze do závěru v kladné gammě
  vyšla na ES nejlépe ze čtyř buněk (+2,7 b na obchod, t 1,9, 41 obchodů, bez stopu). Přínos samotného
  positioningu tam doložen nebyl (rozdíl režimů 1,3 b, t ≈ 0,5).
- **Postup:** jediný běh skriptu na historii 20. 7. – 1. 12. 2026 (popis, ne důkaz; určí váhu w a to, jestli
  se K1 vůbec měří dál), pak dopředné měření bez obchodování. Závazné kontrolní body po 252, 504 a 756
  seancích: **2. 12. 2027**, 1. 12. 2028 a 4. 12. 2029.
- **Co čekat:** rok měření umí cíl zamítnout nebo doložit kladnou hranu; Sharpe > 2 doloží zřídka (při
  skutečném Sharpe 3,0 ve 12 % případů). Pozorovaný Sharpe 1,9 po roce znamená „cíl otevřený, kladná hrana
  nedoložena“ (práh 2,14).
- **Běh na historii (1. 12. 2026, popis, ne důkaz):** K1 má 45 obchodů a Sharpe +0,42 ± 1,63, hrana není
  odlišitelná od nuly. Přínos positioningu doložen není a vyšel s opačným znaménkem (záporný režim dopadl
  lépe). Průměr denních USD je nad nulou, K1 se proto měří dopředně s vahou **w = 7**. Kniha MES 2 : 7 má na
  95 dnech Sharpe 1,34 (bez K1 1,49), kniha MNQ 5 : 1 má 3,25.

## Co se měří

| Řada | Složení | Role |
|---|---|---|
| K1 | 1 MES, reverze do závěru při kladném režimu 0DTE, stop 10 b | noha, popisně |
| (a) | totéž při záporném režimu | vedlejší varianta |
| (b) | totéž bez podmínky režimu | vedlejší varianta |
| `a1_ES`, `fomc_night_NQ`, `s1_NQ` | nohy zmrazeného skriptu #1901 po 1 mikru | nohy, popisně |
| **kniha MES** | 2× `a1_ES` + w× K1; skončí-li K1 po běhu na historii, 2× `a1_ES` | **hlavní test cíle pro ES** |
| **kniha MNQ** | 5× `fomc_night_NQ` + 1× `s1_NQ` | **hlavní test cíle pro NQ** |
| kniha MES 2 : 1 | 2× `a1_ES` + 1× K1 (K1 v jednotce ADR-0038) | doplňkově |
| `K3v`, `K3v` + w× K1 | společná kniha ES + NQ z #1901 a táž s K1 | doplňkově, cílem není |

Závazné znění pravidel je v docstringu `scripts/measure_positioning_leg_1909.py`; nohy #1901, mřížku seance
a rolly bere skript importem ze zmrazeného `scripts/measure_portfolio_legs_1901.py`.

### Pravidlo K1

1. **Den:** obchodní seance (`compute/settle.is_trading_session`), ne zkrácená, s barem 15:29 ET v datech;
   bez rollu s prvním barem nového kontraktu po 9:30 a nejpozději v 16:00 ET.
2. **Ceny:** P = close baru 15:29 ET (cena v 15:30:00). C = close poslední minuty RTH bezprostředně předchozí
   obchodní seance (15:59 ET, ve zkrácené 12:59 ET), převedený do cen kontraktu dne; ta seance musí mít
   v posledních 5 minutách RTH aspoň jeden bar. Chybí-li C nebo je P = C, den je bez obchodu.
3. **Režim:** `compute/setups.gex_regime(P, flip, total_gex)`, tedy stejná čistá funkce jako v aplikaci, nad
   posledním řádkem `data/derived/ES/{YYYYMMDD}/levels/{den}.parquet` (řetěz s expirací v den seance) se
   štítkem 15:24 až 15:28 ET. Je-li flip známý, režim je kladný při P ≥ flip; jinak rozhoduje znaménko
   TotalGEX. Bez řádku v okně, nebo s řádkem bez flipu a s nulovým či chybějícím TotalGEX, je režim
   neurčený.
4. **Vstup:** při kladném režimu proti pohybu P − C (P > C short, P < C long) za open baru 15:30 ET.
5. **Stop:** 10 b od vstupu = 50 $ na 1 MES (ADR-0038), pevný, nikdy se nezvětšuje. Kontrola každou minutu
   15:30–15:59 ET na high / low; plnění za cenu stopu, a otevře-li bar až za stopem, za jeho open.
6. **Výstup:** jinak za open baru 16:00 ET.
7. **Výsledek:** čisté USD = (hrubé body − 0,744 b) × 5 $.

Výběr dne a směru používá jen údaje známé v 15:30:00 ET; test na syntetických datech ověřuje, že přepsání
všech barů od 15:30 ET a přidání řádků levels se štítkem 15:29 a pozdějším rozhodnutí nezmění.

Příklad vstupních podmínek (bez výsledku): 11. 11. 2026 předchozí close 7544,75, cena v 15:30 ET 7646,75
(+102,0 b), flip 7547,2, TotalGEX kladný → režim kladný, K1 by prodal 1 MES se stopem 10 b nad vstupem.
12. 11. 2026 předchozí close 7642,5, cena 7617,0 (−25,5 b), flip 7451,5 → režim kladný, K1 by koupil.

### Knihy a váha w

- **w = max(1, ⌊2 σ(`a1_ES`) / σ(K1) + 0,5⌋)**, kde σ je směrodatná odchylka denních čistých USD 1 mikra do
  1. 12. 2026 včetně nul: `a1_ES` od první seance barů (29. 7. 2024), K1 od 20. 7. 2026. K1 tak v knize nese
  stejné denní riziko jako 2× `a1_ES`; je to stejný postup, jakým vznikly váhy `K3v` (poměr ≈ 1/σ).
- Váhu určí jediný běh na historii, zapíše se sem a dál se nemění; pozdější běhy ji dostávají přes `--weight`
  a skript vedle ní vypíše hodnotu ze vzorce (rozdíl = někdo přepsal stará data, patří do #1909).
- Předem ji neznáme, σ K1 se před zápisem nepočítala. Z nepodmíněného rozsahu posledních 30 minut a četnosti
  kladného režimu vychází hrubý odhad 7 až 11 kontraktů.
- **Váhy jsou poměr rizika, ne účet.** Jednotka ADR-0038 je 1 MES se stopem 50 $; kniha s w kontrakty K1 by na
  účtu 5 000 $ riskovala w × 50 $ na obchod. Knihu v jednotce ADR-0038 ukazuje doplňkový řádek 2 : 1.
- Kniha MNQ přebírá váhy z `K3v` (5 : 1) a novou nohu nedostává.

## Proč tahle hypotéza

- **Mechanismus:** kdo drží opce proti zákazníkům s kladnou gammou, zajišťuje se proti pohybu (prodává do
  růstu, kupuje do poklesu), a pohyb do závěru tím tlumí; při záporné gammě se zajišťuje po směru pohybu.
- **Literatura:** Baltussen, Da, Lammers, Martens (2021) měří na futures S&P 500 (1996 – 5/2020), že výnos do
  poslední půlhodiny předpovídá výnos poslední půlhodiny hlavně ve dnech se zápornou čistou gamma expozicí
  (β 6,63, t 4,78, R² 3,58 %), při nezáporné ne (β 0,82, t 1,03, R² 0,05 %; tabulka 7). To dokládá chybějící
  momentum v kladné gammě, **ne reverzi**; reverzi naznačuje jen vlastní tabulka z #1901.
- **Proč ES a ne NQ:** řetěz 0DTE na NQ má asi 18× menší open interest (medián 3 297 proti 60 467 kontraktům)
  a stop 25 b na 1 MNQ zasáhne náhodná výchylka posledních 30 minut v 59 % dnů (u ES 10 b v 31 %).
- **Kolik je potřeba:** `a1_ES` má do 25. 11. 2026 Sharpe 1,36. Aby kniha dvou nohou se stejným rizikem měla
  2,0, musí mít nová noha Sharpe 2√(2 + 2ρ) − SR(`a1_ES`):

  | Korelace nohou ρ | `a1_ES` drží 1,36 | 75 % (1,02) | 50 % (0,68) |
  |---|---|---|---|
  | −0,2 | 1,17 | 1,51 | 1,85 |
  | 0 | 1,47 | 1,81 | 2,15 |
  | +0,2 | 1,74 | 2,08 | 2,42 |

  Jedna noha tedy stačí jen tehdy, když `a1_ES` své číslo udrží a K1 má sama Sharpe kolem 1,5.

## Co už bylo vidět (hypotéza je post-hoc)

Z `1901-kandidati-mnq-mes.md` a auditu dat pro #1909. Výnos podmíněný positioningem se po tabulce H2 už
nepočítal.

- **H1, momentum do závěru** (vstup 15:30 ET po směru pohybu od předchozího settle, výstup 16:00 ET, čisté
  body): NQ −5,8 b (t −2,3, 545 obchodů), ES −2,0 b (t −3,8, 551 obchodů). Opačná strana, tedy nepodmíněná
  reverze na ES, z toho vychází kolem +0,5 b na obchod (t ≈ 1,0).
- **H2, reverze do závěru podle gamma režimu** (bez stopu, čisté body): kladná gamma ES +2,7 b (t 1,9, n 41),
  NQ +8,6 b (t 0,9, n 36); záporná gamma ES +1,4 b (t 0,6, n 41), NQ −1,3 b (t −0,1, n 43). K1 je nejlepší
  ze čtyř buněk téže tabulky; popisný roční Sharpe té buňky je řádu 3 s chybou kolem 1,8 a je nadhodnocený
  výběrem. Rozdíl režimů na ES je 1,3 b s t ≈ 0,5.
- **Stop:** u momentum nohy na NQ dal tvrdý stop 25 b Sharpe 0,79 proti 1,29 se stopem 50 b. Těsný stop
  výsledek zhoršil a u K1 to může být stejné; stop se přesto nezvětšuje (ADR-0038).
- **Zdi 0DTE** nedrží lépe než náhodná procházka (`1019-zdi-outright.md`, #1462), proto pravidlo zdi nepoužívá.
- **Audit dat bez výnosů** (20. 7. – 27. 11. 2026, 95 všedních dnů): režim v 15:30 ET na ES záporný 45× /
  kladný 42× / neurčený 8×, na NQ 43 / 43 / 9; shoda režimu ES v 15:30 a 15:00 ET 84 %; shoda ES × NQ 79 %;
  v listopadu byl ES kladný jen 4× z 18. Flip je v 15:30 ET známý ve 33 dnech ze 63 (22. 8. – 27. 11.),
  jinak rozhoduje znaménko TotalGEX. Nepodmíněný rozsah posledních 30 minut ES má medián 15 b.

## Výchozí stav do 25. 11. 2026 (popis, ne důkaz)

Zmrazený skript #1901, 587 obchodních dnů od 29. 7. 2024; v závorce 95% interval.

| Řada | Sharpe | Poznámka |
|---|---|---|
| `a1_ES` (kniha MES bez K1) | 1,36 (0,08 až 2,65) | 92 aktivních dnů, σ 109 $ / den na 1 MES |
| `fomc_night_NQ` | 1,55 (0,26 až 2,83) | 19 aktivních dnů |
| `s1_NQ` | 1,24 (−0,05 až 2,52) | 293 aktivních dnů |
| kniha MNQ 5 : 1 | 1,98 (0,69 až 3,27) | korelace s `a1_ES` +0,03 |
| `K3v` | 2,37 (1,08 až 3,67) | hlavní test #1901, beze změny |

Nohy i váhy se vybíraly na těchto datech (po holdoutu), čísla jsou nadhodnocená. Kniha MNQ je podmnožina
`K3v`: její dopředný výsledek není na `K3v` nezávislý a jako samostatný test vzniká až tady.

## Kritéria a kontrolní body

Začátek: první dopředná seance 2. 12. 2026 (`--from 2026-12-02`). Počítají se obchodní dny podle
`is_trading_session`, tedy z kalendáře, včetně zkrácených seancí (24. 12. 2026, 26. 11. 2027) a dnů bez
obchodu K1. Závazné je datum bodu.

| Kontrolní bod | Seancí | Co se vyhodnotí |
|---|---|---|
| 1. 3. 2027 | 60 | jen kolaps |
| 3. 6. 2027 | 126 | jen kolaps |
| **2. 12. 2027** | 252 | **závazný verdikt knihy MES a knihy MNQ** |
| 1. 12. 2028, 4. 12. 2029 | 504, 756 | závazný verdikt knihy, jejíž cíl zůstal po předchozím bodě otevřený |

**Počet hypotéz a oprava kritérií.** V #1909 smějí být nejvýš dvě hypotézy nohy: K1 a nejvýš jedna další,
s vlastním skriptem a předregistrací zapsanou dřív, než se spočítá její první podmíněný výnos. Hlavní testy
jsou proto nejvýš tři (kniha MES, kniha MNQ, kniha MES s druhou hypotézou) a kritéria se počítají jednostranně
na hladině 0,05 / 3, tedy **z = 2,128** místo 1,645, ať druhá hypotéza přijde, nebo ne. Třetí hypotéza
znamená nové zadání a nové rozhodnutí vlastníka. Chyba Sharpe je √((1 + SR²/504) × 252 / n) podle Lo (2002).
Prahy v jednotkách pozorovaného Sharpe:

| Seancí | Chyba při SR 0 | „SR ≥ 2 zamítnuto“ pod | „SR > 0 doloženo“ od | „SR > 2 doloženo“ od | „kolaps“ pod |
|---|---|---|---|---|---|
| 60 (jen pro orientaci) | 2,05 | −2,38 | 4,45 | 6,54 | −4,02 |
| 126 (jen pro orientaci) | 1,41 | −1,02 | 3,04 | 5,09 | −2,77 |
| 252 | 1,00 | −0,14 | 2,14 | 4,16 | −1,96 |
| 504 | 0,71 | 0,49 | 1,51 | 3,52 | −1,39 |
| 756 | 0,58 | 0,77 | 1,23 | 3,24 | −1,13 |

Verdikt knihy v závazném bodě má dvě části, pro knihu MES a knihu MNQ zvlášť:

- **Cíl Sharpe ≥ 2:** zamítnut („SR ≥ 2 zamítnuto“), doložen („SR > 2 doloženo“), jinak otevřený. Po
  zamítnutí i po doložení měření knihy jako kandidáta cíle končí; při otevřeném cíli se měří dál do 504 a 756
  seancí. Zůstane-li cíl otevřený i po 756 seancích, měření končí verdiktem „cíl nedoložen ani nezamítnut“.
- **Kladná hrana:** doložena od prvního závazného bodu, kde vyjde „SR > 0 doloženo“, jinak nedoložena.

Vedle verdiktu se vždy zapíše pozorovaný Sharpe s intervalem. Výsledek kolem 1,9 vlastník bere jako
přijatelný; verdikt se tím nemění a číslo se nepřikrašluje.

Dále platí:

- **Po běhu na historii:** je-li průměr denních čistých USD K1 za 20. 7. – 1. 12. 2026 nulový nebo záporný,
  hypotéza K1 končí a dopředně se neměří; kniha MES je pak 2× `a1_ES` a zůstává hlavním testem. Jinak se K1
  měří dopředně s vahou z téhož běhu, ať vyjde Sharpe jakýkoli: běh na historii nic nedokládá.
- **Kolaps** = t denního průměru pod −1,96 v kterémkoli kontrolním bodě. U knihy končí její měření verdiktem
  „cíl zamítnut, kladná hrana nedoložena“; u nohy a varianty se zapíše, kniha se nemění.
- **Přínos positioningu** (vedlejší): Welchovo t rozdílu průměrných čistých bodů obchodu K1 a varianty (a)
  aspoň 1,645 v závazném bodě = „doložen“. O knihách nerozhoduje; říká, jestli režim přidává něco nad
  nepodmíněnou reverzi.
- Kritéria platí jen v kontrolních bodech a jen v běhu s `--from 2026-12-02 --to <datum bodu>`; hlavička
  výstupu říká, o jaký běh jde. Řádky kritérií v běhu na historii nejsou verdikt.
- Verdikt platí, až má každá položka oddílu „Výhrady k datům“ příčinu zapsanou v #1909.
- Plané výsledky při normálním rozdělení: tři hlavní testy dávají v jednom závazném pohledu dohromady nejvýš
  5 % planých „doloženo“ a stejně tolik planých „zamítnuto“, ve třech pohledech nejvýš 15 %. Kontrola
  kolapsu má 2,5 % planých poplachů na řadu a bod. Nohy, varianty a doplňkové knihy jsou popisné.
- Žádný z verdiktů není svolení obchodovat. To je rozhodnutí vlastníka nad samostatným posouzením rizika.

## Co měření umí a neumí rozhodnout

Pravděpodobnost výsledku v jediném pohledu podle toho, jaký Sharpe kniha doopravdy má (z = 2,128):

| Skutečný Sharpe | 252 seancí: „SR ≥ 2 zamítnuto“ / „SR > 0 doloženo“ / „SR > 2 doloženo“ | 756 seancí |
|---|---|---|
| 0 | 45 % / 2 % / 0 % | 91 % / 2 % / 0 % |
| 1,0 | 13 % / 13 % / 0 % | 34 % / 35 % / 0 % |
| 1,5 | 5 % / 26 % / 0 % | 10 % / 68 % / 0 % |
| 2,0 | 2 % / 45 % / 2 % | 2 % / 91 % / 2 % |
| 2,5 | 0 % / 64 % / 5 % | 0 % / 99 % / 10 % |
| 3,0 | 0 % / 80 % / 12 % | 0 % / 100 % / 34 % |

- Oprava na tři testy stojí sílu: bez ní by kniha se skutečným Sharpe 2,0 doložila kladnou hranu po roce
  v 64 % případů, s ní ve 45 %; po třech letech 96 % proti 91 %.
- Sharpe > 2 doloží dopředná data zřídka: i při skutečném Sharpe 3,0 ve 12 % případů po roce a ve 34 % po
  třech letech. Čekat jde zamítnutí cíle nebo doložení kladné hrany.
- Běh na historii má 95 obchodních dnů a K1 v nich podle auditu kolem 40 obchodů. Chyba ročního Sharpe je na
  takovém vzorku ≈ 1,6; hypotézu umí popsat nebo podle pravidla výše ukončit, doložit ne.

## Postup vyhodnocení

**Jediný běh na historii** (po sloučení této předregistrace, z kořene repa, jen čtení):

```
uv run python scripts/measure_positioning_leg_1909.py --calendar usd_high.csv \
    --from 2026-07-20 --to 2026-12-01 --events
```

Hlavička hlásí „jediný běh na historii“. Z výstupu se sem dalším PR zapíše váha w, řádek „Pravidlo po běhu
na historii“, popis K1 a variant (Sharpe s intervalem, počet obchodů a stopů, korelace s `a1_ES`), Sharpe
knihy MES bez K1 a s K1 a výhrady k datům. Běh se neopakuje s jiným oknem, prahem ani vahou.

**Kontrolní bod** (po skončení seance bodu, 17:00 ET):

```
uv run python scripts/measure_positioning_leg_1909.py --calendar usd_high.csv \
    --from 2026-12-02 --to 2027-12-02 --weight <w> --roll <hranice z #1901> --events
```

Kalendář, deklarace rollů, kontrola nocí FOMC a výhrady k barům se dělají podle oddílu „Postup vyhodnocení“
v `1901-dopredne-mereni-noh.md` (kroky 1, 3, 4, 5); hranice rollů zapsané v #1901 se použijí beze změny.
Hlásí-li hlavička jiný počet dnů než 60 / 126 / 252 / 504 / 756, změnil se kalendář obchodních dnů v enginu:
rozdíl se zapíše do #1909. Celý výstup jde jako komentář `[AI Agent]` do #1909 s verdiktem a s commitem běhu.

## Běh na historii 20. 7. – 1. 12. 2026 (popis, ne důkaz)

Jediný běh proběhl 1. 12. 2026 ve 22:47 UTC nad commitem `b1f81f1` (sloučení předregistrace ve 22:45 UTC),
příkazem z oddílu „Postup vyhodnocení“ a s kalendářem exportovaným ve 22:46 UTC. Hlavička hlásí 95
obchodních dnů a „jediný běh na historii“, oddíl „Výhrady k datům“ je prázdný. Celý výstup je v komentáři
u #1909. Běh se neopakuje.

**Váha w = 7** (σ 2× `a1_ES` 218,2 $/den za 590 dnů, σ K1 33,3 $/den za 95 dnů). Je zmrazená; v příkazu
kontrolního bodu je `--weight 7`.

**Pravidlo po běhu na historii:** průměr denních USD K1 je +0,88 $, tedy nad nulou. **K1 se měří dopředně**
od 2. 12. 2026 a hlavní test pro ES je kniha MES 2 : 7.

### K1 a varianty (1 MES, čisté USD)

| Řada | Obchodů | Na stopu | Σ USD | Ø b na obchod | Kladných | Sharpe (95 %) | maxDD |
|---|---:|---:|---:|---:|---:|---|---:|
| **K1**, kladný režim | 45 | 12 | +84 | +0,37 | 49 % | +0,42 (−2,77 až +3,61) | −168 |
| (a), záporný režim | 43 | 16 | +249 | +1,16 | 51 % | +0,97 (−2,23 až +4,16) | −272 |
| (b), bez podmínky režimu | 94 | 29 | +362 | +0,77 | 51 % | +1,10 (−2,09 až +4,30) | −327 |
| (b) od 29. 7. 2024, 590 dnů | 580 | – | +345 | – | – | +0,17 (−1,11 až +1,45) | −1 203 |

- **Hrana K1 není na historii odlišitelná od nuly** (t +0,26, chyba ročního Sharpe ±1,63). Stop zasáhl
  12 obchodů ze 45.
- **Přínos positioningu doložen není a vyšel s opačným znaménkem:** Ø K1 − Ø (a) = −0,78 b na obchod,
  t −0,32 (práh 1,645). Reverze do závěru dopadla v záporném režimu lépe než v kladném, na který K1 sází.
  Ani tenhle rozdíl nic nedokládá, je hluboko pod chybou odhadu.
- **Proti buňce H2, ze které hypotéza vznikla** (+2,7 b na obchod, 41 obchodů, bez stopu), dává
  předregistrované pravidlo +0,37 b na 45 obchodech. Liší se stopem 10 b, časem rozhodnutí, zdrojem režimu
  a seancemi 30. 11. a 1. 12. 2026 (oba obchody K1 skončily na stopu). Kolik z rozdílu dělá která změna,
  z jednoho běhu poznat nejde a další běh se kvůli tomu nedělá.
- Nepodmíněná reverze (b) má za 590 dnů od 29. 7. 2024 Sharpe +0,17: delší řada hranu neukazuje.

### Nohy a knihy na týchž 95 dnech (čisté USD)

| Řada | Σ USD | Sharpe (95 %) | maxDD | Nejhorší den |
|---|---:|---|---:|---:|
| `a1_ES` po 1 MES (kniha MES bez K1 je dvojnásobek, Sharpe stejný) | +1 258 | +1,49 (−1,71 až +4,69) | −662 | −394 |
| **kniha MES 2 : 7** (hlavní test ES) | +3 102 | +1,34 (−1,86 až +4,54) | −1 545 | −789 |
| kniha MES 2 : 1 (doplňkově, K1 v jednotce ADR-0038) | +2 599 | +1,51 (−1,69 až +4,70) | −1 334 | −789 |
| `fomc_night_NQ` po 1 MNQ (3 noci) | +486 | +2,25 (−0,96 až +5,46) | −12 | −12 |
| `s1_NQ` po 1 MNQ | +3 920 | +2,27 (−0,94 až +5,48) | −975 | −613 |
| **kniha MNQ 5 : 1** (hlavní test NQ) | +6 352 | +3,25 (+0,02 až +6,47) | −716 | −613 |
| `K3v` (doplňkově) | +8 868 | +3,63 (+0,40 až +6,87) | −1 863 | −1 300 |
| `K3v` + 7× K1 (doplňkově) | +9 454 | +3,33 (+0,11 až +6,56) | −1 905 | −1 300 |

- **Kniha MES s K1 vyšla hůř než bez ní:** Sharpe 1,34 proti 1,49. K1 s vahou 7 přidala asi 590 $, denní
  kolísání knihy ale zvedla víc. Rozdíl 0,15 je desetina chyby odhadu a nic nerozhoduje.
- Korelace K1 × `a1_ES` je +0,12; obě nohy byly aktivní zároveň v 9 dnech.
- **K potřebnému Sharpe:** při této korelaci a `a1_ES` na 1,36 by kniha MES se Sharpe 2,0 potřebovala K1
  kolem 1,6 (vzorec z oddílu „Proč tahle hypotéza“). Na historii má K1 0,42 ± 1,63.
- **Kniha MNQ 5 : 1** má na 95 dnech 3,25. Obě její nohy byly vybrané na datech, která okno obsahuje, a za
  celou historii do 25. 11. 2026 má táž kniha 1,98 (0,69 až 3,27). Není to nové zjištění ani doklad cíle.
- Řádky kritérií skript na historii vypisuje jen popisně (u všech řad „SR > 0 nedoloženo“, „SR ≥ 2
  nezamítnuto“, kolaps ne); verdikt z nich není.

### Data běhu

- **Den bez rozhodnutí:** 27. 11. 2026, zkrácená seance (bary končí ve 13:14 ET).
- **Režim** v 94 dnech s rozhodnutím: kladný 45×, záporný 43×, neurčený 6×. Všech šest neurčených dnů nemá
  řádek `levels` se štítkem 15:24 až 15:28 ET: 24. 7. (úrovně 0DTE končí v 15:07 ET), 18. 8. (9:37),
  4. 9. (10:09), 10. 9. (14:21), 17. 9. (partice neexistuje) a 9. 10. 2026 (10:18). Od 12. 10. 2026 takový
  den nebyl (36 seancí).
- **Kalendář:** 1 140 událostí High USD, poslední 4. 12. 2026; stejné řádky jako export z 30. 11. 2026.
- Skript se od sloučení nezměnil (blob `cd332d6b4e53aa9f62c6e42eb16d6a468ea75815`).

### Co z běhu plyne a co ne

- Podle předregistrovaného pravidla K1 pokračuje. Výsledek +0,42 ji nevyřazuje ani nepotvrzuje.
- Do kontrolních bodů se nemění pravidlo, okno, stop ani váha. Varianta (a) ani (b) se hlavním pravidlem
  nestává: vybrat ji teď by byl výběr podle této tabulky.
- Druhá hypotéza nohy, kterou strop #1909 dovoluje, zůstává nevyužitá.
- První kontrolní bod je 1. 3. 2027 (60 seancí, rozhoduje jen kolaps):

  ```
  uv run python scripts/measure_positioning_leg_1909.py --calendar usd_high.csv \
      --from 2026-12-02 --to 2027-03-01 --weight 7 --roll <hranice z #1901> --events
  ```

## Data a jejich stáří

- **Bary:** `data/derived/ES/bars/`, mřížka zmrazeného skriptu (minuta seance od 18:00 ET; chybějící minuta
  je plochý bar na posledním close). Které minuty mají skutečný bar, bere K1 ze surových barů.
- **Úrovně:** `levels` řetězu 0DTE zapisuje engine každou minutu a čas zápisu neukládá. Cyklus minuty M
  začíná mezi M:10 a M+1:10 a řádek zapíše po sweepu; v doloženém nejhorším běžném případě 68 s po štítku,
  přetažená minuta později. Řádek se štítkem 15:28 je tedy běžně na disku do 15:29:08 ET; řádek 15:29
  vzniká nejdřív v 15:29:10 a do 15:30:00 zaručený není, proto ho pravidlo nečte.
- **Open interest** v minutovém GEX je poslední zveřejněná denní hodnota. Pozice otevřené během dne v řetězu
  0DTE v režimu nejsou; režim je model zajištění, ne změřená pozice tvůrců trhu.
- **Úplnost** (20. 7. – 1. 12. 2026): partice 0DTE chybí ve dvou svátečních dnech a 17. 9. 2026; řádek kolem
  15:30 ET je v 87 z 95 všedních dnů do 27. 11. Stáří kotací v 15:29 ET má medián 2 s, gamma ani OI
  v řetězu nechybějí; slabé dny ES jsou 12. 8. a 19. 8. 2026.

## Známé hrany výpočtu

Všechny jsou zmrazené spolu se skriptem.

- **Týden rollu:** od přepnutí front kontraktu (8 dnů před kvartální expirací, ADR-0039, #1189) do expirace
  se úrovně řetězu 0DTE na novém kontraktu nečekají, takže K1 asi šest seancí za čtvrtletí neobchoduje a dny
  se počítají jako nuly. Poprvé 11. – 18. 12. 2026; potvrdí nebo vyvrátí to první běh po tomto týdnu (v září
  2026 pravidlo rollu ještě neplatilo). Varianta (b) v těch dnech obchoduje. Začne-li engine úrovně v týdnu rollu psát, K1 je začne číst: pravidlo čte, co aplikace
  zapsala.
- **Pozdní zápis:** v přetažené minutě mohl řádek se štítkem 15:28 vzniknout až po 15:30:00. Na historii to
  nejde poznat (čas zápisu se neukládá).
- **Den bez řádku levels v okně** má režim neurčený: K1 ani (a) neobchodují, (b) ano. Výstup takové dny
  vypisuje.
- **Zkrácená seance** je bez obchodu; den po ní bere C z 12:59 ET. **P = C** je bez obchodu.
- **Roll:** seance s rollem mezi 9:30 a 16:00 ET je vyřazená a vypsaná mezi výhradami. Po rollu mezi seancemi
  se C převádí o mezeru rollu, která obsahuje i pohyb trhu mezi posledním barem starého a prvním barem
  nového kontraktu; týká se jen varianty (b), K1 v tom týdnu nemá úrovně.
- **Chybějící bary po vstupu:** mřížka je vyplní plochým barem, takže stop v nich nejde poznat. Obchod se
  počítá a při méně než 28 barech z 30 nebo bez baru 16:00 ET je mezi výhradami.
- **Stop** se plní za cenu stopu bez skluzu nad náklad 0,744 b, ztráta obchodu se stopem je tedy 53,72 $,
  a otevře-li bar za stopem, víc. Skutečný stop-market v posledních minutách seance může plnit hůř. Výstup
  za open baru 16:00 ET není settlement.
- Řádek „(b) od 1. seance“ počítá nepodmíněnou reverzi od 29. 7. 2024, kde úrovně 0DTE ještě nejsou; je
  popisný a o ničem nerozhoduje.

## Omezení

- **Post-hoc a malý vzorek.** K1 vznikla z nejlepší buňky tabulky se 41 obchody; první čistý vzorek jsou až
  dopředná data. Na běh na historii se z velké části dívá stejnýma očima: 20. 7. – 25. 11. 2026 se s tabulkou
  H2 překrývá, liší se jen stop, čas rozhodnutí a zdroj režimu.
- **K1 obchoduje jen v kladném režimu.** V období se záporným režimem (listopad 2026: 14 dnů z 18) stojí
  a kniha MES je v tu dobu `a1_ES`.
- **Kniha MES není účet.** `a1_ES` nemá stop a váhy jsou poměr rizika; do rozpočtu ADR-0038 se vejde jen
  K1 po 1 MES. Marže ani limit pozice se nemodelují.
- **Náklady** jsou `cost_points` zmrazeného skriptu; skluz nad ně a výpadek příkazu se nemodelují. Při hraně
  řádu jednotek bodů na obchod je výsledek na náklady citlivý: 0,744 b je čtvrtina efektu z tabulky H2.
- **Statistika** předpokládá nezávislé dny a normální rozdělení (Lo 2002). K1 má ztrátu obchodu useknutou
  stopem a zisk ne, řada tedy nejspíš vyjde pravostranně šikmá; platí výhrady z oddílu „Omezení“ v
  `1901-dopredne-mereni-noh.md`, včetně častějšího planého kolapsu při takové šikmosti.
- **Kontrola před zápisem** byla jedna, ne tři nezávislé: statistiku a sílu testu, look-ahead a stáří dat
  i shodu textu se skriptem a ADR-0038 prošla táž session, která předregistraci psala.

## Reprodukce

Otisky gitu (blob) v den zápisu; `git rev-parse HEAD:<cesta>` je vypíše pro commit vyhodnocení:

```
cd332d6b4e53aa9f62c6e42eb16d6a468ea75815  scripts/measure_positioning_leg_1909.py
3d8cfd1aeb99020a5bc6a49c7d4f0bfec4c8b37b  scripts/measure_portfolio_legs_1901.py
3ca2ea4fd2ab7f5972a48350ff9cc7caf4f108a0  scripts/measure_intraday_candidates_1901.py
a734000e7ed54b2878b77bb3ba3fb045f7f9bbbc  engine/src/gexlens_engine/compute/settle.py
2233175501e52b452f5f1be26b982e114cfbfac7  engine/src/gexlens_engine/compute/expiry_calendar.py
3caa2a995b89b6e78bbb06bdb6667fd53aaf27d5  engine/src/gexlens_engine/compute/setups.py
```

- Otisky všech tří skriptů musí sedět při každém vyhodnocení. Výsledek závisí i na enginu: `compute/settle.py`
  (obchodní dny, zkrácené seance, čas open), `compute/setups.py` (`gex_regime`), `compute/expiry_calendar.py`
  (pojistky rollu) a na tom, jak engine úrovně počítá a zapisuje (model GEX, front kontrakt, řetěz 0DTE).
  Liší-li se otisk modulu enginu nebo se změní výpočet úrovní, projde se diff a zapíše do #1909; režim K1 je
  to, co aplikace v daný den skutečně zapsala.
- Kód ze dne zápisu nad dnešními daty (Git Bash, z kořene repa):

  ```
  git worktree add ../GEX-1909-freeze "$(git log --diff-filter=A --format=%H -- scripts/measure_positioning_leg_1909.py)"
  PYTHONPATH=../GEX-1909-freeze/engine/src uv run python ../GEX-1909-freeze/scripts/measure_positioning_leg_1909.py \
      --calendar usd_high.csv --from 2026-12-02 --to 2027-12-02 --weight <w>
  git worktree remove ../GEX-1909-freeze
  ```

- Skript před sloučením běžel jen nad syntetickými daty: `engine/tests/test_measure_positioning_leg_1909.py`
  (okno levels, stop, výběr dne a směru, roll, zkrácená seance, look-ahead, váha, kritéria, data kontrolních
  bodů a celý běh `main()` nad náhodnou procházkou). Nad produkcí se před zápisem četla jen schémata partic
  levels (sloupce a typ `ts_min`).

## Zdroje

- `docs/research/1901-dopredne-mereni-noh.md` — nohy #1901, kniha `K3v`, postup vyhodnocení, rolly.
- `docs/research/1901-kandidati-mnq-mes.md` — tabulky H1 a H2, zmrazená noha S1.
- `docs/research/1901-portfolio-sharpe2-holdout.md` — jediný běh holdoutu, varianty A/B/C.
- `docs/research/1019-zdi-outright.md` — zdi 0DTE proti náhodné procházce.
- ADR-0038 — risk framework malého účtu; ADR-0039 — roll front kontraktu.
- Baltussen, G., Da, Z., Lammers, S., Martens, M. (2021): Hedging demand and market intraday momentum.
  *Journal of Financial Economics* 142 (1), 377–403. https://doi.org/10.1016/j.jfineco.2021.04.029
- Lo, A. W. (2002): The Statistics of Sharpe Ratios. *Financial Analysts Journal* 58 (4), 36–52.
