# ADR-0024: Pozdní start enginu — žádná rekonstrukce opční vrstvy

**Stav:** přijato (2026-08-06, rozhodl uživatel — issue #518)
**Kontext:** Při startu enginu uprostřed seance se bary podkladu backfillnou
(`UnderlyingBackfiller`), ale opční vrstva ne: minuty snapshotů (volume/Greeks
per strike), levels, gexprofile i CumΔ za dobu výpadku chybí. Issue #518
zvažovalo tři varianty: A) historický backfill opčních barů, B) dohnat
agregáty, C) díru jen poctivě označit.

## Rozhodnutí

1. **Varianta A se zamítá** — i do budoucna, bez nového ADR se dělat nebude.
   Greeks zpětně od IBKR neexistují, takže by se rekonstruovala jen volume
   vrstva; pro pásmo ~360 kontraktů to při pacing limitu (≤60 req/10 min,
   ADR-0001) znamená ~hodinu requestů (s BID_ASK pro klasifikaci dvojnásobek),
   které by dusily živý sběr kvůli poloviční rekonstrukci minulosti.
2. **Engine je nepřetržitý sběrač** (Docker, 24/7). Pozdní start je výjimečný
   stav a má se poctivě ukázat, ne draze a napůl zamaskovat — stejný princip
   jako šrafovaná chybějící OI (#465): žádná dokreslená data.
3. **Co se implementuje (#518, zúžený scope):**
   - IBKR posílá denní kumulativní volume per kontrakt, takže první sweep po
     startu srovná denní součty sám. **První minuta po startu se označí
     `catch_up` flagem** — přírůstkové odvozeniny (Opt Vol, Δ Flow, budoucí
     okenní analýza #483) ji nesmí číst jako minutový obchod.
   - **CumΔ nese poznámku „od HH:MM"** (start měření), protože tok za výpadek
     rekonstruovat nelze.
   - Viditelnost díry v ose řeší obecně #516 (bar-only minuty už osa po #459
     a #503 nese; sloupce bez snapshotu se nekreslí jako měřené).

## Důsledky

- #518 se zužuje z backfill podsystému na malé zadání (flag + popisek).
- Okenní analýza (M6 #483) musí `catch_up` minutu při `vol_window` rozdílech
  přeskočit / přiznat v odpovědi (`stale_age`/flag), jinak by celý skok
  kumulativu přiřkla jedné minutě.

## Dodatek 2026-09-01 (#617): bary podkladu se rekonstruovat ZAČALY

Původní znění vzdávalo rekonstrukci jako celek. **Opční vrstvy se to týká
dál a beze změny** — bod 1 (zamítnutí varianty A) platí. Změnil se jen jeden
dílek: **1min bary podkladu**.

dxFeed `Candle` umí historii od `fromTime` a na rozdíl od IBKR historical na
ni nemá pacing limit, který by dusil živý sběr. Rekonstrukce díry po pozdním
startu tedy stojí jedno krátké spojení, ne hodinu requestů — a tím padá
důvod, proč se u barů vzdávala.

**Co se rekonstruuje:** výhradně OHLCV 1min bary podkladu, a to jen minuty,
které v particii chybí. Zdroj zůstává doplňkem: primární je IBKR historical
(matice vlastnictví ADR-0025).

**Co se nerekonstruuje a proč:**

* **Opční vrstva** — beze změny, viz bod 1 výše.
* **CumΔ a cokoli z tick-level toku.** Svíčka nese OHLCV, ne jednotlivé
  printy s agresorem. Doplněná minuta má cenu a objem, ale žádný tok —
  poznámka „CumΔ od HH:MM" (bod 3) proto platí dál a nesmí se tvářit, že
  díru zaplnil backfill barů.

**Jak se pozná rekonstruovaná minuta:** sloupec `source` v particii barů.
`NULL` = partice pořízená před #617, `"ibkr"` = živá cesta, `"tasty_candle"`
= doplněno backfillem. Doplněná minuta není totéž co změřená a nesmí v UI
splynout — je to tentýž princip jako šrafovaná chybějící OI (#465) a bod 2
tohohle ADR: díra se poctivě ukáže, nedokresluje se.

**Past (ADR-0027):** `/ESU6:XCME` s hlubokým `fromTime` vrací svíčky z roku
2016. Symbol musí nést plný rok a bere se výhradně z chain endpointu.

## Dodatek 2026-10-27 (#1631): catch-up minuta v okně Rozsah ⧉

Bod Důsledky „okenní analýza musí catch-up minutu přeskočit / přiznat“ hlídá,
aby se skok kumulativu nepřiřkl **jedné minutě**. Okno se tak čte dvojím
způsobem:

* **Minutový tok okna** (`/flow` `window.opt_vol`, panel Opt Vol) catch-up minutu
  vynechává. Je to součet minutového obchodu a skok výpadku minutovým obchodem
  není.
* **Profil okna** (`/profile?from&to`, `rangeselect.windowVolumes`) catch-up
  přírůstek započte, pokud celý výpadek leží uvnitř okna. Objem se v okně
  opravdu zobchodoval, jen nejde rozdělit po minutách, a profil okna po
  minutách nedělí. Leží-li hranice okna ve výpadku, posune se na první měřenou
  minutu uvnitř okna (rozhodnutí B 27. 10. v #1385). Catch-up přírůstek se pak
  stane bází a do okna nejde, takže objem z doby před oknem se do okna
  nepřipíše.

Součet profilu okna proto může převýšit `window.opt_vol` téhož okna, a to
o objem výpadku uvnitř okna. Uživatelský manuál to přiznává (okenní profil).

## Dodatek 2026-11-19 (#1094, ADR-0063): navázání denního stavu i uprostřed seance

> Body 2 a 3 „Co se doplní“ změnil dodatek 2026-12-03: checkpoint jsou dnešní partice a PG,
> soubor se stavem dne nevzniká.

Rozhodnuto 19. 11. v #1094: **navázání denního stavu ano**, i uprostřed seance. Přepnutí
aktivního stroje (ADR-0063 bod 5) je řízené zastavení zdroje a start cíle s dnešními daty
z dorovnání. Bez navázání by cíl začínal jako pozdní start a přepnutí by stálo denní
akumulátory.

**Co už platí (z dnešních partic):** po restartu uprostřed seance se navazují kumulativní net
objem z partice `netflow` (#232, #1460), CumΔ z partice `flow` (#638, `restore_cum`) a CVD
podkladu (#1603). Čte se jen poslední měřený řádek **téže seance** (okno `session_bounds`,
i předchozí UTC partice, #1002); u CumΔ a net objemu navíc jen řádky zdroje běžícího trackeru
(ADR-0057 bod 8), CVD podkladu bere poslední úroveň bez filtru zdroje.

**Co se doplní (#1849):**

1. **Inventura** stavu, který engine drží přes den jen v paměti a z partic ho neodvodí
   (např. stav detektorů setupů a tendence, živá upozornění plánu QQQ, postup OI archivu).
   Tabulka položek s odpovědí „odvodit z partic / checkpoint / nenavazuje se“ přijde do
   tohoto dodatku s implementací.
2. **Checkpoint při řádném zastavení** (přechod do prohlížení, `docker stop`, nasazení):
   engine dopíše minutu a uloží denní stav jako **součást dat dne** pod klíčem obchodního dne
   (`trading_session_date`, ne UTC partice). Proto se zálohuje i synchronizuje s ostatními
   daty a cíl přepnutí ho má po dorovnání. Vyžaduje obsluhu SIGTERM a `stop_grace_period`
   enginu.
3. **Navázání při startu:** checkpoint téže seance → akumulátory pokračují od uložených hodnot;
   bez checkpointu (pád) se odvodí z dnešních partic, co jde. Položky, které nejde odvodit,
   začnou od nuly **viditelně** s popiskem „od HH:MM“ (bod 3), ne potichu. Checkpoint jiné
   seance se nenačte nikdy (reset na hranici seance, #638, #1460, #1603).

**Co se nenavazuje a proč:**

* **Díra zůstává dírou.** Minuty mezi poslední zapsanou minutou zdroje a první minutou cíle
  se nedokreslují ani neinterpolují (bod 2). První sweep po startu nese `catch_up` (bod 3),
  protože denní kumulativní objem IBKR v sobě má i objem díry.
* **Tok za dobu díry** chybí: CumΔ pokračuje od uložené hodnoty, tisky z mezery v něm nejsou.
  Mezera se ukáže v ose jako u každé jiné díry (#516).
* **Opční vrstva** za dobu díry — bod 1 (zamítnutí varianty A) platí beze změny.
* Popisek „CumΔ od HH:MM“ (bod 3) zůstává pro den, kdy stroj nemá z téže seance žádná
  starší data (první start v seanci bez dorovnání).

## Dodatek 2026-12-03 (#1849): dnešní partice jsou checkpoint, inventura denního stavu

Rozhodnuto 3. 12. v #1094 (bod 1 A): **samostatný soubor se stavem dne
(`derived/<symbol>/engine_state/<obchodní den>.json`) nevzniká.** Mění body 2 a 3 dodatku
2026-11-19. Denní stav se při založení pipeline odvodí z dnešních partic a PG, a to stejně po
řádném zastavení, pádu, OOM, přepojení IBKR i rollu v settle.

Proč (ověřeno 3. 12.):
* Od 17. 11. do 3. 12. vznikla pipeline ES uprostřed seance 13× mimo roll (partice `catchup`),
  řádná zastavení z toho byla jen 2. Soubor psaný při zastavení by většinu restartů nepokryl,
  odvození z partic pokryje všechny.
* Nasazení v pauze Globexu leží mezi seancemi: seance končí v 16:00 CT, nová v 17:00 CT začíná
  od nuly (#1460, #1603) a roll v settle zakládá pipeline znovu. Soubor z pauzy by se zahodil.
* CumΔ, net objem, CVD i stín CumΔ už partice drží: poslední řádek seance je přesně stav
  v okamžiku zastavení. Soubor by byl druhá cesta k týmž datům a nový formát pro návrat pinem.

**Řádné zastavení (#1849).** Engine obsluhuje SIGTERM (`docker stop`, nasazení): signál jen
nastaví příznak a probudí čekání smyčky, rozběhnutá minuta doběhne a na začátku další iterace
ho zastaví týž `stop_active` jako přechod do prohlížení (dopsání recorderů se stropem 30 s,
odpojení, `engine_stopped.json`). Dávky OI archivu se po signálu nespouštějí. `compose.yml`
dává enginu `stop_grace_period: 120s` (cyklus ES + NQ až ~55 s + 30 s dopsání); výchozích
10 s by ho zabilo uprostřed minuty. Kontejner enginu má `init: true`: Python jako PID 1 by
SIGTERM bez vlastní obsluhy ignoroval (kernel), takže před minutovou smyčkou a v prohlížení by
na SIGKILL čekal celou lhůtu; tini signál předá a proces tam skončí hned. Partice, ze kterých
další start navazuje, jsou tak úplné.

**Inventura denního stavu v paměti** (založení pipeline uprostřed seance):

| Položka | Kde žije | Odvodit z | Po F17 |
|---|---|---|---|
| CumΔ (v5 i v6) | `CumDeltaTracker` | `flow`, poslední měřený řádek zdroje v seanci | navazuje se (#638, #1460) |
| Kumulativní net objem per strana | `CumDeltaTracker` | `netflow` téže seance | navazuje se (#232, #1460) |
| CVD podkladu | `FuturesCvdTracker` | `flow.futures_cvd` | navazuje se (#1603) |
| Stín CumΔ z tasty | stínová řada (#1070) | `cumdelta_dx` | navazuje se (#1070) |
| Denní obálka striků, aktivní i sekundární expirace | pipeline (`band`, `next_band`) | `snapshots` poslední minuty s `levels` v seanci | **navazuje se od F17** (#1940) |
| Živá upozornění plánu QQQ | PG `option_plans.live_alerts` | PG, přechody z celého dne | restart je neposílá znovu (F3b #1757) |
| `catch_up` první minuty | runtime | z návrhu | první sweep po startu (bod 3) |
| Historie detektorů setupů (až 400 min), cooldown šablon, série stopů, blokace směru, deduplikace brzdy | `SetupEngine` | `features`, PG `setups` | **navazuje se od F17b** (#1943, dodatek 2026-12-04) |
| Hystereze a okna tendence | `tendency.py` | PG `tendency`, `flow` | F17c #1944 |
| Maximum objemu seance per kontrakt (3 instance) | `SessionVolumes` | `snapshots.volume` | F17c #1944 |
| Vzorky stavu mapy | `mapstate.py` | `read_session_stats`, `features` | F17c #1944 |
| Aktivní sondy T9 | PG `setup_probes` | PG | F17c #1944 |
| Deduplikace hranových alertů (`oi_missing`, `oi_refresh_failed`, `wide_oi_stale`, `vol_concentration`) | pipeline | nejde, alerty se neukládají | nenavazuje se: po restartu nejvýš jeden alert navíc na druh (dedup Telegramu 10 min v API) |
| Rozpracovaný průchod OI archivu | pipeline (`_oi_pass`) | nejde | nenavazuje se: start ho přečte znovu (ES ~1 400 kontraktů), zápis je idempotentní |
| Hlídače, cooldowny a cache procesu (blízkost úrovní, BS fallback, disk, cooldown založení pipeline, poslední hodnoty minuty) | proces | — | nenavazují se, startují ve výchozím stavu |

**Denní obálka striků (#1940).** Obálka žije jen v paměti a jen roste (ADR-0002); start dřív
postavil novou kolem spotu (3. 12. ES 7215–7615 → 7125–7525, total_gex 0DTE +61 → −340,
put wall 7250 → 7175). Teď se při založení pipeline vezmou striky poslední minuty, kterou
pipeline expirace v téže seanci zapsala. Minutu pipeline pozná řada `levels`, protože snímky
téže expirace píše i extended větev tasty v celé šířce, dokud expirace nepatří IBKR. Obálka
se navazuje přesně, ne sjednocením s pásmem kolem spotu, které by skok zopakovalo; ke spotu
ji dál roztahuje auto-rozšíření. Bez minuty v seanci, při obálce širší než
`strike_range_max_points` a při chybě čtení (ohlásí se do logu) zůstává spot ±
`strike_range_points`. Roll s předáním sekundáru (#1460, varianta C) se nemění a změna šíře
obálky v Nastavení (pipeline se překlopí) obálku nenaváže, nová šíře platí hned.

Body „Co se nenavazuje a proč“ dodatku 2026-11-19 platí dál: díra zůstává dírou, první
minuta po startu nese `catch_up`, opční vrstva se nerekonstruuje a stav jiné seance se
nenačte nikdy.

## Dodatek 2026-12-04 (#1943): navázání stavu setupů

Řádek inventury „Historie detektorů setupů …“ dodatku 2026-12-03 navazuje F17b. Při založení
pipeline (start, pád, přepojení IBKR, roll v settle) zavolá `create_pipeline` před první
minutou `SetupEngine.restore_session`. Okno je seance okamžiku startu (`session_bounds`, obě
UTC partice), takže setupy, stopy ani minuty jiné seance se nenačtou: víkend nic nenese
a nedělní otevření v 17:00 CT začíná prázdné. Čtení jde přes `asyncio.to_thread` jednou na
pipeline, minutový cyklus na něj nečeká. Celá seance ES (1 317 minut, dvě partice) se na
hostiteli přečte za 24 ms; první čtení procesu trvá ~0,9 s, protože se načítá výpočetní jádro
pyarrow. Dobu čtení v kontejneru (bind mount) uvádí log navázání historie. Dotazy do PG
(setupy seance, uzavřené setupy týdne) trvají nad 2 588 řádky 1–3 ms.

* **Historie detektorů** (až `HISTORY_MINUTES` = 400 minut) se bere z feature logu
  `derived/<symbol>/features/<UTC den>.parquet` téže seance a aktivní expirace
  (`read_session_features`, `history_from_features`). Řádek feature logu je týž
  `MinuteInputs`, nad kterým detektor počítal živě, takže lookbacky (ATR, EMA T7, tok
  kontra-režimu, stabilita pinu, spring) ani prahy se nemění. Golden testy jsou beze změny.
  První živá minuta po startu tak vidí celou historii seance. Podmínky bez CumΔ (průraz
  a reclaim T2, ATR, EMA T7, stabilita pinu, objem opcí T3) vyhodnotí hned, ne až po zaplnění
  lookbacku. Detekce dál běží jen nad minutou s barem (ADR-0004, #1346).
* **Díra zůstává dírou.** Minuty mezi posledním řádkem feature logu a startem se
  nedokreslují; lookbacky jsou poziční přes řádky jako po živé díře. **CumΔ přes restart nic
  nepotvrdí:** první živá minuta po navázání nese `cum_gap_before` (ADR-0057) vždy, i když
  žádná minuta nevypadla, protože tisky okna restartu v CumΔ nejsou (dodatek 2026-11-19).
  Podmínky nad CumΔ (divergence T1 10 minut, momentum T6 30, konfluence kontra-režimu 30)
  proto po startu čekají, až jejich okno restart přejde, stejně jako po živé díře. Feature
  log se zapisuje upsertem podle času, takže restart v téže minutě řádek v logu i v historii
  nahradí.
* **Stav detektoru patří expiraci, brzdy seanci** (Rozhodnuto 4. 12. A v #1094). Engine
  bez restartu žije od rollu do rollu, takže historie, cooldowny, série stopů a blokace
  směru patří pipeline expirace; přehrání v backtestu a walk-forwardu, ze kterého stojí brána
  šablon a Knihovna, začíná každou expiraci od nuly. Navazuje se proto jen z minut a setupů
  aktivní expirace. Roll v settle tak začíná stav detektoru od nuly jako dosud; nová expirace
  nemá v seanci ani řádky feature logu. Restart v pauze Globexu (16:00–17:00 CT) naváže setupy
  nové expirace z hodiny po rollu, které by engine bez restartu nesl i do další seance.
  Zamítnuto navázat při rollu celou seanci: engine by sérii nesl do další seance a rozešel
  se s přehráním (ES 1. 12.: série 5 stopů long při rollu by zablokovala long do 0:20
  a 2:16 SEČ a long z 1:00, který v 1:04 trefil target, by nevznikl).
* **Cooldown šablon, cooldown po stopu kontra-režimu (#252 C), série stopů a blokace směru
  (#302)** se berou z PG `setups` (`SetupsRepository.session_rows`, aktivní expirace):
  poslední vznik podle šablony a uzavření seance přehraná v pořadí `closed_ts` týmž
  `_track_direction_streak` jako v živém běhu. Série se počítá od začátku seance. Živý
  engine bez restartu přenáší do nové seance i stopy mezi rollem v settle a koncem seance
  (22:00–23:00 SEČ); restart po otevření je zapomene. Okno je krátké a vědomě se
  nenavazuje.
* **Deduplikace upozornění na brzdu (#1185)** (Rozhodnuto 4. 12. B v #1094): brzda se bere
  jako ohlášená, jen když tento symbol (kterékoli expirace) měl v seanci před startem
  událost, která upozornění spouští (vznik setupu nebo uzavření obchodovatelného setupu),
  a brzda v tu chvíli platila. Stav v okamžiku události spočítá táž čistá funkce
  `brake_state` z uzavřených setupů týdne s `closed_ts` do té chvíle. Roll proto brzdu
  ohlášenou dřív v seanci znovu nepošle (dřív ji poslal). Týdenní brzda z dřívější seance
  nebo denní brzda, kterou dokončil druhý symbol až po poslední události, se ohlásí u první
  události po startu, stejně jako bez restartu. Zamítnuto „platila před startem = ohlášená“: spolklo by denní
  připomínku týdenní brzdy.
* **Otevřené setupy** se z DB obnovovaly už dřív (#1320). Nově nesou i `tradeable`
  a kontra-režim, takže jejich uzavření po restartu spustí kontrolu brzd a cooldown po stopu
  kontra-režimu jako v živém běhu. Kontra-režim se určí jako při vzniku
  (`is_counter_regime` nad `gex_regime` kontextu), pro každou šablonu; klíč `counter_regime`
  nesou jen T1 a T2.
* **Chyba čtení** feature logu, setupů seance nebo uzavřených setupů týdne se ohlásí do logu
  (ERROR s tracebackem) a dotčená část začne prázdná jako před #1943. Start pipeline se tím
  nezastaví a nevzniknou tiché nuly.
* **Mimo F17b:** první živá minuta po startu má toky opcí 0, protože maxima objemu seance
  (`SessionVolumes`) se zakládají stejně jako po živé díře (#1774). Navazuje je F17c #1944
  spolu s tendencí, stavem mapy a sondami T9.
