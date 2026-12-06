# ADR-0029: Věčný archiv učicích dat — snapshots/ a derived/ se nemažou (revize ADR-0022)

**Stav:** přijato (2026-08-20, rozhodl uživatel v #794, implementace #762)
**Odchylka:** R3 ve SPEC kap. 0 stanoví retenci intraday dat (ADR-0022 ji
prodloužil na 90 dní). Tímto rozhodnutím se `snapshots/` a `derived/`
z retence **vyjímají úplně** — mažou se už jen dopočitatelné řady (`ticks/`).
R4 (věčný OI archiv) a výjimka barů (S4, #275) platí beze změny.

## Kontext

ADR-0022 stálo na závěru, že „retence se učení netýká", protože výsledková
data žijí v PostgreSQL. Ten závěr přestal platit dvakrát:

1. **Precedens ztráty (#575):** při backfillu band_regime šlo doplnit jen 49
   z 544 historických setupů — profily zbylých 495 už byly za retencí.
   Přesně případ 1 a 3 z ADR-0022 (přehrání s jinými parametry, zpětný
   dopočet), který se z hypotézy stal skutečnou škodou.
2. **Samoučící smyčka (#794):** kontinuální zlepšování parametrů detektoru
   se učí replayem nad surovými vstupy (`scripts/backtest_setups.py`
   rekonstruuje `MinuteInputs` z bars + levels + walldom + flow + snapshots).
   Statistické potvrzení cíle (Sharpe > 2) vyžaduje řádově stovky seancí —
   tedy víc, než jakékoli klouzavé okno kdy udrží. Po rozhodnutí, že track
   record v PG je resetovatelný (odvozená data), se surové parquety staly
   **jediným nenahraditelným zdrojem učení**: IBKR historii řetězce zpětně
   nedá.

Ekonomika (změřeno 20. 8. na produkci): snapshots 312 MB + derived 179 MB za
měsíc provozu ES+NQ ≈ **~6 GB/rok**. Na D: je 20,7 GB volných; disk alert
(#773) hlídá skutečné volné místo. Náklad většího disku za pár let je proti
hodnotě nenahraditelných dat zanedbatelný.

## Rozhodnutí

1. Nový flag `keep_learning_data_forever` (default **true**): purge job
   přeskakuje vše pod `snapshots/` a `derived/`. Maže se už jen `ticks/`
   a budoucí dopočitatelné adresáře.
2. Výjimka je nezávislá na `keep_bars_forever` (S4) — vypnutí jedné nestrhne
   druhou.
3. `disk_limit_gb` default 5 → 20 GB: limit je nově alert na revizi (komprese
   starých partic, větší disk), ne strop, ke kterému se maže.
4. `retention_days` zůstává 90 (ADR-0022) pro řady, které pod výjimku
   nespadají.

## Důsledky

- Stejná nesymetrie jako v ADR-0022, dotažená do konce: smazané se nedá
  vrátit, ušetřené místo ano.
- Prohlížení libovolně starého dne v aplikaci (bod 2 z ADR-0022) přestane
  narážet na retenci.
- Roční růst ~6 GB → revize (komprese/HW) až alert #773 nebo `disk_limit_gb`
  řekne; žádná automatika nemaže.
- Reset track recordu (#794 ad 3) je bezpečný: setupy jsou dopočitatelné
  replayem, zůstávají jen řádky s ručním hodnocením nebo vazbou na deník.

Souvisí: #762, #794, #575 (precedens), ADR-0022 (revidované), S4/#275 (bary),
R4/ADR-0001 (OI archiv).

## Dodatek 2026-11-24 (#1855): přeměřený růst a komprese partic

**Stav dodatku:** přijato 2026-11-25, vlastník zvolil v chatu variantu A
(„Volím variantu A: zstd 1 + BSS (kódování BYTE_STREAM_SPLIT)“). Implementace
#1338 C1 a BSS i pro prvky seznamů čísel jsou v dodatku 2026-12-04. Do
nasazení C1 engine zapisuje výchozím pyarrow (snappy).

Souvisí: #1338 (rozbor růstu, varianty C1 a C5 a archiv E), ADR-0058
(rozlišení extended expirací).

**Růst je zhruba osmkrát vyšší, než počítal Kontext.** Příčinou jsou extended
expirace z tasty (#616), změřené v #1338 a ADR-0058. Přeměřeno 24. 11. na
produkci PC:
- **říjen, před ADR-0058:** 5,1 GB;
- **1.–23. 11., po ADR-0058:** parquety 3,21 GB za 16 seancí. To je ~200 MB
  na seanci (snapshots 194 MB proti odhadu 186 MB v ADR-0058), tedy
  ~4,2 GB/měsíc a ~50 GB/rok místo ~6 GB/rok z 20. 8.

`data/` má dnes 16,3 GB (parquety 13,2 GB, logy 2,3 GB). Alert
`disk_limit_gb` hlídá celé `data/` včetně logů proti 20 GiB (21,5 GB). Při
4,2 GB/měsíc a bez růstu logů tak přijde kolem konce prosince 2026.

**Měření** (skript `scripts/measure_parquet_compression.py`, čísla a postup
v komentáři „Měření komprese“ v #1855). Vzorek je kopie 15 UTC dní
9.–23. 11. ES+NQ (10 seancí, 2 078 souborů, 2,19 GB). Zápis se měřil jako
součet všech partic dne, protože engine je v cyklu přepisuje celé
(`runtime.py`, `await asyncio.to_thread`). Součet je horní mez jedné minuty
na konci dne.

| varianta | velikost | restic (odhad) | zápis arm64 | zápis PC v kontejneru |
|---|---|---|---|---|
| snappy (dnes) | 1,000 | 0,853 | 1,27 s | 10,7 s (15,3 s) |
| zstd 1 | 0,874 | — | 1,58 s | 11,0 s |
| zstd 3 | 0,857 | — | 1,82 s | 11,3 s (17,9 s) |
| zstd 9 | 0,837 | — | 2,69 s | 13,0 s |
| zstd 1 + BSS heuristikou | 0,774 | — | 2,00 s | 11,3 s |
| **zstd 1 + BSS všech float sloupců** | **0,754** | **0,740** | **0,75 s** | **8,7 s (12,9 s)** |
| zstd 3 + BSS všech float sloupců | 0,740 | 0,728 | 0,85 s | 9,0 s (13,4 s) |

- **Velikost** je poměr k dnešním souborům celého vzorku. Ve sloupci restic
  je poměr repozitáře k dnešním souborům, odhadnutý zstd úrovně 3 nad celými
  soubory; restic komprimuje sám, takže úspora v repozitáři je menší než na
  disku.
- **Zápis arm64** je den 24. 11. na serveru Oracle (139 partic dne, 1 CPU,
  image enginu). Na pokyn vlastníka v zadání session se měřil přes
  `docker run --rm` nad kopií v domovském adresáři. Server sbírá menší objem
  než PC a kopie vznikla ve 22:08 SEČ, takže součet není horní mez plného
  dne na PC. Přenosné jsou jen poměry variant.
- **Zápis PC** je tentýž den v image enginu přes bind mount jako na produkci;
  v závorce je největší den vzorku (16. 11., 159 partic, 235 MB).
- **BSS** je kódování BYTE_STREAM_SPLIT u float sloupců bez slovníku. Ostatní
  sloupce nejvyšší úrovně si slovník nechávají. Seznamové sloupce (profil,
  pole, forward, žebřík) měření zapisovalo bez BSS i bez slovníku (dodatek
  2026-12-04).

Všechny varianty jsou bezztrátové: 2 078 z 2 078 souborů se shoduje ve schématu
včetně metadat, v typech, pořadí řádků i bitově, a NaN na stejném místě se
počítá jako shoda. Čtení dopadlo stejně v rámci šumu měření:
`read_table`, pandas, `pyarrow.dataset`, endpointy snapshots, replay
a profile v kontejneru. `scripts/backtest_setups.py` dává nad originálem,
zstd 1 + BSS všech float sloupců a smíšeným adresářem bajtově shodný výsledek (254 setupů) za
stejný čas. Ve smíšeném adresáři jsou snappy a zstd v téže složce
(496 z 613 složek) a čte se beze změny kódu.

**Proč BSS podle schématu, a ne heuristikou:** výběr sloupců podle počtu
různých hodnot stojí při každém zápisu `count_distinct`, takže zápis na arm64
je o 58 % pomalejší než dnes. Pravidlo „všechny float sloupce“ je zadarmo,
deterministické a zároveň menší. Horší je jen u `trades` (`price` má málo různých hodnot),
které tvoří 0,4 % objemu.

**Rozhodnutí** (varianta A v #1855, přijato 2026-11-25). Nahrazuje
doporučení C1 z #1338 (zstd 3 + BSS a slovník pro `strike`):
- úroveň 1 místo 3, protože se zstd 3 trvá zápis na arm64 o 13 % déle a úspora
  je jen o 1,4 procentního bodu větší;
- BSS i pro `strike`, protože pravidlo „všechny float sloupce“ vyšlo menší
  než výběr heuristikou, který `strike` většinou nechává ve slovníku.

1. Engine zapisuje partice se zstd úrovně 1 a BYTE_STREAM_SPLIT pro všechny
   float sloupce bez slovníku, od dodatku 2026-12-04 i pro prvky seznamů čísel.
   Mění se místo zápisu enginu `parquet_store._PartitionBuffer._write`.
   - Ostatní zapisovače zůstávají u snappy, pokud je implementace nepřevede
     také: news-engine `sentindex_job.py` a opravné skripty `scripts/fix_*`
     a `scripts/repair_*`.
   - Čtení se nemění, protože smíšený adresář funguje.
2. Staré partice se jednorázově překomprimují **před F7a #1804**, aby první
   snapshot restic nenesl data dvakrát. To je C5 z #1338.
   - Před rekompresí je záloha.
   - Originál se smaže až po ověření obsahu (bitová shoda jako v měření).
   - Rekomprese běží jen při zavřeném trhu (`marketclock.is_market_closed`)
     a jen nad particemi, které starší UTC den nebude znovu zapisovat.
     Vynechávají se obě UTC partice běžící seance, protože engine přepisuje
     celou partici ze svého bufferu.
   - Před `os.replace` se ověří, že se originál mezitím nezměnil (mtime
     a velikost).
3. `disk_limit_gb` 20 → 40 GB. Alert zůstává spouštěčem revize, nikdy
   nemaže.

Implementace patří do #1338 (C1 a C5 podle této varianty), ne do nového
issue. Archiv mimo D: (E v #1338) tento dodatek neřeší.

**Dopad na úložiště** (odhad z ~4,2 GB/měsíc surového růstu od 1. 11.):
- **D: (PC, 260 GB, ~52 GB volných):**
  - bez komprese zbývá ~12 měsíců;
  - s variantou A ~17 měsíců, protože rekomprese uvolní ~3,2 GB a růst
    klesne na ~3,2 GB/měsíc.
  - Na stejném disku je VHDX Dockeru, jehož velikost kolísá až o 18 GB (#1338),
    takže reálná rezerva je menší.
- **T7 (E:, 1,2 TB volných):** repozitář PC roste ~3,6 GB/měsíc (s A
  ~3,1 GB/měsíc). Úložiště tak vydrží desítky let a omezením není.
- **Oracle (200 GB, 181 GB volných):**
  - Až bude server aktivním strojem s celým archivem, ponese data i vlastní
    repozitář restic. Dohromady to je ~1,85× dat bez komprese a ~1,49× dat s A.
  - Volné místo vydrží ~20 měsíců bez komprese a ~25 měsíců s A, pak
    rozhoduje revize (větší disk, cloud #1811, archiv E v #1338).

## Dodatek 2026-12-04 (#1338 C1): implementace a prvky seznamů čísel

**Stav dodatku:** přijato 2026-12-04. Vlastník v chatu zvolil variantu B
(Rozhodnuto 4. 12. v #1094) s podmínkou ověřit ji v kontejneru a přes
endpointy. Ověřeno týž den (#1338, issuecomment-7411808690).

- **Jeden zdroj voleb zápisu:** `parquet_store.partition_write_options(schema)`
  s konstantami `PARTITION_COMPRESSION` a `PARTITION_COMPRESSION_LEVEL`. Volby
  se počítají jednou na buffer partice podle schématu, ne podle dat.
  Konfigurační klíč nepřibyl.
- **Prvky seznamů čísel:** řady profilu, pole a forwardu (`values`) a žebříku
  (`call_strikes`, `call_shares`, `put_strikes`, `put_shares`) mají float
  sloupec Parquetu v prvku seznamu s cestou `<jméno>.list.element`.
  - Pyarrow porovnává jména v `use_dictionary` i `use_byte_stream_split` s touto
    cestou listu, ne se jménem sloupce. Změřená varianta proto seznamy nechávala
    bez BSS i bez slovníku.
  - Engine dává BSS i prvkům seznamů čísel.
  - Seznam řetězců `dropped_expiries` zůstává bez slovníku i BSS jako v měření.
  - Zamítnuto A: přesně změřená varianta beze změny. Seznamové řady by byly
    o ~2,4 MB za den větší a zapisovaly by se pomaleji.
- **Ověření** na kopii UTC dne 3. 12. (161 partic, z toho 52 se seznamy) v image
  produkce s kódem větve, 1 CPU, přes bind mount:

  | | snappy | A | B (engine) |
  |---|---:|---:|---:|
  | Σ zápis | 16,55 s | 14,09 s | 13,98 s |
  | Σ objem | 181,3 MB | 137,6 MB | 135,2 MB |
  | objem seznamových řad | 11,6 MB | 8,5 MB | 6,1 MB |

  - Všechny soubory jsou bitově shodné s originálem.
  - Endpointy replay, gexplane a gexforward vracejí nad snappy, B i smíšeným
    stromem bajtově shodné odpovědi.
  - Časy odpovědí se při střídavém měření liší v rámci šumu.
- **`disk_limit_gb` 40:** default je v `config.py`, `.env.example` a v záložní
  hodnotě Nastavení. Hodnota uložená v Nastavení (PG `settings`) přebíjí `.env`
  (#438), takže kde je uložená 20, mění se při nasazení i v Nastavení.

## Dodatek 2026-12-06 (#1338 C5): rekomprese starých partic

**Stav dodatku:** přijato 2026-12-06. Vlastník v chatu zvolil 1 A, 2 A a 3 A
(Rozhodnuto 6. 12. v #1094).

- **Skript** `scripts/recompress_partitions.py` (postup v ADMIN-MANUAL kap. 6
  „Rekomprese starých partic“) bere volby zápisu z
  `parquet_store.partition_write_options` podle schématu souboru, stejně jako
  engine. Vlastní kopii voleb nemá.
  - Rozsah: partice enginu v `snapshots/`, `trades/` a `derived/` kromě
    `derived/sentiment/`, který píše news-engine snappy.
  - Vynechávají se partice UTC dne ≥ dni začátku poslední nebo běžící seance.
    O víkendu to jsou čtvrtek až neděle, protože engine i o víkendu přepisuje
    partici dneška.
  - Přepisují se jen soubory, jejichž bajty sedí s manifestem zálohy
    (SHA-256).
- **Bod 2 dodatku 2026-11-24 v provedení:** originál se nemaže, ale nahradí.
  Jeho bajty zůstávají v záloze, dokud ji vlastník po ověření nedovolí smazat.
  - Před `os.replace` skript ověří tři věci: přepis v paměti je bitově shodný
    s originálem, dočasný soubor po `fsync` se čte tak, jak se zapsal, a
    originál se mezitím nezměnil (mtime a velikost).
  - `fsync` přibyl kvůli nálezu #1954: partice `trades/ES` a `trades/NQ`
    ze 7. 9. 2026 jsou celé nulové, data se tehdy nedostala na disk. Skript je
    hlásí jako nečitelné a nepřepisuje je.
- **Rozhodnutí 6. 12.:**
  - **1 A:** první běh na PC o víkendu 5.–6. 12. před společným nasazením C1.
    Po nasazení následuje druhý průchod. Ten dorovná partice zapsané do
    nasazení snappy a bary 14denního okna, které starý engine přepíše při
    startu nebo rollu.
  - **2 A:** data serveru stejným skriptem o prvním víkendu po společném
    nasazení, se zálohou v domovském adresáři serveru.
  - **3 A:** mtime přepsaného souboru zůstává čas posledního zápisu enginem.
    Úplná záloha (`LIVE_WINDOW` 24 h) jinak bere soubory za živé. Přes bind
    mount Docker Desktop se mtime zachová jen na sekundu.
- **Běh na PC 6. 12. 2026** (1:29–1:55 UTC, image produkce `sha-43e39c6`
  s kódem větve, 1 CPU, 1 GB, bez sítě):
  - záloha 15 710 souborů na `D:\Downloads`, kontrola `sha256sum -c` prošla;
  - přepsáno všech 15 710 souborů za 25,1 min, bez chyby.

  | | souborů | snappy | zstd + BSS | změna |
  |---|---:|---:|---:|---:|
  | `snapshots/` | 3 392 | 13,66 GB | 10,25 GB | −24,9 % |
  | `derived/` | 12 146 | 1,18 GB | 0,62 GB | −46,9 % |
  | `trades/` | 172 | 0,05 GB | 0,05 GB | −12,3 % |
  | celkem | 15 710 | 14,89 GB | 10,92 GB | −26,6 % |

  - Uvolnilo se 3,96 GB. Dodatek 2026-11-24 odhadl ~3,2 GB z dat k 24. 11.
  - Dry-run 5. 12. odhadl ze vzorku každého 50. souboru 10,84 GB.
- **Ověření 6. 12.:**
  - `--verify-backup`: všech 15 710 souborů je obsahem bitově shodných se
    zálohou (tabulka, schéma s metadaty, plovoucí čísla podle bitů) a zstd,
    0 chyb, 16 min;
  - metadata všech 15 710 souborů jen čtením na hostiteli: zstd ve všech
    sloupcích a BYTE_STREAM_SPLIT přesně na cestách
    `partition_write_options`, 0 odchylek;
  - backtest setupů (`scripts/backtest_setups.py`, ES a NQ, PG jen čtením)
    nad kopií týdne 23.–27. 11. (814 partic) dal před rekompresí i po ní
    bajtově shodný výstup;
  - kontrolní dry-run po běhu: žádný kandidát, `už zstd` 15 710. Všech 437
    partic od 3. 12. zůstalo snappy, v záloze nejsou, takže běh na ně nesáhl;
  - mtime přepsaných souborů je čas zápisu enginem, zkrácený na sekundu.
