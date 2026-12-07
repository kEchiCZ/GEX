-- Oprava bodu ρ ES za seanci 4. 12. 2026 (#1952, rozhodnutí vlastníka 7. 12.: varianta B)
--
-- Bod `fa_alpha_history` (ES, 2026-12-04) vznikl z archivu OI 12-04, který byl kopií
-- 12-03 (CME OI za 3. 12. nevydalo): ΔOI nese tok dvou seancí, objem jen jedné.
-- Medián 0,396 posunul ρ ES (EMA λ 0,3) z 0,2434 na 0,2893. Skript bod smaže
-- a vrátí stav `fa_alpha` ES na stav po bodu 2026-12-02 (ρ a počet dnů o jeden méně).
--
-- Spouštět JEN s enginem z revize s PR #1955 (stráž `archive_without_publication`):
-- engine při každém OI průchodu dopočítá seance po posledním bodu, takže starý kód
-- by bod 12-04 hned spočítal znovu, nový ho vyřadí. Před spuštěním záloha PG
-- (`pwsh scripts/backup-postgres.ps1`).
--
-- Bez proměnné `apply` jen ukáže změnu a transakci vrátí (ROLLBACK); s `-v apply=1`
-- ji potvrdí. Každá stráž, která neplatí, zastaví skript bez zápisu. Opakovaný běh
-- po úspěšném zápisu skončí strážemi bez změny.
--
--   docker exec -i gex-postgres-1 sh -c 'psql -X -v ON_ERROR_STOP=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < scripts/fix_fa_rho_es_20261204.sql
--   docker exec -i gex-postgres-1 sh -c 'psql -X -v ON_ERROR_STOP=1 -v apply=1 -U "$POSTGRES_USER" -d "$POSTGRES_DB"' < scripts/fix_fa_rho_es_20261204.sql

\pset footer off
\echo '== před opravou'
SELECT symbol, alpha, days, updated_at, source FROM fa_alpha WHERE symbol = 'ES';
SELECT symbol, day, expiry, samples, ratio_median, alpha_after, source
FROM fa_alpha_history WHERE symbol = 'ES' AND day >= '2026-12-01' ORDER BY day;

BEGIN;
DO $$
DECLARE
    rho_before double precision;
    rho_bad double precision;
    n integer;
BEGIN
    SELECT alpha_after INTO rho_before FROM fa_alpha_history
    WHERE symbol = 'ES' AND day = '2026-12-02' AND source = 'volume';
    SELECT alpha_after INTO rho_bad FROM fa_alpha_history
    WHERE symbol = 'ES' AND day = '2026-12-04' AND expiry = '20261207' AND samples = 152
      AND source = 'volume';
    IF rho_before IS NULL OR rho_bad IS NULL THEN
        RAISE EXCEPTION 'bod ES 2026-12-02 nebo 2026-12-04 chybí — nic se nezapsalo';
    END IF;
    IF EXISTS (SELECT 1 FROM fa_alpha_history WHERE symbol = 'ES' AND day > '2026-12-04') THEN
        RAISE EXCEPTION 'ES už má bod po 2026-12-04 — EMA by se rozešla, oprava jen retro (#1665)';
    END IF;
    UPDATE fa_alpha
    SET alpha = rho_before, days = days - 1, updated_at = now(), source = 'volume'
    WHERE symbol = 'ES' AND days = 30 AND alpha = rho_bad AND source = 'volume';
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 1 THEN
        RAISE EXCEPTION 'stav fa_alpha ES není stav z bodu 2026-12-04 (shoda %) — nic se nezapsalo', n;
    END IF;
    DELETE FROM fa_alpha_history
    WHERE symbol = 'ES' AND day = '2026-12-04' AND expiry = '20261207' AND samples = 152
      AND source = 'volume';
    GET DIAGNOSTICS n = ROW_COUNT;
    IF n <> 1 THEN
        RAISE EXCEPTION 'smazáno % řádků místo 1 — nic se nezapsalo', n;
    END IF;
END $$;

\echo '== po opravě (v transakci)'
SELECT symbol, alpha, days, updated_at, source FROM fa_alpha WHERE symbol = 'ES';
SELECT symbol, day, expiry, samples, ratio_median, alpha_after, source
FROM fa_alpha_history WHERE symbol = 'ES' AND day >= '2026-12-01' ORDER BY day;

\if :{?apply}
COMMIT;
\echo '== POTVRZENO'
\else
ROLLBACK;
\echo '== jen náhled, vráceno (ROLLBACK); zápis s -v apply=1'
\endif
