# ADR-0065: Zpráva bez známého času zveřejnění se neukládá a nečte (Alpaca od 21. 10. 2026)

- **Stav:** **přijato 26. 12. 2026.** Rozhodl vlastník v chatu volbou varianty Z (Rozhodnuto
  v #2093 issuecomment-8079919937). Nahrazuje Rozhodnuto z 25. 12. 2026 (issuecomment-8077598908:
  „B bez mazání“, zprávy se ukládají dál a vyřadí se jen ze statistik, karta je ukáže se štítkem
  „čas zveřejnění neznámý“).
- **Souvisí:** ADR-0045 bod 7 (kontaminace K1), ADR-0059 (tier obsahu, karta Breaking news),
  ADR-0026 (váhy per symbol), ADR-0042 (brána signálů).

## Kontext

Alpaca News WS do 21. 10. 2026 12:43 UTC doručovala zprávy Benzinga. Čas `created_at` byl
čas zveřejnění a odkaz `url` (v `raw.benzinga_url`) vedl na benzinga.com: mělo ho 115 161
z 115 185 zpráv. Od té chvíle posílá bez ohlášení tiskové zprávy (fiscal.ai, globenewswire…)
v půlhodinových dávkách (odkazy na marketscreener.com, globenewswire.com, moomoo.com,
prnewswire.com…). Odkaz na benzinga.com nemá ani jedna z 82 853 zpráv do 25. 12.
a `created_at` je čas doručení, ne zveřejnění. U zpráv s datem v odkazu je zpoždění
prokazatelně aspoň 3 h (p10), medián aspoň 9,1 h. Do 1 h od zveřejnění prokazatelně přišly
jen 2 zprávy (měření v #2093 issuecomment-8077441000 a issuecomment-8079919937).

Aplikace měří reakci trhu od `ts_event`. Zpráva, jejíž čas je ve skutečnosti čas doručení,
tak dávala reakci na nic: 18,8 % reakcí importance 1, 21,5 % dat vah predikcí, 13,5 % vstupu
SentIndexu. Jako kontaminující zpráva navíc vyřazovala 11–16 % kontaminovaných oken
(2 006 ze 4 444 kontaminujících zpráv od 20. 10.).

## Rozhodnutí

1. **Pravidlo „čas zveřejnění známý“ na jednom místě.** Čas je známý, když zdroj není `alpaca`,
   nebo když `raw.benzinga_url` odpovídá `^https?://(www\.)?benzinga\.com/`. Čistá funkce
   `gexlens_engine/compute/news_published.publication_time_known(source, raw)` (vstup jako tier
   obsahu z ADR-0059). Její SQL protějšek pro čtení je
   `storage/sentiment.publication_time_known_sql()`, PG `raw->>'benzinga_url' ~ …` a SQLite
   `JSON_EXTRACT … REGEXP`. Shodu hlídá test ekvivalence, v PG produkce ji ověřilo měření
   nad všemi 198 042 zprávami Alpaca bez jediné neshody. Pravidlo se neukládá do sloupce,
   je odvoditelné z uložených dat.
2. **Sběr zprávu bez známého času neuloží.** `collectors/alpaca.py` ji zahodí po normalizaci
   (stejně historický backfill `scripts/alpaca_news_backfill.py`). Počet zahozených jde do logu
   souhrnně jednou za hodinu (`Alpaca WS: za 60 min zahozeno N zpráv bez známého času
   zveřejnění…`), ne řádek na zprávu. WS stream běží dál: kdyby Alpaca znovu posílala Benzinga
   se správným časem, potečou samy.
3. **Historie zůstává, čtení ji vyřadí.** 82 853 zpráv od 21. 10. 12:43 UTC se nemaže. Stejné
   pravidlo je ve čtení všude, kde se měří od času zprávy:
   - `news_model_stats` (`ModelStatsJob.iter_samples`), tedy i brána signálů,
   - váhy predikcí (`PredictionJob.load_hit_counts`),
   - drift (`drift.DriftJob`),
   - ngram stín (trénink i vyhodnocení),
   - SentIndex (`SentIndexJob.load_events`, `sentiment_backfill.load_scored_events`),
   - značky zpráv v grafu (`GET /news/markers` v rozsahu `from`/`to`; výčet `ids` z prokliku
     upozornění zprávu vrací dál).
4. **Kontaminace K1 (doplnění ADR-0045 bod 7):** okna jiných zpráv kontaminuje jen zpráva se
   známým časem zveřejnění. Platí pro měření reakce (`ReactionJob._contaminating`), hodinový
   přepočet i skript (`contamination.classified_events` nese `time_known`, kontaminující se
   staví jen z nich) a kartu Breaking news (`breaking_card._contaminating`). Vlastní reakce
   zprávy s neznámým časem se měří a přepočítává dál, jen ji čtení nebere.
5. **Retro kontaminace jednorázově při nasazení**, po záloze PG a jen na PC:
   `scripts/reclassify_news_rules.py --phase contamination --since 2026-10-17`. Reakce
   zpráv od 17. 10. se přepočítají týmiž funkcemi jako hodinový `ContaminationJob`. Proč
   17. 10.: základ reakce leží nejvýš 4 dny před zprávou (`CLOSURE_LOOKBACK_DAYS`). Starší
   reakce pravidlo nemění. 72 starších řádků se zastaralým příznakem (pozdě zapsané zprávy,
   na #2093 nezávislé) se bez výzvy vlastníka nepřepisuje. Souhlas s tímto zápisem je součástí
   volby Z. Okna, která přestala být kontaminovaná, doplní noční plné vyhodnocení predikcí
   (#1679). Na serveru jen kód, žádný zápis.
6. **Co se nemění.** Karta Breaking news, upozornění na mimořádnou reakci a signály hledají jen
   hodiny zpět a nové zprávy s neznámým časem nepřijdou. Štítek „čas zveřejnění neznámý“
   z předchozího Rozhodnuto proto odpadá. Seznam zpráv (`GET /news`) historii ukazuje dál.
   Minulé partice SentIndexu (`derived/sentiment`) ani `sentiment_daily` se bez výzvy vlastníka
   nepřepočítávají (`python -m gexlens_news recompute-sentindex --from …`). Okno 60 min pro
   ostatní zdroje zůstává. Tier obsahu (ADR-0059) se nemění.

## Zvažované varianty

- **B bez mazání (Rozhodnuto 25. 12.):** ukládat dál, vyřadit jen ze statistik a na kartě
  štítek. Nahrazeno: ~1 300 tiskových zpráv denně by dál plnilo seznam, značky, kontaminaci
  a SentIndex. Každé nové místo čtení by muselo pravidlo znát.
- **Vypnout zdroj Alpaca v registru:** nejjednodušší, ale návrat zpráv Benzinga by nikdo nepoznal.
  Pravidlo v kolektoru je stejně levné a zprávy se správným časem pustí samo.
- **Smazat historii od 21. 10.:** zamítnuto, data se nemažou (AGENTS.md). Pravidlo ve čtení
  dá totéž a jde vrátit.
- **Sloupec `publication_time_known` v `news_events`:** zbytečný, hodnota je odvoditelná
  z `(source, raw)` a vstupy se po zápisu nemění; SQL protějšek stačí.

## Měření (PC, jen čtení, 26. 12. 2026; `scripts/measure_publication_time_2093.py`)

- **Shoda v PG:** 198 042 zpráv Alpaca, 0 neshod mezi SQL a čistou funkcí.
- **Brány signálů:** oken reakcí 6 912 683, z toho s pravidlem 5 726 405 (−1 186 278).
  Otevřených bran je v tabulce 188 a v paměti bez pravidla taky 188 (všechny se shodují).
  S pravidlem bez retro K1 jich je 191 (10 se zavře, 13 otevře). Po nasazení a retro K1
  186 (15 se zavře, 13 otevře). Mění se hlavně denní okna (1440–14400 min) a podmíněné
  režimy. V režimu `all` se po nasazení zavřou dvě intradenní brány (`ES · MACRO_GROWTH ·
  imp 1 · odložená · 1 min`, `NQ · OTHER · imp 1 · odložená · 5 min`) a otevřou dvě denní
  (`NQ · CRYPTO · imp 1 · 7200 min`, `ES · EARNINGS · imp 2 · 14400 min`). Plná tabulka je
  v PR a v #2093.
- **Váhy predikcí:** změna nejvýš 0,03; největší EARNINGS (ES 0,848 → 0,878, n 883 → 826)
  a OTHER (n 10 368 → 9 234).
- **Retro K1:** z 908 640 řádků reakcí se změní 129 012. Změněných oken je 1 min 79 330,
  5 min 93 474, 15 min 68 546 a 60 min 35 198 (True → False). Pravidlo kontaminující jen
  ubírá, takže False → True (86 oken) patří k driftu mimo #2093: 72 řádků zpráv před 17. 10.

## Důsledky

- Audit zdrojů (`GET /news/sources`, záložka News → Zdroje zpráv) ukáže u Alpaca dnes i denní
  průměr ~0, dokud Alpaca Benzinga neposílá. Stream žije, potvrdí to hodinový souhrn v logu
  news-enginu; nula tu výpadek neznamená.
- Seznam zpráv přijde o ~1 300 tiskových zpráv denně, historie v něm zůstává.
- Po nasazení a retro K1 první cyklus news-enginu přepočte `news_model_stats` a brány,
  `news_weights` v každém cyklu reakcí. Noční vyhodnocení doplní outcomes oken, která přestala
  být kontaminovaná.
- Nový zdroj, který by čas zveřejnění neznal, musí dostat výslovné rozhodnutí v
  `publication_time_known` (vzor `news_tier.content_tier`).
