#!/bin/sh
# Revize image frontendu do /instance (#1807, F10a; Rozhodnuto 14. 12. 4 A v #1094).
#
# Engine, API a news-engine zapisují svou revizi při startu do data/local/versions/
# (write_service_version, #1848). Frontend (nginx) totéž dělá tímto skriptem: oficiální image
# nginx spouští spustitelné *.sh z /docker-entrypoint.d/ před startem serveru. Formát je týž
# jako u ostatních služeb, API ho čte beze změny (read_service_versions v instance.py).
# Selhání zápisu start nginx nezastaví (entrypoint nginx běží se `set -e`, proto vždy exit 0):
# verze je pak v /instance neznámá, UI běží dál.
dir=${GEXLENS_VERSIONS_DIR:-/gexlens/versions}
sha=${GEXLENS_BUILD_SHA:-}
# Jen revize gitu; cokoli jiného (lokální build `dev`, prázdné) = dev
case $sha in
'' | *[!0-9a-f]*) sha=dev ;;
esac
if [ ! -d "$dir" ]; then
  echo "gexlens: $dir chybí, revize frontendu se do /instance nezapíše" >&2
  exit 0
fi
now=$(date -u +%Y-%m-%dT%H:%M:%SZ)
# Dočasný soubor a přejmenování: API nikdy nepřečte půlku souboru
tmp="$dir/frontend.json.$$.tmp"
if printf '{"service": "frontend", "build_sha": "%s", "started_at": "%s"}\n' "$sha" "$now" >"$tmp" 2>/dev/null &&
  mv -f "$tmp" "$dir/frontend.json" 2>/dev/null; then
  echo "gexlens: revize frontendu $sha zapsána do $dir/frontend.json"
else
  rm -f "$tmp" 2>/dev/null
  echo "gexlens: revizi frontendu nejde zapsat do $dir" >&2
fi
exit 0
