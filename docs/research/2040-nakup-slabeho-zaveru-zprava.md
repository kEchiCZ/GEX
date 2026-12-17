# Nákup slabého závěru na ES a NQ — zisk v čase, náklady a riziko (#2040)

> Podklad pro zadání #2039 (dva nové setupy). Navazuje na měření #2029
> (`docs/research/2029-soutez-ai-strategie-futures.md`): pravidla, převod na futures, kontroly a limity
> dat jsou tam. Tady se nic nového neměří. Skript `scripts/report_ibs_2040.py` volá zmrazený
> `scripts/measure_ai_contest_2029.py` (blob `8fabd77c`) se stejnými daty a obdobími a nad jeho obchody
> sčítá a kreslí. Součty souhlasí s výstupem #2029 na dolar. Stav 17. 12. 2026.

## Shrnutí

- **Která strategie.** „Gemini“ ze soutěže AI modelů: nákup po seanci, která zavřela ve spodní pětině
  svého rozpětí. Kladné v obou obdobích na ES i NQ byly dvě strategie, tato a Grok (tři klouzavé
  průměry). Tato má vyšší t denní řady 1 mikra ve třech ze čtyř buněk a jako jediná ve druhém období porazila
  držení futures výnosem i Calmarem.
- **Po nákladech je zisková v obou obdobích na obou kontraktech.** 1 MES vydělal +3 349 $ (2000–2019)
  a +14 262 $ (2020–2026), 1 MNQ +7 241 $ a +25 316 $. Náklady jsou poplatky 1,22 $ a skluz 1 tick na
  stranu za každý obchod.
- **Náklady ubraly málo ve druhém období a hodně v prvním.** Z hrubého zisku vzaly 6 % (MES) a 2 %
  (MNQ) ve druhém období, 44 % a 18 % v prvním. Tehdy byl ES asi 3× a NQ asi 6× níž, takže stejný náklad
  v bodech vážil víc. Na MES byl navíc hrubý zisk obchodu v procentech ceny méně než poloviční (0,13 %
  proti 0,33 %).
- **Zisk nerostl rovnoměrně.** V dolarech na 1 mikro byl součet prvních deset let pod nulou nebo
  u nuly (oba kontrakty do srpna 2011). Rok 2020 dal 42 % zisku MES ve druhém období, rok 2026 dal 42 %
  zisku MNQ.
- **Riziko je mimo účet 5 000 $.** Největší propad 1 MES byl −4 095 $ a 1 MNQ −7 731 $ (oba 2021–2022),
  nejhorší obchod −1 484 $ a −3 122 $. Stop je pojistka pro mimořádný den (zasáhl ve 2–3 % obchodů),
  ne řízení rizika v rozpočtu ADR-0038 (50 $ na obchod).
- **Důkaz to není.** Práh zapsaný v #2029 předem (t ≥ 2,5 na denní řadě 1 mikra ve druhém období)
  strategie nesplnila: MES 2,41, MNQ 2,16. Platí „naznačeno, nedoloženo“.

## Pravidlo

- Denní bar = seance Globexu; závěr je vypořádací cena (v letech 2024–2025 kolem 16:00 ET, starší roky
  ověřit nešlo).
- IBS = (závěr − minimum) / (maximum − minimum). Bez pozice a IBS < 0,2 → nákup na open další seance.
- Výstup na open po seanci s IBS > 0,5, nejpozději po dvou seancích.
- Stop 2,5× ATR(20) pod závěrem signální seance. Otevře-li trh pod stopem, plní se na open; otevře-li
  pod ním už seance vstupu, obchod nevznikne.
- Velikost v této zprávě: stále 1 mikro kontrakt (MES 5 $ za bod, MNQ 2 $ za bod).
- Období 1 je 18. 9. 2000 – 31. 12. 2019, období 2 je 2. 1. 2020 – 25. 11. 2026. Druhé běželo jednou,
  zmrazeným skriptem.

## Jak se zvedal zisk

![Součet zisku 1 mikro kontraktu po nákladech v USD](../img/2040-ibs-zisk-usd.svg)

