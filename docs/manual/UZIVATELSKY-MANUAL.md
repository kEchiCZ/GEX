# GEXLens — Uživatelský manuál

*Verze 1.34 · prosinec 2026 · pro aplikaci GEXLens v0.1*

GEXLens je aplikace pro intradenní tradery futures opcí (ES, NQ a další CME podklady). Vizualizuje **opční positioning** — kde sedí koncentrace open interestu a volume, kde je zero-gamma flip, kde jsou call/put walls a Max Pain — a jak se to všechno vyvíjí v čase. Hlavním zdrojem dat je tvůj účet u **Interactive Brokers** (TWS/IB Gateway API); od verze 1.9 slouží **tastytrade** jako záloha, která převezme data, když IBKR přestane posílat (kap. 17). Žádná data neodcházejí mimo tvůj počítač.

---

## Obsah

1. [Co aplikace umí](#1-co-aplikace-umí)
2. [Co potřebuješ před prvním spuštěním](#2-co-potřebuješ-před-prvním-spuštěním)
3. [Spuštění a vypnutí aplikace](#3-spuštění-a-vypnutí-aplikace)
4. [Hlavní obrazovka — Graf](#4-hlavní-obrazovka--graf)
5. [Heatmapa podrobně](#5-heatmapa-podrobně)
6. [Cenová vrstva — křivka a svíčky](#6-cenová-vrstva--křivka-a-svíčky)
7. [Strike profil (pravý panel)](#7-strike-profil-pravý-panel)
8. [Spodní panely — Vol, Opt Vol, Cum Δ, Evo OI](#8-spodní-panely--vol-opt-vol-cum-δ-evo-oi) · [8b. Časové okno — Rozsah ⧉](#8b-časové-okno--rozsah-)
9. [Playback — přehrávání dne](#9-playback--přehrávání-dne)
10. [Anotace — kreslení do grafu](#10-anotace--kreslení-do-grafu)
11. [Dashboard](#11-dashboard) · [11b. Řetěz](#11b-řetěz--greeks--oi-tabulka) · [11c. News a sentiment](#11c-news-a-sentiment-sentimentlens) · [11d. Signály a Stats](#11d-signály-a-stats) · [11e. Deník a Traders mode](#11e-deník-tradera-a-traders-mode) · [11f. Ranní briefing](#11f-ranní-briefing-sidebar--briefing)
12. [IBKR Console — zrušena](#12-ibkr-console--zrušena-sloučeno-do-settings)
13. [Settings](#13-settings)
14. [Notifikace a alerty](#14-notifikace-a-alerty)
15. [Stavová lišta — co znamenají údaje](#15-stavová-lišta--co-znamenají-údaje)
16. [Deep-linky](#16-deep-linky)
17. [Řešení potíží](#17-řešení-potíží)
18. [Obchodní čtení — režimy trhu, Dyn GEX a flip](#18-obchodní-čtení--režimy-trhu-dyn-gex-a-flip)
19. [Slovníček pojmů](#19-slovníček-pojmů)

---

## 1. Co aplikace umí

- **Heatmapa čas × strike** — barevná mapa opčního positioningu přes celý obchodní den. Zelená (teal) = call strana, červená = put strana. Devět přepínatelných metrik (**Mode**: OI, Vol OTM/ITM, Vol ±, OI+OTM, OI−ITM, OI±All, VEX, VEX ±) a čtyři škály (**Scale**: Linear, √, Log, Pow⅓).
- **GEX úrovně** — automaticky počítaný **flip** (zero-gamma), **call wall**, **put wall**, **centroid** a **Max Pain**, vykreslované jako časové linie i horizontální úrovně s cenovkami, přepočítávané každou minutu. Volitelné **Walls** módy (Peak/Center/Smooth/Flip/Ridge vše/Ridge dominantní) a preset **✦ Čistý pohled** (dominantní hřeben + Max Pain + cena jedním kliknutím).
- **Multi-instrument** — watchlist v sidebaru: přidej ticker (ES, NQ, RTY…) a engine ho začne sbírat **do několika sekund**; svíčky a Vol panel se zpětně doplní za celý den, opční data (OI, Greeks) běží od momentu přidání. Kliknutím přepínáš celou aplikaci. Akcie a ETF (QQQ, SPY…) ve watchlistu obstará tastytrade jako **trvalý ad-hoc pohled** (chip „ad-hoc · tastytrade“): nejbližší expirace, bez levels, flows a Cum Δ, bez IBKR market data lines; drží se, dokud symbol z watchlistu neodebereš (#2065).
- **Více expirací najednou** — vedle aktivního řetězu se sbírá i následující expirace (čtení positioningu příští seance) a pravý profil umí **Σ souhrn přes expirace**.
- **Živý tok** — kumulativní delta flow opcí (Cum Δ; od mechaniky v6 jen z tisků se stranou agresora od burzy, dny před v6 se nekreslí a směr z nich čti z linky CVD podkladu, kap. 8) + **Δ Flow C/P** (tok zvlášť za call/put stranu).
- **ΔOI vs. včera** — kde přes noc přibyly/ubyly otevřené pozice (tooltip profilu).
- **Replay** — skrytý za tlačítkem ⏮ Replay; slider přehraje vývoj dne rychlostí 1×/5×/20×. Aplikace defaultně jede vždy live.
- **Anotace** — šipky, linie a kreslení od ruky přímo do grafu; uložené k instrumentu a dni, přežijí restart.
- **News a sentiment (SentimentLens)** — vlastní news-engine sbírá zprávy a makro kalendář (ForexFactory, oficiální feedy Fedu, ECB, Bílého domu, BLS (CPI, PPI, zaměstnanost) a BEA (GDP, PCE), zpravodajské feedy), klasifikuje směr a důležitost, počítá **SentIndex** a stav **RISK ON / RISK OFF**. V grafu markery zpráv (klik = dialog s detaily a dopadem Long/Short), obrazovka **News** s feedem a nadcházejícími událostmi.
- **Signály** — empiricky gate-ované Long/Short nápovědy ze zpráv (šipky na ceně); pouštějí se, až když daný typ zprávy má statisticky ověřenou reakci (n ≥ 30, Wilson LB > 0,50, průměrná reakce aspoň 1 bp).
- **Tendence** — souhrnný chip v hlavičce (Strong Short … Strong Long) z 12 složek positioningu a toku, s rozpadem hlasů po kliknutí.
- **Setup detektor** — šablony T1–T5 a T7 (odraz od zdi, neúspěšný průraz, Max Pain pin, gamma momentum, divergenční spring, pokračování trendu) s kartou, liniemi v grafu, P/L evidencí a hodnocením.
- **Dashboard, Řetěz, Stats, Settings** — provozní obrazovky pro přehled, opční tabulku, statistiky a konfiguraci (stav enginu je v Settings).

![Hlavní obrazovka](img/graf.png)

---

## 2. Co potřebuješ před prvním spuštěním

Kompletní checklist je v GitHub issue [#1 — Setup uživatelského prostředí](https://github.com/kEchiCZ/GEX/issues/1). Stručně:

1. **Účet u Interactive Brokers** s aktivní market data subskripcí **CME Real-Time – North America** (levná L1 varianta za ~1.55 USD/měs. stačí — ověřeno).
2. **TWS nebo IB Gateway** nainstalované, přihlášené a se zapnutým API:
   - *Edit → Global Configuration → API → Settings* → ✅ **Enable ActiveX and Socket Clients**
   - Socket port **7496** (live) / **7497** (paper)
   - Do *Trusted IPs* přidej `127.0.0.1`
   - *Read-Only API* nech zapnuté — GEXLens nikdy neobchoduje, jen čte data
3. **Docker Desktop** (na Windows s WSL2 backendem).

> ⚠️ **Jedno přihlášení na username:** když se stejným IBKR loginem přihlásíš jinde (mobil, druhé PC), TWS na tomto počítači spadne a aplikace ztratí data. Po návratu se stačí v TWS znovu přihlásit — aplikace se připojí sama.

---

## 3. Spuštění a vypnutí aplikace

### Ikonou na ploše (doporučeno)

Poklepej na ikonu **GEXLens** na ploše. Skript spustí všechny služby na pozadí a otevře prohlížeč na adrese aplikace. První start po vypnutí počítače trvá ~30–60 s.

### Ručně (PowerShell)

```powershell
cd "D:\Documents\Visual Studio Code\GEX"
docker compose up -d        # start na pozadí
# prohlížeč: http://127.0.0.1:8080
```

### Vypnutí

```powershell
docker compose stop         # zastaví služby (data zůstávají)
```

Aplikaci můžeš nechat běžet trvale — engine sbírá data, jen když běží a je přihlášené TWS; mimo seance prostě čeká.

### Pořadí při startu dne

1. Zapni/přihlas **TWS** (nebo IB Gateway)
2. Spusť **GEXLens** (pokud neběží)
3. Do minuty se ve stavové liště objeví `IBKR: connected` a začnou přibývat data

### Režim prohlížení (druhý stroj, #1853)

GEXLens může běžet na dvou strojích (PC a server). Sbírá a zapisuje vždy jen **aktivní** stroj,
druhý je v roli **prohlížení**: ukazuje data z poslední synchronizace a nic do nich nepíše
(ADR-0063). Do migrace jsou aktivní oba stroje, takže prohlížení zatím neuvidíš; po migraci je
v prohlížení PC.

- **Banner** nad hlavičkou: „Prohlížíš data do 17. 12. 9:54. Zápis je vypnutý — aktivní je druhý
  stroj → adresa“. Čas je poslední minuta, kterou engine tohoto stroje zapsal (u více symbolů ta nejstarší, ať
  čas nepřestřelí); odkaz otevře
  aktivní stroj v nové záložce (adresa z nastavení stroje `peer_url`, bez ní jen text).
- **Vypnuté prvky** s tooltipem „Tento stroj jen prohlíží — zapisuj na aktivním stroji“:
  - Graf: nástroje kreslení (Šipka, Linie, Freehand, Guma), ↶ ↷, ✎ Scénář, ⚡ Order;
  - paper chip (✎, Zavřít, KILL, Odblokovat) a odeslání paper orderu;
  - Deník: nový záznam, Upravit, Smazat a PlayBook (Vyřadit, + Setup);
  - Setupy: 👍 👎 a poznámka, uložení stádia v Knihovně;
  - watchlist (přidat, ×), „Přidat“ pinovaný ticker v Briefingu;
  - News: Vysvětlit, oprava klasifikace ⚠, přepínače a seznamy zdrojů;
  - Settings: přepojení IBKR a tastytrade, Engine, Alerty, Risk, Plán opce QQQ, Notifikace,
    Scénáře, Vzhled a Seance.
- **Zůstává:** čtení všeho (graf, replay, playback, Dashboard, Řetěz, Stats, reporty), přepnutí
  symbolu (vyhledaný symbol se jen ukáže z dat, ad-hoc sběr se nežádá), téma v sidebaru, Settings
  → IBKR (adresa patří stroji), IBKR na serveru (přepínač patří stroji, kap. 13), Záloha a Trading
  (jen v prohlížeči).
- Když se role změní za běhu, přijde do minuty a prvky se vypnou samy. Zápis odeslaný ještě před
  tím server odmítne: aplikace hned přejde do prohlížení (banner, vypnuté prvky) a tam, kde ukazuje
  výsledek uložení, je místo chyby stejná hláška. Kreslení do grafu i Ctrl+Z jsou v prohlížení
  vypnuté.

---

## 4. Hlavní obrazovka — Graf

Obrazovka se skládá z (shora dolů, zleva doprava):

| Prvek | Popis |
|---|---|
| **Sidebar (vlevo)** | Přepínání obrazovek (Graf / Dashboard / Řetěz / Setupy / Briefing / Deník / News / Stats / Settings), odkaz **Manuál**, přepínač tématu Dark/Light, **editovatelný watchlist** (kliknutí na ticker přepne instrument, × odebere, políčko dole přidá nový; při chybě se pod formulářem ukáže hláška a seznam se sám srovná se serverem), tlačítko **Legenda** (modál s ukázkami všech prvků grafu a čtením „roste/klesá"), sekce **Nedávné** (v1.12, #521 — posledních 8 zobrazených symbolů, klik znovu otevře i ad-hoc pohled; od v1.13 jen symboly **mimo watchlist** — aktivní ad-hoc symbol je tu zvýrazněný a do watchlistu se nepřimíchává (#989), ostatní položky mají **křížek ×**, kterým vyhledaný symbol vyřadíš (#987); vyřazení se pamatuje, aktivní symbol vyřadit nejde — nejdřív přepni jinam; tooltip připomíná rozdíl „ad-hoc pohled" vs. „plný sběr jako watchlist"), verze. Tlačítkem « se sbalí. |
| **Hlavička — horní řádek** | **Kdo a za kolik**: ticker a název instrumentu, **poslední cena + denní změna v %**, **kalendářový selektor expirace** (v1.12, níže) s typem (denní/týdenní/měsíční/kvartální/EOM) a odpočtem „expiruje ≈ za X h" — velké expirace nesou velké OI. Vedle selektoru je **vyhledání symbolu** (v1.12, #521): našeptávač CME produktů, výběr otevře **ad-hoc pohled přes tastytrade** — positioning libovolného produktu bez přidání do watchlistu a bez spotřeby IBKR linek (kotace + OI + BS greeks z mid; bez objemů, flows a Cum Δ — ty nese jen plný sběr). Takový symbol nese štítek **„ad-hoc · tastytrade“** a žije, dokud je zobrazený (~3 min po odchodu se uklízí); pro trvalé sledování ho přidej do watchlistu. Symbol z watchlistu štítek nikdy nemá — od v1.14 ad-hoc pohled ustoupí, jakmile má produkt plnou IBKR pipeline (dřív mohl po restartu enginu chvíli viset i nad daty z IBKR). **Výběr položky z našeptávače pohled otevře rovnou** — Enter je potřeba jen při ručním dopsání celého symbolu (v1.13, #983). Aby ad-hoc symbol data skutečně dostal, drží si engine ve streamu tastytrade **rezervu na ~2 ad-hoc pohledy** (v1.13, #982; do té doby mohl při plném streamu tiše mlčet). V selektoru najdeš i **následující expiraci** (sbírá se souběžně — čtení positioningu příští seance). |
| **Hlavička — spodní řádek** | **V jakém je to stavu**: **GEX režim badge** (zelený fade / červený momentum / žlutá flip zóna; tooltip s playbook hintem; když flip leží **mimo měřené pásmo** — celý Dyn GEX profil je na jedné straně nuly — badge se od v1.13 neztratí, režim se odvodí ze znaménka profilu u spotu a tooltip to přizná, #864), **chip Tendence** (pětipásmová škála Strong Short … Strong Long; klik = rozpad hlasů 12 složek, zatím „nekalibrováno"; hlas s vahou 0 — od v6 poloha mezi zdmi — je v rozpadu zašedlý s textem „váha 0, do skóre nevstupuje“, #1632), **chip stavu sentimentu** RISK ON / RISK OFF / NEUTRAL (klik = sparkline dnešního SentIndexu, MA5/MA10 a aktivní témata; tečka = nepotvrzená intradenní změna), **settle watch**, **chip gamma útesu** a vpravo **ukazatele pokrytí dat**, indikátor ● Live / ○ Offline a zvonek notifikací. |
| **Řádek timeframe** | **Intraday/Daily** a rozlišení **1m, 2m, 3m, 5m, 10m, 15m, 30m, 45m, 1h, 2h, 3h, 4h, 1d**. Intraday agreguje minutová data do zvolených košů (svíčky OHLC, objemy se sčítají); Daily zobrazí sloupec za každý uložený den (roste s historií, max 14 dní). |
| **Řádek přepínačů** | Dropdown **Dyn plocha** (Off / Dyn GEX / Dyn Charm / Dyn Vanna — modelované pole jako podklad heatmapy, kombinuje se s libovolným módem, kap. 18; **výchozí je Dyn GEX** (#837) — modelované gamma pole je hlavní přidaná hodnota nástroje, Off zvol, když chceš jen měřenou mapu). Dropdown **Vrstvy (n)** (v1.16, #1084) — multi-výběr vrstev v grafu: **GEX Levels** (flip/centroid/Max Pain + **OI zdi**, viz kap. 5), **GEX žebřík** (top významné striky jako barevné úrovně: zelené call nad cenou, červené put pod ní, s podílem na síle strany v cenovce; jen striky s dostatečnou dominancí), **Zdi** (call/put wall linie), **2. zeď** (druhá nejsilnější koncentrace strany, tečkovaně), **FA levels** (flow-adjusted flip/walls z odhadu OI: od v6 ranní OI + ρ·objem strany, do v6 + dnešní klasifikovaný tok — ukazuje stěhování zdí dřív, než to potvrdí zítřejší OI). Dropdown **Panely (n)** (v1.16, #1084) — multi-výběr spodních panelů v pořadí, jak se kreslí shora dolů: **Vol / Opt Vol / Δ Flow C/P / Evo OI / Cum Δ / Sentiment**; panel Sentiment má vlastní položku, nezávislou na checkboxu News. Závorka u obou dropdownů ukazuje počet zapnutých („žádný“ = nic). Checkboxy přímo v liště: **Sessions** (automatické markery světových seancí), **Vol + OI Δ**, **Projekce**, **News** (markery zpráv) s dropdownem **Významné/Vše** (výchozí Významné — stejná definice jako upozornění na zprávy, kap. 14), dropdown **Signály** (Off / NEWS / COMBINED — šipky Long/Short na ceně, kap. 11d). Co odškrtneš, zmizí — layout se přeskládá. |
| **Chipy stavu trhu** | **Settle watch** — segment „settle 22:00 · nad/pod X ±d b": klíčová úroveň dne (nejsilnější zeď dle dominance, silné mají přednost) a kolik bodů k ní zbývá; teze dne „uzavřeme nad X?" na jeden pohled. **Chip „odpadá X % gammy"** — kolik gammy dnešní expirací večer zmizí z trhu (běžný den ~15 %, před OPEX i přes 60 %); struktura, která dnes drží cenu, zítra nemusí existovat. **Chip ⌛ kalendáře expirací** (v1.20, #1189) — jen v kvartálním expiračním týdnu: „roll proběhl 10. 9. · expirace U6 pá 18. 9. 15:30", „OPEX týden", „kvartální expirace U6 dnes 15:30 (SOQ)", „po OPEXu — bez opční podpory"; tooltip vysvětluje, co fáze znamená. Stejné ⌛ jsou v ose grafu (jako TradingView) a v Briefingu je karta **Expirační týden**. **Chip ◌ „tenká mapa (n/3)"** (v1.21, #1245) — jen když pozicování, které by cenu tlumilo nebo pinovalo, právě chybí: aspoň dvě ze tří podmínek — *tenká gamma* (celkové GEX i gamma u ceny pod 25. percentilem posledních 20 seancí téhož symbolu; prahy jsou relativní, ES a NQ se liší o řády), *slabé zdi* (dominance obou < 25 %), *slitá mapa* (flip, obě zdi a max pain do 0,25 % ceny od sebe — referenční 21. 9. 2026 po kvartálním OPEX: vše na 7 650). Tooltip vypisuje ✓/✗/? per podmínku. Co z toho plyne: nic netlumí a nic nepinuje, pohyby jsou delší v obou směrech, zdi jen orientační, setupy od zdi a pin k Max Pain nedávají smysl, dokud se mapa neobnoví. Liší se od útesu gammy: útes říká, co po settle **odpadlo**, tenká mapa, co **teď zbylo** (a může nastat i mimo OPEX, po prudkém pohybu mimo pozicování). Fáze 1 jen ukazuje, nic se neblokuje. Od mechaniky v6 (#1657) se stav mapy počítá jen z živé ceny: bez ní (výpadek zdrojů, zavřený trh o víkendu a v denní pauze) je neznámý a chip chybí. **Chip „OI z předchozí publikace“** (#1952) — jen když archiv OI dne po publikačním okně CME (07:00 CT = 14:00 našeho času) nenese novou publikaci: OI aktivní expirace se proti předchozímu obchodnímu dni u podkladu (do 1 %) změnilo u méně než 15 % stran IBKR, nebo se uvnitř obálky IBKR nezměnilo vůbec (#1981; NQ 4. 12. 2026 dostalo novou publikaci jen na křídlech, u podkladu 0 z 96 stran), nebo se po publikaci neobnovila křídla z tastytrade mimo ni (#1611). GEX, flip, zdi, profil, OI zdi, Max Pain a P/C pak stojí na OI o den starším (ES 4. 12. 2026 celý den na OI z 2. 12., protože CME publikaci nevydalo). Tooltip říká, která část to je; seance se stálou obálkou IBKR se do kalibrace ρ nezapočítá. Když publikace dorazí později, chip zmizí s dalším čtením. |
| **Ukazatele pokrytí dat** | Tři drobné proužky **Greeks**, **OI** a **OHLC** s podílem „kolik z kolika". Zelený = úplné, žlutý = díra (část striků čeká na dopočet, nebo chybí svíčky), **ztlumený s pomlčkou = hodnotu teď nelze změřit** (typicky odpojené IBKR nebo pár vteřin po startu). Prvky **nemizí** — ukazatel, který zmizí, vypadá jako rozbité rozhraní, ne jako chybějící data. |
| **Přepínač OI** | **Měřené / FA odhad** — zdroj Open Interest pro heatmapu i profil (persistováno per symbol, default Měřené). FA odhad = ranní OI + ρ·objem strany za seanci (od mechaniky v6, ADR-0061; do v6 ranní OI + α·klasifikovaný čistý tok): k dispozici dřív než publikovaný archiv, ale je to odhad — při pochybnosti věř Měřeným. Od v6 FA OI jen přibývá: zavírání pozic nevidí, takže strike, kde se dnes zavírá, nadhodnotí. FA má i vlastní Dyn GEX plochu v dropdownu Dyn plocha a vlastní FA levels. **Minuta bez FA řad je v režimu FA mezera** (ADR-0057 bod 4, #1632): OI vrstvy, Dyn GEX podklad i GEX křivka pravého profilu tam nic nekreslí, poslední FA profil se přes ni nedrží a graf tiše nepřejde na měřené OI. Takovou minutu dělá od mechaniky v6 minuta bez měřeného objemu IBKR v řetězu, FA vypnutá do kalibrace (bez 5 platných dnů ρ) nebo řetěz po settle; díra ve sběru (minuta bez snímku) se kreslí stejně jako v měřeném režimu. Den úplně bez FA ukáže badge **„FA odhad · den bez FA“** — tak vypadá i sekundární expirace (FA píše jen aktivní řetěz) a ad-hoc pohled; měřené OI vrátí přepínač OI → Měřené. |
| **Lišta grafu** | **Mode** (7 metrik heatmapy), **Scale** (Linear/√/Log/Pow⅓), **Walls** (Off/Peak/Center/Smooth/Flip/Ridge vše/Ridge dominantní), Styl (Gradient/Blobs), Contours (Off/Major/All), **Cena** (Svíčky/Křivka) + **Viditelnost**, nástroje anotací + barva, **⧉ Rozsah** a **Preset…** (kap. 8b), tlačítko **✦ Čistý pohled** (níže), indikátor zdroje dat, tlačítko **⏮ Replay**. |

**✦ Čistý pohled (#238).** Jedno tlačítko v liště grafu pro rychlé event čtení
„kde je největší sázka" bez přepínání šesti checkboxů: zapne **Walls = Ridge
dominantní**, z GEX Levels nechá jen **Max Pain**, vypne Contours, Zdi, 2. zeď,
GEX žebřík, FA levels, Projekci, Sessions, News i Setupy a cenu přepne na
svíčky; Dyn plocha zůstává, jak ji máš. Před zapnutím si aplikace **uloží
snímek všech dotčených voleb** a druhé kliknutí je vrátí přesně — včetně
nevýchozích hodnot. Aktivní preset (tlačítko svítí) i snímek přežijí refresh
prohlížeče (ukládají se s ostatními volbami grafu), takže se k původnímu
nastavení vždycky dostaneš zpět.
| **Heatmapa** | Hlavní plocha — viz kapitola 5. |
| **Strike profil** | Pravý panel; **předěl mezi grafem a panelem jde táhnout** (kurzor ↔) — viz kapitola 7. |
| **Spodní panely** | Vol / Opt Vol / Δ Flow / Cum Δ — viz kapitola 8. |
| **Playback lišta** | Defaultně skrytá (aplikace jede vždy live) — zobrazí ji tlačítko **⏮ Replay**; viz kapitola 9. |
| **Stavová lišta** | Zdraví datové pipeline — viz kapitola 15. |

### Kalendářový selektor expirace (v1.12)

Kliknutí na expiraci v hlavičce otevře **měsíční kalendář** místo plochého
seznamu dat. **Proč z pohledu tradera:** expirace se čte polohou v týdnu —
pátek = týdenní (větší OI), třetí pátek = měsíční/kvartální (největší), poslední
obchodní den = EOM. Seznam `YYYYMMDD` tuhle informaci schovává; v kalendáři
vidíš na jeden pohled, **jak daleko je nejbližší „velká" expirace** a jestli
mezi dneškem a plánovaným držením pozice nějaká neodpadá.

**Jak to číst:**

- Dny s expirací jsou tlačítka s **barevným okrajem podle druhu** (legenda dole:
  denní / týdenní / EOM / měsíční / kvartální), dnešek má čárkovaný rámeček,
  vybraná expirace je vyplněná.
- Tooltip dne nese druh + **trading class** série (E4C, EW4, EW…, z OI archivu)
  a případný zdroj tastytrade; trading class vybrané expirace je vidět přímo
  v tlačítku selektoru („20260828 · EW4").
- Den, kde se obchoduje **víc sérií se stejnou expirací** (např. MES), má v rohu
  počet a po kliknutí nabídne druhý krok s jmenovitým výběrem — heatmapa
  zobrazuje řetěz celého dne (série se slévají do jednoho positioningu).
- Šipky ‹ › (nebo PgUp/PgDn) listují měsíci, šipkové klávesy posouvají fokus
  po expiracích, Enter vybírá, Esc zavírá.

**Výchozí expirace a víkend (v1.13).** Po otevření aplikace se vybere
**nejbližší expirace ≥ den seance** — ve všední den tedy dnešní 0DTE řetěz,
v neděli po otevření Globexu (17:00 CT) rovnou pondělní (#945; dřív se
o víkendu omylem vybírala nejvzdálenější expirace z řady tastytrade, pro
kterou se nic nesbírá, a graf spadl na demo data). Když pro vybranou
expiraci **není uložený ani jeden den** (sobota, neděle před otevřením,
svátek), otevře se **poslední seance, která data má** — typicky páteční
(#946). Doskok se vždy ohlásí bannerem nad grafem s oběma daty: *„Pro
2026-08-31 nejsou uložená data — zobrazena poslední seance 2026-08-28. Mimo
obchodní dny je to očekávané; ve všední den to znamená, že sběr neběžel."*
Banner svátek od výpadku sběru nerozlišuje, podle data poznáš sám, jestli
je to v pořádku; ruční volba expirace v selektoru banner zruší. Čerstvě přidaný
ticker bez dat zůstává u vybrané expirace s hláškou demo dat.

---

## 5. Heatmapa podrobně

Heatmapa zobrazuje matici **čas (osa X) × strike (osa Y)**. Každá buňka je jedna minuta jednoho striku; intenzita barvy odpovídá hodnotě zvolené metriky. **Teal/zelená = call strana, červená = put strana.**

**Rozlišení vzdálených expirací (ADR-0058).** Expirace do 5 kalendářních dnů, včetně 0DTE, se ukládají každou minutu. Vzdálenější expirace 6–30 dnů z tastytrade se ukládají jen každých 5 minut: heatmapa má u nich hodnotu po 5 minutách a profil k okamžiku bere poslední pětiminutový snímek, nejvýš 4 minuty starý. Do 1. 11. 2026 platila hranice 7 dnů, starší dny mají proto expirace 6–7 dnů po minutách.

### Ovládání myší (styl TradingView)

| Akce | Efekt |
|---|---|
| Kolečko nad plochou | Zoom obou os **ukotvený ke kurzoru** (bod pod myší zůstává na místě) |
| Kolečko nad pruhem osy | Zoom **jen dané osy** (levý okraj = osa strikes, spodní okraj = osa času) |
| Tažení za pruh osy Y (levý okraj) | Roztahování/stahování cenové osy — zvětší/zmenší svíčky svisle |
| Tažení / kolečko na **pravém panelu** (profil) | **Ovládá stejnou cenovou osu Y** jako levý okraj — táhni svisle nebo kolečkuj přímo nad profilem (kurzor ↕) |
| Tažení za pruh osy X (spodní okraj) | Roztahování/stahování časové osy — zvětší/zmenší svíčky vodorovně (kotva u pravého okraje: poslední svíčka drží pozici) |
| Tažení v ploše | Posun (pan) |
| **Dvojklik** nebo tlačítko **⟲** (pravý horní roh) | **Reset zobrazení** na výchozí pohled |
| Pohyb myší | Crosshair — svislá linka snapnutá na svíčku, vodorovná sleduje kurzor; synchronizovaný se strike profilem i spodními panely + tooltip buňky (minuta, strike, hodnoty call/put) |

Crosshair navíc ukazuje **osové štítky jako TradingView**: dole na ose X **datum + čas** pod svislou linkou, vpravo na ose Y **cenu** na úrovni kurzoru. Cena je zaokrouhlená na **minimální tick instrumentu** (ES/NQ = 0,25) — mezi 7530,00 a 7530,25 tedy nic není. Crosshair **zůstává viditelný i mimo svíce** — když posuneš graf a jedeš myší přes prázdnou/budoucí plochu, nezmizí.

**Pohled se nesmýká sám.** Graf se automaticky napasuje (fit na cenové pásmo + ukotvení historie) **jen při změně datasetu** — jiný symbol, expirace, timeframe nebo den. Resize pravého panelu, živý přírůstek minut ani úprava os **tvůj pan/zoom nepřepíšou**. Kdykoli se vrátíš na napasovaný pohled dvojklikem nebo tlačítkem ⟲.

Spodní panely (Vol / Opt Vol / Cum Δ) **sledují časovou osu heatmapy** — při posunu či zoomu osy X se roztahují synchronně.

### Mode — devět metrik heatmapy

Select **Mode** přepíná, co buňky zobrazují (přepočet je okamžitý, bez čekání na server; dostupné nad živými/replay daty):

| Mode | Co ukazuje |
|---|---|
| **OI** | Open interest per strike (výchozí). Dokud ranní OI nedorazí, automaticky se použije volume. |
| **Vol OTM** | Volume jen OTM opcí (call nad spotem, put pod spotem) — čerstvá spekulace/zajištění |
| **Vol ITM** | Volume ITM opcí |
| **Vol ±** | Rozdíl call − put volume (zeleno-červená divergenční mapa) |
| **OI+OTM** | Vážená kombinace OI (60 %) a OTM volume (40 %) — „kde sedí i kde se dnes hraje" |
| **OI−ITM** | OI očištěné o ITM volume |
| **OI±All** | Rozdíl call − put OI (divergenční) |
| **VEX** | Vega Exposure = vega × OI per strana — kolik $ přecenění drží dealeři na striku při změně IV o 1 bod. Strikes s velkou VEX = „volatility walls": při skoku IV (zprávy, FOMC) se tam nejvíc přehedgovává. Před událostmi relevantnější než OI mapa. |
| **VEX ±** | Rozdíl call − put VEX (divergenční zobrazení vega rizika) |


Select **Scale** mění škálu hodnot: **Linear**, **√** (zvýrazní slabší), **Log**, **Pow⅓**. Znaménko se zachovává.

**Nápověda při dominanci jedné strany (v1.12).** Když na Linear jedna strana převyšuje druhou víc než 5 : 1 (na 0DTE běžná situace), slabší struktura splyne do tmy — vypadá to, že pod cenou „nic není", přitom tam koncentrace jsou, jen je přebila normalizace. Vedle Scale se pak objeví hint „cally dominují 12 : 1 — zkus √ nebo Log": klik přepne škálu a slabší strana se vynoří, **aniž by se s daty cokoli dělalo**. Škála se nikdy nepřepíná sama (je to tvoje volba) a hint jde křížkem trvale zavřít.

**Sytost projekce klesá se vzdáleností (v1.12).** Projekční zóna (kap. 18, ADR-0006) je spočítaná ze zmrazeného „teď" — pár košů dopředu je solidní odhad, konec horizontu spíš náčrt. Dřív měla celá projekce jednu sníženou sytost; teď sytost od předělu Today lineárně klesá, takže míra blednutí přímo říká, jak moc modelu věřit. Na denní ose je to nejdůležitější — rozdíl mezi „zítra" a „za měsíc" je zásadní.

### Walls — detekce zdí

Select **Walls** kreslí bílé čárkované linie počítané z právě zobrazené vrstvy:

- **Peak** — strike s maximem metriky per minuta (call i put strana)
- **Center** — vážené těžiště per minuta
- **Smooth** — vyhlazený Peak (EMA 15 minut)
- **Flip** — kopie zero-gamma řady
- **Ridge vše** — souběžné hřebeny koncentrací (víc zdí najednou, s filtrem šumu)
- **Ridge dominantní** (#238) — jediný nejsilnější hřeben dne

**Ridge vše vs. Ridge dominantní.** „Vše" kreslí každý lokální hřeben s
prominencí aspoň 10 % maxima — v hustém 0DTE dni to bývá i dvacet souběžných
čárkovaných čar, které sice nesou informaci, ale při rychlém čtení splývají.
„Dominantní" z nich vybere jeden: hřeben s **největší kumulovanou hodnotou
přes den** (síla × doba trvání — dlouhý pás se střední koncentrací poráží
krátký špičkový záblesk; při shodě vyhrává hřeben blíž aktuální ceně). Je to
odpověď na otázku „kde sedí největší sázka", bez šumu; když chceš vidět i
vedlejší koncentrace, přepni zpět na Vše. Dřív uložená volba Ridge se po
aktualizaci chová jako Ridge vše.

### Styl vykreslení

- **Gradient** — hladké bilineární přechody (výchozí)
- **Blobs** — gaussovské „bubliny“ kolem koncentrací; zvýrazní ohniska positioningu

### Contours (izolinie)

![Dyn GEX s konturami Major + Flip (NQ, 22. 9. 2026)](img/graf-kontury-dyngex.png)

Bílé přerušované vrstevnice nad vyhlazeným polem. Prahy jsou **procenta síly
z 99. percentilu pole, zvlášť za kladnou a zápornou stranu** — na každé straně
tedy vždy uvidíš dvě čáry bez ohledu na to, jak silný den je:
- **Off** — vypnuto
- **Major** — úrovně 65 % a 95 % — jen jádra koncentrací
- **All** — úrovně 40 % a 70 % — širší obrys struktury
- **Flip** (v1.18, #1174) — **kontura flipu v čase**: jediná silnější
  čárkovaná bílá čára tam, kde zobrazené pole **mění znaménko** (z tlumení
  do zesilování) — přes celou osu včetně projekce do zbytku dne. Je to
  nulová izolinie **modelu** (Dyn GEX pole), tedy něco jiného než žlutá
  **Gamma Flip** linie z vrstev, která je změřený flip aktuálního řetězu
  per minuta; kde se ty dvě rozcházejí, model a měření nesouhlasí.
- **Major + Flip / All + Flip** — obojí naráz

**Major a All nejsou „důležité vs. všechny" úrovně — je to jen posun obou
prahů.** Major kreslí užší obrys kolem nejsilnějších jader, All zachytí i
střední zóny. Počet čar je v obou případech stejný (dvě na stranu).

**Nad čím se kontury počítají:** vždy nad **právě zobrazeným polem**, ne nad
vlastním datovým zdrojem. Se zapnutou Dyn plochou obrysují modelované pole,
jinak měřený grid podle zvoleného Mode. Proto sedí na barvy — používají týž
jmenovatel (p99) jako barevná škála.

**Jak číst:**

| Kde je cena | Co to znamená |
|---|---|
| **nad oběma** čarami | uvnitř tlumící zóny — výkyvy se zaplácnou |
| **mezi čarami** | přechodové pásmo, tlumení slábne |
| **pod oběma** | mimo zónu — pohyb se rozjede snáz |

Vzdálenost obou čar nese informaci: **čím blíž jsou u sebe, tím ostřejší je
přechod** mezi „drží" a „pustilo" (podrobné čtení v kap. 18). Kontury jsou
**doplněk ke zdem, ne samostatný signál**: zdi říkají *kde* je hranice,
kontury *jak ostrá* je.

> **Pozor na záměnu:** kontury i **Walls módy** kreslí stejným stylem (bílá
> čárkovaná). Rozeznáš je podle tvaru — kontury jsou uzavřené křivky kolem
> koncentrací, walls jsou linie vedené zleva doprava.

### Linie v heatmapě (overlaye)

| Linie | Barva | Zapíná |
|---|---|---|
| **Flip (zero-gamma)** | žlutá | GEX Levels |
| **Centroid (HVL)** | fialová | GEX Levels |
| **Max Pain** | magenta | GEX Levels (počítá se z OI) |
| **Call wall** | zelená | Zdi |
| **Put wall** | červená | Zdi |
| **2. zeď** | zelená/červená tečkovaná (bez cenovky) | 2. zeď |
| **OI zeď (call / put)** | jemně tečkovaná, studenější teal/růžová, v cenovce podíl na OI strany | GEX Levels (v1.13, níže) |
| **FA levels** | vlastní odstíny s prefixem FA | FA levels |
| **Walls módy** | bílé čárkované | select Walls |
| **Sessions markery** | šedé svislé (Tokio, Londýn, US Open…) | Sessions |
| **News markery** | svislé značky u spodní hrany + glyf kategorie | News |
| **Šipky signálů** | ▲ teal / ▼ červená na cenové křivce | Signály |
| **Cenová vrstva** | zelená/červená | vždy (viz kap. 6) |

Každá úroveň se navíc promítá jako **horizontální čárkovaná linka přes celou šířku s barevnou cenovkou** u levého okraje (poslední známá hodnota) — na první pohled vidíš, kde úrovně právě leží. Vpravo na ose je **štítek aktuální ceny**; v pravém dolním rohu **timestamp** posledních dat.

**Stohování cenovek (#238).** Když dvě pojmenované úrovně padnou na tentýž
strike (typicky Max Pain = call zeď na 0DTE), jejich cenovky by se překreslily
a jedna by nešla číst. Kolidující štítky se proto řadí **pod sebe** jako
popisky seancí — výš položená úroveň má štítek výš, každý další se odsune jen
o nejmenší nutný kus, nekolidující štítky zůstávají u své čáry. Sloupec u
levého okraje a štítek Max Pain vpravo se stohují každý zvlášť.

### OI zdi — jiná veličina než gamma zdi (v1.13, #851)

![OI zdi pod GEX Levels — put zeď 29000 s podílem 32 % na OI své strany, druhá 28950 · 19 %](img/oi-zdi.png)

**Call/put zeď** je maximum gamma profilu — kde dealeři hedgují **právě teď**
a působí okamžitě přes tok. **OI zeď** je strike s největším **otevřeným
zájmem** na své straně (call nad spotem, put pod ním) — magnet k expiraci
a místo, kde se pozice zavírají. Gamma profil se počítá jen nad obálkou IBKR
(±200 b, strop market data linek), kdežto denní OI z tastytrade pokrývá celý
řetěz — masa OTM putů tak často leží **mimo dosah gamma zdí** a trader, který
podle zdi umisťuje stop, o ní jinak neví.

- **Nic se nedopočítává**: žádná IV ani gamma z extrapolace — bez OI se
  hladina prostě nekreslí. Proto se OI zdi nemíchají mezi gamma zdi.
- **Cenovka nese i podíl outright objemu** (v1.14, #1007): `· 74 % outright` říká,
  kolik dnešního objemu na striku zdi vytiskly outright obchody se stranou od
  burzy; zbytek je strukturovaný objem (nohy spreadů, bloky). Hypotéza: zeď
  z outright drží dealer jako plnou pozici, zeď ze spreadů má gammu částečně
  vykompenzovanou. **Měření 8. 10. 2026 je neprůkazné** (v1.31, #1019): zdi
  s outright ≥ 40 % drží bodově o 5–10 p. b. líp, ale na 13 seancích to nejde
  odlišit od náhody; přeměření po ≥ 40 seancích. Do té doby jen informace —
  kreslení zdi, setupy ani upozornění to nemění. Stejné číslo má i GEX žebřík.
- **Cenovka nese podíl na OI své strany**: nízké procento = plochý profil,
  „zeď" je jen nejvyšší z mnoha srovnatelných striků. **Slabé zdi (pod 20 %)
  se nekreslí vůbec** — práh leží v mezeře naměřeného rozdělení (hodnoty se
  drží kolem 11–15 %, pak skočí na 22–36 %).
- **Silná zeď mimo výřez** (naměřeno: call OI zeď 690 b nad spotem, put
  1 700 b pod ním) se ukáže jako **značka na horním/spodním okraji** se
  směrem, hodnotou a vzdáleností od kraje rozsahu — hladina, kterou nikdo
  nevidí, je k ničemu.
- **Jak číst:** shoda OI zdi s call/put zdí je silná úroveň; když se
  rozejdou, gamma zeď působí teď, OI zeď až k expiraci. Velké put OI pod
  trhem je místo, kde se pád má o co opřít, i bez gamma zdi — reakce ale
  nebývá tak okamžitá, protože to samo o sobě není hedging. Rozdíl obou
  veličin vysvětluje i **Legenda** v sidebaru.

### News markery — zprávy přímo v grafu

Se zapnutým **News** se na časové ose kreslí značky zpráv a makro událostí (krátký tick těsně nad pásem popisků seancí u spodní hrany + glyf kategorie nad ním: 🏛 Fed, 📊 inflace, 👷 trh práce…; od v1.13 mají pevnou výšku v pixelech a nerostou s výškou grafu — dřív zabíraly spodní třetinu plochy, #980; klik na marker trefí jen tenhle spodní pás, výš patří klik heatmapě):

**Všechny zprávy zobrazeného dne** (v1.21, #1290): graf načítá zprávy po seancích — celý
obchodní den (17:00–17:00 CT) jedním dotazem, bez stropu počtu. Dřív bral posledních 100
zpráv, což při toku ~150 zpráv za hodinu pokrylo jen ~30–40 minut, a markery starších
zpráv během dne mizely. Nové zprávy dorazí živě (do ~2 s), každou minutu se navíc dotáhne
úsek od posledního úspěšného dotažení s 30min rezervou (klasifikace, výsledek makra, výpadek
API). Celý den se načte znovu po výpadku spojení a také po **vypnutí a zapnutí** vrstvy
News, návratu z Daily nebo z prohlížení jiného dne — během pauzy graf zprávy neodebíral
a díra by jinak zůstala do obnovení stránky. Když se zprávy nepodaří načíst, nad grafem se
ukáže hláška **s dnem, který chybí** — prázdný pás markerů pak neznamená den bez zpráv;
hláška zmizí, jakmile se ten den načte (další pokus do minuty). Zprávy víkendu (pátek 17:00 – neděle 17:00 CT) na ose žádné seance neleží; najdeš
je v záložce News a v upozornění před otevřením.

**Tiskové zprávy Alpaca bez značky** (#2093): od 21. 10. 2026 posílá Alpaca místo zpráv Benzinga
tiskové zprávy firem (fiscal.ai, globenewswire…) se zpožděním hodin a bez času zveřejnění.
Značka by stála v čase doručení, ne zveřejnění, a reakce trhu pod ní by s tou zprávou neměla
nic společného. Proto se v grafu nekreslí ani zpětně. Od nasazení #2093 se už neukládají.
Starší kusy najdeš dál v záložce News. Zprávy Benzinga s odkazem na benzinga.com se kreslí
jako dřív.

- **Barva = změřený dopad**: teal kladný sentiment, červená záporný, šedá neutrální/nezměřený. **Jas a tloušťka = důležitost** — okrajová zpráva nekřičí jako FOMC.
- Víc zpráv v témže sloupci grafu (minuta na 1m, pět minut na 5m…) = **jeden marker s počtem** (cluster). Zpráva padne do sloupce **podle času**: 13:02 na 5m do sloupce 13:00 (v1.21 — dřív se na 5m a delších timeframech zprávy mimo hranici sloupce nekreslily vůbec). Zprávy z **denní pauzy CME** (16–17 CT, v Praze 23–24) vlastní sloupec nemají a přimknou se k poslednímu sloupci před pauzou.
- **Oddálený celý den** (v1.21): s filtrem Vše je za seanci 1 000–1 250 markerů. Pod ~4 px na sloupec se kreslí jen čárky, glyf dostanou jen významné zprávy (bez počtu) a glyfy se nepřekrývají — přednost má důležitější zpráva; po přiblížení se glyfy i počty vrátí. Kreslí se jen markery ve výřezu. Klik trefí to, co je **nakreslené**: nejdřív glyf (v jeho šíři přednost důležitější zprávě), jinak nejbližší čárku — ne sousední drobnou zprávu se skrytým glyfem.
- **Nadcházející plánované eventy** (CPI ve 14:30…) se kreslí **dutě čárkovaně do projekční zóny** vpravo od živé hrany — vidíš je dřív, než přijdou. Dutý je jen **plánovaný** event z kalendáře; čerstvý titulek je vždy plný marker na živé hraně, i když dorazil pár vteřin po posledním tiku.
- **Klik na marker otevře dialog** se zprávami daného sloupce: čas, kategorie, důležitost (! až !!!), titulek, případný souhrn a **očekávaný dopad na trh — Long ▲ / Short ▼ / Neutrální** (u klasifikovaných zpráv podle směru, jinak podle znaménka skóre; stejná logika, jakou se barví marker). U makro událostí navíc **očekávání / minule / výsledek**, u nadcházejících odpočet. **Nejvýznamnější zpráva je nahoře** (v1.22, #1305): nejdřív kalendář s dopadem High, pak kalendář Medium (a rozhodnutí ECB, BoE, BoJ), pak zprávy s důležitostí 3 a 2; pod nimi nevýznamné zprávy podle důležitosti; uvnitř každého stupně podle času. Cluster nad 6 zpráv (na 60m i ~200) nevýznamné **sbalí** pod tlačítko „+N nevýznamných zpráv" — rozbalíš je jedním klikem. Zavření: ×, Esc, nebo klik mimo.
- **Verdikt vydané makro události (v1.12):** jakmile dorazí výsledek, dialog pod čísly ukáže **„nižší/vyšší než očekávání (±X σ)"** a při překvapení ≥ 0,5 σ i **směr → risk-on ▲ / risk-off ▼**. **Proč z pohledu tradera:** holé „2,7 vs 2,9" musíš v hlavě přepočítat přes polaritu řady (nižší CPI = dobrá zpráva, nižší payrolls = špatná) — přesně v minutách, kdy sleduješ reakci spotu; verdikt to udělá za tebe včetně velikosti překvapení v σ řady (−1,4 σ je jiná káva než −0,5 σ). **Jak číst:** šipka je odhad z konvence řady, ne signál — tooltip připomíná, že polarita je režimově závislá (v období „good news is bad news" se obrací); pod 0,5 σ se směr neukazuje vůbec, protože překvapení na úrovni šumu žádný směr nenese. Výsledek u high-impact událostí dorazí do ~1–2 minut od vydání (burst dotahování).
- Dropdown **Významné / Vše** vedle checkboxu News (v1.22, #1305): **výchozí je Významné** — v grafu jsou jen zprávy, které splní **stejnou definici jako upozornění na reakci trhu** (viz „Co je významná zpráva“ v kap. 14): kalendář USD High/Medium a rozhodnutí ECB, BoE a BoJ, zprávy s důležitostí 2 a 3 kromě výsledků firem. Za den je to asi 50 markerů místo 1 000–1 250 při „Vše“. Definici počítá server a graf ji jen přebírá, takže graf a upozornění se nerozejdou. Volba „Vše“ zůstává a pamatuje se; kdo měl dřív uložené „Vše“, uvidí po aktualizaci jednou výchozí „Významné“.
- **Proklik ze zvonečku** ukáže v grafu i zprávy upozornění, které podle dnešní definice významné nejsou (upozornění z doby před zpřesněním klasifikace) — marker se objeví i s filtrem Významné a graf se na něj posune.
- **Markery historických dnů** (v1.21): při posunu do minulosti (kap. Historie přes hranici dne) se zprávy dotáhnou i pro starší seance. V jejich dialogu je u času i **datum** a akce ⧉ +15/+60 min a pre/post chybí — okno umí jen osa zobrazeného dne.

### Stale buňky

Pokud se některý strike nepodařilo obnovit (výpadek dat), jeho buňky jsou **vyšedlé s nižší sytostí** — poznáš tak stará data od živých. Souhrn běží ve stavové liště (`Repair: retrying N…`).

Když engine stál (spánek počítače, na kterém běží), je **první minuta po probuzení prázdný sloupec** i v čarách zdí, flipu a GEX a další minuta už nese čerstvé kotace celého řetězu (#1784). Dřív v ní byly kotace z doby před spánkem, vydávané za čerstvé (6. 11. ES v 15:11 kotace z 08:55).

---

## 6. Cenová vrstva — křivka a svíčky

V liště grafu volbou **Cena**:

- **Svíčky** (výchozí) — plnohodnotné OHLC svíčky (knot high–low, tělo open–close) v rozlišení zvoleného timeframe.
- **Křivka** — spojitá linie zbarvená podle směru ticku (zelená nahoru, červená dolů).

Graf se při načtení **automaticky napasuje na cenové pásmo dne** (svíčky vyplní výšku); okolní zóny heatmapy dosáhneš tažením/kolečkem za osu Y, reset vrací napasovaný pohled. Po startu s **málem dat** (ráno) mají svíčky **fixní šířku** ukotvenou k pravému okraji — neroztahují se přes celý graf jako dřív.

Posuvníkem **Viditelnost** (10–100 %) cenovou vrstvu zeslabíš, aby nepřebíjela heatmapu pod ní — užitečné hlavně u svíček. **Štítek aktuální ceny zůstává vždy plně viditelný.**

### Historie přes hranici dne — cena a zprávy (v1.13, #788; zprávy v1.21, #1290)

Bary podkladu se drží navždy (ES i NQ od července 2024), takže graf nekončí
začátkem dnešní seance: **doscrolluj doleva** a starší seance se dotáhnou
samy, den po dni, až na začátek archivu. Platí přitom:

- **Cena a zprávy.** Heatmapa, profil ani spodní panely se pro minulé dny
  nestaví — positioning každého dne stojí na jiném 0DTE řetězu a míchat ho
  do dnešní osy by lhalo. **Markery zpráv** se pro minulé dny kreslí
  (v1.21, #1290), dotahují se po dnech spolu s cenou. Historie je
  **ztlumená** a na hranici dneška je popisek „← historie (cena a zprávy)";
  mezi dny jsou předěly s datem.
- **Kotva na dnešku:** dotažení staršího dne s pohledem nepohne ani o pixel.
  Dny stojí zády k sobě po obchodních minutách — víkend ani pauza CME
  nevyrábí mezeru.
- **Křivka nespojuje hranici dnů** — přes roll kontraktu by spojnice tvrdila
  falešnou kontinuitu (ADR-0028). Osa X nese časy i pro historii a crosshair
  ukazuje datum **toho** dne, ne dnešní.
- Cena před týdnem klidně leží mimo dnešní obálku ±200 b — historie se
  kreslí i mimo pásmo strikes, dnešní vrstvy se dál klampují k pásmu.

### Rekonstruované minuty po pozdním startu (v1.13, #617)

![Banner rekonstrukce nad grafem — 119 doplněných minut z dxFeed, zavíratelný křížkem](img/banner-rekonstrukce.png)

Když engine naběhne až po otevření seance (restart PC, TWS spuštěná pozdě),
chybějící minuty barů podkladu se **doplní z dxFeed** (tastytrade) — jedno
krátké spojení mimo živou datovou cestu, měřené minuty se nikdy nepřepisují.
Doplněný úsek ale **není měření** a nesmí splynout s naměřeným klidem, proto
nad grafem svítí banner: *„Rekonstruováno 14 min z dxFeed (12:03–12:16) —
cena a objem doplněné po pozdním startu, CumΔ za ten úsek chybí."* Ta poslední
věta je podstatná: svíčka nese OHLCV, ne printy s agresorem, takže **tok se
rekonstruovat nedá** (stejný princip jako šrafované chybějící OI). Opční vrstva
(Greeks, snapshoty) se zpětně nedoplňuje vůbec — IBKR ji historicky nedá
(ADR-0024). Banner jde zavřít křížkem a zůstane zavřený i po obnovení stránky;
znovu se ukáže jen při **jiné** množině rekonstruovaných minut (další
backfill, jiný den nebo symbol, #977).

### Svíčky z tastytrade za výpadku IBKR (#1772)

Když přestanou chodit real-time bary z TWS (výpadek spojení, mrtvé farmy), engine
nečeká: bar každé minuty sestaví z tisků front future, které tastytrade posílá
(záložní zdroj). Stejný bar dostane graf, detektor setupů i paper, takže setupy
vznikají dál bez zpoždění (bar minuty je hotový 10 s po jejím konci). Minuta,
kterou tastytrade nedoloží celou (spojení začalo nebo spadlo uprostřed minuty),
zůstane mezerou — neúplná svíčka by lhala. Měření 23. 11. 2026: high a low
shodné s IBKR vždy, open a close nejvýš o tik u ES a o 2 body u NQ (tisk na
hranici minut), objem ±0,2 %.

Totéž platí pro IBKR (#1876): minutu, kterou real-time bary nepokryjí celou
(první minuta po obnovení spojení, poslední před výpadkem), graf od IBKR
nedostane. Svíčku pak dodá tastytrade, a když ani ta minutu nemá celou, zůstane
mezerou. Dřív taková minuta nesla jen část objemu (24. 11. 05:27 UTC ES 17 místo ~60).

Upozornění „Real-time bary … nechodí“ v tu chvíli řekne, že **bar minuty dodává
tastytrade**, a nad grafem se ukáže banner *„Z tastytrade N min (od–do) …“*.
Zavírá se křížkem stejně jako banner rekonstrukce. CumΔ a opční vrstva z IBKR
za výpadek dál chybí (mezera, ne vymyšlená čísla).

Setupy pod mechanikou v6 nepotvrdí okno, ve kterém chybí minuta (výpadek
obou zdrojů): rozdíl CumΔ přes takovou díru by nebyl úplný (W1).

![Svíčkový režim](img/svicky.png)

---

## 7. Strike profil (pravý panel)

Horizontální skládané pruhy pro každý strike, **na stejné výškové ose jako heatmapa** — strike v profilu je vždy na stejné úrovni obrazovky jako v grafu a při zoomu/posunu osy Y se hýbou synchronně:

- **Call doprava (teal), put doleva (červená)** od symetrické osy; popisky **Put/Call** nahoře
- Každý pruh má dvě složky odlišené sytostí: **Vol** (sytá) a **OI Δ** (světlejší)
- U konce pruhů jsou **číselné hodnoty** (Δ-vážené kontrakty) — na každém k-tém řádku, ať se nepřekrývají. Pruhy končí kousek před okrajem, takže nepřetékají mimo panel.
- Dole **osa množství** (Δ-vážené kontrakty, formát „5k") — vidíš, jak velké zdi reálně jsou; měřítko reaguje na zoom
- **Šedá přerušovaná linka** = aktuální cena (spot)
- Tlačítko **GEX** = křivka modelovaného **Dyn GEX profilu** (zelená doprava = dealeři tlumí, červená doleva = zesilují); **žlutá přerušovaná linka** = **dynamický flip** (průchod křivky nulou). Detaily čtení: kapitola 18.
- Pod hlavičkou panelu běží readout **Vol leadeři** — top 3 strany (strike × C/P) podle opčního volume vybrané expirace, např. „7450P 4,1k · 7500P 2,9k". Sleduje playback i Σ souhrn; na zítřejší expiraci před eventem ukazuje, kde se trh zajišťuje (viz alert Vol koncentrace).
- Tlačítko **Rel / Abs** přepíná měřítko: **Rel** = normalizace na největší pruh ve výřezu (výchozí), **Abs** = zaokrouhlený „hezký" strop (kulaté hodnoty na ose, stabilnější délky pruhů mezi snímky)
- Tlačítka **1× / 2× / 4×** zvětšují měřítko pruhů
- Tlačítko **Kontrakty / Prémie $** (v1.17, #1126) přepíná jednotku pruhů, čísel, osy i Vol leaderů. **Kontrakty** = Δ-vážené počty (výchozí). **Prémie $** = `volume × mid × multiplikátor` per strana a strike (OI složka = OI × týž mid) — říká, **kam tekly peníze, ne kolik kontraktů**: 1 000 kontraktů levných křídel za pár dolarů nepřebije 100 ATM kontraktů za násobně víc. Stejná definice jako jednotka Prémie $ v panelu PUT / CALL: mid (bid+ask)/2 je k zobrazené minutě, u objemu tedy aproximace (neváží cenu v okamžiku obchodu). Strana se zmrzlou kotací nebo bez midu má pruh nulový (tooltip řádku ukáže „— (bez midu)“); je-li takových kontraktů přes 30 %, hlavička nese štítek **bez midu N %**. Bez jediného použitelného midu (Σ souhrn přes expirace, replay bez kotací, načítání) profil spadne zpět na kontrakty a řekne to štítkem **Prémie nedostupné → kontrakty**. Když aplikace nezná multiplikátor kontraktu (API ho vrací se seznamem expirací, #1400), profil zůstane v kontraktech se štítkem **Multiplikátor neznámý → kontrakty**. Dvoutónový rozklad outright/struktura (níže) platí v obou jednotkách; v diferenčním módu B−A (kap. 8b) zůstává rozdíl v kontraktech. Volba se pamatuje.
- Tlačítko **Σ** = souhrn přes všechny sbírané expirace tohoto instrumentu (pondělní + úterní řetěz…). Hlavička se změní na „Σ expirací"; heatmapa zůstává u zvolené expirace. Celkový positioning bez přepínání.
- **ⓘ v hlavičce** (v1.18, #1126) = **Metodika**: najetím odpověď na nejčastější otázku „odkud ta čísla jsou" — OI z ranního archivu CME přes IBKR (jednou denně, přes den se nemění; striky mimo obálku IBKR nesou denní OI z tastytrade), FA odhad `OI_est = ranní OI + ρ·objem strany` (do v6 `+ α·klasifikovaný tok`) jako model, Vol a OI Δ jako Δ-vážené složky (proto „kontrakty" ≠ hrubé počty), Prémie $ = objem × mid × multiplikátor. Kliknutí otevře tento manuál.
- Najetí myší na řádek zvýrazní strike v celé aplikaci (crosshair) a dole zobrazí **tooltip**: OI call/put, Vol call/put, **ΔOI vs. včera C/P** (kde přes noc přibyly/ubyly pozice; jen per expirace, v Σ režimu se neukazuje), vzdálenost od spotu
- **Šířku panelu změníš tažením předělu** mezi grafem a panelem (kurzor ↔). Panel jde roztáhnout hodně doleva (až ~360 px zbyde na graf), aby byla vidět celá délka pruhu i s číslem.
- **Profilem ovládáš i cenovou osu Y grafu** — tažení svisle nebo kolečko nad profilem stlačuje/roztahuje ceny stejně jako levý okraj heatmapy (kurzor ↕).

- **Šrafovaná půlka řádku** = OI pro tenhle strike **chybí** (IBKR ho nedodalo) — něco jiného než změřená nula, která zůstává prázdná. Šrafura říká „nevíme", prázdno říká „nula".
- **Štítek „Vol nedostupný“ v hlavičce** (v1.16, #1067) = objem této minuty není k dispozici: opční řetěz běží z tastytrade fallbacku (kap. 17), který denní objem v sémantice IBKR nedodává. Pruhy a čísla ukazují jen složku OI Δ, tooltip řádku má u Vol pomlčky a Vol leadeři se nevedou. Není to pokles objemu — objem se vrátí s návratem řetězu na IBKR.

Čteš z něj na první pohled, **kde sedí dominantní call a put koncentrace** — typicky walls.

### Outright vs. strukturovaný objem v profilu (v1.14, #1007)

Objemová část sloupce v profilu **Vol + OI Δ** má dva tóny téže barvy strany:

- **plná sytost = outright objem** — obchody, které vytiskly trade se stranou
  agresora od burzy (dxFeed TimeAndSale),
- **tlumený tón = strukturovaný a dohodnutý objem** — nohy spreadů (vertikály,
  condory, rolly) a blokové obchody. CME je jako obchod nevysílá, do objemu
  kontraktu ale patří; rozdíl je tedy účetní, ne odhad.

Není to šrafování — to patří výhradně chybějícímu OI. Když rozdělení chybí
(starší den bez řady tisků, výpadek tastytrade), sloupec se nedělí a tooltip
řekne proč. Tooltip jinak ukáže `C: 77 outright (39 %) · 122 struktura | P: …`.

**Jak číst:**

- **Důvěra v Cum Δ na striku.** Cum Δ z tisků popisuje jen outright; u striku,
  kde 60 % objemu nikdy nevytisklo trade, vypovídá o menšině dění.
- **Kvalita zdi — zatím hypotéza.** Zeď z outright objemu by měl dealer držet
  jako plnou pozici, zeď ze spreadů má gammu částečně vykompenzovanou druhou
  nohou — stejné OI, slabší tlak. Měření 8. 10. 2026 (v1.31, #1019) rozdíl
  v chování ceny neprokázalo ani nevyvrátilo (bodově +5 až +10 p. b. pro outright
  zdi, neprůkazně); proto totéž číslo nese cenovka OI zdí a žebříku jen jako
  informace.
- **Záměr na 0DTE.** Rostoucí strukturovaný objem kolem úrovně = sázka na
  rozsah; prudce rostoucí outright nad cenou = pokus o průraz.

Poctivé omezení: rozdíl obsahuje i blokové obchody, které směrové být mohou.
Čti to jako „strukturovaný a dohodnutý objem", ne čistě „spready".

### PUT / CALL panel (pod profilem)

Poměr obou stran vybrané expirace ve třech jednotkách (dropdown): **Kontrakty**
(kusy), **Prémie $** (kolik peněz za pozice někdo zaplatil — mid × kontrakty ×
multiplikátor; OTM křídla s tisíci levných kusů nepřebijí ATM pozici za násobně
víc) a **Notional $** (nominál podkladu). Základ volíš druhým dropdownem:
Vol + OI / Vol / OI. Červený-zelený pruh ukazuje poměr, čísla PUT/CALL a P/C.
Zmrzlé kotace se do prémií nepočítají — při >30 % chybějících midů panel
zašedne s vysvětlením, aby prémie nelhala.

Třetí dropdown volí **rozsah striků**: **Jen OTM** (výchozí — call se počítá
jen nad spotem, put pod ním; ITM prémie je z velké části vnitřní hodnota, ne
sázka na směr, a umí poměr úplně zkreslit), **Vše**, nebo **Čas. hodnota**
(mid − intrinsic; má efekt jen u Prémie $). Bez známého spotu obě volby
poctivě padají na Vše. Popiska pod pruhem vždy říká, z čeho číslo vzniká.
S aktivním časovým oknem (kap. 8b) panel přepne na **okenní režim** — počítá
jen to, co se zobchodovalo v okně.

> **Kontrakty vs. Prémie $: proč se liší rozsah dat.** Řetěz sahá dál, než kam
> dosáhne měření. Striky mimo obálku IBKR nese **denní OI z tastytrade** — u nich
> známe otevřený zájem, ale ne kotace, takže **do Kontraktů vstupují, do Prémií
> ne** (bez midu nejde spočítat, kolik peněz v nich leží). Proto může Prémie $
> ukazovat výrazně jiný poměr než Kontrakty a být zašedlá: to není chyba, ale
> přiznání, že peněžní pohled má užší záběr. **Pro čtení celkového pozicování
> používej Kontrakty**, prémie ber jako pohled na to, kde se reálně obchoduje.

> **OI, Vol, nebo Vol + OI?** Každý základ odpovídá na jinou otázku.
> **OI** = co leží v knize z minula (pozicování). **Vol** = co se obchoduje dnes
> (čerstvý tok). **Vol + OI** obojí sčítá, což je pohodlné, ale míchá dvě
> veličiny dohromady. Zajímavý je hlavně _rozdíl_ mezi nimi: když je Vol
> výrazně nižší než OI (např. 0,37 proti 0,66), dnešní obchodování je
> callovější než stávající pozice — někdo cally nakupuje teď, neleží tam
> z minula.

> **Proč večer „zmizí" jedna strana pruhů?** Pruhy jsou **Δ-vážené** — násobí se deltou opce (kolik futures dealer na kontrakt reálně drží). Ke konci seance se delta polarizuje (viz gamma crunch, kap. 18): OTM opce mají deltu skoro 0, ITM skoro 1. Nad spotem proto zbývají hlavně červené (ITM puty) a pod spotem zelené (ITM cally). Není to chyba — surové OI/Vol obou stran pořád vidíš v tooltipu řádku; zapnutím **Σ** se přimíchá zítřejší expirace s měkčími deltami a obě strany se zase objeví.

---

## 8. Spodní panely — Vol, Opt Vol, Cum Δ, Evo OI

Panely se **sdílenou časovou osou** s heatmapou. Každý zvlášť vypneš checkboxem v horní liště (Vol / Opt Vol / Cum Δ / Δ Flow C/P / Evo OI). Od v1.12 se kumulativní delta jmenuje **Cum Δ všude stejně** — dřív měl checkbox název „Delta“ a panel „Opt Δ“, což byly tři názvy jedné věci.

| Panel | Co ukazuje |
|---|---|
| **Vol** | Minutový objem podkladu (futures) — šedé sloupce |
| **Opt Vol** | Minutový objem opcí, **barevně call (teal) / put (červená)** vedle sebe. Počítá se jen objem **nad dosavadním maximem** denního objemu kontraktu v seanci (#1602): IBKR číslo kmitá (862 ↔ 863) a v pauze Globexu propadá, dřív se každý návrat započetl znovu a Opt Vol byl v RTH nadsazený o 12–70 %. **Minuta bez měřeného objemu je mezera, ne 0** (#1635): když objem nenese žádný strike strany (řetěz z fallbacku tastytrade, díra ve sběru, expirace po settle; vzdálenější expirace mají objem prázdný celý den), panel ji podloží šedým pásem a vpravo nahoře ukáže „—“. Tichá minuta bez obchodů zůstává 0 bez pásu, stejně jako rozdělaná minuta na živé hraně, ke které snapshot teprve přijde. Koš vyššího timeframe, ve kterém je taková minuta, je mezera celý, protože součet by byl neúplný. Po návratu IBKR minuta nenese celý denní objem. **První minuta po mezeře v objemu je 0** (#1632): strike, který v předchozí minutě objem nenesl (fallback tastytrade, díra ve sběru, strike nově v pásmu), by v ní ukázal objem celé mezery, ne jedné minuty — ES 2. 10. po 3 h fallbacku by minuta 19:18 UTC nesla C 44 243 / P 49 343. Přírůstek jen posune maximum, další minuta počítá od něj (řada 100 → bez objemu → 130 → 150 dá 0, —, 0, 20). **Po časové díře se nekreslí ani první změna** (#1774): když engine stál (spánek notebooku, ztracená minuta), první snímek po díře nese objem z doby před ní a čerstvý přijde až dalším sweepem — u ATM hned, u křídel až za 3 minuty (ES 6. 11. by 15:12 nesla 47 981 a 15:14 14 467 místo stovek). Strike proto nic nekreslí, dokud se jeho objem po díře nezmění, a tu první změnu jen započte do maxima. Po jedné ztracené minutě tak panel přijde i o další minutu likvidních striků. Po restartu enginu (catch-up) se tak neděje, nový proces čte čerstvá data. V **Daily** ose = součet za seanci, objem mezery v něm zůstává (intradenní panel je za den s mezerou menší než Daily; ES 2. 10. o 38 %); počítá se ze snímků při čtení, takže je opravený i zpětně (ES 15. 10.: 349 944 místo 501 501). Setupy T3 (aktivita) a T4 (podíl Δ Flow) a hlas tendence `delta_flow` počítají objem stejně jako panel od mechaniky v6 (#1403); do v6 počítaly po staru a s panelem se mírně rozcházely. |
| **Δ Flow C/P** | Delta-vážený opční tok zvlášť za call a put stranu (\|Δ\| × přírůstek volume nad dosavadním maximem, stejně jako Opt Vol, včetně mezery „—“ v minutě bez měřeného objemu, nuly v první minutě po ní a pravidla časové díry, #1774). Z něj čteš, **na které straně se právě obchoduje** — např. „uzavírání callů" = call sloupce slábnou. Default vypnutý (checkbox Δ Flow C/P). |
| **Cum Δ** | Kumulativní delta-vážený tok **opčních** obchodů (ne podkladu) jako plocha **nad nulou (zelená) / pod nulou (červená)**. **Do mechaniky v6 (#1403)** dává znaménko minutový midpoint test (poslední cena vs. střed bid/ask), který podle měření jde **proti** pohybu ceny (#1018) — směr toku do v6 čti z **linky CVD podkladu** (níže). Od v6 nese plocha jen tisky se stranou agresora od burzy (dxFeed `TimeAndSale`, ADR-0057): roste = agresivní kupci call delty / prodejci put delty, klesá = opačně; objem bez tisku (nohy spreadů, bloky) do toku nejde. Minuta, kdy tisky z tastytrade neběžely, je **mezera**: plocha se přeruší (žádná spojnice), hodnota pod crosshairem je „—“ a Cum Δ po ní pokračuje od poslední měřené úrovně. Mezerou je i první minuta po zamrznutí enginu (spánek notebooku) delším než 3 min v RTH a 10 min v Globexu, protože tisky z té doby engine nedostal (#1774). Ztracená minuta za běhu mezerou není: tisky se dočtou a další minuta nese obě. Jakmile engine běží na v6, minuty se znaménkem z midpoint testu se **nekreslí** — legenda ukáže „· midpoint, obrácené znaménko (#1018)“ a linka CVD podkladu zůstává (data se nemažou, #1588). V agregaci TF koš nese poslední měřenou úroveň (koš celý v mezeře = mezera), v playbacku plocha končí na pozici přetáčení, chip okna Rozsah ⧉ ukáže přes mezeru „— (neměřeno)“ (kap. 8b). V **Daily** ose = poslední měřená úroveň dne; den s mezerou má pod crosshairem „neúplný (N min bez tisků)“, den bez měření je mezera. Resetuje se na začátku obchodního dne. |
| **Evo OI** | Vývoj celkového Open Interest v čase, zvlášť call (teal) a put (červená), **schodovité kreslení**. V Daily ose = hodnota na konci každého dne. Default vypnutý (checkbox Evo OI). Podrobně níže. |
| **Sentiment** | SentIndex z news-engine (zapíná checkbox **News**): intraday spojitá řada kolem nuly (kladná = risk-on tón zpráv, záporná = risk-off), v **Daily** pohledu OHLC svíčka indexu za každý den (open nese overnight zbytek). V replay staršího dne panel od v1.13 ukazuje řadu **zobrazeného dne** a při přetáčení drží osu s ostatními panely (dřív bral dnešní řadu a při přetáčení se posouval doleva, #976). |

**Linka CVD podkladu v panelu Cum Δ** (agresivní nákupy − prodeje ve futures,
#829): stranu agresora dává přímo burza (dxFeed `TimeAndSale`), nic se neklasifikuje.
Linka má **vlastní měřítko** — čte se tvar a strana od nuly, ne výška proti ploše;
legenda „· CVD podkladu“, pod crosshairem „· CVD …“. Popisek **„· osa od X“**:
kumulativ se resetuje na open Globex seance (17:00 CT), první minuta osy ale už
nese nasčítaný tok — výchylku čti proti této hodnotě, ne proti nule.
Minuta, kdy spojení s tastytrade nebylo celou dobu bez výpadku (reconnect, odpojení),
je **mezera**: linka se přeruší, pod crosshairem CVD chybí a další minuta pokračuje
od poslední měřené úrovně (#2077). Částečná minuta se nezapočítá, protože by tok
podhodnotila. Mezerou je i první minuta po startu enginu a minuta rollu kontraktu.
Minuta bez obchodů při spojení bez výpadku je 0.
Popisek „od HH:MM“ (engine startoval uprostřed seance) popisuje kap. 15 (catch-up).
V **Daily** je bod dne **tok celé seance** = úroveň z konce obchodování (součet minut; pauza Globexu ani restart enginu ho neposunou, #1633), den bez CVD je mezera. Na starších dnech, kdy restart enginu uprostřed seance intradenní linku shodil k nule (do #1603), proto Daily ukazuje víc než poslední bod intradenního grafu. Linka se živě posouvá **každou minutu**. Zůstává i v timeframu **5m a víc**
(koš ukazuje poslední hodnotu; popisek panelu „od HH:MM“ zůstává také) a v playbacku
končí na pozici přetáčení. Do opravy #1578 stála živě až hodinu na hodnotě
z posledního načtení dne. V agregaci a v playbacku zmizela úplně, v playbacku
i s panelem Evo OI. Schodovitá čára Evo OI v playbacku končí na pozici přetáčení
a za ní ukazuje „—“; dřív za pozicí spadla na nulu (#1591).

**Ovládání panelů (v1.12).** Každý spodní panel jde ovládat myší jako graf:

- **vodorovné tažení** posouvá sdílenou časovou osu — hlavní graf i ostatní
  panely jedou s tím (stejné gesto jako tažení v heatmapě),
- **svislé tažení** posouvá hodnotovou osu **jen toho jednoho panelu**,
  přirozeným směrem (táhneš dolů → obsah jede dolů),
- **kolečko** zoomuje hodnotovou osu **jen toho panelu**, k pozici kurzoru,
- **dvojklik** vrátí panel do výchozího pohledu,
- osa vpravo i nulová linka respektují posunutý/zoomlý pohled — čtou pravdu.

Úchyt na spodní hraně panelu dál mění jeho **výšku** (každý panel zvlášť,
minimum 25 px, výšky se pamatují; globální předěl mezi grafem a panely výšky
opět sjednotí, #792) a předěl mezi grafem a panely zůstává beze změny.

Pohyb myší v kterémkoli panelu hýbe crosshairem ve všech panelech i heatmapě. Při najetí navíc uvidíš **hodnoty ukazatele**:

- **vpravo nahoře** hodnotu pro **minutu pod crosshairem** (Opt Vol a Δ Flow zvlášť C/P);
- **vpravo na ose Y** hodnotu podle **výškové úrovně kurzoru** (ne max daného času) + **vodorovnou crosshair linku** na té úrovni. U Cum Δ je škála znaménková kolem nuly.

### Evo OI podrobně — budují se pozice, nebo zavírají?

**„Evo" = evolution, tedy vývoj.** Panel je prostý součet Open Interestu přes
všechny striky vybrané expirace, minutu po minutě — teal call, červená put.
Jednotkou jsou **kontrakty**.

**Trojúhelníkový glyf u nadpisu je tlačítko, ne značka v grafu.** Je to
velké řecké **Δ** a přepíná režim svislé osy:

| Režim | Co osa ukazuje |
|---|---|
| **Δ** (výchozí) | **změnu od začátku osy** — křivka startuje na nule, hodnoty se znaménkem (`+30`, `−10`) |
| **abs** | **absolutní úroveň** OI v kontraktech |

Výchozí je Δ proto, že celkové OI se za den mění řádově o promile — v
absolutní škále by obě linky vypadaly jako rovné čáry a panel by nenesl
žádnou informaci.

**K čemu to je:** objem sám o sobě neřekne, jestli obchod pozici **otevřel,
nebo zavřel**. To dopoví až OI. Proto se Evo OI čte **vedle** panelů Opt Vol
a Δ Flow, ne samostatně:

- objem roste **a OI roste** → pozice se **budují**, zeď se staví;
- objem roste **a OI klesá** → **zavírání**, zeď se rozpouští.

> **Plochý úsek neznamená „nic se neděje".** OI chodí z IBKR přes tick 101
> jen občas (viz ADR-0001), a schodovité kreslení je záměr — šikmá spojnice
> by si vymýšlela průběh, který jsme nenaměřili. Vodorovný úsek tedy čti jako
> **„od posledního snímku nepřišla aktualizace"**.

Panel vždy ukazuje **měřené OI**; přepínač Měřené / FA odhad s ním nehýbe
(ten se týká heatmapy a strike profilu).

---

## 8b. Časové okno — Rozsah ⧉

Výběr okna [t1, t2] na časové ose: **profil vpravo a P/C panel se přepočítají
jen na to, co se zobchodovalo v okně** — „co se nakoupilo v první půlhodině po
openu", „co změnilo CPI". Vše se počítá lokálně, přepnutí je okamžité
a funguje i v replay.

### Ovládání

- **Vytvoření**: nástroj **⧉ Rozsah** v liště nástrojů a tažení v grafu — nebo
  kdykoli **Alt+tažení** bez přepínání nástroje.
- **Úprava hotového okna**: tažení **za okraj** mění tu stranu (kurzor ↔),
  tažení **uvnitř** posouvá celé okno (ručička); data se přepočítávají živě
  během tažení. Posun se zastaví na hranici dat.
- **Zavření**: × v chipu nebo **Esc**. Okno je v URL (`?range=`) — reload
  i sdílení odkazu ho udrží; playback ho neposouvá.
- **Chip** nad grafem nese meze okna a **CumΔ okna** (kumulativní delta jen
  za okno — kotva na open se odečítá). „⏳ okno běží" = konec okna je za živou
  hranou a dopočítává se.

### Presety (dropdown Preset…)

**US open +30 min**, **RTH**, **Globex noc** (od začátku seance do openu),
**Posledních 30 min** (v live klouže s časem — chip nese ⟳; ruční zásah
klouzání vypne) a **Od flip crossu** (od posledního průchodu ceny zero-gamma
flipem). Nedostupné volby jsou šedé s důvodem (před openem, bez flip crossu).
Časy jsou DST-korektní z téže tabulky jako markery seancí.

### Okenní profil a P/C

Pruhy profilu ukazují **objem zobchodovaný v okně**: součet přírůstků denního
objemu kontraktu nad dosavadním maximem v seanci, stejně jako panel Opt Vol
(#1631). Kmitání a propad IBKR na hranici okna ani strike, který vstoupil do
pásma až v okně, okno nenafouknou celým denním objemem; objem z mezery uvnitř
okna se do okna započte (panel Opt Vol minutu po výpadku enginu vynechává,
součet profilu okna tak může být o objem výpadku vyšší, ADR-0024). **Hranice okna v minutě bez měřeného objemu** (fallback
tastytrade, díra ve sběru) se posune na nejbližší měřenou minutu uvnitř okna
a chip to přizná, např. „objem měřen 19:19–20:00“: objem mezery se nedá rozdělit
na část před hranicí a po ní, takže okno spočítá přesně jen měřenou část. Okno
celé v mezeře (i vzdálená expirace bez objemu) ukáže „objem se v okně neměřil“
a profil přizná chybějící objem místo nul (rozhodnutí 27. 10.). OI zůstává
statické k času t2, otevřené pozice nejsou tok. P/C panel v okenním
režimu ukazuje **premium jako hlavní číslo a kusový poměr vedle** — rozdíl
obou je sám o sobě informace (kusově vyrovnané okno může být penězi drtivě
jednostranné). Tooltip nese **top 5 striků dle podílu na prémiích**
a poctivé přiznání metodiky: premium ≈ objem okna × mid k t2 (neváží ceny
jednotlivých obchodů).

### Dvě okna — srovnání A/B a diferenční profil

Tlačítko **+B** v chipu přidá druhé okno (navazující, stejná šířka; okraje
oranžově). Obě okna se tahají stejně; nové A (tažením mimo okna) srovnání
ruší. Select v chipu přepíná profil:

- **A** / **B** — okenní profil daného okna,
- **B−A** — **diferenční profil**: rozdíl objemů per strike a strana. Nárůst
  aktivity doprava (sytě), pokles doleva (ztlumeně), cally teal / puty
  červeně. Čte se: „kam se aktivita přesunula mezi oknem A a B".

P/C panel v duálním režimu přidá řádek `P/C A · B · Δ`. Chip nese CumΔ obou
oken.

### Propojení se zprávami

V dialogu news markeru (klik na marker) jsou akce **⧉ +15 min** / **⧉ +60
min** (okno reakce na zprávu — tatáž okna, ve kterých se měří dopady) a **⧉
pre/post ±15** — nastaví A = 15 min před událostí, B = 15 min po ní a rovnou
mód B−A: „co ta zpráva změnila".

---

**Strike profil v okně (v1.12, #485).** Při aktivním rozsahu profil defaultně
ukazuje **jen Vol** — co se v okně skutečně zobchodovalo. OI je totiž statická
EOD veličina (clearing ji počítá jednou denně; intradenní „změny" z tastytrade
jsou jen dosypy téhož čísla) a k oknu nepatří. Přepínačem **„jen Vol / OI
(statické, EOD)"** v hlavičce profilu jde OI složka přimíchat zpět — kreslí se
ztlumeně se šrafovaným obrysem a tooltip ji značí „statické (EOD), nepatří
k oknu": kontext „kde OI sedí vůči výběru", ne tvrzení, že se v okně změnilo.

## 9. Playback — přehrávání dne

**Aplikace defaultně jede vždy live** — ovládání replaye je skryté, aby nerušilo. Zobrazíš ho tlačítkem **⏮ Replay** v liště grafu; od v1.18 (#1126) se rozbalí **přímo v liště vedle tlačítka** (▶, rychlosti, slider, Live), ne jako samostatný pruh pod spodními panely — graf ani panely se neposunou:

- **Slider** — táhni kamkoli v dni; heatmapa, strike profil i spodní panely se **synchronně přetočí** k danému okamžiku
- **▶ / ⏸** — automatické přehrávání; rychlosti **1× / 5× / 20×** (1× = 2 minuty dne za sekundu)
- **● Live** — skok zpět na aktuální okamžik; přehrávání na konci dne se zastaví samo
- **Zavření ovládání** (druhý klik na ⏮ Replay) graf automaticky vrátí na live

Celý den je po načtení v paměti — přetáčení je okamžité, bez čekání na server. Při přepnutí timeframe zůstává live pozice live a rozehraný replay se přemapuje proporcionálně.

---

## 10. Anotace — kreslení do grafu

V liště grafu vyber nástroj:

| Nástroj | Použití |
|---|---|
| **Kurzor** | Běžný režim (pan/zoom/crosshair) |
| **Šipka** | Táhni od–do; šipka s hlavičkou |
| **Linie** | Táhni od–do; rovná čára |
| **Freehand** | Kresli od ruky |
| **Guma** | Klikni poblíž anotace — smaže ji |

Vedle nástrojů je **výběr barvy**. Anotace jsou ukotvené k **času a striku** (ne k pixelům) — drží na svém místě při zoomu, panu i přetáčení, **přežijí restart aplikace** a jsou uložené zvlášť pro každý instrument a den.

---

### Scénář dne — automaticky z verdiktu dne, nebo nakreslený (v1.18, #1173)

**Automatický scénář** (výchozí, varianta A): 15 minut před US openem engine
sám sestaví scénář pro každý symbol z **verdiktu dne**, který v téže minutě
spočítal a uložil (kap. 11f, #1595; trend vyšších a nižších TF, tendence,
sentiment, cena vs. včerejší close, ΔOI přes noc, gamma režim). Scénář je
jeden na seanci a vznikne v **první minutě okna s úplným verdiktem** —
výpadek čtení dat nebo restart enginu ho jen odloží o minutu. Směr je verdikt
té minuty; uložený verdikt dne je poslední stav před openem, takže se od
scénáře může lišit. Při verdiktu long/short
jsou cíle **nejbližší úrovně obratu ve směru** (zdi, flip, těžiště, PDH/PDL/
PDC, ONH/ONL, ±EM; max 2), cesta vstup → cíl 1 → cíl 2, termín settle dne.
Při verdiktu „bez převahy" nebo „čekat na zprávu" scénář nevznikne a log
enginu řekne proč; verdikt dne se uloží i tak. Cesta se **kreslí živě do heatmapy** (modrá čárkovaná
čára) a snímek PNG si aplikace pořídí sama, jakmile máš graf otevřený. Karta
scénáře nese štítek **auto** a rozbalovací **hlasy verdiktu** (proč právě
tenhle směr a cíle). Nastavení: `GEXLENS_SCENARIO_AUTO_MINUTES_BEFORE_OPEN`
(ADMIN manuál; 0 = vypnutý scénář, verdikt dne se ukládá dál).

![Briefing 18. 9. 2026 (SOQ den): automatický scénář dne SHORT (skóre −3) — vstup 7701,5 → ONL 7696 → PDL 7617,5, náčrt cesty v kartě Scénář dne, vedle karta Expirační týden a Kouč](img/briefing-auto-scenar.jpg)

**Ruční scénář** (doplněk, štítek „ručně"): nakresli na **živém** grafu
očekávanou cestu ceny (šipka nebo freehand) a klikni **✎ Scénář**: aplikace
pořídí snímek grafu s anotací, z geometrie odvodí **cíle v pořadí** (obraty
cesty + koncový bod, jdou upravit, max 3), nabídne **termín** (settle
dnešního dne nebo zvolené budoucí datum, do 60 dní) a poznámku.

Po termínu engine každý scénář **sám vyhodnotí**: zásah cíle 1,
cíle 2 (až po cíli 1 — cesta má pořadí), zda pořadí drželo, a největší
odchylku close od nakreslené cesty v bodech i násobcích EM dne vzniku.
Výsledek: **trefa** (cíl 1 a případný cíl 2 po něm), **částečně** (cíl 1 ano,
cíl 2 ne), **mimo** (cíl 1 ne). Kde to vidíš: **Briefing → Scénář dne**
(otevřené scénáře se snímkem + poslední vyhodnocené), **Stats → Scénáře dne**
(track record **zvlášť pro auto a ruční** scénáře: hit rate cílů, pořadí,
medián odchylky — brána n ≥ 30 jako u verdiktu dne; automatické jen z aktuální
verze pravidel verdiktu, stejně jako Verdikt dne — sekce verzi vypíše, např.
„(v3)“, #1632), alert ve zvonku
(a Telegramu) při vzniku i po vyhodnocení. Ke scénáři **NQ** přijde na Telegram
po textu i **fotka** (#1745): heatmapa z otevřené aplikace, když dorazí do 3 minut
od vzniku scénáře, jinak serverový graf NQ (bary seance, vstup, cíle, cesta a úrovně
NQ z plánu QQQ). Scénář ES chodí jen textem.

Zásady: scénář vzniká **jen dopředu** — na živém dni (v replay minulého dne
tlačítko není) a vyhodnocuje se výhradně z barů po jeho vzniku; nic se
nedopočítává zpětně. Scénář patří k **obchodnímu dni** (po–pá): o víkendu
automatický scénář nevzniká, termín ručního scénáře musí být obchodní den
(dialog o víkendu předvyplní pondělí a víkendový termín nepustí — nemá settle)
a scénář s termínem mimo seanci (víkendové z doby před #1309) se uzavře bez
upozornění: karta ukáže **bez výsledku** a „termín mimo obchodní seanci" (díra
v barech obchodního dne zůstává „bez barů v okně — nešlo posoudit") a do track
recordu se nepočítá. Snímky leží na disku (`data/scenarios/`); nad **1 GB**
přijde alert „pročisti" — mazání je ruční v Settings → Scénáře dne (mizí jen
PNG, výsledky zůstávají). Do počtu „Snímky" a limitu 1 GB patří i PNG plánů opce
QQQ (#1744) a tlačítko smaže i je; smazaný PNG plánu se při dalším otevření
nakreslí znovu z uložených hodnot plánu.

### Plán opce QQQ — karta v Briefingu (#1746)

V **Briefing → Scénář dne** je pod scénářem NQ karta plánu opce QQQ, který z něj vznikl
(ADR-0062). U otevřeného scénáře je karta celá. U vyhodnoceného scénáře je plán jedním řádkem
(den, směr a opce, stav) a tlačítko **▸ celý plán** ho rozbalí na celou kartu včetně výsledku
po close a grafu (**▾ sbalit** ho zase sbalí).
Při zvoleném ES karta není, jen věta, že ze scénáře ES plán nevzniká (#1790). Karta nic
nepočítá, ukáže plán tak, jak ho uložil engine.

- **Před spouští:** verdikt plánu (`čeká — čeká na vstup A (úroveň)`, nebo
  `neobchodovat — důvod`) a tabulka variant hlavní a záložní. V ní je kontrakt (call/put,
  strike, expirace), kotace při vzniku a z přecenění v 9:31 ET (bid / ask, IV, delta, zdroj
  a čas kotace), model ceny opce v TP1 / TP2 („model z naměřené IV“) a stav varianty. Pod
  tabulkou úroveň vstupu A, TP1 a TP2 s časy cesty, exit a text P5 (podmíněný příkaz v TWS).
  SL, cenu opce při SL, ztrátu při SL, P&L na TP1 / TP2 a R:R dá až spoušť (K12 A), ráno je
  karta neodhaduje. Vstup B hlavní plán nemá, je jen stínem v track recordu.
- **Od spouště do vyhodnocení:** řádek *Průběh živě* (se „stav k HH:MM“ = čas načtení) s časy
  odeslaných přechodů (vstup A, TP1, TP2, SL, stop na vstupu, exit, u posledního „konec“). Ceny, R:R a verdikt při spoušti
  nese zpráva ve zvonku a na Telegramu (kap. 14), karta je neopakuje. Seznam plánů se obnoví
  sám, když přijde alert plánu (vznik, přecenění, průběh, výsledek). Jinak se karta na
  server neptá, proto je u osy čas načtení. Nejnovější plán, jehož scénář v kartě není
  (smazaný, starší), se ukáže zvlášť s poznámkou, sbalený jedním řádkem.
- **Po vyhodnocení** (~15 min po close): *Výsledek* (spuštěno, bez vstupu, mezera, bez opce
  a průběh), vstup a SL na podkladu. Po variantách cena při spoušti s P3 a P4 (zaplaceno, cena
  při SL, R:R, ztráta při SL, čerpání P4, P&L TP1 / TP2 z modelu), naměřený výstup v TP1,
  držení do TP2 a třída rozpočtu. Spoušť vyřazená P3 je ztlumená a označená „hypoteticky“,
  varianta **⚠ nad rozpočtem** je červeně.
- **Graf plánu** (PNG ze serveru, snímek stavu plánu) se načte s kartou. Když se nenakreslí,
  karta ukáže důvod ze serveru, ne prázdný obrázek.
- **Účet plánu nenastaven** (Settings → Plán opce QQQ — účet, kap. 13): žluté varování na
  kartě. Když chybí kterákoli z obou hodnot, plán dá variantám „neobchodovat — rozpočet
  nenastaven“. Plán čte hodnoty při vzniku (9:15 ET, plán sestavený až v 9:31 ET v 9:31), živé
  upozornění a večerní vyhodnocení aktuální hodnotu.
  „% účtu“ se zatím nikde nepočítá (#1842).
- Selhané načtení plánů nebo Settings karta řekne výslovně („Plány opce QQQ se nenačetly:
  HTTP …“), nic nedosazuje.

### Plán opce QQQ — vyhodnocení a track record (#1748)

Plán opce QQQ ke scénáři dne NQ (ADR-0062) engine po close vyhodnotí z toho, co se
v seanci opravdu naměřilo: z 1m barů QQQ a minutových kotací obou kontraktů plánu.
Vyhodnocení proběhne v 16:15 ET (22:15 SEČ, v týdnech posunu času o hodinu dřív),
ve zkrácené seanci v 13:15 ET. Výsledek přijde do zvonku jako **Výsledek plánu opce
QQQ** a na Telegram (přepínač Plán opce QQQ, bez fotky). O víkendu a ve svátek NYSE
se nic nevyhodnocuje.

Během seance přichází průběh hlavního plánu živě jako **Průběh plánu opce QQQ** (#1757,
kap. 14). Jedna zpráva při spoušti vstupu A nese SL, TP1/TP2, exit, R:R z kotace a verdikt.
Pak přijde krátká zpráva při TP1, TP2, SL nebo exitu. Počítá ho táž funkce jako večerní
výsledek, takže večer přijde stejný průběh, jen s oběma nohami P&L.

- **Vstup A** hledá engine stejně jako plán: 5min close za úrovní, pak první 5min close
  zpět. Od 9:35 ET do exitu, ten je 15 min před close (15:45 ET, ve zkrácené seanci
  12:45 ET).
- **Po vstupu:** cíl platí na dotyk (stačí, že se ho cena v minutě dotkla), SL až na
  5min close. Po TP1 se SL posune na vstup. Co do exitu nerozhodne SL ani cíl, skončí
  v exitu.
- **Vstup a výstup opce jsou naměřené.** Vstup se počítá za ask v minutě spouště,
  výstup za bid v minutě události, P&L v $ na 1 kontrakt. Výsledek má dvě čísla:
  výstup celé pozice v TP1 a držení do TP2 se stopem na vstupu.
- **R:R při spoušti (P3)** je z kotace téže minuty: zaplacený ask proti ceně opce při
  SL a při TP1. Ty v okamžiku spouště změřit nejde, proto jsou z modelu s IV té kotace
  (štítek „model z naměřené IV“). Spoušť s R:R pod 2 je **vyřazeno P3**. Do obchodů se
  nepočítá, ale její hypotetický výsledek se ukládá zvlášť, aby šlo poznat, jestli filtr
  P3 pomáhá.
- **Rozpočet (P4):** obchod se počítá podle pravidel, ne podle tvého nastavení. Každá
  varianta ale nese třídu **v rozpočtu**, **nad rozpočtem** (čerpání P4 přesáhlo rozpočet
  na obchod v Settings v době vyhodnocení), nebo **rozpočet nenastaven**. Track record
  ukáže skupiny zvlášť, takže uvidíš, jak by dopadly obchody, které by se do rozpočtu
  nevešly. Hodnota rozpočtu se k výsledku neukládá.
- **Chybějící data = mezera, ne odhad.** Chybí-li bar QQQ mezi openem a rozhodnutím,
  výsledek je **mezera**. Track record ji ukáže jen v počtu podle stavu, do posouzených
  plánů ani obchodů nejde. Chybí-li kotace v minutě spouště,
  varianta je **bez kotace**. Chybí-li kotace v minutě výstupu, P&L té nohy zůstane
  prázdné s důvodem.
- **Bez vstupu** (spoušť nenastala, nebo úroveň A nebyla do 1 EM) se do track recordu
  počítá jako „nespuštěno“, ne jako ztráta.
- **Stíny** (vstup B a test úrovně knotem, K10 B) se vyhodnocují stejně, ale vedou se
  zvlášť a do výsledků hlavního plánu se nepočítají.

**Track record** je ve **Stats → Plán opce — track record** (#1749), hned pod Scénáři dne
a zvlášť od track recordu scénáře NQ. Čísla počítá čistá funkce enginu `track_record`, kterou
API volá při čtení `GET /option-plans/stats`; sekce je jen zobrazí. Počítá jen plány od první seance, kdy jsou nasazené opravy vstupů plánu
(#1774, #1653 + #1599 a #1610, Rozhodnuto 10. 11.). Dokud datum není, sekce řekne „Track
record zatím nezačal“ a vypíše počet vyhodnocených plánů mimo track record. Plány se přesto
vyhodnocují a zpráva ve zvonku končí větou „Do track recordu se nepočítá.“ Počítá se jen
aktuální verze pravidel plánu a pod 30 případů je každé číslo **předběžné**.

Jak sekci číst:
- **Symbol Stats:** plán vzniká jen ze scénáře NQ. Při zvoleném ES sekce řekne, že ze
  scénáře ES plán nevzniká (výběr instrumentů je zadání #1790).
- **Řádek stavů** nad každou částí: *posouzeno* (spuštěno + bez vstupu), pak *mimo
  posouzení* **mezera** a **bez opce**. Ty se do posouzených ani do obchodů nepočítají.
- **Řádky po variantách** (hlavní, záložní): **obchody** (spoušť prošla P3), pod nimi
  **vyřazeno P3 — hypoteticky** (ztlumený, mimo součty obchodů) a **bez kotace**, jen když
  nastala. Pod řádkem jsou jen neprázdné třídy rozpočtu (↳ v rozpočtu, nad rozpočtem,
  rozpočet nenastaven).
- **Sloupce:** n, průběh po vstupu (SL, TP1, TP2, TP1→vstup, TP1→exit, exit, cíl 1 za
  vstupem; význam v tooltipu záhlaví), **$ výstup v TP1** a **$ držení do TP2** na
  1 kontrakt jako Σ · ⌀ · zisk k/n (n = nohy s naměřeným bidem výstupu) a stav
  *předběžné* / *platné*.
- **Stíny** (vstup B, test knotem) mají stejnou strukturu včetně tříd rozpočtu, štítek
  „stín“ a ztlumené řádky. Do hlavního plánu se nepočítají.

### Technická poznámka k ukotvení

Anotace se vážou na **absolutní minutu dne × cenu** — přepnutí timeframe
(1m ↔ 15m) s nimi nehne. Kreslí se jen v den svého vzniku (per instrument
a den) a dožívají s retencí dat.

---

## 11. Dashboard

Karty instrumentů z watchlistu: aktuální cena, stav dat (● live / offline), **GEX režim badge**, **PCR sentiment** (Put/Call ratio z vlastních dat: vol = dnešní tok, OI = držené pozicování, mini křivka = vývoj PCR vol za den s referencí 1.0; extrémy kontrariánsky), **mini NetGEX profil** (zelené/červené sloupečky = čistý positioning po stricích) a vzdálenosti k call/put wall. Slouží jako rychlý přehled, když sleduješ víc instrumentů.

![Dashboard](img/dashboard.png)

---

## 11b. Řetěz — Greeks & OI tabulka

Obrazovka **Řetěz** v sidebaru ukazuje klasickou opční tabulku vybrané expirace: **call strana vlevo, strike uprostřed, put vpravo**, sloupce Bid/Ask/Last/Vol/IV/Δ/Γ/Θ/Vega/OI/ΔOI (put strana zrcadlově, ať OI sousedí se strikem). Data jsou **živý pohled z poslední minuty** sběru, obnovují se každou minutu; ΔOI porovnává s posledním archivovaným **obchodním** dnem (v pondělí s pátkem, #1309). Řádek nejblíž aktuální ceně je zvýrazněný (ATM), strany se zastaralými kotacemi jsou ztlumené. Expirace se přepíná selektorem v hlavičce — funguje i pro zítřejší řetěz.

---

## 11c. News a sentiment (SentimentLens)

Vlastní **news-engine** běží vedle datového enginu: sbírá zprávy a makro kalendář (ForexFactory, oficiální feedy Fedu, ECB, Bílého domu, BLS (CPI, PPI, zaměstnanost) a BEA (GDP, PCE), zpravodajské feedy, Alpaca, broker pásku z IBKR), klasifikuje **kategorii, důležitost (1–3) a směr dopadu**, a počítá z nich **SentIndex** — souhrnný sentiment s rozpadem po tématech. Nic z toho nechodí ven; vše se počítá lokálně.

**Důležitost 1–3 se čte z předmětu titulku a ze zdroje** (v1.22, #1293). Dřív
stačilo klíčové slovo kdekoli v titulku nebo shrnutí, takže článek o osobních
financích se zmínkou „payroll tax“ dostal nejvyšší důležitost a jen asi každá
jedenáctá zpráva s důležitostí 3 byla opravdu zásadní. Teď: důležitost 3 mají jen
události (rozhodnutí Fedu, vydaná US data s číslem, pohyb ropy, eskalace nebo
příměří, cla), 2 téma jako předmět zprávy, zmínka a názor 1; sociální sítě bez
kurátora nejvýš 1, agregátory o stupeň méně; kalendář podle dopadu a měny (USD
High 3, Medium 2, rozhodnutí ECB/BoE/BoJ 2, ostatní měny 1). Na ohodnoceném vzorku
je teď zásadních 8 z 10 zpráv s důležitostí 3 (dřív necelá 1 z 10). Kategorie se
také bere z předmětu — pohyb ropy kvůli válce je **Energie**, ne geopolitika.
Historie zpráv se překlasifikuje jednorázově (verze klasifikace zůstávají).

**Čas releasu z kalendáře.** ForexFactory po zveřejnění posouvá čas některých položek
(tentative releasy, aukce dluhopisů, BoJ, čínská data): BOJ Policy Rate 30. 10. 2026 stál
v kalendáři na 2:30 UTC a vyšel ve 3:02. Aplikace řádek přesune na skutečný čas, jakmile
ho kalendář ukáže (#1830). Marker v grafu se posune a reakce na ES a NQ se přeměří od
skutečné minuty (do zhruba hodiny po releasu). Dřív zůstával původní čas a reakce posunutých
releasů byla skoro šum: výnos za 15 min měl u 39 % měření opačné znaménko než od skutečného
releasu. Přesun na jiný den aplikace zatím nepozná (#2022).

**Klasifikace jede na pravidlech, ne na AI modelu.** LLM větev (Gemini) je od
srpna 2026 zakonzervovaná: měřením se ukázalo, že hodnotu nepřidávala — proti
pravidlům měla horší úspěšnost (0,484 vs. 0,516) a statistickou branou neprošla
ani jednou. Zůstává vypnutá i s historickými klasifikacemi, aby šlo srovnání
kdykoli zopakovat.

**Model dostává titulek i začátek článku.** Do srpna 2026 se ukládalo jen
prvních pár desítek znaků, takže se rozhodovalo prakticky jen podle titulku;
nově se ukládá plné znění a modelu jde titulek + úvodní odstavec. Celý článek
záměrně ne — stovky slov na zprávu by se při dnešní velikosti vzorku naučily
nazpaměť místo zobecnění.

### Karta Breaking news (v1.32, E-6.28)

Karta ukazuje **významné zprávy posledních 12 h s naměřeným dopadem na ES i NQ**.
Najdete ji na dvou místech:

- **v hlavním pohledu (Graf)** jako štítek **⚡ Breaking news** v levém dolním rohu heatmapy.
  Kliknutím se rozbalí panel, ✕ ho sbalí. Volba se pamatuje. Sbalený panel graf nezmenšuje
  a na server se neptá;
- **na stránce News** jako sekce nad tématy a feedem.

![Sbalená karta: štítek ⚡ Breaking news v levém dolním rohu heatmapy (ES 1m, 12. 10. 2026)](img/graf-breaking-news-stitek.png)

![Rozbalený panel: dvě zprávy z 12:26 SELČ s dopadem „běží 1 min“, štítkem „článek, zatím nepotvrzeno“, ⚠ u dopadu a zdroji se zpožděním (ES 1m, 12. 10. 2026)](img/graf-breaking-news-panel.png)

Každá položka nese:

- **čas zprávy** a stáří („před 3 min“), titulek;
- **štítky:** skupina (Makro data, Centrální banky, Geopolitika, Firmy, Ostatní), téma
  (Fed, Cla, Írán, Energie…), **zásadní** u zpráv s nejvyšší důležitostí;
- **„článek, zatím nepotvrzeno“**, když zprávu zatím přinesl jen článek (CNBC, Yahoo,
  Finnhub…) a ne oficiální zdroj nebo headline feed (Benzinga, kurátoři Bluesky). Štítek
  zmizí, jakmile stejnou zprávu přinese tier 1–2. Článek jde na kartu, jen když dorazil do
  **60 min od publikace**: staré články doručené se zpožděním kartu nezahlcují;
- **dopad ES a NQ v bp:** hlavní číslo je změna ceny od začátku minuty zprávy (close
  poslední uzavřené minuty před zprávou) do konce 5. minuty (zelená nahoru, červená dolů).
  Zpráva v 14:30:20 tak měří 14:30:00 → 14:35:00: cena před zprávou, ne až po ní (#1502).
  Vedle je **výchylka** (↑/↓ bp, high/low od minuty zprávy), aby se neztratil whipsaw. Do
  konce okna je u čísla **„běží X min“** a číslo se mění. Pak je **zafixované** („5 min“)
  a odpovídá Δ5m, které později ukáže feed zpráv;
- **⚠** u dopadu = do měřeného úseku (od začátku minuty zprávy do konce okna) spadla jiná
  významná zpráva jiného typu, i těsně před touto zprávou. Pohyb tedy nejde přičíst jen
  téhle;
- **„trh zavřený“** místo čísla, když zpráva přišla mimo obchodní dobu (nebo těsně před
  pauzou či víkendem). Reakci na otevření ukáže feed zpráv. **„bez dat“** znamená, že trh byl
  podle rozvrhu otevřený, ale cenová data po zprávě chybí (výpadek), tedy mezera, ne nula;
- **zdroje se zpožděním:** kdo zprávu přinesl a za jak dlouho od publikace (`alpaca +1 s`,
  `rss_news +6 min`).

Karta se obnovuje à 15 s a hned po příchodu nové významné zprávy. Nová zpráva má kategorii
a důležitost do ~1 s od příjmu. Pod seznamem je čas stavu („stav k 14:37:30“) a při plném
počtu i „50 nejnovějších“. Karta je **vždy živá**: i při prohlížení historického dne nebo
v playbacku ukazuje zprávy posledních 12 h, ne zprávy zobrazeného okamžiku. Skóre z textu se na kartě neukazuje (#740), rozhoduje
naměřená reakce trhu.

### Obrazovka News

Feed je od srpna 2026 **kartový**: každá zpráva je karta s kategorií,
relativním stářím („před 16 s"), typem, důležitostí, skóre klasifikace
a hlavně **naměřeným dopadem** — `Δ5m −16,5 bp` říká, o kolik se trh po
zprávě skutečně pohnul v párovacím okně (barva dle znaménka; tooltip nese
všechna okna a ⚠, když do měřeného úseku spadl jiný významný event a pohyb nejde
přičíst téhle zprávě; u odložené reakce na zprávu při zavřeném trhu kazí okno i jiná
zpráva v uzavírce před otevřením, #1709). Dopad se měří pro aktivní symbol (ES/NQ). Nahoře
řádek **Stav: RiskOn/RiskOff · trend ↑/↓/→**. Plný text zprávy je přímo
na kartě; opravy klasifikace (⚠ u titulku) zůstávají.

Od v1.18 (#1126) má karta tlačítko **Vysvětlit**: na kliknutí přijde česky
ve 2–4 větách, **co ta zpráva je, kdo za ní stojí a přes jaký mechanismus
může hýbat ES/NQ** — z modelu Gemini (free tier, žádný placený model), jen na vyžádání. Vysvětlení záměrně
**neříká směr ani nedává doporučení** (to měří aplikace z reakce trhu) a do
SentIndexu, vah ani signálů nijak neteče — je to nápověda pro porozumění,
ne signál. Jednou vysvětlená zpráva se pamatuje (druhé kliknutí text jen
sbalí/rozbalí, nic nestojí). Totéž tlačítko je i **přímo v grafu**: klik na
news marker otevře dialog zpráv v té minutě a každá má své **Vysvětlit**. Funkce vyžaduje Gemini klíč v `.env`
(ADMIN manuál, týž jako u klasifikace); bez něj tlačítko odpoví „Vysvětlení
není k dispozici". Při přetížení modelu (free tier) přijde „zkus za chvíli".

Od v1.12 karta nese i **kontext tématu**: badge `téma −0,22` je kumulativní
index tématu **v okamžiku zprávy** — do jakého narativu zpráva přišla
(zpráva „Fed drží sazby" čtená do zhoršujícího se tématu je jiná informace
než táž zpráva do klidu). Referenční formát ukazuje Intraday | Week zvlášť;
u nás obě okna splývají (poločasy dozvuku máme ≤ 6 h, příspěvky starší než
den jsou prakticky nulové), proto je hodnota jedna. **Kategorie na kartě je
proklik** — otevře téma v panelu Témata i se zdrojovými zprávami.

- **Filtry** nahoře: kategorie a minimální důležitost (vše / 2+ / 3).
- **„Co hýbe trhem"** — aktivní témata s příspěvkem k indexu (🏛 Fed +0,42 …).
- **Panel Témata** (v1.12) — viz níže.
- **Crowd sentiment** — externí kontrariánské ukazatele: Fear & Greed, Put/Call ratio. Reddit průměry jen s přístupem k Reddit API, který Reddit pro nové aplikace uzavřel (#1845).
- **Nadcházející** — nejbližší plánované události s odpočtem a konsensem (např. „CPI za 1 h 12 m · konsensus 2,9 (min. 3,0)").
- **Tabulka zpráv** — čas, kategorie, titulek, typ, důležitost, skóre. U řádků s nejistou klasifikací je tužka ✎ — můžeš **ručně opravit směr nebo kategorii** (uloží se jako korekce, model se z ní učí — review fronta).
- **Zdroje zpráv** (dole) — audit všech používaných zdrojů: co má téct vs. co
  reálně teče (dnešek / denní průměr, podíl významných zpráv — stejná definice
  jako filtr grafu a upozornění, poslední událost). **Alpaca** ukazuje od nasazení #2093
  kolem nuly: tiskové zprávy bez času zveřejnění se zahazují a zprávy Benzinga od 21. 10.
  2026 nechodí. Výpadek to není, spojení žije dál. Starší tiskové zprávy Alpaca v tabulce
  zpráv zůstávají, ale do statistik, signálů ani SentIndexu se nepočítají
  a **přepínač Aktivní** — vypnutý zdroj se při startu news-engine vůbec
  nespustí. Pod tabulkou jsou **editovatelné seznamy**: Bluesky kurátoři
  (handle nebo `did:…`, jejichž každý post se bere), Reddit subreddity
  a vlastní RSS feedy. Zdroj Reddit RSS je od 19. 11. 2026 vypnutý, protože Reddit
  RSS feedy 13. 11. ukončil. Seznam subredditů zůstává pro případné zapnutí (#1845). Každá položka má **checkbox** — vypnutí je **vratné**
  (položka zůstává v seznamu přeškrtnutá a jde kdykoli zase zapnout);
  **✕ položku smaže nevratně** — smazané defaulty se už nevracejí.
  Bluesky kurátoři se projeví za běhu do ~10 minut; subreddity, vlastní feedy
  a vypnutí zdroje po restartu news-engine.

### Panel Témata — kumulativní index tématu v čase (v1.12)

**Proč z pohledu tradera:** souhrnný SentIndex je jedno číslo — když se v něm
potká zlepšující se makro se zhoršující se geopolitikou, vzájemně se vyruší
a nevidíš nic. **Téma se přitom kazí postupně, zatímco cena ještě drží** —
přesně tenhle náskok byl v referenční analýze vidět u Íránu: index tématu
ukazoval zhoršování dřív, než to trh reflektoval, a oznámené memorandum
o porozumění indexem skoro nehnulo (rychlé systémy tomu nevěřily). Rozpad
po tématech tenhle signál zachraňuje.

**Jak to číst:**

- **Období** přepínáš vpravo nahoře: Den / Týden / Měsíc / Rok.
- Každý řádek je jedno téma: **pruh = podíl na tom, co trh za období řešil**
  (váha = |skóre| × důležitost zpráv; směr se nevyruší — téma se „řeší", i když
  se zprávy směrově hádají), vedle **procento a počet zpráv**.
- **Sparkline vpravo** je kumulativní index tématu v čase (týž výpočet jako
  SentIndex, jen filtrovaný na téma; teal = končí kladně, červená záporně,
  linka uprostřed je nula). Klesající křivka při držící ceně = narativ se
  kazí dřív, než to trh přiznal — důvod ke zbystření, ne signál sám o sobě.
- **Klik na řádek** rozbalí zprávy, které téma v období tvoří (čas, titulek,
  skóre) — hodnota indexu je vždy dohledatelná ke konkrétním zprávám.
- Panel se obnovuje à 5 minut; období bez skórovaných zpráv řekne poctivě,
  že není z čeho počítat.

### Stav RISK ON / RISK OFF

Chip v hlavičce (kap. 4) ukazuje stav podle **polohy denního close SentIndexu
vůči klouzavým průměrům MA5 a MA10**: nad oběma = RISK ON, pod oběma =
RISK OFF, mezi nimi = NEUTRAL. Nepotvrzená intradenní změna má tečku
a signály z ní nesou ⚠. Historii přepnutí (vlny, hloubku a délku) najdeš na
obrazovce **Stats**.

**Pozor na čtení jmen:** RISK ON/OFF popisuje **náladu zpravodajského toku**,
ne předpověď směru ceny — měření na naší historii ukázalo, že trh se
k náladě často chová kontrariánsky (výprodeje nálady se vykupovaly). Směr
smí říct jen kalibrovaný signál, nikdy samotné jméno stavu.

**Per instrument:** od v1.5 má každý podklad vlastní řadu — ES a NQ mají
oddělený index, vlny i stav (chip se přepíná se zobrazeným instrumentem;
tatáž zpráva hýbe každým podkladem jinak — technologická zpráva pohne NQ
víc než ES). Karty na Dashboardu ukazují stav obou vedle sebe.

### Korekce nálady — pokus vs. negace (v1.17, #565)

Vedle chipu stavu se objeví **badge KOREKCE n d / POKUS / NEGACE**, když
nálada spadne. Vlna RISK OFF trvá průměrně den a půl, takže sama o sobě
korekci neměří — badge sleduje **epizodu**: denní close SentIndexu v σ
(stejná škála jako sparkline) klesne o ≥ 1 σ pod své **20denní maximum**.
Pak se čeká, co z toho bude:

- **KOREKCE n d** — epizoda probíhá n-tý obchodní den, výsledek ještě není
  znám (tooltip nese hloubku v σ a dnešní práh).
- **POKUS** — index se vrátil nad maximum, ze kterého spadl, do 10 obchodních
  dní; korekce se „zahladila". Badge svítí jen v den zahlazení.
- **NEGACE** — do 10 dní se nevrátil; korekce pokračuje a badge drží, dokud
  se index nad původní maximum nedostane.

Ve spodním panelu **Sentiment** v Daily pohledu je **čárkovaná linie prahu**
(20denní maximum − 1 σ přepočtené na jednotky svíček) — pokles close pod ni
= start epizody. Na obrazovce **Stats** je blok *Korekční epizody* s počty
pokusů/negací a tabulkou posledních epizod.

**Čti to jako předběžné.** Práh 1 σ a horizont 10 dní jsou zástupné
parametry z prvního měření (září 2026, 7 týdnů živých dat); kalibrace
proběhne, až bude aspoň 20 rozhodnutých epizod na instrument a σ škála
čistě z živých dat (~listopad 2026). Stejně jako u stavu jde o **náladu
zpráv, ne o směr ceny** — vztah k následnému pohybu trhu měření
nepotvrdilo. Detail v tooltipu badge.

### Kde se sentiment potkává s grafem

- **News markery** na časové ose + dialog po kliknutí (kap. 5).
- **Panel Sentiment** pod grafem (kap. 8).
- **Signály** — viz další kapitola.

---

## 11d. Signály a Stats

### Signály — Long/Short nápovědy ze zpráv

Dropdown **Signály** v řádku přepínačů: **Off / NEWS / COMBINED** (obě větve se počítají vždy, dropdown jen vybírá zobrazenou):

- **NEWS** — reakce čistě na zprávu (kategorie × důležitost × překvapení vs. konsensus).
- **COMBINED** — totéž se souhlasem GEX kontextu (poloha vůči flipu, nebo sklon Cum Δ). Přes mezeru tisků (od mechaniky v6) sklon nehlasuje a potvrdit může jen flip (ADR-0057). Od v6 je sklon tok za posledních 10 minut **v téže seanci**, takže v prvních 10 minutách po otevření Globexu (17:00 CT) také nehlasuje. Kontext se čte k okamžiku vzniku signálu: pozdější minuty brána nevidí a cena, flip ani sklon starší než 2 minuty se nepoužijí (#1589, #1583).

Signál se ukáže jako **šipka na cenové křivce** (▲ Long teal / ▼ Short červená, sytost = síla) s **vodorovnou stopou platnosti** do své expirace. Tooltip u crosshairu nese režim, zdůvodnění, **n vzorků a Wilson LB**. Při nepotvrzené změně stavu sentimentu nese šipka **⚠**.

**Svátky a zkrácené seance (v1.29, #1308).** Aplikace zná svátky US trhu
(Nový rok, MLK, Presidents Day, Velký pátek, Memorial Day, Juneteenth, 4. 7.,
Labor Day, Den díkůvzdání, Vánoce) i zkrácené seance (den po Dni díkůvzdání,
Štědrý den, 3. 7.). Svátek není obchodní den: nevzniká scénář ani verdikt dne
a nechodí upozornění na chybějící data. O Vánocích, Novém roce a Velkém pátku
je Globex zavřený celý den, o ostatních svátcích se obchoduje do 12:00 CT
(19:00 našeho času). Zkrácená seance končí v 13:00 ET (19:00 našeho času) a
v tu chvíli je i settle a přechod na další expiraci.

**Jen v obchodní době (v1.13, #968).** Signály vznikají výhradně, když se ES/NQ obchodují (neděle 17:00 CT → pátek 16:00 CT, mimo denní pauzu CME 16:00–17:00 CT). Doklad z produkce: 21 z 39 signálů vzniklo se zavřeným trhem a **ani jeden** neměl vyhodnocení — bez barů není z čeho výnos změřit — a hlavně se nedal obchodovat: než trh otevřel, positioning byl jinde. Expirace starších signálů a dopočet jejich výsledků běží dál i o víkendu.

**Empirická gate:** signál z daného typu zprávy se pouští, **až když má bucket n ≥ 30 změřených reakcí, spodní mez úspěšnosti (Wilson LB) > 0,50 a průměrnou reakci aspoň 1 bp** (ADR-0042 — spolehlivý směr s nulovým pohybem není obchodovatelný). Dokud žádný bucket gate neprošel, u dropdownu běží „⏳ sběr dat X %" — aplikace se přiznaně učí, místo aby střílela od boku. Statistiky jsou **režimově podmíněné** (RiskOn/RiskOff/Neutral, gamma ±): když má režimový pohled dost dat, použije se přednostně, jinak se korektně spadne na celkový.

### Obrazovka Stats

| Sekce | Co ukazuje |
|---|---|
| **Korekční epizody sentimentu** (v1.17, #565) | Pokusy vs. negace korekce nálady (viz kap. o stavu RISK ON/OFF): počet, průměrná hloubka v σ a délka per třída, probíhající epizody, tabulka posledních deseti (start, rozhodnutí, třída, hloubka, referenční úroveň). Označeno **předběžné**, dokud není 20 rozhodnutých epizod — parametry jsou zástupné, ne kalibrované |
| **Vlny sentimentu** | Historie RISK ON/OFF vln — hloubka, délka, četnost per směr. Hloubky jsou od v1.11 **v jednotkách σ škály** (#640): řada má dvě éry s různým měřítkem (backfill osciloval v ±0,4, bohatší živý feed dává násobně větší denní součty) a dělení σ(100 seancí) je činí srovnatelnými — 2 σ znamená „dvakrát větší výchylka než běžný den", ať vlna proběhla loni nebo dnes. Surová hodnota zůstává v textu aktuální vlny |
| **Volatilita zpráv** (v1.12, #567) | Denní průměr \|naměřené reakce\| na zprávy (bp, okno 5 min, kontaminovaná okna mimo) s **dlouhodobými pásmy min/průměr/max** přes celou historii (~2 roky). **Proč:** směr a velikost jsou dvě různé informace — SentIndex říká KAM nálada táhne, tenhle index JAK MOC trh na zprávy reaguje; bez pásem nepoznáš, jestli je číslo velké. **Jak číst:** u minima trh zprávy ignoruje (klid), kolem průměru běžný provoz, u maxima panika/euforie (každá zpráva hýbe trhem) — obdoba Fear & Greed, jen rychlejší. Sekce vypisuje i **největší naměřené vrcholy jmenovitě** — musí sedět na známé epizody (5. 8. 2024 VIX spike apod.), jinak ukazatel nefunguje a poznáš to hned |
| **Hit-raty bucketů** | Empirický model reakcí na zprávy: úspěšnost per kategorie × důležitost × překvapení, přepínač **okna reakce** (+5/+15/+30/+60 min) a **režimu** (vše / RiskOn / RiskOff / Neutral / gamma ±), progres ke gate |
| **Výkon setupů** (v1.10) | **Sharpe ratio a equity křivka** simulace: denní ΣR přes všechny symboly watchlistu (jen aktuální mechanika detektoru), anualizovaný Sharpe celkem + za posledních 30 seancí, max drawdown, karta **Všechny setupy — 1 kontrakt** (čistě, hrubě, poplatky), **Účet 50k** (jen obchodovatelné) a **USD simulace** s exekucí micro kontrakty dle kalkulačky (Trading nastavení) včetně nákladů. Od v1.23 vše z celé historie, počítá server (#1319) — dřív jen posledních 200 setupů na symbol. Do 60 seancí varování o malém vzorku — potvrzení cíle Sharpe > 2 vyžaduje 400+ seancí |
| **Setupy per režim** | Úspěšnost šablon T1–T7 rozpadlá podle GEX režimu — které setupy fungují v jakém prostředí (cíl vs. stop, timeouty mimo; celá historie aktuální mechaniky) |
| **Plán opce — track record** (#1749) | Track record plánu opce QQQ ke scénáři dne NQ, zvlášť od scénáře: posouzené plány, mezera a bez opce, po variantách obchody, vyřazené P3 (hypoteticky) a třídy rozpočtu, průběh po vstupu a $ na kontrakt pro výstup v TP1 i držení do TP2; stíny vstup B a test knotem zvlášť. Při ES jen poznámka (plán ze scénáře ES nevzniká, #1790). Detail v kap. 10 „Plán opce QQQ — vyhodnocení a track record“ |
| **Releasy — předem registrované hypotézy** (v1.22, #1296) | Živý stav hypotéz o reakci trhu na ohlášené releasy: **H1** teplejší jádro inflace → za 15 min níž (ES, NQ), **H3** po CPI je ES za 60 min výš (jen ES, do upozornění nejde), **M1** výchylka za 15 min nad běžným dnem u CPI/NFP/FOMC/PPI/PCE (ES, NQ). Sloupce: stav (ověřuje se šedá / ověřeno zelená / zamítnuto červená), živě k/n, 95% interval, další kontrolní bod a historie výzkumu (jen popisně). Počítají se jen releasy od 1. 10. 2026 a rozhoduje se jen při n = 10, 20 a 30: ověřeno = dolní mez intervalu nad 50 %, zamítnuto = horní mez pod 50 % nebo n = 30 bez ověření; kritéria se už nemění a rozhodnutí je konečné — pozdější oprava dat ho nezmění (tooltip nadpisu). U řádku rozbalíš posledních 10 releasů (✔/✘ a výnos či výchylka v bp). Když se data nenačtou, sekce ukáže chybu |
| **Track record** | Mechanické equity křivky strategií (signály, setupy) + drawdown |
| **Latence zdrojů** | Jak rychle který zdroj doručuje zprávy (medián, p90, podíl dávek) |
| **Striky se zasekly / zase jedou** | Část pásma opakovaně nejde opravit (repair kola bez úspěchu) — TWS pro ně přestala dodávat modelGreeks; hint **restart TWS**. Návrat se ohlásí |
| **Drift hlídka** | Alert, když se čerstvá úspěšnost bucketu statisticky rozejde s historickou — model přestává platit (⚠ badge už u přepínače Signály) |
| **Ranní retro pass** | Denní přehodnocení včerejších klasifikací s odstupem |

---

## 11e. Deník tradera a Traders mode

### Deník (sidebar → Deník) — rev. 2: PlayBook a proces

Deník stojí na metodice SMB Capital („The PlayBook"): **hodnotí se proces, ne
P/L** — kvalita setupu a exekuce se známkuje nezávisle na výsledku. Má dva
**profily**: `SMB` (akciový) a `Futures` (ES/NQ — předvyplní se podle
symbolu); profil se ukládá k záznamu a přepíná ve formuláři.

**Typy záznamů:** pozorování / hypotéza / retrospektiva dne (volný text
+ tagy, jako dřív), **obchod** (strukturovaný — viz níž) a **promeškaný
setup** (povinný důvod z číselníku: nevšiml jsem si, nedůvěra, mimo plán,
mimo seanci, risk vyčerpán, váhání — cena váhavosti je pak měřitelná;
u detekovaných setupů se dopočítá, jak by obchod dopadl).

**Strukturovaný obchod**: PlayBook setup (obchoduje se jen to, co je
v playbooku), plán vs. exekuce, **grading setupu A/B/C nezávisle na
výsledku**, grading exekuce, mistake tagy (uzavřený číselník — každá chyba
má spočitatelnou cenu), emoce, failure mode. **PlayBook** je archiv
pojmenovaných setupů (teze, podmínky vstupu, invalidace, management);
vyřazený setup se deaktivuje, nikdy nemaže. Klíče se kryjí se šablonami
detektoru — jde srovnat „co detektor nabídl" s „co jsem vzal".

**Auto-snapshot GEX kontextu**: k obchodu se automaticky uloží poziční mapa
**v okamžiku vstupu** (režim, flip, zdi, vzdálenosti) — jako hodnota, ne
odkaz. Po měsíci tak jde rozlišit „setup nefunguje" od „vzal jsem ho
v podmínkách, ve kterých platit nemohl". Tohle žádný komerční deník neumí.

**Denní rituál**: ☀ ranní plán (předvyplní ho Briefing, kap. 11f) a večerní
**Daily Report Card** — den se hodnotí **po segmentech seance** (Globex noc,
US open +30, dopoledne, odpoledne…), protože degradace výkonu odpoledne se
v denním průměru schová. Segmenty jsou tatáž okna jako v grafu a presetech.

**Futures vrstva** (profil Futures): automatický **tag seance** z času
záznamu, **R v bodech** (1 R znamená totéž na ES i MES — v dolarech by růst
size maskoval degradaci skillu), volatilitní režim (ADR-0028), makro tag,
kontrakt/roll.

**Statistiky (obrazovka Stats)**: win rate, profit factor, **expectancy**,
Σ bodů, histogram R, plánované vs. realizované R:R; řezy per setup, per
seance, per GEX režim; **cena chyb** (kolik R stojí každý mistake tag)
a „nabídl a přeskočil" u promeškaných.

**Rychlý vstup**: ✎ u Replay (aktuální minuta), **Shift+klik do grafu**
(minuta pod kurzorem), ☀ z Briefingu. Fulltext hledání a export MD zůstávají.

### Traders mode (Settings → Trading)

Přepínač **vrstev pro aktivní obchodování** — informací, které nepotřebuješ
ke čtení positioningu, ale k exekuci. Default vypnuto; když se vrstvy osvědčí,
přepínač zmizí a stanou se standardní součástí aplikace. Dnes pod něj patří:

- **Značky deníku ✎ na časové ose grafu** — každý záznam se ukáže u horní
  hrany v minutě, ke které se vztahuje (víc záznamů v minutě = jedna značka
  s počtem); klik na značku otevře Deník. V Replay tak vidíš své tehdejší
  poznámky v kontextu toho, co graf ukazoval.
- **Expected move dne (EM ±)** — dvě modré čárkované linie: spot referenční
  minuty ± cena ATM straddlu (mid call + mid put). Referenční minuta je první
  minuta US seance; před openem se ukazuje průběžný odhad označený
  „(pre-open)" a openem se zamkne. Cenovka horní linie nese EM v bodech
  a **vyčerpání pásma v %** (50 % = uprostřed, přes 100 % = trh už ušel víc,
  než opce ráno naceňovaly). Hranice čti spolu se zdmi — zeď těsně za EM
  hranicí je silná konfluence.
- **Referenční úrovně** — tlumené tečkované linie **ONH/ONL** (overnight
  high/low do US openu; před openem s příponou „běží"), **PDH/PDL** (extrémy
  předchozí obchodní seance — v pondělí pátku, po svátku dne před ním) a **VWAP** (objemem vážený průměr dne jako křivka).
  Smysl vrstvy: konfluence — zeď sedící na PDH je jiná informace než zeď
  v prázdnu, protože PDH sleduje i zbytek trhu.
- **Chip relativní síly ES vs. NQ** v hlavičce — normalizovaný spread od US
  openu v procentních bodech („RS NQ vede · ES−NQ −0,46 pb"); kladný spread
  = ES silnější. Funkce na zkoušku — když se neosvědčí, zmizí bez následků.

### Kalkulačka velikosti pozice (u karty setupu)

V Settings → Trading nastav **velikost účtu (USD)** a **riziko na obchod
(%)** — ukládají se jen v prohlížeči, na server nikdy neodcházejí. Karta
setupu pak pod RRR ukazuje řádek typu `riziko 50 $ (1 %) · stop 8 b →
ES 0× · MES 1×`: počet kontraktů = riziko / (stop v bodech × hodnota bodu),
vždy zaokrouhleno dolů, vedle plného kontraktu i micro varianta (MES/MNQ).
Nezávisí na Traders mode — je součástí karty setupu.

Od v1.19 vedle toho běží **serverový sizing** (#1185, kap. 18) — ten počítá
s účtem 50 000 $ v jednotkách aplikace a rozhoduje, zda je setup vůbec
obchodovatelný; kalkulačka v prohlížeči zůstává jako rychlý přepočet na tvůj
reálný účet a mikro kontrakty.

**Stop vůči volatilitnímu režimu (v1.11).** Pod kalkulačkou je druhý řádek:
`stop = 20 % rozsahu · režim normální (p54)`. **Proč tu je:** stejný stop
v bodech je v jiném volatilitním režimu úplně jiný obchod — stop 8 b je
v klidném dni rozumný odstup, v krizovém dni šum, který vystřelí každý
zákmit. Řádek přepočítává stop na podíl **typického denního rozsahu**
(vol režim z karty Volatilita, kap. 11f) a ve **zvýšené/krizové** volatilitě
se zvýrazní s ⚠. **Jak číst:** vysoké procento = konzervativní stop (menší
pozice, víc prostoru), nízké jednotky procent ve zvýšeném režimu = stop
těsnější než obvykle — zvaž menší pozici, nebo širší stop s micro kontrakty.
Řádek NIC nemění automaticky, jen ukazuje; bez spočteného vol režimu se
nekreslí (žádné dosazování „normálu").

---

## 11f. Ranní briefing (sidebar → Briefing)

Plán dne na jedné obrazovce před US openem — čistá kompozice dat, která už
aplikace sbírá; nic se tu nepočítá nově. Obnovuje se každou minutu, v hlavičce
běží **odpočet do US openu** (9:30 New York, DST-korektně).

![Ranní briefing s kartou Volatilita](img/briefing.jpg)

| Karta | Co ukazuje |
|---|---|
| **Shrnutí dne** (v1.16, #1090) | Přes celou šířku nahoře. **Trend a směr** (čtení z karty Trend); **Verdikt dne** — *Spíše LONG den / Spíše SHORT den / Bez převahy / Počkat na tisk* z hlasování s pevnými vahami (ADR-0035 §3: trend vyšších TF ±2, nižších ±1, tendence ±1/±2, potvrzený sentiment ±1, overnight vs. včerejší close ±1, ΔOI ±1 při převaze ≥ 10 %, gamma: negativní +1 ve směru trendu, pozitivní táhne skóre k nule — **po útesu ≥ 50 % gammy minulé seance nebo ve stavu tenká mapa pozitivní gamma nehlasuje** (v1.18, #1241: tenká gamma netlumí; v1.21, #1245: při souběhu útesu a tenké mapy je to jeden nulový hlas s oběma důvody, ne dva); práh ±3) — každý hlas má vypsaný důvod, chybějící data = nulový hlas „bez dat"; High-impact zpráva před US openem = „Počkat na tisk". **Úrovně obratu** — jeden seznam podle vzdálenosti od ceny: gamma (flip, zdi, těžiště), PDH/PDL/PDC, ONH/ONL, ±EM, denní EMA20; role odpor/podpora, konfluence úrovní do 0,1 % ceny. **Zprávy dne** — čas v Praze, směr překvapení z konvence řady („nad konsensem = risk-off"), typická velikost z naměřených reakcí kategorie (medián \|ret\| v 5/15/60 min, n), nebo poctivé „bez měřené reakce". Verdikt je **heuristika** a **počítá a ukládá ho engine** (#1595), ne Briefing — pro každou obchodní seanci a symbol, který engine sbírá (dnes ES a NQ), bez ohledu na to, jestli máš Briefing otevřený: od začátku seance (17:00 CT předchozího dne = 0:00 našeho času) každých 5 min, posledních 15 min před US openem (9:30 ET = 15:30 našeho času) každou minutu; v týdnech, kdy se USA a Evropa liší v přechodu na letní čas, jsou oba časy o hodinu jinak. Platí **poslední stav před openem**; od openu je verdikt zmrazený, protože se hodnotí pohyb od openu a hlas overnight by už nesl jeho část (#1585). Vstupy: **včerejší close (PDC) = close k settle předchozí obchodní seance** (16:00 ET, zkrácená seance 13:00 ET; v pondělí pátek), cena = živá cena enginu, gamma a ΔOI z **aktivní expirace enginu** — ne z expirace zvolené v hlavičce; při jiné zvolené expiraci se hlasy gammy a ΔOI mohou lišit od karet Režim a úrovně a ΔOI přes noc. Briefing verdikt **nepočítá, jen ukáže uložený řádek** (obnova každou minutu): před openem **předběžný** — „engine ho přepočítává každých 5 min, od 15:15 každou minutu; platí poslední stav před openem 15:30" a stáří („uloženo 15:25, před 3 min"); po openu **zmrazený** — „poslední zápis 15:29", bez živého přepočtu (ani „Počkat na tisk" se po vyjití zprávy nezmění). Když enginu chyběl některý vstup (výpadek čtení API, po restartu ještě bez levels nebo tendence, od mechaniky v6 i živá cena — „spot: poslední cena … stará N s“, #1600), karta to řekne: „předběžný, neúplný (chybí: gamma útes: HTTP 500) …" nebo „zmrazený, neúplný (chybí: …)"; úplný výpočet neúplný řádek přepíše, neúplný úplný nikdy. Bez řádku: „Verdikt zatím nevznikl" (seance běží), po openu viditelná mezera „Verdikt pro tuto seanci nevznikl" — nic se nedopočítává. Víkend a svátek NYSE: „Verdikt se nevydává — … není obchodní seance" (#1309). Symbol, který engine nesbírá (ad-hoc pohled, symbol nad limitem instrumentů): „Engine pro tento symbol verdikt nepočítá". Chyba čtení je výslovná, s kódem („Verdikt se nepodařilo načíst (HTTP 503)"), ne „bez verdiktu". Řádky do seance 16. 10. 2026 ukládal Briefing (jen když byl před openem otevřený, s PDC z poslední minuty Globexu), od 19. 10. engine — oboje pod verzí pravidel 3 (ADR-0035, dodatek 2026-10-17); zpětně se nic nedopočítává. Pět řádků z 9. 9.–2. 10. 2026 vzniklo nebo se přepsalo ještě po openu — track record je nepočítá (jejich hlasy už viděly část hodnoceného pohybu), ve výpisu zůstávají. Track record ukazuje **jen aktuální verzi pravidel** (od mechaniky v6 verze 4, předtím 3; Stats ji vypíše jako „Jen aktuální verze pravidel (v4)“, #1632): výsledky starších pravidel o současných nevypovídají, takže se nesčítají a po změně verze začíná track record od nuly (data zůstávají). Engine po settle doplní výsledek (pohyb US open → settle v bodech i v EM, zásah verdiktu); track record je ve **Stats → Verdikt dne** (zásah per verdikt, souhlas per složka hlasování, Wilsonova dolní mez, brána n ≥ 30 seancí); váhy se mění jen dodatkem ADR (#1091). Tlačítko ☀ dává tytéž řádky do plánu v deníku; verdikt bere z uloženého řádku i s označením předběžný / zmrazený a časem zápisu, bez řádku ho vynechá — nikdy ho nepočítá. |
| **Ranní checklist** (v1.18, #1241) | Sedm bodů, které 21. 9. 2026 (trendový den po kvartálním OPEX, NQ +580 b od 15:30) měly odpověď v datech, ale byly roztroušené po panelech: **útes gammy** minulé seance (≥ 50 % = den rozsahu, ne pinu), **stav mapy** (v1.21, #1245: tenká mapa = nic netlumí a nic nepinuje, setupy od zdi a pin vynechat; „—" = engine stav nevyhodnocuje, od mechaniky v6 i minuta bez živé ceny, #1657), **vyšší TF trend** (bias dne), **nejbližší zeď s dominancí** (< 25 % = slabá zeď → průraz pravděpodobnější než odraz), **gap vůči PDC a flipu** (≥ 0,4 % a držení = komprese před průrazem ve směru gapu), **tendence a Max Pain** (váhu mají až posledních 90 min do expirace; přes den jen informace, dokud se mapa hýbe), **riziko** (max 50 $ / obchod, −100 $ = konec dne, 15 min pauza po stopu, max 4 obchody). ▲ = signál pro dnešek, ● = sledovat, ○ = v normálu, — = bez dat. Viz kap. 21b. |
| **Scénář dne → plán opce QQQ** (#1746) | Pod scénářem NQ karta plánu opce QQQ: opce s kotacemi 9:15 a 9:31, vstup A, cíle, exit, P5, průběh živě a výsledek po close, graf plánu; varování, když není nastaven účet plánu. U ES jen věta #1790. Detail v kap. 10 „Plán opce QQQ — karta v Briefingu“ |
| **Trend** (v1.16, #1089) | Trend podkladu **shora dolů**: týden, den, 4h, 1h, 15m — per timeframe struktura trhu (HH/HL = rostoucí, LH/LL = klesající) a EMA20/EMA50; ● = struktura i EMA souhlasí, ○ = jen jedna z nich. Nad tabulkou čtení pro den: vyšší TF (týden, den) určuje směr, nižší načasování — souhlas = obchodovat ve směru, nesoulad = nižší TF korigují, čekat na návrat. Počty svíček W 80, D 120, 4h/1h/15m 120 — táž tabulka jako verdikt dne v enginu (#1595); hlasy trendu v uloženém verdiktu jsou ale stav před openem, karta je živá. Málo svíček = „málo dat", nic se nedosazuje. Metoda v ADR-0035. |
| **Režim a úrovně** | Pozitivní/negativní gamma + poloha ceny vůči flipu; flip, call/put wall, těžiště |
| **Volatilita** | Volatilitní režim dne, expected move a jak často EM drží — viz níže |
| **Včera a overnight** | Včerejší settle a rozsah, overnight rozsah (do US openu), aktuální cena. „Včera" je **předchozí obchodní seance** (v pondělí pátek, po svátku NYSE den před ním; datum v závorce). „Včerejší settle" = PDC: close poslední minuty před settle 16:00 ET (zkrácená seance 13:00 ET), stejně jako u verdiktu dne; rozsah = extrémy celé Globex seance. Chybí-li v seanci minuty RTH (výpadek dat, chybějící partice), je u settle i rozsahu „—", ne poslední cena overnightu ani starší seance (#1596). Tutéž seanci berou gap v Ranním checklistu, PDH/PDL/PDC v Úrovních obratu, PDH/PDL v grafu i kontext záznamu v deníku. |
| **Gamma dnes a přes týden** | Chip „dnes odpadá X % gammy" (kap. 14) + Forward GEX útesy dalších dnů týdne |
| **Makro kalendář dne** | Dnešní plánované eventy (významné napřed, ❗ = importance ≥ 3) |
| **ΔOI přes noc** | Změna call/put OI vs. předchozí archivovaný **obchodní** den + top strike movers. V pondělí proti pátku, o víkendu pátek proti čtvrtku (do #1309 se pondělí srovnávalo s nedělí, jejíž archiv nese už pondělní čísla → ΔOI ≈ 0). Počítají se jen striky, které nesou oba archivy — strike mimo včerejší obálku není „nové OI", ale neměřený; součty OI jsou celé |
| **Sentiment** | Stav RiskOn/RiskOff/Neutral per instrument (ES, NQ) |

### Karta Volatilita a volatility box

**Proč tu je:** stejný stop v bodech je v jiném volatilitním režimu úplně
jiný obchod — a dlouhé klidné trhy umí špatné návyky maskovat měsíce.
Karta nutí před seancí **vědomě potvrdit, v jakém prostředí se dnes hraje**;
říká TYP dne (jak velké pohyby čekat), nikdy směr.

Jak číst jednotlivé řádky:

- **Režim (rozsah)** — percentil včerejšího denního rozsahu ve vlastní
  2leté historii instrumentu (nízká < p25 < normální < p60 < zvýšená
  < p85 < krizová). Není to VIX: měří se rozsah TOHOTO instrumentu proti
  jeho vlastní minulosti, takže čtení je stejné pro ES i NQ. „Zvýšená"
  a výš ⇒ širší stopy, menší pozice, rychlejší cíle. Historie má jen
  obchodní dny: svátek NYSE se zkráceným Globexem (Thanksgiving, Juneteenth)
  ani víkend se do režimu ani IV percentilu nezapisují (#1906), zkrácený
  rozsah by se jinak počítal jako klidný den.
- **Expected move** — očekávaný denní pohyb ±X bodů z ceny ATM straddlu
  (kolik trh reálně platí za dnešní pohyb; stejná hodnota jako EM± linie
  v Traders mode, kap. 11e). Před openem jde o průběžný odhad z overnight
  kotací, openem se zamkne. Údaj v % spotu je srovnatelný napříč dny.
  Jak často pásmo drží, ukazuje řádek „EM respekt" pod ním — a od v1.15
  (#876) víme, že to řídí volatilitní režim, ne gamma režim: v nízké
  volatilitě close skončí uvnitř EM v ~94 % seancí, ve zvýšené a krizové
  v ~36 %, zatímco negativní vs. pozitivní gamma dává 70 % vs. 64 %
  (rozdíl v šumu). Dotyk hrany přijde v 86 % dnů, takže pásmo čti jako
  „kde se dnes obchoduje", ne jako zeď; podrobně kap. 18.
- **IV percentil** (v1.11) — kolik dnů v klouzavém roce mělo NIŽŠÍ implied
  volatilitu (30d IV index opcí na index SPX u ES a NDX u NQ, řada z IBKR
  s roční historií, ADR-0066). Je to
  implied protějšek řádku „Režim (rozsah)": režim měří, jak velké pohyby
  BYLY, IV percentil, jak velké pohyby trh OCEŇUJE do budoucna. Vysoko
  (p80+) = trh platí za pohyb neobvykle mnoho — typicky před událostmi
  a v nervózních trzích; nízko (p20−) = prémie levné, trh je klidný
  (complacent). Neříká směr. V tooltipu je i **IV Rank** (poloha mezi
  ročním minimem a maximem — číslo známé z retail platforem; percentil
  je robustnější, jeden spike ho nezkreslí) a křížová kontrola z
  tastytrade (jiná konstrukce indexu, čísla se záměrně nemíchají).
  Stejná hodnota je i **informačním štítkem v hlavičce** („IV p11") vpravo
  vedle chipu sentimentu (od v1.12; jen tooltip — kurzor s otazníčkem jako
  u gamma režimu, žádná klikací akce): režim/tendence/sentiment říkají SMĚR a TYP obchodu,
  IV percentil říká, jak draho je dnešek oceněný. Tooltip chipu nese
  orientační pásma: **p0–20** prémie levné, trh čeká malý pohyb (úzké EM;
  klid umí podcenit riziko) · **p20–50** běžné pásmo · **p50–80** zvýšené
  očekávání, prémie dražší · **p80–100** drahá prémie, stres kolem událostí
  (široké EM). Hranice jsou vodítko, ne signál — p1 tedy čti jako „očekávaný
  pohyb u ročního minima", ne jako pokyn něco udělat.
  **Zdroj (od 31. 12. 2026, #1905, ADR-0066):** IV opcí na index SPX (pro ES)
  a NDX (pro NQ). Historickou IV opcí na futures IBKR nepodporuje: dřívější
  řada z front future byla kvantovaná po ~4 p. b. a nesla nesmyslné hodnoty,
  proto byl údaj od 29. 11. do 31. 12. 2026 skrytý („IV —“). Indexová IV
  zastupuje IV opcí na ES/NQ: úroveň se shoduje s vlastní ATM IV z archivu OI,
  pohyb s IV z tastytrade (korelace 0,99 u ES, 0,91 u NQ).
- **Prémie (IV − HV)** (v1.12, #875) — spread percentilů: **IV percentil**
  (co trh do budoucna OCEŇUJE) minus **percentil realizovaného rozsahu
  seance** (co se reálně DĚJE, řádek „Režim"). **Proč z pohledu tradera:**
  „rich" prémie znamená, že trh platí za hedge víc, než kolik se hýbe —
  typicky intenzivnější dealer hedging flow kolem zdí (tlumící mechanika
  gammy má víc paliva); „cheap" při vysokém realizovaném rozsahu znamená,
  že trh pohyb podceňuje — pozor u průrazů. **Jak číst:** řádek nese verdikt
  a hodnocené číslo („rich: spread +45 p. b.") — pásma platí pro TEN rozdíl,
  ne pro IV ani HV samostatně (ty mají vlastní řádky výše a řádek je záměrně
  neopakuje); rozklad spreadu je v tooltipu. Rich ≥ +20 p. b., neutrální ±20,
  cheap ≤ −20; je to **kontext dne, ne signál** — neříká směr
  ani vstup. Typické kombinace: rich × negativní gamma = nervozita se platí
  i žije (momentum prostředí), cheap × pozitivní gamma = klid oceněný jako
  klid (fade prostředí). **Limity:** obě strany jsou percentily různých
  veličin (30d implied index vs. rozsah jedné seance), spread je heuristika
  a práh ±20 p. b. vědomá volba — menší rozdíl je šum percentilů. Bez IVR
  nebo vol režimu řádek poctivě říká „bez dat", nic se nedosazuje.
- **EM drží** — kalibrace důvěry: v kolika % posledních seancí skončil
  close uvnitř pásma EM (teoreticky ~68 %; skutečné číslo měří engine
  po každém settle). Vyšší číslo ⇒ fade od hranic pásma má statistiku
  na své straně; časté průrazy ⇒ pásmo dnes číst opatrněji. Statistika
  se sbírá průběžně — dokud je vzorek malý, karta to poctivě přizná
  místo dosazování „normálu".

Chybí-li data (málo vzorků, chybějící ATM kotace), karta říká proč —
prázdné pole nikdy neznamená „v normálu".

Tlačítko **„☀ Založit ranní plán do deníku"** předvyplní záznam deníku
(kap. 11e) kostrou plánu — režim, úrovně, **volatility box** (řádek
Volatilita + odškrtávací položka „riziko přizpůsobeno režimu"), včerejšek,
overnight, odpad gammy a prázdná „Teze dne" k doplnění. Checkbox je rituál
po vzoru „musím si odškrtnout volatility box, jinak obchod neudělám":
je v kostře VŽDY, i když data chybí — potvrzení, že jste o volatilitě
přemýšleli, není závislé na tom, jestli ji zrovna bylo z čeho spočítat.
Ranní rituál: otevřít Briefing → projít karty → ☀ → dopsat tezi.

---

## 11g. Trendový den po expiraci — co bylo vidět a na co se dívat (v1.18, #1241)

Poučení z **pondělí 21. 9. 2026** (první seance po kvartální expiraci 18. 9.):
NQ šlo od 15:30 z 30 220 na 30 800 (+580 b) prakticky bez pullbacku, ES
7 760 → 7 842. Aplikace měla všechny signály, ale verdikt dne byl „bez převahy",
tendence hlásila short a v RTH nevznikl jediný long setup na NQ.

![Zdi s dominancí (Vrstvy → Zdi + 2. zeď)](img/graf-zdi-dominance.png)

**Co v datech bylo před openem**

| signál | kde v aplikaci | hodnota 21. 9. 15:30 | co znamená |
|---|---|---|---|
| útes gammy z pátku | Briefing → Ranní checklist; Stats → gamma útes | ES 83 %, NQ 44 % (OPEX) | struktura, která držela cenu, zmizela — den rozsahu |
| vyšší TF trend | Briefing → Trend | týden/den rostoucí | bias LONG |
| gap-and-hold | Graf: cena vs. PDC a flip | +210 b nad pátečním settle, nad flipem, 2,5 h komprese těsně pod call zdí 30 300 | připravený průraz |
| dominance zdi | Graf: cenovka zdi („Call zeď 30300 · 18 %") | 18 % (běžně 35–56 %) | slabá zeď = průraz, ne odraz |
| zeď u okraje obálky | Graf: cenovka zdi nebo flipu s „⚠ u okraje“ (#1940) | call wall ES 3. 12. 2026 v 133 minutách RTH | skutečná zeď může ležet dál za okrajem, odraz od ní není opora |
| mapa se hýbe | Graf: čára call zdi po openu | 30 300 → 30 450 → 30 500 → 30 650 za 60 min | momentum, ne pin — pullbacky jsou vstupy, ne důvod k fade |

**Co aplikace řekla špatně (a co je od v1.18 jinak)**

- Verdikt dne „bez převahy": hlasy tendence −1, ΔOI put −1 a „pozitivní gamma tlumí" −1
  vyrušily trend +3. Nově po útesu ≥ 50 % gamma nehlasuje. Hlas ΔOI put −1 navíc
  srovnával pondělí s nedělí; proti pátku by u ES (0DTE) vyšel call +1 (#1309).
- Tendence short/strong short při +400 b: hlasy „poloha mezi zdmi" a „Max Pain" jsou
  mean-reversion. Nově poloha nehlasuje u zdi s dominancí < 25 % nebo u zdi, která se
  za 30 min posunula ve směru ceny; Max Pain hlasuje jen ≤ 90 min do close.
  Od mechaniky v6 (#1403, tendence verze 5) poloha mezi zdmi do skóre nevstupuje
  vůbec (váha 0, revize vah 14. 9.–16. 10. nenašla edge, #1113) a Max Pain po settle
  nehlasuje (#1584).
- Setup T3 „Max Pain pin" short s cílem 934 b pod cenou: nově jen do vzdálenosti
  šířky pásma zdí.
- Briefing v pondělí „overnight bez dat": PDC je nově settle poslední RTH seance
  (close k 16:00 ET, po zkrácené seanci k 13:00 ET), ne poslední minuta nedělního
  Globexu. Do #1595 to platilo jen pro automatický scénář v enginu — verdikt v Briefingu
  bral dál poslední Globex minutu a v pondělí hlasoval „bez dat"; od seance 19. 10. 2026
  verdikt počítá jen engine. Od #1596 berou stejné PDC i karta Včera a overnight,
  gap v Ranním checklistu, PDH/PDL/PDC v Úrovních obratu, PDH/PDL v grafu a kontext deníku
  (dřív předchozí uložený den — v pondělí neděli — a jeho poslední Globex minutu).

**Ranní checklist (kartu najdeš v Briefingu nahoře)**

1. Útes gammy minulé seance ≥ 50 % ⇒ čekej rozsah, fade zdí až po potvrzení.
2. Vyšší TF trend = bias dne; proti němu jen s potvrzením (tendence otočená
   ≥ 15 min + cena za těžištěm) a polovičním sizingem.
3. Nejbližší zeď a její dominance: pod 25 % je zeď slabá — vstup na 5min akceptaci
   za zdí, stop pod konsolidaci, cíl další zeď.
4. Gap ≥ 0,4 % a držení nad flipem = komprese před průrazem ve směru gapu.
5. Po průrazu sleduj čáru zdi: dokud se posouvá za cenou, pullbacky k EMA20 jsou
   vstupy (T7). Fade až když se zeď zastaví a dominance vzroste.
6. Tendenci a Max Pain ber přes den jen jako informaci; váhu mají posledních 90 min.
7. Riziko v $ před vstupem (max 50 $), −100 $ = konec dne, 15 min pauza po stopu,
   max 4 obchody (z review #1188).

**Kde zapnout zdi:** Graf → **Vrstvy** → *Zdi* (call/put čára s cenovkou a dominancí
v %) a *2. zeď* (tečkovaně); dropdown **Walls** (Peak / Smooth / Ridge) kreslí zelené
pásy zdí v heatmapě. Když cena „uteče" z grafu (uživatelem přiblížený rozsah),
ikona ↻ vpravo nahoře v grafu vrátí automatický rozsah.

## 12. IBKR Console — zrušena (sloučeno do Settings)

Obrazovka je od srpna 2026 pryč: nenesla nic unikátního a navíc posílala
enginu rozepsané hodnoty při psaní (bez tlačítka Uložit). Kde co najdeš teď:

- **Editace host/port/client ID** — Settings → IBKR (s konceptem a Uložit).
- **Stav spojení, účet, Greeks X/Y, repair fronta, lines %** — Settings →
  **Stav enginu** (read-only) a stavová lišta dole (kap. 15).
- **Log událostí** — sbalená sekce pod Stavem enginu; je to záznam událostí
  **v prohlížeči** (po obnovení stránky prázdný), serverové logy jsou
  v kontejnerech (ADMIN-MANUAL).

---

## 13. Settings

Formulář se vyplní, zkontroluje a odešle tlačítkem **Uložit** — rozepsaná
hodnota se do enginu nedostane (dřív se ukládalo po každé klávese, což při
psaní „150" poslalo do enginu i „1" a „15"). Výjimkou je téma Dark/Light,
které se přepne hned.

| Sekce | Položky |
|---|---|
| **IBKR** | Host, port (7496 live / 7497 paper; IB Gateway 4001 / 4002), client ID. Změna po Uložit platí **hned** — engine se přepojí do sekund i ve chvíli, kdy spojení nemá a teprve ho hledá (v1.13, #992; dřív až do 5 min). Hodnota uložená tady **přebíjí `.env`** — kdo mění port v `.env`, musí ho změnit i tady (viz ADMIN-MANUAL) |
| **IBKR na serveru** (#2027) | Jen na serveru (stroj se službou IB Gateway), na PC se sekce neukazuje. Přepínač **IBKR na serveru: zapnuto / vypnuto** s potvrzením: vypnuto = Gateway na serveru stojí, server jede jen přes tasty a na telefon nechodí žádosti o IB Key; zapnutí Gateway spustí a na telefon přijde push IB Key. Server jede na druhém username a market data z IBKR bere až po zaplacení jeho subskripce. Řádek **Gateway: … · od D. M. HH:MM** (čas poslední změny) se obnovuje každých 5 s, dokud jsou Settings otevřené: *běží, přihlášená* · *přihlašuje se — potvrď push IB Key na telefonu (push 1/3)* · *čeká na přihlášení — IB Key nepotvrzen ani na 3. pokus, server jede přes tasty* · *neodpovídá — při otevřeném trhu ji služba po 10 min restartuje*, po neúspěšném restartu *restart nepomohl — přihlas ji znovu* · *stojí — IBKR na serveru je vypnuté* · *stojí — stroj jen prohlíží, IBKR drží aktivní stroj* · *chyba služby: …*. Tlačítko **Přihlásit IBKR na serveru** jde jen, když Gateway přihlášená není (přihlašuje se, čeká na přihlášení, neodpovídá, chyba); po potvrzení spustí Gateway znovu, přijde push IB Key a předchozí nepotvrzený propadne. Potřebuje API token ze sekce Záloha. Pod tlačítkem průběh posledního přihlášení: *odesláno — čeká na službu Gateway* → *probíhá: push IB Key 1/3* → *hotovo* nebo *selhalo* s důvodem. Sekce funguje i v roli prohlížení |
| **Engine (IBKR pipeline)** | **Rozsah strikes (± body od spotu)** — engine si změnu přebere do 5 minut za běhu a rozšíří sbírané pásmo (max 400; vidět vzdálená křídla à la pojistky hluboko OTM), velikost dávky subskripcí, retence dat (dny), disk limit (GB). *Šířka hot zóny* zmizela (v1.14, #1006) — přepínač nic neřídil |
| **Stav enginu** | Read-only stav: spojení + port (při výpadku IBKR i **„bez spojení X min"**, #770), účet (paper), **Zdroj dat** (v1.13, #950: `řetěz ibkr · spot ibkr`, při fallbacku upozornění, že běží tastytrade), řádek **IBKR** se stavovým tlačítkem (v1.16, #1108: zelené **Připojeno · IBKR**, oranžové **Přepojuji…** zamčené do odpovědi enginu, červené **Odpojeno — přepojit**; stav je podle enginu, ne podle kliknutí, zelená i červená jsou klikatelné) + co provider dodává a **badge aktivního zdroje řetězu/spotu** (u druhého „záloha“) + čas posledního požadavku, řádek **Cum Δ** (v1.14, #615: zdroj znaménka `midpoint`, od mechaniky v6 `aggressor` — znaménko jen z tisků se stranou od burzy, minuta bez tisků je mezera, ADR-0057; per symbol podíl objemu, který v dnešním dni přišel z tisků se stranou od burzy, a v závorce týž podíl z celého přírůstku objemu včetně struktury — pravdivý ukazatel pokrytí místo dřívější „šířky hot zóny“; „—“ = podíl se neměří, např. bez spárovaného objemu za fallbacku řetězu, #1632; zdroj určuje mechanika enginu, v Settings se nepřepíná), Greeks X/Y + repair fronta, OI řetězu, lines %, **chyby subskripce** (v1.10: za hodinu · od startu · rozbalovací výpis posledních záznamů; půlnoční náraz resubskripce nové seance je označen „přechod seance" a alert nespouští), křížová kontrola feedů + sbalený log událostí prohlížeče (náhrada zrušené IBKR Console) |
| **Tastytrade** (v1.10) | Read-only blok pod stavem enginu — DXLink spojení + reconnecty + čas posledního eventu, počet subskripcí s pokrytím quotes/greeks/OI, řádek **tastytrade** se stavovým tlačítkem a badgem zdroje (v1.16, #1108; obě větve běží záměrně souběžně — IBKR primární, tastytrade OI fill, tisky, extended expirace a záloha řetězu/spotu), trade printy (přijaté a zaznamenané do učicích dat). Blok se ukazuje, jen když větev běží |
| **Alerty** | **Hlásit chyby subskripce market dat** — zapnuto; vypni, pokud ti hlášky o odmítnutých kontraktech nevyhovují (viz alert *Chyba subskripce* v kap. 14) |
| **Trading** | **Traders mode** — přepínač trading vrstev (viz kap. 11e); **velikost účtu + riziko na obchod** pro kalkulačku pozice u setup karty. Vše jen v prohlížeči, na server neodchází |
| **Plán opce QQQ — účet** (#1746) | Dva parametry plánu opce QQQ ze scénáře dne (ADR-0062 K2 A): **Velikost účtu ($)** a **Rozpočet na obchod — max. čerpání P4 ($ na kontrakt)**. Bez výchozí hodnoty, prázdné pole = nenastaveno a plán pak (chybí-li kterákoli) dá „neobchodovat — rozpočet nenastaven“. Platí kladné číslo (i s desetinnou čárkou), jinak pole ukáže chybu a Uložit nejde; chybu serveru sekce vypíše. Ukládá se tlačítkem **Uložit účet plánu** na server, jen změněné pole; hodnoty se nelogují. Plán je čte při vzniku (9:15 ET, plán sestavený až v 9:31 ET v 9:31), živé upozornění a vyhodnocení aktuální |
| **Vzhled** | Téma **Dark/Light** (přepne se ihned), jazyk |
| **Seance** | Historické pole (JSON) — markery seancí se nově generují **automaticky** z časů světových burz; checkbox Sessions v grafu |

> **Sekce Engine se týká výhradně IBKR.** Velikost dávky je odvozená od
> limitu tvého IBKR účtu (100 market data lines — ADR-0001), rozsah strikes
> řídí rotační sweep přes IBKR. **Tastytrade** je od v1.9 plnohodnotná záloha (cena podkladu i celý
> řetěz při výpadku IBKR, doplňování OI) — její stav ukazuje read-only blok
> výše; konfigurace (OAuth tajemství) zůstává v `.env` a vyžaduje restart
> enginu (viz ADMIN-MANUAL).

### Ruční přepojení k IBKR / tastytrade (v1.13, #950)

![Settings → IBKR a Stav enginu s tlačítky Přepojit IBKR / Přepojit tastytrade](img/settings-prepojit.png)

Zaseknuté spojení šlo dřív řešit jen restartem kontejneru enginu, který shodí
i sběr dat. Nově jsou v **Settings → Stav enginu** tlačítka **Přepojit IBKR**
a (v bloku Tastytrade) **Přepojit tastytrade**:

- Klik vyžádá potvrzení — přepojení je **~1–2 min díra ve sběru**, takže se
  nesmí spustit omylem během seance. **Volej ho jen mimo US RTH**, pokud to
  není nouze.
- Když opční kotace a Greeks nechodí ani po přepojení, tlačítko nepomůže,
  pomůže až **Reconnect nebo restart IB Gateway** (NQ 24. 11. 2026: dvě
  přepojení API data nevrátila, restart Gateway ano; #1880). Radí to i alert
  „IBKR nedodává Greeks …“.
- Po potvrzení se u tlačítka objeví „vyžádáno v HH:MM — engine se přepojí do
  minuty"; IBKR se odpojí a supervisor se připojí znovu (včetně restartu
  pipeline), tastytrade zavře DXLink socket a znovu se přihlásí i se všemi
  subskripcemi.
- Graf IBKR naskočí hned po navázání spojení, s celým řetězem a doplněnou
  historií (#1884). Když se IBKR do 60 s nevrátí, pipeline vzniknou
  z posledního známého řetězu a dat z tastytrade (degradovaný start, #1153),
  po rollu front kontraktu nebo po dlouhém výpadku IBKR z definic tastytrade (#1986).
- Rozhoduj se podle řádku **Zdroj dat** nad tlačítkem: když ukazuje `tasty`,
  IBKR data nedodává a přepojení IBKR je na místě; když je vše `ibkr` a graf
  přesto stojí, zkus nejdřív tastytrade.
- Uložení nastavení IBKR **beze změny hodnot nepřepojuje** — na to je právě
  tohle tlačítko.

**Stavová tlačítka (v1.16, #1108).** Tlačítka mají barvu a text podle toho,
co hlásí engine — ne podle toho, na co jsi klikl:

- 🟢 **Připojeno · IBKR** / **Připojeno · tastytrade** — spojení běží;
  tlačítko zůstává klikatelné (nouzová páka i na připojeném spojení).
- 🟠 **Přepojuji …** — zamčené: buď engine sám hlásí přepojování, nebo běží
  okno po kliknutí (max. 2 min), které se zavře, jakmile engine spojení
  prokazatelně přepojí (odpadne a vrátí se, u tastytrade vzroste čítač
  reconnectů). Kdyby engine mlčel, tlačítko se po okně odemkne samo.
- 🔴 **Odpojeno · … — přepojit** — spojení neběží, klik ho zkusí obnovit.

Vedle tlačítka je, co provider právě dodává: **řetěz ✔ aktivní / záloha**
a **spot ✔ aktivní / záloha** podle skutečného zdroje (fallback #614),
u IBKR navíc bary a OI archiv, u tastytrade OI fill, tisky (Cum Δ), extended
expirace a ad-hoc pohledy. **Obě spojení běží záměrně souběžně** — tlačítka
nevybírají zdroj dat, jen obnovují spojení. Bez rozepsané hlášky ukazuje řádek
čas posledního požadavku (přežije refresh, razítkuje ho server).

![Settings](img/settings.png)

Light téma:

![Light téma](img/light.png)

---

### Záloha a API token

![Settings → Záloha během úplné zálohy](img/settings-zaloha.png)

- **Úplná záloha (data + databáze + nastavení)** (#1801) — jeden balíček `.tar`
  (přes 10 GB) se vším, co není v gitu: celá PostgreSQL, složka `data/`
  (parquety, reporty, stav jobů; bez ticků a logů) a nastavení, tedy klíče `.env`
  s hodnotami, ale **bez tajemství**. Jména tajemství jsou v `RESTORE.md` uvnitř
  balíčku, hodnoty doplníš ze správce hesel. Ukládej mimo disk s aplikací
  (externí disk), ne do repozitáře.
  - **Chrome a Edge** (i Chrome na Androidu od verze 132): hned po kliknutí se otevře dialog „Uložit jako“ se jménem
    `gexlens-zaloha-<datum>_<čas>-<revize>.tar`. Pak server balíček připraví
    (dump databáze a kopie dnešních partic, pod tlačítkem „Připravuji balíček…“)
    a záloha teče rovnou do souboru. Pod tlačítkem běží **stažené MB / celkem**
    s pruhem a **odhad zbývajícího času**, na konci „Dokončuji zápis souboru na
    disk…“: Chrome soubor do té doby píše vedle jako `.crswap` a teprve teď ho
    přesune na místo. Data tečou rovnou do souboru a v paměti tabu se nehromadí.
  - **Prohlížeč bez výběru místa** (Firefox, starší Chrome): stažení převezme prohlížeč
    a průběh ukazuje jeho seznam stažených souborů. API token se do adresy
    nedává: aplikace si vyžádá jednorázový lístek, který platí 5 minut
    a jen jednou.
  - **Zrušení dialogu** není chyba, nic se nestane. **Selhání** (chybí token,
    záloha už běží, chyba serveru, přerušené spojení) se ukáže pod tlačítky
    a rozpracovaný soubor se smaže. Kde to prohlížeč neumí, hláška řekne, ať
    ho smažeš sám. Useknutý přenos se jako hotová záloha neuloží.
  - Naráz běží jen jedna záloha, druhé tlačítko je zatím zamčené. Záloha běží
    dál i po přepnutí na jiný pohled; průběh a výsledek uvidíš po návratu do
    Settings. Zavření nebo obnovení stránky se během zálohy zeptá, jestli
    odejít — stahování by tím skončilo.
  - **Obnova** je vědomě příkaz na hostiteli, ne tlačítko: na PC
    `.\scripts\restore.ps1 -Source <balíček>`, na serveru
    `scripts/restore.sh <balíček>` (admin manuál kap. 14 „Obnova ze zálohy“).
- **Zálohovat PostgreSQL** — rychlá záloha jen databáze (OI archiv navždy, setupy,
  sentiment historie, anotace…). V Chrome a Edge se dialog otevře hned a dump
  teče rovnou do souboru, jinde ho prohlížeč stáhne do Stažených souborů.
  Ukládej mimo repo, ideálně mimo disk s aplikací. Alternativa bez tokenu:
  `scripts/backup-postgres.ps1`.
- **API token** — pole pro hodnotu `GEXLENS_API_TOKEN` z `.env`. Potřebují ho
  obě tlačítka zálohy (bez něj se ukáže hláška o tokenu). Ukládá se **jen
  v prohlížeči**, na server neodchází.
- **Potvrzení uložení** — po Uložit se ukáže zelené „✓ Uloženo" (zmizí po
  3 s); když server změny odmítne, chyba se ukáže červeně a rozepsané hodnoty
  zůstanou ve formuláři. Téma (Dark/Light) se ukládá hned, zbytek přes Uložit.

---

## 14. Notifikace a alerty

**Zvonek** v hlavičce ukazuje badge s počtem nepřečtených alertů; kliknutím otevřeš historii (otevření badge vynuluje). Alerty chodí i za běhu do IBKR Console logu.

**Push na Telegram (v1.18, #1175; přepínače per druh #1284):** totéž, co zvoní
ve zvonku, může chodit i na mobil přes Telegram bota — jedna fronta, dva výstupy,
žádná jiná logika. **Zvonek dostává vždy všechno**, nastavení níže platí jen pro
Telegram. V Settings → **Notifikace (Telegram)**:

- **Posílat notifikace na Telegram** — hlavní vypínač. Vypnutý = na Telegram
  neodejde nic, ani výpadky a noční údržba; přepínače pod ním zešednou, jejich
  hodnoty ale zůstanou uložené.
- **Setupy a burza** — ve výchozím stavu zapnuté: Nový setup, Brzda ztráty,
  Konec zkoušky setupu, Paper účet, Scénář dne, Plán opce QQQ, Reakce trhu na zprávu, Zprávy
  před otevřením po
  víkendu, Očekávaný pohyb před releasem, Koncentrace opčního objemu, Kalendář
  expirací, Setup detektor prodělává; vypnuté (chodí často nebo jsou
  jen informační): Cena u GEX úrovně, Kandidát vzorce T6, Setup detektor se
  zotavil, Drift vzorců.
- **Chování aplikace** — ve výchozím stavu zapnuté výpadky a degradace: Výpadek
  spojení s IBKR, IBKR přihlášen jinde, IBKR odmítá market data, Přepnutí na
  zálohu tastytrade, Záloha tastytrade nefunguje, Neplatný grant tastytrade,
  Neúplná data opcí, Chybí OI,
  Instrument nejde spustit, Dochází místo na disku, Noční údržba selhala, Feed zpráv
  nefunguje (ten jako zprávy počká na konec tichých hodin);
  vypnuté diagnostika a zotavení: Kontrola datových toků, Greeks z dopočtu,
  Svíčky nechodí, Data opcí zase chodí, Málo místa pro Docker, Diagnostika modelu.

Co přesně přepínač posílá, ukáže **tooltip** (najeď myší na název): popis, druhy
ze zvonku, které pod něj patří, jestli chodí i v tichých hodinách a výchozí stav.
Přepínač se uloží hned po kliknutí; když ho server odmítne, ukáže se chyba
a přepínač zůstane, jak byl. Kdo měl dřív vypnutou kategorii (např. „Zprávy"),
má vypnuté i její nové přepínače, dokud je sám nezapne — nic se samo nezapne
ani nevypne. **Noční údržba selhala** posílá skript mimo Docker (kompaktace VHDX,
rollback deploye): do zvonku nejde, protože API v tu chvíli může stát, a při
vypnutém Telegramu zůstane jen v logu skriptu.

Tiché hodiny 23:00–06:00 (lokálně): provozní přepínače (ve výchozím stavu zapnuté
v Chování aplikace a Setup detektor prodělává) chodí i v nich, ostatní ne —
s jedinou výjimkou **Zprávy před otevřením po víkendu**: aktualizace 15 minut
před nedělním otevřením padá na 23:45 a ráno by už nebyla k ničemu.
Duplicitní alert do 10 min se neposílá, denní strop 200.

**Fotky (#1745):** ke scénáři dne NQ a k plánu opce QQQ přijde po textu
i obrázek. Plán QQQ ho má při vzniku v 15:15 SEČ vždy, s popiskem pod fotkou:
směr a opce, vstup A od úrovně (5min close), TP1/TP2 v cenách QQQ, čas exitu
a „SL a R:R při spoušti vstupu A“ (SL a R:R plán zná až při spoušti). Popisek
nenese velikost účtu ani rozpočet. Při přecenění v 15:31 SEČ přijde fotka jen
tehdy, když plán v 15:15 vznikl bez opce a sestavil se celý až po openu; k večernímu
výsledku fotka nechodí. Fotka se řídí stejným přepínačem, tichými hodinami,
dedupem a denním stropem jako text a posuzuje se znovu ve chvíli odeslání:
když mezitím začnou tiché hodiny nebo přepínač vypneš, nepřijde. Do denního
stropu se počítá jako další zpráva. Když se snímek nepodaří nakreslit nebo
odeslat, přijde místo něj text **„📷 Snímek se nepodařilo poslat — důvod“**
a pod ním popisek, nikdy jen tiché vynechání.

Nastavení bota
(přihlašovací údaje, chat id) dělá správce v `.env` — bez něj Settings ukážou
„Telegram bot není nastaven". **Když se přihlásíš na mobilu k IBKR**, engine
jede z tastytrade. Do mechaniky v6 CumΔ stojí: setupy s potvrzením tokem (T1,
T4 a kontra-režim T2) nevznikají, ostatní setupy a zprávy chodí dál. Od v6
běží CumΔ dál z tisků tastytrade a tyto setupy stojí jen při mezeře tisků
(ADR-0057). Provozní alert o přetažení dostaneš v obou případech.

Zvonek je **globální — sbírá alerty napříč všemi instrumenty** ve watchlistu, ne jen z toho na grafu. Proto je u každého alertu **datum + čas** notifikace a **symbol instrumentu** (např. `[NQ · setup]`). Naproti tomu **karty a linie setupů přímo v grafu jsou jen pro instrument, který máš zobrazený.** Víceřádková upozornění (reakce trhu na zprávy, zprávy před otevřením) se ve zvonku zobrazí po řádcích jako na Telegramu.

**Proklik na zprávy** (v1.21, #1290): upozornění *Reakce trhu na zprávy*, *Zprávy před otevřením* a *Očekávaný pohyb před releasem* (#1296) jsou ve zvonku klikací („Otevřít zprávy v grafu"). Klik přepne graf na instrument upozornění, zapne vrstvu **News** a otevře **dialog se zprávami upozornění** (s datem, když leží mimo zobrazený den). U reakce trhu navíc **jednou posune graf** tak, aby začátek shluku byl uprostřed (zoom i cenová osa zůstávají) — marker tam najdeš spolu s ostatními zprávami toho sloupce, **i s filtrem Významné**: zprávy upozornění projdou filtrem vždy, i když podle dnešní definice významné nejsou (upozornění z doby před zpřesněním klasifikace). Po návratu na graf z jiné obrazovky se pohled znovu neposouvá. U souhrnu před otevřením se graf neposouvá: víkendové zprávy na ose seance neleží. U upozornění před releasem se graf posune na release jen při kliku po releasu; klik před releasem otevře jen dialog se zprávami releasu (odhad, předchozí hodnota) a graf se ani později, v minutě releasu, sám neposune — pohled, který si mezitím nastavíš, zůstane. Zvonek drží upozornění jen v paměti stránky (posledních 50), po obnovení stránky je prázdný; z Telegramu vede k zprávě jen čas v textu upozornění („Reakce ES na zprávy z 13:00").

Druhy alertů (sloupec **Telegram** = přepínač v Settings → Notifikace a jeho výchozí stav; úplný popis ukážou tooltipy přepínačů):

| Alert | Kdy | Telegram |
|---|---|---|
| **Cena u úrovně** | Cena se přiblíží k flipu / call zdi / put zdi na ≤ 1 krok striků (ES ±5 b). Anti-spam: úroveň po vystřelení mlčí 15 min **a** znovu hlásí až poté, co cena od úrovně odešla (2× práh) — konsolidace u zdi tak pípne jednou, ne každou minutu | Cena u GEX úrovně (vyp.) |
| **Výpadek spojení** | TWS/Gateway nedostupné — hlásí se **při přechodu** do odpojeného stavu (od v1.13 se skutečně vyhodnocuje, #949; dřív byl alert mrtvý kód). Trvá-li výpadek přes 5 min, přijde navíc **„IBKR spojení chybí už X min — sběr dat stojí"**, nebo **„IBKR nedostupné už X min — data jedou ze zálohy tastytrade"**, když data sbírá záloha; připomene se po 15 min, po 1 h a pak jednou za 4 h, po obnovení přijde **„IBKR spojení je zpět"** (v1.31, #1317; dřív à 5 min, #770); stejná doba je v Settings → Stav enginu jako „bez spojení X min". Při vypnutém přepínači Settings → IBKR na serveru se přechod do výpadku nehlásí, protože Gateway stojí záměrně (#1977); opakované hlášení „IBKR nedostupné už X min“ zatím chodí dál (engine přepínač nečte, #2052) | Výpadek spojení s IBKR (zap.) |
| **Disk limit** | Obsazení dat překročilo limit ze Settings → Engine (hranově, jednou za překročení, #949). Nezaměňovat s alertem **disk_space** (volné místo disku pod 15 / 5 GB + výpis největších tabulek) | Dochází místo na disku (zap.) |
| **OI nedorazilo** | IBKR nedodalo Open Interest — GEX vrstvy jedou dočasně z volume (viz Řešení potíží) | Chybí OI (zap.) |
| **Křídla OI z tasty neobnovena** (#1611) | Ani hodinu po publikaci CME (07:00 CT) se OI striků mimo obálku IBKR z tastytrade neliší od předchozího obchodního dne — OI zdi, Max Pain a P/C nesou z poloviny předchozí publikaci (typicky výpadek tastytrade přes noc, kdy tastytrade novou publikaci přebírá). Jednou za den, jen v obchodní den při otevřeném trhu | Chybí OI (zap.) |
| **Neplatný grant tastytrade** | tastytrade odmítl přístup aplikace (`invalid_grant`, např. po vynuceném resetu hesla) a samo se to nespraví. Běžící stream z tastytrade vydrží nejvýš do vypršení svého tokenu, pak nechodí záloha za IBKR ani CumΔ z tisků. Pomůže nový grant v tastytrade a restart enginu (manuál pro správce, „Vydání a odvolání grantu“). Hlásí se při vzniku a pak jednou denně, dokud to trvá, i o víkendu a v noci, aby byl grant vyměněný před otevřením trhu (#2103) | Neplatný grant tastytrade (zap.) |
| **Instrument nejde spustit** | Futures z watchlistu se nepodařilo založit v IBKR (podklad nebo řetěz nenalezen) — engine to zkusí znovu za 30 minut. Akcie a ETF tenhle alert nedávají, obstará je tastytrade (#2065) | Instrument nejde spustit (zap.) |
| Obálka na stropu | Pásmo strikes dosáhlo maxima šířky — vzdálený okraj se posouvá za cenou | Diagnostika modelu (vyp.) |
| **Svíčky se přestaly kreslit** | Real-time bary z TWS nechodí při otevřeném trhu (mrtvé TWS farmy po noční přestávce) — i když stojí i cena, to je zamrzlý stream (v1.31, #1347); pomáhá restart TWS, díra se po návratu doplní sama | Svíčky nechodí (vyp.) |
| Svíčky zase jedou | Bary se vrátily — díra ve svíčkách se doplní backfillem | Svíčky nechodí (vyp.) |
| **Feed zpráv nefunguje** | Jeden RSS feed zpráv (Fed, Yahoo, CNBC, MarketWatch, vlastní feed) selhává bez přerušení déle než hodinu — zrušená adresa, chyba serveru nebo nečitelná odpověď. Ostatní feedy chodí dál, ale zprávy z tohoto chybí a zpětně se nedoplní. Hlásí se jednou za výpadek, i o víkendu, protože zprávy vycházejí pořád (v1.31, #1451) | Feed zpráv nefunguje (zap.) |
| Feed zpráv zase odpovídá | První úspěšné stažení po ohlášeném výpadku, s jeho délkou | Feed zpráv nefunguje (zap.) |
| **Vol koncentrace** | Jedna strana (strike × C/P) příští expirace výrazně převyšuje zbytek (≥ 3× medián top 10) — úroveň, kde se trh zajišťuje na zítřek (put pod trhem pojistka/magnet, call nad trhem strop). **Při zavřeném trhu** (víkend, denní pauza) se nehlásí: objem je zmrzlý z poslední seance (#1309) | Koncentrace opčního objemu (zap.) |
| **Nový setup** | Detektor našel obchodní setup (odraz od zdi / neúspěšný průraz / Max Pain pin / gamma momentum / divergenční spring). Od v1.27 nese šablonu s číslem (T7 trend_continuation), stádium buňky (AUTO / STÍN / ZKOUŠKA 3/10 s čerpáním) a druhý řádek s ØR hrubě a čistě, n / n potřebné a verdiktem brány — se štítkem **edge neprokázán:**, když dolní mez ØR není kladná, jinak **Důkaz:**. Na Telegram jen obchodovatelný setup | Nový setup (zap.) |
| **Konec zkoušky setupu** (`setup_stage`, v1.27) | Zkouška buňky v Knihovně vyčerpala rozpočet (počet setupů nebo ztrátu v R) a buňka je zpět na Auto — rozhoduje brána. Jednou na zkoušku; ve zvonku je klikací a otevře **Setupy → Knihovna**, kde jde zkouška obnovit (kap. 18) | Konec zkoušky setupu (zap.) |
| **FA validace** | Kalibrační bod FA vrstvy: po finálním OI archivu dne (dvě shodná čtení po publikaci CME) engine porovná klasifikovaný volume posledního obchodního dne s ΔOI na stranách změřených po publikaci v obou dnech (dnešní strana jen z IBKR měření po dnešní publikaci, předchozí z IBKR nebo z tasty řádku obnoveného po publikaci toho dne; open-ratio ≈ α, od v6 ≈ ρ, korelace), a bod uloží pro kalibraci — čistě informační. Strany bez takového měření se nepočítají (#1314, #1605). Jen v obchodní den; v pondělí páteční volume proti ΔOI pátek → pondělí (#1309) | Diagnostika modelu (vyp.) |
| **Greeks se zasekly / zase jedou** | Kotace opčního řetězu nechodí ~5 min po sobě při živém spotu (obdoba svíček). Kratší výpadky farem IBKR nebo sítě se obnoví samy a alert nevyvolají, výpadek ale hned ukáže badge pokrytí greeks v hlavičce grafu (#1870). Zpráva řekne, jak dlouho výpadek trvá; když výpadek ohlášený do 50 % kontraktů přeroste přes polovinu, přijde ještě jednou se začátkem „Výpadek Greeks … se zhoršil“ (#1880). Rada v textu: když data nechodí ani po přepojení IBKR, pomůže Reconnect nebo restart IB Gateway, tlačítko Přepojit IBKR v aplikaci ne. Návrat se ohlásí. **Po settle expirující řady se nehlásí** (v1.13, #959): vypořádaný řetěz se přestane kotovat, což je normální stav, ne porucha — dřív alert s radou „restart TWS" chodil každý den po 22:00 | Neúplná data opcí (zap.) / Data opcí zase chodí (vyp.) |
| **Chyba subskripce** | TWS opakovaně odmítla data konkrétních kontraktů (error 354 „not subscribed"); alert vypíše, o které kontrakty jde. Ojedinělé výskyty se nehlásí — ty patří ke krátkým výpadkům farem a data se vrátí sama. Když alert přijde, zkontroluj subskripce v Market Data Subscription Manager. Jde vypnout v Settings → Alerty | IBKR odmítá market data (zap.) |
| **Konkurenční relace** | Stejný IBKR účet je přihlášený jinde (mobilní aplikace, Client Portal, druhá TWS) a přetahuje si market data. IBKR povoluje jen jednu aktivní market-data relaci na subskripci, takže data můžou vypadávat — pomůže odhlásit účet z ostatních míst. Sdílení dat s paper účtem tohle **neřeší**: sdílí se oprávnění, ne kapacita relace | IBKR přihlášen jinde (zap.) |
| **Setup detektor prodělává / se zotavil** | Denní sebekontrola: setupy symbolu za sledované okno prodělávají — alert doporučí vypnout nejhorší šablonu (`GEXLENS_SETUP_DISABLED_TEMPLATES`) nebo upravit prahy; „zotavil“ = výkonnost se vrátila nad práh | Setup detektor prodělává (zap.) / se zotavil (vyp.) |
| **Plán opce QQQ** (`option_plan_created`, #1742) | V 9:15 ET (15:15 SEČ, v týdnech posunu času o hodinu dřív) se scénářem dne NQ long/short: plán opce QQQ 1DTE z ranního řetězu, tedy hlavní a záložní strike s bid/ask a stav („čeká na vstup A (úroveň)“, nebo „neobchodovat — důvod“, např. rozpočet nenastaven). Když ranní řetěz není úplný, scénář vznikl později nebo engine restartoval, přijde „bez opce“ s důvodem. Jen v obchodní den, při verdiktu bez převahy plán nevzniká. Na Telegram s fotkou plánu a popiskem (vstup A, TP1/TP2, exit, #1745) | Plán opce QQQ (zap.) |
| **Přecenění plánu opce QQQ** (`option_plan_repriced`, #1769) | V 9:31 ET (15:31 SEČ, v týdnech posunu času o hodinu dřív), po US openu: plán z 9:15 dostane nové kotace hlavní a záložní varianty (bid/ask, vedle nich ceny z 9:15). Strike, úrovně, vstup A ani stav se nemění. Když plán v 9:15 vznikl bez opce, sestaví se celý z 9:31. Když tím přejde na „čeká na vstup A“, zpráva začíná **„ZMĚNA“**. Bez nastaveného rozpočtu zůstává „neobchodovat“, a „ZMĚNA“ proto nepřijde. Když snímek po openu není úplný nebo nedorazil, přijde „přecenění se nezapsalo“ s důvodem a platí ceny z 9:15. Jen v obchodní den s plánem. Fotka na Telegram jen u plánu sestaveného celého v 9:31 | Plán opce QQQ (zap.) |
| **Průběh plánu opce QQQ** (`option_plan_state`, #1757) | Živě v seanci, asi 1 s po 5min close (u cíle po minutě dotyku), který přechod nese. **VSTUP A** v jedné zprávě: čas v ET i Praze, cena a úroveň, SL (5min close), u hlavní i záložní varianty ask, R:R z kotace a **obchodovat**, nebo **neobchodovat** s důvodem stejně jako plán (R:R pod 2 = P3, čerpání nad rozpočtem = P4, rozpočet nenastaven), dále TP1/TP2, exit a podmínka stopu do TWS. Chybí-li kotace v minutě spouště: „kotace při vstupu chybí → R:R nejde určit, zkontroluj ask v TWS“. Pak krátké zprávy **TP1** (bid a P&L na kontrakt, SL posunut na vstup), **TP2**, **SL**, **STOP NA VSTUPU** nebo **EXIT** s „Plán končí.“. Když se žádná varianta neobchoduje, průběh přijde dál s „hypoteticky (vyřazeno P3)“, nebo „hypoteticky (neobchodovat)“. Bez spouště do exitu **BEZ VSTUPU**. Chybí-li minuta barů QQQ (třeba po restartu enginu), přijde jedno **MEZERA** a dál nic, výsledek přijde po close. Za den nejvýš 3 zprávy. Stíny ani plán bez úrovně A do 1 EM upozornění nemají. Jen v obchodní den s plánem a v RTH. Na Telegram bez fotky | Plán opce QQQ (zap.) |
| **Výsledek plánu opce QQQ** (`option_plan_result`, #1748) | V 16:15 ET (22:15 SEČ, v týdnech posunu času o hodinu dřív; ve zkrácené seanci 13:15 ET): vstup A s časem a cenou, SL a průběh (SL, TP1, TP2, stop na vstupu, exit), u hlavní i záložní varianty obchod / vyřazeno P3 / bez kotace s R:R z kotace a P&L na kontrakt (výstup v TP1 a držení do TP2), „nad rozpočtem“ bez hodnoty. Jinak „bez vstupu“, „bez opce“ nebo „mezera“ s důvodem. Plán mimo track record má na konci „Do track recordu se nepočítá.“ (kap. 10). Na Telegram bez fotky | Plán opce QQQ (zap.) |
| **T6 kandidát** | Ráno po výprodeji (close −1 % a hůř) nastala konstelace premarket squeeze (kap. 18) — zatím se jen sbírá, šablona vznikne po ~5 výskytech. Jen v obchodní den s US openem (o víkendu a svátku NYSE ne) | Kandidát vzorce T6 (vyp.) |
| **Drift hlídka** | Čerstvá úspěšnost signálového bucketu se statisticky rozešla s historickou — model přestává platit, signály z něj ber s rezervou (detail na Stats) | Drift vzorců (vyp.) |
| **Reakce trhu na zprávy** (`news_anomaly`) | Trh se do 5 min po shluku zpráv s aspoň jednou **významnou** zprávou pohnul mimořádně — nad 97 % výchylek v tuto denní dobu i po zohlednění volatility poslední hodiny. Jedno upozornění na shluk a instrument, ES a NQ zvlášť (viz níže) | Reakce trhu na zprávu (zap.) |
| **Očekávaný pohyb před releasem** (`release_preview`) | 60 a 15 min před CPI, NFP, FOMC, PPI, PCE, Retail Sales a ISM Services: typická výchylka ES a NQ za 15 min po releasu, přepočtená na dnešní volatilitu, a úrovně v jejím dosahu; směr jen u jádra inflace jako hypotéza „ověřuje se“ (viz níže) | Očekávaný pohyb před releasem (zap.) |
| **Zprávy před otevřením po víkendu** (`news_preopen`) | V neděli 4 h před otevřením Globexu (20:00) souhrn **zásadních** zpráv za víkend se směrem, sklonem a úrovněmi poslední seance, 15 min před otevřením (23:45) aktualizace jen s novou zásadní zprávou; ES a NQ zvlášť, jen když nějaká zásadní vyšla (viz níže) | Zprávy před otevřením po víkendu (zap., i v tichých hodinách) |

### Upozornění na zprávy (#1291)

Pohyb trhu ze stejné chvíle nejde přisoudit jedné zprávě: v běžné minutě vyjde
několik titulků a většina je šum. Aplikace proto hodnotí **shluk zpráv** a ohlásí
ho jen tehdy, když v něm je aspoň jedna **významná** zpráva a trh se zároveň
pohnul mimořádně. Mimořádný pohyb bez významné zprávy se neohlašuje.

- **Co je významná zpráva** (v1.22, #1293, #1305 — stejná definice platí pro
  upozornění, předobchodní souhrn i filtr grafu „Významné“):
  - **ekonomický kalendář**: USD s dopadem High nebo Medium a rozhodnutí ECB, BoE
    a BoJ (sazba, prohlášení, tisková konference); data ostatních měn (Kanada,
    Británie, Austrálie…) významná nejsou;
  - **zpráva s důležitostí 2 nebo 3**, kromě firemních výsledků a přepisů earnings calls.
    Důležitost 3 mají jen **události** — rozhodnutí Fedu, statement a minutes FOMC,
    předseda Fedu, vydaná US data s číslem (CPI, PCE, PPI, payrolls, retail sales,
    ISM/PMI, HDP), pohyb ropy, útok nebo příměří na Blízkém východě či kolem Tchaj-wanu,
    uvalení cel, snížení ratingu USA. Důležitost 2 má **téma jako předmět zprávy**
    (Fed, výnosy, inflace, trh práce, cla, obchodní dohoda, shutdown…);
  - **agregátory** (Yahoo Finance — zprávy k indexům S&P 500 a Nasdaq, do 23. 9. 2026
    souhrnný feed i s převzatými WSJ, Barron's a IBD — a MarketWatch)
    mají o stupeň nižší důležitost — významné jsou jen jejich zprávy o události,
    souhrny a výhledy trhu ne; **sociální sítě** jen od kurátorovaných autorů
    (seznam v záložce News);
  - **nevýznamné** jsou zprávy, které klíčové slovo jen zmíní („… ahead of Fed“ o akcii
    nebo kryptu), osobní finance, výběr akcií, názory a otázky („Will the Fed hike?“),
    sport, sankce, cizí data, souhrny cizích burz („Indian shares…“, „Gulf
    bourses…“) a menší centrální banky.
- **Shluk** začíná první významnou zprávou a patří do něj vše do 2 minut po ní.
- **Mimořádný pohyb**: největší výchylka ceny do 5 minut od začátku shluku (i když
  se cena vrátí — whipsaw po FOMC se počítá) je vyšší než u 97 % výchylek ve stejnou
  denní dobu za posledních 20 seancí **a zároveň** vysoká i vzhledem k tomu, jak
  rozjetý byl trh poslední hodinu. Klidná hodina a pak skok = upozornění; stejný
  skok v už divokém trhu ne.
- **ES a NQ zvlášť**: každý instrument má svou výchylku i hranici; když se pohne
  jen NQ, přijde jen upozornění pro NQ.
- **Kdy přijde**: 7–12 minut po začátku shluku (5 min okno + zápis svíček + cyklus
  news-engine). Další shluk téhož instrumentu do 15 minut se nehlásí — měří týž pohyb.

Text upozornění:

```
Reakce ES na zprávy z 20:00: ↓ -19 bp za 5 min (97 % výchylek v tuto denní dobu do 9 bp)
• USD Federal Funds Rate
• USD FOMC Statement
• …
další významné: 4 · ostatní zprávy: 27
```

Čas je začátek shluku (lokálně), bp je výchylka se směrem, v závorce hranice obvyklé
výchylky v tuto denní dobu. Vypíše se nejvýš 5 významných zpráv (kalendář High,
Medium, pak podle důležitosti); zbytek jen počtem. Žádná pravděpodobnost se
nepočítá — číslo v závorce je naměřené rozdělení z posledních 20 seancí.

**Zprávy za zavřený trh:** zprávy z víkendu nebo denní pauzy (a z posledních 5 minut
před zavřením) se jednotlivě neohlašují — gap na otevření je součet všeho, co se
za zavřený trh stalo, a jedné zprávě ho přisoudit nejde. Na víkend se ale dá
připravit: **před nedělním otevřením** přijde upozornění na každý instrument zvlášť,
jen když za zavřený trh vyšla aspoň jedna **zásadní** zpráva:

- **Zásadní zpráva** je přísnější výběr z významných (v1.22, #1293): významný
  ekonomický kalendář nebo zpráva s nejvyšší důležitostí 3 (událost) — včetně ropy,
  bez ohledu na kategorii; kurátorovaný autor jen s důležitostí 3. Jen ty jdou do
  výčtu a do sklonu; ostatní významné a běžné zprávy jsou jen počet. Když za víkend
  vyšly jen významné, ale žádná zásadní, nepřijde nic.
- **hlavní souhrn 4 h před otevřením Globexu** — v běžném týdnu v neděli ve 20:00;
- **aktualizace 15 min před otevřením** (23:45) — jen když od hlavního souhrnu vyšla
  nová zásadní zpráva (ta, kterou hlavní souhrn ještě neznal, i když přišla pozdě).
  Když ve 20:00 ještě žádná zásadní nebyla, je to první upozornění a vypadá jako
  souhrn.

Časy se počítají od otevření Globexu v Chicagu (neděle 17:00 CT), ne jako pevné
hodiny: poslední říjnový týden, kdy Evropa už přešla na zimní čas a USA ještě ne,
přijde souhrn v 19:00 a aktualizace ve 22:45. Denní pauza (1 h) se nehlásí.

```
Před otevřením ES: Globex otevře v pondělí 00:00 (za 4 h)
Úrovně ES z poslední seance (expirace 21. 9.): call zeď 7730 · put zeď 7680 · flip 7752 · těžiště 7715 · close 7725
Zásadní zprávy za zavřený trh od pátku 22:55: 21 · sklon 🔴 (🟢 1 · 🔴 9 · ⚪ 11)
• 🔴 North Korea fires missile off east coast, Yonhap says
• …
další zásadní: 16 · další významné: 11 · ostatní zprávy: 1910
```

- **Úrovně** jsou z poslední minuty páteční seance pro expiraci příští seance
  (pondělní 0DTE — páteční po settle zanikla) a **close** je poslední cena před
  zavřením: na tyhle úrovně si dej pozor, kam gap otevře.
- **Sklon** je jen počet zásadních zpráv podle klasifikovaného směru (🟢 pozitivní,
  🔴 negativní, ⚪ neutrální nebo nezařazené) — **žádná pravděpodobnost**; směr určuje
  pravidlový klasifikátor z titulku a u víkendových titulků se mýlí (slovo „tariff“ = 🔴).
- **Výčet** ukáže nejvýš 5 zásadních zpráv (kalendář, pak podle důležitosti, v nich
  nejnovější), zbytek počtem „další zásadní“; tatáž story z více zdrojů se počítá jednou.
- **Svátky**: pokrytý je jen svátek, který zkrátí nebo zruší páteční seanci (Velký
  pátek, Vánoce nebo Nový rok v pátek, 3. 7.) — pozná se podle toho, kdy přestaly
  chodit svíčky, a souhrn pak bere zprávy od posledního obchodu. **Nepokryté**:
  svátek uprostřed týdne (Den díkůvzdání, pondělní svátky s přerušením obchodu,
  Vánoce či Nový rok v úterý až čtvrtek) upozornění nemá a svátek s celodenním
  zavřením v pondělí (Vánoce či Nový rok v pondělí nebo s náhradním pondělím, poprvé
  v prosinci 2028) dostane upozornění k nedělnímu otevření, které nenastane — Globex
  pak otevře až v pondělí v 17:00 CT (v úterý 00:00 Praha) a před tím upozornění
  nepřijde.
- Restart aplikace v neděli večer souhrn nezopakuje; když aplikace ve 20:00 neběžela,
  souhrn přijde jednou při prvním běhu do otevření.

### Upozornění před releasem (v1.22, #1296)

Před velkým ohlášeným releasem (ekonomický kalendář, dopad High) přijde **60 a 15 minut
předem** upozornění na každý instrument zvlášť. Říká, **jak velký pohyb** po takovém releasu
čekat a **které úrovně** leží v jeho dosahu — ne kam trh půjde.

```
CPI za 60 min (14:30) — ES 7805.5
Vyjde: Core CPI m/m (odhad 0.3%), CPI m/m, Core CPI y/y, CPI y/y
Očekávaná výchylka do 15 min: 30–36 bodů (38–46 bp)
medián–p75 z 23 CPI · volatilita 0.94× obvyklé (bez přepočtu 39–56 bp)
V dosahu 7769–7842: call zeď 7810 (+4.5) · těžiště 7800 (-5.5) · flip 7785 (-20.5)
Dál: put zeď 7735 (-70.5)
H1 – OVĚŘUJE SE: jádro inflace teplejší než odhad → historicky za 15 min níž ve 13 ze 14 (živě 0 z 0)
Směr jinak bez prokazatelného efektu.
```

**Co upozornění říká:**

- **Které releasy**: CPI, NFP (s nezaměstnaností a mzdami), FOMC, PPI a PCE; Retail Sales
  a ISM Services se štítkem „slabší řada“ (velikost u nich drží hůř). Týdenní žádosti
  o podporu (Claims) upozornění nemají. Souběžné releasy v jedné minutě jsou jedno
  upozornění a pojmenuje ho nejdůležitější z nich.
- **Očekávaná výchylka** = největší pohyb ceny (nahoru nebo dolů, i když se vrátí) do 15 minut
  po releasu, **v bodech** pro dnešní cenu (jako úrovně) a v závorce v bp. První číslo je
  medián z minulých releasů téže rodiny (polovina releasů pohnula trhem víc), druhé p75
  (čtvrtina víc). Druhý řádek říká, odkud číslo je: z kolika releasů a jak se **přepočítalo
  na dnešní volatilitu** — když je trh posledních 20 seancí klidnější než obvykle při tomto
  releasu (0.94×), čeká se i menší pohyb; v závorce číslo bez přepočtu.
- **V dosahu** = call/put zeď, flip a těžiště 0DTE mezi cenou − p75 a cenou + p75, seřazené
  podle vzdálenosti (v závorce vzdálenost od ceny v bodech); **Dál** = ostatní. Úrovně jsou
  z okamžiku upozornění a do releasu se mění — starší než 10 min nesou čas.
- **Směr jen u jádra inflace** (Core CPI, Core PPI, Core PCE): hypotéza **H1** „teplejší než
  odhad → za 15 min níž“ historicky platila ve 13 ze 14 releasů, ale **teprve se ověřuje živě**
  (od 1. 10. 2026). Dokud není ověřená, upozornění **neuvádí pravděpodobnost**; po ověření
  přibude „s pravděpodobností X % [interval]“, po zamítnutí řádek zmizí. Stav vidíš ve
  **Statistikách → Releasy**.
- **Velikost ověřená živě** (dovětek „Velikost nad běžným dnem ověřena živě k z n (M1)“) se
  objeví až po ověření hypotézy M1 a jen u CPI, NFP, FOMC, PPI a PCE — slabší řady (Retail
  Sales, ISM Services) M1 nehodnotí, takže ho nenesou nikdy.

**Co upozornění NEříká:**

- **Neříká směr** — u všech ostatních releasů výzkum nenašel nic, co by směr předem
  předpovědělo (ani podle překvapení u trhu práce, růstu, Fedu, ani podle pohybu před
  releasem). Proto „Směr: bez prokazatelného efektu.“
- **Neříká opačný scénář u inflace** („chladnější → výš“) — v datech mimo vzorek nedržel.
- **Není to hranice**: zhruba v každém pátém releasu byla výchylka větší než p75.
- **Neví, jaké číslo vyjde** — odhad v řádku „Vyjde“ je z kalendáře tak, jak ho ukazuje
  ForexFactory; vyhodnocení H1 bere číslo z databáze a to se může lišit (u NFP třeba „58K“
  v textu a 55 000 v datech).
- **Nepozná release přesunutý na jiný den** — přesun v rámci dne aplikace převezme, jakmile
  ho kalendář ForexFactory ukáže (#1830), a upozornění pak jde podle nového času. Při přesunu
  na jiný den přijde navíc falešné upozornění v původní čas (do statistik ani hypotéz se
  nezapočte, #2022). Release, který v kalendáři chybí, také nepozná.
- **Nic po releasu** — upozornění „co se stalo a co dál“ (aktivní scénář, vícedenní výhled)
  zatím není.

Když chybí data, text to řekne a upozornění stejně přijde: „ES cena chybí“ (bez barů posledních
15 min), „Úrovně ES chybí“, „bez přepočtu na dnešní volatilitu“ nebo „málo historie (n = …)“
(pod 8 minulými releasy rodiny). Restart aplikace upozornění nezopakuje; když aplikace v T−60
neběžela, přijde jen T−15.

### Setupy

Když detektor najde setup, přijde alert **Nový setup** a nad grafem se ukáže **karta setupu** pro daný instrument: směr (LONG/SHORT), šablona, **datum a čas vzniku** (kdy se splnily podmínky), úrovně **Entry / Cíl / Stop**, RRR a důvěra (od v1.16 **kalibrovaná z track recordu**: Wilsonova dolní mez úspěšnosti šablony v daném gamma režimu při ≥ 30 uzavřených setupech, jinak konstanta šablony — najetím na číslo zjistíš zdroj), od v1.16 štítek **polohy v tlumící zóně** (uvnitř pásma / přechod / mimo pásmo / bez pásma; posun důvěry jen u setupů do bumpu v6, kap. 18), plus krátké zdůvodnění. Stejné úrovně se kreslí jako linie přímo v heatmapě. Kartu skryješ křížkem (setup dál běží). Historii, úspěšnost a hodnocení 👍/👎 najdeš na obrazovce **Setupy** v sidebaru.

**Přehled, Knihovna a Denní setupy (v1.27, #1323; v1.33, #2113).** Obrazovka Setupy má nahoře tři podzáložky. **Přehled** je
dosavadní obrazovka zobrazeného instrumentu (souhrn, účet, dnešní seance, tabulka setupů).
**Knihovna** ukazuje všechny tickery watchlistu najednou po buňkách šablona × ticker a nastavuje se
v ní, co se smí obchodovat (stádium Auto / Stín / Zkouška, kap. 18 „Knihovna setupů“).
**Denní setupy** ukazují měřený denní setup „Slabý závěr“ pro ES a NQ naráz, s vlastními součty
(kap. 18 „Denní setupy“). Aplikace si pamatuje, kterou podzáložku jsi měl otevřenou.

**Výsledek podle skutečné cesty ceny (v1.26, #1320).** Setup se uzavírá jen
podle minutových svíček v pořadí, v jakém trh šel, počínaje svíčkou po té,
na jejíž ceně vznikl. Cíl nebo stop rozhodne svíčka, která úroveň zasáhla,
a čas uzavření je čas té svíčky. Když svíčky chybí (výpadek dat z IBKR),
setup zůstane **aktivní**, engine si chybějící minuty sám vyžádá zpětně
z IBKR (při výpadku celého IBKR je doplní tastytrade) a pak je projde
v pořadí. I když mezitím cena doběhla k cíli, rozhodne stop, který padl ve
výpadku. Na každou díru čeká engine nejdéle 15 minut; minuty, které se do té
doby nedoplní, přeskočí a zapíše do logu jako neověřený výsledek. Do v1.25
hodnotil při výpadku jen poslední cenu a stop ve výpadku přehlédl: 3. 9.
zapsal setup NQ 1003 jako cíl +3 R místo stopu −1 R.

**Timeout za cenu v settle.** Setup, který do settle své expirace nezasáhl cíl
ani stop, skončí za close poslední svíčky před settle (16:00 ET, tj. 22:00
našeho času) a čas uzavření je settle. Dřív se brala cena z okamžiku, kdy
engine timeout zjistil (restart ve 22:50, pondělí po svátku), a výsledek se
lišil o desítky bodů. Starší výsledky opraví jednorázový přepočet, až ho
schválíš; přepíše i MFE/MAE a opravený setup si v databázi pamatuje původní
hodnoty. Setupy, které vznikly na „zamrzlé“ ceně během výpadku (vstup, jaký
trh v té minutě neměl, např. ES 1004 3. 9.), přepočet sám neopraví —
rozhodneš o nich podle reportu.

**Souhrn nahoře = celá historie, ne posledních 200 (v1.23, #1319).** Čísla nad
tabulkou počítá server ze **všech** setupů instrumentu aktuální mechaniky
detektoru; přepínač **Včetně starší mechaniky (N)** přidá i starší verze.
Po přepnutí zůstanou dosavadní čísla ztlumeně na místě, dokud server nepošle
nový souhrn — přepínač nezmizí a stránka neposkočí.
Tabulka pod nimi je jen **stránka posledních 200 setupů** — je-li historie
delší, stojí nad ní „Tabulka ukazuje posledních 200 z 604 setupů". Do v1.22
se „celkem" omylem sčítalo jen z těch 200 řádků, takže číslo s každým novým
setupem klouzalo (ES v5: obrazovka +690 $, celá historie −2 338 $ na
1 kontrakt). Když server souhrn nedodá, obrazovka ukáže chybu — z tabulky se
nic nedopočítává.

**Přechod na další expiraci v settle (v1.28, #1331).** Setup se vztahuje
k expiraci opčního řetězu a po jejím settle už žít nemůže. Settle je
16:00 ET (22:00 našeho času; v týdnech, kdy se USA a Evropa liší v přechodu
na letní čas, o hodinu jinak). Na kvartální datum (3. pátek března, června,
září a prosince) sleduje aplikace po rollu týdenní sérii nového kontraktu
(EW3/QN3), která se vypořádá také v 16:00 ET — kvartální pátek tak zůstává
živý celou seanci (v1.31, #1366; do té doby engine končil už v 9:30 ET). Ráno
v 9:30 ET (SOQ) se vypořádá jen standardní kvartální řetěz expirujícího
kontraktu — ten aplikace sleduje, jen když máš ve watchlistu pinovaný kontrakt
(`ESZ6` v prosinci). **Přesně v tu chvíli engine přepne
sběr dat, setupy, sondy i tendenci na další expiraci** — v pátek na pondělní.
Přechod trvá 1–2 minuty: minuta settle ještě uzavře, co k vypršelé expiraci
patří (otevřené setupy timeoutem, paper ordery, agregát mapy), a pak se
řetěz načte znovu. Graf přepne v téže chvíli sám
(v1.30, #1367), pokud expiraci vybrala aplikace; ručně zvolenou expiraci ani
zobrazenou poslední seanci s daty (banner o víkendu) nemění.

Nové setupy pak potřebují pár minut historie nad novým řetězem, než je
detektory najdou — úrovně staré a nové expirace se nemíchají. Do v1.28 engine
přepínal až o půlnoci UTC a do té doby běžel nad vypršelým řetězem; od v1.24
v tom okně (v létě 22:00–02:00, v zimě 22:00–01:00 našeho času) setupy
nevznikaly vůbec. To okno zmizelo.

**Setupy vzniklé po settle se do souhrnu nepočítají.** Z doby před v1.24
jich v databázi zůstává přes 80 (mechanika v5, jeden z nich obchodovatelný
s upozorněním). Každý takový řádek je v tabulce ztlumený a nese štítek **po
settle, mimo souhrn**; tooltip štítku vysvětlí proč. Přepínač **Jen
obchodovatelné v tabulce** je skryje, takže tabulka sedí se souhrnem. Ze
souhrnu, účtu, brzd, brány šablon, kalibrace confidence i kouče jsou
vyřazené. Pod rozdělením se vypíše **Vyřazeno ze souhrnu (vznik po settle
vlastní expirace): N**, takže nic nezmizí potichu. Počet u přepínače
**Včetně starší mechaniky (N)** zahrnuje všechny řádky starších verzí,
i vyřazené.

**Setupy nad zamrzlým spotem se do souhrnu nepočítají (#1346).** Při
výpadku datového streamu stála cena a několik setupů vzniklo nad cenou, kterou
trh v té minutě neměl (vstup mimo 1min bary — ES 1004, ES 1049, NQ 1048, 1184,
1203). Od opravy #1346 takové setupy nevznikají; ty starší jsou trvale
označené. V tabulce jsou ztlumené se štítkem **vstup mimo bary, mimo souhrn**,
přepínač **Jen obchodovatelné v tabulce** je skryje a pod rozdělením se
vypíše **Vyřazeno ze souhrnu (vstup mimo bary, zamrzlý spot): N**. Ze souhrnu,
Knihovny, účtu, brzd, brány šablon, kalibrace confidence i kouče jsou
vyřazené stejně jako setupy po settle; v databázi zůstávají.

| Dlaždice | Co znamená |
|---|---|
| **Aktivní / Uzavřené** | běžící setupy / setupy s výsledkem (cíl, stop, timeout) |
| **Úspěšnost** | podíl uzavřených s kladným výsledkem v R (i kladný timeout) |
| **Ø R / Σ R** | průměrný / celkový výsledek v násobcích rizika (1 R = vzdálenost entry–stop) |
| **Hrubý výsledek (1 kontrakt)** | Σ (R × stop v bodech × hodnota bodu; ES 50 $, NQ 20 $) — každý setup rovným dílem jeden kontrakt, obchodovatelný i stínový |
| **Poplatky** | Σ poplatků uzavřených podle instrumentu, reálně bez × 10 (Settings → Risk management, #1402): ES a NQ 4,48 $ za kontrakt a obchod, MES a MNQ 1,22 $ (ceník IBKR). Tooltip ukazuje obě sazby; R se náklady nesnižuje, hrubý výsledek a poplatky jsou zvlášť |
| **Čistý výsledek** | hrubý výsledek − poplatky |
| **EV / obchod (hrubě)** | očekávaný výsledek jednoho obchodu na 1 kontrakt před poplatky (viz níže) |

**Proč může být Σ R kladné a dolary záporné:** R je vztažené k riziku
obchodu, dolary jsou absolutní. Setup se širokým stopem (40 b ES = 2 000 $ na
kontrakt) prodělá na stopu víc, než kolik vydělá několik výher s těsným
stopem — proto rozhoduje řádek **Účet**, kde sizing (#1185) velikost pozice
podle stopu srovná.

**Rozdělení obchodovatelné / stínové / před risk pravidly.** Tabulka pod
dlaždicemi rozdělí tentýž souhrn (pořád 1 kontrakt na setup) podle verdiktu
risk pravidel. Význam skupin říká i krátký text pod tabulkou, protože na telefonu
se tooltip neukáže (#2041):
- **Obchodovatelné** — setupy, které by se reálně zobchodovaly (stop v rozpočtu, brzdy neaktivní, šablona s prokázaným edge);
- **Stínové** — setup vznikl a měří se, ale neobchoduje se; tooltip řádku nese počty podle důvodu (brána šablony, strop stopů šablony, stop nad rozpočtem, brzdy);
- **Před risk pravidly (do 15. 9. 2026)** — setupy z doby před risk pravidly, verdikt u nich neexistuje. Prázdný řádek se nekreslí (v mechanice v6 žádný takový setup není).

Tentýž obchod dvou šablon (stejný vstup, stop i cíl) se v součtech počítá za každou
šablonu (#2042, rozhodnutí A 21. 12.), takže den s takovou dvojicí nese obchod dvakrát.

**Účet 50k — co by reálně vydělal účet** (řádek se zeleným pruhem): jen
**obchodovatelné** uzavřené setupy s kontrakty ze serverového sizingu —
hrubě (kontrakty × R × stop × bod), poplatky (kontrakty × poplatek), čistě,
% účtu a max drawdown (chronologicky podle uzavření). Dlaždice 1 kontrakt
výše měří detektor, tenhle řádek odpovídá na otázku „kolik by vydělal účet".
Reálně na MES/MNQ jsou dolary ÷ 10. Poplatky setupů od 30. 10. 2026 ne: jsou
reálné za ES a NQ (#1402). Starší setupy nesou poplatek své doby, 10 $ za kontrakt
(1 $ na mikro × 10), takže součet účtu přes tento přechod míchá obě konvence (po
bumpu na mechaniku v6 souhrn výchozí počítá jen setupy s reálným poplatkem). Čistý
výsledek v reálných mikro dolarech ukazuje Knihovna (čistě v $) a USD simulace.

**Denní statistika seance** (obrazovka Setupy): nad seznamem je souhrn dnešního
dne — **Uzavřeno v seanci** (počet uzavřených, k tomu „+ N aktivní“), kolik
úspěšných a kolik ztrátových, úspěšnost v %, největší ziskový a největší ztrátový
obchod, **Σ R dnes** (hlavní metrika, ADR-0030; #2041), od v1.12 **Σ dnes hrubě** —
denní bilance v dolarech (na 1 kontrakt, stejná konvence jako hrubý výsledek
v souhrnu: zisk zeleně, ztráta červeně), od v1.23 **poplatky dnes** a
**Účet dnes čistě** (jen obchodovatelné setupy dne), **kolik procent účtu se
vydělalo nebo prodělalo** (hrubě, 1 kontrakt) a **kolik procent bylo
maximálně v riziku**. Řez je podle **Globex seance**, ne kalendářního dne,
takže nedělní večer patří pondělí. Uzavřený setup patří seanci **uzavření**:
setup vzniklý večer v předchozí seanci a uzavřený v noci je v dnešních číslech,
i když v tabulce řazené podle vzniku leží u včerejška (text pod dlaždicemi to říká).
Aktivní setup patří seanci vzniku. Dolary váží každý setup šířkou jeho stopu
(R × stop × hodnota bodu), proto se pořadí dne v dolarech a v Σ R může lišit. První dlaždice **Seance** ukazuje, ke
kterému obchodnímu dni čísla patří; po 17:00 CT se blok sám přenačte na novou
seanci (do minuty), i když zrovna nevznikl žádný setup.

**EV / obchod (Expected Value):** v historickém souhrnu na Setupech a jako
karta ve Stats → Výkon setupů. Vzorec: (Win Rate × Avg Win) − (Loss Rate ×
Avg Loss) — průměrný očekávaný výsledek na jeden obchod. **EV > 0 znamená,
že přístup dlouhodobě vydělává peníze; EV < 0, že dlouhodobě ztrácí.**
Na Setupech je EV v dolarech na 1 kontrakt, ve Stats v jednotkách R
(kde je číselně totéž co Ø R) — přidaná hodnota je v **rozkladu**: na první
pohled vidíš, jestli výsledek táhne win rate, velikost výher, nebo ho sráží
velikost proher. Tooltip dlaždice i karty nese celý dosazený výpočet.

**Kontra-režimový filtr:** obchod proti gamma režimu (long v negativní gammě / short v pozitivní — „fade v červeném", nejčastější ztráta z kap. 18) má u odrazu od zdi a neúspěšného průrazu přísnější podmínky: musí ho potvrdit CumΔ přes delší okno (30 min), jinak setup nevznikne. A po kontra setupu uzavřeném na stop má stejná šablona 45min pauzu na další kontra pokus — brání sérii ztrát v trendovém dni. Potvrzené setupy poznáš v zdůvodnění podle „Kontra-režim potvrzen tokem".

---

## 15. Stavová lišta — co znamenají údaje

| Údaj | Význam | V pořádku |
|---|---|---|
| `Greeks X/Y` | Kolik kontraktů řetězce má kompletní data (bid/ask/volume/Greeks) | X = Y |
| `Repair: retrying N…` | Kontrakty čekající na opakované načtení | Nezobrazuje se, nebo malé N |
| `Lines NN %` | Vytížení market data lines účtu | < 100 % |
| `Disk X / Y` | Obsazení disku daty / limit | X < Y |
| `IBKR: connected :7496` | Stav spojení + port | connected |
| `IBKR: vypnuto` | Na serveru je vypnutý přepínač Settings → IBKR na serveru: Gateway stojí záměrně, server jede přes tasty a upozornění „Výpadek spojení s IBKR“ nechodí (#1977). Lišta se přepne s dalším stavem z enginu, nejpozději do minuty | jen když jsi IBKR vypnul |
| `● Live HH:MM` / `Stale` / `Prohlížení` | Čas posledních dat; `Prohlížení` = stroj v roli prohlížení nesbírá (kap. 3, `IBKR: —`) | ● Live, čas se hýbe |

---

### Novinky v1.5 ve stavové liště

- **Lines %** je od v1.5 **měřená hodnota** — špička souběžně obsazených
  market data linek od minulého údaje (registr subskripcí: sweep dávka +
  trvalé streamy), ne konfigurační konstanta. Strop účtu je 100 linek;
  typická špička sweep okna je ~85 %.
- **Badge FA α / ρ** (u FA odhadu OI) — kalibrovaný faktor per symbol + počet
  kalibračních dnů, v tooltipu jeho význam.
  - Do mechaniky v6 **„FA α=0.34 · 12 dní“**: α čistého toku z midpoint testu; do první
    kalibrace jede engine na defaultu 0,4 a badge se nekreslí.
  - Od v6 (#1403, ADR-0061) **„FA ρ=0.27 · 16 dní“**: ρ = podíl objemu strany za seanci,
    který se ráno propíše do OI. Engine ho každé ráno kalibruje z řetězu další expirace
    proti skutečnému ΔOI (medián přes strany, EMA přes dny); pro aktivní 0DTE řetěz, který
    se nekalibruje, je to proxy. Den s mezerou snímků řetězu
    za otevřeného trhu bod nedá. Díky zpětné kalibraci FA jede od bumpu hned.
  - Bez 5 platných dnů ρ je FA vypnutý a badge ukáže **„FA nekalibrováno n/5“**. α z čistého
    toku je jiná veličina a počítá se jako 0 dnů, bez stavu „0/5“ (ne default α);
    ad-hoc pohled FA nemá a badge se u něj nekreslí (#1632, #1666).
- **Catch-up** — první minuty po startu enginu jsou označené příznakem
  (CumΔ má vysvětlující popisek): kumulativy se dopočítávají ze session
  archivu, ne od nuly.

---

## 16. Deep-linky

Aplikaci lze otevřít rovnou v konkrétním stavu pomocí URL parametrů:

```
http://127.0.0.1:8080/?view=dashboard          # obrazovka: chart | dashboard | chain | setups | news | stats | console | settings
http://127.0.0.1:8080/?theme=light             # téma
http://127.0.0.1:8080/?price=line&opacity=60   # cenová křivka s viditelností 60 % (default jsou svíčky)
```

Parametry lze kombinovat.

---

## 17. Řešení potíží

| Příznak | Příčina a řešení |
|---|---|
| Stavová lišta `IBKR: offline` | TWS neběží / není přihlášené / vypnuté API / špatný port. Zkontroluj TWS/Gateway, pak Settings → Stav enginu → **Přepojit IBKR** (kap. 13). |
| Alert „delayed market data“ | Chybí live subskripce CME v Client Portal (viz kap. 2). |
| `Stale` místo `● Live` | Data se přestala hýbat — obvykle výpadek TWS↔IB (v TWS bývá hláška o connectivity). Vyřeší se samo, případně re-login TWS. |
| **Banner „Zařízení spalo — dočítám data, zatím zobrazen stav z HH:MM"** | Počítač nebo telefon s otevřenou aplikací spal (#1784). Aplikace se po probuzení sama znovu připojí, dočte data a načte stavovou lištu; do té doby graf ukazuje stav z doby před spánkem a banner to říká. Zmizí sám, jakmile se data dočtou. Dokud po probuzení nejede síť nebo API, zůstává; dvě neúspěšná dočtení po sobě ho vystřídají bannerem „Data se nedaří obnovit“. |
| Lišta grafu ukazuje „demo data“ | API odpovědělo, že pro symbol a den data nejsou (čerstvě přidaný ticker, expirace mimo retenci). Zkontroluj, že engine je online a sbírá. |
| Lišta grafu ukazuje „bez dat“, nad grafem „API je nedostupné nebo se spouští“ | API neběží nebo se po restartu ještě spouští — graf je prázdný a aplikace to zkouší znovu každých 5 s; demo data se v tu chvíli neukazují, aby nevypadala jako skutečná (v1.31, #1355). Trvá-li to přes minutu, zkontroluj `docker compose ps`. |
| **Alert „OI nedorazilo“** | IBKR dodává Open Interest pro ES opce jen jednou denně (ráno, po publikaci CME). Do té doby heatmapa jede z volume a GEX úrovně mohou být ploché. Engine to zkouší každých 30 minut sám — není třeba nic dělat. |
| Prázdná heatmapa | Mimo obchodní hodiny nevznikají nové snapshoty — použij playback pro přehrání posledního dne. O víkendu se od v1.13 poslední seance s daty otevře sama (kap. 4). |
| **Banner „Pro … nejsou uložená data — zobrazena poslední seance …"** | Pro vybranou expiraci není uložený žádný den, takže graf ukazuje **jiný den**, než odpovídá kalendáři (#946). O víkendu a svátku je to v pořádku; **ve všední den to znamená, že sběr pro dnešek neběžel** — zkontroluj TWS/Gateway a stav enginu. Ruční volba expirace banner zavře. |
| **Banner „Rekonstruováno N min z dxFeed …"** | Engine naběhl pozdě a chybějící minuty barů doplnil z tastytrade (kap. 6). Cena a objem za ten úsek jsou doplněné, **CumΔ chybí** — není to porucha, jen přiznaná díra. Křížek banner zavře. |
| **Po restartu Docker Desktop nejde uložit Settings, watchlist je prázdný** | Frontend držel starou adresu API a vracel 502. Od v1.13 se to spraví samo do ~10 s (#993); u staršího buildu pomůže `docker compose restart frontend`. |
| **Změnil jsem port v Settings a engine se nepřepojil** | Od v1.13 platí změna do sekund i bez spojení (#992). Pokud jsi port měnil v `.env`, hodnota ze Settings ho **přebíjí** — změň ji i tady. |
| **Neděle večer: žádné svíčky** | CME Globex otvírá **v neděli 17:00 chicagského času = 18:00 New York = 24:00 SELČ**. Do půlnoci našeho času se ES/NQ neobchodují — svíčky se objeví pár minut po otevření. (Všední dny: denní přestávka 22:00–23:00 SELČ.) |
| Symbol „zmizel" z watchlistu | Watchlist se nenačetl (např. restart služeb v nevhodný moment) — od v0.1.4 se sám obnovuje po 15 s a při návratu do okna; případné chyby přidání/odebrání ukazuje hláška pod formulářem. Stačí chvíli počkat nebo obnovit stránku. |
| Po aktualizaci aplikace nevidím nové funkce | Prohlížeč drží starý build v cache — dej **Ctrl+Shift+R** (hard reload). |
| TWS/Gateway spadlo po přihlášení na mobilu | Limit jednoho přihlášení IBKR. Od v1.17 aplikace jede dál z tastytrade (pipeline se založí z posledního známého řetězu, cena, zdi, OI i svíčky z tasty); po opětovném přihlášení v TWS/Gateway se sama vrátí k IBKR. |
| **Přihlásil jsem se na mobilu a data stála** | Market data jsou u IBKR **per uživatel**, takže je mobil přetáhne k sobě (error 10197) — aplikace zůstane připojená, jen jí přestanou chodit ticky. Řeší to sama: do **30 s** převezme cenu a do **3 minut** celý opční řetěz **tastytrade** a v hlavičce se rozsvítí jantarový chip; od v1.17 se od 3. minuty doplňují i **svíčky** (úsek označený jako doplněný) a když mobil shodí i Gateway, pipeline se založí z posledního známého řetězu a tasty (alert „degradovaný start"). Po návratu IBKR se přepne zpátky (cena po 60 s, řetěz po 5 čistých minutách). Dělat nemusíš nic. **Co z tasty není:** opční objem a Prémie $ ve strike profilu, panely Vol, OptVol a Delta flow — stojí do návratu IBKR. CumΔ do mechaniky v6 stojí taky, od v6 běží dál z tisků tastytrade (ADR-0057, #1632). |
| **Chip „⤳ řetěz: tastytrade" v hlavičce** | Běží záložní zdroj dat (viz řádek výše). Graf, heatmapa, zdi, GEX úrovně, OI i greeks jedou dál (greeks na strikech, kde je dxFeed neposílá, dopočítává BS model — v řadě zdrojů greeks jako `computed`). **Do mechaniky v6 stojí CumΔ a net objem** — tastytrade denní objem ve stejném významu nedodává a vymyslet ho by bylo horší než ho přiznat; rozjedou se samy po návratu na IBKR. **Od v6 běží CumΔ a net objem dál z tisků tastytrade** (ADR-0057), chybí jen rozklad objemu na tisky a zbytek bez tisku; tooltip chipu říká, který případ platí (#1632). |
| **Ukazatel Greeks/OI/OHLC má pomlčku** | Hodnotu teď nejde změřit — engine ji neposlal, typicky když neběží TWS nebo pár vteřin po startu. Rozdíl proti žlutému ukazateli: žlutá znamená **naměřenou díru**, pomlčka **žádné měření**. |
| **Po startu počítače nic neběží** | Zkontroluj, že běží **TWS** — po restartu Windows se nespouští sama. Engine na ni čeká minutu a pak se rozjede i bez ní (cena poteče z tastytrade), opční data ale bez TWS nevzniknou. Pipeline naskočí sama, jakmile se TWS přihlásí; restartovat aplikaci není potřeba. |
| Aplikace nejde otevřít (:8080) | `docker compose up -d` v adresáři projektu; první start po rebootu chvíli trvá. |

---

### Obchodní den aplikace

Obchodní den (Daily svíčka, denní osa, CumΔ reset) je **Globex seance**:
od 17:00 CT předchozího dne do 17:00 CT — ne kalendářní půlnoc. Nedělní
večer proto patří pondělnímu dni a restart aplikace uprostřed seance
kumulativy **nenuluje** (dopočtou se od otevření seance).

---

## 18. Obchodní čtení — režimy trhu, Dyn GEX a flip

Tahle kapitola překládá vrstvy aplikace do rozhodnutí: **kdy hledat long, kdy short a kdy si sedět na rukách.**

### Co dělají dealeři: tlumení vs. zesilování

Market makeři (dealeři) drží protistranu opcí a průběžně se zajišťují futures:

- **Long gamma (kladný NetGEX, zelená):** zajišťování je nutí **prodávat do růstu a nakupovat do poklesu** → jdou proti pohybu, trh **tlumí**. Cena se drží v range, odrazy fungují.
- **Short gamma (záporný NetGEX, červená):** musí **kupovat do růstu a prodávat do poklesu** → jdou s pohybem, trh **zesilují**. Trendy a prudké pohyby.

**Klíčové pravidlo: režim neříká směr, říká, KTERÝ TYP obchodu dnes funguje.** Zelený režim = obchoduj návraty (fade od hran). Červený režim = obchoduj průrazy (momentum). Nejčastější ztráty = fade v červeném dni, honění breakoutu v zeleném.

**Co režim NEříká: jak velký bude den (v1.15, #876).** Změřeno na 63 seancích
ES + NQ (20. 7.–4. 9. 2026): close skončil mimo pásmo expected move v **30 %**
dnů s negativní gammou a v **36 %** dnů s pozitivní — rozdíl −6 p. b.,
95% interval [−28, +16], průměrný rozsah dne 2,3× vs. 2,4× EM. Hypotéza
„v červeném režimu se EM proráží častěji" se tedy **nepotvrdila**; pokud něco,
je to naopak, a rozdíl je v mezích šumu. To, jestli EM dnes drží, říká
**volatilitní režim** (karta Volatilita, kap. 11f): v nízké volatilitě close
skončil uvnitř EM v 94 % seancí, ve zvýšené a krizové jen v 36 % — bez ohledu
na barvu gamma režimu. Prakticky: **režim ti vybírá typ obchodu, vol režim
vybírá, jak daleko smíš cíl a stop položit.** Zelený den ve zvýšené volatilitě
znamená fade, ale s cílem uvnitř pásma, které dnes pravděpodobně neudrží —
tedy dřívější výběr zisku, ne držení k hraně EM. A hrana EM se **dotkne
v 86 % seancí**: dotyk sám o sobě není zpráva, teprve close mimo ano.

### Settle a gamma crunch

**Settle** = vypořádání expirace: u denních ES/NQ opcí **20:00 UTC (22:00 SELČ, 16:00 New York)**. V tu chvíli opce zaniknou a jejich gamma z trhu zmizí — model i mapa počítají právě do tohoto okamžiku.

**Gamma crunch:** gamma opce je největší přesně na striku a čím méně času zbývá, tím je špičatější — ráno široký kopec přes několik strikes, večer úzká jehla na jednom striku. Zajišťovací toky tak mají poslední 1–2 hodiny největší páku: cena se buď **přilepí** k velkému striku (pin), nebo po proražení **prudce akceleruje**. V Dyn GEX mapě to vidíš jako stahování barev do tenkých jasných pásů směrem doprava.

### Jak číst Dyn GEX mapu (dropdown **Dyn plocha** v řádku přepínačů)

Dyn GEX je **samostatná podkladová vrstva, ne mód**: vybírá se v dropdownu **Dyn plocha** a kreslí se POD zvoleným měřeným módem (např. OI+OTM) — průhledná místa měřené mapy ukážou pole, koncentrace ho překryjí. Kontury (Contours) při zapnuté vrstvě obrysují pole.

Vedle Dyn GEX (gamma, zelená–červená) jsou v dropdownu dvě další modelované plochy:

- **Dyn Charm** (jantar–modrá) — toky od plynutí času: jak se s blížícím settle mění delta pozic a kudy potečou zajišťovací příkazy jen proto, že běží hodiny. Nejsilnější poslední hodiny seance.
- **Dyn Vanna** (teal–fialová) — toky od změny volatility: kudy se přehedgovává, když IV skočí nebo spadne (zprávy, FOMC). Čti spolu s VEX módem.

Vždy je aktivní jen jedna plocha; barvy ploch vysvětluje i **Legenda** v sidebaru.

![Dyn GEX pole — modelovaný NetGEX přes pásmo a čas](img/dyn-gex-pole.png)

- **Vlevo od předělu** = naměřená historie (profil minutu po minutě, tehdejší IV/OI). **Vpravo od předělu** (ztlumené, svislý předěl = „teď") = modelovaná budoucnost do settle z aktuálního snapshotu.
- **Zářivě zelená = brzda i magnet zároveň.** Cena tam zpomalí, lepí se, odrazy od hrany zóny jsou pravděpodobnější a cena se k ní vrací (pin).
- **Zářivě červená = klouzačka.** Pohyb tudy zrychluje — odraz nečekej, spíš projetí.
- **Bledé oblasti = vzduchoprázdno.** Nikdo tam nic nedrží, cena projde bez odporu.
- **Rozhraní zelené a červené v čase = dráha dynamického flipu.**

### Jak se Dyn GEX plocha čte — a jak ne

Čtyři omyly, do kterých spadne každý, kdo je zvyklý číst grafy jako křivky:

**1. Zelená není cesta nejmenšího odporu — je to zóna největšího odporu.**
Uvnitř zeleného pásma market makeři pohyb aktivně brzdí; cena tam bývá
**uvězněná**, ne že by tudy klouzala. Cesta nejmenšího odporu je tam, kde je
mapa **tmavá nebo červená**. Intuice „cena se drží podél pásma" přitom není
úplně mimo — silné zelené pásmo opravdu funguje jako koridor a cena v něm
zůstává. Jen je to **koridor z tření, ne z hladkosti**: uvnitř čekej
postranní pohyb a návraty ke středu, pod pásmem rychlejší, trendovější pohyb.

**2. Stoupající pásmo neznamená rostoucí cenu.** V projekci pásmo často
stoupá doprava — není to předpověď růstu. Jak vypadávají nejbližší expirace,
zbývá struktura z delších kontraktů, jejichž open interest leží výš. Je to
**důsledek složení trhu, ne směrová šipka.** Čáry ber jako **hranice režimu,
ne jako trajektorii.**

**3. Dvě kontury čti jako polohu vůči pásmu:**

| Kde je cena | Co to znamená |
|---|---|
| **nad oběma** čarami | uvnitř tlumící zóny — výkyvy se zaplácnou, spíš postranní pohyb |
| **mezi čarami** | přechodové pásmo, tlumení slábne |
| **pod oběma** | mimo zónu — brzdy jsou pryč, pohyb se rozjede snáz |

Vzdálenost čar = **ostrost přechodu** (blízko u sebe = „pustí to najednou").
Speciální případ: leží-li obě kontury **nad** cenou, není to koridor, ve
kterém jsi — je to **strop nad hlavou**, na kterém by se případná rally
zpomalila.

**4. Budoucnost je spočítaná ze zmrazeného dneška.** Projekce předpokládá,
že open interest i volatilita zůstanou dnešní a mění se jen zbývající čas.
To v realitě neplatí — **čím dál doprava, tím spekulativnější** (pár dní
solidní, za měsíc náčrt). **Ostré útesy u expirací jsou spolehlivější než
absolutní čísla:** že po expiraci struktura zmizí, je jistota daná
kalendářem; přesná síla pásma je odhad.

**Jednotka ($/bod vs. $/1 %).** Engine počítá a ukládá vždycky jen surové
**$/bod**; přepínač **Jednotka** v řádku přepínačů je čistě zobrazovací a
objeví se jen s plochou **Dyn GEX**. **Dyn Charm** a **Dyn Vanna** mají pevnou
jednotku **dolarové delty** (#1401): charm = kolik $ delty dealerům přibude
nebo ubude **za den** jen plynutím času, vanna = kolik $ delty přibude nebo ubude
při změně IV o **1 bod**. Obojí je hodnota enginu × cena hladiny P. Váha P²/100
z $/1 % by u nich nedávala smysl, protože nejde o pohyb ceny (dřív ukazovala
na ES ~79× víc).

| Jednotka | Jak ji číst |
|---|---|
| **$/bod** | kolik dolarů gamma expozice připadá na **1 bod** pohybu podkladu — surová, mechanická veličina |
| **$/1 %** (výchozí) | kolik dolarů podkladu musí dealeři **přeobchodovat při pohybu o 1 %** |

Převod **není** dělení stem, ale váha **P²/100**, kde P je cena dané cenové
hladiny (ne spot). Dvě P v tom jsou proto, že 1 % je P/100 bodů (první P) a
delta se ještě převádí z kusů na dolary notional (druhé P). Vyšší hladiny
tak mají přirozeně větší váhu. **$/1 %** je výchozí, protože je srovnatelná
napříč cenovými hladinami i napříč dny s různou úrovní indexu.

Obě varianty ukazují **tutéž strukturu**, liší se jen důrazem — **znaménka
ani poloha flipu se přepnutím nemění**.

> **Co přepínač NEovlivňuje:** zdi, GEX levels, flip a setupy. Ty se počítají
> z měřeného pole a zůstávají v původních jednotkách. Přepínač působí na plochu
> Dyn GEX a na GEX křivku ve strike profilu; Dyn Charm a Vanna mají pevnou dolarovou deltu.

> **Nezaměň s druhým „Jednotkou".** Pod strike profilem dole je vlastní
> přepínač **Jednotka P/C poměru** (kontrakty / prémie / notional, kap. 7) —
> jiná věc, jen shodou okolností stejné slovo. Přepínač jednotek Dyn GEX je
> jediný a je nahoře v liště přepínačů.

**Postup čtení odshora dolů:**
1. najdi předěl **Today/projekce** — vpravo od něj nejsou data, ale model,
2. podívej se, **kde je cena vůči barvám** (v zeleném = fade den, v červeném/bledém = momentum),
3. přes **Walls: Flip** si ukaž hranici zelené/červené,
4. najdi **nejbližší expiraci** a chip „odpadá X %" — co z dnešní struktury zítra nebude,
5. **kontury** ti řeknou, jak ostré ty hranice jsou.

### Denní Forward GEX — gamma útesy týdne

V **Daily** pohledu se zapnutou plochou Dyn GEX pokračuje osa přes budoucí
obchodní dny (přepínač **Projekce dnů**: settle / +1 den / týden):

- **Předěl Today** odděluje naměřené dny od modelu; projekční sloupce jsou
  ztlumené a měřená heatmapa se do budoucna nekreslí vůbec — model nese jen
  podkladová plocha.
- Každý budoucí den se počítá z dnešního OI **mínus expirace, které do té
  doby odpadnou** — každý kontrakt žije do své vlastní expirace. Mezi dny
  proto vznikají **ostré svislé předěly — gamma útesy**. Nalevo od expirace
  může být pásmo silně zelené, hned napravo bledé: struktura, která dnes
  cenu drží, po expiraci neexistuje. Trh, který se týden nehnul, se po
  expiraci klidně rozjede — nemuselo se stát nic víc, než že vypršely opce,
  které ho držely.
- **Oranžové čárkované svislice** označují expirační dny s popiskem „po exp
  X −38 %" (podíl odpadlé gammy); **OPEX** (třetí pátek) je sytější
  a silnější — bývá to největší útes měsíce.
- Útesy se záměrně **nevyhlazují** — skok je signál, ne šum.
- V replayi se projekce nekreslí (model má smysl jen od živého „teď").

### Setupy — doplnění šablon (v1.5)

- **T7 trend_continuation** — pro trendové dny bez dotyku zdi: cena daleko od
  opěrné zdi (práh v násobcích ATR, kalibrováno 12×ATR), na správné straně
  flipu, protilehlá zeď je cíl; spouštěč pullback k EMA20 + odmítnutí.
  Vznikla, protože trendový den neměly šablony T1–T5 co detekovat.
- **T4 gamma_momentum** — brána CumΔ je nově **kvantilová** (horních 25 %
  dne), ne absolutní extrém. Šablona zatím sbírá data pro kalibraci;
  pozitivní expektanci neprokázala — ber ji jako měřicí, ne obchodní.
- Prahy šablon jsou **verzované** (`mechanics_version`) — po změně mechaniky
  se staré setupy nemíchají do statistik nových.
- **Čísla šablon (T1, T2…) jsou závazná a nerecyklují se.** I vypnutá nebo
  zahozená šablona si číslo nechává — historické záznamy v track recordu ho
  nesou dál a přidělit ho jiné mechanice by obě populace spláclo do jedné
  statistiky. Volná čísla se přidělují z jednoho seznamu v kódu, ne podle
  zadání jednotlivých úprav.

### Setupy a poloha v tlumící zóně (v1.16, #1060)

Kalibrace nad 985 uzavřenými setupy (#575) ukázala, že **kde vůči tlumící
zóně Dyn GEX setup vzniká, odděluje expektanci**: uvnitř pásma Ø +0,21 R
(úspěšnost 37 %), mimo pásmo −0,24 R (27 %), bez pásma −0,15 R. Hloubka
polohy je přenositelná mezi ES a NQ — na rozdíl od bodových prahů i ATR.

Poloha se měří hloubkou `band_depth` v místě entry: **−1** profil na ceně
nulový (bez pásma) · **0** hrana All · **1** hrana Major · **2** vrchol profilu.
Z ní vzniká štítek na kartě setupu a ve sloupci **Pásmo** obrazovky Setupy:

| Štítek | Hloubka | Posun důvěry do bumpu v6 | Čtení |
|---|---|---|---|
| **uvnitř pásma** | (1, 2] | +10 | entry nad hranou Major — hedging cenu tlumí |
| **přechod** | (0, 1] | ±0 | mezi hranami All a Major |
| **mimo pásmo** | (−1, 0] | −15 | pod hranou All — tlumení slabé |
| **bez pásma** | −1 | −15 | profil bez tlumící zóny (čistě negativní gamma) — nejsilnější podoba „mimo" |

**Důvěra = jen měřený základ** (od nasazení #1403, verdikt #1064 z 8. 10. 2026).
Na 502 setupech mechaniky v5 se efekt polohy nepotvrdil: skupina „block“ nebyla
horší, bodově byla lepší. Posun podle polohy proto platí jen u setupů vzniklých
do bumpu v6, nové setupy mají ve štítku „±0“ a důvěra se rovná základu z track
recordu (nebo konstantě šablony). Štítek polohy zůstává jako informace.

**Co se NEděje:** žádný setup se neblokuje a žádná šablona se nevyřazuje
(rozhodnutí 7. 9. 2026 — tvrdá brána zamítnuta; verdikt #1064 ji nezapnul).

**Stínová brána.** K setupu se zapisuje, co by udělala dvě kandidátní pravidla —
tooltip štítku je ukazuje, obrazovka Setupy má pro ně dlaždice se žlutým pruhem
(počet uzavřených · Ø R per skupina):

- **jen poloha** — mimo pásmo / bez pásma by setup nevznikl (block), zbytek prošel;
- **poloha × gamma režim** — uvnitř vždy, přechod jen v negativní gammě, mimo
  nikdy; bez známého režimu je verdikt „nerozhodnuto" a do skupin nevstupuje.

![Setupy — dlaždice stínové brány (žlutý pruh) a sloupec Pásmo se štítky polohy](img/setupy-pasmo.png)

**Verdikt #1064 (8. 10. 2026)** nad 502 uzavřenými setupy mechaniky v5 se třemi
síty proti šumu (min. 100 setupů v nejmenší skupině, Wilsonova dolní mez rozdílu
nad nulou, permutační test interakce poloha × režim): předregistrovaná předpověď
„block horší o ≥ 0,2 R než pass“ neplatí (jen poloha: Ø R pass +0,07, block +0,19),
takže se žádné pravidlo naostro nezapíná a zrušil se i posun důvěry. Dlaždice
a verdikty se zapisují dál; přeměřit je jde kdykoli skriptem
`scripts/measure_band_gate_1064.py`.

### Risk management malého účtu (v1.19, #1185)

Účet se v aplikaci vede v jednotkách **plného kontraktu** (ES 50 $/b, NQ
20 $/b) jako **50 000 $**. Ty obchoduješ **MES/MNQ** (1/10 plného kontraktu):
reálných 5 000 $ ≡ 50 000 $ v aplikaci, **1 kontrakt v aplikaci = 1 mikro
reálně**, body sedí 1:1, dolary jsou ×10 (reálně ÷ 10). Poplatky se ×10
nenásobí: jsou reálné podle instrumentu (řádky Poplatek níž, #1402). Rozhodnutí z 15. 9.
2026 po analýze 1 128 setupů: 71 z nich ztratilo přes 1 000 $ na plný kontrakt —
všechny kvůli stopu ≥ 32 b ES / ≥ 73 b NQ, a setupy s velkým stopem byly
zároveň nejhorší obchody (v5: −0,34 R vs. +0,06 R se stopem v rozpočtu).

**Pravidla, která engine počítá u každého setupu** (Settings → Risk management):

| Pravidlo | Default | Co dělá |
|---|---|---|
| **Riziko na setup** | **1 %** = 500 $ (50 $ reálně) | kontrakty = ⌊rozpočet / (stop b × hodnota bodu)⌋ → 1 kontrakt při stopu ≤ **10 b ES / ≤ 25 b NQ**; těsnější stop = víc kontraktů (ES 4 b → 2 ks) |
| **Tvrdý strop** | 2 % = 1 000 $ | ztráta jednoho setupu nikdy nad 2 % účtu, i kdyby se riziko zvedlo |
| **Poplatek za kontrakt a obchod (ES, NQ)** | 4,48 $ | reálný round-trip podle ceníku IBKR (USA, do 1 000 kontraktů měsíčně): za stranu 2,24 $ = komise 0,85 + CME 1,38 + NFA 0,01; bez × 10 (#1402, do té doby 10 $ = „1 $ na mikro × 10“). Nese souhrn setupů, účet a paper u ES a NQ |
| **Poplatek za kontrakt a obchod (MES, MNQ)** | 1,22 $ | za stranu 0,61 $ = komise 0,25 + CME 0,35 + NFA 0,01. Nese paper u MES a MNQ a od mechaniky v6 i náklad brány šablon a Knihovny: + skluz 1 tick na stranu, celkem MES 3,72 $ a MNQ 2,22 $ za obchod |
| **Denní brzda** | −3 R | po realizované ztrátě −3 R za seanci (obchodovatelné setupy, ES i NQ) nové setupy jen **stínově** do konce seance (17:00 CT), každý den včetně pátku — ne do settle; alert do zvonku a pushe jednou za seanci od každého symbolu, restart enginu ho nezopakuje (#1943) |
| **Týdenní brzda** | −6 R | totéž za obchodní týden: počítá se od otevření pondělní seance (neděle 17:00 CT) a stín platí do konce obchodního týdne (neděle 17:00 CT) |
| **Strop stopů šablony** | 2 / den | třetí pokus téže šablony po dvou stopech za seanci je stín, až do konce seance (17:00 CT) |
| **Brána šablon** | zapnuta, n ≥ 30, okno 60 seancí | obchodovatelná je jen šablona **na daném symbolu**, jejíž **dolní mez očekávání** (jednostranný 95% interval Ø R ze setupů téhož symbolu se stopem v rozpočtu) je kladná; ES a NQ se hodnotí zvlášť; ostatní se dál měří, ale neobchodují. Do mechaniky v5 z hrubého R, od v6 z **čistého R** po nákladech 1 mikra (poplatek mikra + skluz 1 tick na stranu, #1402) — na ES se stopem 2,4 b je to −0,31 R na obchod |
| **Zkouška — výchozí rozpočet** (v1.27) | 10 setupů / −3 R | předvyplní dialog Zkoušky v Setupy → Knihovna (meze 1–20 setupů a 0,5–6 R); běžící zkoušky si nesou rozpočet ze zahájení |

**Stín vs. obchodovatelný.** Setup **vzniká vždy** (měření nesmí přestat —
právě velké stopy chceme dál vidět), ale nese verdikt: sloupec **Účet** v
obrazovce Setupy ukazuje `1 ks · 400 $` (kontrakty · ztráta na stopu) u
obchodovatelného, nebo `stín: stop nad rozpočtem rizika` / `denní brzda` /
`šablona bez prokázaného edge` u stínu. Stínový řádek je ztlumený, **nechodí
do pushe** a nevstupuje do bilance účtu; přepínač **Jen obchodovatelné v
tabulce** ho z tabulky schová (souhrn nahoře ukazuje rozdělení vždy). Tooltip štítku nese rozpočet, stop v bodech, verdikt brány (n, dolní
mez) a stav brzd (dnes / týden v R). U setupů vzniklých před v1.24 je „týden“
součet za 84 dní, ne za obchodní týden: týdenní brzda omylem sčítala celé okno
brány šablon (#1322). Stav v době vzniku se zpětně nepřepisuje.

**Brána po symbolech (v1.25, #1325).** Brána hodnotí každou dvojici šablona ×
symbol zvlášť: trend_continuation na ES má svůj verdikt a na NQ jiný. ES a NQ se
u téže šablony chovají jinak (jiný typický stop i dopad skluzu), takže edge musí
prokázat každý symbol sám; starší setupy se dopočítají hodnotou bodu vlastního
symbolu. Do v1.24 brána omylem míchala setupy obou symbolů a každý symbol ji
počítal nad jiným vzorkem. Tutéž šablonu proto mohla ve stejnou chvíli pustit na
NQ a zablokovat na ES a verdikt NQ přeskakoval i několikrát za hodinu. Setupy
vzniklé před v1.25 nesou verdikt podle staré logiky a zpětně se nepřepisují.
Symbolem se myslí ticker z watchlistu: pinovaný kontrakt (např. `ESZ6`, viz
„Pinovaný kontrakt ve watchlistu“ níže) má vlastní vzorek, nepřebírá ho od
`ES` a začíná od nuly. Než nasbírá 30 vlastních uzavřených setupů šablony,
jsou všechny jeho setupy stínové, a protože pinovaný kontrakt obvykle žije jen
roll týden, zůstane v praxi stínový celý.
**Co to znamená:** k 30. 9. 2026 nemá žádná šablona kladnou dolní mez na žádném
symbolu (trend_continuation je v bloku na ES i NQ, ostatní šablony nemají 30
vzorků), takže nové setupy jsou stínové: nechodí z nich push a bilance účtu
stojí. Od v1.27 jde bránu pro vybranou buňku šablona × ticker vědomě přebít
**Zkouškou s rozpočtem** v Setupy → Knihovna (níže); sizing a brzdy platí dál.
Zaškrtávátko **Brána šablon** v Settings zmizelo — vypnout bránu celou by byla
druhá cesta k obchodování všeho bez rozpočtu (zůstalo jen jako nouzová cesta přes
API). Kritérium brány se 28. 10. přehodnotilo na datech od 30. 9. (#1334) a zůstává
kladná dolní mez Ø R při n ≥ 30 za 60 seancí. Od mechaniky v6 se počítá z čistého
R po nákladech mikra (#1402): na ES se stopem 2,4 b stojí náklad 0,31 R na obchod,
na NQ se stopem 16 b jen 0,07 R. Druhé kritérium (Ø čistého R posledních 20 obchodů buňky > 0) se zatím
jen měří ve stínu (připomínka #1715). Vzorek brány je vždy jen z aktuální
mechaniky: po přechodu na v6 začíná každá buňka od nuly a do 30 uzavřených setupů
v6 jsou její setupy stínové, pokud ji nepustí Zkouška.

![Setupy — sloupec Účet: stín „stop nad rozpočtem rizika“ / „šablona bez prokázaného edge“, nad tabulkou Kouč nad setupy](img/setupy-ucet-risk.jpg)

**Bilance účtu.** Řádek **Účet 50k** v Setupech a karta **Účet 50k** ve
Stats → Výkon setupů: Σ (kontrakty × R × stop × bod − poplatky), počet
obchodů, počet stínů, poplatky a max drawdown v $ — od v1.23 z celé historie
(#1319). Poplatek setupů od 30. 10. 2026 je reálný podle instrumentu setupu, bez
× 10 (#1402): u ES a NQ 4,48 $ za kontrakt a obchod. Starší setupy nesou 10 $ za
kontrakt (1 $ na mikro × 10), součet přes přechod proto míchá obě konvence. Při
obchodu mikry platí ÷ 10 jen pro P/L, ne pro poplatky; reálný čistý výsledek
v mikro dolarech ukazuje Knihovna (čistě v $).
Vedle toho zůstává **USD simulace (#679)** podle kalkulačky (Settings → Trading) —
ta počítá s tvým reálným účtem, mikro kontrakty a náklady mikra (do v5 konstanty
2,49 / 1,74 $, od v6 poplatek mikra + skluz 1 tick na stranu).

**Co to (ne)slibuje.** Pravidla zaručují, že účet přežije sérii ztrát (1 %:
max drawdown ~19 % v simulaci nad v5; 2 %: ~39 %) a že ztráta přes 1 000 $
v aplikaci (100 $ reálně) je z definice nemožná. **Nezaručují zisk** — edge
mechaniky v5 byl ≈ 0 R a vzorek brány v6 začíná od nuly, takže brána šablon
zpočátku všechny setupy označí za stín (nedostatek vzorku), dokud buňka nemá
30 uzavřených setupů v6 nebo ji nepustí Zkouška. Živé obchodování má smysl až po ~60 seancích, kdy bilance
obchodovatelných setupů drží nad nulou. Přepnutí na 2 % až po ≥ 50 živých
obchodech s edge ≥ +0,2 R. Zvětšovat stop kvůli sizingu je špatně — stop se
nezvětšuje, zpřesňuje se vstup.

**Změna parametrů.** Settings → Risk management: každé uložení založí novou
verzi parametrů setupů s povinným důvodem (audit), engine ji převezme do
sekund (detektor setupů i paper, #1402); už vzniklé setupy a uzavřené paper
obchody si nesou hodnoty, se kterými vznikly. Od v1.27 bez
důvodu (aspoň 3 znaky) tlačítko uložit nejde — dřív se místo chybějícího důvodu
zapsal náhradní text. Stádium jednotlivých šablon (Stín, Zkouška) se v Settings
nemění, patří do Setupy → Knihovna.

![Settings → Risk management a Notifikace (Telegram)](img/settings-risk-management.jpg)

### Knihovna setupů — stádia Auto / Stín / Zkouška (v1.27, #1323)

Brána šablon rozhoduje za tebe, a dnes říká „ne“ všem buňkám. **Knihovna**
(Setupy → podzáložka Knihovna) je místo, kde rozhoduješ ty — vedle čísel, ze
kterých se rozhoduje. Jednotkou je **buňka šablona × ticker**: trend_continuation
na NQ je jiná buňka než na ES, a pinovaný kontrakt (např. `NQZ6`) má vlastní buňku,
stádium nastavené pro `NQ` pro něj neplatí.

**Hlavička** ukazuje okno brány (60 seancí) a mechaniku, stav **brzd účtu**
(„den -1.0 / -3.0 R · týden -2.5 / -6.0 R“, stopy šablony za seanci, aktivní
brzda červeně) a **zkoušky** s čerpáním (skončená s důvodem „vyčerpaná“ nebo
„jiná mechanika“). Brzdy se počítají napříč všemi symboly, stejně jako v enginu.
Buňka s nastaveným Stínem nebo Zkouškou je v Knihovně vždy, i když ticker
(třeba pinovaný kontrakt) mezitím z watchlistu vypadl — zkoušku tak vždy vidíš
a můžeš vrátit.

**Tabulka** — každý řádek je buňka:

| Sloupec | Co znamená |
|---|---|
| **Setup** | číslo a název šablony (T7 Pokračování trendu) |
| **Ticker** | ticker z watchlistu (vč. pinovaného kontraktu) |
| **Stádium** | Auto / Stín / Zkouška; u zkoušky čerpání „3/10 · -1.0 z -3.0 R“. Skončená zkouška se hlásí jako „Auto (zkouška vyčerpána)“ nebo „Auto (zkouška skončila)“ po změně mechaniky. Klik otevře dialog změny |
| **Brána teď** | verdikt spočítaný **teď** týmiž funkcemi jako engine: ✓ pass, ✕ block, „· 24/30“ = nedostatek vzorku (n z minima), plus dolní mez ØR (LB; do v5 z hrubého R, od v6 z čistého) |
| **ØR hrubě**, **ØR čistě** | dva sloupce: průměrný výsledek v R ze vzorku brány; čistě = po nákladech 1 mikra (do v5 konstanty ADR-0030: komise 2 × 0,62 $ + skluz 1 tick za obchod, MES 2,49 $ a MNQ 1,74 $; od v6 poplatek mikra ze Settings + skluz 1 tick na stranu, MES 3,72 $ a MNQ 2,22 $, #1402). Krátký stop zvedá náklad v R — na ES může kladné hrubé ØR čistě klesnout pod nulu. Tooltip ukáže i **čistě v $**: součet za vzorek v reálných mikro dolarech při skutečném sizingu (kontrakty z kontextu setupu) — kladné R může v dolarech prodělat |
| **Průkaznost** | n / n potřebné — kolik vzorků by prokázalo edge +0,2 R (jednostranně 95 %, síla 80 %); n potřebné nikdy neklesne pod minimum brány (30). Pod minimem se samými stejnými výsledky (dva stopy po −1 R) se neodhaduje — „—“ |
| **Rozhodnutelné** | za kolik seancí buňka při dnešním tempu vzorek nasbírá; „vzorek stačí“ = už ho má; **„v okně nedosáhne · max ~337/462“** = brána bere jen posledních 60 seancí, takže při dnešním tempu se do ní vejde nejvýš ~337 vzorků z potřebných 462 — edge +0,2 R brána neprokáže nikdy (rozhodne jen větší edge); „málo dat“ = n potřebné nejde odhadnout |

Ve výchozím stavu jsou řádky **seřazené podle průkaznosti**, ne podle ØR: malý vzorek
s vysokým ØR je náhoda, ne edge. Klik na záhlaví sloupce řadí vzestupně, další klik
sestupně; na mobilu, kde záhlaví chybí, se řadí výběrem **Řadit** a tlačítkem směru ▲/▼.
Buňky bez hodnoty („—“, „málo dat“, brána „vypnuta“) jsou v obou směrech na konci.
**Brána teď** řadí podle verdiktu (block → nedostatek vzorku → pass) a uvnitř verdiktu
podle LB; buňka bez LB je poslední ve svém verdiktu. V **Rozhodnutelné** je
„v okně nedosáhne“ nejdál od rozhodnutí — vzestupně za všemi odhady, sestupně první.
Filtry nad tabulkou zúží buňky podle tickeru, stádia (toho, které se teď uplatní —
skončená zkouška je Auto), brány, názvu setupu nebo na **jen ØR čistě > 0**
(„zobrazeno N z M“; **Zrušit filtry** vrátí všechny buňky a řazení nechá). Řazení
i filtry si pamatuje tento prohlížeč — na mobilu je nastavení zvlášť.
Tooltipy u čísel ukazují vzorec a vstupy. Pod tabulkou
jsou vyjmenované vyřazené šablony (`disabled_templates`), které se neměří vůbec.
Na úzké obrazovce (mobil) se řádky skládají do karet s popisky místo sloupců.

**Stádia buňky:**

| Stádium | Co se děje | Push | Účet a brzdy |
|---|---|---|---|
| **Auto** (výchozí) | jako dřív: sizing → brzdy → brána | jen obchodovatelné | jen obchodovatelné |
| **Stín** | setup vzniká, měří se, vstupuje do brány a je vidět v grafu i tabulce, ale **nikdy** není obchodovatelný (štítek „stín: ve stínu z rozhodnutí uživatele“) | ne | ne |
| **Zkouška** | přebije verdikt brány (block i nedostatek vzorku), dokud nevyčerpá rozpočet — N setupů nebo ztrátu X R | ano, se štítkem ZKOUŠKA | ano |

**Sizing a brzdy nepřebije žádné stádium.** Setup se stopem nad rozpočtem
nebo po denní brzdě zůstane stínem i ve Zkoušce. Brzdy mají přednost i před
Stínem (v tabulce Setupů pak vidíš důvod „denní brzda“).

**Zkouška a její konec.** Rozpočet se zadává při zahájení (výchozí 10 setupů
nebo −3 R, meze 1–20 setupů a 0,5–6 R). Čerpají ho jen setupy, které zkouška
opravdu pustila přes bránu; otevřený setup se započítá do počtu hned, do R až po
uzavření. Na šablonu a ticker je otevřený nejvýš jeden setup, takže rozpočet se
přečerpá nejvýš o něj. Po vyčerpání se buňka **sama vrátí na Auto** (rozhoduje
brána) a přijde upozornění **Konec zkoušky setupu**; nic se přitom nepřepisuje,
riziko smí systém jen snížit, zvýšit ho smíš jen ty. Zkoušku jde kdykoli
**obnovit** s novým důvodem — začne čerpat od nuly a v dialogu vidíš výsledek té
předchozí. Když engine nemůže přečíst výsledky (výpadek databáze), zkouška
bránu nepřebije. Zkouška platí od **příští minuty** po uložení a jen na verzi
mechaniky detektoru, na které začala: po nasazení nové mechaniky skončí (bez
upozornění, v Knihovně „Auto (zkouška skončila)“) a pro novou mechaniku ji
obnovíš vědomě sám — rozpočet se nikdy neobnoví bez tebe.

**Dialog změny stádia** (klik na stádium):

1. Vyber stádium. U Auto vidíš verdikt brány teď.
2. U Zkoušky nastav rozpočet. Štítek **edge neprokázán** znamená, že dolní mez
   ØR je ≤ 0 (nebo ji vzorek ještě nedává) — zkouška je obchod s reálnými
   penězi bez prokázané výhody. Dialog připomene, že **brzdy jsou společné
   napříč symboly**: ztráty zkoušky můžou denní nebo týdenní brzdou zastavit
   i ostatní obchodovatelné setupy.
3. Vyber **důvod** — čip (test naživo, edge neprokázán, drawdown, jiný režim
   trhu) a/nebo vlastní text. Bez důvodu uložit nejde.
4. Řádek **Změní se** shrne dopad (push, účet, brzdy). **Uložit → verze N**
   založí novou verzi parametrů setupů; engine ji převezme do sekund a nové
   setupy se jí řídí (Zkouška od příští minuty). Už otevřené setupy si nesou
   stádium platné při vzniku.

**Kde zkoušku uvidíš dál:** obchodovatelný setup ze zkoušky má ve sloupci Účet
štítek „· zkouška 3/10“ a tooltip s čerpáním; souhrn v Přehledu má řádek
**· z toho Zkouška** (podmnožina obchodovatelných — nesčítat znovu) a mezi důvody
stínu „ve stínu z rozhodnutí uživatele“. Push nového setupu na Telegram nese
šablonu (např. „T7 trend_continuation“), stádium a řádek důkazu (ØR hrubě
a čistě, n / n potřebné, brána). Když dolní mez ØR není kladná — u setupu ze
zkoušky vždy — začíná řádek štítkem **edge neprokázán:**, jinak **Důkaz:**.

**Co Knihovna (zatím) neumí:** detail setupu s grafem výkonu, úpravy prahů
šablon a nové setupy přijdou v dalších fázích #1323. Diskreční setup (např. NQ
+ Fibonacci) si zatím založ jako kartu v Deník → Playbook a obchody jí značkuj
i s plánovaným stopem.

### Denní setupy — měřený setup „Slabý závěr“ (v1.33, #2113; v1.34, #2127)

Setupy → podzáložka **Denní setupy**. Je to jiný druh setupu než šablony v Přehledu
a v Knihovně: obchod se drží přes noc, nejdéle dva dny, a aplikace ho **jen měří**.
Záložka ukazuje ES a NQ pod sebou bez ohledu na to, který instrument máš v grafu,
a sama se obnovuje jednou za minutu.

**Pravidlo (definice v1).** Po obchodním dni, který zavřel ve spodní pětině svého
rozpětí (IBS pod 0,2), nákup 1 mikro kontraktu na open dalšího baru. Stop je
2,5× denní ATR(20) pod závěrem dne signálu. Výstup na open po dni s IBS nad 0,5,
nejpozději po dvou dnech. Měří se od 27. 11. 2026.

**Proč jen měřený.** Stop je vždy nad rozpočtem rizika (stovky až tisíce dolarů
na 1 mikro), takže to není obchodovatelný setup podle pravidel účtu:

- nepřijde k němu upozornění a nemá stádia ani bránu;
- nepočítá se do brzd ani do souhrnu Přehledu a Knihovny, součty jsou zvlášť;
- USD jsou skutečné za 1 mikro kontrakt po nákladech (MES 5 $ za bod, MNQ 2 $
  za bod), ne ×10 jako v Přehledu;
- žádný výsledek ani verdikt není svolení obchodovat.

**Stav záznamu** (rámeček pod názvem instrumentu):

- **běží**: úloha symbol sleduje. Den vyhodnotí po jeho skončení; minuty běžícího
  dne prochází jen s čekajícím signálem nebo otevřeným obchodem, nejvýš po 5 minutách;
- **čeká** (žlutý rámeček) s důvodem: pipeline symbolu neběží, kontrakt není
  znám, běží startovní doplnění barů, nebo se ověřuje přepnutí kontraktu.
  Pokračuje sama, až bude mít, co potřebuje;
- **stojí** (červený rámeček) s důvodem. Stojí-li kvůli přepnutí kontraktu,
  **sám se nerozjede**: rozjede ho jen session na tvou výzvu, po dohledání
  příčiny. Stojí-li kvůli chybě vyhodnocení, úloha to zkouší znovu při každém běhu;
- **vyhodnoceno do** je poslední minuta, kterou úloha prošla. Bez signálu a bez
  obchodu je to konec posledního uzavřeného dne, takže den starý čas (přes víkend
  starší) není výpadek. Je vidět vždy,
  takže poznáš, jak stará čísla čteš; **poslední uzavřený den** je den, ze
  kterého je karta.

Když je místo instrumentu věta **„Záznam na tomto stroji ještě není“**, úloha tu
ještě neběžela (do prvního výpočtu je vypnutá). Červená věta „Záznam … nejde
vyhodnotit“ znamená vadný záznam symbolu: karta a obchody se pak neukazují, aby
se za ně nevydávala prázdná čísla. Hláška „Server teď neodpovídá“ říká, že údaje
jsou z posledního úspěšného načtení. Věta „Karty pravidel v2 server nedodal“
znamená, že API běží ve starší verzi než záložka; karta v1 a obchody jsou vidět dál.

**Výhrady k datům.** „Bar s příznakem“ je den, kterému chyběly nebo byly vyřazeny
minuty, „den bez baru“ obchodní den bez použitelných minut. Patří sem i dny
historie pro ATR před začátkem měření.

**Přepnutí kontraktu.** Řádek ukazuje starý a nový kontrakt, hranici, mezeru
v bodech a kolik minut jiného kontraktu se nepoužilo. „Prozatímní, ověřování
běží“ znamená, že hranice a mezera se ještě mohou změnit.

**Karta řady** je jen z uzavřených dnů:

| Dlaždice | Význam |
|---|---|
| Obchody · Neprovedené signály | uzavřené obchody; signály, které nevstoupily, zvlášť |
| Úspěšnost · Σ R · Ø R | podíl obchodů v zisku; R = USD obchodu / riziko od vstupu ke stopu |
| USD uzavřených | součet uzavřených obchodů za 1 mikro po nákladech |
| Hodnota řady | totéž včetně otevřeného obchodu oceněného závěrem dne |
| Držení 1 MES / 1 MNQ | měřítko: 1 mikro držené od začátku měření za stejné období, bez nákladů |
| Největší propad · Nejhorší den | z denní řady všech obchodních dnů |
| Sharpe ± chyba · Sharpe z měření | roční Sharpe denní řady se směrodatnou chybou a hodnota z měření do 25. 11. 2026 (ES 0,92, NQ 0,82); se Sharpe setupů v Přehledu ho nejde srovnat |

**Kontrolní body** jsou data, ve kterých se řada hodnotí: 24. 2. 2027 a 28. 5. 2027
jen kolaps, 29. 11. 2027, 28. 11. 2028 a 29. 11. 2029 i verdikt („kladná hrana
doložena“, „výkon z měření zamítnut“, jinak „otevřené“). Stav je výpočet z denní
řady. Jako verdikt platí, až má každá výhrada k datům zapsanou příčinu.

**Knihovna obchodů** (nejnovější signál nahoře; na mobilu je každý řádek karta):

- **Stav:** čeká na vstup, otevřený, uzavřený, neprovedený; přes roll je u obchodu
  mezera („roll +63.50 b“).
- **Náhled** (kurzíva, žlutý štítek) je řádek neuzavřeného dne: do uzavření dne
  se může změnit a do karty nevstupuje.
- **Neprovedený signál** nese důvod: pozdní rozhodnutí (den signálu se uzavřel
  až ve vstupní minutě nebo po ní), vstupní minuta chybí, nebo open na stopu
  či pod ním. Ve sloupci Vstup je u něj vstupní minuta, ne vstup.
- **Důvod výstupu:** stop, pravidlo (IBS nad 0,5), čas (druhý den).
- **R a USD** jsou jen u uzavřeného obchodu.
- **Ceny** jsou upravené o mezery přepnutí kontraktu: od prvního přepnutí se od
  cen v grafu liší o součet mezer (i stop a vstup obchodu, který roll nepřekročil).
  Časy jsou v čase prohlížeče.
- **Pravidla v2** (poslední sloupec, v1.34) ukazují stav tří podmínek u signálu,
  jak ho aplikace zapsala při uzavření dne signálu; později se nemění. Obchod v1
  se stavem „platí“ pravidlo vzalo, se stavem „neplatí“ vynechalo, „bez dat“ nese
  důvod. Za stavem jsou přečtené hodnoty (flip a total GEX, put wall, max pain)
  a čas řádku, ze kterého se četlo; u max pain z archivu OI čas přečtení. Závěr
  dne a úrovně jsou tu ve **skutečných cenách kontraktu**, ostatní sloupce
  v cenách upravených o mezery přepnutí. Stav má i neprovedený signál, i když
  obchodem žádného pravidla není.

**Pravidla verze 2 (v1.34, #2127).** Pod kartou v1 jsou u každého instrumentu tři
menší karty. Každé pravidlo je **výběr z obchodů v1**: vezme obchod v1, jen když
u jeho signálu platila podmínka z opčního positioningu. Obchod je jinak stejný
jako ve v1 (stejný vstup, stop, výstup i náklad).

| Karta | Pravidlo vezme obchod v1, když | Z čeho se čte |
|---|---|---|
| `v2_gamma` | závěr dne je na flipu nebo nad ním; bez flipu, když je total GEX kladný | úrovně řetězu s expirací další obchodní den, ke konci obchodování dne signálu |
| `v2_put_wall` | závěr dne je nad put wall (závěr přesně na zdi nestačí) | put wall řetězu dne signálu před US openem (9:30 ET) |
| `v2_max_pain` | max pain je nad závěrem dne | max pain řetězu s expirací další obchodní den: z archivu OI ve chvíli, kdy aplikace den uzavírá; u dnů, které skončily před jejím prvním výpočtem (zpětný dopočet od 27. 11. 2026 do nasazení), z minutového logu ke konci obchodování |

- **Dlaždice** znamenají totéž co u karty v1, jen se počítají přes obchody, které
  pravidlo vzalo. Ve dnech, kdy běží jen obchod, který pravidlo nevzalo, se jeho
  Hodnota řady nemění. Držení 1 mikra je stejné číslo jako u karty v1. V nadpisu
  karty je počet otevřených obchodů, které pravidlo vzalo.
- **Srovnání** pod dlaždicemi dělí uzavřené obchody v1 do tří skupin: **vzalo**
  (podmínka platila), **vynechalo** (neplatila) a **bez dat** (podmínku nešlo
  vyhodnotit). U každé je počet, Σ R a Ø R. Počty tří skupin dávají dohromady
  počet obchodů karty v1. Otevřený obchod do skupiny přibude, až se uzavře.
  Neprovedený signál není obchod a není v žádné skupině.
- **Proč pravidla nemají verdikt.** Karty jsou popis. Obchodů v1 je asi 37 ročně
  na instrument a pravidlo z nich vezme jen část, takže rozdíl mezi skupinami za
  rok nic nedoloží. Proto pravidla nemají kontrolní body, Sharpe z měření ani
  stav „doloženo“. Kdyby z popisu později vzešel jeden filtr, je to nové
  rozhodnutí s vlastním zápisem předem a vlastním měřením. Žádné pravidlo není
  svolení obchodovat.
- **Kdy je stav „bez dat“.** Když aplikace v čase čtení nenašla platný řádek.
  Důvod je vždy napsaný: řetěz se nesleduje (týden rollu, pět obchodních dnů za
  kvartál), bez partice dne, žádný řádek před časem čtení, řádek starší než
  15 minut (sběr v tu chvíli stál), prázdný profil, řádek bez úrovně, archiv OI
  řetěz nenese, nebo hranice rollu mezi řádkem a závěrem. Obchod se signálem
  „bez dat“ pravidlo nevezme a ve srovnání se vede zvlášť, ne mezi vynechanými.

### Flip: naměřený vs. dynamický = flip ZÓNA

V aplikaci jsou dva flipy — **obě čáry měří totéž dvěma metodami**:

| | Kde | Barva | Metoda |
|---|---|---|---|
| **Naměřený flip** | hlavní graf | žlutá čárkovaná | průchod nulou kumulativního NetGEX z reálného OI, interpolace mezi striky; driftuje pomalu (hlavní vstup OI se přes den mění málo) |
| **Forward GEX** | Modelové Dyn GEX pole přes budoucí obchodní dny (Daily pohled): dnešní OI mínus expirace, které do daného dne odpadnou. Ukazuje gamma útesy. |
| **Gamma útes** | Skoková změna struktury po expiraci — gamma vypršených opcí zmizí ze dne na den. Svislice s „−X %" v Daily; chip „odpadá X %" v hlavičce pro dnešek. |
| **Settle watch** | Segment hlavičky „nad/pod X ±d b": nejsilnější zeď dne a vzdálenost k ní — teze „uzavřeme nad X?". |
| **FA odhad OI** | Odhad OI místo změřeného archivu: od mechaniky v6 ranní OI + ρ·objem strany za seanci (ADR-0061, jen růst OI), do v6 ranní OI + α·klasifikovaný čistý tok — dostupné dřív, ale je to odhad; přepínač OI: Měřené/FA odhad, kalibrovaný faktor ve stavové liště („FA ρ“, bez 5 platných dnů „nekalibrováno n/5“). Minuta bez FA řad je mezera, ne měřené OI. |
| **Dynamický flip** | pravý panel (+ rozhraní barev v Dyn GEX mapě) | žlutá čárkovaná (slabší) | nula Black-Scholes modelu na jemnější mřížce — hladší odhad „teď" |

**Rozdíl obou čar ber jako flip ZÓNU.** Blízko sebe = ostrá hranice režimů, signály čitelné. Rozjeté = hranice rozmazaná → **uvnitř zóny neobchoduj**, čekej, až cena opustí celé pásmo.

### Kouč — denní review a týdenní report (v1.20, #1187 fáze 3)

V Deníku nahoře je panel **🎓 Kouč**. Pro zvolený den (filtr dne; prázdný =
dnešní seance) a symbol projde všechny obchody typu *obchod* (ruční i paper)
a ke každému dá **příznaky s důkazem a cenou v R**:

| příznak | důkaz | trest |
|---|---|---|
| bez plánovaného stopu | obchod nemá `planned_stop` | 25 |
| vstup po denní brzdě | vstup při dnešních ≤ −3 R (jen ruční obchody — paper účet je blokuje) | 25 |
| revenge | vstup do 5 min po stopu na tomtéž symbolu | 15 |
| ztráta nad plánované riziko | realizováno pod −1,2 R (stop nedodržen) | 15 |
| bez setupu z playbooku | `setup_key` prázdný | 10 |
| nízké RRR | plánované RRR < 1,5 | 10 |
| předčasný výstup | ruční výstup a cena pak došla na cíl → „nechal jsi X R" | 10 |
| overtrading | 5. a další obchod seance | 10 |
| stop posunutý dál od entry | historie změn paper orderu (✎ v chipu) | 20 |

**Skóre disciplíny** dne = 100 − součet trestů (zeleně ≥ 85, žlutě ≥ 60).
U každého obchodu je i **využití pohybu** (realizované R / MFE v R). Pod tím
**týdenní report** (po–pá): počet, Σ R, úspěšnost, Ø R, disciplína, využití
pohybu a **1–3 pravidla na příští týden** — příznaky seřazené podle toho,
kolik R stály, s konkrétní radou („po stopu 15 minut pauza"). Kouč nic
nehádá: každá věta je číslo z deníku; posun stopu a zvětšování po sérii
výher přibudou, až paper ordery ponesou historii změn.

![Deník — panel Kouč (den bez obchodu: skóre —, shrnutí)](img/denik-kouc.png)

**Kouč nad setupy a denní doba (v1.20, #1201).** V záložce **Setupy** je nad
tabulkou blok **🎓 Kouč nad setupy** (60 dní, aktuální mechanika): doporučení
„⛔ Neobchodovat …" / „✅ Soustředit se na …" pro kombinace šablona × okno
seance, šablona × gamma režim, poloha v pásmu, obchodovatelnost a důvěra —
jen se vzorkem **n ≥ 30** a Wilsonovou dolní mezí úspěšnosti (Ø R ≤ −0,15
= vypnout, ≥ +0,20 = zdůraznit), seřazené podle Σ R. Pod tím nejlepší a
nejhorší okno dne a četnost příznaků setupů (proti režimu, mimo pásmo, stop
nad rozpočtem, nízké RRR, timeout, prodělečné okno). V panelu Kouč v Deníku
je sekce **Denní doba** zvlášť pro tvoje obchody a pro setupy: segmenty seance
(Globex noc · US premarket · US open +30 · RTH dopoledne · Poledne · Power
hour · Posledních 30 min · Po close) s Ø R, n, úspěšností a Σ R, nejlepší
zeleně, nejhorší červeně; okna pod 20 vzorků jsou označená jako malý vzorek.
Hodiny se počítají v pražském čase.

**Pinovaný kontrakt ve watchlistu.** Ticker `ES` znamená automatický front
kontrakt (engine roluje 8 dnů před expirací, ADR-0039). Když chceš vidět
přesně jeden futures kontrakt a jeho opční řetěz — typicky v roll týdnu
kvartální 0DTE na dobíhajícím kontraktu — přidej do watchlistu ticker
s kódem kontraktu: `ESU6`, `NQZ6` (kód měsíce H/M/U/Z + poslední číslice
roku). Pinovaný kontrakt **nahrazuje** automatický (stejný počet pipeline
a market data lines), platí až do expirace a v hlavičce nese štítek
`📌 kontrakt U6`. Má vlastní historii (setupy, statistiky) oddělenou od `ES`;
po expiraci ho z watchlistu odeber (engine hlásí chybu setupu).

**Magnet úrovně (#1223).**

![Chip magnetu v hlavičce — pozitivní gamma lepí cenu k těžišti](img/hlavicka-magnet.png)

Chip v hlavičce (🧲 / 📌 / ⚖️) a věta v Briefingu
nad verdiktem říkají jednou větou, kam dnešní positioning cenu **tlačí**
(negativní gamma → nejbližší put wall pod cenou, případně call wall nad ní),
kam ji **lepí** (pozitivní gamma → těžiště GEX) nebo že je **na hraně** (±5 b
od flipu), s odpočtem, kdy tlak zmizí (expirace zobrazeného řetězu). Je to
čtení existujících úrovní, ne signál; bez potřebné zdi se chip nekreslí.

**Akcie, ETF a indexy — ad-hoc pohled přes tastytrade (#206).** Do vyhledávání
symbolu zadej `SPY`, `QQQ`, `SPX`, `KO` nebo jakýkoli ticker s opcemi u tastytrade.
Engine pohled založí do sekund (bez IBKR market data lines): svíčky podkladu se
dotáhnou do minulosti (dxFeed Candle, s objemem), první heatmapa naskočí do
~10 s, dál se skládá po minutách. Zdi, flip a Max Pain **začínají v okamžiku
zapnutí** — historie opčního řetězu se zpětně nedá dopočítat. Pohled žije,
dokud ho máš otevřený (3 min po zavření se uklidí); setupy pro tyto tickery
nevznikají (jen ES/NQ), kouč ale vyhodnotí i ruční obchody na akciích z deníku.
Prémie v $ (panel PUT / CALL a profil v jednotce **Prémie $**) počítají
s **multiplikátorem 100** (jeden opční kontrakt = 100 akcií,
u indexu ×100). Dřív aplikace u akcií brala 50 jako u ES a ukazovala poloviční
částky (#1400). Produkt, jehož multiplikátor aplikace nezná (např. NG), ukáže
P/C jen jako poměr bez částek v $ a profil v kontraktech se štítkem
**Multiplikátor neznámý → kontrakty**.

**Roll týden a denní 0DTE.** Po roll date (8 dnů před kvartální expirací) sleduje
`ES` už nový kontrakt (Z6) a IBKR řetěz začíná až kvartální expirací. Denní 0DTE
do pátku běží ještě na dobíhajícím kontraktu (U6) — v aplikaci existují jen z
tastytrade jako **„jen heatmapa, bez zdí a úrovní“** (bez zdí, flipu, Max Pain
a Opt Vol; hlavička i kalendář to označí). Aplikace proto otevírá defaultně
nejbližší **IBKR** expiraci. Chceš-li 0DTE se zdmi, přidej v roll týdnu pinovaný
ticker `ESU6` — Briefing (karta Expirační týden) na to upozorní a nabídne
tlačítko **Přidat ESU6**.

**Shrnutí kouče.** Nahoře v panelu Kouč (Deník) je 4–6 vět složených jen
z čísel: týden (obchody, Σ R, úspěšnost, disciplína), nejdražší chyba, tvoje
nejlepší/nejhorší okno dne, okna setupů detektoru a hlavní doporučení pro
setupy. V **Briefingu** je ráno karta **🎓 Kouč — na co si dnes dát pozor**:
1–4 body (pravidla z týdenního reportu, prodělečné okno dne, setup k vypnutí).

### Paper účet v aplikaci — fáze 1 (v1.20, #1187, ADR-0040)

Trénink obchodování bez brokera: ordery se zadávají do aplikace, fily
simuluje engine proti živé ceně (1min bary; market na open dalšího baru
+ 1 tick, limit při protnutí úrovně, stop-first uvnitř svíčky, výstup na
stop s tickem proti, cíl přesně). Účet začíná na **50 000 $** v jednotkách
plného kontraktu (= 5 000 $ na MES/MNQ, viz Risk management) a vede si
vklady, equity a P/L po poplatcích. Poplatek je podle instrumentu orderu
z platné verze Settings → Risk management: ES a NQ 4,48 $, MES a MNQ 1,22 $ za
kontrakt a obchod; změnu převezme i za běhu (#1402). Každý uzavřený obchod skončí
**v Deníku** jako záznam typu obchod s tagem `paper` — plán vs. realita,
MFE/MAE, výsledek v R i $ — a je tak vstupem kouče.

**Risk vrstva blokuje:** order nad rozpočtem rizika (1 % equity), po denní
(−3 R) či týdenní (−6 R) brzdě nebo při zapnutém kill switchi se nepodá;
odpověď říká proč a kolik kontraktů by prošlo. Jedna pozice/order na
symbol, vše denní (v settle se pozice zavřou). Kill switch zavře vše
a zablokuje nové ordery, dokud ho neodblokuješ.

**Ovládání (fáze 2):** tlačítko **⚡ Order** v liště grafu otevře ticket
nad grafem — LONG/SHORT, typ (limit / market / stop-průraz), entry
(předvyplněný aktuální cenou), stop a cíl (výchozí −10/+20 b ES, −25/+50 b
NQ), počet kontraktů se dopočítá z rozpočtu (ukáže „riziko X $ · max N ks
· RRR"), setup z playbooku a poznámka. Nad rozpočtem nebo při brzdě je
tlačítko Podat zakázané s důvodem; odmítnutí serverem se vypíše. V hlavičce
je **chip 📒 paper účtu**: equity, R dne, brzda/KILL, pozice nebo čekající
order aktuálního symbolu s tlačítkem **✕ Zavřít/Zrušit** (provede se na
open dalšího baru) a tlačítko **KILL** (zavře vše, zablokuje nové; pak
„Odblokovat"). Entry/stop/cíl otevřeného orderu se kreslí v grafu jako
čárkované čáry (bílá/červená/zelená). Tlačítko **✎** u pozice v chipu
umožní **posunout stop nebo cíl**; posun stopu dál od entry nad rozpočet
server odmítne a každá změna se zapíše do historie — kouč z ní hlásí
„stop posunutý dál od entry“ (trest 20). Kontext orderu (režim, flip, zdi,
tendence, seance) se ukládá při podání a putuje s obchodem do Deníku (#932).

![Paper order ticket nad grafem: entry ze spotu, stop/cíl, kontrakty ze sizingu](img/paper-ticket.jpg)

### Kvartální expirační týden — roll, OPEX, SOQ (v1.20, #1189)

Třikrát… čtyřikrát do roka (3. pátek března, června, září a prosince) se
trh chová jinak než jindy a aplikace to od v1.20 ví:

| Kdy | Co se děje | Co ukazuje aplikace |
|---|---|---|
| **Roll date** — čtvrtek 8 dní před expirací (CME) | Objem a likvidita přecházejí do dalšího kontraktu (U6 → Z6). Starý kontrakt dobíhá: drží ho hedgeři AM-settled SPX opcí a ti, kdo chtějí cash settlement. | Engine od tohoto dne jede **na novém kontraktu** (bary, CumΔ, spot, řetěz) — cena v grafu sedí s tím, co obchoduješ na MES/MNQ. Chip ⌛ „roll proběhl", ⌛ v ose, alert. |
| **OPEX týden** (po–čt) | Cena tažená hedgingem dealerů, ne náladou: nad flipem long gamma = lepení ke strikům a stlačená volatilita, pod flipem short gamma = vzduchové kapsy a ostré odrazy. Ve středu ráno expiruje VIX (odejde gamma tlumící VIX); FOMC v tomto týdnu dopadá na trh s plnou opční pozicí. | Chip ⌛ „OPEX týden", karta **Expirační týden** v Briefingu se scénářem A (špatná nálada) / B (dobrá nálada) a tím, co sledovat. **Sentiment ber v OPEX týdnu jako šum.** |
| **Pátek 9:30 ET (15:30 CEST) — SOQ** | Kvartální futures a kvartální opce se vypořádají z **otevíracích cen všech 500 akcií** (Special Opening Quotation) — velká část „witchingu" proběhne ráno, ne odpoledne. Open bývá rozhozený proti noční ceně futures. | Kvartální futures a standardní kvartální opce končí v SOQ. Aplikace na kořenovém tickeru (`ES`, `NQ`) sleduje týdenní sérii nového kontraktu (EW3/QN3) — odpočet míří na **16:00 ET** a setupy i sondy běží celou seanci (v1.31, #1366). Na 9:30 ET míří jen u pinovaného expirujícího kontraktu (`ESZ6`). Alert „kvartální expirace proběhla". |
| **Pátek odpoledne / close** | Tichý drift k velkým strikům (pinning); v 16:00 ET expirují akciové opce, SPY, SPXW a probíhá kvartální rebalance S&P 500 — objemově největší den kvartálu. | Forward GEX ukazuje strukturu **po** expiraci (dnešní OI minus to, co odpadne); chip „odpadá X % gammy". |
| **Pondělí po** | Bez opční podpory: put wall, který držel, zmizel; trh, který do OPEXu trendoval, se zastaví nebo obrátí; týden po zářijové expiraci je sezónně jeden z nejslabších. Nálada se do ceny propisuje až teď. | Chip ⌛ „po OPEXu — bez opční podpory". |

**Dvě čísla, která rozhodují:** flip / put wall (zlom režimu) a dno negativní
gamma zóny pod ním. Směr po expiraci = kombinace toho, co udělá Fed, a kde
vůči flipu trh v pátek zavře.

**Proč to není jen zajímavost.** 15. 9. 2026 jel engine ještě na dobíhajícím
ESU6: RTH objem na sledovaném kontraktu spadl z ~1,07 M (11. 9.) na 176 k,
tisky 1/min — a úrovně byly v ceně, která se od obchodované (Z6) lišila
o ~275 b na NQ. Od v1.20 se front kontrakt volí podle roll date, ne podle
nejbližší expirace (`GEXLENS_FRONT_ROLL_DAYS`, default 8).

![Hlavička v OPEX týdnu: chip ⌛ kalendáře a chip 📒 paper účtu](img/hlavicka-kalendar-paper.png)

![⌛ v ose grafu na minutě expirace (VIX 15:30)](img/graf-expiry-marker.png)

![Briefing — karta Expirační týden](img/briefing-expiracni-tyden.jpg)

### Playbook: zelený režim (spot NAD flip zónou)

- **LONG:** cena spadne na hranu silné zelené zóny / put wall. Potvrzení: svíčky se zkracují, dolní knoty, prodejní tlak v CumΔ zpomaluje nebo diverguje (do mechaniky v6 čti linku CVD podkladu, kap. 8). Vstup od hrany, cíl střed pásma / nejbližší silný strike, **stop kousek POD zelenou zónu** (když brzda selže, nemáš tam co dělat).
- **SHORT:** zrcadlově od call wall / horní hrany zelené, zpět do středu range. Proražení zdi o pár ticků bez follow-through = extra palivo pro fade.
- **Ruce pryč:** od honění breakoutů — v zeleném dni většinou selžou.

### Playbook: červený režim (spot POD flip zónou / v červené)

- **SHORT:** průraz poslední zelené / flipu dolů s potvrzením CumΔ (padá s cenou; do mechaniky v6 linka CVD podkladu, kap. 8). Vstup **s pohybem**, cíl další zelený pás / put wall pod tebou, stop nad proraženou úroveň. Rychlé pohyby → kratší držení, rychlejší posun stopu.
- **LONG:** jediný spolehlivý = **reclaim flipu** — návrat nad žlutou, retest shora drží. Cíl první zelená zóna nad flipem.
- **Ruce pryč:** od „už to spadlo hodně" longů — zesilující dealeři je přejedou.

### Playbook: ráno po výprodeji (premarket squeeze)

Speciální případ červeného režimu s opačným ranním chováním. Když trh **zavře výrazně níž** a přes noc otevře v negativní gammě, leží pod cenou hromada **čerstvě otevřených putů** (včerejší zajišťování — na Řetězu je poznáš podle velkých kladných ΔOI na putech pod trhem). Dealeři jsou z té masy **dlouzí gamma**: každý pokles k ní je nutí nakupovat, a tak její horní **gamma okraj funguje v premarketu jako klouzavá podpora**, která má tendenci sunout index vzhůru směrem k Max Pain.

- **Nastavení:** mód **OI+OTM** (ranní OI + denní volume na OTM) + vrstva **Dyn GEX** + **kontury Major** — bílá kontura ohraničující červenou masu pod cenou je ten okraj; v projekční zóně vidíš, kam se během dne stočí.
- **Čtení:** dokud cena drží **nad okrajem**, ranní pullbacky k němu jsou nákupní příležitosti s cílem u Max Pain / první zelené zóny. Není to směrová sázka — je to mean-reversion tažená hedgingem.
- **Bonus naší aplikace:** **FA levels** ukazují, kam tok masu přes den stěhuje, dřív než to potvrdí ranní OI — 23. 7. FA předpověděl posun put zdi 7500→7475 tři hodiny předem.
- **Neplatí, když:** cena okraj ztratí (zpět běžný červený playbook — průrazy dolů), nebo když puty pod trhem nejsou čerstvé (ΔOI ≈ 0 — stará masa už je zahedgovaná).

### Playbook: večer (crunch, poslední ~90 minut)

- **Pin trade (nad flipem, cena u jasného zeleného pásu):** spot krouží ±pár bodů kolem velkého striku a každé odskočení se vrací → **fade obou směrů k tomu striku**, malé cíle, těsné stopy. Večer je brzda nejsilnější, tohle je nejspolehlivější verze fade.
- **Akcelerace (cena opustí poslední jasný pás):** další zelená až o několik strikes dál, mezi tím vzduchoprázdno → **jdi s průrazem**, cíl další jasný pás, nic proti tomu nestav.
- **Ruce pryč:** od fade uprostřed vzduchoprázdna a od držení pin obchodu poté, co cena pás opustí — crunch je binární: buď lepí, nebo katapultuje.

### Limity modelu (kdy mu nevěřit)

Pravá (modelovaná) část mapy vychází z **aktuálního snímku IV a ranního OI**: velký příliv nového OI nebo skok volatility pásy přeskládá; dnešní čerstvý positioning model nevidí. Ber večerní plán z mapy ~hodinu předem a průběžně ověřuj, že pásy stojí. Zdi navíc nejsou stejně silné: cenovka zdi ukazuje **dominanci v %** (podíl zdi na síle celé strany profilu) a úseky, kde zeď drží méně než 15 % síly strany, se kreslí ztlumeně tečkovaně — slabá zeď je jen statistické maximum, ne opora pro obchod. **Vždy křížově potvrď s měřenou vrstvou** (walls, GEX Levels, CumΔ) — model je navigace, měření je terén.

### Proč se naše úrovně liší od SPX služeb

GEXLens počítá GEX z **opcí na ES futures** (FOP) — podkladem je přímo ten
kontrakt, který obchoduješ. Striky, OI, spot i všechny úrovně jsou tedy
nativně v ES a **nikde se nic nepřevádí z indexu**.

Většina veřejných GEX služeb (SpotGamma, MenthorQ a podobné) počítá úrovně
nad **SPX/SPY**. Mezi SPX a ES je rozdíl (cost of carry), který se během
kvartálu smršťuje — proto **nelze porovnávat jejich čísla s našimi 1:1**.
Rozdíl není chyba ani jedné strany; jsou to úrovně nad jiným podkladem.

Praktický důsledek: náš flip na 6 812 a jejich flip na 6 78x můžou popisovat
tutéž strukturu. Srovnávej **vzdálenost úrovně od aktuální ceny téhož
podkladu**, ne absolutní čísla.

---

## 19. Slovníček pojmů

| Pojem | Význam |
|---|---|
| **GEX** (Gamma Exposure) | Odhad, kolik dolarů musí dealeři hedgeovat na 1 bod pohybu podkladu. Kladný = dealeři tlumí pohyb, záporný = zesilují. Počítá se z **opcí na ES futures** (FOP), takže všechny úrovně jsou nativně v ES — viz kap. 18, proč se liší od SPX služeb. |
| **Basis** | Rozdíl mezi cenou futures a indexu (cost of carry), který se během kvartálu smršťuje. **V GEXLens nikde nevystupuje** — podkladem opcí je přímo ES kontrakt. Relevantní jen při srovnávání s cizími SPX službami. |
| **Roll** | Přechod na další kvartální kontrakt (likvidita se stěhuje ~2. čtvrtek měsíce expirace). Cenová historie přes roll obsahuje skok o roll spread — není to pohyb trhu (ADR-0028). |
| **Knihovna setupů / stádium** | Setupy → Knihovna (v1.27): pro každou buňku šablona × ticker volíš Auto (rozhoduje brána), Stín (měří se, neobchoduje) nebo Zkoušku (přebije bránu do vyčerpání rozpočtu). Sizing a brzdy platí vždy. |
| **Průkaznost (n / n potřebné)** | Kolik vzorků buňka má proti tomu, kolik by prokázalo edge +0,2 R. Knihovna podle ní řadí, ne podle ØR. |
| **Flip (zero-gamma)** | Cena, kde kumulativní NetGEX prochází nulou — hranice mezi režimem komprese a expanze volatility. |
| **Dynamický flip** | Modelová verze flipu: nula Dyn GEX křivky (BS model, jemnější mřížka). S naměřeným flipem tvoří **flip zónu** (kap. 18). |
| **Dyn GEX (vrstva)** | Modelované pole NetGEX pro hypotetické ceny přes pásmo a čas — „jakou gammu potká cena na úrovni X v čase T". Zelená tlumí, červená zesiluje. |
| **Settle** | Vypořádání/konec životnosti expirace — denní ES/NQ opce 20:00 UTC (22:00 SELČ). Pak jejich gamma z trhu zmizí. |
| **PDC** (previous day close) | Včerejší close = **RTH close předchozí obchodní seance**: close poslední minuty před settle 16:00 ET (zkrácená seance 13:00 ET), v pondělí pátek — ne poslední minuta Globexu. Z něj hlasuje overnight ve verdiktu dne a je to úroveň PDC v cílech automatického scénáře (#1241, #1595), v kartě Včera a overnight, v gapu Ranního checklistu, v Úrovních obratu a v kontextu deníku (#1596; graf kreslí jen PDH/PDL). Předchozí seanci určuje kalendář obchodních dnů. Když jí chybí bar v RTH (výpadek sběru), overnight ve verdiktu hlasuje „bez dat“, verdikt je neúplný („bary včerejška: seance D bez US close“) a close starší seance se nebere (#1653). |
| **Gamma crunch** | Růst ATM gammy s blížící se expirací — zajišťovací toky mají večer největší sílu (pin, nebo akcelerace). |
| **Δ-vážení** | Pruhy profilu × delta opce = kolik futures dealer reálně drží. Večer polarizuje (OTM→0, ITM→1), proto strana pruhů „mizí". |
| **Call wall / Put wall** | Strike s největší koncentrací NetGEX nad/pod spotem. Pravděpodobnostní úroveň, ne bariéra — tržní význam má jen při dostatečné dominanci vůči zbytku profilu (viz cenovka zdi s %); úrovně se během dne přelévají, u 0DTE výrazně. Zdi i flip se počítají jen nad **obálkou striků**, které aplikace sleduje (od otevření seance cena ± 200 b, rozšiřuje se, když se cena přiblíží k okraji). Cenovka s **„⚠ u okraje“** (#1940) značí zeď nebo flip do 25 b od krajního striku obálky: zeď tam může být největší jen proto, že obálka useknula větší striky za ní. V měření 2. 11.–4. 12. 2026 to bylo u call wall ES 5,8 % minut RTH, u NQ 4–8 %. |
| **OI zeď** | Strike s největším otevřeným zájmem na své straně (call nad spotem, put pod ním) z denního OI archivu přes celý řetěz — magnet k expiraci, ne hedging teď. Kreslí se jen při podílu ≥ 20 % OI strany; nic se nedopočítává (kap. 5). |
| **Centroid (HVL)** | Vážené těžiště |NetGEX| profilu. |
| **Max Pain** | Strike, kde by při expiraci vypršelo nejméně hodnoty opcí — trh k němu v expiracích často „přišpendlí" (pinning). |
| **OI (Open Interest)** | Počet otevřených kontraktů; mění se jednou denně (CME publikuje ráno). |
| **ΔOI vs. včera** | Změna OI proti předchozímu **obchodnímu** dni (v pondělí proti pátku) — kde přes noc vznikly/zanikly pozice. |
| **Evo OI** | *Evolution* = vývoj. Spodní panel s celkovým OI (call/put) minutu po minutě. Spolu s objemem rozliší, jestli se pozice **budují** (objem ↑, OI ↑), nebo **zavírají** (objem ↑, OI ↓). Tlačítko Δ přepíná změnu od začátku osy vs. absolutní úroveň. |
| **Contours (kontury)** | Bílé izolinie nad zobrazeným polem na prazích % síly z p99 (Major 65/95, All 40/70, vždy dvě na stranu). Říkají, **jak ostrá** je hranice tlumící zóny — zdi říkají *kde*, kontury *jak ostře*. |
| **$/bod vs. $/1 %** | Jednotka Dyn GEX a GEX křivky (Charm a Vanna mají dolarovou deltu, #1401). $/bod = surové pole (gamma expozice na 1 bod pohybu). $/1 % = totéž vážené P²/100 — kolik dolarů dealeři přeobchodují při 1% pohybu; srovnatelné napříč cenovými hladinami, proto výchozí. Zdi, levels ani flip přepínač nemění. |
| **Δ Flow C/P** | Delta-vážený opční tok zvlášť za call/put stranu — na které straně se právě obchoduje. |
| **Cum Δ** | Kumulativní delta flow — součet (směr obchodu × velikost × delta × multiplikátor) přes den. |
| **Hot zóna** | Historický termín z původního návrhu (IBKR tick-by-tick pásmo ATM ±15) — nikdy nebyl v provozu a od v1.14 je nahrazen: stranu agresora pro celý sbíraný řetěz dodá dxFeed `TimeAndSale` (#615, ADR-0032). V textech o řetězu snapshotů znamená „hot zóna“ jen pásmo ATM ±15 strikes, které se sbírá každý cyklus. |
| **Stale** | Data starší než 5 minut — vizuálně odlišená. |
| **VEX** (Vega Exposure) | vega × OI per strana — kolik $ přecenění drží dealeři na striku při změně IV o 1 bod. „Volatility walls" před událostmi. |
| **Charm** | Citlivost delty na čas — zajišťovací toky, které vznikají jen plynutím času k settle. |
| **Vanna** | Citlivost delty na volatilitu — toky spuštěné skokem/propadem IV. |
| **FA levels** (flow-adjusted) | Flip/walls počítané z odhadu OI (od v6 ranní OI + ρ·dnešní objem strany, do v6 + klasifikovaný čistý tok) — ukazují stěhování úrovní dřív, než to potvrdí zítřejší OI archiv. |
| **SentIndex** | Souhrnný sentiment zpráv z news-engine — vážený součet klasifikovaných událostí s rozpadem po tématech; kladný risk-on, záporný risk-off. |
| **RISK ON / RISK OFF** | Stav SentIndexu vůči MA5/MA10 s potvrzením; historie přepnutí = vlny (Stats). |
| **Korekční epizoda (pokus / negace)** | Pokles denního SentIndexu o ≥ 1 σ pod 20denní maximum; pokus = zahlazeno do 10 obchodních dní, negace = ne. Předběžné parametry (v1.17, #565). |
| **Signál (NEWS/COMBINED)** | Empiricky gate-ovaná Long/Short nápověda z reakcí na zprávy; COMBINED navíc vyžaduje souhlas GEX kontextu. |
| **Gate / Wilson LB** | Podmínka spuštění signálů: bucket musí mít n ≥ 30 reakcí a spodní mez 95% intervalu úspěšnosti (Wilson lower bound) > 0,50 a |Ø reakce| ≥ 1 bp (ADR-0042). |
| **Tendence** | Souhrnný chip Strong Short … Strong Long z 12 složek positioningu a toku (flip, zdi, CumΔ, charm/vanna tok…); orientační, váhy zatím nekalibrované. Od mechaniky v6 (#1403, verze 5): sklon a rozchod CumΔ jen z tisků od burzy a jen v rámci seance (prvních 9 minut po otevření, 17:00–17:08 CT, a okno s mezerou nehlasují), poloha mezi zdmi má váhu 0 (v rozpadu zašedlá), Max Pain hlasuje jen 0–90 min do settle a hystereze pásma začíná s otevřením seance (#1460, #1581, #1584). Od mechaniky v6 se při zavřeném trhu (víkend, denní pauza) tendence nepočítá (#1622). Otevřená stránka drží poslední stav seance, po novém načtení o víkendu chip chybí, protože řada dne (UTC) nemá řádky; od v6 bez živé ceny (všechny zdroje spotu staré) nehlasují složky z polohy ceny (#1600). |
| **Drift** | Statistický rozchod čerstvé úspěšnosti bucketu s historickou — signál, že se trh vůči modelu změnil. |

---

*GEXLens · dokumentace je součástí repozitáře [kEchiCZ/GEX](https://github.com/kEchiCZ/GEX). Technický manuál pro správce a vývojáře: `docs/manual/ADMIN-MANUAL.md`.*
