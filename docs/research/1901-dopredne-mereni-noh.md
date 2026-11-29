# Dopředné měření nohou a vyvážené knihy: předregistrace k cíli Sharpe > 2 (#1901)

> Rozhodnutí vlastníka 28. 11. 2026: z variant v `1901-portfolio-sharpe2-holdout.md` **B** (dopředné měření bez
> obchodování a bez zásahu do enginu) a k tomu **C** (nová hypotéza nad opčním positioningem, zadání #1909).
> Cíl zůstává: strategie se Sharpe > 2. Tady je předregistrace B: co se měří, čím a podle čeho se rozhodne.
> Zapsáno 29. 11. 2026, před první dopřednou událostí. Data do 25. 11. 2026 jsou spotřebovaná a nic se na nich
> neladí; první dopředná seance (27. 11. 2026, zkrácená) proběhla bez jediné události a všechny řady v ní mají 0 $.
> Jednotky jako v předchozích dokumentech: čisté USD po nákladech (MNQ 1,11 b = 2,22 $, MES 0,744 b = 3,72 $
> za round-trip), denní řada přes všechny obchodní dny včetně nul, Sharpe = Ø / σ × √252.
> **Podle těchto pravidel se neobchoduje.**

## Shrnutí

- Měří se tři nohy a tři knihy skriptem `scripts/measure_portfolio_legs_1901.py`. Skript jen čte minutové bary
  a kalendář událostí a po sloučení do `main` se nemění.
- **Hlavní test cíle je vyvážená kniha `K3v`** = 2× `a1_ES` + 5× `fomc_night_NQ` + 1× `s1_NQ`. Na datech do
  25. 11. 2026 má Sharpe **2,37** (discovery 2,03, holdout 2,85). To je výchozí popis, ne důkaz: nohy, váhy
  i kniha byly vybrány až po pohledu na tatáž data.
- První závazný verdikt padne po 252 dopředných seancích (**29. 11. 2027**), další po 504 a 756. Po 60
  (24. 2. 2027) a 126 seancích (28. 5. 2027) se kontroluje jen kolaps.
- Rok měření Sharpe > 2 **doložit neumí**, ledaže vyjde nad 3,67. Umí cíl zamítnout (pod 0,35) nebo doložit
  kladnou hranu (nad 1,65). Nejpravděpodobnější výsledek po roce je „cíl otevřený“ (74–90 % při skutečném
  Sharpe 1 až 3). Důkaz Sharpe > 2 chce roky, nebo víc nezávislých nohou — proto varianta C.

## Co se měří

| Řada | Složení | Role |
|---|---|---|
| `a1_ES` | 1 MES, swing po slabém závěru: long, když platí aspoň 2 ze 4 stavů (IBS, RSI2, 3× RSI, pondělí); příkazy v 16:00 ET; bez stopu | noha, popisně |
| `fomc_night_NQ` | 1 MNQ, long od 16:00 ET posledního dne před FOMC do 9:30 ET dne FOMC; bez stopu | noha, popisně |
| `s1_NQ` | 1 MNQ, momentum z pásma šumu s tvrdým stopem 50 b — funkce `s1` zmrazeného skriptu z `1901-kandidati-mnq-mes.md` | noha, popisně |
| `K2` | `a1_ES` + `fomc_night_NQ` (dvojice složená až po holdoutu) | vedlejší |
| `K3` | `K2` + `s1_NQ`, 1 mikro na nohu | vedlejší |
| `K3v` | 2× `a1_ES` + 5× `fomc_night_NQ` + 1× `s1_NQ` | **hlavní test cíle Sharpe > 2** |

Závazné znění pravidel nohou, mřížky seance a zacházení s rolly je v docstringu skriptu. Dopředné měření S1
v R podle `1901-kandidati-mnq-mes.md` (zmrazený skript s `--from 2026-11-27`, kontrola 26. 2. 2027) platí
dál beze změny; tady je táž noha v denních USD jako součást knihy. Data obou kontrol se liší záměrně: starší
předregistrace počítá 60 plných seancí (bez zkrácených 27. 11. a 24. 12. 2026, tedy 26. 2. 2027) a kolapsem
je horní mez intervalu průměrného R obchodů pod nulou; tady se počítá 60 obchodních dnů včetně zkrácených
(24. 2. 2027) a kolapsem je t denních USD pod −1,96. Každá kontrola běží ve svůj den svým skriptem.

## Proč vyvážená kniha

Žádná noha nemá sama Sharpe poblíž 2 (do 25. 11. 2026: 1,36 / 1,55 / 1,24). K cíli vede jen šířka: při
nekorelovaných nohách se stejným rizikem je Sharpe knihy ΣSR / √n, tedy ze dvou nohou je potřeba 1,41 na
každou, ze tří 1,15, ze čtyř 1,0.

- **Nohy jsou na denních řadách téměř nekorelované.** Korelace do 25. 11. 2026: `a1_ES` × `fomc_night_NQ`
  −0,02, `a1_ES` × `s1_NQ` +0,06, `fomc_night_NQ` × `s1_NQ` −0,01. Nezávislost to nedokládá: `fomc_night_NQ`
  je aktivní 19 dnů z 587, takže korelace s ní stojí na několika společných dnech.
- **`K3` šířku nevyužívá.** Při 1 mikru na nohu nese `s1_NQ` 80 % rozptylu knihy (denní σ nohou 109 / 48 /
  242 $), `fomc_night_NQ` 3 %. Sharpe `K3` je 1,90, skoro stejně jako `K2`.
- **`K3v` riziko vyrovnává** celými mikro kontrakty v poměru ≈ 1/σ: 2 : 5 : 1. Podíly na rozptylu 29 / 35 /
  36 %, Sharpe 2,37; vzorec ΣSR / √n dává pro tytéž nohy 2,40.
- **Proč tomu číslu nevěřit.** Vybíralo se třikrát na stejných datech: nohy po holdoutu, váhy z σ téhož vzorku,
  kniha po pohledu na výsledek. Hlavní portfolio výzkumu spadlo z 2,33 na 0,69 a stejný pád nejde vyloučit.
  Kdyby skutečný Sharpe každé nohy byl poloviční, má kniha 1,2.
- **Co z toho plyne pro cíl.** Při Sharpe nohy 1,0 jsou na knihu se Sharpe 2 potřeba čtyři nekorelované nohy,
  při 0,7 devět. Další takovou nohu se stopem má hledat varianta C (#1909).

Jiné váhy, jiná noha nebo jiné pravidlo = nová hypotéza s vlastní předregistrací a měřením od svého zápisu.

## Shoda s výzkumem

Skript je přepis pravidel z laboratoře nad bary produkce. Shoda denních řad do 25. 11. 2026 (587 dnů):

| Co | Shoda |
|---|---|
| Mřížka seancí NQ a ES (603 seancí: obchodní den, zkrácená seance, počet minut RTH, rolly, úprava cen) | na den |
| 9 rollů 9/2024 – 9/2026 | mezera NQ +0,98 až +1,38 %, ES +0,83 až +1,24 % ceny |
| `fomc_night_NQ` | na den (Σ +2 754 $, 19 nocí) |
| `a1_ES` | na den od 12. 3. 2025 a na celém holdoutu (Σ +3 724 $); před tím 38 rozdílných dnů |
| `s1_NQ` proti laboratorní variantě se stopem 50 b | korelace 0,97 (holdout 0,99); Σ +11 059 $ proti +10 874 $ |

- Rozdíl `a1_ES` do 11. 3. 2025 je zahřátí indikátorů: laboratoř měla před 7/2024 historii ETF, skript jen
  futures. Proto má `K2` tady Sharpe 1,89 a v holdoutovém dokumentu 2,04 (Σ +8 274 $ proti +10 123 $); na
  holdoutu jsou obě čísla stejná (2,35). Dopředu rozdíl nevzniká, indikátory mají přes 580 svíček.
- `s1_NQ` se neshoduje na den záměrně: měří se zmrazená funkce z #1901 (předregistrovaná dřív), ne laboratorní
  přepis.

## Výchozí stav do 25. 11. 2026 (popis, ne důkaz)

587 obchodních dnů od 29. 7. 2024; discovery do 31. 12. 2025 (360 dnů), holdout 2026 (227 dnů).

| Řada | Celek Σ $ | Sharpe (t) | Discovery | Holdout | Největší propad $ | Nejhorší den $ | Aktivních dnů |
|---|---|---|---|---|---|---|---|
| `a1_ES` | +5 520 | 1,36 (2,08) | 0,95 | 1,85 | −786 | −579 | 92 |
| `fomc_night_NQ` | +2 754 | 1,55 (2,36) | 1,39 | 1,83 | −160 | −160 | 19 |
| `s1_NQ` | +11 059 | 1,24 (1,89) | 1,17 | 1,34 | −1 655 | −920 | 293 |
| `K2` | +8 274 | 1,89 (2,88) | 1,53 | 2,35 | −699 | −579 | 109 |
| `K3` | +19 333 | 1,90 (2,90) | 1,66 | 2,25 | −1 848 | −1 040 | 341 |
| **`K3v`** | +35 869 | **2,37** (3,62) | 2,03 | 2,85 | −2 522 | −1 431 | 341 |

- Směrodatná chyba Sharpe na 587 dnech je 0,66, takže 95% interval `K3v` je 1,08 až 3,67.
- `K3v` vydělala 39 % zisku v pěti dnech (dvě noci před FOMC, dva dny `s1_NQ`, jeden společný); bez nich
  má Sharpe 1,92, bez nejlepšího dne 2,31. Z 29 měsíců bylo 5 ztrátových, nejhorší −1 088 $.
- `fomc_night_NQ` stojí na 19 nocích (14 kladných, medián +78 $, nejlepší +861 $).
- Výhrady k datům výchozího období: jediná, 9. 1. 2025 (NQ i ES bez jediné minuty RTH; mimořádně zavřené
  burzy, kalendář enginu den vede jako obchodní). Řady v něm mají 0 $.

## Kritéria a kontrolní body

Začátek: první dopředná seance 27. 11. 2026 (`--from 2026-11-26`; 26. 11. nebyla obchodní seance). Počítají
se obchodní dny podle `is_trading_session`, tedy z kalendáře, ne z barů: včetně zkrácených seancí a včetně
dnů, ve kterých by bary chyběly. Závazné je datum bodu.

| Kontrolní bod | Seancí | Co se vyhodnotí |
|---|---|---|
| 24. 2. 2027 | 60 | jen kolaps |
| 28. 5. 2027 | 126 | jen kolaps |
| **29. 11. 2027** | 252 | **závazný verdikt `K3v`** |
| 28. 11. 2028, 29. 11. 2029 | 504, 756 | závazný verdikt `K3v`, pokud cíl po předchozím bodě zůstal otevřený |

Kritéria počítá skript (řádky „Kritéria předregistrace“), jednostranně na 95 %, s chybou Sharpe
√((1 + SR²/504) × 252 / n) podle Lo (2002). Prahy v jednotkách pozorovaného Sharpe:

| Seancí | Chyba při SR 0 | „SR ≥ 2 zamítnuto“ pod | „SR > 0 doloženo“ od | „SR > 2 doloženo“ od | „kolaps“ pod |
|---|---|---|---|---|---|
| 60 (jen pro orientaci) | 2,05 | −1,38 | 3,41 | 5,47 | −4,02 |
| 126 (jen pro orientaci) | 1,41 | −0,34 | 2,34 | 4,37 | −2,77 |
| 252 | 1,00 | 0,35 | 1,65 | 3,67 | −1,96 |
| 504 | 0,71 | 0,83 | 1,16 | 3,17 | −1,39 |
| 756 | 0,58 | 1,05 | 0,95 | 2,96 | −1,13 |

Z řádků 60 a 126 plyne jen kolaps. Řádek skriptu „SR ≥ 2 ZAMÍTNUTO“ nebo „doloženo“ při jiném počtu dnů než
252, 504 a 756 není verdikt; hlavička výstupu říká, o jaký běh jde.

Verdikt `K3v` v závazném bodě má dvě části:

- **Cíl Sharpe > 2:** zamítnut („SR ≥ 2 zamítnuto“; po 252 seancích pozorovaný Sharpe pod 0,35), doložen
  („SR > 2 doloženo“; nad 3,67), jinak otevřený. Po zamítnutí i po doložení měření knihy jako kandidáta cíle
  končí; při otevřeném cíli se měří dál do 504 a 756 seancí. Zůstane-li cíl otevřený i po 756 seancích,
  měření končí verdiktem „cíl nedoložen ani nezamítnut“; pokračování je nové rozhodnutí vlastníka s novou
  předregistrací.
- **Kladná hrana:** doložena od prvního závazného bodu, kde vyjde „SR > 0 doloženo“ (po 252 seancích nad
  1,65), jinak nedoložena.

Dále platí:

- **Kolaps** = t denního průměru pod −1,96 v kterémkoli kontrolním bodě. U `K3v` končí měření knihy verdiktem
  „cíl zamítnut, kladná hrana nedoložena“ (i v bodě 60 nebo 126); u nohy se zapíše, kniha se nemění.
- Kritéria platí jen v kontrolních bodech. Běhy mezi nimi slouží technické kontrole (roll, kalendář, výhrady
  k datům) a nic nerozhodují.
- Verdikt platí, až má každá položka oddílu „Výhrady k datům“ příčinu zapsanou v #1901 (Postup, krok 5).
- Nohy, `K2` a `K3` jsou popisné: šest řad a víc pohledů znamená víc šancí na planý výsledek. Kontrola kolapsu
  má při normálním rozdělení v každém bodě 2,5 % planých poplachů na řadu, ve třech bodech prvního roku
  dohromady nejvýš 7,5 %, v pěti bodech nejvýš 12,5 %. Tři závazné pohledy (252, 504, 756) dávají nejvýš 15 %
  planých „doloženo“ a stejně tolik planých „zamítnuto“.
- Žádný z verdiktů není svolení obchodovat. To je rozhodnutí vlastníka nad samostatným posouzením rizika.

## Co rok měření umí a neumí rozhodnout

Chyba ročního Sharpe je ≈ 1/√roky bez ohledu na počet obchodů; častější obchodování ji nezmenší. Pravděpodobnost
výsledku podle toho, jaký Sharpe kniha doopravdy má:

| Skutečný Sharpe | 252 seancí: „SR ≥ 2 zamítnuto“ / „SR > 0 doloženo“ / „SR > 2 doloženo“ | 756 seancí |
|---|---|---|
| 0 | 64 % / 5 % / 0 % | 97 % / 5 % / 0 % |
| 1,0 | 26 % / 26 % / 0 % | 53 % / 53 % / 0 % |
| 1,5 | 13 % / 44 % / 2 % | 22 % / 83 % / 1 % |
| 2,0 | 5 % / 64 % / 5 % | 5 % / 96 % / 5 % |
| 2,37 | 2 % / 76 % / 10 % | 1 % / 99 % / 16 % |
| 3,0 | 0 % / 91 % / 25 % | 0 % / 100 % / 53 % |

Sloupce dávají pravděpodobnost v jediném pohledu po daném počtu seancí. Postup se třemi závaznými pohledy
(252, 504, 756) rozhodne častěji: při skutečném Sharpe 2,37 doloží cíl do tří let asi ve 23–24 % případů,
při 3,0 asi v 60 %; při skutečném Sharpe přesně 2,0 padne plané „doloženo“ i plané „zamítnuto“ asi v 10 %
případů (mez 15 % výše).

- I kdyby kniha měla přesně výchozích 2,37, rok cíl doloží s pravděpodobností 10 % a tři roky se třemi
  pohledy asi 23–24 %. Po roce zůstane cíl otevřený v 74–90 % případů (skutečný Sharpe 1 až 3).
- Důkaz Sharpe > 2 z dopředných dat je reálný až při skutečném Sharpe kolem 3 a po třech letech. Dřív jde
  získat jen zamítnutí cíle nebo doložení kladné hrany.
- Delší historie minutových barů by pomohla jen omezeně: pravidla `a1_ES` a `fomc_night_NQ` jsou veřejná
  a výzkum už dlouhou denní historii ETF použil, takže starší data nejsou nezávislý vzorek. U `s1_NQ` by
  starší bary NQ byly dalším testem (viz `1901-kandidati-mnq-mes.md`), i když pramen pravidla pokrývá totéž
  období na SPY; knihu `K3v` jako celek proto starší data nezávisle neověří.
- Rychleji to nejde, jen s větší šířkou: další nekorelovaná noha zvedá skutečný Sharpe knihy, a tím šanci,
  že rok vyjde nad práh (25 % při Sharpe 3,0 proti 10 % při 2,37). Chybu měření (≈ 1/√roky) nezmenší a kniha
  s novou nohou se měří od svého zápisu.

## Postup vyhodnocení

Spouští se po skončení seance kontrolního bodu (17:00 ET), z kořene repa; nic nezapisuje. Kontrolní bod se
počítá vždy s `--to <datum bodu>` (2027-02-24, 2027-05-28, 2027-11-29, 2028-11-28, 2029-11-29), ať se skript
spustí kdykoli později; běh bez `--to` je jen technická kontrola.

1. **Kalendář**: čerstvý export High USD událostí z `news_events` (příkaz v docstringu skriptu; v Git Bash
   s `MSYS_NO_PATHCONV=1`). Řádky zdroje přibývají po týdnech, starý export by noc před FOMC tiše vynechal.
2. **Běh**: `uv run python scripts/measure_portfolio_legs_1901.py --calendar usd_high.csv --from 2026-11-26
   --to 2027-11-29` a všechny rolly zapsané v #1901. Hlavička hlásí „závazný kontrolní bod“ (252 / 504 / 756
   dnů) nebo „kontrolní bod, rozhoduje jen kolaps“ (60 / 126). Hlásí-li jiný počet dnů, změnil se kalendář
   obchodních dnů v enginu (`compute/settle.py`), ne data: rozdíl se zapíše do #1901 a verdikt se čte
   z řádků kritérií téhož běhu.
3. **Roll**: bary nenesou kontrakt, hranici dodává člověk. Engine vybírá front kontrakt při každém založení
   pipeline: při startu, po změně nastavení nebo ručním přepojení IBKR a od #1331 minutu po settle expirující
   opční řady (běžně 16:00 ET). Kontrakt s expirací do 8 dnů (datum UTC) už nevybere (#1189): poprvé od
   10. 12. 2026 00:00 UTC (expirace 18. 12. 2026), bez restartu ten den kolem 21:01 UTC, těsně po 16:00 ET.
   - Do týdne po přepnutí se v logu enginu najde první řádek „Front future“ s novým kontraktem pro NQ a ES:
     `docker logs gex-engine-1 2>&1 | grep -E "Front future|Pinovaný kontrakt|z cache"`. Řádek je v logu při
     každém založení pipeline. Log kontejneru mizí s jeho recreate (kopie `data/logs/engine-*.log`, 30 dní),
     proto se roll ověřuje hned, ne až v kontrolním bodě.
   - Mezitímní běh bez nového `--roll` skončí chybou se seznamem skoků v okně rollu (čas UTC): po expiraci
     vždy, před expirací jen při skoku +0,6 až +1,6 % v okně 14 dní. Hranice je první bar nového kontraktu a musí
     sedět na čas z logu; doplnění barů ji může posunout před čas přepnutí. Liší-li se minuta u NQ a ES,
     deklarují se zvlášť (`--roll NQ=…`, `--roll ES=…`).
   - Řádek logu, čas UTC prvního baru nového kontraktu u NQ i ES a výsledný `--roll` se zapíší do #1901;
     každý další běh použije tytéž hodnoty.
   - Hranice, která dřív prošla, hlásí „hranice nesedí s daty“: někdo bary přepsal. Stará i nová hranice
     patří do #1901.
   - První deklarace hlásí „hranice nesedí s daty“, ačkoli přepnutí v tu minutu potvrzuje řádek „Front
     future“: mezera leží mimo pásmo kvůli pohybu trhu mezi bary. Deklaruje se `--roll-unchecked` a do #1901
     se zapíše řádek logu, mezera a její poměr k ceně; skript ji vede mezi výhradami.
   - Log je pryč: roll je skok, který mají NQ i ES ve stejné minutě a každý uvnitř pásma. Není-li takový
     právě jeden, hranice se neodhaduje: případ jde do #1901 a do rozhodnutí se vyhodnocuje jen s `--to`
     před oknem rollu.
4. **FOMC**: noci v oddíle „Události v období“ se porovnají s rozpisem Fedu (nejbližší zasedání končí
   9. 12. 2026). Počítají se jen zasedání z rozpisu zveřejněného před zasedáním: řádek „FOMC Statement“ mimo
   rozpis se z exportu před během vyřadí, chybějící řádné zasedání se doplní (14:00 ET). Každý takový zásah
   se zapíše do #1901 i s použitými řádky. Skript sám pozná jen díru delší než 45 seancí, chybějící poslední
   zasedání před koncem období ne.
5. **Výhrady k datům**: každá položka oddílu „Výhrady k datům“ dostane v #1901 příčinu. Nad obdobím se pustí
   `scripts/scan_bar_jumps.py`; jeho nález třídy „špatný kontrakt“ nebo „díra v datech“ je výhrada stejné
   váhy. Oprava barů (`scripts/backfill_bars.py`: špatný kontrakt `--days … --replace-wrong-contract`,
   chybějící minuty `--days …`, den bez partice běh bez `--days`) zapisuje do dat produkce, takže jen se
   svolením vlastníka; po ní se běh opakuje.
6. **Zápis**: celý výstup jako komentář `[AI Agent]` do #1901, s verdiktem podle tabulky kontrolních bodů
   a s commitem, na kterém běh proběhl.

## Známé hrany výpočtu

Všechny jsou zmrazené spolu se skriptem. První dvě jdou proti výsledku, třetí se v praxi nevyskytuje.

- Výstup `fomc_night_NQ` v 9:30 ET v seanci, která později téhož dne (do 16:00 ET) roluje, zaplatí jeden
  round-trip navíc.
- Roll přesně v 16:00 ET se počítá k seanci, která v tu minutu obchoduje: pozice do ní nesená zaplatí náklad
  rollu, i kdyby skončila v 9:30 (`fomc_night_NQ`) nebo právě v 16:00 (`a1_ES`). Od #1331 je přepnutí kolem
  16:00 ET běžné; roll v 16:01 a později patří k další seanci a tuto hranu nemá.
- Vstup `fomc_night_NQ` ve zkrácené seanci (13:00 ET) s rollem mezi 13:00 a 13:15 ET téže seance by náklad
  rollu neplatil. Den FOMC po zkrácené seanci v rozpisu Fedu není.
- Mezera rollu = kalendářní spread + pohyb trhu mezi posledním barem starého a prvním barem nového kontraktu.
  Skript ji z výsledku pozice nesené přes hranici odečte celou, tedy i s tím pohybem (platí i pro roll uvnitř
  pásma). Při přepnutí za chodu trhu jde o minutu; přes víkend může pohyb mezeru vynést z pásma (víkendové
  gapy NQ v týdnech rollu 2026: −1,34 % a +0,77 %) a roll se pak deklaruje `--roll-unchecked`.
- Tržní gap +0,6 až +1,6 % v okně 14 dní před expirací (v historii 1 z 9 oken u NQ, 0 u ES) zastaví
  vyhodnocení, dokud není roll deklarovaný; do té doby jde vyhodnotit s `--to` před gapem.
- Zmrazená funkce `s1` bere předchozí close bez úpravy o roll, takže první RTH po rollu (4 dny v roce) má
  pásmo posunuté o mezeru. Den s rollem uvnitř RTH skript z `s1_NQ` vyřadí, ale profil šumu dalších 14 seancí
  skok obsahuje.
- Chybí-li v seanci NQ bar 9:30 ET, zmrazená `s1` neobchoduje ten den ani 14 dalších seancí. V historii se to
  nestalo; skript takovou seanci vypíše mezi výhradami.
- Den bez plné RTH seance (svátek, zkrácená seance) nedává `a1_ES` příkaz; pozice se nese. Obchodní den bez
  barů zůstává v řadě s 0 $ a je mezi výhradami.

## Omezení

- **`a1_ES` a `fomc_night_NQ` nemají stop**, do rozpočtu ADR-0038 (1 % = 50 $ na obchod) se nevejdou. `s1_NQ`
  má stop 50 b = 100 $ na 1 MNQ, tedy 2 % účtu.
- **`K3v` není účet.** Nejhorší den −1 431 $ je 29 % účtu 5 000 $, největší propad −2 522 $ je 50 %; marže
  na 5 MNQ a 2 MES přes noc se nemodeluje. Je to míra, jestli efekt existuje.
- Plnění na open minutového baru s náklady `cost_points`; skluz nad ně, výpadek příkazu ani limit pozice se
  nemodelují.
- Chyba podle Lo (2002) předpokládá nezávislé dny (autokorelace `K3v` na výchozím vzorku −0,02) a normální
  rozdělení. Na výchozím vzorku jsou řady pravostranně šikmé a Mertensova oprava by tam dala chybu menší
  (u `K3v` o 23 %). Prahy jsou přísnější jen tehdy, když pravostranná šikmost vydrží: při stejné špičatosti
  bez šikmosti je chyba podle Lo o 6–8 % podhodnocená, při levostranné šikmosti (velká ztráta nohy bez stopu)
  o 17–21 %.
- Pro kolaps přísnost neplatí: při pravostranné šikmosti padá planý kolaps častěji než ve 2,5 % případů
  (v simulaci 5–6,5 % na pohled). `fomc_night_NQ` má do 60. seance nejvýš tři aktivní noci, kolaps u ní
  v prvním bodě vyjít nemůže (nejnižší možné t je −1,76) a ve druhém jen při čtyřech skoro stejných ztrátách.
- Výchozí Sharpe nohou a knih nejsou nestranné odhady (výběr po holdoutu); dopředná data jsou první čistý vzorek.

## Reprodukce

Otisky gitu (blob) v den zmrazení; `git rev-parse HEAD:<cesta>` je vypíše pro commit vyhodnocení:

```
3d8cfd1aeb99020a5bc6a49c7d4f0bfec4c8b37b  scripts/measure_portfolio_legs_1901.py
3ca2ea4fd2ab7f5972a48350ff9cc7caf4f108a0  scripts/measure_intraday_candidates_1901.py
a734000e7ed54b2878b77bb3ba3fb045f7f9bbbc  engine/src/gexlens_engine/compute/settle.py
2233175501e52b452f5f1be26b982e114cfbfac7  engine/src/gexlens_engine/compute/expiry_calendar.py
```

- Otisky obou skriptů musí sedět při každém vyhodnocení. Výsledek závisí i na enginu: `compute/settle.py`
  (obchodní dny, zkrácené seance, časy open a settle), `compute/expiry_calendar.py` (pojistky rollu) a přes
  zmrazený skript `compute/setup_summary.py`, `compute/setups.py` a `ticker.py` (náklady; ty skript hlídá sám
  a při jiné hodnotě skončí chybou). Liší-li se otisk modulu enginu, projde se jeho diff a zapíše do #1901.
- Kód ze dne zmrazení nad dnešními daty (Git Bash, z kořene repa):

  ```
  git worktree add ../GEX-1901-freeze "$(git log --diff-filter=A --format=%H -- scripts/measure_portfolio_legs_1901.py)"
  PYTHONPATH=../GEX-1901-freeze/engine/src uv run python ../GEX-1901-freeze/scripts/measure_portfolio_legs_1901.py \
      --calendar usd_high.csv --from 2026-11-26 --to 2027-11-29
  git worktree remove ../GEX-1901-freeze
  ```

- Kontroly přepisu běžely mimo repo nad bary produkce do 25. 11. 2026 (jen čtení): shoda s laboratoří, umělé
  rolly (uvnitř seance, uvnitř RTH, v 16:00 a 16:01 ET, v pondělí po expiraci, s mezerou mimo pásmo),
  chybějící den, chybějící bar 9:30, chybějící řádek kalendáře a změněný náklad. Laboratoř součástí repa není.
- Nezávislá revize statistiky, přepisu pravidel a rollů (29. 11. 2026) měřená pravidla, prahy ani váhy
  nezměnila; přibyly pojistky, výhrady k datům a zpřesnění postupu.

## Zdroje

- `docs/research/1901-portfolio-sharpe2-holdout.md` — původ nohou, jediný běh holdoutu, varianty A/B/C.
- `docs/research/1901-kandidati-mnq-mes.md` — zmrazená noha S1 a její předregistrace v R.
- ADR-0038 — risk framework malého účtu.
- Lo, A. W. (2002): The Statistics of Sharpe Ratios. *Financial Analysts Journal* 58 (4), 36–52.
