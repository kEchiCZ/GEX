# Poučení z chyb a oprav (lessons learned)

Živý log toho, co se v GEXLens pokazilo, jaká byla **skutečná** příčina a co ji odhalilo — aby se
totéž nestalo podruhé. Není to changelog ani seznam bugů (ty jsou v issues); je to seznam **vzorců
chyb**, hlavně diagnostických a provozních.

**Jak používat**
- **Před laděním** každého problému projít sekce 1–3 (symptom se často opakuje pod jiným jménem).
- **Po každé opravě** s netriviální příčinou přidat záznam: `datum — symptom → příčina → co ji
  odhalilo → prevence`, odkaz na issue. Nejnovější nahoru v rámci sekce.
- Když se poučení opakuje nebo zobecní, **povýšit** ho na pravidlo v `AGENTS.md` (1–2 řádky) nebo
  na automatickou kontrolu (test, skript v `scripts/`, hook) — a tady nechat jen odkaz.
- Jeden fakt na záznam, stručně. Nepsat sem, co už říká kód, ADR nebo git log.

---

## 1. Provoz (Docker, deploy, git)

- **2026-12-28 — ošetřená přechodná chyba s tracebackem vrátila nasazení serveru (#2128).**
  Kontrola nasazení bere každý `Traceback` v logu za pád enginu. IV rank logoval `logger.exception`
  i pro IBKR bez spojení a HTTP 500 tastytrade, engine přitom běžel dál, a server se vrátil na
  předchozí revizi. Navíc job dělal jeden pokus za seanci, takže přechodná chyba nechala řadu dne prázdnou.
  → Přechodnou chybu zdroje (spojení, timeout, HTTP 5xx) logovat jako varování bez tracebacku
  a zkusit znovu; traceback jen pro chybu kódu nebo dat.
- **2026-12-27 — trvalé odmítnutí vypadalo jako přechodná chyba, tasty stálo 40 h (#2103).**
  Po vynuceném resetu hesla tastytrade vracela obnova tokenu `400 invalid_grant`. Log nesl jen
  `400 Bad Request` s tracebackem, každou minutu stejně jako výpadek sítě, a tělo odpovědi s kódem
  se nelogovalo. Hlídače čekaly na ticho a odpojený stream za ticho nepovažovaly.
  → U chyby z cizího API logovat kód a popis z těla (bez tokenů) a stav, který se sám nespraví
  (neplatný grant, odvolaný přístup), držet jako stav s vlastním alertem. Takový alert reaguje
  na výslovné odmítnutí, ne na ticho, a proto platí i při zavřeném trhu (výjimka v AGENTS.md).

- **2026-12-26 — heslo k PG bylo čitelné ve výpisu procesů (#2105).**
  Noční `walkforward-nightly.ps1` složil URL databáze z `GEXLENS_PG_PASSWORD` a předal ji Pythonu
  argumentem `--db`. Skript hodnotu nikam nevypisoval, takže pravidlo „obsah `.env` se nevypisuje“
  vypadalo splněné. Argumenty procesu jsou ale po celou dobu běhu čitelné ve výpisu procesů
  s příkazovou řádkou: 25. 12. se tak heslo dostalo do výstupu nástroje, který před testy
  kontroloval běžící procesy.
  → Tajemství se procesu předává prostředím, ne argumentem (`GEXLENS_HOST_DATABASE_URL` je výchozí
  `--db`); test hlídá, že noční skript `$dbUrl` argumentem nepředává. Běžící procesy kontrolovat
  bez příkazových řádek (`tasklist` bez `/V`).
- **2026-12-23 — `os.replace` přes bind mount Docker Desktopu není atomický pro čtenáře z jiného kontejneru (#1528, #1562).**
  Engine zveřejňuje partice přes `.tmp` + `os.replace`, v jeho kontejneru tak částečný soubor nevznikne.
  API a news-engine čtou tytéž soubory přes bind mount a ve chvíli výměny čtení selže čtyřmi způsoby:
  `FileNotFoundError` (soubor při `exists()` byl, při čtení ne), errno 61 „No data available“,
  „Page was smaller“ a „Couldn't deserialize thrift“. V uložených logech news-enginu 10. 10.–4. 11. 16×,
  v API 1× (HTTP 500 na `/candles`). News-engine místo dne vracel prázdný seznam a ten šel do cache.
  → Čtení partice z jiného kontejneru jde přes `storage/partition_read.read_replaced` (omezené
  opakování, pak výjimka). Chybějící partice (`exists()`) je den bez dat, chyba čtení je výjimka
  a selhané čtení se necachuje.
- **2026-12-21 — restart kvůli heslu PG znovu vytvořil kontejnery a s nimi zmizely jejich logy (#1896).**
  Po výměně hesla šel restart přes `docker compose up`, který kontejnery znovu vytvořil. `docker logs`
  patří kontejneru, takže zmizel log enginu PC od so 19. 12. 14:19 do po 21. 12. 14:57 SEČ a log
  serveru od 18. 12. Deploy skript log před nasazením ukládá, ruční `compose up` ne. Na serveru navíc
  rotace (`max-size 20m × 3`) drží jen ~7 h, protože většinu řádků tvoří `Error 354/10090` (#2065).
  → Před každým `docker compose up`, který kontejner znovu vytvoří (změna `.env`, hesla, image nebo
  compose souboru), uložit `docker logs <kontejner>` do `data/logs/<služba>-<YYYYMMDD-HHMM>-<rev>.log`.
  Na serveru hned, starší řádky rotace přepíše.
- **2026-12-16 — cykly NQ ≥ 45 s jen večer: buffer partic pod denní velikostí a znovunačtení přes `to_pylist` (#1782, #1786).**
  Šestý výskyt vzorce „minutový cyklus“ a třetí s GIL (po #1701 a #1695). Od ~18:45 UTC měly dnešní
  partice v Arrow víc než strop bufferu 400 MB (14. 12. celkem 510 MB). Minutové zápisy jdou
  po particích dokola, takže LRU vyhazovalo právě tu, do které se za chvíli psalo: ve 20 h
  1 476 partic a 5,9 GB za hodinu. Každé znovunačtení šlo přes `to_pylist()` kvůli dedupu
  (2,8 s u 180 tis. řádků, lag smyčky 2,2 s) a první zápis pak přepočítal klíč převodem času
  s časovou zónou na text (2 s u 590 tis. řádků, s int64 0,19 s). Stojící smyčka nezpracuje ticky,
  `fetch_quote` měří svůj limit 4 s hodinami smyčky, a kontrakty sweepu ES proto šly do repairu
  (sweep 11,6 s místo 5,5 s). NQ čeká na celý cyklus ES. Ráno, s malými particemi, nic z toho nebylo
  vidět. Odhalil to rozklad iterace na fáze z řádků „Cyklus“ po hodinách
  (`scripts/measure_cycle_phases_1786.py`) a měření znovunačtení na kopii partice v kontejneru
  (`scripts/measure_partition_reload_1782.py`). → Cesta, která běží po každé evikci, musí být
  vektorová. Kontrola, která je skoro vždy prázdná (dedup), se nejdřív zeptá v Arrow
  (`count_distinct`) a do Pythonu jde jen nález. Čas s časovou zónou se do klíče nebo textu
  nepřevádí přímo, ale přes int64. Strop paměti se porovnává s velikostí dne na jeho konci,
  ne s ránem, a smyčka hlásí svůj lag sama (řádek „Lag smyčky asyncio“).
- **2026-12-08 — deploy skript na serveru: stará verze po vlastním `git pull` a bez práv k `data/logs` (#1968, opraveno v #1807).**
  `deploy-engine-offhours.ps1 -Server` dělal `git pull` až uvnitř sebe. Pull změnil i samotný skript,
  ale v paměti dál běžela stará verze: záloha image proběhla podle logiky před #1939 a rollback tag
  ukazoval na jinou revizi, než běžela. Pak skript spadl na zápisu `data/logs`, protože `data/` na
  serveru patří uid kontejnerů a `gex` do ní nesmí. Na PC obojí nebylo vidět. → Skript, který si
  sám aktualizuje kód, se po změně spustí znovu, nebo pull dělá volající předem (`deploy-server.ps1`).
  Adresář, do kterého na serveru zapisuje hostitel, zakládá bootstrap se skupinou kontejnerů
  (vzor `data/local`), ne až skript za běhu.
- **2026-12-14 — kontejner IB Gateway `running` týden, ale JVM zaseklá a nikdo o tom nevěděl (#1985, #1992).**
  Od 1. 12. na serveru java 160–190 % CPU, žádný řádek IBC a engine 1 234× za den `API connection
  failed: TimeoutError()`; služba Gateway viděla jen `docker compose ps` = `running`. Jádro přijímá
  TCP spojení i za zaseklou JVM, takže ani kontrola portu nestačí (správce gnzsnz/ib-gateway-docker,
  diskuse #124). → Živost služby měřit jejím vlastním protokolem (úvod připojení TWS API: verze
  serveru, bez clientId), ne stavem kontejneru ani otevřeným portem. Test atrapou: `TcpListener`
  bez `Accept` napodobí zaseklou JVM (spojení přijato, odpověď nepřijde).
- **2026-12-14 — odstup 15 min mezi pushi IB Key stál na jednom měření (#1995).**
  Limit pushů (#1976) bral „dialog 2FA visel 12–14,5 min“ z jediné noci 29. 11. Log 13. 12. ukázal
  1 026 s (17,1 min) a dialog 3. pushe ještě otevřený, když ho služba po 15 min zastavila.
  → Časový limit odvozený z jednoho vzorku nahradit událostí, když ji systém loguje (IBC:
  `Second Factor Authentication; event=Closed`), a čas nechat jen jako pojistku; log číst od startu
  nové JVM, ne od chvíle před zastavením staré (ta může zalogovat zavření svého dialogu).

- **2026-12-13 — předfiltr v SQL zpomalil denní cestu 4× (#2002): `OR` z `NOT EXISTS` plánovač hashuje z celé tabulky.**
  Předfiltr vyhodnocení predikcí „aspoň jedno okno z 8 bez outcome“ (`OR` osmi `NOT EXISTS`) zpomalil
  dávku 5 000 predikcí z ~1 s na 5,2 s a denní cestu z 16 s na 64 s. `EXPLAIN ANALYZE` ukázal
  u každého okna `hashed SubPlan` se Seq Scan 3,7 M outcomes (8 × ~0,5 s). Dotaz s `IN (SELECT … LIMIT)`
  dostal jiný plán (per řádek přes PK), takže zkouška na ručně napsaném dotazu klamala.
  → Výkon dotazu měřit s parametry jako v produkci (dlouhý `IN` seznam dávky), ne s ruční náhradou.
  U korelovaného poddotazu v `OR` přidat rozsah klíče dávky (`prediction_id BETWEEN první AND poslední`):
  výsledek nemění a hash se staví jen z dávky přes PK (0,48 s na dávku, denní cesta 7 s).
- **2026-12-13 — hlídač Dockeru soudil zdraví produkce jen podle CLI (#1813, #1834, #1565, #1779).**
  - **Symptom:** 17. 11. pět planých restartů běžícího Dockeru (stav `unknown`), 22 planých `hung`
    od 24. 11., a naopak 12. 11. tři hodiny bez sběru a bez upozornění.
  - **Příčina:** CLI na hostiteli lže oběma směry. Při nedostatku paměti `docker info` ani
    `docker desktop status` neodpoví, ač engine cykluje. Se zastaveným enginem (plný C:)
    `docker info` skončí kódem 0, ač nic neběží. Hlídač přitom nečetl výstup, který chrání.
  - **Odhalilo:** log enginu (cykly ES a NQ každou minutu v čase planých poplachů) a `docker ps`
    s chybou daemonu v čase, kdy hlídač hlásil „Docker zase odpovídá“.
  - **Prevence:** hlídač měří chráněný výstup, tedy `GET :8010/status` z hostitele, a CLI bere jen
    jako druhý signál. Restart při `unknown` až na druhém průchodu. Volné místo na C: se hlídá.

- **2026-12-11 — služba Gateway po rebootu nezapsala `gateway_state.json` (#1850).**
  - **Symptom:** server 11. 12. 02:09 spustil Gateway, ale služba skončila `PermissionError` na
    `data/local/gateway_state.json.<pid>.tmp` a `GET /instance` dál hlásil `stopped / ibkr_off`.
  - **Příčina:** `docker/entrypoint.sh` (#542) při **každém startu** kontejnerů engine, api a
    news-engine předá vše v `data/` s jiným vlastníkem **nebo skupinou** na `10001:10001`.
    Bootstrap dal `data/local` a `data/reports` skupinu `gex` (2775). Reboot ve 23:06 skupinu vrátil
    na 10001, setgid zůstal a uživatel `gex` ztratil zápis.
  - **Co to odhalilo:** až první zápis stavu po rebootu. Testy jen textové a AC 1 běžel před prvním
    restartem kontejnerů po bootstrapu.
  - **Prevence:** práva sdílených adresářů hostitel × kontejner stavět na tom, co entrypoint
    nechá být: skupina `gexlens` s gid 10001 na hostiteli, `gex` v ní, adresáře `10001:10001` 2775
    (test drží `APP_UID` bootstrapu i `RUN_GID` entrypointu). Zápis úlohy hostitele do `data/`
    ověřit i po `docker restart` kontejneru a zapisovat přes dočasný soubor a přejmenování: soubor
    od `gex` entrypoint převlastní a přepis na místě (`write_text`) by pak selhal.
- **2026-12-09 — příkaz obnovy z manuálu by na produkčním daemonu buildil (#1971).**
  - **Symptom:** ADMIN-MANUAL kap. 14 dával pro dev stack `restore.ps1 -ComposeFile compose.dev.yml`.
    Služby `compose.dev.yml` mají jen `build:` a image `gexdev-*` na PC nebyly, takže `docker compose
    run api` i závěrečné `up -d` by mimo pauzu Globexu sestavily image na produkčním daemonu.
    Odhalila to příprava testu obnovy F7a 9. 12. (#1804), ne běh.
  - **Vzorec:** compose službu s `build:` bez image na stroji při `run` i `up` sestaví: bez
    `image:` hned, s `image:` po neúspěšném stažení. Skript, který compose volá, tak dědí pravidlo
    „mimo pauzu se nebuildí“, i když sám nebuildí.
  - **Prevence:** `restore.ps1` před zastavením služeb volá `Get-ComposeBuildNeeded`
    (`scripts/lib/DockerHost.ps1`, test v `test_docker_host_lib.py`), image s `image:` stáhne
    (`docker compose pull` nebuildí) a se zbytkem skončí. Ověření zálohy bez dev stacku popisuje kap. 14 „Zkušební obnova ze snapshotu“.
    Vedlejší past: PowerShell bere české uvozovky „“ v řetězci ve dvojitých uvozovkách jako
    uvozovky a skript neprojde parserem. V hláškách skriptů je nepoužívej a před commitem skript
    zkontroluj parserem bez spuštění:
    `[System.Management.Automation.Language.Parser]::ParseFile($cesta, [ref]$null, [ref]$chyby)`.
- **2026-12-08 — Git Bash přepisuje argument začínající `/` na cestu Windows (#1858).**
  - **Symptom:** `python scripts/prod.py api /instance` dostal cestu `C:/Program Files/Git/instance`.
    Stejně `cmd //c mklink /J .venv …` z handoff promptu skončil „Invalid switch - ".venv"“,
    protože `/J` se změnil na cestu.
  - **Vzorec:** MSYS v Git Bash (nástroj Bash v Claude Code) převádí argumenty nativních programů,
    které vypadají jako POSIX cesta. Python ani `cmd` původní text neuvidí.
  - **Prevence:** CLI s cestou API bere i zápis bez lomítka (`api status`) a přepsanou cestu odmítne
    s návodem (`prod.cli_path`). Přepínače `cmd` z Git Bash pouštěj s `MSYS_NO_PATHCONV=1`
    (`MSYS_NO_PATHCONV=1 cmd /c mklink /J .venv "..\GEX\.venv"`).

- **2026-12-07 — produkce může být na serveru, ale `role` ji dnes neurčí (#1854).**
  - **Symptom:** F22 měla session naučit „produkce = aktivní stroj podle `/instance`“. Čtení
    7. 12. vrátilo `role: "active"` na PC (epocha 0) i na serveru (epocha 1). Podle role i vyšší
    epochy by session za produkci vzala server, který do migrace #1809 běží jen jako test.
  - **Vzorec:** výjimka testu (Rozhodnuto 2. 12. v #1094) porušuje invariant „aktivní je jen jeden
    stroj“, na který se stav stroje spoléhá. Tvrdá data platí až s vědomím, co je dočasná výjimka.
  - **Prevence:** AGENTS.md „Prostředí a porty“: do migrace je produkce PC, po ní stroj
    s `role: "active"`. Před prací na produkci ověř, který stroj to je; pravidla produkce
    (čtení, nasazení v pauze po dotazu) platí na obou strojích.

- **2026-12-06 — Docker Desktop založí chybějící zdroj bind mountu i s `create_host_path: false` (#1804).**
  - **Symptom:** #1804 a návrh F7a spoléhaly na to, že mount s `create_host_path: false` nezaloží
    adresář repa na T7, když disk chybí nebo je pod písmenem E: jiný disk. Pokus v pokusném
    projektu (`docker compose run`, pak i `docker run --mount`) adresář pokaždé založil; chybou
    skončil jen úplně chybějící disk (`mkdir Z:\…: The system cannot find the path specified`).
  - **Vzorec:** volba compose je jen požadavek na engine; Docker Desktop na Windows ji při
    sdílení souborů z hostitele nedodrží. Pojistka zápisu mimo povolené místo musí být mimo
    Docker.
  - **Prevence:** úloha hostitele připojí repo jen s hotovým repem (soubor `config`;
    `Get-BackupRepoState`, test v `test_docker_host_lib.py`), dodatek ADR-0063 bod 13.
    Chování mountu ověřovat pokusem na tomtéž Docker Desktopu, ne z dokumentace.
- **2026-12-06 — test s podvrženým `Register-ScheduledTask` zaregistroval skutečnou úlohu (#1804).**
  - **Symptom:** pytest volal `register-backup-nightly-task.ps1` s funkcí `Register-ScheduledTask`
    definovanou v testu; v Task Scheduleru pak byla skutečná úloha `GEXLens backup-nightly`
    s cestou do worktree (hned odregistrovaná).
  - **Příčina:** modul ScheduledTasks (CDXML) se načte automaticky při prvním `New-ScheduledTask*`
    ve skriptu a jeho funkce přepíšou dřív definovaný podvrh stejného jména.
  - **Prevence:** registrační skripty se v testech nespouštějí, kontrola je statická
    (`test_ops_task_registration.py`). Po testu, který se dotkne Task Scheduleru, ověřit
    `Get-ScheduledTask -TaskName 'GEXLens*'`.

- **2026-12-04 — pyarrow tiše ignoroval jména seznamových sloupců ve volbách kódování (#1338 C1).**
  Měření komprese #1855 i dodatek ADR-0029 tvrdily, že sloupce mimo float „si slovník nechávají“.
  Seznamové řady (profil, pole, žebřík, forward) ale neměly ani slovník, ani BYTE_STREAM_SPLIT.
  `pq.write_table` porovnává jména v `use_dictionary` a `use_byte_stream_split` s cestou listu
  Parquetu (`values.list.element`), ne se jménem sloupce, a nepasující jméno bez chyby přeskočí.
  Odhalila to až kontrola `metadata.row_group(i).column(j).encodings` po zápisu.
  → Volby kódování ověřovat v metadatech zapsaného souboru u každého `path_in_schema`, ne podle
  předaných jmen; u seznamu jmenovat cestu listu (`<jméno>.list.element`).
- **2026-12-03 — Python jako PID 1 v kontejneru SIGTERM ignoroval, `docker stop` ho vždy zabil SIGKILLem (#1849).**
  - **Symptom:** při návrhu `stop_grace_period: 120s` jsem tvrdil, že engine bez obsluhy SIGTERM skončí hned (výchozí akce). Nezávislý ověřovatel to vyvrátil: s delší lhůtou by `docker stop` před minutovou smyčkou, v prohlížení i po návratu pinem čekal 120 s.
  - **Příčina:** `docker/entrypoint.sh` končí `exec … python`, takže Python je PID 1 jmenného prostoru. Kernel procesu PID 1 nedoručí signál s výchozí akcí, dokud si na něj proces neinstaluje obsluhu (kromě SIGKILL a SIGSTOP). `/proc/1/status` enginu 3. 12.: `SigCgt` bez bitu SIGTERM. Engine tak při každém nasazení skončil až po 10 s SIGKILLem, uprostřed čehokoli.
  - **Co to odhalilo:** `docker exec gex-engine-1 grep -E 'SigCgt|SigIgn' /proc/1/status` a `docker inspect -f '{{.HostConfig.Init}}'`.
  - **Vzorec:** chování signálu se ověřuje v kontejneru, ne podle chování Pythonu mimo něj. news-engine obsluhu má, engine ne, a stejný image se choval různě.
  - **Prevence:** engine běží s `init: true` (tini jako PID 1 předá SIGTERM), test `test_stop_grace_period_pokryje_minutu_a_dopsani` hlídá `init` i lhůtu v `compose.yml`.

- **2026-12-03 — deploy skript by při pádu vrátil starší engine: záloha z lokálního `latest` (#1939).**
  - **Symptom:** před nasazením F16 #1848 běžel engine na `sha-feee11a` (ruční nasazení s pinem 1. 12.). Lokální `ghcr.io/kechicz/gex-python:latest` ale ukazoval na `c0b7c32`, tedy na poslední stažení bez pinu.
  - **Příčina:** `deploy-engine-offhours.ps1` dělal zálohu pro automatický návrat z `latest`. Kdyby nový engine nenaběhl, skript by bez dohledu vrátil engine bez oprav z 1. 12. a v noci by se sbírala čísla starou verzí.
  - **Co to odhalilo:** srovnání revizí lokálních tagů (`docker image inspect`) s kontejnerem (`docker inspect`) před spuštěním.
  - **Vzorec:** lokální tag je jen ukazatel. Po nasazení s pinem neříká, co běží. Je to stejná past jako `docker compose up -d` bez `--no-deps`, který podle zastaralého `latest` znovu vytvoří služby.
  - **Prevence:** co běží a na co se vrací, se bere z kontejneru (`Get-RunningImage` v `scripts/lib/DockerHost.ps1`). Test `test_deploy_zalohuje_bezici_engine_ne_latest` hlídá, že se to nevrátí, pravidlo je v AGENTS.md.
  - **Další nález z téhož nasazení:** s `-Force` skript psal „Trh zavřený“ i při otevřeném trhu. Opraveno ve stejném PR.

- **2026-11-25 — `docker compose config` vypsal do konzole heslo PG (#1800).**
  Kontrola sloučeného override (kam míří `/app/data`) šla přes `docker compose config | grep -A3`
  s filtrem `-v -i password`. `config` ale vypisuje rozvinuté hodnoty `.env` a `environment:`
  a heslo je i uvnitř `GEXLENS_DATABASE_URL`, které slovo „password“ neobsahuje. Filtr ho proto
  pustil. → `docker compose config` nikdy nevypisovat celé ani s filtrem na jména. Mounty ověřit
  přes `docker compose config --format json` a `jq` jen na `.services.<s>.volumes`, služby přes
  `config --services`. Totéž platí pro `docker inspect … .Config.Env`. Po úniku navrhnout rotaci
  (ADMIN-MANUAL kap. 14 „Tajemství“).
- **2026-11-25 — klient PostgreSQL 17 shodí obnovu do serveru 16 (`transaction_timeout`, #1800).**
  Lokální test obnovy z Windows (PostgreSQL 17 v `C:\Program Files`) skončil chybou `unrecognized
  configuration parameter "transaction_timeout"`. Dump i obnovu tam dělal klient 17, který pošle
  serveru 16 `SET transaction_timeout = 0`, a `pg_restore --single-transaction` skončí. → Dump a obnovu dělat klientem verze
  serveru: v image `gex-python` (klient 16), v CI krok s klientem 16 na PATH. Integrační test
  s PG na PC pouštět v kontejneru z image, ne z venv ve Windows.

- **2026-11-20 — `bootstrap.sh` zapsal konfiguraci zram a hlásil úspěch, swap ale běžel s výchozími lz4 / 256 MiB (#1802).**
  Konfigurace šla do `/etc/default/zram-tools` podle jména balíku, `zramswap` z zram-tools 0.3
  čte `/etc/default/zramswap` a chybějící soubor tiše nahradí výchozími hodnotami; kontrola
  `systemctl is-active` prošla. Na VM to odhalil až `zramctl`. Týž běh ukázal další dvě pasti
  idempotence: `stat %U` vypíše `UNKNOWN` pro uid bez jména (10001), takže porovnání vlastníka
  nikdy nesedělo, a `printf … | put_file` běží v subshellu, takže se změna nezapočítala do souhrnu.
  → Stav ověřovat na výsledku (zařízení, port, uid:gid číselně), ne podle zapsaného souboru
  nebo běžící služby; funkce, které mění globální stav skriptu, nevolat v rouře.
- **2026-11-20 — Tailscale SSH bere port 22 na adrese tailnetu, takže sftp-only uživatel v `sshd_config` by přes tailnet neplatil (#1802).**
  Návrh F5 chtěl pro restic `ForceCommand internal-sftp` a chroot v OpenSSH a zároveň `tailscale up --ssh`.
  Tailscale SSH ale spojení na port 22 z tailnetu obslouží sám (oprávnění z politiky tailnetu,
  `sshd_config` nečte) → omezení uživatele by se obešlo. Odhalilo to dohledání chování Tailscale SSH
  před psaním `bootstrap.sh`. → Omezený uživatel má vlastní port OpenSSH (2222) jen v tailnetu;
  u každého omezení přes `sshd` ověřit, kdo port skutečně obsluhuje.
- **2026-11-20 — OCI CLI v Git Bash zaplnil stderr chybou `Get-Acl … could not be loaded` (#1802).**
  OCI CLI na Windows ověřuje práva klíče přes `powershell.exe` 5.1; zděděný `PSModulePath`
  z PowerShellu 7 mu podstrčí moduly 7 a `Get-Acl` se nenačte (stejně selže i
  `oci setup repair-file-permissions`). Odhalil to první čtecí dotaz. → `scripts/server/oci-launch-retry.sh`
  na Windows `PSModulePath` ruší; práva klíče nastavit `icacls`. Platí pro každý nástroj, který
  z PowerShellu 7 nebo Git Bash volá Windows PowerShell 5.1.
- **2026-11-16 — VHDX Dockeru narostl z 33 na 74 GB za 4 týdny a disk D: měl 7,6 GB volných, protože úklid hledal rollback tagy podle starého jména (#1825).**
  Od #1139 se image stahují z GHCR a ruční nasazení tagují `ghcr.io/kechicz/gex-python:pre-*`.
  `docker-cleanup.ps1` ale vybíral regexem `\|gex-python:pre-`, takže je nikdy neviděl. Mazal jen
  pozůstatky lokálních jmen a hlásil „Úklid hotov, místo v pořádku“ i při VHDX 70 GB, zatímco
  19 image po ~1,1 GB zůstalo. Kompaktace to
  zakryla: vrací jen místo volné uvnitř VHDX, a když úklid nic nesmazal, neměla co vrátit. Odhalil
  to až alert `disk_low` a rozpad `docker system df -v` (UNIQUE SIZE na image). → Úklid podle
  jména se po přejmenování image tiše vypne. Při změně jména nebo registru image se prohledá každé
  místo, které podle jména vybírá (`grep -rn 'gex-python' scripts/`). Rostoucí VHDX při „místo
  v pořádku“ je signál ke kontrole výběru, ne klid.

- **2026-11-10 — job ve vlákně zastavil smyčku asyncio na 4–8,7 s, protože `to_pylist()` časového sloupce drží GIL (#1695).**
  Pátý výskyt vzorce „minutový cyklus“ (po #1337, #1646, #1701, #1713), druhý s GIL po #1701.
  FA validace a kalibrace ρ po finalitě OI běžely přes `asyncio.to_thread`, a dávka OI druhého
  instrumentu přesto nedostala ticky: 26. 10.–9. 11. až 224 kontraktů bez ticku a finalita NQ
  o ~31 min později, cyklus NQ 9. 11. ve 21:37 skončil 71 s po štítku. Příčinou nebylo pandas ani
  smyčka v Pythonu, ta GIL po 5 ms pouští. Byl to `to_pylist()` sloupce `ts_min`: 412 tis. časů
  s časovou zónou se převádí na `datetime` v jednom volání C, 4,6 s bez uvolnění GIL. Odhalila to
  sonda lagu smyčky (`sleep(0.05)`) při ručním volání jobu nad produkční particí, rozložená po
  krocích (`scripts/measure_fa_loop_lag_1695.py`). → Vlákno chrání smyčku jen před IO a před
  kódem, který GIL pouští. Nad celou particí (snímky, netflow) se sloupce nepřevádějí přes
  `to_pylist()` ani `to_pydict()`, časové hlavně ne. Filtruje a agreguje se v pyarrow compute
  (`group_by`, `unique`), do Pythonu jde jen výsledek po stranách a shoda se ověří proti staré
  funkci na produkčních datech. Nový job ve vlákně se měří sondou lagu, ne jen délkou.
- **2026-11-01 — test padal jen v den svého okna (#1728).** Test markerů zpráv měl pevné okno
  31. 10.–1. 11. 2026 a čekal prázdný výsledek, fixtura ale vkládá zprávy podle hodin běhu
  (`NOW − 1 h`, `NOW + 30 min`). Ten den spadlo CI každého PR, rerun nepomohl. → Test s pevným
  datem nesmí sdílet fixturu s řádky podle `now()`, nebo jeho okno musí ležet v minulosti, do které
  `now()` nepadne.
- **2026-10-28 — ztracená minuta počtvrté (po #1337, #1646, #1701): příčina v taktu smyčky, ne v jednom awaitu (#1713).**
  Hlavní smyčka pouštěla další iteraci `max(1, 60 − elapsed)` s po startu předchozí a štítek brala
  jako `floor(start)`. Fáze startů tak klouzala o každé přetažení kola. Když start přetekl přes hranici
  minuty, štítek skočil o 2 a minuta ES i NQ chyběla: 27. 10. 7 minut RTH po kolech s vedlejší
  expirací 60–71 s, 28. 10. 15:09 UTC po FA validaci ES, která kolo zdržela o ~25 s. Předchozí opravy
  odstranily jednotlivé dlouhé awaity, ale při nepříznivé fázi (28. 10. start v ~:59) ztratilo minutu
  každé další zdržení. Odhalil to rozbor fáze startů z řádků „runtime Cyklus“. → Periodickou smyčku se
  štítkem minuty řídit nástěnnými hodinami s pevnou fází (`CYCLE_PHASE_S`, `cycle_minute`), takže
  přetažení spotřebuje rezervu okna, ne štítek. U ztracené minuty měřit fázi startů, ne jen délku
  kola. Pravidlo „Minutový cyklus nečeká na nic delšího než sweep“ platí dál: rezerva okna není
  místo pro práci.
- **2026-10-26 — sběrače „jednou po settle“ v minutovém cyklu: potřetí stejný vzorec (#1701, po #1337 a #1646).**
  Gamma útes (`_fill_next_metrics`) a volatilitní režim čtou partice barů celé historie
  (`session_ranges`, 703 souborů). Běžely přes `await asyncio.to_thread` v cyklu instrumentu, takže
  ES i NQ každý všední den od nejméně 14. 10. ztrácely minuty 20:06–20:07 UTC (~68 s na symbol). Na
  díru se přišlo až při kontrole „minuty v levels“ u rollu (#1674), protože žádný alert minutu po
  settle nehlídá. Samotný přesun na pozadí by nestačil: smyčka v Pythonu přes ~800 tis. barů držela
  GIL ~17 s CPU na symbol a ve vlákně by brzdila sweep i dávky OI jako #1695. → Práci, která cyklus
  zdržuje, nejdřív změřit (wall i `process_time`). CPU-bound smyčku převést na vektorové operace
  pyarrow a teprve pak ji pustit z cyklu (`_settle_jobs_task`, vzor `_oi_jobs_task`). Výsledek
  ověřit shodou se starou funkcí na produkčních datech. Díry v minutových řadách hledat i v pevném
  denním čase, nejen v rytmu jobu.
- **2026-10-26 — čtení OI od 00:00 UTC se přeskakovalo, protože „den má řádky“ počítalo i tasty (#1609).**
  Zkratka „platný snímek dne“ se ptala `days()`, které původ nerozlišuje. Tasty (#828) zapíše řádky dne v první
  minutě UTC dne, takže IBKR čtení od půlnoci proběhlo z 28 dnů jen u ES 13× a u NQ 5×. Sekundár
  pak jel do publikace na fallbacku a Forward GEX dne nevznikl. Je to zrcadlo #1605, kde pokrytí bralo tasty
  řádky jako IBKR. → „Hotovo zdrojem X?“ se ptá jen na řádky původu X (`captured_at`, `captured_ts`),
  „má den data?“ (alerty) na jakékoli řádky. Když zkratka mizí, přenést i její vedlejší účinky (tady
  propsání uložené α). `oifilled` jako důkaz nestačí, protože fill nesou i křídla mimo obálku IBKR. Stopu
  nechávají logy enginu (`scripts/measure_oi_midnight_1609.py`).
- **2026-10-23 — oprava souběhu jen na jedné ze dvou cest k témuž čtení IBKR (#1674, #1649).**
  #1646 přesunul obnovu OI archivu z minutového cyklu po dávkách mezi cykly. První archiv po
  založení pipeline ale dál četl celý průchod naráz jako task na pozadí (#1208). Po rollu v settle
  ve 20:01 UTC tak běžel souběžně u ES i NQ a se sweepy nových pipeline. Dávky trvaly 23 s místo
  ~4 s a lag smyčky asyncio byl 8,08 s. Hlídač heartbeatu (timeout 15 s) ve 20:02:24 shodil zdravé
  spojení a minuta 20:02 chyběla. Odhalil to řádek dávky s lagem smyčky (#1650 D1) při měření v RTH.
  → Jedno čtení IBKR má jednu cestu: i první archiv jde po dávkách mezi cykly (`start_oi_archive`).
  Při opravě souběhu hledat všechny cesty k témuž IO, ne jen tu, kde se symptom ukázal. Hodnotu
  konfigurace ověřit v běžícím kontejneru (`Settings()`), ne z výchozí hodnoty konstruktoru.
  Verdikt D3 uvedl timeout 5 s místo 15 s.

- **2026-10-22 — dlouhý await v minutovém cyklu = ztracená minuta, podruhé po #1337 (#1646).**
  Obnova OI archivu po publikaci (`await self.try_archive_oi` à 30 cyklů) četla v cyklu ES celý
  průchod ~1 400 kontraktů, ~100 s. Hlavní smyčka čeká `max(1, 60 − elapsed)`, takže přetažená
  iterace posune start dalších a minuta ES i NQ vypadne (od ≥ 14. 10. 6–14 minut za RTH, 22. 10.
  12:30, 13:01, 13:02, 13:33, 14:04, 14:35 UTC). Odhalilo to srovnání děr v `levels` s časy logu
  „OI archiv ES“ při kontrole přehrání v5 × v6. Task na pozadí jako u #1337 nestačil: čtení z IBKR
  souběžné se sweepem by sčítalo market data lines (100, ADR-0001 bod 4). → Práce, která čte IBKR,
  jde po dávkách do zbytku minuty na konci iterace (`advance_oi_archives`, jen když se dávka vejde);
  co IBKR nečte, jde na pozadí (`BackgroundJob`, task jako #1208). Hledat díry v minutových řadách
  v rytmu jobu (à 31 min = 30 cyklů + vynechaná minuta) a měřit délku iterace, ne jen sweep. Povýšeno
  na pravidlo v AGENTS.md „Kritická pravidla“ (vlastník 22. 10.).

- **2026-10-14 — epika se rozjela do bočních issues (#1385).** Za týden od schválení: 44 PR, z nich
  18 (41 %) v pořadí plánu, 13 na Fázi 6 před její bránou, 13 bočních; 44 nových bočních issues
  (~7 denně), 13 ze 14 zavřených hotovo do 24 h. Datová oprava E-0.2, na které visí brána F6 a bod
  návratu, mezitím propadla 5 pauz Globexu a víkend se zavřeným trhem. Příčiny: „další krok" se počítal
  uvnitř bloku práce, ne z pořadí epiky; brána fáze nebyla tvrdá; nález = okamžitá práce; nová zadání
  bez příjmu. Odhalil to dotaz vlastníka a rozbor issues proti plánu. → Pravidlo AGENTS.md
  „Pořadí práce" (blok Teď, tvrdá brána, `nalez` / `zadani`, nedělní triáž).

- **2026-10-13 — neelevovaný hlídač nevidí elevované úlohy přes příkazový řádek (#1552).** Hlídač
  Dockeru (Task Scheduler, RunLevel Limited) měl poznat kompaktaci VHDX a aktualizaci v pauze podle
  `Win32_Process.CommandLine`. Obě běží elevovaně a neelevovanému procesu Windows vrátí jejich
  příkazový řádek prázdný (ověřeno: svchost i další procesy s vyšší úrovní bez řádku). Hlídač by
  uprostřed kompaktace spustil Docker Desktop nad připojeným VHDX s pgdata. Odhalil to nezávislý
  ověřovatel z kódu před registrací úloh. → Souběh úloh na hostiteli řešit souborem se jménem a PID
  (`scripts/lib/DockerHost.ps1`: zámek údržby), ne čtením cizích příkazových řádků přes hranici elevace.

- **2026-10-13 — Docker stál 4 h 49 min po samovolné aktualizaci WSL (#1552).** Engine offline od
  03:11 UTC, Docker Desktop ve stavu `stopped`; kontejnery s `restart: unless-stopped` nepomohou, když
  neběží daemon. Příčina: Windows Update nainstaloval v 03:10 UTC WSL 3.0.3.0 a MSI restartovalo VM WSL.
  Instalaci spustil automatický sken Windows Update (`ClientApplicationID = MoUpdateOrchestrator`,
  služba DCat Flighting Prod), ne Microsoft Store — zásada Store, první kandidát na blokaci, by nic
  nezastavila. Odhalil to System log `WindowsUpdateClient` (události 43/19) a historie Windows Update
  s klientem a službou. → Komponentu pod Dockerem aktualizovat jen v pauze (úloha „GEXLens
  update-offhours“) a hlídat daemon (úloha „GEXLens docker-watchdog“). Před volbou páky ověřit
  v historii WU, kudy aktualizace skutečně přišla.

- **2026-10-09 — `uv run --env-file .env` vypsal řádek `.env` do konzole (#1486).**
  Při ručním backfillu proti produkční PG uv narazil na hodnotu s mezerami bez uvozovek a varování
  „Failed to parse environment file `.env` at position N: …“ obsahovalo **celou hodnotu řádku** (osobní
  kontakt). Do repa ani issues se nedostala, jen do výstupu session. → `uv run --env-file` (a jiné
  nástroje, které při chybě citují vstup) na `.env` nepoužívat; potřebnou proměnnou exportovat bez
  výpisu: `export GEXLENS_PG_PASSWORD="$(grep -m1 '^GEXLENS_PG_PASSWORD=' .env | cut -d= -f2-)"`.
  Formát `.env` ověřovat jen počty shod (`grep -c`), nikdy výpisem. Hodnoty s mezerami v `.env` dávat
  do uvozovek, jinak je každý parser čte jinak.
- **2026-10-06 — `await asyncio.to_thread(...)` v minutovém cyklu = cyklus stojí (#1337).**
  Měření disku (bind mount, až 121 s) a purge (~2,5 min) běžely ve vlákně, takže event loop žil, ale
  cyklus na ně čekal — 29. 9. chyběly cykly ES 21:31–21:32 UTC. Purge navíc měl pevných 21:30 UTC, což
  je od 1. 11. (CST) 15:30 CT, tedy otevřený trh. Odhalilo srovnání děr v minutových cyklech s časem
  purge a logem „pomalý bind mount“. → Pomalou údržbu odpalovat přes `background.BackgroundJob` (jeden
  běh naráz, výsledek se vyzvedne v další minutě, výjimka do logu) a čas jobu vázat na hodiny trhu
  (`marketclock`), nikdy na pevné UTC; test na léto i zimu.
- **2026-09-25 — spouštěč Task Scheduleru „23:05“ by v zimě běžel ve 22:05 (#1277): `New-ScheduledTaskTrigger` ukládá offset.**
  `StartBoundary` vzniká jako `…T23:05:00+02:00` = „synchronizovat napříč časovými pásmy“ → Windows drží čas v UTC
  a po konci letního času úloha poběží o hodinu dřív (u pauzy Globexu = do otevřeného trhu). Týká se i walk-forward
  a docker úklidu (opraveno v #1278). Druhá past téhož dne: plánovaný čas 23:05 padl přímo do okna deploye (logy enginu
  23:04–23:08), přestože komentář tvrdil „deploy 23:15“. → Po `New-ScheduledTaskTrigger` přepsat
  `StartBoundary` na místní čas — spouštěče zakládat jen přes `scripts/lib/LocalTrigger.ps1` (`New-LocalWeeklyTrigger`); čas úlohy, která zastavuje Docker, ověřovat podle
  skutečných časů v `data/logs/`, ne podle komentářů, a úlohy vzájemně vylučovat (čekání na běžící deploy).
- **2026-09-24 — naplánované úlohy tiše padaly 2 týdny (0x80070002): cesta k pwsh z WindowsApps nese číslo verze.**
  `(Get-Command pwsh).Source` = `…\Microsoft.PowerShell_7.6.5.0_…\pwsh.exe`; po aktualizaci Store balíčku
  na 7.6.6 cesta zmizela a „GEXLens walk-forward" (noční report pro #794/#1081) končil „soubor nenalezen"
  od 9. 9. Nikdo si nevšiml — úloha hlásila `Ready`, log jen přestal růst.
  → Do úloh dávat **App Execution Alias** `%LOCALAPPDATA%\Microsoft\WindowsApps\pwsh.exe` (přežije verzi);
  po registraci úlohu spustit nanečisto a číst `LastTaskResult`; při kontrole stavu úloh nečíst `State`,
  ale `Get-ScheduledTaskInfo` (poslední výsledek + čas) a mtime logu.
- **2026-09-23 — PostgreSQL 190 % CPU v RTH (#1257): `NOT IN (subquery)` přestal být hashovaný.**
  Job news-engine s `id NOT IN (SELECT event_id …)` běžel 23 min; do té doby milisekundy. Příčina není
  v kódu jobu jako takovém, ale v růstu tabulky: hash 264 k řádků se přestal vejít do `work_mem` 4 MB
  a plánovač spadl na Materialize + Filter per řádek (O(N·M)). Odhalilo `pg_stat_activity` (3 backendy
  s týmž dotazem = 1 dotaz + 2 paralelní workery) a `EXPLAIN` (`NOT (SubPlan)` bez slova `hashed`).
  → Anti-join psát jako `NOT EXISTS`, ne `NOT IN`; `work_mem` nastavit v compose; při „něco je pomalé"
  nejdřív `docker stats` + `pg_stat_activity` — pomalý test výkonu byl symptom, ne příčina.
- **2026-09-19 — falešný P1 „tichý tasty stream v RTH" (#1228): byla sobota.** Z „0 eventů DXLink",
  „IBKR bez kotací" a „KPI rth_minutes 0" složen incident, přitom trh byl zavřený; den v týdnu převzat
  ze souhrnu kontextu, nikdo ho neověřil. Odhalilo `outside_us_rth(now)` v kontejneru.
  → Před každým tvrzením o RTH/incidentu ověřit den a stav trhu z kódu (`marketclock`), ne z hlavy.
  „Po reconnectu přišlo N snapshotů" není důkaz obnovy — resubscribe vždy vrátí poslední známé hodnoty.
- **2026-09-10 — naplánovaný deploy enginu se nikdy nespustil (Task Scheduler 0x80070002).**
  Úloha registrovaná s `-Execute "pwsh.exe"` bez plné cesty; Scheduler nepoužívá PATH uživatele.
  → `-Execute (Get-Command pwsh).Source` + `-WorkingDirectory` (vzor `scripts/register-walkforward-task.ps1`);
  po registraci úlohu spustit nanečisto a zkontrolovat `LastTaskResult = 0`; ráno po plánovaném běhu
  první věc ověřit log, ne až když něco chybí.
- **2026-09-10 — deploy skript padal na „Could not find file" při zápisu do `data/logs`.** Příčina
  mimo skript: Windows Defender „Řízený přístup ke složkám" blokoval `pwsh.exe` (event 1123).
  Poznávací znak: `Out-File`/`New-Item` selže i pro existující adresář, zatímco bash/docker/git zapisují.
  → Bezpečnostní nastavení mění jen uživatel; do té doby deploy ručně přes bash.
  **Opakovalo se 19.–24. 10. 2026 (#1638):** povolení v Řízeném přístupu ke složkám platí pro přesnou
  cestu a pwsh ze Store ji má s číslem verze (`…\Microsoft.PowerShell_7.6.7.0_x64__…\pwsh.exe`), takže
  každá aktualizace pwsh povolení tiše zruší. Seznam povolených měl 7.6.4–7.6.7, každou zvlášť.
  Store novou verzi nejdřív připraví a aktivuje ji později (7.6.7 stažena 14. 10., první blok 19. 10.;
  7.6.9 připravena 25. 10. a čeká), takže blok nepřijde v den aktualizace. Walk-forward, kompaktace
  VHDX i docker úklid končily kódem 1, protože přesměrování `*>>` do `data\` selhalo dřív,
  než skript začal. → Úlohy Task Scheduleru logují do `%LOCALAPPDATA%\GEXLens\logs` (`Get-OpsLogDir`)
  a do repa zapisuje jen Python; hlídá to `engine/tests/test_ops_task_registration.py` (potřetí
  stejný vzorec → kontrola). Při podezření nejdřív zjistit událost 1123 (blok) a 5007 (změna
  povolení) v `Microsoft-Windows-Windows Defender/Operational`.
- **2026-09-10 — engine OOM o půlnoci v DiskWatch (#1105).** `rglob("*")` přes celý datový strom
  v okamžiku, kdy news-engine po nočních jobech narostl a VM neměla rezervu.
  → Nikdy nematerializovat celý strom partic každý tick; po nočních jobech uvolnit paměť; při
  podezření na únik jednu noc `tracemalloc`.
- **2026-09-07 — záloha partic před `--apply` se tiše nepovedla (#1047).** Parsování seznamu souborů
  vrátilo 0 položek, ale řetěz `&&` pokračoval k `--apply`, protože `wc` skončil s exit 0.
  → Zálohu dělat jako **samostatný krok** s explicitní kontrolou počtu (`[ n -gt 0 ] || exit`);
  destruktivní krok pouštět až po přečtení výsledku zálohy, nikdy v jednom řetězu.
- **2026-08-27 — druhý pád Docker Desktop daemonu při buildu frontendu (12 min výpadek).** Den
  předtím totéž (23 min přes US open, snapshoty nenávratné). Čtyři buildy prošly, pátý daemon shodil —
  pád je intermitentní, úspěšné buildy nic nedokazují. Recovery: Stop-Process Docker Desktop +
  backend, `wsl --shutdown`, start; kontejnery `unless-stopped` naběhnou samy, catch-up srovná kumulativy.
  → **Na produkčním daemonu se nebuildí mimo pauzu Globexu (23:00–24:00 CEST).** Přes den jen
  mergovat, nasazení patří večernímu oknu (`scripts/deploy-engine-offhours.ps1`).
  Detekce výpadku: mtime datových souborů + curl na porty (docker CLI při pádu lže/visí).
- **2026-08-26 — background deploy řetěz tiše nenasadil.** Dlouhý řetěz commit→PR→merge→build→up
  skončil exit 0 a „HTTP 200", ale build nic nevyrobil a kontejner běžel na starém image
  (jediný signál: „Container Running" místo „Started").
  → Po **každém** deployi ověřit čerstvost artefaktu: `docker images <img> --format '{{.CreatedAt}}'`
  + `docker inspect <ctr> --format '{{.State.StartedAt}}'`. HTTP 200 nedokazuje nic — starý kontejner
  odpovídá stejně.
- **2026-08-25 — `git checkout main -- .` zahodil rozpracovanou práci, 2× za den.** Podruhé se místo
  opravy zamergoval jiný commit a po dvou „nasazeních" bylo v UI stále totéž.
  → Na úklid před commitem nikdy; pro přepnutí větve `git stash` nebo commit rozdělané práce.
  **Merge ≠ nasazeno ≠ funguje**: po nasazení ověřit výsledek v běžící aplikaci (data z API i v UI).
- **`scripts/merge-when-green.sh` se kotví na SHA při spuštění.** Po čerstvém pushi hlásí fail starého
  commitu, nebo hned po pushi vidí 0 checků → počkat ~60 s / `gh pr checks`, pak spustit.
- **Frontend: `npm run build`, ne `tsc --noEmit`.** CI staví `tsc -b`, který kontroluje i testy.
- **Ladil jsem test, ale kód na disku chyběl (#1108).** Skript s více úpravami spadl v půlce; hodina
  hledání, proč se změna „neprojevuje". → Před laděním padajícího testu `git status --short` + grep
  klíčového identifikátoru; vícekrokové úpravy psát idempotentně.

## 2. Diagnostika (zastavil jsem se u první hypotézy)

- **2026-12-26 — ib_async vrací dotaz ukončený chybou IBKR jako prázdný seznam (#2056).**
  `Wrapper.error` požadavek po chybě jen uzavře (`_endReq`), pokud není zapnuté
  `RaiseRequestErrors`, a `reqHistoricalDataAsync` po vlastním timeoutu výsledek vyprázdní. Prázdná
  historie tak znamená „kontrakt ten den nemá bar“ i „IBKR neodpověděl“. Startovnímu doplnění barů
  to nevadí (zůstane díra), ověření rollu denního setupu by z prázdné historie přiřadilo minuty
  špatnému kontraktu a zapsalo hranici o den vedle. Co IBKR na prázdný den opravdu vrací, jsem
  neodhadoval: v logu enginu 9. 11. až 25. 12. 2026 má 224 souhrnů startovního doplnění
  dohromady 654 dnů bez barů (ptá se na 15 dnů, tedy i na soboty), výjimkou jich skončilo
  nejvýš 222 a chyba 162 v něm není ani jednou. Prázdný den tedy chodí bez chyby.
  → Kde na prázdném výsledku stojí rozhodnutí, číst chybu k vlastnímu `reqId` z `errorEvent`,
  vypnout timeout knihovny (`timeout=0`) a hlídat ho vlastním `wait_for`
  (`adapters.IbContractHistoryClient`). Druhé poučení z téže session: test pravidla, které
  rozhoduje počtem minut, musí mít syntetický den s reálným poměrem minut (hodina cizího
  kontraktu proti pěti minutám dne vyrobila „známé omezení“ a nesmyslné hranice).

- **2026-12-26 — počet startů enginu změřený grepem z logů byl špatně a šel do otázky pro vlastníka (#2055, #2039).**
  Do otázky „kdy úloha po startu enginu uzavře den“ jsem napsal, že z 21 startů skončilo
  startovní doplnění barů v 18 a ve 3 neskončilo. Správně je 50 startů a doplnění skončilo ve
  všech (ES 31 až 96 s, NQ 33 až 145 s). Za start jsem bral první řádek uloženého souboru: dva
  výpisy Dockeru ale začínají uprostřed běhu, jeden soubor nese i víc startů téhož kontejneru
  a u jednoho logu grep na slovo s diakritikou minul řádek kvůli jinému kódování. Chybu našla
  až další session, když čísla ověřovala před zápisem do ADR-0064; na volbě vlastníka nic
  neměnila, podklad k ní ale neplatil.
  → Start procesu poznat podle řádku, který se loguje jen po startu, ne podle prvního řádku
  souboru; v lozích hledat po bajtech a jen části bez diakritiky; číslo, které jde do otázky
  pro vlastníka, měřit skriptem s testem (`scripts/measure_startup_backfill_2055.py`), ne
  jednorázovým grepem.

- **2026-12-19 — číslo z issue vyložené jinak, než ho kód počítá (#2045, #1991).** Do ADR-0064
  jsem z #1991 převzal „open se liší o 282–286 b“ jako rozdíl dvou kontraktů v jedné minutě
  a postavil na tom tvrzení, že odhad mezery rollu je o 5 b vedle. Jsou to hodinová maxima shody
  barů IBKR × tasty (`compute/futures_bars.BarAgreement`); v první hodině po přepnutí byl rozdíl
  close nejvýš 283,5 b a odhad řádově seděl. Odhalil to nezávislý ověřovatel v logu enginu.
  → Než z čísla v issue udělám argument, dohledat v kódu, co přesně měří (maximum, medián, okno).

- **2026-12-07 — pilu paměti news-engine nedělaly denní joby, ale přepočet vah každých 5 min (#1960, #1962).**
  News-engine na PC rostl k 2,5 GiB a `malloc_trim` à ~10 min vracel 0,8–0,9 GB. Hypotéza zadání
  mířila na denní joby `model stats` a `track record`. Měření každého jobu ve vlastním procesu nad
  PG produkce (`scripts/measure_news_daily_jobs_memory_1960.py`) dalo `model stats` +231 MB 1× denně,
  `track record` +49 MB, ale přepočet vah +509 MB a 38 s v každém cyklu reakcí. Dělal `fetchall`
  1,25 M outcomes na symbol, aby z nich v Pythonu spočítal 10 párů počtů. → U periodického jobu,
  který z historie potřebuje jen počty nebo součty, agregovat v SQL (`GROUP BY`), ne načítat
  řádky. Pilu paměti přiřazovat podle kadence (perioda trimu × perioda jobu) a měřit každý job
  zvlášť, ne podle toho, který job vypadá nejtěžší.

- **2026-10-16 — zadání opravy výkonu mířilo na neměřenou část (#1420).** Přepnutí Mode/Scale
  s konturami trvalo na 1m 155–165 ms (p95) a zadání předepsalo cache rastrů a jediné kolo
  `drawStatic`, dohromady úspora ~15 ms. Rozpad po fázích (Node, pole 80 × 1 320) ukázal, že kontury
  ve workeru trvají 61–131 ms: p99 prahu přes plné řazení JS pole 22–34 ms (tentýž vzorec jako #142
  v `modes.ts`) a řetězcové klíče napojení úseček 5–22 ms. Měřič čas workeru nevidí. → Před opravou
  výkonu rozložit čas cílové operace po fázích, i mimo měřič; kvantil přes `selectKth`
  (`heatmap/select.ts`), ne `.sort()`.

- **2026-10-12 — měření snímků v zakrytém okně Chrome: rAF stojí a čísla nic neznamenají (#1412).**
  Na Windows hlásí Chrome celé zakryté okno jako `visibilityState: hidden` a rAF zastaví. Částečně
  zakryté okno kreslí normálně. Pan v okně zakrytém terminálem trval 155 s místo 9 s, s pokrytím
  snímky ~6 %. Měření z 24. 9. ve skryté záložce (#1274) bylo proto prohlášené za „dolní mez“, ale
  vyšlo 2–7× vyšší než baseline. Odhalila to brána klidové frekvence před segmentem a pokrytí =
  součet snímků / délka segmentu. → Měřit v maximalizovaném okně, které je aspoň zčásti vidět.
  Segment bez viditelnosti nebo s pokrytím < 90 % zahodit. Čísla ze skryté záložky nebrat ani jako
  mez.

- **2026-10-08 — `urllib.robotparser` hlásil SEC `/cgi-bin` jako povolené (#1474).**
  Robots.txt SEC má jedinou skupinu `User-agent: *`, kterou přerušují prázdné řádky a komentáře.
  Standardní knihovna skupinu ukončí prázdným řádkem, takže `Disallow: /cgi-bin` tiše zahodila a sonda
  doporučila feed, který robots.txt zakazuje. Odhalil to nezávislý ověřovatel ruční kontrolou souboru.
  → Robots.txt vyhodnocovat podle RFC 9309: skupinu ukončí až další `User-agent`, platí nejdelší
  shoda a 5xx = zakázáno vše. Používat `robots_allows` ze `scripts/news_candidates_probe.py`
  s testem na strukturu SEC, ne `urllib.robotparser`.

- **2026-10-08 — stínová brána ngram hlavy (#1131) ukazovala falešný průchod: baseline z remízy, žádný nulový model denní doby.**
  Job řadil baseline podle průměru kategorie, takže celá kategorie měla jedno skóre. Hranice horního
  decilu padla dovnitř FED (2 821 řádků) a řádky vybralo pořadí z PG bez ORDER BY. Baseline proto
  mezi běhy skákala 0,91–1,66 a brána střídala průchod s neprůchodem (ES 29 : 13 ze 42 běhů,
  v termínu 26. 9. průchod 1,039 proti 0,869). Se shodami spočtenými jako očekávaná hodnota je hlava
  ve sdruženém liftu pod baseline. Odhalila to až celá tabulka historie běhů, ve které baseline
  skákala, zatímco lift hlavy stál; dřív se četl jen poslední běh. Druhá past: sdružený lift skóre,
  které se mění v čase (walk-forward průměry), vyšel 1,55, ale v každém týdnu jen ≤ 1,16. Míchal
  pořadí uvnitř dne s rozdíly mezi dny. Třetí past: model měl mezi rysy hodinu a zdroj. Uvnitř vrstev
  seance × hodina měl ρ −0,01 a nulový model zdroj × hodina bez textu byl lepší než on. Stejnou
  remízu a stejnou chybějící kontrolu měl i offline experiment #749, na kterém stál závěr
  „velikost ANO“ (oprava liftu #1467).
  → Ranking metrika se shodnými skóre počítá shody očekávanou hodnotou a nikdy nespoléhá na pořadí
  řádků. U stínové brány se čte celá historie běhů, ne poslední číslo. Skóre, které se mění v čase,
  se hodnotí i uvnitř seance. Model s rysy denní doby nebo zdroje se srovnává s nulovým modelem
  z týchž rysů bez textu.

- **2026-10-08 — měření zdí × podíl outright (#1019) dalo třikrát jiný verdikt, než se metoda ustálila.**
  První běh: „nepotvrzeno" — jenže práh výsledku „drží" ležel na úrovni, která spouští dotek (víc než
  polovina doteků „držela" už na dalším baru), a RTH s nocí se sčítaly, ač se skupiny lišily
  složením (86 % × 55 % RTH). Oprava se šířkou bariéry zvolenou až po prvním běhu dala zase
  „nepotvrzeno", ale s původní šířkou by síto prošlo. Pravdivý verdikt byl „neprůkazné". Odhalili to
  dva nezávislí ověřovatelé, ne já. → U event study: práh výsledku nesmí ležet na spouštěči události;
  vrstvy, které zadání jmenuje, jsou primární analýza (stratifikace), ne popisný rozpad; kontrola
  vůči nulovému modelu z polohy události; když se parametr mění po prvním běhu, povinně tabulka
  citlivosti a výslovná poznámka v reportu. Ověřovatele pustit znovu po každé změně metody.

- **2026-10-08 — živá CumΔ šla dva měsíce proti ceně a srovnání zdrojů to četlo jako „jiná veličina“ (#1018).**
  Midpoint test (SPEC 4.5) porovnával `snapshot.last` — obchod starší než snímek — s aktuálním bid/ask:
  při růstu ceny vyjde call „prodej“ a put „nákup“, obojí záporná delta. Srovnání midpoint × tisky
  (8. 9.) našlo jen „řady spolu nekorelují, NQ hladiny 5/5 záporně“ a uzavřelo to jako nález o datech,
  protože obě řady neměly „pravdu“. Odhalila to až **kotva**: korelace každé řady s pohybem ceny futures
  a s CVD futures (agresor od burzy) — midpoint záporně 26/26 seancí, tisky kladně. Týž běh ukázal,
  že nástroj počítal ploché víkendové partice jako seance a nafukoval „shodu znaménka“.
  → Dvě neověřené řady se nesrovnávají jen mezi sebou: přidat nezávislou měřenou kotvu (cena, CVD)
  a ptát se, kterým směrem každá čte. Odhad strany ze snímku cen nikdy nebrat jako agresora.
  Seznam seancí v měřicím nástroji vždy přes `settle.is_trading_session`.

- **2026-10-08 — feed Yahoo `rssindex` vracel dva týdny HTTP 404 a nikdo to nevěděl (#1451).**
  Zdraví collectoru hlídalo zdroj `rss_news` jako celek. Dokud odpovídaly CNBC a MarketWatch, byl
  zdroj „ok“ a mrtvý feed psal jen `warning` do logu každou minutu. Zdroj přitom přišel o 94 % zpráv,
  které už nejdou dohledat. Našlo se to až přes tvrdá data (`news_events` podle `raw.feed`, E-0.4a).
  Navíc mrtvý feed spolu s 304 u ostatních vyhodil výjimku a backoff zpomalil i zdravé feedy.
  → Souhrnné zdraví nesmí maskovat selhání části: stav držet per feed (`feed_failures`), trvalé
  selhání hlásit hranovým alertem (`FeedWatch`) a výjimku pro runner házet, jen když selže všechno.
  U každého nového zdroje s víc URL se ptát, kdo uvidí smrt jednoho z nich.

- **2026-09-26 — o víkendu chodila upozornění „data nechodí“ z IBKR i tasty (#1307): hlídače soudily zavřený trh z dat.**
  `oi_refresh_failed` à 30 min pro ES i NQ, `spot_fallback` po nočním reconnectu DXLink, `strikes_stalled`
  po sobotním rollu, dřív i `connection_stall` ~216× za víkend. Každý hlídač poznal zavřený trh jen
  nepřímo, nebo vůbec: publikační okno OI se počítalo pro každý kalendářní den, spot fallback bral
  „mlčí i tasty“ (čerstvost podle času PŘÍJMU, snímek po resubskripci vypadá živě), bary „spot se
  nehýbe“ (v pre-openu se hýbe), repair/greeks žádnou bránu neměly. Opakování dělal chybějící hranový
  stav: každý retry = nový alert, Telegram deduplikuje jen 10 min. Odhalil to log produkce srovnaný
  s rozvrhem a oi_eod (sobotní snímek = kopie pátku, páteční OI až v neděli večer).
  → Každý hlídač výpadku dat má bránu „očekávají se data?“ z `marketclock.is_market_closed`
  (při zavřeném trhu se nekrmí) a stav nasbíraný mimo seanci (repair kola, backoff) zahodí na hraně
  otevření. Datová proxy doplňuje rozvrh jen tam, kde
  rozvrh neví (svátky). Alert, který se opakuje s každým retry, je hranový. Nový hlídač se testuje
  na sobotě, neděli 16:59/17:00 CT, denní pauze a konci DST, ne jen v seanci. (Třetí výskyt vzorce
  po #968 a #1228 — kandidát na pravidlo v AGENTS.md.)
  Druhé kolo (review téhož dne): „otevřený trh“ ≠ „data se čekají“. OI publikuje CME jen v obchodní
  dny do 07:00 CT, takže neděle 17:00–19:00 CT je otevřený trh bez publikace a noc před oknem
  předpublikační stav — hrana alertu per UTC den se tam spotřebovala a skutečná porucha po okně
  se už neohlásila. Stejně tak brána jen v jednom hlídači nestačí: `disconnect` z API, 10197/354
  a `degraded_start` při sobotním rollu chodily dál. A tvrzení „po otevření se čte hned“ platilo
  jen v testu, který čítač natahoval ručně — sekvence se testují minutu po minutě.
  Svátek rozvrh nezná a `feed_crosscheck` „oba mlčí uvnitř US RTH“ se tam opakuje à 15 min
  (Vánoce ~26×) — otevřené k rozhodnutí v #1307.
- **2026-09-25 — zvonek 516–596 „anomálií“ za 14 dní na šum, žádná na CPI/FOMC (#1291, ADR-0043).**
  Tři vrstvy: (1) `importance` v `news_events` je po regexovém klasifikátoru, ne od zdroje — přepisuje
  i FF impact (USD PPI High → 1, „FOMC Member Speaks“ Low → 3), takže „významnost“ podle importance
  u kalendáře lže oběma směry; (2) kontaminace okna (jiná zpráva s importance ≥ 2) při ~2 800 zprávách
  denně zasáhla 82,5 % oken — strukturálně blokovala skutečné makro releasy a pouštěla poslední šum
  před klidem; (3) close-to-close výnos míjí whipsaw (FOMC 16. 9.: ES −0,3 bp, výchylka −19 bp).
  Popis v issue („+19 bp za 60 min“) navíc neseděl na kód (okno 5 min, hodnota byla `ret_15`).
  Odhalilo: replay starého pravidla nejdřív ověřený proti logu news-enginu (9/9 běhů), až pak čísla.
  → Význam zprávy u scheduled brát z `raw` zdroje, ne z přepsaného sloupce; pohyb hodnotit na shluku
  zpráv (jedno upozornění = shluk × instrument), ne na jednotlivé zprávě; reakci měřit výchylkou.
  Replay pravidla vždy nejdřív ověřit proti produkčnímu logu a tvrzení z issue proti kódu.
- **2026-09-23 — backfill svíček SPY „TimeoutError po 60 s" (#1253): živá subskripce nikdy neztichne.**
  Sběr `Candle{=1m}` končil „3 s ticha", ale DXLink po historii dál posílá updaty právě tvořící se
  minuty (u SPY v RTH každou chvíli) → ticho nenastalo, strop 60 s vše zahodil. Druhá vrstva: `until`
  se sekundami pustil rozdělanou minutu mezi „díry", takže rekonstrukce ES/NQ ji hlásila každou minutu
  znovu a nikdy nedoplnila. 14. 9. tentýž symptom připsán souběhu handshaků (zámek pomohl jen náhodou).
  Odhalilo: log s časem tokenu (0,3 s) a nic dalšího 60 s → čas mizí až ve sběru, ne v připojení.
  → U streamů rozlišovat „nová data" od „jakákoli zpráva"; při stropu vracet částečný výsledek a
  logovat **fázi**, ve které se čas ztratil; okno s rozdělanou minutou vždy zarovnat na celé minuty.
- **2026-09-23 — test tiskl klíč z `.env` (#1254).** `Settings()` v testu načetl skutečný `.env`,
  assert `== ""` padl a pytest hodnotu vypsal do výstupu; v CI bez `.env` prošlo.
  → Root `conftest.py` vypíná `env_file` pro všechny sady; asserty na tajemství psát jako
  `assert not value` (při pádu se hodnota netiskne).
- **2026-09-09 — #576: závěr „hypotéza se nepotvrzuje" stál na vadné metrice.** Korelace ≈ 0 z 35 seancí,
  přitom tabulka obsahovala anomálii (cliff_share 0,028 na OPEX), která byla chybou měření: |NetGEX|
  0DTE řetězu se před settle vynuluje (call/put se odečtou). Po opravě na hrubou gammu korelace +0,3.
  → Nejdřív prověřit anomálii, která metriku diskvalifikuje, pak teprve statistika. Podezřelou hodnotu
  nenechávat jako „vedlejší nález" pod závěrem, který na ní stojí.
- **2026-09-09 — hlavička NQ ukazovala 7573.17: ne záměna spotu, ale demo dataset (#1096).** Hodnota
  = poslední close demo dne (`heatmap/demo.ts`), který `useDayData` vrací jako fallback; odvozené
  hodnoty (cena, gamma badge, settle watch) neznaly zdroj. Totéž číslo bylo ráno na devu s popiskem
  „demo data" — porovnat čísla dřív než hádat.
  → Fallback/demo data nesmí prosakovat do UI jako fakt: každá odvozená hodnota zná `day.source`.
  Chybu na produkci řešit hned (issue + příčina), ne „až se bude opakovat".
- **2026-09-09 — „zelená zeď pod cenou" v módu Vol OTM = zamrzlý spot, ne chyba masky.** TWS
  1100→1102 zabil `reqRealTimeBars`, watchdog jen alertoval, resubscribe běží až po plném reconnectu;
  `filledSpots` forward-fillovaly poslední close.
  → Při podivné OTM/ITM klasifikaci porovnat `max(ts_min)` z `/api/bars` s `last_tick_ts` z `/api/status`.
- **2026-09-07 — falešný poplach „engine 2,5 dne stál" (#1054).** Snapshoty končily v pátek, bary šly
  dál se `source=ibkr` → „stall pipeline". Ve skutečnosti vypnuté PC; bary doplnil pondělní backfill
  z IBKR historical (zdroj nerozlišuje živé od doplněných → #1055). Hodina práce + P1 k zavření.
  → Před vyhlášením incidentu vyloučit vypnuté PC / zavřený trh (zeptat se). „Řada X pokračuje" není
  důkaz běhu, dokud nevím, zda se X nedoplňuje zpětně (mtime partice). `LastBootUpTime` na Windows
  s Fast Startup o vypnutí nic neříká.
- **2026-09-02 — metrika ve `/status` neměřila to, co jsem myslel (#982).** `tasty_symbols: 7 560`
  přečteno jako velikost subskripce; byl to počet symbolů v cache od startu (včetně odhlášených);
  skutečná subskripce `tasty_symbol_breakdown.total`.
  → U každé metriky nejdřív dohledat v kódu, co počítá. Tvrdý strop dala sonda mimo produkci
  (`scripts/tasty_probe.py sizecap`), ne dohady.
- **2026-08-27 — DXLink smyčka smrti po restartu v RTH (#916).** Plná subskripce (~90 s po rate
  limitu) > default `ping_timeout=20 s` → klient spojení sám zabil, každý reconnect začínal znovu.
  Fix `ping_interval=25, ping_timeout=120` + log dokončení subskripce (#917).
  → Liveness limity transportu nesmí být přísnější než nejdelší legitimní blok práce. **Dokončení
  dlouhé operace vždy logovat** — nedoběhnutá subskripce nikde nechyběla. Restart enginu v RTH
  = plná subskripce do zatíženého serveru → rate limit skoro jistý.
- **Obvinil jsem cizí systém (#845).** „dxFeed neposílá data pro ES" — sonda ukázala, že posílá;
  server odmítal naše subskripce („subscription rate is too high") a ERROR zprávy jsme zahazovali.
  → Než obviním externí zdroj, ověřit ho izolovaně a zkontrolovat, zda nezahazujeme jeho chyby.
- **Funkce už existovala (#834).** Tvrzení „projekce mrazí gamma pole", přitom `gexfield.gamma_field`
  budoucí sloupce počítá a klient je používá; flag viděn, zapisovatel nedohledán.
  → Grepnout **všechny** zapisovatele i čtenáře symbolu, ne jen první výskyt.
- **Ukvapený závěr z jednoho vzorku.** CPU 69 % z jednoho `docker stats` = minutová špička; ustálený
  stav 3 %. → Metriky se špičkami měřit opakovaně.
- **Chybná srovnávací báze (#616).** Stale share 8,9 → 15,5 % vypadalo jako regrese; vzrostl počet
  striků o 54 % a míchaly se řetězy s různou kadencí. → Ověřit, že obě čísla měří totéž.
- **Implementace mířila vedle (#828, #849).** Široké pásmo dané extended expiracím (aktivní tam
  z definice není); archivní striky přidávané jen mimo grid (většina v gridu je s OI = 0).
  → Po implementaci změřit dopad na **cílovou metriku**, ne jen že kód běží.

## 3. Práce s daty uživatele a obchodní logika

- **2026-12-31 — IBKR vracela historickou IV i pro futures, kde ji nepodporuje (#1905, ADR-0066).**
  `reqHistoricalData(OPTION_IMPLIED_VOLATILITY)` nad front future ES/NQ odpovídal bez chyby, ale
  řada byla celý rok kvantovaná po √252/400 (měsíce stejná hodnota, úlety 0,000 a 9,2). Tabulka
  „Available Data per Product“ v dokumentaci TWS API má u futures pro tento typ dat N. Sonda #871
  z 26. 8. to neodhalila: ověřila jen počet barů, ne rozlišení hodnot, a kontrolní SPX měla mimo mřížku.
  → U nového typu dat z IBKR nejdřív ověřit podporu v tabulce produktů a v sondě měřit i rozlišení
  (počet různých hodnot, krok), ne jen pokrytí. „IBKR odpověděla“ neznamená, že data platí.

- **2026-12-26 — zdroj zpráv bez ohlášení změnil obsah i význam časové značky; dva měsíce se to nepoznalo (#2093).**
  Alpaca News WS 21. 10. 2026 12:43 UTC přestala posílat zprávy Benzinga a začala posílat
  tiskové zprávy v půlhodinových dávkách. `created_at` se z času zveřejnění změnil na čas
  doručení, se zpožděním hodin. Objem se zdvojnásobil (663 → 1 297 zpráv denně), collector
  chybu nehlásil a audit zdrojů počítal jen kusy. Reakce trhu se tak dva měsíce měřily od času
  doručení a tvořily 18,8 % reakcí importance 1, 21,5 % dat vah a 13,5 % vstupu SentIndexu.
  Odhalila to až příprava předregistrace #1507 23. 12.: výsledky mega caps sezóny Q3 v headlinech
  tier 1–2 chyběly, autor Benzinga Newsdesk zmizel a odkazy vedly na marketscreener.com,
  globenewswire.com a další, ne na benzinga.com.
  → U zdroje, jehož čas zveřejnění měří reakci, ověřovat podpis obsahu (doména odkazu, autor),
  ne jen objem. Pravidlo „čas zveřejnění známý“ je čistá funkce se SQL protějškem
  (`compute/news_published`, ADR-0065) a sběr zprávu bez něj neuloží. Nový zdroj potřebuje
  výslovné rozhodnutí, jestli jeho časová značka je čas zveřejnění.
- **2026-12-18 — v den kvartální expirace šly tisky CumΔ ES z jiné třídy, než sbírá IBKR (#2062).**
  Mapa streamer symbolů tasty měla klíč (expirace, strike, strana) bez trading class. 18. 12. mají
  na totéž datum dvě třídy: kvartální `ES` (SOQ, obchod končí 9:30 ET) a týdenní `EW3` (16:00 ET).
  Vyhrála ta, kterou API vrátilo později, a pořadí se mezi dny měnilo. Po 9:30 ET univerzum zmlklo
  a hlídač #1604 bez stropu přepojil stream 55× do rollu, takže CumΔ chybělo i NQ. Odhalil to kořen
  streamer symbolu v `data/trades/{sym}/{den}.parquet`: 17. 12. jen `EW3`, 18. 12. jen `ES`.
  → Klíč mapy mezi dvěma zdroji musí nést každou dimenzi, která kontrakt rozlišuje (trading class,
  podklad), a chybějící protějšek je mezera, ne nejbližší shoda. Zásah hlídače, který příčinu
  nevyřeší, má strop.

- **2026-12-20 — varianta s chybovým stavem bez cesty ven (#2039, ADR-0064 bod 5).** Vlastníkovi
  jsem nabídl „při vadě dat záznam stojí“ a neověřil, čím se zastavený záznam odblokuje. Opravný
  skript den bez měřených minut odmítne a k zastavení stačil restart enginu v první části dne
  rollu. Odhalil to nezávislý ověřovatel; vlastník rozhodoval podruhé a zvolil vyřazení minut.
  → U každé varianty, která má stav „stojí“ nebo „čeká na opravu“, předem ověřit nástroj, kterým
  se z něj dostane, kdo ho spustí a jak často se to může stát.

- **2026-12-19 — oprava po nálezu ověřovatele vnesla nový blokující nález (#2045).** Při doplňování
  pravidla pro přiřazení minuty kontraktu jsem bez pohledu do dat vyřadil bary historie s nulovým
  objemem. Minuty bez obchodu jsou přitom běžné (partice `2026-11-29`: 18 z 60 u ES, 30 z 60
  u NQ), takže by ověření rollu NQ neprošlo při každém rollu. Odhalilo to další kolo ověřovatele.
  → Po zapracování nálezů pustit ověřovatele znovu nad samotnou opravou; nové pravidlo nad daty
  nejdřív zkusit na skutečné partici (stačí počty podle `source` a `volume`).

- **2026-12-18 — tvrzení o cizí datové řadě převzaté z vlastního dřívějšího zápisu (#2045).** Návrh
  ADR-0064 převzal ze zápisu #2029 větu „sváteční seance v denní řadě Yahoo nejsou“. Nezávislý
  ověřovatel porovnal bary po 16 svátcích s minutami aplikace: po svátku v pondělí až čtvrtek začíná
  bar Yahoo openem sváteční seance. Věta přežila tři PR, protože audit #2029 měřil shodu přes
  všechny seance, kde se 16 dnů ztratí.
  → Vlastnost cizí řady (hranice baru, svátky, roll) ověřit na okrajových dnech zvlášť, ne jen
  souhrnnou shodou. Větu z dřívějšího dokumentu brát jako hypotézu, dokud ji neověří data.

- **2026-12-18 — četnost přes všechny dny jako odhad pro dny po signálu (#2046).** První verze
  auditu doporučila filtr „závěr nad put wall dne“, protože platí v 77 % všech dnů ES. Po slabém
  závěru platí jen v 5 ze 16: signál (cena spadla) a podmínka (cena nad podporou) spolu souvisejí.
  → Když podmínka filtruje signál, počítat její četnost na dnech signálu (na už změřených datech,
  bez výsledků obchodů) a u odhadu z malého počtu uvést interval.

- **2026-12-14 — záloha pro start bez IBKR selhala přesně v rollu (#1986).** Cache discovery nesla
  jeden front kontrakt a jeho řetěz. Od roll date ji pravidlo ADR-0039 správně zahodilo a nic jiného
  nezbylo, takže server bez IBKR 10. 12. po settle nezaložil pipeline. Předpoklad „záznam před
  rollem nese i expirace dalšího kontraktu“ vyvrátilo až srovnání s tasty: `reqSecDefOptParams`
  vrací řetěz jen pro `conId` podkladu (řetěz H7 začíná EW3 18. 12., týdenní 14.–17. 12. jsou na Z6).
  → U zálohy stavu, který se mění v kalendáři (roll, expirace), otestovat okamžik přechodu a stáří
  bez obnovy, ne jen běžný den. Předpoklad o obsahu odpovědi API ověřit na datech z obou stran
  přechodu.
- **2026-12-14 — tasty po kvartálním rollu dva dny na starém kontraktu (#1991).** IBKR pipeline
  přešla 10. 12. v settle na H7, tasty front future zůstal na Z6 do restartu 12. 12. CVD podkladu
  tak měřilo jiný kontrakt než bary a řetěz a hodinová „Shoda barů“ ukazovala 0/60. Cache
  `SymbolMap._front_future` se plnila jednou za běh procesu a komentář „roll řeší restart nebo
  změna dne“ tvrdil obnovu, kterou žádný kód nedělal. → Cache hodnoty, která se v čase mění
  (front kontrakt, roll), nese klíč okamžiku platnosti. Dva zdroje téhož rozhodnutí vyhodnocují
  pravidlo ve stejný okamžik a log porovná výsledek přes společný údaj (datum expirace, ne ticker).
- **2026-12-10 — „aspoň jedna změněná strana“ publikaci OI nedokazuje (#1965).**
  Stráž #1952 pustila bod ρ NQ 4. 12. 2026, protože se v archivu změnilo 18 z 212 IBKR stran.
  CME tehdy vydalo nové OI jen na křídlech, u podkladu se nezměnilo 0 z 96 stran, a bod posunul
  ρ NQ o 5 %. Odhalilo to srovnání podle vzdálenosti od podkladu, ne celkový počet změn. → Úplnost
  publikace se posuzuje tam, kde data rozhodují (u podkladu), a podílem s prahem z historie, ne
  nulovou změnou. Práh se bere z rozdělení přes všechny obchodní dny, ne z jednoho případu.
- **2026-12-05 — zdi a flip závisely na poloze obálky striků a nic to neznačilo (#1940).**
  Restart 3. 12. přecentroval obálku ES a `total_gex` skočil z +61 na −340, put wall z 7250 na 7175
  bez tržní příčiny. I bez restartu ležela call wall ES do 25 b od okraje obálky v 5,8 % minut RTH.
  Výpočet byl správný, měnila se doména, nad kterou běží. Odhalilo to srovnání `/profile` před
  restartem a po něm. → U argmax a průchodu nulou nad useknutou doménou ukládat i doménu (řada
  `levelsband`) a v UI značit výsledek na jejím okraji. Restart nesmí doménu dne měnit (F17 #1849).
- **2026-12-05 — „dvě shodná čtení po okně publikace“ nepoznala, že CME OI nevydalo (#1952).**
  ES 4. 12. 2026 běžel celý den na OI z 2. 12. (archiv 12-04 = 12-03 ve 2 032 z 2 032 řádků) a nic
  v datech to neoznačilo. Finalita (#463) srovnává čtení téhož dne, `captured_ts` po okně (#1605)
  dokazuje jen čas čtení a kalibrace hlídala shodu jen dvojice D a D+1. Odhalil to až alert #1611
  nad křídly tasty a srovnání archivu s předchozím obchodním dnem. → Že data nesou novou publikaci,
  se pozná jen podle hodnot proti předchozí publikaci, ne podle času čtení ani shody opakovaných
  čtení (třetí výskyt po #1605 a #1609). Kontrola je `OIEodRepository.ibkr_vs_previous_day`
  (kalibrace ρ/α a `/status.ibkr_oi_published`).
- **2026-11-30 — dva obnovovací mechanismy bez společného vlastníka streamu zdvojily objem ES na 16 hodin (#1919).**
  Po návratu IB Gateway (05:08 UTC) obnovil hlídač stall `restart_bars` stream `reqRealTimeBars` a 9 s nato
  `resubscribe` po reconnectu založil druhý, aniž by první zrušil. Oba krmily `on_bar_update`, každý 5s bar
  šel do minuty dvakrát. Stejně by zdvojila i vynucená obnova bez reconnectu (`resubscribe_now`, #517) a
  k tomu handler spotu (ib_async na týž kontrakt vrací týž `Ticker`). Hodinový log `Shoda barů` hlásil
  medián objemu 0,500 šestnáct hodin, ale práh neměl, takže to odhalilo až porovnání server × PC.
  → Subskripce, kterou obnovuje víc cest, má jednoho vlastníka, a ten při každé obnově nejdřív uvolní
  předchozí (`UnderlyingSubscriptions`). Metrika, která chybu měří, potřebuje i práh a upozornění.
- **2026-11-29 — po spánku notebooku vypadaly kotace z doby před ním čerstvé (#1784).**
  Stáří kotace (`stale_age`) bylo `time.monotonic()` minus čas příjmu. Ve VM WSL2 stojí přes spánek
  hostitele celá VM a Linux `CLOCK_MONOTONIC` uspání nepočítá. Po probuzení si nástěnné hodiny čas
  dorovnají, monotónní ne. 6. 11. tak ES v 15:11 UTC neslo 102 kotací z 08:55 se stářím 2,7–14 s
  a GEX, zdi i mapa se počítaly z dat starých 6 h. Mechanismus zbývá potvrdit sondou hodin
  (`scripts/probe_clock_sleep_1784.py`), oprava je obranná a platí pro oba kandidáty.
  → Stáří měřené monotónními hodinami je jen stáří běhu procesu. Kde proces může zamrznout (spánek
  hostitele, pauza VM), se rozchod nástěnných a monotónních hodin hlídá a data z doby před ním se
  zahodí. Totéž platí pro klienta: časovače prohlížeče ve spánku stojí, socket může viset.
  Dodatek 2. 12.: zahozená cache nestačila, protože `levels` se psal vždy a z prázdného vstupu vyšlo
  `total_gex` 0 bez zdí. → Výpočet z nulového počtu platných vstupů není měření; každá odvozená řada
  se ptá, jestli měla aspoň jeden vstup, jinak minuta zůstává mezerou.
  Dodatek 15. 12. (#2015): totéž platí pro časovače asyncio. Jedno `wait_for` přes víkend se
  o 22 minut spánku PC zpozdilo a snímky QQQ 9:15 i 9:31 ET 14. 12. propadly. → Čekání na čas
  na zdi jde po krocích kratších, než je potřebná přesnost, a po každém se znovu čtou hodiny
  (`tasty/plan_chain.wait_until`).
- **2026-11-25 — bar IBKR první minuty po reconnectu nesl jen půl minuty a přebil úplný bar z tasty (#1876).**
  `RealTimeBarAggregator` skládal minutu z 5s barů, které právě přišly, a úplnost nesledoval. Po
  Error 1100 začal stream v :30 a bar ES 24. 11. 05:27 UTC měl objem 17 místo ~60. Protože přišel
  včas, vyhrál nad úplným barem z tasty. Pro tasty pravidlo úplnosti bylo (#1772), pro IBKR ne:
  IBKR se bral jako měřený z definice.
  → Každý zdroj baru dokládá úplnost minuty sám, i ten primární. Bar IBKR platí, jen když 5s bary
  pokryly :00–:55 bez díry, jinak tasty nebo mezera. Mezera znamená smazat i provizorní zápis
  (ADR-0005), jinak v partici zůstane zlomek minuty jako změřený.
- **2026-11-24 — čerstvá kotace bez ceny: stáří neříká, že cena platí (#1869, #1871).** Odběr plánu
  QQQ i snímek řetězu cenu zahodí, když neplatí `0 ≤ bid ≤ ask` a `ask > 0`. K řádku ale uloží jen
  čerstvé stáří, důvod ne. 20. 11. tak měly puty plánu v RTH 21 a 8 minut s NULL bid/ask při stáří
  ≤ 1,5 s. Šlo o překříženou kotaci, nebo o prázdnou stranu, a zpětně to nejde poznat. Na takovou
  minutu padl vstup A a zpráva o vstupu šla bez R:R. Snímek 9:31 ET odmítl tři řádky 1DTE a přesto
  se označil jako „úplný“. Mezi odmítnutými byla záložní varianta, a tak přecenění nezapsalo nic.
  24. 11. měla stejná sestava 0 takových minut a vstup s kotací prošel. Chyba je řídká a závisí na trhu.
  → Čerstvé stáří ještě neznamená platnou hodnotu. Kde kód hodnotu zahodí, chybí bez uloženého
  důvodu i diagnóza (varianty opravy jsou v #1871). „Úplný“ musí znamenat totéž pro snímek i pro
  jeho konzumenta. Jedna úspěšná seance řídkou chybu nevyvrací, proto se ověření naživo opakuje
  přes víc seancí.
- **2026-11-24 — partice nesla jinou minutu než konzumenti: provizorní bar přebil bar z tasty (#1877).**
  Cyklus M zapsal provizorní bar rozdělané minuty (ADR-0005) se zdrojem `ibkr`. V M+1 IBKR mlčel
  (Error 1100) a bar M dostali konzumenti z tasty, jenže upsert podle `bar_source_rank` nechal
  vyšší původ. Partice tak držela ES objem 11 místo celé minuty. Testy #1772 pokryly výpadek bez
  provizorního baru, ne výpadek uprostřed minuty.
  → Pravidlo přednosti původu platí pro backfill. Bar, který cyklus rozhodl pro konzumenty, se zapíše
  bez ohledu na to, co v partici leží. Test výpadku má začít uprostřed minuty, s provizorním zápisem.
- **2026-11-18 — neměřený objem IBKR jako 0,0 dal po restartu duchový přírůstek (#1835).** Adaptér
  převáděl `ticker.volume` NaN na 0,0. Čerstvý ticker ib_async nese NaN, dokud nedorazí tick objemu,
  a to se stává jen při první subskripci kontraktu po startu procesu. `SessionVolumes` pak vzal 0 jako
  referenci a další sweep započetl celý denní kumulativ: ES 17. 11. 18:15 `printvol` 38 129 místo
  +1 085. Oprava v `SessionVolumes` (restart jako časová díra) by léčila symptom a každému kontraktu
  by po startu vzala ještě jednu minutu přírůstku.
  → „Neměřeno“ je `None`, ne nula, už v adaptéru. Výchozí NaN knihovny nikdy nepřevádět na číslo. Když
  se nula objeví jen v určitém stavu procesu (po startu), hledat příčinu ve zdroji hodnoty, ne v konzumentu.
- **2026-11-17 — dedup klíč s dnem zahodil druhý release téže řady v jeden den (#1298).** `dedup_hash`
  = titulek + den platil i pro kalendář FF, takže dohánějící NFP 16. 12. 2025 13:29 a aktuální 13:30
  (stejně PPI, Core PCE, JOLTS po shutdownu, ADP Weekly každý týden) skončily na `ON CONFLICT DO
  NOTHING` a aktuální release s forecastem v DB chyběl (dry-run: 172 položek od 2023, 12 USD High). Klíč s minutou
  sám nestačil: FF po zveřejnění posouvá čas položky i ve widget feedu (103 řádků za 3,5 měsíce)
  a z posunu by byl druhý řádek. Denní klíč tenhle posun do té doby tiše pohlcoval.
  → Identitu záznamu odvodit od toho, co zdroj skutečně garantuje, a ověřit na datech obě chyby:
  sloučení dvou různých položek i rozdělení jedné posunuté. Když zdroj nemá stabilní id, párovat
  ve skupině proti celému snímku zdroje (posun 1:1), ne jen jemnějším klíčem.
- **2026-11-13 — close baru minuty zprávy jako „cena před zprávou“ (#1502).** Bar nese `ts` začátku
  minuty, ale close je cena na jejím konci. `_last_before(t)` bral bar s `ts < t`, takže u zprávy
  v M + s měl základ cenu z M + 1, tedy po zprávě, a okno začínalo až barem M+1. Uprostřed minuty
  bylo 89 % reakcí. Release ISM ve 14:00:00 a headline o něm ve 14:00:40: headline měl skok už
  v základu a vyšel −18,6 bp jako čistý vzorek místo +81,8 bp. Výchylka (ADR-0043) a výnos releasu
  (ADR-0044) přitom měřily správně od celé minuty, takže dvě cesty k téže veličině se lišily.
  → U minutových barů je „před okamžikem t“ jen bar uzavřený do t (`ts + 1 min ≤ t`). Než se
  porovná čas s `ts` baru, rozhodnout, jestli jde o začátek, nebo konec jeho intervalu. Když se
  posune začátek měření, posouvá se i úsek, který hlídá kontaminace, zralost (provizorní poslední
  bar, ADR-0005) a spot pro režim.
- **2026-11-12 — po probuzení ze spánku vypadal objem z cache jako čerstvý (#1774).** Mezera
  přírůstku byla definovaná jen po kontraktu: kontrakt, který v minulém cyklu objem nesl, mezeru
  nemá. Po spánku 6. 11. 08:55–15:11 UTC ale minulý cyklus byl 6 h starý a první sweep vrátil
  u 208 z 318 kontraktů ES objem z doby před spánkem (`stale_age` 0–14 s). Čerstvý objem přišel
  až dalším sweepem ATM a křídel, takže 15:12 nesla Σ 47 981 a 15:14 Σ 14 467 (běžně stovky).
  Hypotéza z issue („objem díry spadne do první minuty“) neplatila, vyvrátila ji až data per
  kontrakt. Totéž měl verdikt CumΔ: minuta 15:11 byla „měřená“ přes interval 6 h.
  → „Mezi nimiž nic nechybí“ (18. 10.) platí i pro čas: mezera je i přeskočený štítek cyklu.
  Hodnota prvního pozorování po zamrznutí není nové pozorování, ověří ji až změna. Interval
  mezi vzorky trade větve delší než práh ticha je mezera. Rozbor gapu dělat per kontrakt
  a per minuta nad snímky, ne nad součty.
- **2026-11-09 — záporné `stale_age` v řádcích druhé expirace (#1768).** Snímek řetězu QQQ
  stavěl řádky expirací v cyklu a mezi nimi čekal na zápis partice (`await asyncio.to_thread`).
  Řádky 1DTE tak vznikly z kotací, které přišly až po okamžiku snímku: 9. 11. v 9:31 nesl řádek
  `stale_age` −0,04 s a kotaci z doby po štítku. Odhalil to rozbor partice při ověření naživo. →
  Řádky všech částí jednoho okamžiku postavit bez `await` a teprve potom zapisovat.
- **2026-11-03 — „aplikace stojí, data jsou ze včera“: jeden řádek vypršelé expirace přebil celý den (#1759).**
  Extended plán (`plan_extended_expiries`) vyřazoval prošlé expirace kalendářním dnem UTC, IBKR
  pipeline ale roluje v settle (#1331). Vypršelá expirace tak po settle přešla do extended plánu
  a do půlnoci UTC se psaly zmrzlé kotace. Minuta 00:00 podle plánu ze 23:59 skončila v partici
  dalšího dne a `list_days` (vyhrává nejmenší expirace s particí) přiřadil den vypršelé expiraci.
  Frontend (`expiryWithData`) pak výchozí expiraci v seznamu dnů nenašel a při každém načtení
  doskočil na včerejšek. Stalo se to třikrát (22. 10., 29. 10., 3. 11.), než to vlastník nahlásil.
  Odhalil to až dotaz `/instruments/NQ/days`, engine byl celou dobu zdravý. Je to druhý výskyt
  poučení #1331 níže. → Každý výběr „živých“ expirací filtrovat týmž helperem settle jako roll
  (bez trading class `history_expiry_settle`), ne kalendářním dnem. Invariant hlídat i v místě
  vzniku řádku (pojistka v `build_snapshot_rows`), protože plán může zůstat starý. Když UI ukazuje
  starý den a engine je zdravý, nejdřív se podívat na seznam dnů a expirací API.

- **2026-10-30 — poplatek paperu zafixovaný při startu enginu, nová verze parametrů ho minula (#1402).**
  `PaperBroker` dostal `fee_per_contract_usd` z parametrů setupů jednou v konstruktoru pipeline
  (`__main__`), smyčka nastavení předávala novou verzi jen `SetupEngine.apply_params`. Po params v2
  (30. 10. 10:03 UTC, 10 → 4,48 $) souhrn i kontext setupů počítaly 4,48 $, paper dál 10 $ až do
  restartu enginu. Stejný vzorec jako #438 (nastavení ze Settings se uložila, engine je nečetl).
  → Spotřebitel verzovaných parametrů drží celou platnou verzi, ne kopii pole ze startu. Novou verzi
  předává jedna funkce všem spotřebitelům (`__main__._apply_setup_params`) a test ověří, že ji
  dostanou všichni.

- **2026-10-25 — replay hodnotil bar N − 1 s razítkem N a okno ten posun převzalo, poslední bar dne se nehodnotil (#1641, #1642).**
  Decision-time konvence (#794) páruje rozhodovací minutu N s dokončeným barem N − 1. `replay`
  ale posílal do `walk_setup_path` celou `MinuteInputs` s razítkem N. Bar 19:59 tak nesl 20:00
  a filtr „bary od settle se nehodnotí“ ho zahodil. Timeout bral close baru 19:58, zásah úrovně
  měl `closed` o minutu později než živě a okno [settle D, settle E) posun zakrylo tím, že minutu
  settle vyřadilo. Replay sond to dělal správně (`bar_of`), dvě cesty k téže konvenci se rozešly
  a test parity s živým `SetupEngine` porovnával jen vznik setupů. Odhalila to kontrola okna
  #1464 proti živému rollu: cyklus minuty settle je poslední cyklus vypršelé pipeline (`__main__`).
  Minuta rozdílu v `closed` nebyla kosmetická. Posouvá konec blokace směru po sérii stopů, takže
  na NQ 19. 10. vznikl long v 15:00 místo nic. Ten long vyšel a smazal počítadlo stopů, takže
  večer vznikly další 4 setupy, celkem +3,35 R za den (ADR-0034, doplněk 25. 10.).
  → Převod rozhodovací minuty na bar dělá jedna funkce (`path_bar`). Test parity s živým enginem
  porovnává i výsledek, čas uzavření a R. Hranici okna offline nástroje odvozuj z kódu rollu.

- **2026-10-24 — model předpokládal znaménko ΔOI = znaménko toku a data ho tři týdny neověřila (#1612, #1665).**
  FA odhad `OI + α·net` (ADR-0011) bral čistý nákup jako otevírání pozic a čistý prodej jako
  zavírání. Zpětná validace měřila jen |ΔOI| proti objemu bez znaménka, takže předpoklad nikdo
  nezměřil. Od 1. 10. 2026 vycházel medián ΔOI/net u NQ v 7 z 10 bodů ≤ 0 a α NQ stála.
  Opravy mezitím řešily filtry stran (#1172, #1314, #1605) a zdroj znaménka (ADR-0057), ne model.
  Rozbor stran #1612 ukázal, že OI roste na 94 % (NQ) a 88 % (ES) stran s převahou prodeje
  a stabilní je jen ΔOI/objem (NQ 0,34, ES 0,25). Nahradil ho model `OI + ρ·objem seance`
  (ADR-0061).
  → U kalibrovaného modelu nejdřív ověřit jeho strukturní předpoklad, tedy znaménko a tvar
  vztahu na jednotlivých stranách, a teprve pak ladit filtry vstupu. Stojí-li kalibrace na ≤ 0
  víc dnů za sebou, rozložit strany podle znaménka vstupu × znaménka výsledku, než se přidá
  další filtr.

- **2026-10-23 — výběr řetězu podle existence souboru, ne podle obsahu (#1452).**
  `em_respect` bral levels z první expirace ≥ seance, která měla jakýkoli soubor dne D−1 nebo D.
  NQ 17. 9. tak dostal `20260917/levels/2026-09-16.parquet` bez jediné minuty seance a podíl
  negativní gammy vyšel NULL, ačkoli aktivní řetěz 20260918 měl flip ve všech 1 286 minutách.
  Tělo issue navíc počítalo minuty flipu přes celou partici, ne v okně seance do settle, takže
  dvě ze tří „nevysvětlených“ seancí byly ve skutečnosti správný NULL.
  → Partice se vybírá podle toho, co obsahuje pro dotazované okno (minuty seance do settle),
  ne podle toho, že existuje. Aktivní řetěz seance = ten s nejvíc minutami. Kontrola dat počítá
  ve stejném okně jako kód, jinak hledá chybu, která neexistuje.

- **2026-10-23 — odložená reakce zralá podle času zprávy, ne podle začátku svého okna (#1574).**
  Okna odložené zprávy začínají prvním obchodovaným barem po uzavírce, ale úloha ji vybrala
  jako zralou už v `ts_event + 60 min`. Pátek 21:04 tak byl „zralý“ hned po nedělním otevření
  a `compute_reactions` vzal poslední bar, který v okně zrovna byl: 44 % odložených minutových
  reakcí useknutých, natrvalo, protože doměřování existující hodnoty nepřepisuje.
  → Zralost měření se posuzuje od začátku okna, který měření samo zvolí, ne od času vstupu.
  Funkce, která okno počítá, dostane `now` a okno, které ještě neskončilo, nezměří. Výběr kandidátů
  přitom nesmí nezralé případy znovu a znovu číst (víkend = stovky zpráv × čtení barů každý cyklus).
  Rozvrh `marketclock` k tomu stačí, bary nejsou potřeba.

- **2026-10-23 — fallback držel poslední cenu tasty i po jejím zestárnutí a cyklus ji bral jako živou (#1600, #1623).**
  `SpotFallback.resolve` vrací při nečerstvé tasty `price=None`, takže `fallback_price` v `__main__`
  se neaktualizuje. `spot_override` ho pak vracel bez stáří a minutový cyklus neměl jak poznat,
  že cena je minuty stará. ES 7. 10. 18:51–18:55 UTC stál spot na 7854,62 (mid), bar měl rozsah
  7855,5–7857,0; verdikt dne odmítal jen NaN a nulu. Odhalila to rekonstrukce spotu z hlasu
  `walls_distance` při revizi vah (#1113).
  → Cena předávaná mezi vrstvami nese okamžik, ke kterému platí (`compute/spot.PriceAt`), a každý
  spotřebitel rozhoduje o stáří sám. „Poslední známá hodnota“ bez času je zmrzlé číslo
  (SPEC 3.7). Druhý živý zdroj téhož feedu (close 5s baru) má přednost před cizím zdrojem
  (tasty mid). Oprava vstupu mechaniky jde pod příznak v6 (ADR-0057 bod 11).

- **2026-10-22 — reference přírůstku z maxima seance potřebuje vlastní reset na hranici seance, dřív ho nesl pokles (#1602).**
  `SetupEngine._flows` a `TendencyEngine._flows` držely referenci objemu přes 17:00 CT.
  - Proti poslední hodnotě to nevadilo: kumulativ IBKR začíná seanci od ~0, první nízké číslo
    se bralo jako pokles a samo se stalo referencí.
  - S maximem seance by celý další den dal 0, dokud by objem nepřerostl včerejší maximum.
  - Totéž hrozí v replayi, který nese stav mezi denními particemi, a po předání řetězu v rollu.

  Odhalil to návrh engine části #1602. Reset dřív nikde nebyl, protože ho zastupoval pokles.
  → Kdo mění referenci kumulativu z poslední hodnoty na maximum, nuluje stav na hranici seance
  (`SessionVolumes.roll`, `roll_session`). Test přechodu seance musí mít první hodnotu nad
  včerejším maximem. Oprava vstupu mechaniky před bumpem jde pod příznak v6 (ADR-0057 bod 11),
  aby šel `main` dál nasadit kdykoli.

- **2026-10-20 — roll v settle zahodil stav kalibrovaného řetězu a mezera blokovala α každý den (#1460).**
  Tracker netu řetězu D+1 žil v runtime pipeline, která se v settle zastaví. Nová pipeline
  začala s novým trackerem: tisky od posledního zápisu sekundáru (každý 3. cyklus) do první
  měřené minuty se ztratily. Trasy tisků mířily přes pipeline, takže mezi zastavením staré
  a založením nové nedoručily nic. Pravidlo „den s mezerou bod nedá“ by tak α pod tisky
  nedalo nikdy. První oprava byla výjimka ve čtenáři (B), měřila ale okno a kadenci a v netu
  dál chyběly 2–5 min tisků. → Stav, který patří entitě (řetěz), nesmí žít v kontejneru
  s kratší životností (pipeline). Při přechodu ho předat a cesty k němu (trasy tisků)
  adresovat stavem, ne kontejnerem. Výjimka ve čtenáři je workaround, ne oprava. Test: celý
  den se vzorky každou minutu a předáním v rollu (všední den, pátek, nedělní open, zimní čas,
  zkrácená seance) a mutace „tisky mezi zastavením a založením se ztratí“ (α 0,44 místo 0,40).

- **2026-10-20 — kalibrace α vybírala řetěz pořadím adresářů, ne jeho rolí v seanci (#1580, #1460).**
  `collect_alpha_calibration` brala nejvzdálenější expiraci s platným bodem. Předpoklad „den má
  dvě expirace s daty“ přestal platit rollem v settle (#1331): D+2 píše netflow dne D od ~20:05 UTC
  a jejích 55 minut toku vyhrálo nad celodenním sekundárem D+1 (α ES 0,505 místo 0,263). Při
  opravě se ukázalo, že chybějící řádek netflow mezeru neprozradí: sekundár ho píše jen každý
  N-tý cyklus (ES ~3 min). → Vstup kalibrace vybírat podle role v seanci (první expirace po D,
  bez náhrady) a stav, který čtenář potřebuje rozlišit (mezera × kadence), ukládat výslovně
  (`netgap`), ne odvozovat z chybějícího řádku. Test: D+1 i D+2 s daty, mezera na začátku seance
  v předchozí UTC partici.

- **2026-10-18 — netflow vynechával strany s netem 0, α ES vyšla o ~9 % nižší (#1582).**
  Filtr `if net != 0.0` (od #232, bez ADR) slil „naměřená nula“ a „strana se nesleduje“ do
  chybějícího řádku. Strana s návratem na 0 z partice zmizela a čtenáři „poslední řádek ≤ T“
  (kalibrace α v řezu 21:00, navázání po restartu i v denním rollu) vzali její starou
  nenulovou hodnotu. ES 7. 10. tím změnil znaménko mediánu bodu α. → Kumulativní řada, kterou
  se čte „poslední hodnota“, zapisuje i nulu; chybějící řádek smí znamenat jen „neměří se“.
  Test: návrat strany na 0 a navázání nového runtime (restart i roll ze sekundáru).

- **2026-10-18 — navázání kumulativů po restartu nerozlišovalo zdroj ani mezeru (#1460).**
  Seed CumΔ a netu bral poslední řádek seance bez ohledu na `source` a NULL četl jako 0.
  `restore_net_volume` (`setdefault`) zahodil uložený základ strany, kterou tracker už měl.
  Seed netu vynechal strany mimo pásmo a po rollu je dostane nový aktivní řetěz užší.
  Pod v5 se neprojevil filtr zdroje, NULL ani přičítání (jeden zdroj, žádné NULL, mapa při
  seedu prázdná). Vynechané strany mimo pásmo ano: pásmo je grow-only, takže nový runtime po
  restartu uprostřed seance nebo po rollu v settle začne užší. Strana se po rozšíření pásma
  vrátila od nuly a řádek netflow přepsal uložený kumulativ (FA, bod α).
  Pod v6 by ale engine nasazený v pauze 16:00–17:00 CT, která ještě patří seanci D, navázal
  na midpointovou úroveň. Mezera by vynulovala CumΔ a tisky před prvním cyklem by se ztratily.
  Odhalila to mapa čtenářů a zapisovačů pro ADR-0057. → Kumulativ navazovaný z partic se filtruje
  podle zdroje, který ho vyrobil (`cumdelta.stored_sources`, NULL = starší konvence), a NULL
  přeskakuje. Uložený základ se přičítá jako `restore_cum`. Test: restart v pauze po změně zdroje
  nad particí ze starého image (`pq.write_table` bez nového sloupce); strana mimo pásmo po
  restartu/rollu.

- **2026-10-18 — verdikt minuty a obsah řádku pokrývaly různé intervaly (#1460, review 1a).**
  Vzorek trade větve se bral na začátku iterace, tisky řádku se ale uzavíraly až po sweepu
  (ES +20–35 s, NQ +40–55 s). Výpadek mezi vzorkem a uzávěrkou skončil v řádku označeném
  za měřený a řádek po něm, úplný, dostal NULL. Roll seance po sweepu stejně tiše smazal tisky
  od openu 17:00 CT v řádku, který vzorky označily za měřený. → Interval dat, o kterém rozhoduje
  verdikt, se řeže v okamžiku vzorku (`CumDeltaTracker.seal`), ne v okamžiku zápisu; data jiné
  periody, než ve které je stav, čekají stranou na její začátek, místo aby je reset smazal.
  Test: pád streamu po vzorku a před uzávěrkou; tisk nové seance před rollem.

- **2026-10-26 — CVD podkladu po restartu začínalo od nuly a roll seance mazal tisky po openu: tentýž vzorec v druhém trackeru (#1603, #1633).**
  `FuturesCvdTracker.restore_cum` měl od #829 (24. 8.) unit test, ale v `engine/src` žádného
  volajícího. Restart uprostřed seance proto shodil linku CVD svisle k nule. Restart v pauze
  (aktualizace Docker Desktop ve 21:10 UTC 21. a 22. 10.) psal nulu do celé pauzy a Daily, který bere
  poslední stav seance, by kreslil 0 místo úrovně z konce obchodování. `on_event` přičítal tisk rovnou
  do kumulativu a roll smazal i rozdělanou minutu, takže zahodil tisky od openu do prvního cyklu
  nové seance, u NQ až do rollu v cyklu ES. Stejnou chybu opravil 18. 10. #1460 v trackeru opcí
  (záznam výše), u CVD zůstala.
  → Kumulativ se plní až uzávěrkou minuty a reset na hranici seance maže jen kumulativ. Rozdělaná
  minuta přejde do nové seance, jen když ji instrument od začátku pauzy uzavřel; jinak nese tok
  staré seance (front future bez běžící pipeline). Navázání po restartu potřebuje test runtime
  (nový runtime nad particí → první řádek), unit test metody nestačí. Test: restart v pauze, tisk
  nové seance před rollem pro instrument, za který roluje jiný runtime.

- **2026-10-18 — přírůstek kumulativu přes mezeru v krmení připsán jedné minutě (#1460).**
  `_last_volume` mazal jen roll seance, takže stav objemu kontraktu přežil cykly bez baru
  (fallback řetězu s `volume=None`, kotace nad `quote_max_age_s`) a návratový bar připsal
  přírůstek celé mezery jedné minutě. 2. 10. tak pod midpointem daly dvě minuty −948 455 CumΔ
  a `printvol` 41 468 v jedné minutě (medián 81); příčinu našla až analýza dat (#1460, nález
  16. 10.). Opačná strana téhož vzorce: bar s přírůstkem 0 z kotace v cache (křídla po 3
  cyklech) vyprázdnil počítadla tisků a další bar připsal tisky dřívějších minut struktuře.
  → Přírůstek kumulativu platí jen mezi dvěma pozorováními, mezi nimiž nic nechybí: stav pod
  tisky drží jen z minulého cyklu (`_fed`, `begin_cycle`) a bar bez přírůstku interval tisků
  neuzavírá. Počítadla vyprázdní bar s přírůstkem (rozklad), bar s poklesem kumulativu a bar,
  který stav objemu zakládá (oba bez rozkladu); mezera v minutě baru nebo baru bez přírůstku
  mezi tím = NULL. Výpadek mezi vzorkem a barem téže minuty to nepozná — bar po sweepu bere
  i tisky po řezu vzorku, rozklad a pokrytí jsou proto jen metrika (ADR-0057 doplněk). Podíl
  počítat jen z čitatele a jmenovatele téhož intervalu, bez jmenovatele `null`, ne 0.
  Test: 30 cyklů bez baru a návrat +3000; fallback a stará kotace přes `run_cycle`; 2 bary
  s přírůstkem 0 a pak +30 → rozklad (30, 30, 0), pod midpointem (v5) beze změny (30, 10, 20).

- **2026-10-18 — široký OI z tasty se po prvním zápisu dne neobnovil, α NQ dostávala ΔOI = 0 (#1605), podruhé po #1314.**
  `wide_oi_once` měl psát jen striky mimo IBKR obálku a „co je pokryté" zjišťoval dotazem
  `values_for` na archiv dne. Ten vracel všechny řádky, i ty, které zapsal tasty sám: první běh
  v 00:00 UTC zapsal řetěz s předchozí publikací CME a od dalšího běhu byl každý strike „pokrytý",
  do konce dne se nepřepsal. Mimo obálku jelo ~55 % Σ OI 0DTE řetězu na den starých číslech,
  publikace dne expirace se do archivu (R4) nezapsala a kalibrace α, která sčítala strany bez
  ohledu na zdroj a čas, na nich dostala ΔOI přesně 0 (NQ od 5. 10. medián 0 v 7 z 8 bodů).
  Finalita #1314 tomu nezabránila: potvrzuje jen univerzum IBKR čtení. Druhá past při opravě:
  IBKR razítkuje `captured_ts` začátkem cyklu, ne časem zápisu, takže 169 platných IBKR řádků má
  `tasty_captured_ts > captured_ts` — porovnávat časy dvou zdrojů nejde. Odhalil to rozpad stran
  bodu podle zdroje hodnoty v archivu D+1 při triáži podezřelých nul ve `fa_alpha_history`.
  → Dotaz „je to už pokryté?" se ptá jen na zápisy **jiného** zdroje (původ = vyplněný
  `captured_ts`), nikdy na vlastní. Ochranu cizího řádku dává stráž v SQL (`ON CONFLICT … WHERE`),
  ne srovnání časů. Výpočet nad archivem se dvěma zdroji bere jen hodnoty, jejichž původ a čas
  dokazují měření po publikaci; ostatní jsou „nevíme" (#1172) a zužují klíče, ne nulu. Klíč cache
  nad takovým archivem nese poslední zápis obou zdrojů. Test: druhý běh téhož dne po změně zdroje
  vlastní řádek přepíše, cizí ne.

- **2026-10-18 — Bluesky za 6 dní tiše ztratil ~2,5 h postů, v oknech CPI a PPI nic (#1509).**
  Za 12.–17. 10. 161 reconnectů Jetstreamu (`keepalive ping timeout` na pomalé lince); v oknech
  CPI 14. 10. 12:30–12:40 UTC a PPI 15. 10. 12:25–12:40 UTC 0 eventů. Příčiny: reconnect bez
  `cursor` začínal živým proudem, takže posty z výpadku i backoffu se ztratily bez chyby v logu.
  Backoff se po úspěšném připojení nevracel: reset stál za `await` session, která končí jen výjimkou,
  a po pár pádech zůstal natrvalo na 60 s. Odhalil to log reconnectů po nasazení 10. 10. a propad
  Bluesky eventů po hodinách proti minulé sobotě, rozsah pak triáž. → Kde zdroj nabízí cursor nebo
  replay, reconnect ho používá. Do logu jde délka výpadku a počet dohnaných zpráv. Hranici přehrání
  deduplikuje stream sám. Backoff resetovat tam, kde se úspěch skutečně pozná (první doručený rámec),
  ne za voláním, které končí jen výjimkou.

- **2026-10-20 — denní kumulativ volume IBKR není monotónní, přírůstek proti poslední hodnotě ho započetl znovu (#1602).**
  IBKR kumulativ kontraktu kmitá o 1–2 kontrakty po celou seanci (ES 15. 10. v RTH 10,5 %
  kontrakt-minut) a v pauze Globexu propadá o desetitisíce. Opt Vol, Δ Flow C/P i Daily
  připočítávaly každý návrat znovu (RTH +12–70 %) a NULL z tasty fallbacku braly jako 0, takže
  první minuta IBKR nesla celý denní kumulativ (Daily ES 7. 10. 1 623 419 místo 305 961). Odhalil
  to až rozbor dat k #1460. → Přírůstek kumulativu se počítá proti průběžnému maximu seance, ne
  proti poslední hodnotě; NULL ani chybějící řádek referenci nemění a první výskyt jen založí
  stav. Totéž pravidlo platí ve všech kopiích výpočtu (API, frontend, živý append z WS, engine).
  Uzavřené dny jdou do cache prohlížeče `immutable` podle URL, takže změna vzorce potřebuje
  verzi v URL a stráž verze v API. Test: kmitání, propad a návrat, NULL uprostřed seance, první
  výskyt pozdě, minuta jiné seance ve frontě WS.

- **2026-10-17 — track record verdiktu dne vznikal jen při otevřeném Briefingu a ze dvou implementací s různými vstupy (#1595).**
  Verdikt počítal a přes POST ukládal frontend, jen když byl Briefing před openem otevřený: v3
  (24. 9.–16. 10.) má 5 řádků, všechny NQ, ES žádný. Engine měl pro automatický scénář vlastní port
  pravidel s jinými vstupy. PDC bral jako RTH close (oprava #1241 šla jen do enginu), frontend
  poslední Globex bar. Dále živý spot proti close 1m baru, aktivní expirace proti volbě v hlavičce
  a svíčky W 60 / 240 120 proti W 80 / 240 90. PDC se 12.–16. 10. lišilo u ES až o 6,25 b.,
  u NQ až o 62,75 b. a ve 2 z 10 seancí dalo opačný hlas overnight (u ES 12. 10. by rozhodl mezi long
  a bez převahy). V pondělí frontend PDC neměl vůbec (nedělní partice, #1596). Odhalil to rozbor
  tvrdých dat při návrhu zápisu z enginu: partice barů proti uloženým `votes`.
  → Data pro vyhodnocení zapisuje server bez ohledu na otevřené UI. Pravidla mají jednu implementaci
  (engine `compute/`), UI ukazuje uložený výsledek. Vstupy (PDC, cena, expirace, počty svíček) se
  berou z jednoho místa. Port do druhého jazyka se bez společného golden testu nedělá
  (`engine/tests/golden/dayverdict_1595.json`).
- **2026-10-16 — verdikt dne šel zapsat i po US openu a po settle (#1585): „před openem“ jen v docstringu.**
  Vyhodnocení měří pohyb od US openu do settle, docstring upsertu počítal se změnou „před openem“,
  ale API hlídalo jen obchodní den. Otevřený Briefing posílal POST při každé změně hlasů a hlas
  overnight nese aktuální cenu. Pět z 13 řádků na produkci tak vzniklo nebo se přepsalo po openu,
  u id 2 se předpověď z doby před openem ztratila. Odhalila to inventura spotřebitelů midpointu (#1459).
  → Uložená předpověď má časovou bránu v zapisující vrstvě, ne v komentáři. Brána a vyhodnocení čtou
  tutéž hranici (`settle.us_open_ts`) a uložený čas je okamžik, který brána ověřila (jeden zdroj
  času, viz #1323). Test hranice v létě i v zimě, po settle a po doplnění výsledku.
- **2026-10-16 — živá linka CVD futures stála až hodinu, v agregaci a playbacku zmizela (#1578), podruhé po #1273.**
  Engine `futures_cvd` posílal a handler WS ho přijal. Ruční výčty polí ho ale cestou ztratily na třech
  místech: v `appendMinute` (řádek flow jen s `cum_delta`), v `aggregateDay` a v `slicePanels`.
  `slicePanels` vynechal i Evo OI. `assembleReplayDay` drží díru poslední hodnotou, proto linka
  nespadla, jen zamrzla na hodnotě z fetche. Chybu nehlásila konzole ani TypeScript, protože volitelná
  pole `PanelSeries` výčet tiše vynechá. Na chybu se přišlo inventurou spotřebitelů pro ADR-0057 (#1459).
  → Přenos řádku kanálu se skládá rozprostřením (`{ ...minute.flow, tsIso }`). Funkce, která
  přestavuje `PanelSeries` výčtem, potřebuje test se sadou klíčů nad fixture typovaným `Required<…>`.
  Nové volitelné pole pak bez doplnění do testu neprojde `tsc -b`, je to automatická kontrola místo
  pravidla. Dnes ho mají `aggregateDay` a `slicePanels`.
- **2026-10-15 — stráž bloků hledala začátek seance jen v téže partici (#1390), podruhé po #1002.**
  Oprava barů 14.–16. 7. odmítla 5 bloků 00:00–20:59 UTC jako „bez měřené minuty téže seance“, přestože
  bary IBKR U6 seděly na měřené minuty dne s odchylkou 0,000 %. Partice jsou podle UTC dne, seance ale
  začíná 17:00 CT předchozího dne (v červenci 22:00 UTC). Engine ty dny měřil jen 22:00–23:59 UTC, tedy
  začátek seance dalšího dne. Měřené minuty seance bloku ležely v předchozí partici a stráž
  (`plan_day_refill` → `_edge_deviations`) dostávala jen minuty partice dne.
  Stejnou chybu měla rekonstrukce minut #617: „co už máme“ četla jen partici dne seance (`bar_minutes`)
  a večerní blok doplnila podruhé; opraveno přes `bar_minutes_for_days` (#1002).
  → Kdo v datech dělených podle UTC dne hledá „tutéž seanci“, čte i předchozí partici (doplněno do
  pravidla „Obchodní den, ne kalendářní“ v AGENTS.md). Test na blok od půlnoci, jehož seance má měřené
  minuty jen ve večeru předchozí partice.
- **2026-10-15 — čtení partice s výběrem sloupců bez `schema=` spadlo na starých particích (#1390).**
  `measured_bar_closes` četl `columns=[…, "source"]` bez schématu. Partice barů z doby před #1055
  (14.–16. 7. 2026) sloupec `source` nemají, takže oprava barů #1300 skončila `ArrowInvalid: No match
  for FieldRef.Name(source)` ještě v dry-runu. Docstring přitom sliboval „i NULL ze starých partic“.
  Ostatní čtenáři barů (`read_bars`, zápisový buffer) schéma předávají. Testy psaly partice současným
  zapisovačem, takže starý tvar nikdy neviděly.
  → Partici s rozšiřovaným schématem číst vždy s `schema=<SCHEMA>` (chybějící sloupec = NULL). Test
  čtenáře založit i nad particí ve starém tvaru, zapsanou přímo přes `pq.write_table`.

- **2026-10-13 — blok jiného kontraktu nejde poznat jen podle vráceného skoku stejné velikosti (#1390).**
  Kontaminace 8.–18. 9. 2026 (záloha `data/backup/bars-1232`) tvoří 52 párů skok/návrat se zbytkem ≤ 8 %.
  Stejně těsné páry ale dávají i skutečné pohyby z 2.–9. 4. 2025 (cla, falešná zpráva o pauze 7. 4.:
  +108 bp a za 9 min −97 bp). Rozliší je klid trhu: kolem bloku jiného kontraktu je medián minutového
  pohybu ≤ 3,5 bp, kolem skutečného vrácení 7–137 bp. Odhalilo to přeměření prahu na záloze i na celém
  archivu, ne na vzorku. → Práh detektoru kalibrovat na známých kladných **i** záporných případech
  z archivu (`scripts/scan_bar_jumps.py`: zbytek ≤ 10 % a klid ≤ 5 bp).

- **2026-10-13 — oprava partic 9. 9. byla hotová od 1. 10., issue o ní nevědělo (#1299).** Běh
  `backfill_bars.py --replace-wrong-contract` při vývoji #1350 přepsal partice ES a NQ z 9. 9. Výsledek
  skončil jen ve zprávě commitu `c2c1a7d`; #1299 zůstalo otevřené a #1390 plánovalo opravu znovu do pauzy.
  Odhalilo to `ls` času změny partice před plánovaným dry-runem. → Po každém `--apply` nad produkčními
  daty napsat do dotčeného issue komentář (příkaz, počty před a po, záloha), i když běh byl součástí vývoje.

- **2026-10-12 — konzolový sběrač (#1412) smazal vlastníkovi uložený zoom grafu.** Po každém gestu
  resetoval pohled dvojklikem. Ten v aplikaci volá `clearSavedView` (`App.tsx:631`) a maže
  `gexlens.chartZoomX` daného timeframe a `gexlens.chartYRange` symbolu. Tak zmizel uložený zoom
  1m, 5m a 15m a pásmo Y pro ES a NQ. Sběrač přitom „aplikaci neměnil“, jen klikal jako uživatel.
  Odhalil to nezávislý ověřovatel z kódu, ne vlastník. → Opakuje se poučení z 2026-08-10: před
  skriptovaným gestem dohledat, co gesto ukládá nebo maže (`usePersistentState`). Dotčené klíče
  localStorage zálohovat při startu, na konci je vrátit a stránku znovu načíst (aplikace čte
  localStorage jen při startu).

- **2026-10-10 — titulky Alpaca s HTML entitami 26 měsíců v DB, ve feedu i na kartě (#1500).** Collector bral
  `headline` doslova a Benzinga posílá `&#39;`, `&amp;` a `&#34;` (22 % titulků, 7 297 řádků od 7/2024). Klasifikátor
  a shluky si entity dekódovaly samy (`classifier.clean`, `clusters.clean_title`), takže v metrikách chyba vidět nebyla.
  Projevila se v UI a v dedupu: entita dělala z apostrofu token `39`, dedup minul 71 kopií a karta ukázala
  tutéž zprávu víckrát.
  → Text dekódovat jednou u zdroje (collector), ne v každém konzumentovi. Test nového collectoru má obsahovat
  vzorek skutečného payloadu, včetně entit a ořezaného titulku. Když se změní normalizace uloženého klíče
  (`dedup_hash`), přepočítat ho i v historii (`scripts/fix_news_html_entities.py`). Jinak nesedí okno dedupu
  po restartu a backfill přestane být idempotentní.
  Pozor na `html.unescape` nad prostým textem: dekóduje i HTML5 entity bez středníku, z odkazu `&region=US`
  udělá `®ion=US` (7 titulků Bluesky). Nad textem zdroje jen `newstext.unescape_entities`.
- **2026-10-09 — tisíce reakcí bez minutové fáze, i když bary existují (#1494).** Backfill zpráv
  (17. 8.) proběhl dřív než backfill barů (3. 9.): `ReactionJob` spočítal jen denní fázi a event
  už nikdy nevybral, protože pending dotaz bere jen eventy bez jakéhokoli řádku (ochrana #655).
  Na díru se přišlo až při měření mega caps (#1491): hlavní výsledky Q2 ve vzorku chyběly. Táž díra
  vzniká i v provozu: symbol bez barů v T+60 (výpadek, restart) dostane jen denní fázi a backfill
  `ibkr_hist` pak doplní bary, ale reakci ne (NQ v září 2026).
  → Kdo ukládá „spočítáno“ podle existence řádku, musí mít cestu, jak přepočítat, když vstup
  přibude později (`scripts/backfill_minute_reactions.py` po každém backfillu barů). Před měřením
  nad historií zkontrolovat pokrytí: podíl NULL po měsících a u největších událostí vzorku.
  **Upřesnění 10. 10.:** většinu díry (27 968 párů, všechny šly doplnit) nezpůsobilo pořadí
  backfillů, ale **souběh dvou front v jednom cyklu jobu**. Denní fronta (eventy starší 16 dní
  bez denní fáze) zapsala řádek i eventu, který minutová fronta ještě neměřila, a ten pak
  z minutové fronty („bez jakéhokoli řádku“) vypadl. Při backfillu Alpaca po dávkách to dalo
  dávky po 193–200 řádcích se stejným `computed_at_daily` à ~10 min. Partice barů přitom
  existovaly už 29. 7.
  → Dvě fronty nad týmiž eventy, z nichž jedna vybírá podle existence řádku, nesmí na sobě
  záviset pořadím. Druhá fáze musí doměřit, co první nestihla. Trvalá oprava #1494 (A + D):
  denní fáze doměří minutovou a hodinový průchod 3 dnů dožene výpadek symbolu. Skript zůstává
  jen pro bary dodané víc než 16 dní po zprávě.

- **2026-10-22 — noční walk-forward počítal neuzavřenou seanci jako OOS den a uzavřený fold se v dalším reportu přepočítal o 13–15 R (#1464).**
  `daily_series` přehrála každý adresář expirace v `derived/`. Report ve 23:45 SELČ tak bral i zítřejší
  expiraci: měla den sekundárních minut a hodinu aktivních, setupy otevřené na konci dat dostaly
  `r: None` a do ΣR nevstoupily. Poslední OOS den reportu D byl proto vždy D+1. Fold OOS 29. 9.–5. 10.
  měl v reportu 2. 10. portfolio −12,72 R a v reportu 5. 10. +1,29 R, bez commitu mezi běhy.
  Odhalila to kontrola reportů pro ADR-0057: počet OOS dnů rostl o 1 za běh.
  → Seance offline nástroje je **uzavřená, až nastal její settle proti okamžiku běhu** v UTC.
  Rozhoduje okamžik, ne datum adresáře (pozor na týdny posunu času). Okno minut je stejné jako
  okno živého rollu, tj. [settle předchozí expirace, settle E) (oprava 25. 10.: (settle D, settle E], #1641). Testy: report D končí dnem D
  a fold reportu D má v reportu D+1 tutéž ΣR; parita počtu a časů vzniku setupů s živým
  `SetupEngine` na fixture se sekundárními minutami.

- **2026-10-08 — walk-forward spadl po změně signatury `replay` a replay měřil setupy, které živý engine nedetekuje (#1081, #1464).**
  #1366 přidal do `scripts/backtest_setups.py` `replay` povinný `symbol`; testy a jediný volající
  v témže souboru prošly, noční `walkforward_setups.py` spadl na `TypeError` — `scripts/` mypy
  nehlídá a o pádu věděl jen log. Při kontrole reportů se navíc ukázalo, že `build_minutes` bere
  všechny `levels` expirace, i ty, které den předem píše sekundární runtime (kadence 3 min):
  36 % (ES) a 44 % (NQ) setupů replaye vzniklo tam, kde živý `SetupEngine` neběží.
  → Při změně signatury funkce ze `scripts/` grepnout volající ve všech skriptech a mít na každého
  nočního volajícího test přes skutečnou funkci. Replay má přehrávat **jen minuty, kdy živý engine
  nad daným vstupem běžel** — data partice nejsou totéž co „seance enginu", hranici odvodit z rollu.

- **2026-10-07 — paper, sondy T9 a replay backtestu hodnotily jinak než setupy (#1345, #1369): oprava jednoho vyhodnocovače nestačí.**
  #1320 převedl živé setupy na cestu ceny, ale tři další vyhodnocovače téže otázky („zasáhla cena
  stop/cíl?“) dál hodnotily vzorek cyklu: paper účet bez barů rovnou čáru zamrzlého spotu, sondy jen
  poslední bar dávky, replay každou minutu bez děr a bez timeoutu (setup otevřený v settle skončil
  `active` bez R a do walk-forwardu nevstoupil). Replay sond navíc vynechal minuty bez profilu — stop
  v nich se ztratil.
  → Po opravě pravidla vyhodnocení najít **všechny** kopie téže otázky (grep `evaluate_bar`) a převést
  je naráz na jednu funkci; výjimky zdokumentovat jen dočasně s issue. Data pro detekci (profil)
  a data pro vyhodnocení (bar) filtrovat zvlášť.

- **2026-10-07 — odložené reakce jedné uzavírky jako nezávislé vzorky (#1311): sloučení podle času zprávy minulo pseudoreplikaci.**
  #1293 slučoval vzorky se shodným `ts_event`, ale víkendové zprávy mají každá jiný čas a přitom
  tentýž výnos — základní cena je poslední bar před uzavřením a okno začíná prvním barem po
  otevření. `n` deferred bucketů bylo 2,5–5× nafouknuté a gate stál na pseudoreplikacích.
  → Nezávislost vzorku odvozovat z **toho, co výnos určuje** (základní cena a začátek okna), ne
  z identity zprávy. Klíč takové skupiny ukládat jako měření (`closure_open_ts` z barů), ne
  odhadovat z kalendáře.
- **2026-10-07 — FA validace a kalibrace α nad předpublikačním OI (#1314): dedup zamkl bod spočítaný z neúplných dat.**
  Joby běžely po každém úspěšném OI archivu, tedy i po prvním v 00:00 UTC, kdy dnešní snímek nese
  ještě včerejší čísla. ΔOI ≈ 0 a denní dedup pak bod zamkl — pozdější obnova po publikaci (#463)
  přepsala archiv, ale bod už ne. Druhá cesta téhož výsledku: symbol bez kalibrace po bodu s mediánem
  ≤ 0 dostal `fa_alpha` s α 0 (větev „α beze změny“ zapsala `state.alpha if state else 0.0`), runtime
  ho převzal a FA vrstva NQ byla vypnutá.
  → Výpočet, jehož výsledek dedup zamyká, spouštět až nad **finálními** vstupy (`oi_final`), ne nad
  prvním úspěšným čtením. „Beze změny“ u neexistujícího stavu znamená stav nezakládat, ne zapsat nulu.

- **2026-10-07 — settle kvartálního data podle trading class (#1366): datum expirace nestačí k určení jejího settle.**
  Pravidlo „3. pátek kvartálního měsíce = SOQ 9:30 ET“ platí pro standardní kvartální třídu, ale po
  rollu front kontraktu sbírá pipeline na totéž datum týdenní sérii nového kontraktu (EW3/QN3), která
  se vypořádá v 16:00 ET. Engine ji ukončil ráno a kvartální pátek zůstal bez živého řetězu. Totéž
  datum, dva různé settle — rozhoduje trading class. Historické řádky třídu nenesly, takže pro ně
  bylo potřeba pravidlo dovození (kořenový ticker po rollu = týdenní série) a uvést ho v reportu.
  → Hranici expirace počítat z identity řetězu (datum + trading class + podklad), ne ze samotného
  data. Údaj, na kterém hranice závisí, ukládat do záznamu už při vzniku (`context.trading_class`);
  dovozování pro historii držet v jedné funkci (`settle.history_expiry_settle`) a hlásit ho.
- **2026-10-07 — roll expirace v settle (#1331): „zastavit pipeline v okamžiku settle“ by potichu ztratilo stav dne.**
  Přímočaré provedení varianty A (zastavit pipeline v orchestrátoru dřív, než cyklus minuty settle
  poběží) by sondy T9 nechalo v DB navždy `active` (otevřené drží jen v paměti a timeout dělá první
  cyklus po settle) a agregát `map_state` by se nezapsal: vzorky RTH jsou v paměti, zápis čekal na
  settle + 5 min a nová pipeline vzorky nemá. Druhá past: IBKR `reqSecDefOptParams` vrací dnešní
  expiraci i po jejím settle — bez filtru by nová pipeline vzala tutéž vypršelou expiraci a roll by
  se točil každou minutu. Odhalil to audit všech modulů v `run_minute` po jednom: „kdo něco dělá
  v settle a odkud bere stav?“, ne testy (každý modul zvlášť procházel).
  → Restart pipeline v hraničním čase plánovat **po** cyklu té hranice (poslední cyklus starého stavu
  uzavře, co k hranici patří; nové záznamy blokuje invariant `born_after_settle`). Zápis ze vzorků
  v paměti nedávat za odklad, který přežije restart; modul po odkladu musí pracovat nad partice/DB
  idempotentně. Výběr „aktuální“ položky ze seznamu zdroje filtrovat týmž predikátem jako roll
  (`expiry_expired`), jinak roll a výběr nesouhlasí. Hranici počítat jedním helperem
  (`settle.expiry_settle`), ne třemi kopiemi, které se rozjely (16:00 ET vs. SOQ).

- **2026-10-01 — zkouška setupu (#1323) by pouštěla setupy, které se do jejího rozpočtu nezapočtou: dva zdroje času.**
  Engine razí `created_ts` časem cyklu zaokrouhleným na minutu, API razilo začátek zkoušky přesně.
  Setup z cyklu, ve kterém engine novou verzi aplikoval (14:06:00 < začátek 14:06:20), zkouška
  pustila přes bránu, ale čerpání (setupy od `started_at`) ho nikdy nezapočetlo — strop rozpočtu
  neplatil a alert „zkouška skončila“ lhal. Testy procházely, protože začátek dávaly vždy minuty
  před `now`. Odhalilo oponentní review (repro se začátkem `now + 20 s`). Druhá díra téhož druhu:
  čerpání se čte jen z aktuální mechaniky, takže zvednutí `SETUP_MECHANICS_VERSION` by vyčerpané
  zkoušce vrátilo rozpočet bez rozhodnutí uživatele.
  → Kde rozhodnutí (přebití) a jeho účetnictví (čerpání) filtrují tentýž čas, musí platit invariant
  „co rozhodnutí pustí, to se započte“ (`gate_overridden` ⇒ `created_ts` ≥ `started_at`) jednou
  predikátní funkcí pro obě strany (`TrialCell.in_force`); testovat i časy uvnitř minuty a změnu
  verze, ne jen „začátek o hodinu dřív“. Stav, který zvyšuje riziko, nesmí obnovit změna, kterou
  udělal systém (verze mechaniky), jen člověk.
- **2026-10-06 — vyřazení setupů nad zamrzlým spotem ze statistik (#1346): kritérium nejde spočítat z řádku a kvartální větev přepočtu vstup vůbec nekontrolovala.**
  Uživatel rozhodl historické setupy „vstup mimo bary“ vyřadit stejně jako vznik po settle (#1324).
  Kritérium ale na rozdíl od `born_after_settle` stojí na barech v partici: chybějící
  `context.entry_bar_ts` nestačí (nemá ho celá v5 před #1320, 686 řádků „beze změny“) a čtení barů
  v API/enginu u každého čtení historie by bylo pomalé (bind mount) a mohlo by se rozejít s tím, co
  uživatel schválil. Přepočet #1320 navíc kvartální expiraci (18. 9., 23 setupů) vrátil jako
  „neověřitelný“ **dřív**, než kontroloval vstup — setup nad spotem v ten den by zůstal ve statistikách
  (v produkci tam žádný nebyl, ověřeno doplněnou kontrolou).
  → Rozhodnutí, které stojí na datech mimo řádek, zapsat jako **trvalou značku** v řádku
  (`context.excluded`, skript dry-run → schválené CSV → zápis, nic nemazat) a čtenáři se ptají jen
  značky přes **jeden predikát** (`counts_in_stats` = ne po settle a bez značky), který nahradil
  `born_after_settle` u všech čtenářů najednou. V klasifikátoru s časnými návraty kontrolovat, zda
  časný návrat nepřeskakuje kontrolu, na které závisí jiný konzument (vstup na settle nezávisí, tak se
  ověřuje před větví settle).
- **2026-10-06 — setupy nad zamrzlým spotem (#1346): #1320 opravil vyhodnocení, ale vznik dál bral spot.**
  Dávka cyklu bez baru dávala `MinuteInputs` se spotem jako O = H = L = C; při výpadku streamu spot
  stál a detektory nad ním vytvořily setupy, jejichž vstup trh v té minutě neměl (ES 1004, NQ 1048 pod
  vlastním stopem, ES 1049). Odhalil to přepočet #1320 verdiktem „vstup mimo bary“. → Pravidlo „spot
  místo baru jsou vymyšlená data“ platí pro každého konzumenta minuty, nejen pro toho, kde se chyba
  ukázala: při opravě vstupu jedné cesty projít všechny, které tentýž náhradní vstup čtou (vznik,
  historie detektoru, feature log). Minuta bez baru se přeskočí, opožděný bar zpracuje další dávka.
- **2026-10-01 — oprava barů 8.–15. 9. pro přepočet setupů (#1320): stráž a razítko platily jen pro nové zápisy jedné cesty.**
  Hluboký backfill `scripts/backfill_bars.py` razil bary IBKR historical jako živé `ibkr`. Konvenci `ibkr_hist`
  (#1055) dostal jen `UnderlyingBackfiller` v enginu. Při opravě 9. 9. se ukázalo, že všech 147 (ES)
  a 150 (NQ) starších barů `ibkr_hist` je z ESZ6/NQZ6, zatímco engine měřil U6: bloky 04:30–06:22
  a odpoledne (ES 14:43–15:16, NQ 14:42–15:18) se skokem o basis. Zapsalo je doplnění před stráží
  kontraktu #1232. Stráž chrání jen nové zápisy, staré partice nikdo neprošel. Odhalil to přepočet setupu ES 1068 („skok ceny … jiný kontrakt?“),
  potvrdil sken skoků close > 0,4 % mezi sousedními bary. Bary IBKR historical U6 seděly na živé minuty
  s mediánem odchylky 0,000 %. Bloky přepsala volba `--replace-wrong-contract` (jen `ibkr_hist`
  mimo toleranci od ověřeného staženého baru); přepočet pak u ES 1068 i NQ 1064 potvrdil stop,
  opravil se jen čas uzavření.
  Medián odchylky přes celý den navíc pustí partici, ve které engine během dne přepnul kontrakt,
  proto oprava dne ověřuje kontrakt i po blocích: nejbližší měřená minuta **téže seance** po stranách
  bloku. Roll přichází s novým discovery (restart, nová seance), takže minuta za denní pauzou o kontraktu
  bloku nic neříká; první verze ji brala a na rolovací den by přepsala správné bary nové seance.
  Přepis dat, která v partici jsou, potřebuje ověřenou minutu po obou stranách, doplnění díry stačí jedna.
  → Konvenci původu dat a zápisovou stráž držet v **jedné funkci**, kterou volají engine i skripty
  (cesta `--days` skriptu teď bere `UnderlyingBackfiller.backfill_day` + `contract_mismatch`;
  hluboký backfill bez `--days` razí `ibkr_hist`, ale stráž kontraktu zatím nemá). Po zavedení
  stráže projít i data zapsaná před ní (sken skoků), jinak stará chyba přežije v archivu.

- **2026-09-30 — setupy 1003 a 1004 zapsané jako cíl místo stopu, timeouty za cenu z jiného času (#1320): vyhodnocení bralo, co přišlo v cyklu, ne cestu ceny.**
  `SetupEngine._evaluate_open` hodnotil jen bary z dávky cyklu a bez nich agregát spotu v okamžiku cyklu.
  3. 9. 14:17–15:30 UTC stál IBKR stream i spot (NQ 29317, ES 7709): feature log ukazuje 72 minut
  O = H = L = C. Stop ve 14:56 (NQ 1003) a 14:34 (ES 1004) engine minul a první živý bar v 15:30 nad cílem
  zapsal jako cíl (−3 966 $ na 1 kontrakt u 1003). Bary té doby dnes v partici jsou (zdroj `ibkr`, tedy
  zápis před #1055 — doplnil je až některý pozdější backfill), engine je ale v době vyhodnocení neměl
  a nikdo je nevyžádal: `BarsStallDetector` bez pohybu spotu nečítá, takže `stalled`/`recovered`
  a re-backfill po návratu streamu nepřišly. NQ 1373 (27. 9. večer, IBKR stál, spot = mid kotace
  z tasty jednou za minutu): spot 30 793,625 stop 30 790,73 minul, bar ve 23:06 má low 30 790,50
  v IBKR historical i v dřívější rekonstrukci `tasty_candle`. Timeout bral cenu minuty, kdy se zjistil:
  restart 10. 9. ve 20:50 (1106–1110), pondělí po Labor Day 7. 9. 06:31 (1031: −0,74 R místo −0,08 R),
  cyklus 20:00 se spotem už po settle (1407–1409: mid 7 736,875 místo close 19:59 7 732,50) nebo se
  zamrzlým spotem (1016: 29 510,5 místo 29 530,75). Na zamrzlém spotu setupy i vznikaly (ES 1004:
  vstup 7 709 = close baru 14:18, trh v minutě vzniku 7 710,5–7 714,75; NQ 1048 8. 9.).
  → Výsledek obchodu je funkce **cesty ceny**, ne vzorku v okamžiku cyklu. Úrovně se hodnotí nad bary
  v pořadí bez vynechané minuty, od baru vstupu (jeho close je entry). Chybějící minuta běžícího trhu
  je díra, na kterou se čeká, ne rovná čára; spot místo baru jsou vymyšlená data. O doplnění díry si
  říká ten, kdo ji potřebuje (`SetupEngine.request_bars`), ne detektor, který ji nemusí vidět. Čas
  uzavření patří baru, který rozhodl, nebo hranici (settle), nikdy okamžiku zjištění; vedlejší efekty
  uzavření (série stopů, cooldown) v pořadí barů. Živý engine a offline přepočet sdílejí jednu čistou
  funkci (`compute/setups.walk_setup_path`) i začátek cesty (`context.entry_bar_ts`), jinak se
  rozejdou. Oprava výsledku přepisuje i MFE/MAE ze stejné cesty (stop s MAE pod rizikem si protiřečí).
  Při rozboru porovnat feature log (co engine viděl) s particí barů (co se stalo): O = H = L = C proti
  svíčce je podpis zamrzlého vstupu, vstup mimo rozsah barů minuty vzniku je setup nad zamrzlým spotem.

- **2026-09-29 — brána šablon dávala ES a NQ různé verdikty téže šablony (#1325): komentář tvrdil sdílení, které konstrukce nezajistila.**
  `SetupEngine.point_values` nesl komentář „sdílený slovník všech instancí“, ale `field(default_factory=dict)`
  dal každé instanci vlastní slovník a `__main__` žádný společný nepředal, takže každá instance znala jen svůj
  symbol. `affordable_results` proto bral řádky s `affordable` z obou symbolů a dopočtené řádky před pravidly
  jen z vlastního. ES a NQ tak tutéž šablonu ve stejnou chvíli hodnotily nad jiným vzorkem (NQ pass při
  LB +0,004, o 5 min později ES block) a verdikt NQ kmital. Všechny obchodovatelné setupy v5 do nasazení
  opravy (NQ trend_continuation; k 30. 9. 06:47 UTC osm, z toho 1397 a 1414 po settle) prošly jen díky tomu:
  replay opravené brány dává u všech block. Testy prošly, protože slovník plnily ručně
  (`engine.point_values["ES"] = 50.0`) a měly jedinou instanci. Odhalil to přepočet `template_gate_n` z kontextu: u 263 z 266 řádků seděla hypotéza „každá
  instance zvlášť“, hypotéza „sdílený slovník“ u žádného.
  → Tvrzení komentáře o sdílení nebo životnosti stavu (sdílený, singleton, per proces) ověřit **v místě
  konstrukce** (`grep` konstruktoru a všech zapisovatelů), ne v místě použití. Když na něm stojí rozhodnutí,
  test staví objekty jako produkce (víc instancí, nic se neplní ručně) a porovná **vstup** rozhodnutí per
  instance, ne jen verdikt (`test_brana_es_a_nq_maji_vlastni_vstup_a_verdikt`). Nejlepší sdílený mutable
  stav je žádný: brána má klíč šablona × symbol a hodnotu bodu vlastního symbolu instance zná
  (`runtime.multiplier`).

- **2026-09-29 — 81 setupů v5 vzniklo po settle vlastní expirace a příští minutou skončilo timeoutem (#1324): pipeline roluje expiraci až s novým UTC dnem.**
  `expiry_expired` porovnává expiraci s `now.date()` v UTC, takže 0DTE řetěz běží po settle (v létě 20:00 UTC)
  ještě 4 h až do půlnoci UTC — přes poslední hodinu Globexu, denní pauzu i večerní otevření. `SetupEngine`
  se na živost expirace neptal (hlídala ji jen šablona T3 přes `minutes_to_expiry`), takže detektory nad
  vypršelým řetězem vyráběly setupy 0–238 min po settle a timeout podle expirace setupu (#259) je příští
  minutou zavřel. Škoda: 1 obchodovatelný setup s pushem (1397 NQ), nafouknuté `n` brány šablon a poplatky
  v souhrnu #1319 (~810 $ v jednotkách aplikace). Odhalil to rozbor stínových setupů: maximum 238 min po
  settle sedělo na roll o půlnoci UTC v logu enginu („vypršela — roll na novou“). Tentýž vzor mají sondy T9
  (docstring `probes.probe_settle` mluví o „dead-chain okně“).
  → Invariant vzniku záznamu vázaného na expiraci hlídat na **místě vzniku** jedním čistým predikátem
  (`compute/setups.born_after_settle`) a **v jeho offline zrcadle** (kandidát v `replay` backtestu
  a walk-forwardu, jinak se live a replay rozejdou; přeskočit kandidáta, ne ořezat minuty — ořez by
  změnil i vyhodnocení setupů otevřených před settle). Týmž predikátem vyřadit historii ze čtení, která
  z ní počítají (brzdy, brána, kalibrace confidence, sebekontrola, kouč, souhrn; gamma útes #1331), řádky
  v tabulce označit a počet vyřazených ukázat; historické řádky nemazat. Hranici brát z ADR
  (`expiry_settle_ts`, ADR-0039), ne z nejbližší funkce. Invariant je jen pojistka: dokud pipeline
  roluje podle UTC kalendářního dne (další výskyt „kalendářní den místo obchodního“), nevznikají mezi
  settle a půlnocí UTC žádné setupy. Příčinu řeší #1331 (roll v settle mění všechny moduly pipeline,
  proto samostatné rozhodnutí).

- **2026-09-29 — týdenní brzda sčítala 84 dní místo týdne (#1322): jeden dotaz pro dvě okna, filtr jen u jednoho.**
  `_load_realized` čte uzavřené setupy od `min(week_start, now − 84 dní)`, aby měla data i brána šablon.
  `brake_state` pak podle `session_bounds` vymezil jen den a do `week_r` přičetl všechno. Kontext od 28. 9.
  ukazoval týden −2,0 R ze ztrát z pátku a další tři stopy by brzdu −6 R držely až do prosince. Testy
  prošly, protože jejich vstup obsahoval jen řádky téhož týdne. K tomu dva chybné texty: docstring „třetí
  stop“ (kód zastaví šablonu po druhém) a „do settle“ v alertu i nápovědě (brzdy končí otevřením Globexu
  v 17:00 CT). Odhalil to přepočet `realized_week_r` z PG: 84denní součet seděl u 265 z 266 řádků.
  → Když jeden dotaz slouží několika oknům, **každé okno si vymezí jeho konzument** a test mu podstrčí
  řádky mimo okno (minulý týden, řádek přesně na hranici). Text o okně (docstring, alert, nápověda)
  odvozovat z kódu hranice, ne z paměti.

- **2026-09-28 — „celkem" na obrazovce Setupy zaseknuté na 200 obchodech; ES ukazovalo +690 $ místo −2 338 $ (#1319).**
  Frontend sčítal souhrn (Σ P/L, EV, účet, denní bilanci, Stats → Výkon i režimovou tabulku, Deník hledal
  setup u minuty) nad odpovědí `GET /setups/{symbol}`, která má `LIMIT 200 ORDER BY created_ts DESC` — stránku
  pro tabulku. „Celkem" tak bylo **klouzavé okno** posledních 200 setupů: každý nový setup vytlačil nejstarší
  a u ES zrovna vypadávaly velké ztráty ze začátku v5, takže bilance „vylezla z mínusu do plusu". Číslo
  vypadalo věrohodně; prozradil ho až počet obchodů, který přestal růst, a nezávislý přepočet z PG. Druhý
  nález: řazení jen podle času nebylo stabilní (31 dvojic téhož symbolu se shodným `created_ts`).
  → Stránka dat **nikdy** není podklad agregace: souhrn počítá server nad celou množinou (čistá funkce
  `compute/setup_summary.py` + `GET /setups/summary`), stránka nese `total_count` a UI píše „N z M";
  řazení stránky vždy s unikátním druhým klíčem (`id`). Při review hledat `reduce` / `filter().length`
  nad výsledkem endpointu s limitem.

- **2026-09-27 — víkendové klíče OI archivu jako „předchozí den“: pondělní ΔOI proti neděli, FA body „pátek → sobota“ (#1309 část 2).**
  OI archiv má klíč podle UTC dne pořízení, takže nese i sobotu a neděli; jejich obsah závisí na hodině:
  sobota a neděle před otevřením Globexu jsou kopie pátku, neděle po otevření už pondělí (produkce 18.–21. 9.:
  sobota = pátek na všech stranách, neděle = pondělí na všech sekundárních expiracích). `latest_day_before`
  bral poslední klíč bez ohledu na den, takže `/oidelta` v pondělí dávalo ΔOI = 0 (u 0DTE ES 21. 9. hlas
  „převaha put“ místo „převaha call“) a o víkendu ukazovalo kopii proti originálu; FA validace i kalibrace α
  v sobotu uložily bod „pátek → sobota“ (ΔOI ≈ 0, medián 0) a dedup dne pak zablokoval poctivý bod
  „pátek → pondělí“. Oprava: `latest_trading_day_before` pro všechny ΔOI (API, T6, FA) a FA/α jen v obchodní
  den. Druhý nález téhož srovnání: strike mimo včerejší obálku počítal `/oidelta` jako „+celé OI“ — sekundár
  má 160 striků, aktivní ~560, takže pondělí proti pátku by bez průniku lhalo jinak. Stejným vzorem běžely
  i `vol_concentration` (26. 9. 00:05 UTC nad 10 snímky s páteční volume po sobotním rollu), `greeks_bs_fallback`
  bez brány zavřeného trhu a vyhodnocení verdiktů dne o víkendu. → Pravidlo „Obchodní den, ne kalendářní“
  v AGENTS.md; jeden predikát `settle.is_trading_session` (sjednocen se `sentwaves.is_weekday`, převedeny
  i `emrespect`, `deepbars`, `scenario_auto._settle_close`, `marketclock.outside_us_rth`, `gexforward`
  a frontend `expiry.ts` → `tz.isTradingSessionIso`), svátky #1308.
  Srovnání dvou archivů = jen strany měřené v obou. Dvě poučení z revize opravy: (1) dedup odvozených bodů
  podle klíče dne musí chybně vzniklý řádek umět nepočítat (`fa_validation.exists` ignoruje víkendový
  `next_day`), jinak oprava kódu starou chybu zakonzervuje — pondělní bod 28. 9. by se vůbec nespočítal;
  (2) brána zavřeného trhu u hlídače s epizodou hodiny **pozastavuje**, stav epizody (ohlášení, pokusy
  remediace #877 C) nuluje jen skutečný návrat — vynulování při zavření by z trvalé poruchy udělalo novou
  epizodu s dalšími zásahy každou denní pauzu.

- **2026-09-27 — automatický scénář dne vznikal v sobotu i v neděli s „termínem settle“ toho dne (#1309).**
  Scénáře #6/#7 (sobota) a #8/#9 (neděle 15:15 CEST) přišly jako upozornění `scenario_created`
  a vyhodnocovač by nedělní uzavřel v neděli 22:15 CEST, na settle neexistující seance. Příčina:
  `trading_session_date(now)` vrací o víkendu kalendářní den bez seance a generátor i vyhodnocovač na něj
  bez otázky navázaly `us_open_ts` a `settle_ts`. Sobotní #6/#7 skončily bez výsledku (a nedělní #8/#9
  by skončily stejně) jen proto, že víkendové okno do 20:00 UTC nemá bary — nedělní partice začínají
  otevřením Globexu ve 22:00 UTC; s bary by šla falešná trefa do track recordu. Sobotu našla diagnóza #1307,
  neděli uživatel. → Kdo na den váže open, settle nebo publikaci, ptá se
  `settle.is_trading_session`, ne jen `trading_session_date`, a má test na sobotu i neděli. Starší řádky
  se neopravují ručně: kód je uzavře bez výsledku a statistiky je vynechají. Čtvrtý výskyt vzorce
  „kalendářní den místo obchodního“ po #1241 (PDC z nedělní partice), #1307 (okno OI pro každý
  kalendářní den) a `/oidelta` pondělí proti neděli (#1309 bod 3); od #1309 části 2 je to pravidlo v AGENTS.md.

- **2026-09-26 — „významná zpráva“ měla dvě definice a klasifikátor s lidmi nesouhlasil (#1293, #1305): regex nad slovy kdekoli.**
  Předobchodní souhrn vypsal mezi „zásadními“ článek o dani z mezd lékařky a tarifní refundaci drobné firmy;
  měření na 400 zprávách (dva hodnotitelé, κ 0,81) dalo mezi importance a relevancí κ ≈ 0,05 a importance 3
  zásadní u 9 % zpráv. Příčiny: spouštěč stačil kdekoli v titulku i shrnutí (zmínka ≠ předmět), falešné shody
  (`opec` v „alopecia“, `cpi` v doméně, Colin Powell), zdroj se nerozlišoval (Yahoo i CNBC = `rss_news`)
  a kalendář dostával importance regexem (High PPI → 1), takže upozornění četlo `raw.impact` a graf
  `importance` — dvě definice téhož. Odhalilo to až ruční hodnocení vzorku, testy regexy jen potvrzovaly.
  → Pravidlo, na kterém stojí alert, filtr nebo model, **změřit proti lidskému hodnocení** (vzorek se
  shodou hodnotitelů, holdout z jiného týdne) a držet ho **jednou čistou funkcí** volanou všude
  (`compute/news_significance.py`, ADR-0045); golden test nese i vzory chyb, ne jen šťastné případy.
  Při reklasifikaci pozor na vedlejší efekt: vlastní pokrytí téže události by zkontaminovalo reakci
  (proto K1 — jen jiná kategorie).
  Recenze pak našla tři pasti za samotnou klasifikací: (1) řádky FF jednoho releasu (CPI m/m, Core, y/y)
  mají tentýž čas i výnos a model je počítal jako nezávislé vzorky — gate se otevíral na pseudoreplikacích
  (stejně deferred zprávy jedné uzavírky); (2) klouzavé okno vah filtrovalo `computed_at`, takže hromadné
  zpětné vyhodnocení po reklasifikaci by 90 dní vážilo historii; (3) regex `\bmay\b` jako názor chytal měsíc
  May, `\d+ … stocks` cenovou úroveň „$100 as stocks“, typografický apostrof míjel „here's“.
  → **n = počet nezávislých měření** (slučovat vzorky se stejným měřeným oknem), okna kalibrace podle času
  události, ne času zápisu; regexy na slova s více významy testovat i na protipříkladech.

- **2026-09-26 — „konečné“ rozhodnutí hypotézy a „pevná“ kritéria platila jen v textu ADR (#1296): přepočet od nuly a sdílené konstanty.**
  `release_hypotheses` se po každé změně počítala celá znovu a CLI backfill přeměřoval i živé releasy — oprava
  dat by zpětně překlopila „ověřeno“ na „ověřuje se“; M1 bral rodiny a baseline ze sdílených konstant upozornění
  a news_anomaly, takže jejich ladění by potichu změnilo registrované kritérium. → Co má být neměnné, musí
  vynutit kód: vyhodnocený úsek se přebírá z předchozího stavu (ne přepočítává), registr má vlastní kopie vstupů
  a strážní test na ně. Slib v ADR bez mechanismu, který ho drží, je nález.
- **2026-09-26 — walk-forward „prošlo“ signál, který OOS nepotvrzuje nezávisle (#1296): OOS použitý k objevu i k ověření.**
  `verdicts()` ve výzkumu releasů rozhodoval podle BH q z **celého** vzorku a chtěl „směr IS = směr celku“; celý
  vzorek ale obsahuje OOS, takže silný OOS pomohl signálu přes práh objevu a pak ho „ověřil“. Jediný „prošlý“
  signál (Core PPI → NQ 3 seance) adversariální kontrola vyvrátila; po opravě (q jen z IS p-hodnot, OOS jen
  jednostranně ve směru IS) z „prošlo“ vypadl. → Ve walk-forward stojí objev (výběr, BH, směr) **jen na IS**,
  OOS jen ověřuje; kritéria zapsat do docstringu/ADR před pohledem na výsledky a opravu metodiky označit jako
  korekci, ne ladění. Živé hypotézy (ADR-0044) mají kritéria v kódu a strážní test, ne v DB.
- **2026-09-25 — markery zpráv během dne mizely, k upozornění nešla v grafu najít zpráva (#1290): „posledních N“ jako zdroj časové osy.**
  Graf bral `/news?limit=100`; při toku ~150 zpráv/h to pokrylo ~30–40 min (upozornění ve 14:03 na zprávy
  z 13:00, graf začínal 13:42). Tamtéž druhá tichá chyba: marker se pároval na osu shodou popisku `HH:MM`,
  takže na 5m a delších TF zmizela každá zpráva mimo hranici koše a zprávy z pauzy CME neměly sloupec.
  Odhalil to proklik z upozornění, ne test (testy měly osu 1m a pár zpráv). → Data časové osy načítat
  podle rozsahu (seance), nikdy „posledních N“ — strop počtu bez hlídání rozsahu tiše uřízne čas; na osu
  mapovat časem (`bucketStartsMs` + binární hledání), ne formátovaným popiskem; testovat i na 5m a s > 100 řádky.
  Review téže změny našlo tentýž symptom podruhé: cache „den načtený" živého dne přežila pauzu odběru
  (vypnutá vrstva, Daily, jiný den) a minutové dotažení bralo jen posledních 30 min. → Příznak „načteno"
  u živých dat platí jen po dobu odběru: při (znovu)zahájení odběru zneplatnit, dotažení počítat od
  posledního úspěšného, ne od „teď"; test s pauzou delší než okno.
- **2026-09-25 — „souhrn zpráv za víkend po otevření“ byl hotový a uživatel ho zahodil (#1291 Q2): trader potřebuje čas se připravit.**
  Upozornění, které přijde až s gapem, popisuje, co už se stalo; hodnotu má jen před otevřením. Druhá past
  v téže změně: aktualizace 15 min před nedělním openem padá na 23:45 = do výchozích tichých hodin Telegramu
  (23:00–06:00), takže by na mobil nikdy nedošla. Třetí: replay v měřicím skriptu měl vlastní SELECT zpráv
  bez `sentiment_dir` a simulace ukázala sklon ⚪ u všech 35 víkendových zpráv — vypadalo to jako chyba
  klasifikátoru. → U upozornění vázaného na trh se nejdřív ptát, **kdy** má být užitečné (před/po události),
  a jeho čas odvozovat od otevření v CT (`settle`/`marketclock`), ne od pevných hodin; nový druh alertu
  s pevným časem proti tichým hodinám ověřit; replay stavět na týchž sloupcích a mapování jako job
  (`EVENT_COLUMNS`, `event_from_row`), ne na kopii dotazu. Čtvrtá: slučování téže story podle času
  (první výskyt zůstane) vydalo kopii z opožděného feedu s dřívějším `ts_event` za novou zprávu
  aktualizace → u dedupu napříč etapami musí mít přednost už ohlášená zpráva, ne nejstarší čas.
- **2026-09-25 — živý GEX žebřík a podíl outright stály až hodinu (#1273): ruční výčet polí ve flushi.**
  Handlery WS kanálů `ladder.*` (#244) a `printvol.*` (#1007) data ukládaly, ale flush v `useDayData`
  vyjmenovával pole `LiveMinute` ručně a nová pole do výčtu nikdo nepřipsal — dva měsíce bez chyby
  v konzoli, UI jen drželo poslední známý stav do hodinového refetche. Druhá vrstva: `appendMinute`
  při každém flushi přepočítával kumulativ tisků od předchozího sloupce, jenže kanály jedné minuty
  chodí ve 2–4 flushích (a finální bar M−1 až v cyklu M) → pozdější flush přírůstek smazal.
  → Přenos „všech polí" psát rozprostřením (`...partial`), ne výčtem; operace nad minutou musí být
  bezpečné pro opakovanou aplikaci téže minuty s jinou podmnožinou kanálů (test na to je v #1273).

- **2026-09-24 — signály NQ jen z jednoho dne (#1265): gate LB > 0,5 bez velikosti efektu.**
  81 z 86 signálů NQ za 10 dní vzniklo 23. 9. z bucketu OTHER/imp 1 (n 13 464, LB 0,5004, Ø −0,03 bp);
  po nočním přepočtu LB klesl na 0,4997 a signály ustaly. Odhalil to mezistav H1 (#1264): 86 řádků
  mělo jen 42 různých `ts` a 85 bylo z jednoho dne. → Statistická brána nad velkým n potřebuje i práh
  velikosti efektu (ADR-0042); vyhodnocení track recordu dělat nad shluky (stejný `ts` = jedno
  pozorování) a hlídat počet seancí, ne jen n řádků.
- **2026-09-10 — špatné poučení z rozboru seance: „širší stop".** Short vyhozen o 2 body před pohybem
  k cíli → návrh stopů „za další konfluenci". Stop chrání kapitál a nezvětšuje se podle toho, co trh
  udělal; další zeď může být stovky bodů daleko a R:R zmizí.
  → Poučení = přísnější vstup (potvrzení odmítnutí 5m close, pullback k hraně, R:R ≥ 2), stop těsný.
- **2026-08-10 — hromadný DELETE smazal uživateli jeho anotace.** Po testu na devu smazány všechny
  anotace symbolu za den; mezi nimi dvě nakreslené uživatelem mezitím, záloha PG 3 dny stará.
  Uživatel pracuje v aplikaci **souběžně** — cokoli zapíšu nebo smažu, je jeho živý stav.
  → Zapamatovat `id` (a payload) záznamů, které vytvořím, po testu mazat výhradně ta. Nikdy hromadný
  DELETE nad kolekcí, kterou jsem celou nevytvořil. Persistovaný stav UI (localStorage) po testu
  vrátit a říct to.

## 4. Co funguje (vzory k opakování)

- **Diagnostika, která rozliší příčiny**: `status_fields()` u CVD rozlišil tři stavy, které v datech
  vypadaly stejně; ERROR log DXLinku odhalil problém starý měsíce.
- **Sonda mimo produkci**: hypotézu ověřit v izolované subskripci/skriptu (`scripts/*_probe.py`),
  než sáhnu na běžící systém.
- **Test proti neopravenému kódu** (`git stash` + spustit test): potvrdí, že test chytá to, co má.
- **Tag `pre-<issue>` na image před deployem** enginu — vratná cesta za sekundy.
