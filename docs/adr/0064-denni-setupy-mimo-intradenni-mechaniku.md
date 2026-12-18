# ADR-0064: Denní setupy mimo intradenní mechaniku — vlastní záznam, bar seance, roll a zpětný dopočet

- **Stav:** navrženo 18. 12. 2026, čeká na rozhodnutí vlastníka (PR k #2045 s `needs-decision`).
  Bod 1 zapisuje rozhodnutí vlastníka ze 17. 12. 2026 (#2039, volba 1A). Body 2–9 jsou návrh:
  u každého jsou zvažované varianty a doporučení.
- **Datum:** 2026-12-18
- **Souvisí:** #2039 (zadání), #2045, #2046, #2029 a #2040 (měření pravidla), #1901 a #1913
  (deklarovaný roll), #1997 a #1349 (kontrakt v barech), ADR-0004, ADR-0023, ADR-0030, ADR-0038,
  ADR-0040, ADR-0046, ADR-0063
- **Definice pravidla v1:** `docs/research/2039-denni-setup-slaby-zaver.md` (tento dokument říká,
  kde a jak denní setup v aplikaci žije; pravidlo, metriky a meze verdiktu jsou tam)

## Kontext

Vlastník chce v aplikaci dva setupy „Slabý závěr“ (#2039): v1 přesně podle měření #2029 a v2
navíc s daty positioningu. Pravidlo rozhoduje jednou za seanci z denního baru, drží pozici jednu
až dvě seance, nemá cíl a stop má 2,5× denní ATR(20).

Do stávajících setupů se nevejde:

| Vlastnost | Intradenní setup (ADR-0004) | Denní setup |
|---|---|---|
| Cíl | povinný (`storage/setups_store.py:133`, `target NOT NULL`) | žádný; výstup podle dalšího baru nebo času |
| Konec života | settle vlastní expirace (`setups_store.py:184-186`) | po jedné až dvou seancích, přes pauzu i víkend |
| Výsledek | cíl, stop nebo timeout | stop, výstup pravidlem, výstup časem |
| Plnění stopu | přesně na stopu (`compute/setups.py:1479`, `evaluate_bar`) | na open, když trh otevře pod stopem |
| Detekce | každou minutu nad 1min ATR | jednou po skončení seance nad denním barem |
| Stop | v rozpočtu do 10 b ES a 25 b NQ (ADR-0038) | medián 172 b ES a 768 b NQ (#2029, 2020–2026) |

Vstupy, stav a výstupy denního setupu bez ohledu na stávající kód:

- **Vstupy:** minutové bary podkladu (`data/derived/{symbol}/bars`), kalendář seancí
  (`compute/settle.py`), hranice rollů kontraktu, náklad mikra (`setup_summary.round_trip_cost_usd`).
- **Stav** jedné varianty na jednom instrumentu: bez pozice → čeká na vstup → v pozici → bez pozice.
- **Přechody:** po skončení každé obchodní seance (rozhodnutí) a na každé minutě, dokud je pozice
  otevřená (stop).
- **Výstupy:** denní bar seance, řádek obchodu a denní řada hodnoty 1 mikra.

Tvrdá data k bodům 3, 4 a 5 dává `scripts/audit_session_bar_2045.py` (jen čte, seance 29. 7. 2024 až
25. 11. 2026, žádný obchod ani výnos). Z dat po 25. 11. 2026 se pro tento dokument nic nepočítalo.

## Rozhodnutí

### 1. Kde denní setup žije (rozhodnuto 17. 12. 2026)

Vlastní tabulky v PG a vlastní blok „Denní setupy“ na stránce Setupy s vlastní knihovnou.

| Varianta | + | − |
|---|---|---|
| **A vlastní tabulky a blok (zvoleno)** | intradenní mechanika (povinný cíl, konec v settle, brzdy, brána, replay) zůstane beze změny; dolarové součty se nemíchají | druhý druh setupu vedle šablon; Knihovna šablon, kouč a deník ho nepokryjí |
| B šablony T10 a T11 ve stávajících setupech | jeden seznam | zásah do jádra (cíl volitelný = migrace tabulky `setups`, nový druh výstupu, život přes seance, vazba na brzdy); riziko pro setupy, které běží dnes |
| C jen měřicí skript | bez změny produkce | v aplikaci není nic vidět |

Co z toho plyne:

- **Engine:** čisté funkce v `compute/` (bar seance, IBS, denní ATR, rozhodnutí, plnění, denní řada)
  a úloha na pozadí (bod 9). Šablona to není: žádný záznam v `TEMPLATE_REGISTRY`, žádná confidence,
  žádné stádium Auto / Stín / Zkouška.
- **Úložiště:** tři tabulky bez delete API (bod 7).
- **API:** čtecí endpoint bloku a zápis deklarace rollu (bod 5). Součty výkonové karty počítá při
  čtení táž čistá funkce jako engine, stejně jako `GET /setups/summary` (ADR-0030, dodatek
  2026-09-28). Endpointy `/setups*` se nemění.
- **Stránka Setupy:** třetí záložka „Denní setupy“ vedle Přehledu a Knihovny
  (`frontend/src/components/SetupsView.tsx:187-211`). Obsah: seznam všech obchodů v1 i v2 pro ES
  a NQ (signál, vstup, stop, výstup, důvod, R, USD na 1 mikro, stav positioningu u v2) a výkonová
  karta každé varianty × instrument (počet, úspěšnost, ΣR, USD, největší propad, měřítko držení
  1 mikra za stejné období, čas poslední vyhodnocené minuty).

### 2. Životní cyklus

```
bez pozice ──(seance skončila, IBS < 0,2)──► čeká na vstup
čeká na vstup ──(open první minuty další obchodní seance > stop)──► v pozici
čeká na vstup ──(open ≤ stop)──► neproveden (zapsaný s důvodem)
v pozici ──(minuta s minimem ≤ stop)──► uzavřen: stop
v pozici ──(seance skončila s IBS > 0,5)──► uzavřen na open další obchodní seance: pravidlo
v pozici ──(skončila druhá seance v pozici)──► uzavřen na open další obchodní seance: čas
```

- Na variantu × instrument je nejvýš jeden obchod. Dokud obchod čeká nebo běží, nový signál
  nevznikne (stejně jako v měření).
- Varianty jsou nezávislé stavové automaty nad stejnými denními bary. Když v2 signál vynechá, je
  bez pozice a může koupit den, kdy v1 ještě drží. Obchody v2 proto nejsou podmnožina obchodů v1
  a v2 potřebuje snímek positioningu u každé seance, ne jen u signálů v1 (#2046, fáze 4b).
- Konstanty pravidla (0,2; 0,5; 20; 2,5; 2 seance) jsou konstanty kódu. Do `setup_params`
  (ADR-0033) nepatří: jejich změna je jiné pravidlo, tedy nová verze definice (bod 7).

### 3. Bar seance z minutových barů

Pravidlo se měřilo na denní řadě Yahoo: maximum a minimum z celé seance Globexu (18:00 → 17:00 ET),
závěr je vypořádací cena kolem 16:00 ET. Aplikace má minutové bary, takže stavbu baru je potřeba
zvolit. Audit na 581 (ES) a 580 (NQ) úplných seancích společných s měřenou řadou:

| Stavba | Maximum a minimum na tick (ES) | Seancí s \|rozdílem IBS\| > 0,1 (ES / NQ) | Shoda stavu IBS < 0,2 (ES / NQ) | Signálů: měřená řada / stavba / společných (ES · NQ) |
|---|---|---|---|---|
| A vše do settle (16:00 ET) | 89 % | 5,3 % / 6,2 % | 96,2 % / 98,1 % | 83 / 87 / 74 · 89 / 90 / 84 |
| **B maximum a minimum z celé seance, závěr před settle (doporučeno)** | 97 % | 0,7 % / 0,3 % | 97,8 % / 98,8 % | 83 / 78 / 74 · 89 / 84 / 83 |
| C vše z celé seance, závěr v 17:00 ET | 97 % | 23,2 % / 24,5 % | 90,7 % / 94,0 % | 83 / 93 / 61 · 89 / 96 / 75 |

| Varianta | + | − |
|---|---|---|
| A vše do settle | rozhodnutí už v 16:00 ET; stejná hranice jako `session_ohlc`, T6 a gamma útes | v 16 % (ES) a 18 % (NQ) seancí padne maximum nebo minimum až po settle; 13 z 87 signálů ES (15 %) a 6 z 90 NQ (7 %) by měřené pravidlo nevzalo |
| **B maximum a minimum z celé seance, závěr před settle** | nejblíž měřené řadě; navíc proti ní jen 4 ze 78 signálů ES (5 %) a 1 z 84 NQ (1 %) | rozhodnutí až po skončení seance v 17:00 ET; čte i hodinu po settle |
| C závěr v 17:00 ET | bar je prostá seance | závěr není vypořádací cena; čtvrtina seancí má IBS jinde než měřená řada |

Doporučení B, přesně:

- Seance obchodního dne D (`is_trading_session(D)`) jsou minuty s
  `session_bounds(D)[0] ≤ ts_min < session_bounds(D)[1]` (ADR-0023 bod 3).
- **open** = open první uložené minuty seance; **maximum** a **minimum** ze všech minut seance;
  **závěr** = close poslední minuty s `ts_min < settle_ts(D)` (16:00 ET, zkrácená seance 13:00 ET).
- Rozhodnutí o seanci D se dělá po jejím konci na Globexu (17:00 ET, zkrácená seance 13:15 ET)
  a čte jen minuty seance D. Vstup se plní na první minutě další obchodní seance, která začíná
  nejdřív v `session_bounds(D)[1]`. Rozhodnutí tak nikdy nečte bar, na kterém se plní.
- Odchylka od textu #2039 a #2045 („rozhodnutí v settle“, „čte jen bary před settle“): po volbě
  B platí „čte jen bary před okamžikem rozhodnutí“. Volba A text zachová.
- Minuty ze dvou kontraktů se před složením baru převádějí na ceny jednoho kontraktu (bod 5).
- Neúplná data: řádek baru nese počet minut a první a poslední minutu před settle. V auditu chyběla
  první minuta v 1 seanci z 587 (NQ, 3. 4. 2025) a poslední minuta před settle v 1 seanci
  (9. 1. 2025, burza zavřela v 9:30 ET, den státního smutku). Rozhodnutí se z takového baru udělá
  a bar se označí jako neúplný; označené seance jsou výhrada verdiktu. Seance bez jediné minuty
  před settle bar nemá a v řadě chybí stejně jako svátek, s viditelným důvodem „mezera dat“.
- Denní ATR(20) v enginu není. Je to nová čistá funkce: prostý průměr 20 true range, jako
  v měření. Intradenní 1min ATR setupů se nemění.

### 4. Sváteční a zkrácené seance

- **Zkrácená seance** (`is_early_close`) je obchodní den. Bar končí koncem obchodování ve 13:15 ET
  a závěr je poslední minuta před settle ve 13:00 ET (`settle_ts`, ADR-0046 bod 2). V auditu jich
  je 5 a všechny mají poslední minutu před settle.
- **Sváteční seance Globexu** (den mimo `is_trading_session`, v auditu 16 z 603 seancí s bary)
  denní bar nemá: nevzniká v ní signál, neplní se v ní vstup ani výstup pravidlem a nepočítá se do
  dvou seancí držení ani do ATR. Tak se pravidlo měřilo (řada svátky neměla). Vstup a výstup se
  plní na první minutě nejbližší obchodní seance.
- Není to filtr signálů podle svátku: pravidlo rozhoduje jen na konci seance, která má settle,
  a ve sváteční seanci žádné rozhodnutí neexistuje. Otevřený obchod zůstává vidět a hlídá se.

Stop ve sváteční seanci:

| Varianta | + | − |
|---|---|---|
| A netestuje se, jako v měření | přesná kopie měření | měření ho netestovalo jen proto, že řada sváteční bary neměla; skutečný stop by ve sváteční seanci platil |
| **B testuje se na každé uložené minutě (doporučeno)** | odpovídá skutečné pozici; žádná minuta s otevřenou pozicí není bez dozoru | odchylka od měření u obchodů držených přes svátek (asi 7 svátečních seancí s bary ročně) |

### 5. Roll kontraktu

Bary nenesou kontrakt. Engine přepíná front kontrakt při založení pipeline: běžně minutu po settle
ve čtvrtek 8 dnů před kvartální expirací (`front_roll_days = 8`, #1189, #1331), při restartu ten
den dřív. Doplnění barů po rollu může navíc zapsat nový kontrakt do starší partice (#1997: první
hodina seance 30. 11. 2026 nese bary březnového kontraktu, cena je o 0,9 % a 1,1 % výš).

Skok se velikostí poznat nedá. V barech ES je za období auditu 39 skoků ≥ 0,4 % mezi sousedními
uloženými minutami, všechny na první minutě seance. Devět jsou rolly (+0,83 až +1,24 %), třicet
jsou běžné mezery přes pauzu a víkend (−1,76 až +1,35 %).

| Varianta | + | − |
|---|---|---|
| **A deklarovaná hranice ověřená proti barům (doporučeno)** | postup už existuje a běží (#1901, #1913: řádek logu „Front future“ a skok v barech); bez zásahu do jádra | ruční krok čtyřikrát ročně; do deklarace záznam stojí |
| B engine zapíše přepnutí sám | bez ručního kroku | zásah do zakládání pipeline; hranici v datech umí posunout pozdější doplnění barů (#1997), takže ověření proti barům je nutné stejně |
| C bary ponesou kontrakt | hranice plyne z dat, i pro #1901 | změna schématu barů a všech zapisovatelů (živý zápis, tasty, backfill); mimo rozsah #2039, souvisí s #1349 |
| D odhad hranice ze skoku v barech | bez vstupu | skok rollu se velikostí neliší od běžné mezery (čísla výše) |

Doporučení A, přesně:

- **Hranice** je první minuta nového kontraktu, pro každý symbol zvlášť. **Mezera** = open této
  minuty − close předchozí uložené minuty. Je to odhad: nese i pohyb trhu za tu minutu.
- Prosinec 2026 je už deklarovaný (#1913, zápis v #1901 issuecomment-7679313659): ES
  2026-12-10T21:01 UTC, mezera +63,50 b (+0,90 %); NQ 2026-12-10T21:02 UTC, +276,75 b (+1,07 %).
- Deklarace se zapisuje jedním voláním API. To ověří, že minuta hranice v barech je, spočítá
  mezeru a uloží ji. Mezera mimo pásmo +0,6 až +1,6 % ceny se zapíše jen s výslovným potvrzením,
  stejně jako `--roll-unchecked` v #1901.
- **Ceny různých kontraktů** se srovnávají až po posunu o mezery, jako v měření („cena − součet
  mezer rollů“): ATR, stop i výsledek obchodu. Skok na rollu tak není zisk ani ztráta.
- **Otevřený obchod** přes hranici běží dál: stop se posune o mezeru a obchod zaplatí jeden náklad
  navíc (v měření „pozice držená přes roll zaplatí jeden round-trip navíc“). Signál z doby před
  hranicí se vstupem po ní má stop posunutý stejně.
- **Bez deklarace** se od 00:00 UTC dne rollu podle kalendáře (expirace − 8 dnů) seance
  nevyhodnocují. Blok ukazuje stav „čeká na deklaraci rollu“; po deklaraci se seance dopočítají
  z uložených barů (bod 7).
- Minuty jiného kontraktu mimo hranici (#1997) jsou vada dat. Před zpětným dopočtem se partice
  opraví (`scripts/backfill_bars.py`, se svolením vlastníka), jinak je dotčená seance výhrada.

### 6. Plnění vstupu, stopu a výstupu

| Varianta plnění stopu | + | − |
|---|---|---|
| A přesně na stopu jako `evaluate_bar` | stejné jako intradenní setupy | přes pauzu, víkend a svátek trh otevírá pod stopem; výsledek by byl lepší než skutečnost |
| **B na stopu, a když minuta otevře pod ním, na jejím open (doporučeno)** | stejné jako v měření; mezera přes pauzu a víkend se započte celá | — |
| C na stopu minus 1 tick jako paper účet (ADR-0040) | přísnější | skluz 1 tick na stranu už je v nákladu obchodu, počítal by se dvakrát |

Doporučení B, přesně:

- **Vstup:** open první uložené minuty další obchodní seance. Je-li ten open na stopu nebo pod ním,
  obchod nevznikne a signál se zapíše jako neprovedený.
- **Stop:** každá uložená minuta od minuty vstupu včetně. Má-li minimum ≤ stop, obchod končí za
  cenu min(stop, open té minuty). Platí i v hodině po settle, o víkendu a ve sváteční seanci (bod 4).
- **Výstup pravidlem a časem:** open první uložené minuty další obchodní seance. Je-li ten open
  pod stopem, cena je stejná a důvod zůstává pravidlo nebo čas.
- **Velikost a jednotky:** 1 mikro (ES → MES 5 $ za bod, NQ → MNQ 2 $ za bod), USD skutečné, ne
  ×10 jako účet setupů (ADR-0038 bod 1). Blok to u čísel říká.
- **Náklad:** `setup_summary.round_trip_cost_usd` se skluzem na stranu (dnes MES 3,72 $, MNQ
  2,22 $), strhne se při vstupu a uloží se k obchodu. Při rollu jednou navíc.
- **R:** výsledek po nákladech dělený vzdáleností stopu při vstupu (`compute/setups.r_result`
  dává hrubé R).

### 7. Záznam, zpětný dopočet a opakovatelnost

| Varianta | + | − |
|---|---|---|
| **A uložený záznam, doplňuje se jen to, co chybí (doporučeno)** | záznam ukazuje, co pravidlo vidělo v době rozhodnutí; opakovaný běh nic nezdvojí ani nepřepíše | oprava barů po vyhodnocení se v záznamu neprojeví (hlásí ji kontrola) |
| B počítat při každém čtení z minut | žádné tabulky | výsledky se mění s každou opravou barů; čtení partic je na bind mountu pomalé (~20 ms na soubor) |
| C přepočítat a přepsat při každém běhu | vždy podle dnešních barů | minulé obchody se mohou změnit pod rukama; nejde poznat proč |

Doporučení A, přesně:

- **Tabulky** (názvy a sloupce upřesní sub-issue fáze 2, tady jen k čemu jsou):
  - denní bary: symbol, seance, open, maximum, minimum, závěr, mezera rollu před barem, počet minut
    a první a poslední minuta před settle. Slouží pravidlu, měřítku držení a denní řadě.
  - obchody: varianta, verze definice, symbol, seance signálu, stav, stop, čas a cena vstupu, čas
    a cena výstupu, důvod, mezery rollů uvnitř obchodu, náklad, kontext (IBS, ATR; u v2 snímek
    positioningu).
  - hranice rollů: symbol, první minuta nového kontraktu, mezera, zdroj, čas zápisu.
- **Klíče:** bar = symbol × seance; obchod = varianta × verze definice × symbol × seance signálu.
  Zápis jen když řádek chybí. Uzavřený obchod se nemění, otevřený jen dopředu (výstup).
- **Zpětný dopočet:** úloha zpracuje po řadě všechny skončené seance, které bar ještě nemají.
  První seance s rozhodnutím je 27. 11. 2026, bez pozice. Dvacet seancí před ní (29. 10. až
  25. 11. 2026) slouží jen jako historie ATR.
- **Oprava barů po vyhodnocení** záznam nepřepíše. Rozdíl mezi uloženým denním barem a barem
  složeným z dnešních minut hlásí kontrola při vyhodnocení kontrolního bodu.
- **Verze definice** je celé číslo od 1 (obdoba `SETUP_MECHANICS_VERSION`, #311). Změna definice
  = nové číslo a nová řada od svého začátku; staré řádky zůstávají a nemíchají se.
- **Dva stroje:** úloha běží jen na aktivním stroji (ADR-0063 bod 2). Nové tabulky jdou do zálohy
  a synchronizace bez další práce (celá DB, ADR-0063 bod 4). Do migrace #1809 počítají PC i server
  každý ze svých barů, záznamy se tedy mohou lišit.

### 8. Vztah k ADR-0004, ADR-0038, ADR-0040 a ADR-0030

- **ADR-0004:** denní setup není šablona. Nemá cíl, confidence, ruční hodnocení ani alert. Platí
  pro něj dvě zásady ADR-0004: aplikace neobchoduje sama a tabulka nemá delete API.
- **ADR-0038:** stop je vždy nad rozpočtem (medián 861 $ na 1 MES a 1 536 $ na 1 MNQ proti 50 $)
  i nad stropem 2 %. Denní setup je proto jen měřený: bez pushe, mimo bilanci účtu, nepočítá se do
  brzd (−3 R seance, −6 R týden, 2 stopy šablony) a nemá stádia ani bránu. Blok to říká nahoře.
- **ADR-0040:** paper účet se nemění. Zůstává ruční a v settle vše zavírá, takže denní obchod
  na něm zopakovat nejde. Denní setup příkazy na paper účtu nezakládá.
- **ADR-0030:** statistiky jsou zvlášť. Do `GET /setups/summary`, Knihovny šablon ani do Sharpe
  setupů se denní obchody nepočítají. Denní řada má jinou konvenci:

| Varianta denní řady | + | − |
|---|---|---|
| **A všechny obchodní seance, otevřená pozice oceněná závěrem každé seance (doporučeno)** | stejné jako v měření (#2029, #1901), takže čísla jdou srovnat; propad vidí i ztrátu uvnitř obchodu | Sharpe nejde srovnat se Sharpe setupů z ADR-0030 |
| B jako ADR-0030: jen seance s uzavřeným obchodem | jedna konvence v aplikaci | obchod držený přes dvě seance se objeví až při uzavření; dny bez pozice chybí, i když pravidlo je v trhu jen pětinu času |

### 9. Kdy se počítá a co to stojí

| Varianta | + | − |
|---|---|---|
| A jen po skončení seance | nejjednodušší | obchod zastavený dopoledne by blok ukazoval jako otevřený až do večera |
| **B úloha na pozadí: po skončení seance vždy, a dokud je obchod otevřený, nejvýš jednou za 5 minut (doporučeno)** | stav bloku je starý nejvýš minuty; táž čistá funkce nad novými minutami | čtení partice barů každých 5 minut, jen když obchod běží |
| C v minutovém cyklu | okamžitě | práce navíc v cyklu, který nesmí čekat (#1337) |

- Úloha běží přes `background.BackgroundJob`, mimo minutový cyklus. Čte nejvýš dvě partice barů
  na seanci a symbol. Minutový cyklus +0 ms, nové market data lines 0, RAM beze změny.
- Blok vždy ukazuje čas poslední vyhodnocené minuty.
- Úloha není hlídač dat: při zavřeném trhu ani při chybějících barech nic neposílá.

## Důsledky

- Na stránce Setupy přibude třetí záložka. Stávající setupy, brzdy, brána, paper účet, kouč
  a deník se nemění.
- Záznam od 27. 11. 2026 engine dopočítá po nasazení. Předtím se opraví partice z #1997 a zapíše
  prosincová hranice rollu.
- Čtyřikrát ročně je potřeba deklarovat roll (stejný krok jako pro #1901, připomínka jako #1913).
- Testy fáze 2: shoda se zmrazeným skriptem #2029 na stejných denních barech; rozhodnutí v bodě
  v minulosti nečte pozdější minuty; víkend, pondělí proti pátku, svátek, zkrácená seance, týden
  rollu; stop přes pauzu a víkend; opakovaný běh úlohy nic nezdvojí.
- SPEC kap. 11 má řádek modulu už teď (zatím jen rozhodnutí a definice v1). Manuál (#628) přijde
  s fází 3, kdy vznikne záložka.

## Zamítnuto a mimo rozsah (YAGNI)

- push a alert denního setupu, značky v grafu, replay, WS kanál;
- napojení na kouče, deník a paper účet; automatické příkazy;
- confidence, ruční hodnocení, stádia a brána;
- obrazovka pro deklaraci rollu (stačí volání API);
- verze s těsným stopem podle ADR-0038 (jiná strategie bez měření).
