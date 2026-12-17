# Čtyři strategie ze soutěže AI modelů na futures ES a NQ: zápis převodu před prvním během (#2029)

> Zadání vlastníka 17. 12. 2026 (#2029): rozebrat čtyři strategie z veřejného repozitáře
> <https://github.com/Revelio-Trading/ai-trading-contest> (commit `bdf40d9` z 6. 12. 2026, licence MIT;
> video <https://www.youtube.com/watch?v=uJOXkz3qgw8>) a změřit je na datech futures, na kterých se
> v aplikaci cvičně obchoduje: nejdřív na starším období, potom na novějším.
> Tento dokument je zápis převodu na futures. Vznikl dřív, než byl na ES nebo NQ spočítán jediný výsledek
> kterékoli ze čtyř strategií; čas sloučení je v historii gitu. Co bylo vidět dřív, je v oddíle
> „Co už bylo vidět“. Výsledky doplní pozdější PR, text převodu se potom nemění.
> Doplněno 17. 12. 2026 ještě před prvním během: opravy po nezávislé kontrole přepisu proti originálu
> (oddíl „Kontroly“, odrážka o ověřovateli). Do té chvíle nebyl spočítán žádný výsledek na ES ani NQ.
> Kód repozitáře se nepřebírá ani nespouští. Pravidla jsou přepsaná vlastním skriptem
> `scripts/measure_ai_contest_2029.py`.
> **Podle těchto pravidel se neobchoduje a měření nezasahuje do enginu.**

## Shrnutí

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

## Postup

1. Tento zápis, skript a testy do `main`.
2. Test uříznutí a běh prvního období; výsledky do sub-issues #2031–#2034. Chyba implementace nalezená
   v prvním období se opraví samostatným PR s popisem; převod se nemění.
3. Otisk skriptu (git blob) do #2029, potom druhé období jedním během.
4. Souhrnná zpráva s metrikami (#2035) doplněním tohoto dokumentu.
