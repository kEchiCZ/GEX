# Denní setup „Slabý závěr“ v1: definice nad vlastními bary, metriky a meze verdiktu (#2039)

> Zápis předem (#2045), 18. 12. 2026. Pravidlo se měřilo na denní řadě Yahoo do 25. 11. 2026 (#2029,
> zpráva #2040). Tady je jeho přepis nad minutovými bary aplikace: co přesně engine počítá, čím se měří
> a podle čeho se po čase řekne, jestli pravidlo drží. Kde a jak denní setup v aplikaci žije, říká
> ADR-0064; zápis počítá s jeho doporučenými variantami a slučuje se až po rozhodnutí vlastníka.
> Z dat po 25. 11. 2026 se do sloučení tohoto zápisu nepočítá žádný stav ani výsledek pravidla.
> **Podle tohoto pravidla se neobchoduje:** stop je mimo rozpočet ADR-0038, setup je jen měřený.

## Shrnutí

- **Pravidlo:** po seanci, která zavřela ve spodní pětině svého rozpětí (IBS < 0,2), nákup 1 mikra na
  open další obchodní seance. Výstup na open po seanci s IBS > 0,5, nejpozději po dvou seancích.
  Stop 2,5× denní ATR(20) pod závěrem signální seance.
- **Bar seance** se skládá z minut aplikace: open, maximum a minimum z celé seance Globexu, závěr
  z poslední minuty před settle. Na datech do 25. 11. 2026 dává tato stavba stejný stav IBS < 0,2 jako
  měřená řada v 97,8 % seancí (ES) a 98,8 % (NQ).
- **Měří se** od seance 27. 11. 2026, pro ES (MES) a NQ (MNQ) zvlášť, v USD na 1 mikro po nákladech
  (MES 3,72 $, MNQ 2,22 $ za obchod).
- **Kontrolní body:** 60 a 126 seancí jen na kolaps, verdikt poprvé po 252 seancích (29. 11. 2027).
  Meze jsou spočítané předem z chyby Sharpe.
- **Co rok umí:** při Sharpe 0,92 z měření (MES, 2020–2026) doloží rok kladnou hranu jen ve 23 %
  případů. Dopředný záznam je nová řada, ne pokračování backtestu.

## Označení

- Setup `slaby_zaver`, varianta `v1`, **verze definice 1**. Změna čehokoli v tomto zápisu je nová verze
  definice s vlastní řadou od svého začátku (ADR-0064 bod 7).
- Instrumenty: ES (obchod 1 MES, 5 $ za bod) a NQ (1 MNQ, 2 $ za bod), každý zvlášť.
- Časy jsou v ET. Seance končí v 17:00 ET = 23:00 SEČ, další začíná v 18:00 ET = 0:00 SEČ (v týdnech,
  kdy mají USA letní čas a Evropa ne, o hodinu dřív).

## Data

### Bar seance

Pro obchodní den D (`compute/settle.is_trading_session(D)`) tvoří bar minuty z
`data/derived/{symbol}/bars` s `session_bounds(D)[0] ≤ ts_min < session_bounds(D)[1]`, tedy od 18:00 ET
předchozího dne do 17:00 ET dne D (ve zkrácené seanci do 13:15 ET):

| Pole | Hodnota |
|---|---|
| open `O` | open první uložené minuty seance |
| maximum `H`, minimum `L` | největší high a nejmenší low ze všech minut seance |
| závěr `C` | close poslední minuty s `ts_min < settle_ts(D)` (16:00 ET, zkrácená seance 13:00 ET) |

- Minuta se štítkem `ts_min` pokrývá `[ts_min, ts_min + 1 min)`, takže poslední minuta před settle
  končí přesně v settle.
- Bar se skládá po skončení seance a čte jen minuty seance D. Vstup se plní na minutě s
  `ts_min ≥ session_bounds(D)[1]`, rozhodnutí tedy nikdy nečte bar, na kterém se plní.
- Den mimo `is_trading_session` (víkend, svátek včetně sváteční seance Globexu) bar nemá.
- Seance bez jediné minuty před settle bar nemá a zapíše se jako mezera dat. Seance, které chybí
  první minuta nebo poslední minuta před settle, bar má a nese příznak „neúplný“.

### Ceny přes roll

Bary nenesou kontrakt. Hranice rollu (první minuta nového kontraktu) je deklarovaný vstup; mezera
rollu je open této minuty − close předchozí uložené minuty (ADR-0064 bod 5). Pro každý čas `t`:

```
G(t)  = součet mezer všech hranic s časem ≤ t
P′(t) = P(t) − G(t)          („upravená cena“)
```

Všechno, co srovnává ceny z různých časů (bar seance, ATR, stop, výsledek obchodu), se počítá
v upravených cenách. Bar se skládá z upravených minut. Skutečná cena stopu v běžícím kontraktu je
`stop′ + G(teď)`.

Deklarované hranice k 18. 12. 2026: ES 2026-12-10T21:01 UTC (+63,50 b), NQ 2026-12-10T21:02 UTC
(+276,75 b). Mezi začátkem historie pro ATR (29. 10. 2026) a touto hranicí jiný roll není.

## Pravidlo

Značení: `D` je obchodní seance s barem, `D−1` předchozí taková seance, `D⁺` nejbližší obchodní
seance po D podle kalendáře.

```
IBS(D) = (C′ − L′) / (H′ − L′)
TR(D)  = max(H′(D), C′(D−1)) − min(L′(D), C′(D−1))
ATR(D) = prostý průměr TR posledních 20 seancí včetně D      (potřebuje 21 barů)
```

**Rozhodnutí po skončení seance D**, v tomto pořadí:

1. Seance bez baru nebo s `H′ = L′`: žádné rozhodnutí, ani výstup. Seance s barem se do doby držení
   počítá, seance bez baru ne.
2. **Obchod je otevřený:** je-li `IBS(D) > 0,5`, nebo je-li D aspoň druhá seance s barem od seance
   vstupu včetně, obchod se zavře na open první uložené minuty s `ts_min ≥ session_bounds(D⁺)[0]`. Nový
   signál v tomto kroku nevzniká, ani když se obchod zavírá.
3. **Bez pozice:** je-li `IBS(D) < 0,2`, existuje 21 barů a `ATR(D) > 0`, vzniká signál se stopem
   `stop′ = C′(D) − 2,5 × ATR(D)`. Signál nevznikne, kdyby `C(D) − 2,5 × ATR(D) ≤ 0`.

**Vstup:** open první uložené minuty `m` s `ts_min ≥ session_bounds(D⁺)[0]`. Je-li `open′(m) ≤ stop′`,
obchod nevznikne a signál se zapíše jako neprovedený.

**Stop:** každá uložená minuta od `m` včetně, v pořadí času, dokud je obchod otevřený: je-li
`low′ ≤ stop′`, obchod končí za `min(stop′, open′)` té minuty. Platí pro všechny uložené minuty, tedy
i pro hodinu po settle, první minutu po pauze a po víkendu a pro sváteční seanci Globexu.

**Pořadí na jedné minutě:** výstup pravidlem nebo časem na open → vstup na open → test stopu minimem
minuty. Výstup pravidlem má před stopem na témže open přednost; cena je stejná.

**Roll uvnitř obchodu:** obchod otevřený před hranicí, který končí na minutě hranice nebo později,
platí jeden náklad navíc. Stop se v upravených cenách nemění.

**Výsledek obchodu** (hodnota bodu `b` = 5 $ MES, 2 $ MNQ; náklad `n` =
`setup_summary.round_trip_cost_usd` se skluzem na stranu, dnes 3,72 $ MES a 2,22 $ MNQ; `r` = počet
rollů uvnitř obchodu):

```
USD = (výstup′ − vstup′) × b − n × (1 + r)
R   = USD / ((vstup′ − stop′) × b)
```

Ceny se nezaokrouhlují na tick (stop ani plnění na stopu), stejně jako v měření.

## Co se ukládá a počítá

- **Řádek obchodu:** seance signálu, IBS a ATR signálu, stop, čas a cena vstupu, čas a cena výstupu,
  důvod (stop, pravidlo, čas, neproveden), mezery rollů uvnitř obchodu, náklad, USD a R.
- **Denní řada** hodnoty 1 mikra `x(D)` pro každou obchodní seanci od 27. 11. 2026 podle kalendáře,
  i když v ní není pozice (pak 0 $):

```
V(D) = součet USD obchodů uzavřených do konce seance D
       + u otevřeného obchodu (C′(D) − vstup′) × b − n × (1 + r dosud)
x(D) = V(D) − V(předchozí obchodní seance),   před začátkem V = 0
```

  Náklad se strhává v seanci vstupu. Událost ve sváteční seanci patří nejbližší další obchodní
  seanci. Seance bez baru oceňuje otevřený obchod posledním známým závěrem.
- **Metriky karty** (varianta × instrument): počet obchodů, podíl ziskových (USD > 0), ΣR a průměr R,
  Σ USD, největší propad denní řady (vrchol se počítá od nuly), nejhorší den, Sharpe a jeho chyba, t.

```
Sharpe = průměr(x) / směrodatná odchylka(x, ddof=1) × √252
chyba  = √((1 + Sharpe² / 504) × 252 / n)          (Lo 2002, n = počet seancí řady)
t      = Sharpe × √(n / 252)
```

- **Měřítko držení:** 1 mikro koupené na open první minuty seance 27. 11. 2026 a držené bez nákladů,
  oceněné závěrem každé seance v upravených cenách. Je to popis, ne kritérium.
- Sharpe denního setupu nejde srovnat se Sharpe setupů z ADR-0030 (ten vynechává seance bez
  uzavřeného obchodu).

## Začátek měření a kontrolní body

- První seance s rozhodnutím je **27. 11. 2026** (zkrácená seance po Dni díkůvzdání; 26. 11. obchodní
  seance není). Řada začíná bez pozice. Bary 29. 10. až 25. 11. 2026 slouží jen jako historie ATR.
- První možný vstup je open seance 30. 11. 2026 (neděle 29. 11. v 18:00 ET).
- Počítají se obchodní seance podle `is_trading_session`, tedy z kalendáře: včetně zkrácených seancí
  a seancí, kde by bary chyběly. Závazné je datum bodu.

| Kontrolní bod | Seancí | Co se vyhodnotí |
|---|---|---|
| 24. 2. 2027 | 60 | jen kolaps |
| 28. 5. 2027 | 126 | jen kolaps |
| **29. 11. 2027** | 252 | **verdikt** |
| 28. 11. 2028, 29. 11. 2029 | 504, 756 | verdikt, pokud po předchozím bodě zůstal otevřený |

Stejný začátek a stejná data bodů má dopředné měření #1901.

## Meze verdiktu

Kritéria se počítají z denní řady každé řady zvlášť (v1 × MES, v1 × MNQ), jednostranně na 95 %:

```
kolaps:                      t < −1,96                           (každý kontrolní bod)
kladná hrana doložena:       Sharpe − 1,645 × chyba > 0          (jen 252, 504, 756 seancí)
výkon z měření zamítnut:     Sharpe + 1,645 × chyba < S           (jen 252, 504, 756 seancí)
jinak:                       otevřené
```

`S` je Sharpe 1 mikra ve druhém období měření (2020 až 25. 11. 2026, #2029): **MES 0,92, MNQ 0,82**.
První období (2000–2019) mělo 0,26 a 0,49; „zamítnut“ tedy znamená „horší než roky 2020–2026“, ne
„bez hrany“.

Totéž v jednotkách pozorovaného Sharpe:

| Seancí | Chyba při Sharpe 0 | Kolaps pod | Kladná hrana doložena od | Výkon z měření zamítnut pod (MES / MNQ) |
|---|---|---|---|---|
| 60 | 2,05 | −4,02 | nehodnotí se | nehodnotí se |
| 126 | 1,41 | −2,77 | nehodnotí se | nehodnotí se |
| 252 | 1,00 | −1,96 | 1,65 | −0,73 / −0,83 |
| 504 | 0,71 | −1,39 | 1,16 | −0,24 / −0,34 |
| 756 | 0,58 | −1,13 | 0,95 | −0,03 / −0,13 |

- **Kladná hrana doložena** nebo **výkon z měření zamítnut**: verdikt řady je konečný a ukáže se
  v kartě. **Otevřené:** měří se do dalšího bodu. Po 756 seancích bez verdiktu je výsledek
  „nedoloženo ani nezamítnuto“ a pokračování je nové rozhodnutí vlastníka.
- **Kolaps** v kterémkoli bodě je konečný verdikt řady.
- Záznam obchodů běží po verdiktu dál, dokud vlastník nerozhodne jinak. Data se nemažou.
- Kritéria platí jen v kontrolních bodech. Čísla mezi nimi jsou popis.
- Verdikt platí, až má každá výhrada k datům zapsanou příčinu (oddíl Výhrady k datům).
- Žádný verdikt není svolení obchodovat. To je rozhodnutí vlastníka nad samostatným posouzením rizika.

Zvažované podoby verdiktu:

| Varianta | + | − |
|---|---|---|
| **A tři stavy: doloženo, zamítnuto proti měření, otevřené (zapsáno výše)** | pravidlo bez hrany jde zamítnout (po roce ve 23 % případů, po třech letech ve 48 %) | „zamítnuto“ stojí na jednom čísle z měření (Sharpe let 2020–2026) |
| B jen kolaps a „kladná hrana doložena“ jako v #1901 | jednodušší; stejné jako u nohou | pravidlo bez hrany se prakticky nezamítne (kolaps v 2,5 % případů) a zůstane „otevřené“ |
| C kritérium na průměru R obchodu | čte se přímo z knihovny obchodů | asi 37 obchodů ročně, síla stejná; druhá řada vedle denní |

### Co rok umí a neumí rozhodnout

Pravděpodobnost výsledku jednoho pohledu podle toho, jaký Sharpe má pravidlo doopravdy (řada MES,
`S` = 0,92):

| Skutečný Sharpe | 252 seancí: zamítnuto / doloženo | 756 seancí: zamítnuto / doloženo |
|---|---|---|
| 0 | 23 % / 5 % | 48 % / 5 % |
| 0,5 | 11 % / 13 % | 18 % / 22 % |
| 0,92 | 5 % / 23 % | 5 % / 48 % |
| 1,5 | 1 % / 44 % | 0 % / 83 % |
| 2,0 | 0 % / 64 % | 0 % / 96 % |

- Chyba ročního Sharpe je asi 1 / √roky a počet obchodů ji nezmenší. Při Sharpe 0,92 by rozhodnutí
  s jistotou 95 % na obě strany trvalo asi 13 let, při 0,82 asi 16 let.
- Po roce zůstane verdikt nejspíš otevřený. Rok spolehlivě ukáže jen kolaps nebo velký rozdíl proti
  měření.
- Řady jsou dvě a silně spolu souvisí (ES a NQ dávají signál často ve stejný den). Každý závazný
  pohled má 5 % planých „doloženo“ při skutečném Sharpe 0 a 5 % planých „zamítnuto“ při skutečném
  Sharpe `S`; tři pohledy dávají na řadu nejvýš 15 %.
- Varianta v2 dostane vlastní zápis před svým prvním výpočtem (fáze 4b v #2039). Rozdíl v2 proti v1
  se za rok průkazně neukáže a bude jen popisný.

## Čím se v1 liší od měření

| Věc | Měření #2029 | v1 v aplikaci | Proč |
|---|---|---|---|
| Bar | denní řada Yahoo (seance Globexu, závěr = vypořádací cena) | minuty aplikace: maximum a minimum z celé seance, závěr před settle | jiný zdroj; shoda stavu IBS < 0,2 je 97,8 % (ES) a 98,8 % (NQ), IBS > 0,5 98,6 % |
| Stop | proti rozpětí denního baru | proti každé minutě | přesnější čas; mezera mezi minutami se plní na open minuty |
| Sváteční seance Globexu | v řadě není, stop se v ní netestuje | bar nemá, stop se testuje | skutečný stop by platil (ADR-0064 bod 4) |
| Mezera rollu | odhad z báze proti indexu | open první minuty nového kontraktu − close předchozí minuty | aplikace index nemá; obojí je odhad |
| Vstup na open pod stopem | u příkazu se zastropovanou velikostí obchod vznikl a hned skončil (výsledek = −náklad) | obchod nevznikne | jedno chování pro všechny signály; rozdíl je nejvýš náklad jednoho obchodu |
| Velikost | účet soutěže a pohled 1 mikro | jen 1 mikro | účet soutěže je mimo ADR-0038 |

Dopředný záznam je proto nová řada. S měřením ho spojuje pravidlo, ne data.

## Test shody se zmrazeným skriptem

Čisté funkce v1 (fáze 2) musí na stejných denních barech dát stejné obchody jako třída `Gemini`
a simulátor ve zmrazeném `scripts/measure_ai_contest_2029.py` (blob `8fabd77c`) s pevnou velikostí
1 jednotky. Test:

- vstupem je jedna řada denních barů se sloupcem součtu mezer rollů; funkce v1 dostanou tutéž řadu
  a jako cestu ceny uvnitř seance jeden bar seance (open, maximum, minimum, závěr);
- řada je syntetická s pevným semenem, aspoň 2 000 barů, a obsahuje: roll s mezerou uvnitř obchodu,
  open pod stopem během obchodu, open pod stopem na vstupu, bar bez rozpětí, výstup pravidlem
  i časem, signál hned po stopu;
- porovnává se u každého obchodu bar a cena vstupu, stop, bar a cena výstupu, důvod, počet rollů
  a náklad, a k tomu denní řada hodnoty; shoda na 1e-9;
- jediný povolený rozdíl je řádek „Vstup na open pod stopem“ z tabulky výše: obchody zmrazeného
  skriptu se vstupem na stopu nebo pod ním a výstupem na témže baru se z porovnání vyjmou a jejich
  počet test ověří zvlášť.

Druhý test staví bar seance z minut (ADR-0064 bod 3) a ověřuje bod v minulosti: rozhodnutí o seanci
D se nezmění, když se přidají minuty po `session_bounds(D)[1]`.

## Výhrady k datům

- **Podmínka prvního výpočtu:** partice `2026-11-29` (ES i NQ) nesou v první hodině seance 30. 11.
  2026 bary březnového kontraktu (#1997). Je to minuta prvního možného vstupu. Před prvním výpočtem
  se partice opraví (`scripts/backfill_bars.py`, zápis do dat produkce, jen se svolením vlastníka).
- Před každým kontrolním bodem se nad obdobím pustí `scripts/scan_bar_jumps.py`. Nález třídy „špatný
  kontrakt“ nebo „díra v datech“, neúplný bar a rozdíl mezi uloženým denním barem a barem složeným
  z dnešních minut jsou výhrady; každá dostane v #2039 příčinu.
- Roll se deklaruje do týdne po přepnutí (log „Front future“ a skok v barech, postup #1901). Do
  deklarace se seance od dne rollu nevyhodnocují a blok to ukazuje.

## Co se nesmí

- Počítat stav nebo výsledek pravidla z dat po 25. 11. 2026 dřív, než je tento zápis v `main`.
- Měnit pravidlo podle dopředných výsledků. Úprava je nová verze definice s vlastní řadou.
- Počítat výnos podmíněný rysem positioningu dřív, než je zvolené pravidlo v2 zapsané v `main`.
- Měnit zmrazený skript `scripts/measure_ai_contest_2029.py`.

## Reprodukce

Audit stavby baru (jen čte, seance 29. 7. 2024 až 25. 11. 2026; `<ext>` = složka `dl_ext/` z archivu
laboratoře #1901, mimo repo):

```
uv run python scripts/audit_session_bar_2045.py --daily-dir <ext>
```

Stavba `hybrid` ve výstupu je bar z oddílu Data. Meze verdiktu jsou řešení nerovností z oddílu Meze
verdiktu s touto chybou:

```python
import math


def sharpe_error(sharpe: float, sessions: int) -> float:
    """Směrodatná chyba ročního Sharpe z denní řady (Lo 2002)."""
    return math.sqrt((1 + sharpe * sharpe / 504) * 252 / sessions)
```

## Zdroje

- Pravidlo: veřejný repozitář https://github.com/Revelio-Trading/ai-trading-contest (strategie
  „Gemini“), převod na futures a měření `docs/research/2029-soutez-ai-strategie-futures.md`, zpráva
  `docs/research/2040-nakup-slabeho-zaveru-zprava.md`.
- Chyba Sharpe: A. W. Lo, The Statistics of Sharpe Ratios, Financial Analysts Journal 58 (4), 2002.
- Kontrolní body a postup rollu: `docs/research/1901-dopredne-mereni-noh.md`.
