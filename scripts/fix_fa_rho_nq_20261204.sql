-- Oprava bodu ρ NQ za seanci 4. 12. 2026 (#1965, svolení vlastníka 12. 12.)
--
-- Bod `fa_alpha_history` (NQ, 2026-12-04, řetěz 20261207) vznikl z archivu OI 12-04,
-- který CME publikovala jen částečně: u podkladu se změnila 0 z 96 IBKR stran (#1965).
-- ΔOI tak nese tok dvou seancí proti objemu jedné. Medián 0,377 posunul ρ NQ
-- (EMA λ 0,3) z 0,3196 na 0,3369. Na rozdíl od ES (#1952, `fix_fa_rho_es_20261204.sql`)
-- má NQ po vadném bodu další body 2026-12-08 a 2026-12-09, takže samotný návrat
-- stavu nestačí. Skript bod 2026-12-04 smaže, navazujícím bodům přepíše ρ po bodu
-- a stav `fa_alpha` NQ vrátí na ρ po bodu 2026-12-09 bez vadného bodu (počet dnů
-- o jeden méně). Mediány ani ostatní body se nemění.
--
-- Nové ρ spočítala funkce enginu `compute.facalibration.update_alpha` (EMA λ 0,3,
-- sevření [0, 1]) z ρ po bodu 2026-12-03 a z mediánů bodů 12-08 a 12-09:
--   12-08: 0,3196497777727721 → 0,32375484444094044
--   12-09: 0,32375484444094044 → 0,33482511242013374
-- Tatáž funkce s bodem 12-04 dá přesně dnešní hodnoty v PG (0,3369013961650784,
-- 0,3358309773155549, 0,3432784054323638), proto je stráže níž vyžadují.
--
-- Spouštět JEN s enginem z revize s PR #1982 (stráž podílu změněných stran u podkladu,
-- nasazeno 12. 12. 2026, `17e8d7c`), jinak by engine bod 12-04 spočítal znovu, a jen
-- před dalším bodem NQ: s bodem po 2026-12-09 by stráže skript zastavily, protože by
-- EMA šla dál z chybné hodnoty. Před spuštěním záloha PG (`pwsh scripts/backup-postgres.ps1`).
-- Engine převezme nové ρ při nejbližším průchodu archivu OI (`_restore_alpha`).
--
-- Bez proměnné `apply` jen ukáže změnu a transakci vrátí (ROLLBACK); s `-v apply=1`
-- ji potvrdí. Každá stráž, která neplatí, zastaví skript bez zápisu. Opakovaný běh
-- po úspěšném zápisu skončí strážemi bez změny.
--
--   docker exec -i gex-postgres-1 sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < scripts/fix_fa_rho_nq_20261204.sql
--   docker exec -i gex-postgres-1 sh -c 'psql -X -v ON_ERROR_STOP=1 -v apply=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < scripts/fix_fa_rho_nq_20261204.sql

\pset footer off
\echo '== před opravou'
SELECT symbol, alpha, days, updated_at, source FROM fa_alpha WHERE symbol = 'NQ';
SELECT symbol, day, expiry, samples, ratio_median, alpha_after, source
FROM fa_alpha_history WHERE symbol = 'NQ' AND day >= '2026-12-01' ORDER BY day;

BEGIN;
DO $$
DECLARE
    n integer;
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM fa_alpha_history
        WHERE symbol = 'NQ' AND day = '2026-12-03' AND source = 'volume'
          AND alpha_after = 0.3196497777727721
    ) THEN
        RAISE EXCEPTION 'bod NQ 2026-12-03 s ρ 0,3196497777727721 chybí — nic se nezapsalo';
    END IF;
    IF NOT EXISTS (
        SELECT 1 FROM fa_alpha_history
        WHERE symbol = 'NQ' AND day = '2026-12-04' AND expiry = '20261207' AND samples = 54
          AND alpha_after = 0.3369013961650784 AND source = 'volume'
    ) THEN
        RAISE EXCEPTION 'vadný bod NQ 2026-12-04 chybí nebo je jiný — nic se nezapsalo';
    END IF;
    SELECT count(*) INTO n FROM fa_alpha_history WHERE symbol = 'NQ' AND day > '2026-12-04';
    IF n <> 2 THEN
        RAISE EXCEPTION 'NQ má po 2026-12-04 % bodů místo 2 (12-08, 12-09) — nic se nezapsalo', n;
    END IF;

    UPDATE fa_alpha_history SET alpha_after = 0.32375484444094044
    WHERE symbol = 'NQ' AND day = '2026-12-08' AND expiry = '20261209' AND samples = 43
      AND alpha_after = 0.3358309773155549 AND source = 'volume';
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 1 THEN
        RAISE EXCEPTION 'bod NQ 2026-12-08 není bod z ρ s 12-04 (shoda %) — nic se nezapsalo', n;
    END IF;
    UPDATE fa_alpha_history SET alpha_after = 0.33482511242013374
    WHERE symbol = 'NQ' AND day = '2026-12-09' AND expiry = '20261210' AND samples = 49
      AND alpha_after = 0.3432784054323638 AND source = 'volume';
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 1 THEN
        RAISE EXCEPTION 'bod NQ 2026-12-09 není bod z ρ s 12-04 (shoda %) — nic se nezapsalo', n;
    END IF;
    UPDATE fa_alpha
    SET alpha = 0.33482511242013374, days = days - 1, updated_at = now(), source = 'volume'
    WHERE symbol = 'NQ' AND days = 32 AND alpha = 0.3432784054323638 AND source = 'volume';
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 1 THEN
        RAISE EXCEPTION 'stav fa_alpha NQ není stav z bodu 2026-12-09 s 12-04 (shoda %) — nic se nezapsalo', n;
    END IF;
    DELETE FROM fa_alpha_history
    WHERE symbol = 'NQ' AND day = '2026-12-04' AND expiry = '20261207' AND samples = 54
      AND source = 'volume';
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 1 THEN
        RAISE EXCEPTION 'smazáno % řádků místo 1 — nic se nezapsalo', n;
    END IF;
END $$;

\echo '== po opravě (v transakci)'
SELECT symbol, alpha, days, updated_at, source FROM fa_alpha WHERE symbol = 'NQ';
SELECT symbol, day, expiry, samples, ratio_median, alpha_after, source
FROM fa_alpha_history WHERE symbol = 'NQ' AND day >= '2026-12-01' ORDER BY day;

\if :{?apply}
COMMIT;
\echo '== POTVRZENO'
\else
ROLLBACK;
\echo '== jen náhled, vráceno (ROLLBACK); zápis s -v apply=1'
\endif