| Kontrakt · období | Let | Obchodů | Ziskových | Součet | Na obchod | t | V trhu |
|---|---|---|---|---|---|---|---|
| MES · období 1 | 19,3 | 685 + 1 otevřený | 60 % | +3 349 $ | +5 $ | +1,20 | 20 % |
| MNQ · období 1 | 19,3 | 699 + 1 otevřený | 62 % | +7 241 $ | +10 $ | +2,40 | 21 % |
| MES · období 2 | 6,9 | 255 | 67 % | +14 262 $ | +56 $ | +2,59 | 20 % |
| MNQ · období 2 | 6,9 | 265 | 61 % | +25 316 $ | +96 $ | +2,31 | 21 % |

- t je z čistých výsledků obchodů. „V trhu“ je podíl seancí, které pozice přečkala.
- Práh z #2029 se měří na denní řadě 1 mikra, ne na obchodech: MES 1,13 a 2,41, MNQ 2,15 a 2,16.
- Na konci období 1 zůstal jeden obchod otevřený; v součtu je oceněný závěrem 31. 12. 2019.
- Za obě období dohromady: 1 MES +17 611 $, 1 MNQ +32 557 $.
- Dolary rostou s cenou kontraktu. NQ stál v letech 2002–2003 kolem 1 200 bodů a v roce 2026 kolem 28 000,
  takže stejný pohyb v procentech dává dnes mnohem víc dolarů. Proto je první období v grafu ploché.

Druhý graf ten vliv odstraňuje. Každý den se počítá v procentech hodnoty kontraktu a procenta se
sčítají. Šedá čára je držení futures bez pravidla a bez nákladů.

![Součet výnosů v procentech hodnoty kontraktu proti držení futures](../img/2040-ibs-zisk-procenta.svg)

- Pravidlo bylo v trhu pětinu času a nasbíralo +134 % (MES) a +187 % (MNQ) hodnoty kontraktu. Držení
  nasbíralo +194 % a +240 %.
- Na MES pravidlo v letech 2000–2005 ztrácelo (pět ztrátových let ze šesti). MNQ po propadu z let
  2000–2002 kolísal kolem nuly do roku 2008. Souvislý růst začíná rokem 2006 (MES) a 2007 (MNQ).
- Propad držení z roku 2008 pravidlo minulo na obou kontraktech (MES +6 % proti −41 %, MNQ +9 % proti
  −46 %). Propad z let 2000–2002 minulo z větší části jen na MNQ (−37 % proti −114 %); na MES z něj vzalo
  dvě třetiny (−34 % proti −51 %). Ztrátu roku 2022 minulo na MES (−0,3 % proti −19 %), na MNQ ne (−21 %
  proti −36 %).

## Je zisková i po odečtení poplatků?

Ano, v obou obdobích na obou kontraktech. Co se odečítá:

| Kontrakt | Poplatky za round-trip | Skluz (1 tick na stranu) | Náklad obchodu |
|---|---|---|---|
| MES | 1,22 $ = 2 × (komise 0,25 + CME 0,35 + NFA 0,01) | 2 × 1,25 $ | 3,72 $ (0,744 b) |
| MNQ | 1,22 $ | 2 × 0,50 $ | 2,22 $ (1,11 b) |

Je to stejný model, jakým engine počítá čisté R setupů (`compute/setup_summary.py`, #1402; ceník IBKR
do 1 000 kontraktů měsíčně). Obchod nesený přes roll platí náklad dvakrát.

| Kontrakt · období | Hrubý zisk | Poplatky | Skluz | Čistý zisk | Náklady z hrubého | Bod zvratu |
|---|---|---|---|---|---|---|
| MES · období 1 | +5 949 $ | −853 $ | −1 748 $ | +3 349 $ | 44 % | 2,3× |
| MNQ · období 1 | +8 831 $ | −874 $ | −716 $ | +7 241 $ | 18 % | 5,6× |
| MES · období 2 | +15 240 $ | −321 $ | −658 $ | +14 262 $ | 6 % | 15,6× |
| MNQ · období 2 | +25 924 $ | −334 $ | −274 $ | +25 316 $ | 2 % | 42,6× |

