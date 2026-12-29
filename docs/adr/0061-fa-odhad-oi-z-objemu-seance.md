# ADR-0061: FA odhad OI z objemu seance — OI + ρ·objem místo α·net

- **Stav:** přijato 24. 10. 2026. Vlastník v chatu zvolil doporučené varianty: model A (bod 1),
  kdy 2a (bod 5) a FA do opravy 3a (bod 6). Zapsáno v Rozhodnuto 24. 10. v epice #1385. Body 2–4
  a věty označené „odvozeno“ rozvádějí variantu A, jak ji vlastník dostal k volbě. Prahy kalibrace
  jsou převzaté z kalibrace α a retro ρ v #1665 je přeměří. Odvozené body 2–4 vlastník potvrdil
  24. 10. (Rozhodnuto 24. 10. dopoledne v #1385).
- **Datum:** 2026-10-24
- **Mění:** ADR-0011 rozhodnutí fáze 1 bod 2 a fáze 2 body 2 a 5 (vzorec odhadu a kalibrace α) ·
  ADR-0057 bod 6 (vstup FA a kalibrace z tisků, FA vypnutá do 5 dnů po bumpu) · SPEC 4.5
  (net jako vstup FA)
- **Implementace:** #1665 (engine, retro ρ), #1666 (texty UI); nasazení s bumpem v6 E-1.14b #1403.
- **Podklad:** rozbor #1612 (issuecomment-6373807743), skript `scripts/measure_fa_ratio_1612.py`.

## Kontext

ADR-0011 odhaduje intradenní OI jako `max(0, OI_ráno + α·net)`. Net je čistý klasifikovaný
objem kontraktu (buy − sell) a α je medián ΔOI/net stran sekundárního řetězu. Model předpokládá,
že čistý nákup OI přidává a čistý prodej ho ubírá. Ověřený nebyl: zpětná validace ADR-0011 měřila
jen |ΔOI| proti objemu bez znaménka.

Od 1. 10. 2026 vycházel medián ΔOI/net u NQ v 7 z 10 bodů ≤ 0. Bod ≤ 0 α nemění, takže α NQ stála
na zářijových bodech. Pod mechanikou v6 by FA NQ zůstala vypnutá, dokud nesebere 5 platných dnů,
a při tomto poměru by je nesebrala (#1605, #1612).

Rozbor #1612 vzal body D 25. 9.–22. 10. 2026, 20 na symbol. Do výběru šly strany řetězu D+1
s |net| ≥ 25, jejichž ΔOI bylo změřené po publikaci v D i D+1:

| | NQ | ES |
|---|---|---|
| stran | 832 | 2 001 |
| ΔOI > 0 na stranách s převahou nákupu | 97 % | 92 % |
| ΔOI > 0 na stranách s převahou prodeje | 94 % | 88 % |
| medián ΔOI/net, nákup / prodej | +0,37 / −0,26 | +0,86 / −0,81 |
| Spearman ΔOI × net / ΔOI × \|net\| | 0,14 / 0,35 | 0,21 / 0,55 |
| korelace podílu prodejních stran a mediánu dne | −0,88 | −0,51 |
| průměr denních mediánů ΔOI/objem bez 9. 10. (variační koeficient) | 0,339 (0,17) | 0,255 (0,21) |
| dnů s mediánem ΔOI/objem > 0 | 19 z 19 | 19 z 19 |

Z toho vyplývá:
- **OI roste skoro na každé obchodované straně bez ohledu na znaménko toku.** Strana agresora
  neříká, zda obchod pozici otevírá, nebo zavírá. Medián ΔOI/net proto měří hlavně podíl stran
  s převahou prodeje. NQ jich má víc (medián dne 48 %, ES 38 %), a proto vychází ≤ 0. ES má
  tutéž vadu, jen ji větší podíl nákupních stran skryje.
- **Tisky ze strany agresora (ADR-0057) model nezachrání.** Znaménko netu z midpointu se
  s agresorem shoduje jen na 46 % (NQ) a 50 % (ES) stran. I s netem z tisků ale OI roste na
  stranách prodeje. Fit ΔOI = b·net⁺ + s·|net⁻| dává oba koeficienty kladné: NQ 0,59 a 1,34,
  ES 1,10 a 1,28.
- Hypotézy #1612 H1 (výběr stran u ATM), H4 (řez a roll) a H6 (zlom kolem 1. 10.) data
  vyvrátila. H2 platí: znaménko midpointu je šum, ani net ze strany agresora ale model
  nezachrání (viz výše). H3 (šum objemu) zkresluje velikost poměru, ne jeho znaménko.
  H5 (pátek) vysvětluje menší podíl prodejních stran.
- **ΔOI/objem je stabilní.** Sedí s open-ratiem FA validace (0,26–0,41) i s hodnotou 0,39 ze
  zpětné validace ADR-0011, ze které vznikla výchozí α 0,4. Ta se ale násobila netem, ne objemem.

Příklad NQ, bod 14. 10. 2026, expirace 15. 10.:

| strana | OI D → D+1 | net | objem seance | FA dnes (α·net) | model A (ρ 0,34) |
|---|---|---|---|---|---|
| 30 300 C | 0 → 134 | −77 | 231 | 0 | 79 |
| 30 150 P | 5 → 234 | +257 | 555 | ~84 | ~194 |

## Rozhodnutí

1. **Odhad (A):** `OI_est(K, s) = OI_ráno(K, s) + ρ·V(K, s)`.
   - V je objem strany od začátku seance, tedy maximum denního kumulativu viděné v seanci
     (`SessionVolumes` v `CumDeltaTracker`, #1602). Pokles a návrat feedu ho nezvětšují.
   - Znaménko toku do odhadu nevstupuje.
   - Jediná definice zůstává `compute/flowoi.oi_estimate` (ADR-0011, fáze 2 bod 2). Z ní se
     počítají FA levels, FA Dyn GEX i řada `oiest`.
   - *Odvozeno:* podlaha 0 je zbytečná, protože ρ ≥ 0 a V ≥ 0.
2. **Kalibrace ρ per symbol** v ranním jobu místo α:
   - týž řetěz (byl celou seanci D sekundárem, #1580), týž řez 16:00 CT
     (`marketclock.daily_close_utc`) a ΔOI jen ze stran změřených po publikaci v D i D+1
     (`measured_oi_pair`, #1605);
   - V je maximum kumulativního objemu strany v seanci D do řezu ze snímků;
   - bod je medián ΔOI/V přes strany s V ≥ 25 kontraktů, aspoň 5 stran;
   - dál EMA λ 0,3, sevření do [0, 1] a medián ≤ 0 ρ nemění;
   - *odvozeno:* prahy jsou převzaté z kalibrace α (ADR-0011, fáze 2 bod 5). Retro ρ (#1665) je
     přeměří a odchylku předloží vlastníkovi.
3. **Platný den** pozná kalibrace ze snímků. Bod nedá den, jehož snímky řetězu mají za otevřeného
   trhu mezeru nebo končí před řezem. Příklad je 9. 10. 2026: data končí 14:18 UTC, a přesto jeho
   bod NQ 0,563 dnes v α je. Značka `netgap` (mezera trade větve) se pro ρ nečte.
4. **Stav a historie** se ukládají do `fa_alpha` a `fa_alpha_history` se `source = 'volume'`.
   - *Odvozeno:* nová tabulka netřeba.
   - Reset při bumpu zajistí pravidlo z ADR-0057 (doplněk 20. 10.): stav jiného zdroje je
     nekalibrovaný.
   - `ratio_buy` a `ratio_sell` zůstávají NULL a `FA_MIN_DAYS` (5) platí dál.
5. **Kdy (2a):** pod přepínačem mechaniky v6 (vzor ADR-0057 bod 11, #1602, #1600), pod v5 beze
   změny.
   - ρ se před bumpem dopočítá zpětně z archivu OI a snímků skriptem v `scripts/`. `--apply`
     běží jen v pauze s bumpem, se zálohou PG a po dotazu vlastníka.
   - FA tak jede od bumpu bez čekání 5 dnů.
   - Retro α z recorderu tisků (#1627) odpadá.
6. **Do bumpu (3a)** běží FA pod v5 beze změny (`α·net`). Je to jen zobrazení: setupy, tendence,
   verdikt ani news-engine FA vrstvu nečtou.

## Zvažované varianty

- **A — OI + ρ·objem seance (zvoleno).**
  - Výhody: sedí na data u obou symbolů a nezávisí na midpointu ani na tiscích, takže FA NQ
    po bumpu nečeká 5 dnů. Započte i spready a bloky bez tisku, které OI mění taky (ES ~21 %,
    NQ ~10 % objemu, ADR-0057 bod 6).
  - Nevýhody: mění vzorec ADR-0011 a vstup FA z ADR-0057 bodu 6. Odhad nereaguje na směr toku
    a hladiny FA se posunou.
- **B — dvě α podle strany agresora (pod v6).**
  - Výhody: zachová informaci o směru.
  - Nevýhody: tisky kryjí jen 49–80 % objemu a NQ má za den 3–22 použitelných stran. Oba
    koeficienty vycházejí kladné, takže směr nic nepřidá.
- **C — model ponechat a FA NQ vypnout.** ES má tutéž vadu a jeho α je jen směs stran.
- **D — vypnout FA celé.** Nic nezobrazuje špatná čísla, ale vrstva zmizí, i když je opravitelná.
- **Kalibrovat jen z podmnožin (strany, expirace), kde model platí.** Taková podmnožina v datech
  není: medián ΔOI/net prodejních stran je záporný ve všech pásmech vzdálenosti od ceny
  a ve 20 z 20 dnů u obou symbolů.
- **Kdy b — hned pod v5.** Byl by to druhý řez FA za týden.
- **Kdy c — až po bumpu.** FA NQ by pod v6 zůstala vypnutá a podle dat by se nemusela zapnout.
- **FA do opravy b — vypnout hned.** Znamenalo by to zápis α 0 do produkční PG mimo nasazení.

## Důsledky

- FA přestane reagovat na směr toku, který podle dat OI neurčuje. Odhad je na každé obchodované
  straně ≥ měřené OI. Ukazuje, kam objem dne pravděpodobně přidal OI, ne kdo pozici drží.
  Strany, kde OI klesl nebo se nezměnil (ΔOI ≤ 0, 3–12 % stran v rozboru), model nevidí.
- Hladiny FA se pod v6 posunou. Testy odhadu a kalibrace se mění v #1665.
- Kalibrace z řetězu D+1 zůstává proxy pro 0DTE aktivní řetěz, vědomý limit ADR-0011 trvá.
- Per-kontrakt net, řada `netflow` a značka `netgap` pod v6 ztrácejí jediného spotřebitele v enginu.
  Zda je dál psát, rozhodne triáž (#1667). *Rozhodnuto 30. 12.: pod v6 se nepíší, viz doplněk
  (30. 12. 2026, #1667).*
- Do bumpu ukazuje FA pod v5 model s vadou: na stranách s převahou prodeje odhad podhodnocuje
  (vědomě, 3a).
- Texty UI (badge „FA α“, Legenda FA, uživatelský manuál) řeší #1666, ADMIN-MANUAL kap. FA #1665.

## Doplněk (24. 10. 2026, #1665)

Vlastník v chatu 24. 10. odpoledne (Rozhodnuto 24. 10. v #1385, otázky v #1665
issuecomment-6384662358) po retro dry-runu nad produkcí:

- **Retro ρ (dry-run jen čtením, 25. 9.–23. 10.):** NQ 0,314 (16 bodů z 21 seancí, průměr denních
  mediánů 0,329 proti 0,339 v #1612), ES 0,236 (16 z 21, 0,259 proti 0,255). Prahy bodu 2 platí.
  Bez bodu: 29. 9. (strany bez objemu u řezu), 8. 10. (mezera snímků 20:42 UTC), 9. 10. (useknutý
  den), 13. 10. (výpadek 03:10–08:01 UTC).
- **Platný den (bod 3) — pravidlo mezery A:** mezera snímků řetězu za otevřeného trhu delší než
  10 min (`SNAPSHOT_GAP_MAX_MIN`) = den bez bodu i uprostřed seance. Sekundár píše snímek každý
  3. cyklus, běžná mezera je 2 min, v datech nejvýš 7. Výpadek stojí jeden bod a ρ se mění
  o < 0,01. Varianta B (rozhoduje jen pokrytí konce seance) ne.
  - *Odvozeno (#1668):* snímky končící víc než 5 min před koncem obchodu (`SNAPSHOT_END_TOLERANCE_MIN`;
    konec = řez, při zkrácené seanci začátek zavřeného trhu) = bez bodu. Strana, jejíž poslední
    objem je starší, je „nevíme“ a do mediánu nejde.
  - *Odvozeno (#1668):* ranní job dopočítá seance po posledním bodu symbolu v pořadí dnů, nejvýš 5
    (`CATCH_UP_SESSIONS`).
  - *Odvozeno (#1952, #1965):* bez bodu je i seance, jejíž archiv OI nenese novou publikaci CME.
    Rozhodují IBKR strany archivu D proti předchozímu obchodnímu dni. Při aspoň 10 společných
    stranách do 1 % od podkladu je seance bez bodu, když se jich změnilo méně než 15 %; jinak
    když se nezměnila žádná strana řetězu (`archive_without_publication`, Rozhodnuto 10. 12. v #1385).
- **`--apply` (bod 5) — a:** retro ρ přepíše body α z midpointu téhož dne (klíč `fa_alpha_history`
  je symbol a den, 16 bodů na symbol). Staré body zůstanou v záloze PG před bumpem a v rozboru
  #1612. Pořadí v pauze s bumpem: záloha PG → nasazení v6 → `--apply`, po dotazu. Varianty b (jen
  stav) a c (migrace klíče se zdrojem) ne.
- **Brána FA pod v6 — B (mění ADR-0057 bod 4 pro v6):** FA vrstva (oiest, levelsfa, gexprofilefa,
  gexfieldfa) se píše jen v minutě, kdy řetěz nesl objem IBKR (aspoň jeden kontrakt). Mezera trade
  větve FA nezastaví, odhad tisky nečte. Při fallbacku řetězu na tasty (`volume` NULL) je minuta
  mezera místo V zmrzlého bez stáří. Pod v5 beze změny. Varianty A (brána trade větve) a C (bez
  brány) ne.

## Doplněk (30. 12. 2026, #1667)

Vlastník v chatu 30. 12. zvolil variantu A′ (Rozhodnuto 30. 12. v #1385):

- **Pod v6 se řada `netflow` nepíše.** Runtime ji zapisuje jen pod midpointem (v5), kde je
  vstupem FA odhadu a kalibrace α. Navázání netu z partice netflow (`_seed_net_volume`) pod tisky
  skončí hned, po restartu i po předání trackeru v rollu.
- **Značka `netgap` je zrušená** (`NetGapRow`, `NETGAP_SCHEMA`, `write_netgap`). Mezeru trade
  větve aktivního řetězu dál ukazuje NULL v řádku `flow` (ADR-0057 bod 3), sekundár ji nikam nepíše.
- **Net v `CumDeltaTracker` zůstává beze změny.** Model trackeru je společný s v5 a net v paměti
  stojí jen sčítání.
- **Důvod:** pod v6 net do žádného čísla nevstupuje (FA bere objem seance, kalibrace ρ snímky),
  řadu četl jen sám engine po restartu, aby ji mohl psát dál. Každý zápis přitom přepíše celou
  denní partici a cyklus na něj čeká: ES má na konci dne 156 126 řádků, zápis trvá v mediánu 56 ms
  (měřeno lokálně 28. 12.). Čistý tok kterékoli strany jde kdykoli spočítat z tisků se stranou
  agresora v `trades/{sym}/{den}.parquet` (od 23. 8. 2026, nemažou se).
- **Historie zůstává:** partice `netflow` se zdrojem `aggressor` a `netgap` z doby od nasazení v6
  (31. 10.) do nasazení #1667 se nemažou (ADR-0057 „Historie se nemaže“),
  `scripts/measure_fa_ratio_1612.py` nad nimi běží dál.
- **Zamítnuté varianty:** A (navíc zrušit net v trackeru pod tisky) ne, kód trackeru zůstává kvůli
  v5 a přibyly by jen podmínky v modelu mezery. B (psát dál) ne. C (zrušit v5 celou) není předmětem
  #1667.
