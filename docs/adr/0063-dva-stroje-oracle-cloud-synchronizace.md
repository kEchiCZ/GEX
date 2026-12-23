# ADR-0063: Dva stroje (PC a Oracle Cloud ARM), vždy jeden aktivní — role, synchronizace na záloze, přepnutí, zálohy za aktivním strojem

- **Stav:** **přijato 19. 11. 2026** (vlastník v chatu k PR #1861: „1. Schvaluji, 2. A, 3. A,
  4. Ano“ — ADR jako celek, přesun souborů chybějících ve snímku zdroje do karantény (bod 4),
  zpožděná data IBKR na serveru ne (bod 8, varianta A), denní restart Gateway v 16:05 CT
  (bod 11)). Body zapisují rozhodnutí vlastníka z 12., 13. a 19. 11. 2026 v epice #1094 (sekce
  Rozhodnuto). Plán epiky vlastník schválil 19. 11. komentářem „schvaluji“ (#1094
  issuecomment-7021302156).
  **Dodatek 1. 12. 2026 (bod 12, server trvale aktivní po migraci, #1926) přijat 2. 12. 2026**
  (vlastník v chatu k PR #1928: „Ano“ k dodatku jako celku, „2. A, 3. Ano“ k roli serveru do
  migrace a F24 #1856 na P1); volbu „B s podmínkou“ udělal vlastník 1. 12. v #1094.
  **Dodatek 6. 12. 2026 (bod 13, `ops` jako krátkodobý kontejner a připojení repa, F7a #1804)**
  zapisuje rozhodnutí vlastníka 6. 12. v #1094 (v chatu „1. A 2. A 3. A 4. A“ a k heslu repa
  „Chci repo bez hesla (B). T7 neztratím.“).
  **Dodatek 22. 12. 2026 (bod 13, repo serveru a snímek z požadavku, F19 #1851)** zapisuje
  rozhodnutí vlastníka 22. 12. v #1094 (v chatu „1. A 2. Asi A jestli je to lepší a efektivnější
  řešení než B. 3. A 4. B“).
- **Datum:** 2026-11-19, dodatky 2026-12-01, 2026-12-06, 2026-12-12 (bod 11, F18b-1 #1976)
  a 2026-12-22 (bod 13, F19 #1851)
- **Mění:** SPEC kap. 8 „Bezpečnost: Vše lokální; API bind na localhost“ (bod 9). Dočasně
  R5 a R1 na serveru do zaplacení subskripce druhého username (bod 8, konec po #1856).
  Dodatek 1. 12. (bod 12) mění cílový stav bodů 2, 4, 5 a 11: po migraci je server jediný
  sběr a zapisovatel, přepnutí (#1808) je jen nouzový postup.
  Doplňuje ADR-0024 (dodatek 19. 11.: navázání denního stavu), ADR-0047 bod 1 a 4 (bod návratu,
  aditivní změny) a ADR-0029 (věčný archiv se přenáší a zálohuje, nemaže; komprese #1855).
- **Implementace:** epika #1094, Fázovaný plán: F1 #1798 (image arm64), F2 #1799, F3 #1800,
  F4 #1801 (záloha a obnova), F5 #1802 (server), F6 #1803 (brána), F7a #1804, F7b #1805
  (zálohy za aktivním), F8 #1567, F9 #1806, F10 #1807, F11 #1808 (přepnutí), F12 #1809
  (migrace), F15 #1847, F16 #1848, F17 #1849, F18 #1850, F19 #1851, F20 #1852, F21a #1853, F21b #2027,
  F22 #1854, F23 #1855, F24 #1856, F25 #1857, F26 #1858. Tento ADR je F0 #1797.
- **Podklad:** prověrka bezpečnosti #542 (ADMIN-MANUAL kap. 14), příprava serveru #1099
  (`compose.server.yml`), měření v #1094 (Kontext a tvrdá data k 19. 11.).

## Kontext

Vlastník chce GEXLens provozovat i na Oracle Cloud a dál ho moci kdykoli pustit na PC
(Zadání #1094, 10.–19. 11.): na aktivním stroji vše jako dnes, druhý stroj jen pro čtení,
přepnutí tlačítkem v aplikaci skoro v reálném čase, data a zálohy za aktivním strojem, Oracle
plně nahraditelný a návrat k dnešnímu provozu kdykoli.

Tvrdá data (19. 11. 2026):
- **Oracle Always Free:** `VM.Standard.A1.Flex` 1 500 OCPU h + 9 000 GB h měsíčně, což pro
  Always Free tenancy odpovídá **2 OCPU / 12 GB**; 200 GB block storage včetně boot volume;
  10 TB odchozích dat měsíčně. Instanci Oracle smí zastavit (reclaim) jako **nečinnou**, když za 7 dní
  platí současně: CPU p95 < 20 %, síť < 20 % a u A1 paměť < 20 % (dokumentace Oracle
  „Always Free Resources“, ověřeno 19. 11.).
- **Zátěž:** aktivní stack 5,3 GB RAM (9. 9., `docker stats`) ≈ 44 % z 12 GB; v prohlížení
  odhadem ~10 % (změří F6 #1803). PC i5-10300H 4C/8T s limity `engine` 2.0 a `news-engine` 1.5
  CPU; Oracle má 2 jádra Ampere → **CPU je hlavní riziko** (brána F6).
- **Data:** `data/` 15 GB (`snapshots/` 12 GB, `derived/` 1 GB, `logs/` 2 GB), růst
  **~5,2 GB/měs.** (ES 2,70 + NQ 2,19 + derived 0,35 GB za 31 dní; ADR-0029 počítal ~6 GB/rok).
  D: 58 GB volných z 259 GB, externí disk T7 (E:) 1 224 GB volných z 1 863 GB.
- **IBKR:** engine žádá jen živá data (`reqMarketDataType(1)`, `ibkr/connection.py:322`)
  a zpožděná odmítá (10167 je chyba spojení, `DELAYED_DATA_ERROR_CODES`). Bez subskripce
  chodí per request 354 (`ibkr/subscription.py`) a data nepřijdou, spojení zůstane
  `Connected`. Přihlášení stejným username odhlásí jinou relaci (ADMIN-MANUAL kap. 13.3).
- **Image jen amd64** (`.github/workflows/images.yml` bez `platforms:`); base image jsou
  multi-arch, `gnzsnz/ib-gateway:stable` má `linux/arm64` jako experimentální.
- **Záloha dnes jen PG** (`backup.py`, noční `backup-postgres-nightly.ps1` #1566); parquety,
  které ADR-0029 drží jako nenahraditelné, nezálohuje nic.
- **Past #446/#992:** host a port IBKR jsou uložené v PG a přebíjejí `.env`; obnova dumpu
  z jiného stroje by je přepsala.

## Rozhodnutí

### 1. Poskytovatel a velikost
Oracle Cloud Free Tier, home region Frankfurt, účet **Always Free bez PAYG** (Rozhodnuto 13. 11.:
provoz zdarma). Jedna instance `VM.Standard.A1.Flex` 2 OCPU / 12 GB, Ubuntu 24.04 aarch64,
boot volume 200 GB (celý limit, server drží data i repozitář záloh, bod 11). Zdroj, který není
*Always Free-eligible*, se nezakládá. **Žádná umělá zátěž** proti nečinnosti: aktivní stack má
paměť ~44 %, stroj v prohlížení řeší bod 11.

| Varianta | + | − |
|---|---|---|
| **A Oracle Always Free (zvoleno)** | 0 Kč; 12 GB RAM pokryje aktivní stack s rezervou; ARM image vzniknou v CI | 2 OCPU je pod PC; bez podpory a s nižší prioritou kapacity; pravidlo nečinnosti; IB Gateway na arm64 experimentální |
| B Oracle PAYG s víc OCPU | víc CPU, vyšší priorita | placené; vlastník zamítl 13. 11., jen po bráně F6 |
| C plán B netcup RS 1000 G12 (x86) | x86 jako PC, Gateway bez rizika arm64 | placené, 8 GB RAM; použije se jen při nesplnění brány F6 se stejnými skripty |

### 2. Dva rovnocenné stroje, vždy jeden aktivní
> Cílový stav po migraci mění bod 12 (dodatek 1. 12.): server jediný sběr a zapisovatel,
> PC prohlížení, vývoj a nouzová záloha.

PC a server mají stejný kód, image a skripty. Role stroje je **aktivní** nebo **prohlížení**:

| | Aktivní | Prohlížení |
|---|---|---|
| Sběr (engine, news-engine, IB Gateway / TWS) | ano | stojí |
| Zápis uživatelských dat (deník, anotace, verdikty, setupy, Settings) | ano, vše jako dnes | ne: API vrátí 409 „zapisuj na aktivním stroji“, UI prvky vypne |
| Noční joby, obchodní upozornění Telegram, zdroje zpráv | ano | ne |
| Hlídače výpadku dat | ano, s bránou `is_market_closed` | ne (data se na stroji neočekávají) |
| Automatická záloha | ano | ne |
| Upozornění noční údržby a dohledu | ano | ano |
| Čtení (heatmapa, replay, Stats, backtesty) | ano | ano, data z poslední synchronizace |

Zdůvodnění (Rozhodnuto 19. 11.):

| Varianta | + | − |
|---|---|---|
| **A dva stroje, jeden aktivní (zvoleno)** | PC funguje jako dnes; server přibývá vedle něj; návrat k dnešnímu provozu = server zastavit | přepnutí a synchronizace se musí postavit (body 4–6) |
| B Oracle jediný sběr, PC jen prohlížeč (12. 11.) | jednodušší, jeden zdroj pravdy | PC by bez obnovy nesbíralo; nahrazeno 19. 11. („dál ho moci pustit na PC“) |
| C dva souběžné sběry | žádné přepínání | data PG (setupy, deník, nastavení) nejdou bezpečně sloučit; kvóty zdrojů zpráv (Alpaca WS 1 spojení, Finnhub, Gemini) a Telegram by se zdvojily |

### 3. Stav a nastavení stroje mimo synchronizaci
Role, epocha (bod 6), adresa IBKR (host, port), přepínač „IBKR na serveru“ (bod 8) a adresa
druhého stroje žijí v `data/local/` na každém stroji zvlášť. Nezálohují se do synchronizace
a obnova je nepřepíše (řeší past #446/#992, #1847, #1848). **Výchozí role bez stavu = aktivní**,
takže PC se po nasazení chová jako dnes; server dostane roli prohlížení už při bootstrapu
(#1802).

### 4. Synchronizace = záloha + obnova
Synchronizace stojí na téže záloze, kterou stroj dělá každou noc (restic):
1. snímek **teď** na zdroji: celá DB (`pg_dump`) a `data/` bez `logs/` a bez `local/` (bod 3),
   manifest se sha256 (obsah zálohy #1799; úplný výčet vyloučených částí včetně `ticks/`,
   `backup/tmp/` a `*.tmp` je v ADMIN-MANUAL kap. 6);
2. přenos jen rozdílu (deduplikace restic);
3. obnova na cíli s **výměnou DB**: nová DB vedle běžící, ověření, přejmenování; předchozí DB
   zůstává jako pojistná a nemaže se bez dumpu v repu s tagem `pred-obnovou` (#1800).
   `data/` se přepíše změněnými soubory. Soubor, který ve snímku zdroje chybí (zdroj ho
   přesunul, např. do `quarantine/`), se na cíli **nemaže, ale přesune** do
   `quarantine/sync-<datum>/` a vypíše ve výsledku synchronizace. Jinak by se přesunutá
   podezřelá partice na cíli vrátila do UI (Rozhodnuto 19. 11., varianta A; zamítnuto B nechat
   na místě a C smazat; #1800, #1851).

Kanálem je **repozitář restic na serveru** (sftp v tailnetu), takže synchronizace nezávisí
na úložišti záloh PC (bod 7):
- **„Stáhnout data ze serveru“** (server aktivní, PC v prohlížení): snímek do repa serveru →
  PC obnoví přímo z něj;
- **„Nahrát data na server“** (PC aktivní, server v prohlížení): PC zálohuje přímo do repa
  serveru → server obnoví ze svého repa.

Podmínky: obě strany ve **stejné verzi všech služeb** (engine, news-engine, api, frontend),
cíl není aktivní a nemá novější sběr než zdroj; jinak se synchronizace odmítne s důvodem.
Přenosy spouští vždy PC (služba `ops`, #1804, #1851). Každá synchronizace je zároveň test
obnovy.

| Varianta | + | − |
|---|---|---|
| **A záloha + obnova přes restic (zvoleno)** | jeden mechanismus pro zálohu, synchronizaci i nový server; obnova se zkouší při každé synchronizaci; přenos jen rozdílu | snímek a obnova trvají minuty, ne sekundy (řeší předsynchronizace v bodě 5) |
| B vlastní protokol (rsync partic + proud pg_dump) | méně vrstev | druhá cesta k týmž datům vedle zálohy; obnova se nezkouší; konzistence PG × parquety ručně |
| C průběžná replikace (PG streaming + smyčka rsync) | cíl stále skoro aktuální | oba stroje musí být stále online (PC se vypíná); replika PG je jen pro čtení až do povýšení; složitý provoz bez přínosu pro ruční přepnutí |

**Jiná verze PC v prohlížení** se srovná tlačítkem „Aktualizovat PC na verzi serveru“ v bloku
Stroj; požadavek do 1 min provede úloha hostitele PC, protože kontejnery nemají docker socket
(#542, #1807, #1852).

| Varianta | + | − |
|---|---|---|
| **A tlačítko v bloku Stroj (zvoleno 19. 11.)** | vlastník rozhoduje, kdy se PC mění; jedno kliknutí | úloha hostitele navíc |
| B automaticky při startu PC | bez kliknutí | změní verzi PC bez vědomí vlastníka, i uprostřed vývoje |
| C příkaz v terminálu | nic nového v UI | vyžaduje terminál, z aplikace nejde |

### 5. Přepnutí aktivního stroje
> Bod 12 (dodatek 1. 12.) zužuje přepnutí na nouzové převzetí sběru PC a návrat na server.

1. **Předsynchronizace** za běhu zdroje (bez mezery v datech);
2. zdroj do prohlížení: dopíše minutu a recordery (dodatek ADR-0024 2026-12-03: samostatný
   checkpoint nevzniká, denní stav nesou dnešní partice a PG), na serveru se zastaví Gateway;
3. **dorovnání** posledních minut a DB (malý rozdíl po předsynchronizaci);
4. cíl aktivní: naváže denní stav (#1849), naběhne přes tasty a na IBKR přejde po přihlášení;
5. ověření (`/instance`, první minuta zapsaná na cíli).

Mezera v datech **≤ 4 min** (cíl ~2–4 min). Dorovnání (krok 3) proto bere jen partice dnešní
seance (obě UTC partice, #1002) a DB, ne průchod celého `data/`: ten by na bind mountu Docker
Desktop (~20 ms na soubor, AGENTS.md) trval minuty. Jak výběr udělat (restic na hostiteli,
nebo seznam cest), změří a rozhodne #1808. Chyba v kterémkoli kroku = zdroj se vrací ke
sběru, cíl zůstává v prohlížení. Přepíná se **jen z PC ručně** (Rozhodnuto 19. 11.).
Přepnutí v pauze Globexu nebo o víkendu je doporučení, ne blokace; minuty mezery se
nedokreslují (ADR-0024 bod 2).

| Varianta | + | − |
|---|---|---|
| **A jen z PC ručně (zvoleno)** | přenosy spouští PC; vlastník vidí průvodce a výsledek | výpadek serveru mimo domov se řeší až u PC (hlásí ho dohled #1806) |
| B automatické převzetí sběru PC | bez zásahu | riziko dvou aktivních při výpadku spojení; PC bývá vypnuté |
| C přepínání z mobilu | odkudkoli | mobil přenos nespustí (bod 4); bez průvodce na PC |

### 6. Pojistka proti dvěma aktivním strojům: epocha
- Každá aktivace nastaví novou epochu = **max(vlastní, poslední známá druhého) + 1**.
- Aktivní stroj, který uvidí druhý aktivní stroj s **vyšší** epochou, se sám přepne do
  prohlížení a pošle Telegram; při **shodné** epoše ustoupí server.
- Server začíná v prohlížení už z bootstrapu (#1802); výchozí „aktivní bez souboru“ platí
  pro PC (bod 3).
- Vynucené přepnutí při nedostupném druhém stroji (výpadek Oracle) zvedne epochu tak, že
  se vrácený stroj po spojení stáhne do prohlížení (#1808).

### 7. Zálohy za aktivním strojem
Noční restic snapshot dělá **jen aktivní stroj**, služba `ops` je stejná na PC i na serveru
(#1804). Tajemství v záloze nejsou nikdy, jen jejich jména.
- **Aktivní PC** → zálohuje do repozitáře na **T7 (E:)**, a to **jen do adresáře, který povolí
  a nastaví vlastník** (`GEXLENS_BACKUP_REPO`). Bez nastavení se nezálohuje nic; kořen disku
  se do kontejneru nepřipojuje; adresář ani repo služba nezakládá; mimo adresář se na T7
  nezapisuje. Odpojený T7 = noc se přeskočí, po 72 h bez snapshotu Telegram.
- **Aktivní server** → zálohuje do svého repa; PC v 7:00 (nejelo-li, hned po zapnutí)
  zkopíruje snapshoty do repa na T7, je-li připojený. Server pošle Telegram, když je kopie
  starší než 72 h (#1805).
- Časy jsou pevné v pásmu Europe/Prague (Rozhodnuto 19. 11., varianta A): záloha 23:15,
  kopie 7:00. Bez průběžných kontrol; přeskočená záloha 23:15 se během dne nedohání, kopie
  7:00 proběhne po zapnutí PC, nejelo-li v 7:00; upozornění po 72 h. V týdnech posunu letního
  času padne 23:15 do otevřeného trhu, dnešní partice doplní další noc (#1804).
- **Ručně:** Settings → Úplná záloha → jeden `.tar` s `RESTORE.md` a manifestem, místo vybírá
  vlastník (#1799, #1801). Cloud až dojde místo (#1811).

| Varianta (úložiště PC) | + | − |
|---|---|---|
| **A repo na T7 (zvoleno 19. 11.)** | 1,2 TB volných; D: se neplní; záloha mimo systémový disk | odpojený T7 = přeskočená noc (Telegram po 72 h) |
| B repo na D: + kopie na T7 | záloha i bez T7 | D: (58 GB) zaplní za ~4 měsíce: repo ~ data 15 GB a s daty roste ~2 × 5,2 GB/měs. |

| Varianta (časy) | + | − |
|---|---|---|
| **A pevné časy (zvoleno)** | předvídatelné; bez zátěže přes den | po vynechané noci až další den |
| B průběžné kontroly a dohánění | méně vynechaných nocí | služba běží a hlídá T7 celý den; zápis na T7 v nečekaný čas |

### 8. IBKR na dvou strojích
- **PC = hlavní username** (TWS / IB Gateway na PC jako dnes), **server = druhý username**
  (#737, `IBKR_DATA_USERID` v `compose.server.yml`). Hlavní username na server nepatří:
  přihlášení na serveru by odhlásilo PC i mobil (ADMIN-MANUAL kap. 13.3).
- **Do zaplacení subskripce druhého username IBKR market data serveru nedodá:** engine žádá
  jen živá data, bez subskripce přijde 354 a zpožděná data engine odmítá (10167). Market data
  má převzít tasty fallbackem (křížová kontrola, spot; ADMIN-MANUAL kap. 11), jen se zapnutým
  tasty; že k převzetí dojde i při spojení `Connected` bez dat, ověří F6 krok A (#1803). Tam se
  ověří i discovery řetězu přes IBKR bez subskripce; bez ní platí cache discovery ≤ 14 dní
  a jen do rollu.
- Se zapnutým IBKR bez subskripce bude detektor shluku 354 (#417) hlásit každou seanci a řetěz
  poběží přes `chain_fallback`. Kdyby to F6 krok A potvrdilo, nechá se do zaplacení IBKR na
  serveru vypnuté přepínačem níže.
  **Dodatek 24. 11. 2026 (F6 krok A, #1803):** krok A to potvrdil (354 u každého požadavku,
  OI z IBKR 0 %; ADMIN-MANUAL kap. 14), vlastník přesto zvolil **IBKR na serveru do zaplacení
  zapnuté** (Rozhodnuto 24. 11. v #1094, varianta A): discovery řetězu z IBKR funguje i bez
  subskripce a je potřeba pro roll (#1809), zprávy brokera chodí a po zaplacení data poběží
  hned. Cena: ~320–640 chyb 354 za minutu (Gateway ~25 % jádra, ve špičce sweepu až ~92 %)
  a upozornění #417 ve zvonku serveru nejvýš 1× za 15 min. Varianta „jen discovery a zprávy
  bez kotací“ je nový kód (přepínač níže, #1847) — issue, pokud subskripce nebude do rollu.
- **Dočasná odchylka od R5** (IBKR primární zdroj, ADR-0025) **a od úplnosti dat R1** (bez
  kumulativního denního objemu a zpráv IBKR) **jen na serveru** v roli aktivní. Konec:
  vlastník zaplatí subskripci druhého username a #1856 přeměří bránu s IBKR. Do té doby
  server sbírá degradovaně (fallback tasty, ADMIN-MANUAL kap. 11); PC je beze změny.
- **Přepínač „IBKR na serveru: zapnuto / vypnuto“** (nastavení stroje, bod 3): vypnuto =
  Gateway stojí a server jede jen přes tasty s limity fallbacku (denní objem, cache discovery,
  zprávy IBKR) (#1850, UI F21b #2027).
- Market data lines: nové 0, limit 100 a `batch_size` beze změny (ADR-0001 bod 4).

| Varianta | + | − |
|---|---|---|
| **A druhý username (zvoleno 19. 11.)** | PC ani mobil se serverem neruší; souběh relací | do zaplacení subskripce server bez dat IBKR (dočasná odchylka R5/R1) |
| B týž username s tlačítkem „Znovu připojit“ | data IBKR hned | každé přihlášení serveru shodí PC nebo mobil; vlastník přepíná ručně |
| C server trvale bez IBKR | nic se neplatí | trvalá odchylka od R5 a R1 na serveru |
| D přijímat zpožděná data IBKR (typ 3) do zaplacení | data IBKR hned a zdarma | zpožděné hodnoty by se v téže minutě míchaly s živými z tasty a heatmapa by ukazovala minulost jako přítomnost (point-in-time); engine zpožděná data dnes odmítá a musel by nést zpoždění v každém bodě → **zamítnuto 19. 11.** (vlastník: A) |

### 9. Přístup jen v tailnetu (odchylka od SPEC kap. 8)
Tailscale na serveru, PC i mobilu. UI obou strojů je dostupné jen v tailnetu přes
`tailscale serve` (HTTPS na `*.ts.net`, `GEXLENS_ALLOWED_ORIGINS` podle adresy).
`GEXLENS_BIND_ADDR` zůstává loopback, na veřejné IP je **0 portů včetně 22**, SSH jen přes
Tailscale; ověření vždy `nmap` zvenku (ADMIN-MANUAL kap. 14, past s řetězcem `DOCKER`).
SPEC kap. 8 „Vše lokální; API bind na localhost“ tím na serveru platí ve smyslu „jen v síti
vlastníka“: loopback bind beze změny, přístup zvenku jen přes tailnet. Žádná telemetrie
beze změny. Veřejná IP s 80/443 a Let's Encrypt ani Cloudflare Access nevznikají.

### 10. Nahraditelnost a návrat
- **Nový server** = `bootstrap.sh` (#1802) + `git clone` + obnova ze zálohy nebo
  synchronizace. Totéž platí pro plán B (x86) se stejnými skripty.
- Image amd64 + arm64 z jednoho workflow (#1798); nasazení stejným tokem jako dnes (PR → CI →
  image → nasazení v pauze Globexu po dotazu vlastníka, AGENTS.md a ADMIN-MANUAL kap. 3); oba
  stroje ve stejné verzi všech služeb (#1807).
- **Návrat k dnešnímu provozu:** do první migrace (#1809) stačí server zastavit, PC běží jako
  dnes; potom „Přepnout sběr na PC“ v bloku Stroj. Změny schématu a stavu jsou aditivní
  (ADR-0047 bod 4), výchozí role PC bez stavu je aktivní (bod 3), `data/` na PC se nemaže.

### 11. Provoz (Rozhodnuto 19. 11., krok 2 v #1094)
- **Nečinnost Always Free: hlídat a připomenout.** F6 změří paměť serveru v prohlížení. Pod
  20 % → po 5 dnech aktivního PC Telegram a v bloku Stroj „server bude za 2 dny nečinný“
  (F9b #2011, #1852; dohled serveru F9 #1806 bez nečinnosti, Rozhodnuto 14. 12. 4 A). Zastavenou instanci vlastník spustí z konzole, nouzově nový server (bod 10).

  | Varianta | + | − |
  |---|---|---|
  | **A hlídat a připomenout (zvoleno)** | žádná umělá zátěž; vlastník ví předem | při ignorování připomínky Oracle instanci zastaví |
  | B server v prohlížení počítá (backtesty, přepočty) | instance nepůsobí nečinně | umělá zátěž proti smyslu Always Free; CPU mimo potřebu |
  | C neřešit | nic navíc | zastavení instance bez varování |

- **Týdenní IB Key na serveru:** plný login **neděle 22:30** (TZ Europe/Prague,
  `TWS_COLD_RESTART`); nepotvrzený push → ještě 2 pokusy po ~10 min (**nejvýš 3 pushe**), pak
  Gateway stojí a server jede přes tasty. Po otevření trhu Telegram a tlačítko „Přihlásit IBKR
  na serveru“ (F18b #1976). Denní restart bez hesla zůstává **vždy v pauze Globexu**: dnešní
  `AUTO_RESTART_TIME` 23:05 Europe/Prague padne v týdnech posunu letního času do otevřeného
  trhu, proto ho F18b #1976 převede do pásma America/Chicago (16:05 CT, Rozhodnuto 19. 11.). Nedělní
  plný login zůstává
  22:30 Europe/Prague.
  **Dodatek 12. 12. 2026 (F18b-1 #1976)** zapisuje mechanismus podle rozhodnutí vlastníka
  10. 12. v #1094 (F18b 2 A a 3 A) a 12. 12. (2 A). Limit řídí služba Gateway na hostiteli,
  ne IBC: IBC se sám znovu nepřihlašuje a kontejner má `restart: "no"`, takže každý start
  Gateway je právě jeden push. Další push přijde nejdřív 15 min po předchozím, ne po ~10 min:
  29. 11. dialog 2FA visel 12–14,5 min. Nedělní plný login spouští krok služby z časovače
  systemd každých 5 min, ne `TWS_COLD_RESTART`, protože časovač IBC žije v JVM a 6. 12.
  v zaseklé JVM neproběhl (#1985). Telegram „čeká na přihlášení“ odejde jednou a jen při
  otevřeném trhu. Tlačítko „Přihlásit IBKR na serveru“ je F18b-2 #1992 a F21b #2027.
  ADMIN-MANUAL kap. 14 „Služba Gateway“.
  **Dodatek 14. 12. 2026 (F18b-2 #1992)** podle rozhodnutí vlastníka 14. 12. v #1094.
  (1 A) Zaseklou Gateway služba pozná úvodem připojení přes TWS API z hostitele, protože stav
  kontejneru `running` nestačí: od 1. 12. byla JVM zaseklá a jádro spojení přijímalo dál (#1985).
  (2 C) Po 10 min bez odpovědi restart jen při otevřeném trhu; při zavřeném trhu jen stav
  `unresponsive` a restart po otevření. (3 A) Další push i zastavení po 3. pushi až po zavření
  dialogu 2FA a nejdřív 15 min po předchozím, pojistka 25 min: dialog visel až 17,1 min (#1995),
  takže samotných 15 min z dodatku 12. 12. předchozí push nezaručeně nechá vypršet. (4 A) Požadavek
  přihlášení z UI začne vždy nové kolo s pushem 1/3. (5 A) Restart kvůli živosti jen jeden na
  výpadek: když API neodpoví ani po něm, jen stav a jedno upozornění. Heslo a účet IBKR dostává jen image
  `gnzsnz/ib-gateway`; forky image se nepoužívají.

  | Varianta | + | − |
  |---|---|---|
  | **A neděle 22:30 (zvoleno)** | přihlášení před otevřením seance 17:00 CT; nejvýš 3 pushe | push v neděli večer |
  | B pondělí 7:00 | push ráno | Globex běží od neděle 17:00 CT, server by do 7:00 jel bez IBKR |

- **Brána F6 na tasty** (#1803): v RTH sweep ≤ 90 s, 0 přetažených minut, CPU p95 a RAM
  ≤ 85 %. Zátěž s IBKR přeměří #1856 po zaplacení subskripce. Nesplnění = varianty pro
  vlastníka: plán B netcup x86 se stejnými skripty, placené OCPU, menší zátěž.

  | Varianta | + | − |
  |---|---|---|
  | **A brána na tasty teď, IBKR po zaplacení (zvoleno 19. 11.)** | server a migrace (#1809) nečekají na platbu | zátěž IBKR na 2 OCPU změří až #1856; do té doby server sbírá degradovaně (bod 8) |
  | B brána až s IBKR po zaplacení | měří plnou zátěž najednou | server i migrace stojí do platby |
  | C bez brány | nic se neměří | přetažené minuty by se ukázaly až v provozu (ztracená minuta ES i NQ) |

  **Dodatek 1. 12. 2026 (F6 krok B, #1803):** brána je **splněna**. Měřila se seance po 30. 11.
  (390 minut RTH): server bral data z tasty, Gateway běžel na druhém username bez subskripce
  a PC zůstalo beze změny. Výsledky (ADMIN-MANUAL kap. 14):
  - cyklus celého řetězce p95 32,6 s, max 46 s;
  - 0 přetažených a 0 ztracených minut ES i NQ;
  - CPU hostitele v konzoli Oracle P95 po hodinách 33–80 % (rezerva 5 p. b.);
  - RAM 36–43 %, swap 0;
  - IB Gateway bez pádu.

  Plán B netcup ani placené OCPU nejsou potřeba a `JAVA_HEAP_SIZE` ani limity `cpus:` se
  nemění. Zátěž sweepu přes IBKR dál přeměří #1856. Výsledek je zapsaný v Rozhodnuto 1. 12.
  v #1094 spolu s volbou „server trvale aktivní“ (B s podmínkou): migrace #1809 až po #1856
  a zaplacení subskripce. Ta volba mění variantu A v tabulce výše („migrace nečeká na platbu“).
  Zapisuje ji bod 12.
- **Místo:** boot volume 200 GB; server drží data i repo (~2× data), růst ~5,2 GB/měs. →
  měření komprese parquetů #1855 (dodatek ADR-0029) před první zálohou do repa (#1804),
  hlídka místa #1567.

### 12. Dodatek 1. 12. 2026: server trvale aktivní po migraci (varianta B s podmínkou, #1926)
Brána F6 je splněna (bod 11). Vlastník 1. 12. v #1094 zvolil **B s podmínkou**. Server
v prohlížení by byl nečinný: 24. 11. bez sběru měl CPU 2,1 % a paměť 12,5 %, tedy pod prahem
Always Free (bod 1). A pravidelné přepínání sběru (bod 5) je nejsložitější část epiky.

**Cílový stav po migraci (#1809)** nahrazuje „dva rovnocenné stroje“ z bodu 2:

| | Server | PC |
|---|---|---|
| Sběr (engine, news-engine, IB Gateway) | ano: druhý username, tasty jako fallback | ne (prohlížení); nouzově převezme sběr |
| Zápis uživatelských dat | ano | ne (API 409, UI vypnuté prvky) |
| Noční joby, Telegram, zdroje zpráv | ano | ne |
| Automatická záloha | do repa serveru (bod 7) | ne; kopie snapshotů serveru na T7 (#1805) |
| Čtení | ano | ano, z poslední synchronizace |
| Vývoj, testy nad reálnými daty | ne (#1854) | ano |

**Do migrace (podmínka):**
- PC je aktivní jako dnes: IBKR hlavního username, Telegram, zdroje zpráv, noční joby,
  zálohy PC (#1804).
- Server běží dál jako **test**. Sbírá (tasty a druhý username bez subskripce), ale bez
  Telegramu a klíčů zdrojů zpráv. Jeho data se do PC neslučují a před migrací se odloží
  stranou (#1809 krok 1).
- Výjimka z pravidla „sbírá vždy jen jeden stroj“ platí jen pro tento test. Server má do
  migrace roli `active` (vlastník 2. 12., varianta A níže).

**Podmínka migrace:**
- Migrace #1809 proběhne až po **zaplacení subskripce druhého username** a **splněné bráně
  F24 #1856** (sweep přes IBKR na 2 OCPU).
- Mění variantu A tabulky brány v bodě 11 („server a migrace nečekají na platbu“). Na platbu
  teď čeká migrace, server sám ne.
- Odchylka od R5 a R1 (bod 8) tím skončí **před** migrací, ne po ní. PC sbírá z IBKR hlavního
  username, dokud server nemá vlastní data IBKR.

**Hlavní username nikdy na server** (beze změny, bod 8). Vlastník 1. 12.: „hlavní účet mám
přihlášený na lokálním PC, na serveru ho přihlašovat nechci“.

**Telegram a zdroje zpráv:**
- Po migraci běží jen na serveru, tak jako dnes na PC.
- Tajemství Telegramu a klíče zdrojů zpráv (Alpaca, Finnhub, Gemini) vloží vlastník na server
  přes SSH při migraci.
- `.env` PC je ponechá, protože je potřebuje nouzové převzetí. V prohlížení je PC nepoužívá
  (role, #1847).

**Synchronizace (bod 4):**
- Běžně jde jen server → PC („Stáhnout data ze serveru“, PC v prohlížení).
- Opačný směr PC → server se používá jen jako krok migrace (#1809) a návratu po nouzi (níže).
- Samostatné tlačítko „Nahrát data na server“ v bloku Stroj odpadá (#1852). Kód obou směrů
  zůstává jeden (#1851).

**Přepnutí (bod 5) se zužuje na nouzový postup (#1808):**
- *Nouzové převzetí sběru PC:* server nesbírá nebo je nedostupný → z PC ručně „Převzít sběr
  na PC“ s epochou max + 1 (bod 6). Je-li server dosažitelný, jde nejdřív do prohlížení
  a dorovná se (bod 5, kroky 1–3). Jinak se nedorovnává a mezera = doba výpadku.
- *Návrat na server po nouzi* jde touž cestou jako migrace: PC → server (předsynchronizace,
  PC do prohlížení, dorovnání, server aktivní). Cíl mezery ≤ 4 min platí pro tento směr.
- Pravidelné přepínání sběru oběma směry jako běžná funkce odpadá.
- Pojistka dvou aktivních (bod 6) platí beze změny. Do migrace ale nesmí shodit test serveru
  (oba stroje aktivní); jak, navrhne #1808.

**Zálohy (bod 7):** beze změny. Do migrace zálohuje aktivní PC na T7 (#1804). Po migraci
zálohuje server do svého repa a PC kopíruje jeho snapshoty na T7 (#1805).

**Nečinnost (bod 11):** server je do migrace aktivní jako test a po ní aktivní. V prohlížení
bývá jen v nouzi, jen tehdy hrozí nečinnost. Hlídka nečinnosti (F9b #2011, oddělená od #1806 14. 12.) platí beze změny.

**Dopad na fáze #1094:**

| Fáze | Změna |
|---|---|
| F11 #1808 | nouzové převzetí sběru PC a návrat na server, pojistka dvou aktivních s výjimkou testu; bez pravidelného přepínání oběma směry |
| F12 #1809 | „Začíná po“ navíc F24 #1856 a zaplacená subskripce; tajemství Telegramu a zpráv na server; dohled 7 dní s nácvikem nouzového převzetí a návratu místo „server → PC → server“ |
| F17 #1849 | rozsah beze změny; hodnota hlavně pro restart a nasazení na témže stroji, migraci a návrat po nouzi |
| F19 #1851 | hlavní směr server → PC; PC → server jen jako krok #1808 a #1809, bez samostatné akce |
| F20 #1852 | PC v prohlížení: „Stáhnout data ze serveru“ a „Aktualizovat PC na verzi serveru“; nouze: „Převzít sběr na PC“ s potvrzením, v nouzi „Vrátit sběr na server“; bez „Nahrát data na server“ a pravidelného „Přepnout sběr“; upozornění nečinnosti jen při serveru v prohlížení |
| F21 #1853 | rozsah beze změny; banner a připomínka při startu PC jsou po migraci běžný stav PC. Od 17. 12. rozdělená (Rozhodnuto 17. 12. v #1094): F21a #1853 role v klientu, strážce zápisu a banner; F21b #2027 přepínač IBKR a přihlášení; připomínka při startu PC ve F20 #1852 |
| F24 #1856 | na kritické cestě k migraci, P1 (vlastník 2. 12.; dosud „po zaplacení“, P2) |

**Role serveru do migrace** (F15 #1847 začne roli číst; bootstrap #1802 dal serveru
`viewer`, dnešní engine ji nečte a sbírá). **Vlastník 2. 12.: A.** Před nasazením enginu
s #1847 na server se jeho `instance.json` přepíše na `active`:

| Varianta | + | − |
|---|---|---|
| **A `active` jako výjimka testu (doporučeno)** | server sbírá dál jako dnes; nečinnost nehrozí; kvalita dat server × PC jde měřit dál (#1803) | do migrace dva aktivní stroje; Telegram a klíče zpráv na serveru dál chybí (`.env`), pojistka #1808 musí výjimku znát |
| B `viewer` podle bootstrapu | jeden aktivní stroj bez výjimky | po nasazení F15 server přestane sbírat: CPU ~2 % a paměť ~12 % (24. 11.) → riziko zastavení instance Oracle; test do migrace odpadá |
| C F15 na server do migrace nenasazovat | nic se na serveru nemění | verze serveru a PC se rozjedou (#1807 chce stejnou verzi všech služeb); F16 a další nejde na serveru ověřit |

Zamítnuto 1. 12. (vlastník: „B s podmínkou“):
- A, dva rovnocenné stroje s pravidelným přepínáním (bod 2 A, bod 5): nejsložitější část
  epiky a server v prohlížení nečinný;
- engine serveru přes Tailscale na IB Gateway PC: server by závisel na zapnutém PC a sdílel
  100 lines s PC. Mobil na hlavním username by shodil feed i serveru a obcházelo by to
  pravidlo hlavního username;
- dva souběžné sběry (bod 2 C).

### 13. Dodatek 6. 12. 2026: služba `ops` jako krátkodobý kontejner, připojení repa (F7a #1804)
Zapisuje rozhodnutí vlastníka z 6. 12. 2026 v #1094 (v chatu „1. A 2. A 3. A 4. A“ a k heslu
repa B) a nález téhož dne. Bod 7 platí dál, mění se jen to, jak `ops` běží a kdy se připojí repo.
- **Spouští plánovač stroje, ne stálý proces (1 A).** `ops` je služba compose s profilem `ops`
  bez `build:`; `docker compose up` ji nespouští. Na PC ji ve 23:15 pustí úloha hostitele
  `GEXLens backup-nightly` přes `docker compose run --rm` v revizi image běžícího API, na
  serveru časovač systemd (F7b #1805). O přeskočení, 72 h a chybách rozhoduje Python
  v kontejneru (`gexlens_api.ops`), stav je v `data/local/backup_status.json`
  a `GET /backup/status`. ~~Stálý proces `ops` a jeho verze v `/instance` přibudou s #1851, kde
  ho API poprvé potřebuje.~~ Nevzniknou ani
  s #1851 (dodatek 22. 12. níže, 2 A). Zamítnuto B: stálá služba s plánovačem v procesu na serveru
  a k tomu úloha hostitele na PC (dvě cesty k témuž, proces bez práce do #1851).
- **Záloha serveru s F7b (2 A).** *(Repo, práva a `restic init` přesunul dodatek 22. 12. do F19a
  #1851, F7b zbývá časovač.)* Časovač, práva repa pro uid 10001 a `restic init` na serveru
  řeší F7b #1805 spolu s rozporem cesty repa (`/srv/gexlens/restic` v #1804 × `/srv/restic/repo`
  v ADMIN-MANUAL kap. 14). Do té doby server hlásí „nenastaveno“. Repo na T7 tak vzniká
  první, takže F7b zakládá repo serveru s `restic init --from-repo <T7> --copy-chunker-params`
  (obráceně, než předpokládal #1804), ať `restic copy` deduplikuje.
- **Repo na T7 bez hesla (B).** Vlastník: „Chci repo bez hesla (B). T7 neztratím.“ Repo se
  zakládá `restic init --insecure-no-password` a každé volání restic nese týž přepínač
  (`Restic._argv` v `gexlens_api.ops`; restic 0.20 na to proměnnou prostředí nemá). Kdo má T7,
  přečte `data/` i dump PG (deník, anotace, setupy, verdikty); tajemství v záloze nejsou
  (konfigurace F2 je bez nich, `secrets/` leží mimo `data/`). Repo založené s heslem restic
  odmítne kódem 12: chyba ve stavu a upozornění, záloha nic nezapíše. Heslo repa serveru
  rozhodne F7b #1805 *(dodatek 22. 12.: repo serveru je bez hesla)*; `restic copy` jde i mezi repy s různým heslem a deduplikaci drží
  `--copy-chunker-params`. Zamítnuto A (doporučené): heslo v `secrets/` a ve správci hesel;
  chrání data při ztrátě T7, ale bez hesla je záloha nečitelná a restic ho obnovit neumí.
- **Cache hashů `--meta-dir` (3 A, #1893):** podle cesty, velikosti a `mtime_ns`
  v `data/local/`; změřeno na PC v kontejneru s 1 CPU 16 539 souborů / 11,30 GB, hashování
  všeho 418 s. Zamítnuto B (cache až v #1851) a C (manifest bez hashů dat).
- **restic 0.20.0 (4 A)** z oficiálního vydání, SHA-256 amd64 i arm64 zafixovaný
  v `docker/python.Dockerfile` a ověřený `sha256sum -c` při buildu. Zamítnuto 0.19.1.
- **Nález: Docker Desktop zdroj bind mountu založí sám.** Ověřeno 6. 12. 2026 pokusem: chybějící
  adresář vznikne i s `bind.create_host_path: false` v compose a i přes `docker run --mount`;
  jen chybějící písmeno disku skončí chybou. Formulace #1804 „mount s `create_host_path:
  false`“ proto sama nic nezaručuje. Hranici bodu 7 drží úloha hostitele: repo připojí
  (`compose.backup-repo.yml`) jen tehdy, když adresář z `GEXLENS_BACKUP_REPO` už nese soubor
  `config` repa restic (zapíše ho jen `restic init` vlastníka); relativní cestu a kořen disku
  odmítne. Kontrola běží těsně před `docker compose run`, zbývá okno ~1 s pro výměnu disku.
  Kód repo nezakládá nikdy.

**Dodatek 22. 12. 2026 (F19 #1851):** zapisuje rozhodnutí vlastníka 22. 12. v #1094 a mění tři
odrážky výše (stálý proces `ops`, záloha serveru s F7b, heslo repa serveru).
- **Repo serveru zakládá F19a #1851 bez hesla (1 A).** Jako repo na T7: `restic init
  --insecure-no-password --from-repo <repo záloh PC> --from-insecure-no-password
  --copy-chunker-params` z PC přes sftp, repo záloh PC (dnes T7) jen pro čtení.
  - Odpoledne 22. 12. vlastník potvrdil kanál sftp (1 A; zamítnuto B restic rest-server jako
    další stálá služba a cizí image, C sdílená složka SMB/NFS přes tailnet) a založení z PC
    s parametry chunkeru z repa záloh PC (2 A; zamítnuto B založit na serveru bez parametrů:
    první kopie F7b by stáhla a uložila historii podruhé, řádově 10 GB). Místem záloh serveru
    je disk serveru; místo záloh PC nastavit v aplikaci je zadání #2080. Spouští to ručně vlastník nebo session po dotazu
  (`python -m gexlens_api.ops peer-restic init …`), kód repo sám nezakládá ani tady.
  - Práva: repo `/srv/restic/repo` 2770 `restic:gexlens` (gid 10001 = kontejnery) a uživatel
    `restic` ve skupině `gexlens`. `ops` serveru (uid 10001, `compose.server.yml`) i PC přes
    sftp tak čtou a zapisují soubory toho druhého. Restic ≥ 0.14 podle práv souboru `config`
    zakládá nové soubory skupinově čitelné; po `init` srovná práva bootstrap.
  - Z PC jde do repa sftp s klíčem a `known_hosts` z `secrets/peer-sftp/`
    (`compose.peer-sftp.yml`, `StrictHostKeyChecking=yes`, `BatchMode=yes`). Adresa je host
    z `peer_url` nastavení stroje (bod 3), žádný druhý klíč konfigurace.
  - F7b #1805 zbývá časovač noční zálohy serveru a kopie snapshotů na T7. Heslo repa serveru
    tím odpadá: kdo má na serveru root nebo klíč `restic`, přečte zálohu, ale stejně tak už
    teď přímo `data/` a PG serveru.
  - Zamítnuto B: heslo v `secrets/` obou strojů. Bylo by to další tajemství na dvou strojích
    a data na témže disku stejně nechrání.
  - Zamítnuto C: celé F7b před F19. Do historie na T7 by se míchala testovací data serveru,
    přitom data serveru se do PC neslučují.
- **Snímek teď z požadavku, bez stálého procesu (2 A).**
  - PC pošle s `GEXLENS_PEER_TOKEN` (hodnota `GEXLENS_API_TOKEN` serveru) stávající
    `POST /instance/requests {kind: sync_snapshot}`.
  - Jednotka systemd `.path` podle vzoru služby Gateway (#1850) spustí krátkodobý `ops`
    (`cpus: 1.0`, image v revizi běžícího API) a výsledek s id snímku jde do stavu požadavku
    (F19b #2067). Průběh obnovy ponese `GET /sync/status` (F19c #2068).
  - Nové POST endpointy synchronizace nevzniknou. Verze `ops` v `/instance` zůstává `null`:
    `ops` běží v image API, jeho revize je revize API.
  - Ověřeno 22. 12. (`docker stats` na serveru): stálý Python kontejner drží ~290–330 MiB
    (api 334 MiB, news-engine 287 MiB). Na PC by ubral z ~1,9 GiB volných ve VM Dockeru.
    Start krátkodobého kontejneru trvá sekundy proti minutám snímku.
  - Zamítnuto B: stálá služba `ops` s vlastním API na obou strojích. Trvale by zabírala RAM,
    repo a klíč by byly trvale připojené a nasazovací skripty by měly službu navíc.
- **Opačný směr PC → server jako F19d #2069 těsně před F11 #1808 (3 A).** Tvar použití
  rozhodne F11. Obnova na PC se ověří naživo až po migraci F12 #1809, bez dev stacku (4 B).

## Důsledky
- PC zůstává do první migrace (#1809) beze změny chování: výchozí role aktivní, stejné joby,
  stejné úlohy hostitele. Úlohy hostitele se řídí rolí (#1857).
- Každá služba, která zapisuje nebo posílá upozornění, se ptá na roli stroje (#1847, #1848);
  nový zapisovatel bez dotazu na roli je chyba.
- Data se nemažou: výměna DB nechává pojistnou DB, `data/` se jen přepisuje změněnými
  soubory, data serveru z doby testů se před migrací odloží stranou (#1809).
- Pravidla AGENTS.md platí na obou strojích: 100 lines, obchodní den (`is_trading_session`),
  hlídače dat jen při otevřeném trhu, tajemství jen jménem. Nové jsou dvě věci: hlídače dat
  běží jen na aktivním stroji (bod 2) a server do zaplacení subskripce dočasně odchyluje od
  R5 a R1 (bod 8).
- Rozhodnutí, která přijdou s měřením: komprese (#1855), brána F6 (#1803), přeměření s IBKR
  (#1856). Každé jde jako dodatek tohoto ADR nebo ADR-0029.

## Zamítnuto a mimo rozsah (YAGNI)
- souběžný sběr na obou strojích a slučování dat (bod 2 C);
- automatické převzetí sběru PC a přepínání z mobilu (bod 5 B, C);
- umělá zátěž, veřejná IP s 80/443 a Let's Encrypt, Terraform, nový compose nebo jiná DB;
- placení subskripce druhého username (rozhoduje vlastník, pak #1856);
- MCP na hostingu (#1407), cloudové sessions (#1662), Cloudflare Access.

Souvisí: #1094, #542, #737, #1099, #1566, ADR-0001, ADR-0024, ADR-0025, ADR-0029, ADR-0047.