- „Bod zvratu“ říká, kolikrát by náklady musely vzrůst, aby zisk zmizel.
- Řádky jsou zaokrouhlené na dolary, součet se proto může lišit o 1 $.
- Průměrný obchod vydělal hrubě ve druhém období 60 $ (MES) a 98 $ (MNQ) proti nákladu 3,72 $ a 2,22 $.
  V prvním období to bylo 9 $ a 13 $ proti stejnému nákladu.

| Kontrakt · období | náklady 1× | náklady 2× | náklady 3× | náklady 5× |
|---|---|---|---|---|
| MES · období 1 | +3 349 $ | +749 $ | −1 852 $ | −7 052 $ |
| MNQ · období 1 | +7 241 $ | +5 652 $ | +4 062 $ | +883 $ |
| MES · období 2 | +14 262 $ | +13 283 $ | +12 305 $ | +10 348 $ |
| MNQ · období 2 | +25 316 $ | +24 708 $ | +24 100 $ | +22 883 $ |

- Velikost je pevná a pravidla náklad nečtou, takže násobek nákladů jen odečte víc z každého obchodu.
- Skutečný skluz může být větší než 1 tick: vstup i výstup jsou na otevření Globexu v 18:00 ET, kdy
  bývá rozpětí širší, hlavně u MNQ. Trojnásobné náklady unese MNQ v obou obdobích a MES ve druhém.
  MES v prvním období ne.
- Co model nemá: noční marži brokera, poplatky za data a horší plnění stopu v rychlém trhu. Financování
  se neplatí zvlášť, je v ceně futures a měření ho odečítá přes mezery rollů.

## Riziko na 1 mikro

| Kontrakt · období | Největší propad | Od – do | Nejdéle bez nového maxima | Nejhorší den | Nejhorší obchod | Na stopu | Vzdálenost stopu: medián / nejvíc |
|---|---|---|---|---|---|---|---|
| MES · období 1 | −2 077 $ | 17. 10. 2000 – 8. 10. 2002 | 9,9 roku (od 17. 10. 2000) | −379 $ | −555 $ | 15 z 685 | 249 $ / 1 005 $ |
| MNQ · období 1 | −2 467 $ | 27. 11. 2000 – 21. 9. 2001 | 11,1 roku (od 27. 11. 2000) | −452 $ | −620 $ | 14 z 699 | 220 $ / 1 142 $ |
| MES · období 2 | −4 095 $ | 17. 9. 2021 – 14. 7. 2022 | 1,6 roku (od 17. 9. 2021) | −1 484 $ | −1 484 $ | 8 z 255 | 861 $ / 2 810 $ |
| MNQ · období 2 | −7 731 $ | 16. 12. 2021 – 4. 11. 2022 | 2,1 roku (od 16. 12. 2021) | −2 949 $ | −3 122 $ | 6 z 265 | 1 536 $ / 4 562 $ |

- Propad je z denních hodnot součtu zisku. Vrchol se počítá od nuly a je to poslední den na něm.
- Účet 5 000 $ by propad 1 MES z let 2021–2022 (−4 095 $) téměř vymazal a propad 1 MNQ (−7 731 $) by
  ho přesáhl. S jedním mikrem na takovém účtu se pravidlo obchodovat nedá.
- Stop zasáhl 8 z 255 obchodů (MES) a 6 z 265 (MNQ) ve druhém období; skončily s mediánem −821 $
  a −1 423 $. Vzdálenost stopu při vstupu má u všech obchodů medián 861 $ a 1 536 $, ADR-0038 dovoluje
  50 $ na obchod. Těsnější stop je jiná strategie a měřený není.
- Soutěžní účet (riziko 8 % účtu na obchod) měl ve druhém období propad 32 % na ES a 31 % na NQ.

## Po letech

![Výsledek po letech v procentech hodnoty kontraktu](../img/2040-ibs-po-letech.svg)

