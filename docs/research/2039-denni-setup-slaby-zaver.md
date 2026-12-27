# Denní setup „Slabý závěr“ v1: definice nad vlastními bary, metriky a meze verdiktu (#2039)

> Zápis předem (#2045), 18. 12. 2026. Pravidlo se měřilo na denní řadě Yahoo do 25. 11. 2026 (#2029,
> zpráva #2040). Tady je jeho přepis nad minutovými bary aplikace: co přesně engine počítá, čím se měří
> a podle čeho se po čase řekne, jestli pravidlo drží. Kde a jak denní setup v aplikaci žije, říká
> ADR-0064 (přijato 19. 12. 2026). Zápis odpovídá variantám, které vlastník zvolil 17. až
> 23. 12. 2026.
> Z dat po 25. 11. 2026 se do sloučení tohoto zápisu nepočítá žádný stav ani výsledek pravidla.
> **Podle tohoto pravidla se neobchoduje:** stop je mimo rozpočet ADR-0038, setup je jen měřený.

## Shrnutí

- **Pravidlo:** po obchodním dni, který zavřel ve spodní pětině svého rozpětí (IBS < 0,2), nákup
  1 mikra na open dalšího baru. Výstup na open po dni s IBS > 0,5, nejpozději po dvou dnech.
  Stop 2,5× denní ATR(20) pod závěrem dne signálu.
- **Vstup** je jen na první minutě dalšího baru podle rozvrhu a jen když byl den signálu uzavřen
  před ní. Jinak je signál neprovedený a později se nevstupuje.
- **Denní bar** se skládá z minut aplikace: open, maximum a minimum z celé seance Globexu, závěr
  z poslední minuty před settle. Na datech do 25. 11. 2026 dává tato stavba stejný stav IBS < 0,2 jako
  měřená řada v 97,8 % seancí (ES) a 98,8 % (NQ).
- **Měří se** od 27. 11. 2026, pro ES (MES) a NQ (MNQ) zvlášť, v USD na 1 mikro po nákladech
  (dnes MES 3,72 $, MNQ 2,22 $ za obchod).
- **Kontrolní body:** 60 a 126 seancí jen na kolaps, verdikt poprvé po 252 seancích (29. 11. 2027).
  Meze jsou spočítané předem z chyby Sharpe.
- **Co rok umí:** při Sharpe 0,92 z měření (MES, 2020–2026) doloží rok kladnou hranu jen ve 23 %
  případů. Dopředný záznam je nová řada, ne pokračování backtestu.

## Označení

- Setup `slaby_zaver`, varianta `v1`, **verze definice 1**. Změna čehokoli v tomto zápisu je nová verze
  definice s vlastní řadou od svého začátku (ADR-0064 bod 7). Před prvním výpočtem byl zápis dvakrát
  upraven podle voleb vlastníka a jednou upřesněn:
  - 20. 12. 2026 oddíl Ceny přes roll (kroky 3 a 4) a s ním příznak „neúplný“, pravidlo stopu
    a Výhrady k datům;
  - 25. 12. 2026 vstup (#2094, volby z 22. a 23. 12. 2026): jen na první minutě dalšího baru podle
    rozvrhu a jen při včasném rozhodnutí, neprovedený signál se třemi důvody a záznam neuzavřeného
    dne. Upravené oddíly: Data (Další bar), Pravidlo, Co se ukládá a počítá, Začátek měření, Čím
    se v1 liší od měření, Test shody a Výhrady k datům;
  - 26. 12. 2026 jen upřesnění oddílu Co se ukládá a počítá (#2055): USD a R se k obchodu
    neukládají, počítají se při čtení. Pravidlo se nemění.

  Z dat po 25. 11. 2026 se do té doby nic nepočítalo, proto je to stále verze 1.
- Instrumenty: ES (obchod 1 MES, 5 $ za bod) a NQ (1 MNQ, 2 $ za bod), každý zvlášť.
- Časy jsou v ET. Obchodování seance končí v 17:00 ET = 23:00 SEČ, další začíná v 18:00 ET = 0:00 SEČ
  (v týdnech, kdy mají USA letní čas a Evropa ne, o hodinu dřív).
- „Obchodní den“ je den s `compute/settle.is_trading_session`. Jiný test obchodního dne se nepoužívá.

## Data

### Bar obchodního dne

Bar obchodního dne D tvoří všechny uložené minuty z `data/derived/{symbol}/bars` s
`začátek(D) ≤ ts_min < konec(D)`:

```
konec(D)   = konec obchodování dne D        17:00 ET, zkrácená seance 13:15 ET
začátek(D) = session_bounds(D)[0]            18:00 ET předchozího dne
           = session_bounds(S)[0]            když těsně před D leží sváteční dny pondělí až čtvrtek;
                                             S je první z nich
```

| Pole | Hodnota |
|---|---|
| open `O` | open první uložené minuty baru |
| maximum `H`, minimum `L` | největší high a nejmenší low ze všech minut baru |
| závěr `C` | close poslední minuty s `ts_min < settle_ts(D)` (16:00 ET, zkrácená seance 13:00 ET) |

- Minuta se štítkem `ts_min` pokrývá `[ts_min, ts_min + 1 min)`, takže poslední minuta před settle
  končí přesně v settle.
- Do baru patří i hodina po settle. Minuty uložené v denní pauze (17:00 až 18:00 ET) do baru
  nepatří.
- **Sváteční seance Globexu** v pondělí až čtvrtek patří k baru následujícího obchodního dne, jako
  v měřené řadě. Sváteční seance před víkendem (svátek v pátek) nepatří do žádného baru (ADR-0064
  bod 4).
- Zkrácená seance je obchodní den; obchoduje se do 13:15 ET a závěr je před settle ve 13:00 ET.
- Bar se skládá nejdřív 15 minut po konci obchodování dne D (17:15 ET, zkrácená seance 13:30 ET)
  a čte jen minuty baru D.
- Den bez jediné minuty před settle bar nemá a zapíše se jako mezera dat. Den, kterému chybí první
  minuta vlastní seance (18:00 ET předchozího dne) nebo poslední minuta před settle, bar má a nese
  příznak „neúplný“. Stejný příznak nese bar po svátku, ve kterém chybí minuty sváteční seance,
  ačkoli Globex podle rozvrhu obchodoval (`is_globex_closed_holiday` je nepravda), a bar, ze kterého
  se vyřadily minuty jiného kontraktu (oddíl Ceny přes roll, krok 4). Den, kterému po vyřazení
  nezbyla žádná minuta před settle, bar nemá.

**Další bar** po dni D je bar nejbližšího dalšího obchodního dne D⁺. Platí
`začátek(D⁺) ≥ konec(D)`, takže rozhodnutí o dni D nikdy nečte minutu, na které se plní. Plnění
rozlišuje dvě minuty:

- **První uložená minuta dalšího baru** je první uložená minuta s `ts_min ≥ začátek(D⁺)`. Plní se
  na ní výstup pravidlem a časem.
- **Vstupní minuta** je první minuta dalšího baru podle rozvrhu: první minuta s
  `ts_min ≥ začátek(D⁺)`, ve které je trh podle `compute/marketclock.is_market_closed` otevřený.
  Vstup se plní jen na ní (oddíl Pravidlo). Původ minuty nerozhoduje: platí minuta změřená živě
  i doplněná zpětně.

| Den D | Další bar začíná | Vstupní minuta |
|---|---|---|
| běžný den | týž večer v 18:00 ET | začátek baru |
| pátek | v neděli v 18:00 ET | začátek baru |
| den před svátkem v úterý až čtvrtek | týž večer v 18:00 ET (open sváteční seance) | začátek baru |
| pátek před svátkem v pondělí | v neděli v 18:00 ET (open sváteční seance) | začátek baru |
| čtvrtek před svátkem v pátek | v neděli v 18:00 ET (sváteční seance se přeskočí) | začátek baru |
| den před Vánocemi nebo Novým rokem v pondělí až čtvrtek | večer před svátkem v 18:00 ET (před pondělím v neděli) | 18:00 ET svátku: do té doby Globex neobchoduje |

Rozvrh je odhad (`compute/marketclock.py`): mimořádné zavření burzy nezná. Vstupní minuta, která
podle rozvrhu být má a uložená není, je chybějící vstupní minuta (oddíl Pravidlo).

### Ceny přes roll

Bary nenesou kontrakt. Přepnutí kontraktu zjišťuje engine sám a hranici s mezerou měří z minutové
historie obou kontraktů v IBKR (1 min, `TRADES`; ADR-0064 bod 5). Postup pro jedno přepnutí ze
starého kontraktu na nový:

1. **Co se ověřuje.** Od zjištění přepnutí každý obchodní den, který ještě nemá bar, a to před
   použitím jeho minut. Minuty mimo bary (denní pauza, sváteční seance před víkendem) se ověřují
   s nejbližším dalším obchodním dnem. Ověřování končí prvním obchodním dnem, který skončil po
   zjištění a ve kterém nebo před kterým leží hranice.
2. **Přiřazení minuty.** Uložená minuta sedí na kontrakt, když jeho historie má pro tutéž minutu
   bar a `|close uložené − close z historie| / close z historie ≤ 0,003`. Barem historie je každý
   bar, který IBKR vrátí, i bez obchodu (nulový objem, poslední cena). Sedí-li minuta na oba
   kontrakty, patří tomu s bližším close; při stejné vzdálenosti se nepřiřazuje. Nesedí-li na
   žádný a aspoň jedna historie pro ni bar nemá, nepřiřazuje se. Nepřiřazená minuta se používá dál
   a v ověření nehraje roli.
3. **Hranice rollu.** Po skončení každého ověřovaného dne se mezi přiřazenými minutami všech
   ověřovaných dnů až po ten den (i těch, které při tomto ověřování už bar dostaly) hledá dělení
   v čase, při kterém je nejméně minut na špatné straně:
   minut přiřazených novému kontraktu před ním a minut přiřazených starému kontraktu od něj dál.
   Při shodě počtu platí nejdřívější dělení. Hranice je první přiřazená minuta za dělením; je vždy
   na novém kontraktu. Když za dělením žádná přiřazená minuta není, hranice ještě nenastala
   a ověřuje se i další den. Do konce ověřování je hranice prozatímní a s dalším dnem se může
   posunout. Zpětný dopočet postupuje stejně, den po dni.
4. **Vyřazené minuty.** Minuta na špatné straně dělení (i ve dni, kdy hranice ještě nenastala)
   a minuta, která nesedí na žádný kontrakt, ačkoli obě historie pro ni bar mají, se nepoužije.
   V celém tomto zápisu se bere, jako by uložená nebyla: nevstupuje do baru, neplní se na ní vstup
   ani výstup a netestuje se na ní stop. „První uložená minuta“ a „poslední minuta před settle“
   znamenají první a poslední nevyřazenou. Bar, ze kterého se vyřazovalo, nese počet vyřazených
   minut a příznak „neúplný“; vyřazená minuta mimo bary se počítá k baru nejbližšího dalšího
   obchodního dne. Záznam běží dál.
5. **Mezera rollu** je medián rozdílů `close nového − close starého kontraktu` přes posledních 60
   minut před hranicí, ve kterých mají oba kontrakty bar s nenulovým objemem. Hledá se nejvýš
   96 hodin před hranicí; najde-li se jich méně než 60, berou se všechny, a méně než 5 znamená,
   že mezeru změřit nejde a záznam symbolu stojí. Nezaokrouhluje se.
6. **Čekání.** Dokud IBKR historii nevydá, dny se nevyhodnocují a engine to zkouší znovu. Od
   zjištění do konce ověřování se den vyhodnocuje až po svém skončení, i stop otevřeného obchodu.

Kroky 3 a 4 jsou ve znění volby vlastníka z 20. 12. 2026 (ADR-0064 bod 5): minuty jiného kontraktu
záznam nezastaví, jen se nepoužijí. Záznam symbolu stojí jen tehdy, když nejde změřit mezera (krok 5)
nebo když engine sleduje starší kontrakt než poslední zapsaný.

Známé omezení: pravidlo rozhoduje počtem minut a den po dni. Když za souvislým blokem minut jiného
kontraktu přibylo do konce vyhodnocovaného dne méně minut starého kontraktu, než má blok (dva celé
cizí dny před dny starého kontraktu, nebo cizí hodina ve dni s výpadkem, po které zbylo jen 40
vlastních minut), posadí prozatímní hranici na začátek bloku a vyřadí platné minuty za ním; den,
kterému tak nezbude minuta před settle, bar nemá. U prvního výpočtu to nenastane: jediný cizí blok
je hodina z #1997 a za ní je celý den starého kontraktu. Každý bar s vyřazenými minutami je
výhrada.

Pro každý čas `t`:

```
G(t)  = součet mezer všech hranic s časem ≤ t
P′(t) = P(t) − G(t)          („upravená cena“)
```

Všechno, co srovnává ceny z různých časů (denní bar, ATR, stop, výsledek obchodu), se počítá
v upravených cenách. Bar se skládá z upravených minut. Skutečná cena stopu v běžícím kontraktu je
`stop′ + G(teď)`.

Řada čte jedno přepnutí z doby před nasazením: 10. 12. 2026 z prosincového na březnový kontrakt.
Jeho hranici a mezeru změří první běh enginu stejným postupem. Deklarace výzkumné linie (#1913)
k němu dává pro kontrolu hranici ES 2026-12-10T21:01 UTC a NQ 2026-12-10T21:02 UTC a odhad mezery
ze sousedních minut +63,50 b a +276,75 b. Mezi začátkem historie pro ATR (29. 10. 2026) a touto
hranicí jiný roll není.

Zpětný dopočet skládá dny z uložených minut den po dni, stejným postupem jako naživo.

## Pravidlo

Značení: `D` je obchodní den s barem, `D−1` předchozí takový den.

```
IBS(D) = (C′ − L′) / (H′ − L′)
TR(D)  = max(H′(D), C′(D−1)) − min(L′(D), C′(D−1))
ATR(D) = prostý průměr TR posledních 20 dnů s barem včetně D      (potřebuje 21 barů)
```

**Rozhodnutí o dni D**, v tomto pořadí:

1. Den bez baru nebo s `H′ = L′`: žádné rozhodnutí, ani výstup. Den s barem se do doby držení
   počítá, den bez baru ne.
2. **Obchod je otevřený:** je-li `IBS(D) > 0,5`, obchod se zavře s důvodem „pravidlo“. Jinak, je-li
   D aspoň druhý den s barem od dne vstupu včetně, zavře se s důvodem „čas“. Zavírá se na open první
   uložené minuty dalšího baru, i doplněné zpětně. Nový signál v tomto kroku nevzniká, ani když se
   obchod zavírá.
3. **Bez pozice a bez čekajícího signálu:** je-li `IBS(D) < 0,2`, existuje 21 barů a `ATR(D) > 0`,
   vzniká signál se stopem `stop′ = C′(D) − 2,5 × ATR(D)`. Signál nevznikne, kdyby
   `C(D) − 2,5 × ATR(D) ≤ 0`.

**Uzavření dne:** den D uzavírá úloha (ADR-0064 bod 9): složí jeho bar, rozhodne a zapíše, nejdřív
15 minut po konci obchodování. **Čas uzavření dne** je čas, kdy rozhodnutí spočítala. Dny, které
skončily před prvním během úlohy (od 27. 11. 2026 do nasazení), uzavírá zpětný dopočet a čas
uzavření nemají: kdy by je úloha uzavřela, ověřit nejde. Po prvním běhu se každý den uzavírá se
skutečným časem, i po výpadku úlohy.

**Vstup:** open vstupní minuty `m` (první minuta dalšího baru podle rozvrhu, oddíl Data), nikdy
pozdější minuty. Signál vstoupí, když platí všechno:

1. den signálu byl uzavřen před vstupní minutou (`čas uzavření < ts_min(m)`), nebo čas uzavření
   nemá (zpětný dopočet);
2. minuta `m` je při uzavření dne vstupu uložená a není vyřazená (oddíl Ceny přes roll, krok 4);
   smí být doplněná zpětně;
3. `open′(m) > stop′`.

Jinak obchod nevznikne a signál se zapíše jako **neprovedený** s důvodem:

| Důvod | Kdy | Zapíše se |
|---|---|---|
| pozdní rozhodnutí | den signálu byl uzavřen ve vstupní minutě nebo po ní | při uzavření dne signálu |
| vstupní minuta chybí | minuta `m` při uzavření dne vstupu uložená není nebo je vyřazená | při uzavření dne vstupu |
| open na stopu nebo pod ním | `open′(m) ≤ stop′` | na minutě `m` |

Den vstupu je obchodní den, do jehož baru minuta `m` patří. Neprovedený signál se už nevezme, ani
na pozdější minutě, ani po doplnění barů. Další signál neblokuje: rozhodnutí o dni vstupu ho už
jako čekající nevidí.

Podmínka včasného rozhodnutí platí jen pro vstup. Výstup pravidlem a časem se zapíše, i když úloha
den uzavřela později; stop je známý od vstupu.

**Stop:** každá uložená minuta od `m` včetně, v pořadí času, dokud je obchod otevřený: je-li
`low′ ≤ stop′`, obchod končí za `min(stop′, open′)` té minuty. Platí pro všechny uložené minuty, tedy
i pro hodinu po settle, minuty v pauze, první minutu po pauze a po víkendu a pro sváteční seanci,
včetně té, která do žádného baru nepatří. Výjimkou je minuta vyřazená při ověření rollu (oddíl Ceny
přes roll, krok 4): bere se, jako by uložená nebyla.

**Pořadí na jedné minutě:** výstup pravidlem nebo časem na open → vstup na open → test stopu minimem
minuty. Výstup pravidlem nebo časem má před stopem na témže open přednost; cena je stejná.

**Neuzavřený den:** dokud den není uzavřený, počítají se jeho řádky z minut uložených v tu chvíli,
pokaždé znovu od stavu po uzavření předchozího dne. Vstup, stop i výstup se tak může objevit až po
doplnění barů. Uzavřením dne vzniká záznam z minut uložených v tu chvíli a později se nemění; co
se doplní až potom, ohlásí kontrola před kontrolním bodem (oddíl Výhrady k datům).

**Roll uvnitř obchodu:** obchod otevřený před hranicí, který končí na minutě hranice nebo později,
platí jeden náklad navíc. Stop se v upravených cenách nemění.

**Výsledek obchodu** (hodnota bodu `b` = 5 $ MES, 2 $ MNQ; `n` = náklad obchodu; `r` = počet rollů
uvnitř obchodu):

```
USD = (výstup′ − vstup′) × b − n × (1 + r)
R   = USD / ((vstup′ − stop′) × b)
```

- Náklad `n` počítá `setup_summary.round_trip_cost_usd` se skluzem na stranu a s poplatkem mikra
  z verze parametrů platné v čase vstupu (ADR-0033). Dnes je to 3,72 $ MES a 2,22 $ MNQ, stejně
  jako v měření. Uloží se k obchodu a později se nepřepisuje.
- Ceny se nezaokrouhlují na tick (stop ani plnění na stopu), stejně jako v měření.

## Co se ukládá a počítá

- **Řádek obchodu:** den signálu a čas jeho uzavření, IBS a ATR signálu, stop, čas a cena vstupu,
  čas a cena výstupu, důvod (stop, pravidlo, čas), mezery rollů uvnitř obchodu, náklad, USD, R
  a čas výpočtu. USD a R se neukládají: počítají se při čtení z uložených polí vzorci z oddílu
  Pravidlo (ADR-0064 bod 7).
- **Neprovedený signál** se zapíše s důvodem (pozdní rozhodnutí, vstupní minuta chybí, open na
  stopu nebo pod ním), se vstupní minutou a s časem uzavření dne signálu, ale není to obchod: do
  počtu, úspěšnosti, ΣR, USD ani do denní řady nevstupuje. Karta ukazuje jejich počet zvlášť.
- **Čas uzavření dne** rozhoduje o vstupu (oddíl Pravidlo). U dnů ze zpětného dopočtu před prvním
  během úlohy chybí. Výsledek proto nejde znovu odvodit jen z minut: zdrojem je uložený záznam.
- **Denní řada** hodnoty 1 mikra `x(D)` pro každý obchodní den od 27. 11. 2026 podle kalendáře,
  i když v něm není pozice (pak 0 $):

```
V(D) = součet USD obchodů uzavřených do konce dne D
       + u otevřeného obchodu (C′(D) − vstup′) × b − n × (1 + r dosud)
x(D) = V(D) − V(předchozí obchodní den),   před začátkem V = 0
```

  Náklad se strhává v den vstupu. Vstup, výstup i stop patří obchodnímu dni, do jehož baru jejich
  minuta patří; minuta mimo bary (sváteční seance před víkendem) nejbližšímu dalšímu obchodnímu dni.
  Den bez baru oceňuje otevřený obchod posledním známým závěrem.
- **Metriky karty** (varianta × instrument): počet obchodů, podíl ziskových (USD > 0), ΣR a průměr R,
  Σ USD, největší propad denní řady (vrchol se počítá od nuly), nejhorší den, Sharpe a jeho chyba, t.

```
Sharpe = průměr(x) / směrodatná odchylka(x, ddof=1) × √252
chyba  = √((1 + Sharpe² / 504) × 252 / n)          (Lo 2002, n = počet dnů řady)
t      = Sharpe × √(n / 252)
```

- **Měřítko držení:** 1 mikro koupené na open první minuty baru 27. 11. 2026 a držené bez nákladů,
  oceněné závěrem každého dne v upravených cenách. Je to popis, ne kritérium.
- Sharpe denního setupu nejde srovnat se Sharpe setupů z ADR-0030 (ten vynechává seance bez
  uzavřeného obchodu).

## Začátek měření a kontrolní body

- První den s rozhodnutím je **27. 11. 2026** (zkrácená seance po Dni díkůvzdání). Jeho bar začíná
  sváteční seancí 26. 11. (středa 25. 11. v 18:00 ET). Řada začíná bez pozice. Bary 29. 10. až
  25. 11. 2026 slouží jen jako historie ATR.
- První možný vstup je open baru 30. 11. 2026 (vstupní minuta v neděli 29. 11. v 18:00 ET =
  23:00 UTC). Bez opravy partic z #1997 je ta minuta vyřazená: případný signál z 27. 11. 2026 je
  pak neprovedený a první možný vstup je vstupní minuta v pondělí 30. 11. v 18:00 ET (oddíl
  Výhrady k datům).
- Počítají se obchodní dny podle kalendáře: včetně zkrácených seancí a dnů, kde by bary chyběly.
  Závazné je datum bodu.

| Kontrolní bod | Seancí | Co se vyhodnotí |
|---|---|---|
| 24. 2. 2027 | 60 | jen kolaps |
| 28. 5. 2027 | 126 | jen kolaps |
| **29. 11. 2027** | 252 | **verdikt** |
| 28. 11. 2028, 29. 11. 2029 | 504, 756 | verdikt, pokud po předchozím bodě zůstal otevřený |

Stejný začátek a stejná data bodů má dopředné měření #1901.

## Meze verdiktu

Kritéria se počítají z denní řady každé řady zvlášť (v1 × MES, v1 × MNQ). „Doloženo“ a „zamítnuto“
jsou jednostranné testy na 95 %; kolaps má přísnější mez t < −1,96 (jednostranně 97,5 %), stejnou
jako v #1901:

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

Zvažované podoby verdiktu (vlastník 19. 12. 2026 zvolil A):

| Varianta | + | − |
|---|---|---|
| **A tři stavy: doloženo, zamítnuto proti měření, otevřené (zvoleno 19. 12., zapsáno výše)** | pravidlo bez hrany jde zamítnout (po roce ve 23 % případů, po třech letech ve 48 %) | „zamítnuto“ stojí na jednom čísle z měření (Sharpe let 2020–2026) |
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
- Tři pravidla v2 (volba D z 19. 12. 2026) mají vlastní zápis před svým prvním výpočtem (fáze
  4b v #2039): `docs/research/2039-denni-setup-slaby-zaver-v2.md`. Rozdíl v2 proti v1 se za rok
  průkazně neukáže a bude jen popisný.

## Čím se v1 liší od měření

| Věc | Měření #2029 | v1 v aplikaci | Proč |
|---|---|---|---|
| Bar | denní řada Yahoo (seance Globexu, závěr = vypořádací cena) | minuty aplikace: maximum a minimum z celé seance, závěr před settle | jiný zdroj; shoda stavu IBS < 0,2 je 97,8 % (ES) a 98,8 % (NQ), IBS > 0,5 98,6 % a 98,8 % |
| Stop | proti rozpětí denního baru | proti každé minutě | přesnější čas; mezera mezi minutami se plní na open minuty |
| Sváteční seance v pondělí až čtvrtek | součást baru dalšího obchodního dne | stejně | — |
| Sváteční seance před víkendem | v řadě není, stop se v ní netestuje | bar nemá, stop se testuje | skutečný stop by platil (ADR-0064 bod 4) |
| Mezera rollu | odhad z báze proti indexu | medián rozdílu close obou kontraktů ve stejných minutách (60 minut před hranicí, historie IBKR) | aplikace index nemá, má historii obou kontraktů; mezera je měření, ne odhad |
| Vstup na open pod stopem | u příkazu se zastropovanou velikostí obchod vznikl a hned skončil (výsledek = −náklad) | obchod nevznikne | jedno chování pro všechny signály; rozdíl je nejvýš náklad jednoho obchodu |
| Kdy signál vstoupí | vždy na open dalšího denního baru | jen na první minutě dalšího baru podle rozvrhu a jen když byl den signálu uzavřen před ní; jinak je signál neprovedený | obchod, do kterého v minutě vstupu nešlo vstoupit, se nebere, ani později (volby vlastníka z 22. a 23. 12. 2026); denní řada měření výpadek aplikace ani chybějící minutu nezná |
| Náklad | pevně 0,744 b (ES) a 1,11 b (NQ) | z parametrů platných v čase vstupu, dnes stejná čísla | jeden zdroj poplatku v aplikaci |
| Velikost | účet soutěže a pohled 1 mikro | jen 1 mikro | účet soutěže je mimo ADR-0038 |

Dopředný záznam je proto nová řada. S měřením ho spojuje pravidlo, ne data.

Oprava zápisu #2029: věta „sváteční seance Globexu v řadě nejsou“ neplatila. Audit
(`scripts/audit_session_bar_2045.py`) ukázal, že po svátku v pondělí až čtvrtek začíná bar měřené
řady openem sváteční seance (15 ze 16 případů do 25. 11. 2026 sedí na pravidlo „k dalšímu obchodnímu
dni, když mezi nimi není víkend“). Výsledky měření se tím nemění, jen jejich popis.

## Test shody se zmrazeným skriptem

Čisté funkce v1 (fáze 2) musí na stejných denních barech dát stejné obchody jako třída `Gemini`
a simulátor ve zmrazeném `scripts/measure_ai_contest_2029.py` (blob `8fabd77c`) s pevnou velikostí
1 jednotky. Test:

- vstupem je jedna řada denních barů se sloupcem součtu mezer rollů; funkce v1 dostanou tutéž řadu
  a jako cestu ceny uvnitř dne jeden denní bar (open, maximum, minimum, závěr), uložený jako jedna
  minuta na první minutě baru podle rozvrhu. Dny se uzavírají bez času uzavření (zpětný dopočet),
  takže žádný signál není neprovedený pro pozdní rozhodnutí ani pro chybějící vstupní minutu;
- řada je syntetická s pevným semenem, aspoň 2 000 barů, a obsahuje: roll s mezerou uvnitř obchodu,
  open pod stopem během obchodu, open pod stopem na vstupu, bar bez rozpětí, výstup pravidlem
  i časem, signál hned po stopu. Upravený stop musí zůstat kladný (zmrazený simulátor jinak skončí
  chybou);
- porovnává se u každého obchodu bar a cena vstupu, stop, bar a cena výstupu, důvod, počet rollů
  a náklad, a k tomu denní řada hodnoty; shoda na 1e-9. Důvody „pravidlo“ a „čas“ odpovídají
  jednomu důvodu zmrazeného skriptu (výstup strategie);
- jediný povolený rozdíl je řádek „Vstup na open pod stopem“ z tabulky výše: obchody zmrazeného
  skriptu se vstupem na stopu nebo pod ním a výstupem na témže baru se z porovnání vyjmou a jejich
  počet test ověří zvlášť. Denní řada se porovnává po vrácení nákladu těchto obchodů.

Druhý test staví denní bar z minut (oddíl Data) a ověřuje bod v minulosti: rozhodnutí o dni D se
nezmění, když se přidají minuty od `konec(D)` dál.

## Výhrady k datům

- **Hodina z #1997:** partice `2026-11-29` (ES i NQ) nesou v první hodině seance 30. 11. 2026 bary
  březnového kontraktu (#1997). Je to minuta prvního možného vstupu. Oprava partic před prvním
  výpočtem je doporučená (zápis do dat produkce, jen se svolením vlastníka; dnešní
  `scripts/backfill_bars.py` ji neumí, den bez měřených minut odmítne). Bez opravy se hodina
  vyřadí: bar 30. 11. 2026 začne minutou 00:00 UTC a nese příznak „neúplný“. Případný signál
  z 27. 11. 2026 je pak neprovedený, protože jeho vstupní minuta (29. 11. 2026 ve 23:00 UTC) je
  vyřazená a na pozdější minutě se nevstupuje.
- **Minuty doplněné zpětně** (`ibkr_hist`, `tasty_candle`) se berou stejně jako minuty změřené
  živě: platí z nich vstup, stop i výstup. Jestli má doplněná minuta stejný open jako živě
  změřená, z dat neplyne: partice drží každou minutu jen jednou a srovnání chybí.
- Před každým kontrolním bodem se nad obdobím pustí `scripts/scan_bar_jumps.py`. Nález třídy „špatný
  kontrakt“ nebo „díra v datech“, neúplný bar a rozdíl mezi uloženým denním barem a barem složeným
  z dnešních minut jsou výhrady; každá dostane v #2039 příčinu.
- Přepnutí kontraktu, hranici a mezeru rollu zapisuje engine sám (ADR-0064 bod 5); žádná deklarace
  se nedělá. Minuty jiného kontraktu se nepoužijí a bar nese příznak s jejich počtem. Každý takový
  bar je výhrada a dostane v #2039 příčinu.
- Závazný je záznam produkce (do migrace #1809 PC). Hranice rollu i výhrady patří k jejím barům;
  každý stroj je měří nad vlastními bary.

## Co se nesmí

- Počítat stav nebo výsledek pravidla z dat po 25. 11. 2026 dřív, než je tento zápis v `main`.
- Měnit pravidlo podle dopředných výsledků. Úprava je nová verze definice s vlastní řadou.
- Počítat výnos podmíněný rysem positioningu dřív, než jsou tři pravidla v2 zapsaná v `main`.
- Měnit zmrazený skript `scripts/measure_ai_contest_2029.py`.

## Reprodukce

Audit stavby baru (jen čte, seance 29. 7. 2024 až 25. 11. 2026; `<ext>` = složka `dl_ext/` z archivu
laboratoře #1901, mimo repo):

```
uv run python scripts/audit_session_bar_2045.py --daily-dir <ext>
```

Stavba `hybrid` se svátky `bez_vikendu` ve výstupu je bar z oddílu Data. Meze verdiktu jsou řešení
nerovností z oddílu Meze verdiktu s touto chybou:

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
- Kontrolní body: `docs/research/1901-dopredne-mereni-noh.md`.
