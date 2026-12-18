# Čtyři strategie ze soutěže AI modelů na futures ES a NQ: zápis převodu a výsledky (#2029)

> Zadání vlastníka 17. 12. 2026 (#2029): rozebrat čtyři strategie z veřejného repozitáře
> <https://github.com/Revelio-Trading/ai-trading-contest> (commit `bdf40d9` z 6. 12. 2026, licence MIT;
> video <https://www.youtube.com/watch?v=uJOXkz3qgw8>) a změřit je na datech futures, na kterých se
> v aplikaci cvičně obchoduje: nejdřív na starším období, potom na novějším.
> Tento dokument je zápis převodu na futures. Vznikl dřív, než byl na ES nebo NQ spočítán jediný výsledek
> kterékoli ze čtyř strategií; čas sloučení je v historii gitu. Co bylo vidět dřív, je v oddíle
> „Co už bylo vidět“. Výsledky doplní pozdější PR, text převodu se potom nemění.
> Doplněno 17. 12. 2026 ještě před prvním během: opravy po nezávislé kontrole přepisu proti originálu
> (oddíl „Kontroly“, odrážka o ověřovateli). Do té chvíle nebyl spočítán žádný výsledek na ES ani NQ.
> Doplněno 17. 12. 2026 po druhém období: oddíly „Výsledky“ a „Závěr“, první odrážka Shrnutí a stav
> v oddíle „Postup“. Text převodu se nezměnil. Skript je zmrazený (git blob `8fabd77c`, commit `3d1afb3`)
> a druhé období běželo jednou, 17. 12. 2026 ve 14:18 UTC.
> Kód repozitáře se nepřebírá ani nespouští. Pravidla jsou přepsaná vlastním skriptem
> `scripts/measure_ai_contest_2029.py`.
> **Podle těchto pravidel se neobchoduje a měření nezasahuje do enginu.**

## Shrnutí

- **Výsledek:** žádná ze čtyř strategií na ES ani NQ nesplnila práh zapsaný předem (kladné první období
  a t ≥ 2,5 ve druhém). Nejblíž je nákup slabého závěru (Gemini): kladný v obou obdobích na obou
  instrumentech, ve druhém t 2,41 (ES) a 2,16 (NQ). Tři klouzavé průměry (Grok) vydělají v prvním
  období zhruba jako držení futures a ve druhém méně, s propadem menším o 40–64 %. ORB (ChatGPT) vyšel
  na nulu. Obchody podle hodin (Claude) jsou
  na ES i NQ ztrátové; jejich hrana patří měnovému trhu. Podrobně oddíly „Výsledky“ a „Závěr“.
- **Co se měří:** čtyři pevná pravidla cizích autorů, beze změny parametrů. Mění se jen trh (ES a NQ místo
  CFD, ETF a měnových párů) a náklady. Každý instrument má vlastní účet.
- **Období:** denní strategie (Grok, Gemini) 18. 9. 2000 – 31. 12. 2019, potom 1. 1. 2020 – 25. 11. 2026.
  Intradenní (ChatGPT, Claude) 29. 7. 2024 – 31. 12. 2025, potom 1. 1. – 16. 12. 2026; starší minutová data
  nejsou.
- **Postup:** první období slouží k ověření skriptu. Potom se skript zmrazí (otisk v #2029) a druhé období
  běží jednou.
- **Dva pohledy na výsledek:** účet soutěže (10 000 $, velikost pozic jako v soutěži) a 1 mikro kontrakt
  v USD po nákladech.
- **Simulátor je ověřený** na zveřejněných číslech: strategie Grok na QQQ vychází v obou obdobích soutěže
  přesně (26 220 $ a 187 obchodů; 20 811 $ a 130 obchodů).

## Pravidla strategií

Rozhodčí soutěže přehrává trh bar po baru. Strategie rozhoduje na close baru a vidí jen uzavřené bary.
Příkaz je tržní a plní se na open dalšího baru. Stop se plní ve své ceně; otevře-li bar za ním, na open.
Velikost obchodu je procento hodnoty účtu v okamžiku plnění, páka nejvýš 1:30. Účet začíná s 10 000 $
a jeho hodnota se zapisuje jednou denně v 17:00 New York; z těch hodnot se počítá největší propad.
Skóre je Calmar = roční výnos (složeně) / největší propad. Simulátor ve skriptu dělá totéž.

### Grok — tři klouzavé průměry (soutěž: QQQ, denní)

- Jednou denně na close: kolik z průměrů SMA 50, SMA 150 a SMA 200 leží pod cenou. Za každý takový průměr
  třetina účtu, tedy 0, 33, 67 nebo 100 % účtu v pozici.
- Změní-li se počet, celá pozice se na dalším open zavře a nová velikost se koupí (jeden obchod).
- Jen long, bez stopu, bez páky. Prvních 200 barů se neobchoduje.

### Gemini — nákup slabého závěru (soutěž: S&P 500, Nikkei, zlato; denní)

- IBS = (close − low) / (high − low) denního baru. IBS < 0,2 → long na dalším open.
- Výstup na dalším open po baru s IBS > 0,5, nejpozději po 2 denních barech v pozici.
- Stop 2,5× ATR(20) pod close signálního dne (ATR = průměr true range 20 barů).
- Velikost: riziko 3,5 % × 2,29 = 8,0 % účtu ke stopu; pozice nejvýš 300 % × 2,29 = 687 % účtu.
- Bar bez rozpětí se přeskočí celý, včetně výstupu.
- Na zlatě soutěž obchoduje opačně (nákup síly). Zlato a Nikkei se nezařazují (rozhodnutí 3A v #2029).

### ChatGPT — opening range breakout (soutěž: S&P 500 a DAX, 5min)

- Pásmo = šest 5min barů 9:30–10:00 New York. Chybí-li některý, ten den se neobchoduje.
- Vstup: první 5min close mimo pásmo, pokud bar zavřel mezi 10:05 a 11:00, na open dalšího baru. Jeden
  pokus denně.
- Filtry: průraz ve směru prvních 30 minut (close 9:55 proti open 9:30); tělo prvních 30 minut aspoň
  polovina šířky pásma; šířka / cena aspoň medián 20 předchozích pásem; šířka aspoň 20 spreadů.
- Stop na druhé straně pásma. Výstup 150 minut po open (bar 12:00), bez cíle.
- Velikost: riziko 2,5 % × 2,03 = 5,1 % účtu ke stopu; pozice nejvýš 1 000 % × 2,03 účtu.
- DAX se nezařazuje (rozhodnutí 3A).

### Claude — tři obchody podle hodin (soutěž: USDJPY a EURUSD, 5min)

- `yen_buy`: long 9:30 → 9:55 tokijského času. `yen_short`: short 9:55 → 10:30. Jen v platební dny:
  5., 10., 15., 20., 25. a 30. den měsíce podle tokijského data; padne-li na víkend, pátek před ním.
- `euro_short`: short 9:00 → 13:00 londýnského času každý všední den.
- Stop od posledního close před vstupem: 0,5 % u obchodů do 65 minut, 1 % u delšího.
- Pojistka: každý obchod má papírovou evidenci výsledků všech minulých signálů po nákladech (bez stopu).
  Obchod se zadává, jen když je součet posledních 140 výsledků (`euro_short` 500) kladný; dokud tolik
  signálů nemá, zadává se vždy.
- Obchod se vynechá, chybí-li některý z 12 barů hodiny před vstupem nebo má trh méně než 600 barů.
- Velikost v procentech účtu = váha × 629 × 2,26 × 10 / denní pohyb v bp (váhy 1 / 0,5 / 1; pohyby
  8,28 / 9,89 / 21,98 bp), tedy 1 717 %, 719 % a 647 % účtu. Všechny otevřené obchody dohromady nejvýš
  2 260 % účtu.

**Na čem hrana stojí.** V 9:55 tokijského času banky stanovují kurz dne. V platební dny potřebují japonské
firmy víc dolarů, takže dolar před fixem roste a po něm se vrací. Třetí obchod sází na to, že euro
v evropských hodinách proti dolaru slábne. Obojí jsou toky měnového trhu. Akciové futures takovou
poptávku nemají: v 9:30 Tokia (19:30 nebo 20:30 ET) se ES a NQ obchodují v tenké asijské seanci a žádný
fix na nich není. Zkouška na ES a NQ je proto podle pokynu vlastníka „obchodovat úplně stejně, jenom se
změní burza“ a ekonomický důvod pro stejnou hranu nemá. Replikace na měnových párech se nedělá
(rozhodnutí 1, data nejsou).

## Převod na futures

| Věc | Jak |
|---|---|
| Instrument | ES a NQ, každý na vlastním účtu. Přímé protějšky: Grok → NQ (QQQ), Gemini → ES (S&P 500), ChatGPT → ES (S&P 500). Druhý instrument je rozšíření. Claude na obou. |
| Ceny | Futures kontrakt; MES a MNQ mají stejné ceny jako ES a NQ. |
| Náklady | Pevně v bodech za round-trip na jednotku pozice: ES 0,744 b, NQ 1,11 b (poplatek a jeden tick skluzu na stranu, čísla #1901). Strhávají se při otevření obchodu. |
| Financování | Neúčtuje se; u futures je v ceně kontraktu. Pozice držená přes roll zaplatí jeden round-trip navíc. |
| Spread | Data jsou obchodní ceny, ne bid. Spread se v cenách nepoužívá, zůstává jen jako parametr filtru ORB: 20 × 0,006 % ceny u ES (US500) a 20 × 0,003 % u NQ (USTEC z `data/markets.csv` soutěže). Stop ORB je přesně druhá strana pásma. |
| Velikost | Beze změny včetně násobků soutěže (Grok 1,0, Gemini 2,29, ChatGPT 2,03, Claude 2,26) a denních pohybů u Clauda, i když byly změřené na měnách. Páka nejvýš 1:30. |
| Papírová evidence (Claude) | Náklad v bp = náklad v bodech / cena vstupu. |
| Start účtu | 10 000 $. Druhé období začíná novým účtem; starší bary slouží jen jako historie pro průměry, ATR, medián pásem a papírovou evidenci (stejně to dělala soutěž). |

### Denní bary (Grok, Gemini)

Zdroj: Yahoo `ES=F` a `NQ=F` z archivu laboratoře #1901 (`dl_ext/`, mimo repo; otisky SHA-256 začínají
ESF `008b5b11c0d4782e`, NQF `b994c14842c1b091`, GSPC `636c96f0bec1a1f8`, NDX `2174564caea34351`,
QQQ `08a48b2d1276d891`). Řada začíná 18. 9. 2000 a končí 25. 11. 2026.

Audit dat (do 31. 12. 2019 a proti minutovým barům aplikace 29. 7. 2024 – 31. 12. 2025; žádný výnos
strategie):

- **Bar je seance Globexu.** Open, high a low sedí na minuty aplikace na tick v 96–97 % seancí (open
  v 18:00 ET předchozího dne). Close je v tom okně vypořádací cena kolem 16:00 ET, ne poslední cena
  v 17:00 ET (medián rozdílu proti ceně v 16:00 je 0,75 b na ES a 3,25 b na NQ).
- **Datum je v letním čase o den posunuté** (pondělní seance má značku neděle). Oprava: v letním čase
  datum + 1 den; je-li výsledek mimo seance NYSE a značka sama volnou seancí je (dny kolem svátků), platí
  značka. Po opravě je 4 852 seancí, 23 řádků svátečních seancí Globexu se vyřazuje.
- **Řada drží kontrakt až do expirace.** Bar v den kvartální expirace je useknutý v 9:30 ET a jeho close
  je finální vypořádání; další bar je už nový kontrakt. Bar expirace se proto dopočítává z indexu
  (S&P 500, Nasdaq 100) v cenách starého kontraktu: close = close indexu × báze, high a low rozšířené
  o rozpětí indexu. Báze je medián tří barů před dnem expirace, zmenšený o rozpad báze odhadnutý
  z minulého rollu, takže bar expirace nezávisí na žádném pozdějším baru.
- **Mezera rollu** (nový − starý kontrakt) se odhaduje z báze futures / index: medián tří barů po rollu
  proti bázi starého kontraktu v den expirace, s opravou o lineární rozpad báze (63 seancí na kvartál).
  Je to jediné místo, kde příprava dat čte pozdější bary (nejvýš tři po rollu); skutečná mezera byla
  v den rollu na trhu vidět. Roll, u kterého báze určit nejde, skript odmítne chybou.
- **Řádky bez ceny** (prázdná nebo nulová hodnota) se vyřazují a jejich počet se vypisuje; do konce 2019
  žádný není.
- **Zarovnání s indexem:** po opravě data je korelace denních výnosů futures a indexu v každém roce
  2000–2019 mezi 0,94 a 0,99, s posunem o den kolem nuly.
  Roční součty odpovídají rozdílu sazeb a dividend (ES 2006 +3,3 %, 2009 −2,3 %, 2019 +0,4 %; NQ 2006
  +4,8 %, 2012 −0,9 %). Proti skutečným mezerám z minutových barů (6 rollů 9/2024 – 12/2025): ES odhad
  0,74–1,01 % proti 0,83–1,24 %, NQ 0,90–1,16 % proti 0,99–1,38 %; odhad je v průměru asi o 0,07 % ceny
  nižší, nejvíc v prosinci 2024 (−0,25 %).
- Co srovnává ceny z různých dnů (průměry, ATR, stop, výsledek obchodu), se počítá v cenách „cena − součet
  mezer rollů do toho dne“. Skok ceny na rollu tak není zisk ani ztráta. Velikost pozice a náklady se
  počítají ze skutečné ceny.

Vstup „na dalším open“ je open další seance Globexu (18:00 ET). Signál z baru je známý nejpozději
v 17:00 ET. Sváteční seance Globexu v řadě nejsou: vstup po svátku se plní na open další seance NYSE
a rozpětí sváteční seance se proti stopu netestuje.

Opraveno 18. 12. 2026 v #2045: poslední věta platí jen pro svátek v pátek. Po svátku v pondělí až
čtvrtek začíná bar Yahoo dalšího obchodního dne openem sváteční seance (audit
`scripts/audit_session_bar_2045.py`: sedí 15 ze 16 seancí po svátku z období 29. 7. 2024 až
25. 11. 2026; šestnáctá, den expirace 20. 6. 2025, se liší jen o mezeru rollu). Vstup po takovém svátku se tedy plnil na open
sváteční seance a její rozpětí vstupovalo do IBS, ATR i testu stopu. Výsledky měření se nemění;
skript četl řadu tak, jak je.

### 5min bary (ChatGPT, Claude)

- Složené z minutových barů aplikace `data/derived/{ES,NQ}/bars` (29. 7. 2024 → dnes). Bar existuje, když
  má aspoň jednu minutu.
- Mezery rollů se neodečítají: žádný obchod přes roll nedrží (ORB 9:30–12:00 ET, Tokio 19:30–21:30 ET,
  Londýn 4:00–8:00 ET nebo o hodinu později; kontrakt se mění mezi seancemi, 10. 12. 2026 v 16:01 ET).
  Skoky ≥ 0,4 % mezi sousedními minutami skript vypisuje a označí obchod, který má takový skok uvnitř.
  Je-li příčinou roll nebo vadná data, a ne pohyb trhu, uvede se výsledek i bez takového obchodu.
- Historie 20 pásem u ORB běží souvisle i přes začátek druhého období. Rozhodčí soutěže by při startu
  1. 1. 2026 pásmo z 31. 12. 2025 vynechal (večer se neobchoduje), což je vlastnost jeho startu, ne
  pravidla.
- Partice za hranicí období skript nečte.

## Metriky

- **Účet soutěže:** konečná hodnota, roční výnos složeně, největší propad z denních hodnot, Calmar;
  Sharpe a Sortino z měsíčních výnosů × √12 (Sortino jen ze ztrátových měsíců), roční volatilita, podíl
  ziskových měsíců a obchodů, počet obchodů, výnos po letech.
- **1 mikro kontrakt:** denní čisté USD přes všechny obchodní dny (pozice oceněná denně), Sharpe × √252
  s chybou podle Lo (2002), t, největší propad a nejhorší den v USD. Po jednotlivých obchodech průměr
  v bodech před náklady a po nich a t; u obchodů se stopem i v R (násobek vzdálenosti stopu). U Groka
  je velikost třetiny mikra za každý průměr.
- **Měřítko:** držení futures bez pravidla (1× účet při startu období, bez nákladů).
- **Čtení:** čísla jsou popis. Za doklad hrany se bere totéž co u nohou v #1901: kladné první období
  a t ≥ 2,5 na denní řadě 1 mikra ve druhém období. Buněk strategie × instrument je osm, takže jedna
  s t ≥ 2 vyjde náhodou zhruba v jednom případě z pěti.

## Kontroly

- **Replikace zveřejněných čísel** (`replicate`): Grok na QQQ se spreadem 0,003 % a bez komise.
  2021 – 27. 11. 2026: 20 811 $, +13,2 % ročně, propad 14,3 %, Calmar 0,92, 130 obchodů, Sharpe 1,00,
  Sortino 1,96 — shoda ve všech číslech. 2012–2020: 26 220 $ a 187 obchodů vychází přesně, když řada
  začíná 19. 1. 2012 (první den cenového souboru autor nezveřejnil; se začátkem 3. 1. 2012 vyjde
  25 414 $ a 192 obchodů).
- **Test uříznutí** (`check`): obchody a denní hodnoty účtu před hranicí jsou stejné na celých
  i uříznutých datech, ve třech řezech pro každou strategii. U denních strategií se navíc bary
  připraví znovu z dat uříznutých v den řezu; lišit se smějí jen poslední tři bary (odhad mezery rollu).
- **Nezávislý ověřovatel** (bez kontextu implementace) porovnal přepis s originálem řádek po řádku:
  pravidla čtyř strategií i simulátor odpovídají a strategie čtou jen uzavřené bary. Opraveno podle
  jeho nálezů ještě před prvním během: bar expirace závisel na třech barech po rollu; roll bez báze se
  tiše přeskočil; řádek bez ceny mohl projít jako signál; pevná velikost neodmítala příkaz se stopem
  na špatné straně; smrt účtu se nekontrolovala po stopu, který zavřel poslední obchod; částka v USD
  na obchod u Groka nebyla vážená velikostí.
- **Testy na syntetických datech** (`engine/tests/test_measure_ai_contest_2029.py`): plnění na dalším
  open, stop v ceně a na open za ním, velikost z rizika, strop páky, roll bez fantomového zisku, pravidla
  všech čtyř strategií, časy v Tokiu a Londýně včetně letního času, pojistka, oprava data a roll
  v denní řadě.

## Co už bylo vidět

- **Zveřejněné výsledky soutěže** na původních trzích, v obou obdobích. Grok na QQQ je skoro totéž co
  Grok na NQ bez financování, takže jeho výsledek 2012–2026 je předem známý; nové jsou roky 2000–2011
  a vliv nákladů futures.
- **#1901:** pravidlo IBS < 0,2 je jeden ze čtyř stavů nohy `a1` (ES, holdout 2026 Sharpe 1,85,
  t = 1,76). ORB v jiné variantě (5 min) je kandidát S2 (NQ +0,165 R, t = 1,33; ES +0,059 R, t = 0,46)
  na barech 29. 7. 2024 – 25. 11. 2026. Roky 2024–2026 tedy pro tyto rodiny neviděné nejsou.
- **Audit dat:** ceny denních řad do 2019 a srovnání denních barů s minutami 29. 7. 2024 – 31. 12. 2025
  (konvence baru, mezery rollů). Replikace Groka na QQQ 2012–2026.
- Model, který skript psal, má obecnou znalost trhů zhruba do poloviny 2026.

## Omezení

- **Intradenní okno je 2,4 roku.** Chyba ročního Sharpe je kolem ±0,65; druhé období (necelý rok) samo
  nic nedoloží.
- **Denní řada před rokem 2005** má horší kvalitu (malé objemy v týdnu rollu, 14 nekonzistentních barů
  NQ). Výsledky se proto vykazují i po letech.
- **Close denního baru je vypořádací cena** (v letech 2024–2025 kolem 16:00 ET; starší roky proti minutám
  ověřit nejde), soutěž měla close v 17:00 New York. Stav IBS < 0,2 se mezi oběma konvencemi shoduje
  v 91–94 % seancí.
- **Mezera rollu je odhad** s chybou kolem 0,1 % ceny na roll. U pozice držené celý rok to dělá nejvýš
  několik desetin procenta ročně.
- **Náklady v bodech jsou stejné pro celé období.** Při nízké ceně (NQ kolem 1 000 v roce 2002) je to
  až 11 bp na obchod, víc než dnes.
- **Velikost pozic soutěže je mimo ADR-0038** (riziko 5–8 % účtu na obchod, držení přes noc). Pohled
  „1 mikro“ ukazuje totéž pravidlo bez páky soutěže.

## Výsledky

Období 1 a 2 podle Shrnutí. U intradenních strategií je roční výnos druhého období přepočet z 0,96 roku.
Výstupy skriptu po strategiích jsou v #2031 (Grok), #2032 (Gemini), #2033 (ChatGPT) a #2034 (Claude).

### Účet soutěže (10 000 $, velikost pozic jako v soutěži)

| Strategie · instrument | Období 1: ročně | propad | Calmar | Období 2: ročně | propad | Calmar |
|---|---|---|---|---|---|---|
| Grok · NQ | +4,8 % | 30,3 % | 0,16 | +12,4 % | 18,0 % | 0,69 |
| Grok · ES | +3,0 % | 24,7 % | 0,12 | +6,7 % | 20,5 % | 0,33 |
| Gemini · ES | +3,7 % | 40,9 % | 0,09 | +18,8 % | 32,1 % | 0,59 |
| Gemini · NQ | +9,3 % | 42,2 % | 0,22 | +16,4 % | 30,7 % | 0,54 |
| *Držení NQ (denní období)* | +4,2 % | 84,1 % | 0,05 | +14,7 % | 36,0 % | 0,41 |
| *Držení ES (denní období)* | +4,2 % | 65,8 % | 0,06 | +10,4 % | 34,4 % | 0,30 |
| ChatGPT · ES | +14,5 % | 14,9 % | 0,98 | −1,8 % | 18,5 % | záporný |
| ChatGPT · NQ | +2,5 % | 16,1 % | 0,15 | −2,2 % | 15,9 % | záporný |
| Claude · ES | −22,8 % | 37,1 % | záporný | −33,2 % | 34,2 % | záporný |
| Claude · NQ | +14,7 % | 33,2 % | 0,44 | −43,7 % | 50,2 % | záporný |
| *Držení ES (intradenní období)* | +17,2 % | 18,6 % | 0,93 | +2,1 % | 11,6 % | 0,18 |
| *Držení NQ (intradenní období)* | +22,0 % | 22,5 % | 0,98 | +4,5 % | 19,7 % | 0,23 |

Držení = 1× účet ve futures při startu období, bez nákladů.

### 1 mikro kontrakt (USD po nákladech)

Sharpe z denních USD × √252 s chybou podle Lo (2002); t je za celé období.

| Strategie · kontrakt | Období 1: součet | Sharpe | t | Období 2: součet | Sharpe | t |
|---|---|---|---|---|---|---|
| Grok · MNQ | +7 482 $ | 0,44 ± 0,23 | 1,92 | +24 470 $ | 0,63 ± 0,38 | 1,65 |
| Grok · MES | +4 592 $ | 0,30 ± 0,23 | 1,32 | +10 632 $ | 0,56 ± 0,38 | 1,46 |
| Gemini · MES | +3 349 $ | 0,26 ± 0,23 | 1,13 | +14 262 $ | 0,92 ± 0,38 | 2,41 |
| Gemini · MNQ | +7 241 $ | 0,49 ± 0,23 | 2,15 | +25 316 $ | 0,82 ± 0,38 | 2,16 |
| ChatGPT · MES | +685 $ | 0,54 ± 0,83 | 0,66 | +196 $ | 0,20 ± 1,01 | 0,20 |
| ChatGPT · MNQ | −759 $ | −0,28 ± 0,83 | −0,34 | −587 $ | −0,26 ± 1,01 | −0,26 |
| Claude · MES | −1 088 $ | −0,52 ± 0,83 | −0,63 | −1 379 $ | −1,20 ± 1,01 | −1,19 |
| Claude · MNQ | +1 882 $ | 0,52 ± 0,83 | 0,63 | −2 518 $ | −0,74 ± 1,01 | −0,73 |

U denních strategií roste součet v USD s cenou kontraktu, proto je druhé období v dolarech větší.

### Grok — tři klouzavé průměry

- V prvním období vydělá zhruba tolik co držení futures (NQ +4,8 % proti +4,2 %, ES +3,0 % proti
  +4,2 %), ve druhém méně (NQ +12,4 % proti +14,7 %, ES +6,7 % proti +10,4 %). Propad je menší
  o 40–64 %, takže Calmar je ve všech čtyřech případech vyšší než u držení.
- Platí za to v letech bez trendu, kdy cena průměry opakovaně kříží (2004–2007, 2011, 2015–2016).
- t denní řady 1 mikra je 1,3–1,9. Je to filtr rizika, ne doložená hrana.
- Financování: na cenové řadě bez odečtení mezer rollů vyjde NQ v období 2 +15,3 % ročně (Calmar 0,85)
  místo +12,4 %; futures tedy stály asi 2,9 % ročně (ES 1,7 %). V období 1 stály na NQ asi 0,5 %
  ročně a na ES naopak 0,9 % ročně přidaly (v letech 2009–2016 byly dividendy vyšší než sazby).
- Po letech (NQ): 2001 −2,4 · 2002 −15,6 · 2003 +25,1 · 2004 −0,7 · 2005 −6,5 · 2006 +2,3 · 2007 −2,3 ·
  2008 −11,0 · 2009 +34,3 · 2010 +4,9 · 2011 −5,8 · 2012 +6,5 · 2013 +30,5 · 2014 +10,6 · 2015 −1,0 ·
  2016 +0,2 · 2017 +27,3 · 2018 +1,5 · 2019 +11,4 · 2020 +31,2 · 2021 +19,5 · 2022 −12,1 · 2023 +26,3 ·
  2024 +11,7 · 2025 +14,5 · 2026 +0,4 % (rok 2020 a dál na novém účtu).

### Gemini — nákup slabého závěru

- Kladná v obou obdobích na obou instrumentech (stejně jako Grok) a jako jediná ve druhém období
  porazila držení futures výnosem i Calmarem (ES 0,59 proti 0,30; NQ 0,54 proti 0,41). Opraveno
  17. 12. 2026 v #2040: původní věta označila Gemini za jedinou kladnou v obou obdobích.
- Průměr obchodu po nákladech na 1 mikro: období 1 +0,99 b na ES (t 1,20) a +5,23 b na NQ (t 2,40);
  období 2 +11,19 b na ES (t 2,59) a +47,77 b na NQ (t 2,31). Obchodů 36–38 za rok, ziskových 60–67 %,
  obchod trvá v průměru 1,4 denního baru.
- Slabiny: na ES prodělávalo prvních šest let (2000–2005, účet z 10 000 $ na 5 900 $); rok 2022 −12,8 %
  (ES) a −24,0 % (NQ); s velikostí soutěže propad 31–42 %.
- Stop 2,5× ATR(20) měl ve druhém období medián 172 b na ES (861 $ na 1 MES) a 768 b na NQ (1 536 $ na
  1 MNQ).
- Po letech (ES): 2000 −11,7 · 2001 −18,9 · 2002 −14,8 · 2003 +23,2 · 2004 −6,8 · 2005 −14,6 ·
  2006 +6,8 · 2007 +30,9 · 2008 −3,6 · 2009 +1,2 · 2010 +11,4 · 2011 +4,7 · 2012 +17,7 · 2013 +24,1 ·
  2014 +22,5 · 2015 −14,7 · 2016 +26,1 · 2017 +17,1 · 2018 −10,1 · 2019 +4,4 · 2020 +50,6 · 2021 +16,8 ·
  2022 −12,8 · 2023 +23,8 · 2024 +39,6 · 2025 +14,2 · 2026 +8,5 % (rok 2020 a dál na novém účtu).

### ChatGPT — opening range breakout

- Období 1: ES +0,055 R na obchod (t 0,87, 82 obchodů), NQ +0,015 R (t 0,26). Období 2: ES 0,000 R
  (49 obchodů), NQ −0,001 R (58 obchodů). Mírně kladné první období na ES se nepotvrdilo.
- Stop přes celé pásmo: medián 34 b na ES a 188 b na NQ v období 1, 43 b a 273 b v období 2.
- Sedí to s #1901 (ORB 5 min na stejném okně: nic průkazného).

### Claude — obchody podle hodin

Průměr obchodu na 1 mikro před náklady → po nich:

| Obchod | ES období 1 | ES období 2 | NQ období 1 | NQ období 2 |
|---|---|---|---|---|
| `yen_buy` | +0,21 → −0,53 b | −0,85 → −1,60 b | +0,35 → −0,76 b | −7,79 → −8,90 b |
| `yen_short` | +0,70 → −0,04 b | −1,17 → −1,91 b | +2,50 → +1,39 b | −6,79 → −7,90 b |
| `euro_short` | +0,30 → −0,44 b | −0,22 → −0,97 b | +3,51 → +2,40 b | −1,21 → −2,32 b |

- Žádný řádek se průkazně neliší od nuly (největší |t| je 1,89) a ve druhém období je všech šest
  záporných už před náklady. Kladný účet NQ z období 1 (+14,7 % ročně) byl šum zesílený pákou 6–17×.
- Pojistka zafungovala podle pravidla: na ES vypnula `euro_short` po 500 signálech (poslední obchod
  7. 7. 2026) a tokijské obchody po 140 (poslední 5. 8. 2026), tedy až po necelých dvou letech.
- Žádný obchod ORB ani Clauda neměl uvnitř skok mezi minutami; prosincový roll (10. 12. 2026 16:01 ET)
  a vadná hodina barů 29. 11. 2026 (#1997) leží mimo časy obchodů.

### Proti číslům videa

Neviděné období soutěže, 1. 1. 2021 – 27. 11. 2026, původní trhy:

| | Ročně | Propad | Calmar | Na futures (období 2) |
|---|---|---|---|---|
| Claude (USDJPY, EURUSD) | +34,7 % | 22,7 % | 1,53 | ES −33,2 %, NQ −43,7 % ročně (rok 2026) |
| Grok (QQQ) | +13,2 % | 14,3 % | 0,92 | NQ +12,4 %, propad 18,0 %, Calmar 0,69 (2020–2026) |
| Gemini (S&P 500, Nikkei, zlato) | +43,9 % | 55,9 % | 0,79 | ES +18,8 %, propad 32,1 %, Calmar 0,59 (2020–2026) |
| S&P 500, držení | +11,9 % | 25,3 % | 0,47 | držení ES +10,4 %, propad 34,4 %, Calmar 0,30 (2020–2026) |
| ChatGPT (S&P 500, DAX) | +13,0 % | 38,8 % | 0,34 | ES −1,8 %, NQ −2,2 % ročně (rok 2026) |

Období se nekryjí a účty videa mají víc trhů, takže řádky nejsou totéž. Pořadí se na futures obrátilo:
vítěz videa je tady poslední a třetí je první.

## Závěr

1. **Práh ze zápisu nesplnila žádná z osmi buněk.** Nejblíž je Gemini na ES (t 2,41, první období
   kladné s t 1,13) a na NQ (t 2,16 a 2,15). Je to „naznačeno, nedoloženo“.
2. **Nákup slabého závěru není nová informace.** Stav IBS < 0,2 je součást nohy `a1`, která se od
   27. 11. 2026 měří dopředně v #1901. Tento běh ho ukazuje samotný a na 26 letech: funguje od roku
   2006, před ním na ES šest let prodělával.
3. **Tři klouzavé průměry jsou filtr rizika.** Výnos držení nepřekonají, propad zmenší o 40–64 %.
   Na futures je navíc stojí financování (v letech 2023–2025 kolem 3–5 % ceny ročně).
4. **ORB 30 min** je na ES i NQ za 2,4 roku kolem nuly, stejně jako ORB 5 min v #1901.
5. **Obchody podle hodin** na akciové futures přenést nejdou. Na ES a NQ v těch časech žádný tok
   není a zbývá náklad.
6. **Pro účet 5 000 $ a ADR-0038 se tak, jak jsou, nedá obchodovat žádná.** Stopy vycházejí na 170 až
   1 536 $ na 1 mikro místo 50 $, Grok drží 1 MNQ (asi 50 000 $ hodnoty) celé měsíce a Claude
   potřebuje páku 6–17×.

## Postup

1. ✅ Tento zápis, skript a testy do `main` (PR #2036), opravy po nezávislé kontrole před prvním během
   (PR #2037).
2. ✅ Test uříznutí a běh prvního období; výsledky v sub-issues #2031–#2034. Chyba implementace se
   v prvním období nenašla.
3. ✅ Otisk skriptu do #2029 (blob `8fabd77cc6d9b5e31cd480c6556fb2c3bc2e2c1f`), potom druhé období
   jedním během 17. 12. 2026.
4. ✅ Souhrnná zpráva s metrikami (#2035) doplněním tohoto dokumentu.