| Rok | MES | MES v % kontraktu | MNQ | MNQ v % kontraktu |
|---|---|---|---|---|
| 2000 | −592 $ | −8,6 % | −644 $ | −11,8 % |
| 2001 | −669 $ | −10,3 % | −950 $ | −20,7 % |
| 2002 | −690 $ | −15,0 % | −40 $ | −4,2 % |
| 2003 | +596 $ | +13,2 % | +802 $ | +34,5 % |
| 2004 | −109 $ | −2,0 % | +184 $ | +5,9 % |
| 2005 | −157 $ | −2,3 % | −368 $ | −11,7 % |
| 2006 | +133 $ | +2,2 % | −239 $ | −6,8 % |
| 2007 | +909 $ | +12,7 % | +294 $ | +8,7 % |
| 2008 | +16 $ | +6,1 % | +255 $ | +9,3 % |
| 2009 | +155 $ | +4,9 % | +166 $ | +8,1 % |
| 2010 | +504 $ | +10,0 % | +467 $ | +13,0 % |
| 2011 | +476 $ | +9,0 % | +658 $ | +16,2 % |
| 2012 | +467 $ | +6,9 % | +299 $ | +6,4 % |
| 2013 | +677 $ | +9,1 % | +376 $ | +7,0 % |
| 2014 | +604 $ | +6,5 % | +342 $ | +4,2 % |
| 2015 | −211 $ | −1,5 % | −49 $ | +0,5 % |
| 2016 | +868 $ | +8,7 % | +989 $ | +11,4 % |
| 2017 | +451 $ | +3,7 % | +1 276 $ | +11,1 % |
| 2018 | −859 $ | −5,9 % | +740 $ | +5,7 % |
| 2019 | +779 $ | +6,1 % | +2 685 $ | +18,7 % |
| 2020 | +6 031 $ | +46,5 % | +5 369 $ | +34,0 % |
| 2021 | +888 $ | +4,2 % | +1 736 $ | +6,4 % |
| 2022 | −555 $ | −0,3 % | −5 953 $ | −20,7 % |
| 2023 | +1 846 $ | +9,1 % | +6 375 $ | +23,9 % |
| 2024 | +3 608 $ | +13,3 % | +2 035 $ | +5,3 % |
| 2025 | +1 425 $ | +4,5 % | +5 068 $ | +12,3 % |
| 2026 | +1 019 $ | +2,9 % | +10 685 $ | +20,1 % |

- Procenta váží každý den hodnotou kontraktu toho dne. Poměr dolarů a procent se proto mezi roky liší
  a znaménko se může i otočit (MNQ 2015: −49 $, ale +0,5 %).
- Ztrátové roky v dolarech: MES 8 z 27 (pět z nich do roku 2005), MNQ 7 z 27.

## Jak tomu věřit

- Nový skript nepřepisuje pravidla ani simulátor. Jeho součty a počty obchodů souhlasí s výstupem #2029:
  MES +3 349 $ a +14 262 $, MNQ +7 241 $ a +25 316 $; 685, 699, 255 a 265 obchodů.
- Platí všechny limity z #2029: denní řady Yahoo (`ES=F`, `NQ=F`), mezery rollů jsou odhad s chybou
  kolem 0,1 % ceny, plnění je na open denního baru.
- Výsledek stojí na dvou obdobích jednoho pravidla, bez ladění. Druhé období je ale jen jedno a jeden
  rok v něm váží hodně: bez roku 2020 je součet 1 MES +8 231 $, bez roku 2026 je 1 MNQ +14 631 $. Bez
  obou let vychází MES +7 213 $ a MNQ +9 262 $.
- Po 25. 11. 2026 se pravidlo nikde neměří (další řádná seance je 27. 11.). Noha `a1_ES` v #1901 je jiné pravidlo: hlasování dvou ze
  čtyř stavů na svíčce RTH, bez stopu, stav IBS se vypíná až při IBS > 0,8.

## Reprodukce

```bash
uv run python scripts/report_ibs_2040.py --daily-dir <dl_ext> --out docs/img
```

`<dl_ext>` je složka denních řad Yahoo z archivu laboratoře #1901 (`ESF.csv`, `NQF.csv`, `GSPC.csv`,
`NDX.csv`). Skript vypíše tabulky této zprávy a zapíše tři grafy SVG.
