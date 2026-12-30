# ADR-0064: Denní setupy mimo intradenní mechaniku — vlastní záznam, bar seance, roll a zpětný dopočet

- **Stav:** **přijato 19. 12. 2026.** Body rozhodl vlastník v session; volby jsou v sekci
  Rozhodnuto v #2039 a u každého bodu níže. U bodu 5 rozhodl vlastník „automaticky“; variantu
  B před C vybrala session. Podotázku k bodu 5 (co s minutami jiného kontraktu) rozhodl vlastník
  20. 12. 2026: „B“, nepoužijí se a bar ponese příznak (otázka v #2039 issuecomment-7876030916,
  odpověď v Rozhodnuto v #2039).
  - 17. 12. 2026, bod 1: „A, s vlastní knihovnou kde uvidím všechny tyto obchody?“ (#2039
    issuecomment-7823504869).
  - 18. 12. 2026, sváteční seance v bodě 4: „Svátek je také většinou obchodní den, ale zkrácený.
    Neměl by se k tomu tedy tak přistupovat? Pokud to nedává smysl tak udělej variantu C.“
    Stavbu baru v bodě 3 zvolil ten den A („1. A“) a 19. 12. ji změnil.
  - 19. 12. 2026, body 1 (tři pravidla v2), 2, 3, 4 (stop), 6, 8 a 9: „…předchozí 1A na 1.B …
    B) Maximum a minimum z celé seance, závěr před settle, rozhodnutí po 17:00 ET. … 3. D · 4a. A,
    pokud se tím blížíme konzistentnějším ziskovým výsledkům. · 4b. B · … · 4d. B · … · 4f. A ·
    4g. B · 4h. A“ (#2039 issuecomment-7874345999; 3 je pravidlo v2, 4h podoba verdiktu
    v definici v1).
  - 19. 12. 2026, body 5 a 7: „4c. Chci aby se to dělo automaticky. Nemůžu to co 3 měsíce hlídat
    a úkolovat session. Tohle musí aplikace dělat sama automaticky. 4e. A“ (#2039
    issuecomment-7874637252).
  - 22. a 23. 12. 2026, vstup a minuty uložené později (body 2, 6, 7 a 9; zapsáno 25. 12. 2026,
    #2094). Ke vstupu 22. 12.: „…do obchodu neslo v 18:00 vstoupit. Tím pádem se takovýto obchod
    nevezme. Ani zpětně z dopociranych dát. Jde o to že v 18:03 mohou být už ji e podmínky než
    v 18:00.“ K výstupům 23. 12.: „Pokud jsem v obchodě a výstup je někdy během výpadku, pak
    očekávám že se výstup provede i během tohoto výpadku jelikož příkazy leží na burze jak píšeš.
    Aplikace to pak zpětně po doplnění barů doplní.“ Téhož dne „Ano“ na otázku „Mám vstup zapsat
    podle C?“ a „Ano“ na otázku „Potvrzuješ obě?“ (#2039 Rozhodnuto 22. a 23. 12.,
    issuecomment-7995699538, issuecomment-7997133911 a issuecomment-8011970284).
  - 26. 12. 2026, uzavření dne po startu enginu (bod 9; zapsáno s fází 2b, #2055): „Jinak ano,
    udelej to podle B jak doporučuješ.“ na otázku „Mám úlohu ve fázi 2b postavit podle B?“
    (#2039 Rozhodnuto 26. 12., issuecomment-8079174550).
  - 26. 12. 2026, dvě otázky po fázi 2b (bod 9; zapsáno s fází 2c, #2056): „1. A, 2. A“ na
    otázku „Mám do #2039 zapsat u otázky 1 variantu A (bez pipeline se symbol dál nevyhodnocuje)
    a u otázky 2 variantu A (po vstupní minutě čekat na konec doplnění barů)?“ (#2039 Rozhodnuto
    26. 12., znění otázek issuecomment-8081742168, zápis odpovědi issuecomment-8082052741).
  - 26. 12. 2026, cesta ven ze stojícího záznamu (bod 5; zapsáno po fázi 2c): „A“ na otázku
    „Mám u stojícího záznamu nechat variantu A?“ (#2039 Rozhodnuto 26. 12., znění otázky
    issuecomment-8083902206, zápis odpovědi issuecomment-8090322963).
  - 28. 12. 2026, podoba záznamu kontextu positioningu (bod 7; zapsáno s fází 4d, #2126):
    vlastník nerozhodoval, zadání #2126 nechává schéma na session. Session zvolila jeden sloupec
    JSON u řádku signálu v1.
  - 30. 12. 2026, jak se pozná, že řetěz archivu OI a závěr dne jsou z různých kontraktů
    (bod 7; čtení session k potvrzenému čtení 3 z 28. 12., zapsáno s fází 4d, #2126): „Ano“ na
    otázku „Mám u archivu OI nechat variantu A a PR #2131 po zeleném CI sloučit?“. Varianta A:
    hranice rollu po začátku UTC dne klíče archivu a nejpozději na závěrečné minutě (#2039
    Rozhodnuto 30. 12., znění variant issuecomment-8165533949).
- **Datum:** 2026-12-18, přijato 2026-12-19
- **Souvisí:** #2039 (zadání), #2045, #2046, #2029 a #2040 (měření pravidla), #1901 a #1913
  (deklarace rollu výzkumných měření), #1991, #1997 a #1349 (kontrakt v barech), ADR-0004,
  ADR-0023, ADR-0030, ADR-0038, ADR-0040, ADR-0046, ADR-0063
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
  (`compute/settle.py`), hranice rollů kontraktu (bod 5: kontrakt běžící pipeline a minutová
  historie obou kontraktů z IBKR), náklad mikra (`setup_summary.round_trip_cost_usd`).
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
- **Úložiště:** tři tabulky záznamu a stav řady, bez delete API (bod 7).
- **API:** čtecí endpoint bloku, žádný zápis: přepnutí kontraktu a hranici rollu zapisuje engine
  sám (bod 5). Endpointy `/setups*` se nemění. Součty výkonové karty počítá při čtení čistá funkce
  z `compute/`, stejně jako `GET /setups/summary` (ADR-0030, dodatek 2026-09-28). Je to výjimka
  z pravidla „API nepočítá“ (AGENTS.md): uložené součty by se musely přepisovat při každém
  vyhodnocení a vzorec zůstává na jednom místě. Endpoint je `GET /daily-setups` (fáze 3,
  #2057) a výčet výjimek v AGENTS.md ho uvádí.
- **Stránka Setupy:** třetí záložka „Denní setupy“ vedle Přehledu a Knihovny
  (`frontend/src/components/SetupsView.tsx:187-211`). Obsah: seznam všech obchodů v1 i v2 pro ES
  a NQ (signál, vstup, stop, výstup, důvod, R, USD na 1 mikro, stav positioningu u v2) a výkonová
  karta každé varianty × instrument (počet, úspěšnost, ΣR, USD, největší propad, měřítko držení
  1 mikra za stejné období, čas poslední vyhodnocené minuty).
- **v2 má tři pravidla vedle sebe** (volba D z 19. 12. 2026, audit #2046,
  `docs/research/2039-v2-audit-positioningu.md`): kladný gamma režim řetězu dalšího dne, závěr nad
  put wall dne, max pain dalšího dne nad závěrem. Každé je vlastní varianta s vlastní kartou, takže
  blok má na instrument čtyři karty: v1 a tři pravidla v2. U každého signálu v1 se ukládají stavy
  všech tří podmínek. Pravidla zapisuje před prvním výpočtem fáze 4b (#2058):
  `docs/research/2039-denni-setup-slaby-zaver-v2.md`.

### 2. Životní cyklus

```
bez pozice ──(den s IBS < 0,2 uzavřen před vstupní minutou)──► čeká na vstup
bez pozice ──(den s IBS < 0,2 uzavřen ve vstupní minutě nebo po ní)──► neproveden: pozdní rozhodnutí
čeká na vstup ──(open vstupní minuty > stop)──► v pozici
čeká na vstup ──(open vstupní minuty ≤ stop)──► neproveden: open na stopu nebo pod ním
čeká na vstup ──(den vstupu uzavřen, vstupní minuta chybí nebo je vyřazená)──► neproveden: vstupní minuta chybí
v pozici ──(minuta s minimem ≤ stop)──► uzavřen: stop
v pozici ──(obchodní den skončil s IBS > 0,5)──► uzavřen na open dalšího baru: pravidlo
v pozici ──(skončil druhý obchodní den v pozici)──► uzavřen na open dalšího baru: čas
```

- Vstupní minuta je první minuta dalšího baru podle rozvrhu; výstup pravidlem a časem se plní na
  první uložené minutě dalšího baru (bod 6).
- Neprovedený signál se zapíše s důvodem a už se nevezme, ani později, ani po doplnění barů.
  Další signál neblokuje.

- Na instrument je nejvýš jeden obchod v1. Dokud obchod čeká nebo běží, nový signál nevznikne
  (stejně jako v měření).
- Když platí výstup pravidlem i časem zároveň, důvod je pravidlo.
- Konstanty pravidla (0,2; 0,5; 20; 2,5; 2 seance) jsou konstanty kódu. Do `setup_params`
  (ADR-0033) nepatří: jejich změna je jiné pravidlo, tedy nová verze definice (bod 7).

Vztah v2 k v1 (tři pravidla volby D zapíše fáze 4b; platí pro každé z nich):

| Varianta | + | − |
|---|---|---|
| **A v2 je výběr z obchodů v1 (zvoleno 19. 12.)**: vezme signál v1, jen když platí podmínka positioningu | odpovídá zadání #2039 („tentýž signál a k němu podmínka“); obchody jdou porovnat jeden k jednomu (vzala × vynechala); stav positioningu se ukládá jen u signálů v1 | v2 není samostatná strategie: když signál vynechá, nekoupí slabý závěr, který přijde, dokud obchod v1 běží |
| B v2 je vlastní stavový automat nad stejnými bary | v2 jde obchodovat i bez v1 | obchody v2 nejsou podmnožina obchodů v1, srovnání není jeden k jednomu; stav positioningu je potřeba u každé seance |

Vlastník zvolil A s podmínkou „pokud se tím blížíme konzistentnějším ziskovým výsledkům“. Session
k tomu odpověděla, že A výsledek sama nezlepší ani nezhorší: dává srovnání vzatých a vynechaných
obchodů na týchž obchodech v1, takže se nejdřív pozná, které pravidlo má lepší čisté R.

Fáze 4b (#2058) k tomu doplnila třetí skupinu (vlastník 27. 12. 2026, detail 1: A): signál,
u kterého podmínku nejde vyhodnotit, protože data chybějí, pravidlo nevezme a ve srovnání se vede
zvlášť jako „bez dat“, ne mezi vynechanými. Definice tří pravidel a čtení jejich vstupů je
v `docs/research/2039-denni-setup-slaby-zaver-v2.md`. Pro pravidlo max pain čte úloha při
uzavření dne navíc archiv OI v PG (detail 2: E), jednou za den, bez IBKR a mimo minutový cyklus.

### 3. Bar seance z minutových barů

Pravidlo se měřilo na denní řadě Yahoo: maximum a minimum z celé seance Globexu (18:00 → 17:00 ET),
závěr je vypořádací cena kolem 16:00 ET. Aplikace má minutové bary, takže stavbu baru je potřeba
zvolit. Audit na 586 (ES) a 585 (NQ) úplných seancích společných s měřenou řadou:

| Stavba | Maximum a minimum na tick (ES) | Seancí s \|rozdílem IBS\| > 0,1 (ES / NQ) | Shoda stavu IBS < 0,2 (ES / NQ) | Signálů: měřená řada / stavba / společných (ES · NQ) |
|---|---|---|---|---|
| A vše do settle (16:00 ET) | 89 % | 5,3 % / 6,2 % | 96,2 % / 98,1 % | 83 / 87 / 74 · 89 / 90 / 84 |
| **B maximum a minimum z celé seance, závěr před settle (zvoleno 19. 12.)** | 97 % | 0,7 % / 0,3 % | 97,8 % / 98,8 % | 83 / 78 / 74 · 89 / 84 / 83 |
| C vše z celé seance, závěr v 17:00 ET | 97 % | 23,0 % / 24,4 % | 90,8 % / 94,0 % | 83 / 93 / 61 · 89 / 96 / 75 |

| Varianta | + | − |
|---|---|---|
| A vše do settle | rozhodnutí už v 16:00 ET; závěr se čte stejně jako u T6 (`ts < settle`) | v 16 % (ES) a 18 % (NQ) seancí padne maximum nebo minimum až po settle; 13 z 87 signálů ES (15 %) a 6 z 90 NQ (7 %) by měřené pravidlo nevzalo; 9 z 83 (ES) a 5 z 89 (NQ) signálů měřené řady nevezme |
| **B maximum a minimum z celé seance, závěr před settle** | nejblíž měřené řadě; navíc proti ní jen 4 ze 78 signálů ES (5 %) a 1 z 84 NQ (1 %) | rozhodnutí až po skončení seance v 17:00 ET; čte i hodinu po settle; 9 z 83 (ES) a 6 z 89 (NQ) signálů měřené řady nevezme (závěr z minut není vypořádací cena) |
| C závěr v 17:00 ET | bar je prostá seance | závěr není vypořádací cena; čtvrtina seancí má IBS jinde než měřená řada |

Vlastník 18. 12. zvolil A a 19. 12. volbu změnil na B. Zvoleno B, přesně:

- Bar obchodního dne D (`is_trading_session(D)`) tvoří všechny uložené minuty s
  `začátek(D) ≤ ts_min < konec(D)`. Konec je konec obchodování dne D na Globexu: 17:00 ET, ve
  zkrácené seanci 13:15 ET (rozvrh `compute/marketclock.py`). Minuty uložené v denní pauze do baru
  nepatří, takže bar složený naživo a bar dopočtený zpětně jsou stejné. Začátek je
  `session_bounds(D)[0]` (18:00 ET předchozího dne, ADR-0023 bod 3), po sváteční seanci dřív
  (bod 4).
- **open** = open první uložené minuty baru; **maximum** a **minimum** ze všech jeho minut;
  **závěr** = close poslední minuty s `ts_min < settle_ts(D)` (16:00 ET, zkrácená seance 13:00 ET).
- Bar se skládá a rozhodnutí o dni D se dělá nejdřív 15 minut po konci obchodování seance
  (17:15 ET, zkrácená seance 13:30 ET), aby byly poslední minuty zapsané; stejnou rezervu má
  verdikt dne (`SETTLE_GRACE_MINUTES`). Čte jen minuty baru D. Vstup i výstup se plní až v baru
  dalšího obchodního dne, tedy nejdřív v `session_bounds(D)[1]` (na které minutě, říká bod 6).
  Rozhodnutí tak nikdy nečte bar, na kterém se plní.
- Text Návrhu a akceptační kritérium v #2039 jsou na stavbu B upravené revizí těla z 19. 12. 2026
  (předchozí znění je v #2039 issuecomment-7874345999); rozsah a kritérium v #2045 stejně.
- Minuty ze dvou kontraktů se před složením baru převádějí na ceny jednoho kontraktu (bod 5).
- Neúplná data: řádek baru nese počet minut a první a poslední minutu před settle. V auditu chyběla
  první minuta v 1 seanci z 587 (NQ, 3. 4. 2025) a poslední minuta před settle v 1 seanci
  (9. 1. 2025, burza zavřela v 9:30 ET, den státního smutku). Rozhodnutí se z takového baru udělá
  a bar se označí jako neúplný; označené seance jsou výhrada verdiktu. Seance bez jediné minuty
  před settle bar nemá a v řadě chybí stejně jako svátek, s viditelným důvodem „mezera dat“.
- Denní ATR(20) v enginu není. Je to nová čistá funkce: prostý průměr 20 true range, jako
  v měření. Intradenní 1min ATR setupů se nemění.

### 4. Sváteční a zkrácené seance

- **Zkrácená seance** (`is_early_close`) je obchodní den. Obchoduje se do 13:15 ET a závěr je
  poslední minuta před settle ve 13:00 ET (`settle_ts`, ADR-0046 bod 2). V auditu jich je 5
  a všechny mají poslední minutu před settle.
- **Sváteční seance Globexu** je den mimo `is_trading_session`, ve kterém Globex obchoduje (běžně
  do 13:00 ET). Settle nemá, takže v ní žádné rozhodnutí nevzniká. V auditu jich je 16 z 603
  seancí s bary.

Kam patří minuty sváteční seance. Zápis #2029 tvrdil, že je měřená řada neobsahuje. Audit ukázal
opak: po svátku v pondělí až čtvrtek začíná bar měřené řady openem sváteční seance. Shoda baru
měřené řady se stavbou B na 16 seancích hned po sváteční seanci:

| Varianta | Open na tick | Maximum / minimum na tick (ES) | + | − |
|---|---|---|---|---|
| A sváteční seance do žádného baru | 4 z 16 | 62 % / 75 % | nejjednodušší | měřené pravidlo po svátku plnilo vstup na open sváteční seance a počítalo její rozpětí do IBS, ATR i stopu; tady by vstup byl o seanci později |
| B k baru nejbližšího dalšího obchodního dne, vždy | 11 z 16 | 88 % / 88 % | jedno pravidlo bez výjimky | po svátku v pátek (4 z 16) měřená řada sváteční seanci k pondělí nepočítala |
| **C k baru dalšího obchodního dne, když mezi nimi není víkend (zvoleno 18. 12.)** | 15 z 16 | 94 % / 94 % | stejné jako měřená řada (šestnáctý případ, den expirace 20. 6. 2025, se liší jen o mezeru rollu: měřená řada držela do expirace starý kontrakt, bary aplikace už nový) | sváteční seance před víkendem nepatří do žádného baru |

Mezi 16 svátky je 9 pondělků, 3 čtvrtky a 4 pátky. Svátek v úterý nebo ve středu v datech auditu
není; pravidlo pro ně je analogie čtvrtku. Stav IBS < 0,2 těchto 16 seancí vychází ve všech třech
variantách stejně (3 signály ES, 2 NQ).
Liší se cena vstupu a rozpětí pro stop a ATR. Přes všechny seance se s variantou C shoda stavů ani
počty signálů z bodu 3 nemění; podíl seancí s |rozdílem IBS| > 0,1 klesne z 0,7 % na 0,5 % (ES)
a z 0,3 % na 0,2 % (NQ).

Zvoleno C, přesně:

- Je-li den před obchodním dnem D svátek v pondělí až čtvrtek, začíná bar dne D začátkem jeho
  seance (`session_bounds` svátku). Jinak začíná v `session_bounds(D)[0]`. O svátku, kdy Globex
  neobchoduje vůbec (Vánoce, Nový rok), minuty nejsou a bar je stejný.
- Výstup pravidlem nebo časem se plní na první uložené minutě baru dalšího obchodního dne, vstup
  na jeho první minutě podle rozvrhu (bod 6). Po svátku v pondělí až čtvrtek je to open sváteční
  seance, po svátku v pátek open nedělní seance. Po Vánocích a Novém roce v pondělí až čtvrtek,
  kdy Globex neobchoduje, je první minuta podle rozvrhu až 18:00 ET svátku.
- Sváteční seance před víkendem (svátek v pátek) do žádného baru nepatří: nevstupuje do IBS, ATR
  ani do doby držení.
- Není to filtr signálů podle svátku: pravidlo rozhoduje jen na konci dne, který má settle.
  Otevřený obchod zůstává vidět a hlídá se.

Stop v minutách, které nepatří do žádného baru (sváteční seance před víkendem):

| Varianta | + | − |
|---|---|---|
| A netestuje se, jako v měření | přesná kopie měření | skutečný stop by v té seanci platil |
| **B testuje se na každé uložené minutě (zvoleno 19. 12.)** | odpovídá skutečné pozici; žádná minuta s otevřenou pozicí není bez dozoru (kromě minut vyřazených při ověření rollu, bod 5) | odchylka od měření u obchodu drženého přes svátek v pátek (v auditu 4 takové seance za 2,3 roku) |

### 5. Roll kontraktu

Bary nenesou kontrakt. Engine přepíná front kontrakt při založení pipeline, jakmile má kontrakt
do posledního obchodního dne (údaj IBKR) 8 dnů nebo méně (`front_roll_days = 8`, #1189): běžně
minutu po settle ve čtvrtek před týdnem expirace (#1331), při restartu ten den dřív. Doplnění barů
po rollu může navíc zapsat nový kontrakt do starší partice (#1997: první hodina seance 30. 11. 2026
nese bary březnového kontraktu, cena je o 0,9 % a 1,1 % výš).

Skok se velikostí poznat nedá. V barech ES je za období auditu 39 skoků ≥ 0,4 % mezi sousedními
uloženými minutami, všechny na první minutě seance. Devět jsou rolly (+0,83 až +1,24 %), třicet
jsou běžné mezery přes pauzu a víkend (−1,76 až +1,35 %).

| Varianta | + | − |
|---|---|---|
| A hranici deklaruje session a potvrzuje vlastník | postup existuje pro výzkumná měření (#1901, #1913: řádek logu „Front future“ a skok v barech); bez zásahu do enginu | krok session čtyřikrát ročně s potvrzením vlastníka; do deklarace záznam stojí; mezera je odhad ze sousedních minut |
| **B engine zjistí přepnutí sám a hranici s mezerou změří (zvoleno 19. 12.: vlastník „automaticky“, session B před C)** | žádný krok člověka ani session; hranice i mezera jsou měření | zásah do enginu, fáze 2 je větší; při rollu čtení historie dvou kontraktů z IBKR |
| C bary ponesou kontrakt | hranice plyne z dat, i pro #1901 | změna schématu barů a všech zapisovatelů (živý zápis, tasty, backfill); mimo rozsah #2039, souvisí s #1349 |
| D odhad hranice ze skoku v barech | bez vstupu | skok rollu se velikostí neliší od běžné mezery (čísla výše) |

Vlastník 19. 12. odmítl pravidelný krok („Tohle musí aplikace dělat sama automaticky.“). Tomu
vyhovují B i C. Mezi nimi vybrala session B: nemění schéma barů ani jejich zapisovatele a C jde
přidat později beze změny výsledků, protože obě varianty plní stejný řádek (hranice a mezera).
Varianta B, přesně:

**Zjištění přepnutí**

- Úloha denního setupu (bod 9) při každém průchodu hlavní smyčky enginu porovná v paměti kontrakt,
  který sleduje běžící pipeline symbolu (`InstrumentPipeline.front_expiry`), s posledním kontraktem
  symbolu v tabulce přepnutí (bod 7). Kontrakt se pozná podle kontraktního měsíce (rok a měsíc
  expirace); den expirace z definic tastytrade a z IBKR se shodovat nemusí. Novější měsíc je
  přepnutí: úloha zapíše řádek se symbolem, starým a novým kontraktem a časem zjištění. Dokud
  řádek není zapsaný, symbol nevyhodnocuje.
- Řádek vzniká jednou (klíč symbol × nový kontrakt). Restart na tomtéž kontraktu nezapíše nic.
  První řádek symbolu je výchozí stav bez starého kontraktu, ne přepnutí. Dny před ním úloha
  zpětně nedopočítává: neví, který kontrakt se tehdy měřil.
- **Start bez IBKR:** `front_expiry` nastaví založení pipeline stejně, ať kontrakt určí IBKR
  (`_resolve_front_future`), cache discovery nebo definice tastytrade (`_fallback_discovery`).
  Všechny tři cesty stojí na pravidle `front_contract_eligible`. Přepnutí se tedy zjistí i bez
  IBKR; ověření na IBKR počká.
- **Restart v den rollu:** pipeline založená po 00:00 UTC dne rollu vezme nový kontrakt dřív než
  v settle. Úloha to zjistí v nejbližším průchodu smyčky.
- **Engine vypnutý přes roll:** přepnutí se zjistí po startu. Kde nový kontrakt v uložených
  minutách opravdu začíná, určí ověření, ne čas zjištění.
- Dokud pipeline symbolu neběží nebo expiraci svého kontraktu nezná, úloha symbol nevyhodnocuje:
  neví, který kontrakt se měří.
- Kontrakt se mění jen dopředu. Sleduje-li pipeline starší kontrakt než poslední zapsaný (změna
  `front_roll_days`), záznam symbolu stojí s důvodem. Důvod se zapíše do řádku přepnutí
  a zůstává tam, i když pipeline zase sleduje zapsaný kontrakt: minuty uložené mezitím jsou ze
  staršího kontraktu a po konci ověřování je úloha nepozná (níže „Stojící záznam se sám
  nerozjede“).
- Proč ne jinde: `discovery_cache.json` se přepisuje jen po úspěšném IBKR discovery řetězu, takže
  po startu bez IBKR drží starý kontrakt. Jednorázový zápis uvnitř zakládání pipeline by se při
  výpadku PG ztratil a úloha by o přepnutí nevěděla. Porovnání před každým použitím minut se
  obejít nedá.

**Hranice a mezera jsou měření**

- Úloha přečte z IBKR minutovou historii starého i nového kontraktu (`reqHistoricalData`, 1 min,
  `TRADES`; klient `IbHistoricalClient` jako u doplnění barů, kontrakt po expiraci
  s `includeExpired` jako `scripts/backfill_bars.py`).
- Uložená minuta **sedí na kontrakt**, když se její close liší od close téže minuty v historii
  kontraktu nejvýš o 0,3 % close z historie (`BACKFILL_CONTRACT_TOLERANCE`). Stejnou toleranci má
  stráž doplnění #1232 a stejný test jedné minuty oprava `--replace-wrong-contract`
  (`deepbars._wrong_contract_deviation`). Porovnává se táž minuta, takže se do rozdílu nedostane
  pohyb trhu. Počítá se každý bar historie, i bez obchodu: IBKR ho vrací s poslední cenou
  a nulovým objemem, stejně jako vypadá uložená minuta bez obchodu (v partici `2026-11-29` jich je
  18 z 60 u ES a 30 z 60 u NQ). Sedí-li minuta na oba, platí bližší close; při stejné vzdálenosti
  se nepřiřazuje. Minuta, která nesedí na žádný kontrakt a aspoň jedna historie pro ni žádný bar
  nemá, se nepřiřazuje.
- **Hranice** je v běžném případě první uložená minuta ověřovaných dnů, která sedí na nový kontrakt
  (přesné pravidlo je níže). Čas zjištění ji neurčuje:
  10. 12. 2026 vznikla pipeline NQ ve 21:01:17 UTC, minutu 21:01 ale dodala tasty ještě ze starého
  kontraktu (#1991) a první minuta nového je 21:02.
- **Mezera** je medián rozdílů close nového a starého kontraktu ve stejných minutách, přes
  posledních 60 minut před hranicí, ve kterých se obchodovaly oba kontrakty (bar s nenulovým
  objemem). Hledá se nejvýš 96 hodin před hranicí; najde-li se jich méně než 60, berou se
  všechny, a méně než 5 znamená, že mezeru změřit nejde a záznam symbolu stojí s důvodem. Obě ceny
  jsou z historie IBKR. Mezera tak nezávisí na tom, které minuty engine uložil, a platí i po jeho
  výpadku.
- Rozdíl sousedních uložených minut (deklarace #1913: +63,50 b u ES a +276,75 b u NQ) je proti
  tomu odhad: nese pohyb trhu mezi oběma minutami a po výpadku enginu mezi nimi leží hodiny.
  Řádově sedí: v první hodině po přepnutí 10. 12. 2026 se close obou kontraktů ve stejné minutě
  lišil nejvýš o 64,5 b (ES) a 283,5 b (NQ; hodinová maxima shody barů IBKR × tasty v logu enginu,
  tasty tehdy zůstala na starém kontraktu, #1991). Měření odhad zpřesní, řád nezmění.

**Co a kdy se ověřuje**

- Jiný kontrakt, než který engine v tu minutu sledoval, se do uložených minut dostane třemi
  cestami:
  - Startovní doplnění barů stahuje `bars_backfill_days` dnů (výchozí 14) z kontraktu, který
    pipeline sleduje při doplnění, a den bez měřených minut zapíše bez porovnání (#1997).
  - Pipeline založená v den rollu v první části dne UTC (restart): nový kontrakt má pak v partici
    dne většinu měřených minut, stráž #1232 rozhoduje mediánem přes celý den, a pozdější doplnění
    proto přepíše nezměřené minuty z doby před přepnutím barem nového kontraktu.
  - Krátce po přepnutí může minutu dodat zdroj, který ještě drží starý kontrakt (NQ výše).
- Po zjištění přepnutí proto úloha každý obchodní den, který ještě nemá uložený bar, před použitím
  jeho minut ověří: přiřadí každou uloženou minutu kontraktu. Minuty mimo bary (denní pauza,
  sváteční seance před víkendem), na kterých se testuje stop, se ověřují s nejbližším dalším
  obchodním dnem. Ověřování přepnutí končí prvním obchodním dnem, který skončil po zjištění a ve
  kterém nebo před kterým leží hranice.
- Předpoklad pro dny po konci ověřování: minuty zapisují jen zdroje na novém kontraktu. U IBKR to
  plyne z konstrukce (stream i historie jsou vázané na kontrakt pipeline). Tasty přepíná vlastním
  pravidlem při založení pipeline (#1991, PR #2005) a první minutu po každém založení pipeline
  dodává bez stráže kontraktu. Kdyby zůstala na starém kontraktu, hlásí to engine (`WARNING`
  o neshodě expirace front kontraktu a hlídač objemu barů `bar_volume_mismatch`, #1919) a před
  kontrolním bodem kontrola skoků (`scripts/scan_bar_jumps.py`); ověření rollu to už nezachytí.
- Dny složené před zjištěním mají uložený bar a znovu se nečtou (bod 7): vznikly, dokud pipeline
  sledovala starý kontrakt a doplnění z nového do nich ještě nemohlo zapsat. Naživo se tak ověřuje
  jen den přepnutí, při zpětném dopočtu všechny dopočítávané dny do přepnutí.
- Od zjištění do konce ověřování se obchodní den vyhodnotí až po svém skončení, spolu
  s ověřením. Platí to i pro stop otevřeného obchodu. Při přepnutí v settle (16:01 ET) jde
  o hodinu do 17:00 ET a rozhodnutí v 17:15 ET se nezpozdí.
- **Hranice podle nejmenšího počtu minut na špatné straně.** Po skončení každého ověřovaného dne
  se mezi přiřazenými minutami ověřovaných dnů až po ten den hledá dělení v čase, při kterém je
  nejméně minut na špatné straně: minut nového kontraktu před ním a minut starého kontraktu od něj
  dál. Při shodě počtu platí nejdřívější dělení. Hranice je první přiřazená minuta za dělením.
  V běžném případě (nejdřív jen starý kontrakt, potom jen nový) je to první uložená minuta, která
  sedí na nový kontrakt. Do konce ověřování je hranice prozatímní a s dalším dnem se může posunout.
  Zpětný dopočet postupuje stejně, den po dni.
- **Minuty jiného kontraktu se nepoužijí.** Minuta na špatné straně dělení (i ve dni, kdy hranice
  ještě nenastala) a minuta, která nesedí na žádný kontrakt, ačkoli oba v té minutě bar mají, se
  vyřadí. Bere se, jako by uložená nebyla: nevstupuje do baru, neplní se na ní vstup ani výstup
  a netestuje se na ní stop (platí i pro body 4 a 6). Bar, ze kterého se vyřazovalo, nese počet
  vyřazených minut a příznak „neúplný“; je to výhrada k datům. Do logu jde `WARNING` s rozsahem
  minut; push ani alert ne (bod 8). Záznam běží dál.
- **Ověření čeká**, když IBKR historii nevydá (odpojení, výpadek farmy). Úloha to při dalších
  bězích zkouší sama a blok ukazuje „čeká na ověření rollu“. Když se tím uzavření dne zpozdí až
  do vstupní minuty, je signál toho dne neprovedený pro pozdní rozhodnutí (bod 6). Týká se to jen
  dnů, které se ověřují (naživo den přepnutí).
- **Záznam stojí** jen ve dvou případech, pokaždé s důvodem v bloku: mezeru nejde změřit (méně než
  5 společných minut), nebo pipeline sleduje starší kontrakt než poslední zapsaný. Důvod nese
  řádek přepnutí (`halt_reason`).
- **Stojící záznam se sám nerozjede** (rozhodnutí vlastníka z 26. 12. 2026: „A“, nechat, jak je;
  otázka v #2039 issuecomment-8083902206). Úloha důvod zapíše a sama ho nemaže, protože ani jeden
  případ se sám nespraví (historie IBKR se nezmění, minuty ze staršího kontraktu v particích
  zůstanou). Symbol se od té chvíle nevyhodnocuje, dokud to session na výslovnou výzvu vlastníka
  nevyřeší: dohledá příčinu, rozhodne o dotčených dnech a důvod z řádku odstraní. Push ani alert
  k tomu není (bod 8); je to vidět v bloku a v logu. Rozhodnutí z 19. a 20. 12. 2026 říkala jen
  „záznam stojí s důvodem“ a cestu ven neuváděla, proto vlastník rozhodl zvlášť:

  | Varianta | Co se stane | + | − | Kdo musí co dělat |
  |---|---|---|---|---|
  | **A nechat, jak je (zvoleno 26. 12.)** | záznam stojí, dokud ho session nerozjede | nic se nestaví; z dat, kterým nejde věřit, se nic nespočítá | po měsíčním výpadku přes roll se symbol nevyhodnocuje, dokud si toho vlastník nevšimne v bloku | vlastník zadá úkol session; jen po takovém výpadku nebo po změně nastavení rollu |
  | B mezeru měřit i ze starších minut | u neměřitelné mezery vezme aplikace posledních 60 společných minut bez omezení 96 hodin (z posledních dnů starého kontraktu) a záznam běží dál s příznakem | žádný zásah po dlouhém výpadku | mezera je stará i několik týdnů; o kolik se od skutečné liší, se z dat neví; mění krok 5 definice v1 (verze zůstává 1, nic se ještě nepočítalo); starší kontrakt pipeline neřeší; nová sub-issue před fází 5 | nikdo u neměřitelné mezery |
  | C po dlouhém výpadku začít řadu znovu | u neměřitelné mezery začne aplikace sama od hranice: 20 obchodních dnů jen sbírá bary pro ATR, potom pokračuje | žádný zásah; nic se nepočítá z odhadu | asi měsíc po výpadku bez signálů; potřebuje nové pravidlo pro obchod otevřený přes výpadek a pro kontrolní body; mění definici v1; starší kontrakt pipeline neřeší; nová sub-issue před fází 5 | nikdo u neměřitelné mezery |

  Tabulka je ve znění otázky z 26. 12.; oslovení je převedené do třetí osoby a oba případy jsou
  pojmenované místo číslování. Varianta A je výjimka z požadavku „automaticky“ z 19. 12. 2026,
  jen pro tyto dva řídké případy: oba chtějí buď měsíc bez enginu přes roll, nebo ruční změnu
  nastavení, a po takovém výpadku je stejně potřeba rozhodnout, co s chybějícím měsícem dat.
  B a C by byla nová pravidla pro stav, který zatím nenastal. Kdy záznam stojí:
  - mezeru nejde změřit, když se oba kontrakty za 96 hodin před hranicí nepotkají ani v pěti
    minutách. Hranice je první uložená minuta nového kontraktu a starý kontrakt se obchoduje do
    expirace (osm dnů po dni rollu). Po výpadku enginu přes roll doplní start nejvýš
    `bars_backfill_days` dnů (výchozí 14), takže k tomu dojde až po výpadku delším než zhruba
    26 dnů ode dne rollu; totéž po výpadku přes dva rolly, kdy se zapíše jediný řádek (poslední
    zapsaný → aktuální kontrakt);
  - pipeline sleduje starší kontrakt jen po snížení `front_roll_days` v týdnu rollu.
- Známé omezení: pravidlo rozhoduje počtem minut a den po dni. Když za souvislým blokem minut
  jiného kontraktu přibylo do konce vyhodnocovaného dne méně minut starého kontraktu, než má blok
  (dva celé cizí dny před dny starého kontraktu, nebo cizí hodina ve dni s výpadkem, po které
  zbylo jen 40 vlastních minut), posadí prozatímní hranici na začátek bloku a vyřadí platné minuty
  za ním; den, kterému tak nezbude minuta před settle, bar nemá. U prvního výpočtu to nenastane:
  jediný cizí blok je hodina z #1997 a za ní je celý den starého kontraktu. Fáze 2 na to dostane
  test.
- Vyřazení není oprava dat. Chybu, která minuty jiného kontraktu do partic zapisuje, a opravu
  partic řeší #1997 (issuecomment-7876015909). Denní setup na ní nestojí.

**Jak to úloha dělá (fáze 2c, #2056)**

- **Den po dni, bez opakovaného čtení.** Přiřazené minuty dnů, které ověřování už prošlo, nese
  řádek přepnutí jako úseky (kontrakt, počet minut, první minuta úseku). Dělení s nejméně
  minutami na špatné straně leží vždy na hraně úseku, takže úseky dávají stejnou hranici jako
  minuty samotné a minuty ani historie dřívějších dnů se znovu nečtou. Výsledek dne (úseky,
  vyřazené minuty dne, prozatímní hranice s mezerou, poslední ověřený den, případně konec
  ověřování) se zapisuje s uzavřením téhož dne jednou transakcí. Den, který ověření prošel, je
  tak vždy i uzavřený: po chybě nebo pádu se ověří znovu z minut uložených v tu chvíli a nikdy
  se neuzavře bez ověření.
- **Co uzavřený den vyřadil, zůstává.** Posune-li se prozatímní hranice s dalším dnem, bary už
  uzavřených dnů se nemění (bod 7); vyřazené minuty v řádku jen přibývají.
- **Více přepnutí čekajících na ověření** (záznam založený až po dalším rollu: prosincové je
  doplněné a další zjistí první běh): ověřuje se po řadě, vždy první řádek bez konce ověřování.
  Dny do konce dřívějšího ověřování patří dřívějšímu přepnutí a pod dalším se neověřují. Po řadě
  jdou jen řádky, které v tabulce jsou: engine vypnutý přes dva rolly zapíše jediný řádek
  (poslední zapsaný → aktuální kontrakt), mezera proti dávno expirovanému kontraktu se nezměří
  a záznam stojí.
- **Historie se čte jen pro dny UTC s uloženými minutami** ověřovaného dne a pro oba kontrakty.
  Den bez uložených minut dotaz nestojí a ověří se hned.
- **Prázdná historie není totéž co nevydaná.** Kontrakt, který v daný den UTC nemá žádný bar
  (po expiraci, řídký kontrakt v nedělní hodině), dává prázdnou historii a minuty se podle ní
  přiřadí. Dotaz, na který IBKR neodpověděl nebo který ukončil chybou, je čekání: ib_async ho
  vrací také jako prázdný seznam, proto klient čte chybu k vlastnímu dotazu z `errorEvent`
  (`adapters.IbContractHistoryClient`). Den bez barů IBKR chybou nehlásí. Startovní doplnění
  barů se při každém startu ptá na 15 po sobě jdoucích dnů, tedy i na soboty: v uložených
  logách enginu (9. 11. až 25. 12. 2026, řádky `Backfill … N dní` a `Backfill … selhal`) má 224
  jeho souhrnů dohromady 654 dnů bez barů, výjimkou (timeout, odpojení) jich skončilo nejvýš 222
  a chyba 162 v logu není ani jednou. Na živém IBKR to pro obchodovaný kontrakt potvrdí první
  běh ve fázi 5. Na den po posledním obchodním dni kontraktu se klient neptá vůbec (bar tam být
  nemůže), takže na odpovědi IBKR pro expirovaný kontrakt nic nestojí.
- **Proč symbol čeká, je vidět.** Poslední chybu čtení (nebo „spojení s IBKR není“) nese stav
  symbolu v poli `detail` vedle důvodu „čeká na ověření rollu“.
- **Mezera se hledá od dne hranice zpět**, den UTC po dni, dokud se nenajde 60 společných minut
  nebo neskončí okno 96 hodin. Den hranice je stažený už pro přiřazení, takže běžný roll další
  dotaz nestojí.

Jak se k tomu došlo. Zápis z 19. 12. říkal „při vadě dat záznam stojí“. Při ověřování tohoto bodu
se ukázalo, že oprava partic nemá nástroj (`scripts/backfill_bars.py` odmítne den bez měřených
minut, `fetch_verified_day`) a že k zastavení stačí restart v první části dne rollu. Vlastník
proto 20. 12. 2026 rozhodl znovu („B“ na otázku z #2039 issuecomment-7876030916, zápis
v Rozhodnuto v #2039):

| Varianta | + | − |
|---|---|---|
| A záznam stojí, dokud se minuty neopraví | po opravě je záznam přesný; z vadných minut se nic nepočítá | oprava nemá nástroj a čeká na #1997; po každém zastavení krok session se svolením vlastníka; zastavení hlásí jen blok a log; nastane při prvním nasazení a po restartu v první části dne rollu |
| **B minuty jiného kontraktu se nepoužijí a bar ponese příznak (zvoleno 20. 12.)** | žádný krok a žádná závislost na #1997; záznam běží dál | vyřazené minuty chybí (hodina z #1997 je minuta prvního možného vstupu: plní se o hodinu později a stop se v ní netestuje); pozdější oprava dat záznam nezmění |

Tabulka je ve znění otázky z 20. 12. Po rozhodnutí z 22. a 23. 12. 2026 (bod 6) se na pozdější
minutě nevstupuje: hodina z #1997 obsahuje vstupní minutu prvního možného vstupu, takže případný
signál z 27. 11. 2026 je bez opravy partic neprovedený (vstupní minuta chybí), ne plněný o hodinu
později.

- Mez testu: kontrakty rozezná, dokud je mezera zřetelně větší než rozdíl téže minuty mezi dvěma
  zdroji téhož kontraktu. Ten byl 10. 12. 2026 před přepnutím v každé hodině nejvýš 4,75 b u NQ
  (0,02 % ceny) a 0,75 b u ES (hodinová maxima shody barů IBKR × tasty v logu enginu). Za 9 rollů
  auditu byla mezera +0,83 až +1,24 % ceny (ES). Při mezeře v řádu bodů by přiřazení nebylo
  spolehlivé; pak se tento bod doplní.

**Ceny přes roll**

- **Ceny různých kontraktů** se srovnávají až po posunu o mezery, jako v měření („cena − součet
  mezer rollů“): ATR, stop i výsledek obchodu. Skok na rollu tak není zisk ani ztráta.
- **Otevřený obchod** přes hranici běží dál: stop se posune o mezeru a obchod zaplatí jeden náklad
  navíc (v měření „pozice držená přes roll zaplatí jeden round-trip navíc“). Signál z doby před
  hranicí se vstupem po ní má stop posunutý stejně.

**Prosincové přepnutí 2026**

- Přepnutí z 10. 12. 2026 úloha nezjistila, ještě neexistovala. Engine proto při zavedení
  schématu do tabulky jednorázově doplní dva řádky přepnutí z logu enginu (#1901
  issuecomment-7679313659): ES z prosincového na březnový kontrakt ve 21:01:10 UTC, NQ ve
  21:01:17 UTC (`DECEMBER_2026_ROLLS`, `seed_rolls`). Doplňuje jen symbolu, který v tabulce
  ještě žádný řádek nemá, takže pozdější start nic nezdvojí ani nepřepíše. Hranici a mezeru
  k nim změří stejné ověření jako u každého dalšího rollu, na každém stroji nad jeho bary.
  Protože řádky nesou starý kontrakt, smí zpětný dopočet před ně až k začátku řady.
- Kontrola prvního běhu na produkci: hranice má vyjít ES 2026-12-10T21:01 UTC a NQ
  2026-12-10T21:02 UTC jako v deklaraci #1913. Mezera se od jejích +63,50 b a +276,75 b liší
  o pohyb trhu v minutě hranice. Jiná hranice je nález.
- Zpětný dopočet od 29. 10. 2026 ověří všechny dny do 10. 12. 2026. Hodinu březnového kontraktu
  z #1997 tak najde sám a vyřadí ji: bar 30. 11. 2026 pak začíná minutou 00:00 UTC místo
  23:00 UTC a nese příznak, a případný signál z 27. 11. 2026 je neprovedený (bod 6: vstupní
  minuta 29. 11. 2026 ve 23:00 UTC je vyřazená). Když se partice opraví dřív (#1997), nevyřadí
  se nic.
- Přepnutí ze září 2026 leží před začátkem historie pro ATR (29. 10. 2026) a v1 ho nepotřebuje.

**Cena**

- Minutový cyklus +0 ms: porovnání kontraktu je v paměti; zápis řádku, čtení historie i výpočet
  běží mimo cyklus (bod 9).
- Nové market data lines 0: `reqHistoricalData` linky nečerpá. Dotazy jdou pod sdíleným
  `PacingGuard` (60 dotazů za 10 minut) jako samostatná úloha asyncio, stejnou cestou jako
  startovní doplnění barů, a s nižší prioritou než ono.
- Pravidlo AGENTS.md „čtení z IBKR po dávkách do zbytku minuty, nikdy souběžně se sweepem“
  (#1646) hlídá market data lines: týká se čtení přes `reqMktData` (archiv OI). Historické dotazy
  linky nečerpají a startovní doplnění barů tak běží už dnes (`initial_backfill` jako úloha).
- Naživo 4 až 6 dotazů na symbol a roll (dva kontrakty × dva až tři dny UTC, do kterých bar
  sahá). Zpětný dopočet při nasazení (29. 10. až 10. 12. 2026) je jednorázově asi 150 dotazů
  za oba symboly, tedy zhruba půl hodiny: úloha ověří jeden den na průchod hlavní smyčky
  (30 obchodních dnů) a oba symboly jdou souběžně.
- Stažená historie se drží jen do dalšího běhu úlohy: co běh už nepotřebuje, čtečka zahodí,
  a po konci ověřování nedrží nic.

### 6. Plnění vstupu, stopu a výstupu

| Varianta plnění stopu | + | − |
|---|---|---|
| A přesně na stopu jako `evaluate_bar` | stejné jako intradenní setupy | přes pauzu, víkend a svátek trh otevírá pod stopem; výsledek by byl lepší než skutečnost |
| **B na stopu, a když minuta otevře pod ním, na jejím open (zvoleno 19. 12.)** | stejné jako v měření; mezera přes pauzu a víkend se započte celá | — |
| C na stopu minus 1 tick jako paper účet (ADR-0040) | přísnější | skluz 1 tick na stranu už je v nákladu obchodu, počítal by se dvakrát |

Zvoleno B, přesně:

- **Vstup:** open vstupní minuty, tedy první minuty baru dalšího obchodního dne podle rozvrhu:
  první minuty od začátku baru (bod 4), ve které je trh podle
  `compute/marketclock.is_market_closed` otevřený. Na pozdější minutě se nevstupuje. Vstup
  platí, když úloha den signálu uzavřela před vstupní minutou a když je ta minuta při uzavření
  dne vstupu uložená a není vyřazená (bod 5); smí být doplněná zpětně. Jinak je signál
  neprovedený s důvodem: pozdní rozhodnutí, vstupní minuta chybí, nebo open na stopu nebo pod
  ním. Neprovedený signál se do počtu obchodů, úspěšnosti ani součtů nepočítá. Podrobně níže
  („Kdy signál vstoupí“).
- **Stop:** každá uložená minuta od minuty vstupu včetně (vyřazená minuta se nepočítá, bod 5).
  Má-li minimum ≤ stop, obchod končí za
  cenu min(stop, open té minuty). Platí i v hodině po settle, po pauze, po víkendu a ve sváteční
  seanci (bod 4).
- **Výstup pravidlem a časem:** open první uložené minuty baru dalšího obchodního dne, i doplněné
  zpětně. Je-li ten open pod stopem, cena je stejná a důvod zůstává pravidlo nebo čas. Podmínka
  včasného rozhodnutí pro výstup neplatí: zapíše se, i když aplikace neběžela celou pauzu
  (potvrzeno 23. 12. 2026).
- **Velikost a jednotky:** 1 mikro (ES → MES 5 $ za bod, NQ → MNQ 2 $ za bod), USD skutečné, ne
  ×10 jako účet setupů (ADR-0038 bod 1). Blok to u čísel říká.
- **Náklad:** `setup_summary.round_trip_cost_usd` se skluzem na stranu a s poplatkem mikra z verze
  parametrů platné v čase vstupu (ADR-0033; dnes MES 3,72 $ a MNQ 2,22 $, stejně jako v měření).
  Strhne se při vstupu, uloží se k obchodu a později se nepřepisuje. Při rollu jednou navíc.
  Pevná konstanta v pravidle by byla druhý zdroj téhož čísla vedle Nastavení.
- **R:** výsledek po nákladech dělený vzdáleností stopu při vstupu (`compute/setups.r_result`
  dává hrubé R).

**Kdy signál vstoupí (rozhodnuto 22. a 23. 12. 2026)**

Původní zápis plnil vstup na první uložené minutě dalšího baru, i když byla pozdější a doplněná
zpětně. Vlastník 22. 12. rozhodl, že obchod, do kterého v minutě vstupu nešlo vstoupit, se
nevezme, ani později, ani zpětně. Co znamená „šlo vstoupit“, měří
`scripts/measure_decision_window_2039.py` (obchodní dny 11. 11. až 23. 12. 2026; čte jen časové
značky řádků logu enginu a sloupec `source` vstupní minuty, žádné ceny ani signály). Okno je od
času rozhodnutí (17:15 ET, po zkrácené seanci 13:30 ET) do vstupní minuty:

- Ze 30 oken leží 24 celých v jednom uloženém logu. Engine v nich běžel ve všech 24. Vstupní
  minutu přitom třikrát nezměřil živě: nedělní otevření 15. 11., 29. 11. a 6. 12. 2026 mají
  původ `ibkr_hist`, spojení s IB Gateway bylo dole.
- Ze zbylých šesti oken má engine řádek logu před vstupní minutou ve třech (bary 24. 11., 14. 12.
  a 21. 12.) a tři uložený log nemají (bary 9., 15. a 16. 12.). Vstupní minuta je ve všech šesti
  změřená živě.
- V okně baru 24. 11. se v pauze měnil kontejner enginu: první řádek logu je z 22:34 UTC,
  26 minut před vstupní minutou.

| Varianta | + | − |
|---|---|---|
| A vstup, jen když engine vstupní minutu změřil živě | plyne jen z uložených minut | na 24 měřených oknech by vstup nevzala třikrát, ačkoli engine celé okno běžel; páteční signál by platil, jen když engine v neděli v 18:00 ET měří; netestuje, jestli byl signál včas známý |
| B jako A a navíc vstup uvnitř první minuty | udrží vstup při startu enginu během první minuty | cena uvnitř minuty se neukládá (jen celé minuty); zápis z živého cyklu enginu odporuje bodům 1 a 9 |
| **C vstup, když úloha den signálu uzavřela před vstupní minutou (zvoleno 23. 12.)** | signál je známý nejdřív 45 minut před vstupem a příkaz na otevření jde zadat v pauze nebo o víkendu; na stavu enginu ve vstupní minutě nezáleží; pravidlo nepotřebuje původ minut; na 24 měřených oknech by podmínka neselhala ani jednou | cena vstupu může být z minuty doplněné zpětně a z dat neplyne, že má stejný open jako minuta změřená živě (partice drží každou minutu jen jednou); ve zpětném dopočtu před prvním během úlohy se včasnost ověřit nedá; výsledek závisí na čase uzavření dne, takže ho nejde znovu odvodit jen z minut (zdrojem je uložený záznam, bod 7) |

Session nenavrhla skutečné příkazy u brokera (bod 8: denní setup neobchoduje) ani pravidlo bez
podmínky včasnosti (odporuje odpovědi z 22. 12.). Zvoleno C, přesně:

- **Čas uzavření dne** je čas, kdy úloha (bod 9) rozhodnutí o dni spočítala. Signál ho nese.
- **Včasný signál:** den signálu byl uzavřen před vstupní minutou. Uzavření ve vstupní minutě
  nebo po ní dá neprovedený signál s důvodem „pozdní rozhodnutí“, zapsaný hned při uzavření dne.
- **Zpětný dopočet:** dny, které skončily před prvním během úlohy (27. 11. 2026 až nasazení),
  čas uzavření nemají a jejich signál se bere jako včasný. Po prvním běhu se každý den uzavírá
  se skutečným časem, i po výpadku úlohy.
- **Vstupní minuta chybí:** když minuta při uzavření dne vstupu uložená není nebo je vyřazená
  (bod 5), je signál neprovedený. Rozvrh je odhad (mimořádné zavření burzy nezná); minuta, která
  podle něj být má a uložená není, je chybějící vstupní minuta.
- **Open na stopu nebo pod ním** zůstává neprovedený signál jako dosud.
- Podmínka včasnosti nemodeluje příkaz u brokera, jen říká, kdy by šel zadat. Výstup pravidlem
  ji nemá, i když se o něm rozhoduje stejně pozdě: je to zjednodušení potvrzené 23. 12. 2026.

### 7. Záznam, zpětný dopočet a opakovatelnost

| Varianta | + | − |
|---|---|---|
| **A uložený záznam, doplňuje se jen to, co chybí (zvoleno 19. 12.)** | záznam ukazuje, z čeho se rozhodnutí spočítalo, a kdy; opakovaný běh nic nezdvojí ani nepřepíše | oprava barů po vyhodnocení se v záznamu neprojeví (hlásí ji kontrola) |
| B počítat při každém čtení z minut | žádné tabulky | výsledky se mění s každou opravou barů; čtení partic je na bind mountu pomalé (~20 ms na soubor) |
| C přepočítat a přepsat při každém běhu | vždy podle dnešních barů | minulé obchody se mohou změnit pod rukama; nejde poznat proč |

Vlastník 19. 12. nejdřív odpověděl B a týž den volbu změnil na A: B nejde dohromady s úlohou na
pozadí (bod 9, není kam zapisovat) ani s vlastními tabulkami (bod 1). Zvoleno A, přesně:

- **Tabulky** (`storage/daily_setups_store.py`, fáze 2b #2055):
  - denní bary (`daily_setup_bars`): symbol, obchodní den, open, maximum, minimum, závěr, mezera
    rollu před barem, počet minut, počet vyřazených minut (bod 5), první a poslední minuta před
    settle a čas výpočtu. Slouží pravidlu, měřítku držení a denní řadě. Řádek má každý uzavřený
    den; den bez baru (mezera dat) ho má s prázdnými cenami.
  - obchody (`daily_setup_trades`): varianta, verze definice, symbol, den signálu a čas jeho
    uzavření, stav (čeká, otevřený, skončený, neprovedený), stop, čas a cena vstupu, čas a cena
    výstupu, důvod (u neprovedeného signálu důvod, proč nevstoupil), mezery rollů uvnitř obchodu,
    náklad, kontext (IBS, ATR, stav positioningu u signálu pro v2) a čas výpočtu. USD a R řádek
    nenese: počítají je při čtení tytéž čisté funkce z uložených polí (bod 1). Stav positioningu
    popisuje odstavec „Kontext positioningu signálu“ níže.
  - přepnutí kontraktu (`daily_setup_rolls`): symbol, starý a nový kontrakt, čas zjištění
    a výsledek ověření: hranice (první minuta nového kontraktu), mezera, vyřazené minuty, úseky
    přiřazených minut ověřených dnů, poslední ověřený den a čas konce ověření, nebo důvod, proč
    záznam stojí (bod 5). Řádek zapisuje zjištění přepnutí a výsledek ověření každého dne
    (fáze 2c, #2056). Hranice a mezera se zapisují spolu; dokud ověřování neskončilo, smí úloha
    uzavřít jen dny do posledního ověřeného.
  - stav řady (`daily_setup_state`, jeden řádek na symbol) není záznam, přepisuje se: stav po
    posledním uzavřeném dni, ze kterého úloha po restartu pokračuje, čas prvního běhu úlohy,
    stav symbolu pro blok (běží, čeká, stojí s důvodem), čas poslední vyhodnocené minuty a náhled
    neuzavřeného dne.
- **Kontext positioningu signálu** (pravidla v2, fáze 4d #2126). Zadání #2126 nechalo podobu
  záznamu na session; volba vlastníka to není:

  | Varianta | + | − |
  |---|---|---|
  | **A jeden sloupec JSON `positioning` u řádku signálu v1 (zvoleno session 28. 12.)** | kontext vzniká s řádkem signálu jednou transakcí a nikdy se nemění, takže má stejný klíč i životní cyklus jako řádek; posun řádku (vstup, výstup) na sloupec nesahá | hodnoty nejsou sloupce, dotaz na ně jde přes JSON |
  | B vlastní tabulka kontextu | hodnoty jako sloupce | druhá tabulka se stejným klíčem a druhý zápis v transakci bez přínosu: čte se vždy spolu s řádkem signálu |
  | C vlastní řádky obchodů pro každé pravidlo | karty pravidel čtou řádky přímo | obchod pravidla je tentýž obchod v1 (bod 2), takže by týž vstup, stop a výstup byl uložený čtyřikrát a posouval se čtyřmi zápisy; signál „bez dat“ a neprovedený signál by řádek pravidla neměl |

  Zvoleno A, přesně:

  - Sloupec nese závěr dne signálu ve skutečné ceně a pro každé ze tří pravidel verzi definice,
    stav (platí, neplatí, bez dat), důvod stavu „bez dat“, přečtené hodnoty a štítek přečteného
    řádku, u max pain z archivu OI čas přečtení. Má ho každý signál v1, obchod i neprovedený.
  - Zapisuje se jen s novým řádkem signálu při uzavření dne signálu. Signál dne bez kontextu
    a kontext bez signálu dne úložiště odmítne a nezapíše nic.
  - Pravidla v2 vlastní řádky obchodů nemají. Karty pravidel a srovnání vzalo × vynechalo × bez
    dat počítá při čtení čistá funkce z řádků v1 a z jejich kontextu (fáze 4e #2127, bod 1):
    `trades_by_state` rozdělí obchody v1 podle stavu podmínky u signálu a kartu pravidla
    i součty skupin dávají `daily_values` a `card_metrics` karty v1. Srovnání počítá uzavřené
    obchody, stejně jako karta v1 a popisný běh #2059: otevřený obchod R nemá a do skupiny
    přibude po uzavření. Karta pravidla nenese počet neprovedených signálů (neprovedený signál
    není obchod žádného pravidla), Sharpe z měření ani kontrolní body (pravidla verdikt nemají).
  - **Archiv OI se čte před časem uzavření dne.** Úloha ho u dne s časem uzavření přečte hned po
    minutách, zapíše si čas přečtení a teprve potom přečte hodiny pro čas uzavření dne; čas
    přečtení je tak vždy dřívější. Čte ho u každého takového dne, i když signál nevznikne
    (jeden dotaz na den a symbol, při čekání na ověření rollu v každém průchodu znovu): jestli
    signál vznikne, je známo až po výpočtu, který čas uzavření potřebuje.
  - **Řetěz archivu OI a závěr z různých kontraktů.** Archiv štítek minuty nemá: pod klíčem dne
    drží, co pipeline zapsala od začátku UTC dne, a pipeline sleduje jen řetězy svého kontraktu
    (ADR-0039 bod 1). Stav je proto „bez dat“, když hranice rollu leží po začátku UTC dne klíče
    a nejpozději na závěrečné minutě (restart v den rollu před settle: ranní zápis je ze
    starého kontraktu, závěr z nového). Roll po závěrečné minutě a roll z dřívějšího dne nechávají
    řetěz i závěr na témže kontraktu. Kalendář expirací se k tomu nečte: řetěz 3. pátku kvartálu
    sleduje pipeline po rollu jako sérii nového kontraktu (17. 12. 2026 archiv nese řetěz
    `20261218` v sériích EW3 a QN3, zapsaných ten den). U řádků `levels` a logu `features`
    platí znění definice v2: hranice rollu mezi štítkem řádku a závěrečnou minutou.
  - **Pořadí důvodů stavu „bez dat“** je pořadí tabulky definice v2: zdroj chybí, žádný řádek,
    starý řádek, prázdný profil, řádek bez úrovně, hranice rollu; u archivu nejdřív archiv bez
    řetězu, potom roll. Stav je stejný, liší se jen uložený důvod. NaN a nekonečno v partici se
    berou jako chybějící hodnota. U logu `features` důvod „řetěz se nesleduje“ nevzniká: log
    složku řetězu nemá a chybějící řetěz dá „žádný řádek“.
  - Chyba čtení vstupů (PG, partice) je chyba symbolu: den se neuzavře a další běh to zkusí
    znovu (bod 9).
- **Klíče:** bar = symbol × obchodní den; obchod = varianta × verze definice × symbol × den signálu;
  přepnutí = symbol × nový kontrakt. Zápis jen když řádek chybí. Co uzavření dne zapsalo, se
  nemění: uzavřený obchod vůbec, otevřený jen dopředu (výstup). Den se zapisuje jednou transakcí
  (bar, řádky signálů a stav řady) a jen když navazuje na poslední uzavřený den záznamu; jinak se
  nezapíše nic. Řádek přepnutí nese do konce
  ověřování stav (čeká, nebo stojí s důvodem) a prozatímní hranici; po jeho konci se hranice
  a mezera nemění.
- **Čas uzavření dne rozhoduje o vstupu** (bod 6). Ukládá se u signálu, tedy u obchodu
  i u neprovedeného signálu; u dnů ze zpětného dopočtu před prvním během úlohy chybí. Výsledek
  proto nejde znovu odvodit jen z minut. První běh úlohy se ukládá s prvním řádkem stavu řady,
  takže ho pozná i běh po restartu uprostřed zpětného dopočtu.
- **Neuzavřený den:** řádky dne, který ještě není uzavřený, se počítají z minut uložených v tu
  chvíli, pokaždé znovu od stavu po uzavření předchozího dne (bod 9). Vstup, stop i výstup se
  tak může objevit až po doplnění barů a do uzavření dne se řádky mohou změnit. Uzavřením dne
  (nejdřív 15 minut po konci obchodování) vzniká záznam z minut uložených v tu chvíli a potom se
  nemění. Náhled žije ve stavu řady jako prozatímní řádek signálu; do řádků obchodů nesahá.
- **Zpětný dopočet:** úloha zpracuje po řadě všechny skončené obchodní dny, které bar ještě nemají.
  První den s rozhodnutím je 27. 11. 2026, bez pozice. Dvacet dnů před ním (29. 10. až
  25. 11. 2026) slouží jen jako historie ATR.
- U zpětně dopočtených dnů (27. 11. 2026 až nasazení a po každém výpadku úlohy) bar ukazuje minuty
  uložené v době výpočtu, ne v době rozhodnutí. Pozná se to podle času výpočtu. Po výpadku úlohy
  platí pro vstup skutečný čas uzavření: signál dne uzavřeného až ve vstupní minutě nebo po ní
  je neprovedený (bod 6).
- **Oprava nebo doplnění barů po uzavření dne** záznam nepřepíše. Rozdíl mezi uloženým denním
  barem a barem složeným z dnešních minut hlásí kontrola při vyhodnocení kontrolního bodu.
- **Verze definice** je celé číslo od 1 (obdoba `SETUP_MECHANICS_VERSION`, #311). Změna definice
  = nové číslo a nová řada od svého začátku; staré řádky zůstávají a nemíchají se.
- **Dva stroje:** závazný je záznam produkce, tedy do migrace #1809 PC a potom aktivní stroj
  (ADR-0063 bod 2). Přepnutí zjišťuje a hranici měří každý stroj nad vlastními bary, výhrady
  k datům patří k barům téhož stroje. Server do migrace
  počítá jen zkušebně ze svých barů a jeho záznam se může lišit; při migraci přebírá DB i `data/`
  z produkce (ADR-0063 bod 4), tedy i tento záznam. Nové tabulky jdou do zálohy a synchronizace
  bez další práce (celá DB).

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
| **A všechny obchodní seance, otevřená pozice oceněná závěrem každé seance (zvoleno 19. 12.)** | stejné jako v měření (#2029, #1901), takže čísla jdou srovnat; propad vidí i ztrátu uvnitř obchodu | Sharpe nejde srovnat se Sharpe setupů z ADR-0030 |
| B jako ADR-0030: jen seance s uzavřeným obchodem | jedna konvence v aplikaci | obchod držený přes dvě seance se objeví až při uzavření; dny bez pozice chybí, i když pravidlo je v trhu jen pětinu času |

### 9. Kdy se počítá a co to stojí

| Varianta | + | − |
|---|---|---|
| A jen po skončení seance | nejjednodušší | obchod zastavený dopoledne by blok ukazoval jako otevřený až do večera |
| **B úloha na pozadí: po skončení seance vždy, a dokud je obchod otevřený, nejvýš jednou za 5 minut (zvoleno 19. 12.)** | stav bloku je starý nejvýš minuty; táž čistá funkce nad novými minutami | čtení partice barů každých 5 minut, jen když obchod běží |
| C v minutovém cyklu | okamžitě | práce navíc v cyklu, který nesmí čekat (#1337) |

Tabulka je ve znění otázky z 19. 12. Po rozhodnutí z 23. 12. 2026 úloha neuzavřený den nepočítá
jen nad novými minutami, ale pokaždé znovu od stavu po uzavření předchozího dne, a čte partice
celého úseku dne (níže).

- Úloha běží přes `background.BackgroundJob`, mimo minutový cyklus. Minutový cyklus +0 ms, nové
  market data lines 0, RAM beze změny.
- **Spouští se z hlavní smyčky enginu** při každém jejím průchodu, stejně jako denní purge:
  i bez spojení s IBKR a při zavřeném trhu. Smyčka běží každou minutu i bez pipeline (#756)
  a v denní pauze (#1337) a běžící pipeline při výpadku spojení zůstává. Dokud pipeline symbolu
  běží, uzavře úloha den mezi časem rozhodnutí a vstupní minutou i při výpadku IBKR. Uzavření
  dne čte jen uložené minuty; na IBKR čeká jen ověření rollu (bod 5).
- **Kdy se uzavření zpozdí.** Bez běžící pipeline úloha symbol nevyhodnocuje (bod 5). Po startu
  enginu bez spojení s IBKR vznikne pipeline jen degradovaně, s kotací tastytrade starou nejvýš
  30 sekund (`tasty_spot_max_age_s`); při zavřeném trhu, tedy v celém okně mezi časem rozhodnutí
  a vstupní minutou, to zaručené není. **Nasazení enginu v pauze Globexu** padá právě do tohoto
  okna. Vznikne-li pipeline až ve vstupní minutě nebo po ní, je signál toho dne neprovedený pro
  pozdní rozhodnutí (bod 6).
- **Proč uzavření dne běžící pipeline potřebuje** (rozbor fáze 2b, #2055). Minuty podkladu
  zapisuje bez pipeline jediná cesta v enginu: rekonstrukce ze svíček tasty jednou po startu
  (`_candle_gap_backfill`), nejvýš 24 hodin zpět od začátku seance. Tasty bez pipeline vyhodnocuje
  front kontrakt při změně dne UTC (`tasty/symbols.front_epoch`), v den rollu tedy asi 21 hodin
  před IBKR, a stráž #1232 porovnává jen s měřenými minutami téže partice. Rekonstrukce tak může
  do díry zapsat svíčky nového kontraktu dřív, než přepnutí kdokoli zjistí. Uzavření dne bez
  pipeline by proto potřebovalo druhou cestu, jak poznat měřený kontrakt. V uložených logách
  enginu (50 startů procesu 9. 11. až 25. 12. 2026, `scripts/measure_startup_backfill_2055.py`)
  start bez IBKR není. Vlastník 26. 12. 2026 rozhodl, že se druhá cesta nestaví:

  | Varianta | + | − |
  |---|---|---|
  | **A nechat podle bodu 5: bez pipeline se symbol nevyhodnocuje (zvoleno 26. 12.)** | nic se nestaví; kontrakt se pozná jedinou cestou | při startu enginu bez IBKR mezi časem rozhodnutí a vstupní minutou se signál toho dne nevezme (v bloku je vidět jako neprovedený s důvodem) |
  | B uzavřít i bez pipeline, když úloha kontrakt ověří sama z cache discovery nebo z definic tastytrade | signál se v tom případě stihne | druhá cesta ke kontraktu se stavy a testy; v den rollu a bez platných definic čeká stejně jako A; bar vznikne z minut uložených v tu chvíli (doplnění z IBKR bez spojení neběží) |
- **Po startu enginu** zapisuje minuty z doby výpadku startovní doplnění barů (`initial_backfill`)
  až po stažení všech dnů. Den uzavřený dřív vznikne z minut uložených v tu chvíli a doplnění
  ho už nezmění (bod 7). Vlastník 26. 12. 2026 rozhodl, že úloha na doplnění počká:

  | Varianta | + | − |
  |---|---|---|
  | A uzavřít hned v prvním průchodu smyčky | nejjednodušší | po restartu přes obchodní hodiny záznam z neúplných minut, i když doplnění dorazí do dvou minut |
  | **B počkat, až startovní doplnění symbolu skončí nebo selže, nejdéle do posledního průchodu smyčky před vstupní minutou (zvoleno 26. 12.)** | záznam vznikne i z doplněných minut; včasnost vstupu hlídá strop | úloha potřebuje od pipeline stav startovního doplnění |
  | C počkat pevnou dobu po startu | bez vazby na pipeline | odhad místo signálu |

  Zvoleno B, přesně:

  - **Stav doplnění** nese pipeline (`InstrumentPipeline.startup_backfill_done`): úloha
    `initial_backfill` skončila, selhala, nebo ji zastavení pipeline zrušilo. Hlavní smyčka
    z něj při každém průchodu udělá snímek (`pipeline_views`, spolu s kontraktem pipeline pro
    bod 5) a předá ho běhu úlohy. Platí pro každou nově založenou pipeline, tedy i po rollu
    expirace opcí v settle.
  - **Strop** je vstupní minuta signálu posledního skončeného dne. Bez doplnění uzavírá úloha
    jen v posledním průchodu smyčky před ní: čas je před vstupní minutou a další celá minuta už
    je vstupní minuta nebo pozdější (`another_pass_before`). V tom průchodu uzavře po řadě
    všechny skončené dny, i když doplnění ještě běží. Známé omezení: zpozdí-li se průchod smyčky
    přes celou minutu, poslední průchod před vstupní minutou nenastane a signál toho dne je
    pozdní.
  - **Po vstupní minutě** (engine naběhl až po ní) rozhodnutí B neříkalo, co dělat: signál toho
    dne je pozdní tak jako tak, ale bar vzniká z minut uložených při uzavření. Vlastník
    26. 12. 2026 rozhodl, že úloha čeká dál:

    | Varianta | + | − |
    |---|---|---|
    | **A čekat na konec doplnění i po vstupní minutě, nejdéle do posledního průchodu smyčky před další vstupní minutou (zvoleno 26. 12.)** | bar a ATR vzniknou i z doplněných minut; v měření níže doplnění trvalo nejdéle 145 sekund | uzavření dne se o tu dobu zpozdí; kdyby doplnění neskončilo vůbec, den se uzavře až před další vstupní minutou |
    | B doslovné znění rozhodnutí B: po vstupní minutě uzavřít hned | nejdřívější uzavření | po startu přes obchodní hodiny záznam z neúplných minut, i když doplnění dorazí do dvou minut |

    Čeká se tedy vždy, když doplnění běží, kromě posledního průchodu před vstupní minutou. Po
    ní dá strop až další skončený den: poslední průchod před jeho vstupní minutou uzavře po
    řadě všechny skončené dny.
  - **Náhled** neuzavřeného dne na doplnění nečeká, je prozatímní a počítá se pokaždé znovu.
  - Měření (`scripts/measure_startup_backfill_2055.py`, 50 startů procesu enginu 9. 11. až
    25. 12. 2026): doplnění skončilo ve všech, ES za 31 až 96 sekund a NQ za 33 až 145 sekund;
    žádné neselhalo. Ve 14 startech v denní pauze Globexu to bylo 31 až 88 sekund (ES) a 33 až
    93 sekund (NQ). Strop by v těchto datech nezabral ani jednou. Otázka z 26. 12. uváděla
    21 startů a tři nedokončená doplnění; to byla chyba měření (dva uložené logy začínají
    uprostřed běhu a jeden řádek minul grep kvůli kódování), na pořadí variant nic nemění.
- **Neuzavřený den** počítá úloha při každém běhu znovu od stavu po uzavření předchozího dne,
  ne od poslední vyhodnocené minuty: minuta doplněná po výpadku by jinak v řádcích dne chyběla
  (bod 7). Čte přitom partice barů úseku dne, tedy od konce předchozího obchodního dne (na jeho
  minutách se testuje stop): běžně dva dny UTC, přes víkend čtyři, se svátkem u víkendu pět.
  Bar dne sahá nejvýš přes tři.
- `BackgroundJob` běží ve vlákně a IBKR nevolá. Minutovou historii kontraktů k ověření rollu
  (bod 5) proto čte samostatná úloha asyncio pod sdíleným `PacingGuard`, stejně jako startovní
  doplnění barů a s nižší prioritou než ono (`ibkr/contract_history.ContractHistoryReader`);
  výpočet nad uloženými minutami dostane historii jako vstup. Běh úlohy vrátí, kterou historii
  potřebuje příště, a smyčka asyncio ji začne číst hned po jeho doběhu, takže další průchod ji
  už má; co běh nepotřebuje, čtečka zahodí. Hlavní smyčka při spuštění průchodu jen předá dva
  snímky z paměti (běžící pipeline a stažená historie). Od zjištění přepnutí kontraktu do konce
  ověřování se den vyhodnotí až po svém skončení; pětiminutový krok v té době neplatí.
- Blok vždy ukazuje čas poslední vyhodnocené minuty.
- Úloha není hlídač dat: při zavřeném trhu ani při chybějících barech nic neposílá.
- **Zapnutí:** úlohu i schéma tabulek zapíná `GEXLENS_DAILY_SETUPS_ENABLED` (výchozí vypnuto).
  Do prvního výpočtu ve fázi 5 (#2060) je vypnutá, takže nasazení enginu z `main` nic nezaloží
  ani nespočítá. Chyba vyhodnocení symbolu se zaloguje jednou, symbol stojí s důvodem ve stavu
  řady a další běh to zkusí znovu; druhý symbol běží dál.
- **Stav symbolu:** tabulku přepnutí čte úloha při každém běhu, takže stojící záznam je vidět
  hned, i když není co počítat. Že pipeline neběží, zapíše až při druhém běhu po sobě: roll
  expirace opcí v settle ji na minutu zastavuje každý den. Po restartu enginu čas poslední
  vyhodnocené minuty ani náhled z bloku nezmizí. Čekání na historii z IBKR je stav „čeká na
  ověření rollu“; čtečka historie nic neposílá a nedostupnou historii jen loguje (INFO).

## Důsledky

- Na stránce Setupy přibude třetí záložka. Stávající setupy, brzdy, brána, paper účet, kouč
  a deník se nemění.
- Záznam od 27. 11. 2026 engine dopočítá po nasazení. Oprava partic `2026-11-29` (#1997) před
  prvním výpočtem je doporučená, ne podmínka: bez ní se hodina březnového kontraktu vyřadí, bar
  30. 11. 2026 ponese příznak (bod 5) a případný signál z 27. 11. 2026 bude neprovedený (bod 6).
  Prosincové přepnutí doplní engine jednorázově při zavedení schématu a hranici s mezerou změří.
- Signál je vidět v záznamu, i když nevstoupil: neprovedený signál nese důvod (pozdní rozhodnutí,
  vstupní minuta chybí, open na stopu nebo pod ním) a karta ukazuje jejich počet zvlášť.
- Roll kontraktu nechce žádný pravidelný krok člověka ani session. Připomínka #1998 platí dál jen
  pro výzkumná měření #1901 a #1909, jejichž zmrazené skripty berou hranici jako vstup.
- Fáze 2 je proti původnímu odhadu větší o zjištění přepnutí a ověření hranice; když se nevejde do
  jedné session, jde tato část do vlastního sub-issue.
- Testy fáze 2: shoda se zmrazeným skriptem #2029 na stejných denních barech; rozhodnutí v bodě
  v minulosti nečte pozdější minuty; víkend, pondělí proti pátku, svátek před obchodním dnem
  a svátek před víkendem, zkrácená seance; stop přes pauzu a víkend; opakovaný běh úlohy nic
  nezdvojí. Týden rollu (historie kontraktů z mock vrstvy, IBKR se v testech nevolá): zjištění
  přepnutí z kontraktu pipeline, první minuta po přepnutí ze starého kontraktu, hranice a mezera
  z historie obou kontraktů, hodina nového kontraktu před hranicí se vyřadí a bar nese příznak,
  minuta starého kontraktu za hranicí se vyřadí, velký blok minut jiného kontraktu (známé omezení
  z bodu 5), nedostupná
  historie znamená čekání, restart na tomtéž kontraktu nezapíše nic.
- SPEC kap. 11 má řádek modulu už teď. ADMIN-MANUAL popisuje úlohu a tabulky od fáze 2b (#2055)
  a zjištění s ověřením rollu od fáze 2c (#2056), čtecí endpoint od fáze 3a (#2057), stav
  podmínek pravidel v2 od fáze 4d (#2126) a karty pravidel se srovnáním skupin od fáze 4e
  (#2127);
  uživatelský manuál (#628) popisuje záložku od fáze 3b (#2113) a karty pravidel v2 od fáze 4e
  (#2127).

## Zamítnuto a mimo rozsah (YAGNI)

- push a alert denního setupu, značky v grafu, replay, WS kanál;
- napojení na kouče, deník a paper účet; automatické příkazy;
- confidence, ruční hodnocení, stádia a brána;
- deklarace rollu session nebo vlastníkem a zápisový endpoint pro ni (bod 5, zamítnuto 19. 12.);
- sloupec kontraktu v barech (bod 5, varianta C): jde přidat později;
- verze s těsným stopem podle ADR-0038 (jiná strategie bez měření).
