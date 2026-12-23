# Sdílený image pro engine, API i news-engine (uv workspace, Python 3.12).
FROM ghcr.io/astral-sh/uv:python3.12-bookworm-slim

WORKDIR /app
ENV UV_LINK_MODE=copy UV_COMPILE_BYTECODE=1

# Python bufferuje stdout po ~8 kB, když nejde do terminálu (#771). Za provozu
# to není poznat — engine chrlí řádky a buffer se plní za sekundy. Vyplave to
# až v poruše, kdy je výstupu málo: 18. 8. byl při osmihodinovém výpadku
# `docker logs` u enginu i API ÚPLNĚ prázdný, takže po příčině nezůstala stopa
# a běžící proces vypadal jako zaseklý. Patří to do image, ne do compose —
# prod i dev stavějí z tohoto Dockerfilu a nesmí se to rozejít.
# PYTHONFAULTHANDLER vypíše zásobník při tvrdém pádu interpretu; dump
# zaseknutého procesu za běhu umí `gexlens_engine.diagnostics` přes SIGUSR1.
ENV PYTHONUNBUFFERED=1 PYTHONFAULTHANDLER=1

# pg_dump pro zálohu DB z UI (#439). Musí být verze 16 kvůli serveru
# `postgres:16` — klient 15 z bookworm dump odmítne („server version mismatch"),
# proto oficiální PGDG repozitář místo distribučního balíku.
# restic pro noční zálohu a synchronizaci (F7a #1804): bookworm má 0.14 bez
# `restore --overwrite if-changed` (#1851) a `backup --stdin-from-command` (úklid
# pojistných DB), proto oficiální vydání. Verze a SHA-256 obou architektur jsou
# zafixované (ze SHA256SUMS vydání, Rozhodnuto 6. 12. 4 A v #1094); nesedící
# součet build shodí. TARGETARCH dodává BuildKit (amd64 PC, arm64 server).
# openssh-client: restic mluví s repem serveru přes sftp a volá `ssh` (F19a #1851);
# balík z archivu Debianu jako ostatní nástroje níže.
ARG TARGETARCH
ARG RESTIC_VERSION=0.20.0
ARG RESTIC_SHA256_AMD64=0ccd9fa7885074a24603b051e01bf9bd8b5e45d6a1791e9d9887e9e9372107f7
ARG RESTIC_SHA256_ARM64=1188daded239bccb5952a01d2ad33e77a0d3dc34f9d9fc1e7fdda618d44938ef
RUN apt-get update \
    && apt-get install -y --no-install-recommends ca-certificates curl gnupg bzip2 openssh-client \
    && curl -fsSL https://www.postgresql.org/media/keys/ACCC4CF8.asc \
        | gpg --dearmor -o /usr/share/keyrings/pgdg.gpg \
    && echo "deb [signed-by=/usr/share/keyrings/pgdg.gpg] \
https://apt.postgresql.org/pub/repos/apt bookworm-pgdg main" > /etc/apt/sources.list.d/pgdg.list \
    && apt-get update \
    && apt-get install -y --no-install-recommends postgresql-client-16 \
    && case "$TARGETARCH" in \
        amd64) restic_sha256="$RESTIC_SHA256_AMD64" ;; \
        arm64) restic_sha256="$RESTIC_SHA256_ARM64" ;; \
        *) echo "restic: nepodporovaná architektura '$TARGETARCH'" >&2; exit 1 ;; \
    esac \
    && curl -fsSLo /tmp/restic.bz2 \
        "https://github.com/restic/restic/releases/download/v${RESTIC_VERSION}/restic_${RESTIC_VERSION}_linux_${TARGETARCH}.bz2" \
    && echo "${restic_sha256}  /tmp/restic.bz2" | sha256sum -c - \
    && bunzip2 -c /tmp/restic.bz2 > /usr/local/bin/restic \
    && chmod 0755 /usr/local/bin/restic && rm /tmp/restic.bz2 \
    && apt-get purge -y curl gnupg bzip2 && apt-get autoremove -y \
    && rm -rf /var/lib/apt/lists/*

COPY pyproject.toml uv.lock ./
COPY engine/pyproject.toml engine/pyproject.toml
COPY api/pyproject.toml api/pyproject.toml
COPY news-engine/pyproject.toml news-engine/pyproject.toml
COPY engine/src engine/src
COPY api/src api/src
COPY news-engine/src news-engine/src

RUN uv sync --all-packages --frozen --no-dev

ENV PATH="/app/.venv/bin:$PATH"

# Migrační a měřicí skripty (#960). Bez nich selhaly dokumentované kroky po
# nasazení — `backfill_band_metrics.py` (#952) se musel dodělávat přes
# `docker cp`, protože adresář v image prostě nebyl. Kopíruje se AŽ ZA
# `uv sync`, aby úprava skriptu neshazovala cache vrstvy se závislostmi.
# Celý adresář, ne whitelist: ten by se u nového skriptu zapomněl doplnit
# a selhalo by to zase až při nasazení, tedy v nejdražší možné chvíli.
COPY scripts/ scripts/

# Neprivilegovaný běh (#542): API je jediná služba dosažitelná zvenčí a má RW
# bind mount ./data — kompromitace pod rootem by znamenala zápis na hostitelský
# disk. Přepnutí na UID 10001 dělá entrypoint až po srovnání vlastnictví dat;
# `USER` v Dockerfile nestačí, podadresáře z dřívějška patří rootu.
# /snapshot: kořen snímku restic služby ops (#1804) — meta zálohy F2 nahoře,
# data/ jako bind mount pod ním; zapisuje do něj neprivilegovaný proces
RUN useradd --system --uid 10001 --user-group --create-home --home-dir /home/gexlens gexlens \
    && mkdir -p /app/data /snapshot \
    && chown -R gexlens:gexlens /app/data /snapshot
COPY docker/entrypoint.sh /usr/local/bin/gexlens-entrypoint
RUN chmod +x /usr/local/bin/gexlens-entrypoint
ENV HOME=/home/gexlens
# Revize commitu do manifestu úplné zálohy (#1799); workflow Images ji předá
# jako build-arg, lokální build (`deploy -Build`) nese `dev`. Až na konci, ať
# nová revize nezneplatní cache vrstev se závislostmi.
ARG GEXLENS_BUILD_SHA=dev
ENV GEXLENS_BUILD_SHA=${GEXLENS_BUILD_SHA}
ENTRYPOINT ["/usr/local/bin/gexlens-entrypoint"]
