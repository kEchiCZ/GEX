#!/usr/bin/env bash
# Měření jedné seance RTH na serveru (F6 krok B, #1803): po minutě zátěž hostitele a služeb
# a stav enginu z /status, aby šla vyhodnotit brána Oracle × plán B (ADMIN-MANUAL kap. 14).
#
# Spuštění jako systemd jednotka (přežije konec SSH), běží pod uživatelem gex (skupina docker):
#   ssh ubuntu@<host> sudo systemd-run --collect --unit=gex-measure-rth --uid=gex --gid=gex \
#     -p WorkingDirectory=/home/gex -p RuntimeMaxSec=12h \
#     /bin/bash /home/gex/measure-rth.sh 2026-11-30T21:06:00Z
#   Argument = konec měření v UTC (RTH končí 21:00 UTC v zimě, 20:00 UTC v létě).
#   Stav: systemctl status gex-measure-rth; chyby skriptu: journalctl -u gex-measure-rth;
#   předčasný konec: sudo systemctl stop gex-measure-rth.
#
# Výstup do OUT_DIR (výchozí domovský adresář, mimo data/), den = UTC den startu:
#   rth-<den>-host.csv    po minutě: CPU hostitele z /proc/stat za celou minutu mezi vzorky
#                         (busy, steal, iowait; tytéž čítače jako vmstat, ale bez mezer mezi
#                         vzorky), paměť z free -m, swap, zram, loadavg, stav enginu z /status
#                         (konec řetězce cyklu po štítku minuty, greeks, OI, tasty) a restarty
#                         kontejnerů engine a ib-gateway;
#   rth-<den>-docker.csv  po minutě a službě: docker stats --no-stream (CPU %, paměť MiB);
#   rth-<den>-engine.log  log enginu bez záplavy chyb IBKR 354/300/10090/10167 a HTTP push
#                         (řádky „Cyklus …“, „Smyčka přeskočila …“, spojení), čtený průběžně,
#                         protože rotace json-file (5 × 50 MB) by ranní řádky do večera smazala;
#   rth-<den>-gateway.log log IB Gateway filtrovaný na restart, login, odpojení a pád JVM.
# Chyba jednoho zdroje (API neodpovídá, docker stats selže) = prázdné pole a hláška do
# journalu, měření běží dál; neplatný argument nebo chybějící nástroj = konec hned.
set -uo pipefail

END_ISO="${1:?Zadej konec měření v UTC, např. 2026-11-30T21:06:00Z}"
OUT_DIR="${OUT_DIR:-$HOME}"
STATUS_URL="${STATUS_URL:-http://127.0.0.1:8080/api/status}"
ENGINE_CTR="${ENGINE_CTR:-gex-engine-1}"
GATEWAY_CTR="${GATEWAY_CTR:-gex-ib-gateway-1}"
# Vzorek v :55: 30. 11. končil řetězec cyklu nejpozději 46 s po štítku minuty (sekundární
# expirace NQ), vzorek v :45 by delší cyklus v /status neviděl. Bránu (délka cyklu, přetažené
# minuty) počítej z řádků „Cyklus …“ v logu enginu; /status po minutě je jen kontrola.
SAMPLE_SECOND="${SAMPLE_SECOND:-55}"

die() {
  echo "measure-rth: $*" >&2
  exit 1
}
warn() { echo "measure-rth: $(date -u +%FT%TZ) $*" >&2; }

for tool in docker jq curl awk free; do
  command -v "$tool" >/dev/null || die "chybí nástroj $tool"
done
end_epoch="$(date -u -d "$END_ISO" +%s)" || die "neplatný konec měření: $END_ISO"
(( end_epoch > $(date -u +%s) )) || die "konec měření $END_ISO už minul"
[[ -d "$OUT_DIR" && -w "$OUT_DIR" ]] || die "do $OUT_DIR nejde zapisovat"

day="$(date -u +%Y%m%d)"
host_csv="$OUT_DIR/rth-$day-host.csv"
docker_csv="$OUT_DIR/rth-$day-docker.csv"
engine_log="$OUT_DIR/rth-$day-engine.log"
gateway_log="$OUT_DIR/rth-$day-gateway.log"

if [[ ! -s "$host_csv" ]]; then
  echo "ts_utc,cpu_busy_pct,cpu_steal_pct,cpu_iowait_pct,load1,mem_total_mb,mem_used_mb,mem_avail_mb,mem_buffcache_mb,mem_used_pct,swap_used_mb,zram_orig_mb,zram_mem_mb,engine,connection,last_tick_ts,cycle_end_s,greeks_complete,greeks_total,oi_present,oi_missing,chain_source,spot_source,tasty_connected,tasty_rate_limited,tasty_stream_errors,tasty_reconnects,tasty_drops_today,engine_rss_mb,engine_restarts,engine_started,gw_restarts,gw_started" >"$host_csv"
fi
[[ -s "$docker_csv" ]] || echo "ts_utc,service,cpu_pct,mem_mib" >"$docker_csv"

# Log enginu a Gateway průběžně; padne-li čtení (restart kontejneru), smyčka ho obnoví
# od posledního vzorku, takže mezera v logu je nejvýš jedna minuta.
ENGINE_NOISE='ib_async\.wrapper Error (300|354|10090|10167)|httpx HTTP Request'
GATEWAY_KEEP='restart|shutdown|exit|login|logged|disconnect|reconnect|OutOfMemory|crash|killed'
engine_pid=""
gateway_pid=""
start_engine_follow() {
  docker logs -f --since "$1" "$ENGINE_CTR" 2>&1 \
    | grep --line-buffered -v -E "$ENGINE_NOISE" >>"$engine_log" &
  engine_pid=$!
}
start_gateway_follow() {
  docker logs -f --since "$1" "$GATEWAY_CTR" 2>&1 \
    | grep --line-buffered -i -E "$GATEWAY_KEEP" >>"$gateway_log" &
  gateway_pid=$!
}
cleanup() {
  [[ -n "$engine_pid" ]] && kill "$engine_pid" 2>/dev/null
  [[ -n "$gateway_pid" ]] && kill "$gateway_pid" 2>/dev/null
  # docker logs -f v rourách skončí s grepem; zbylé potomky ukončí systemd při konci jednotky
  return 0
}
trap cleanup EXIT

read_cpu() {
  # řádek „cpu“: user nice system idle iowait irq softirq steal (guest je v user)
  awk '/^cpu /{print $2+$3+$4+$7+$8, $9, $6, $2+$3+$4+$5+$6+$7+$8+$9; exit}' /proc/stat
}

container_state() {
  docker inspect -f '{{.RestartCount}},{{.State.StartedAt}}' "$1" 2>/dev/null || {
    warn "docker inspect $1 selhal"
    echo ","
  }
}

STATUS_JQ='
  def num: if . == null then "" else . end;
  def epoch: sub("\\.[0-9]+"; "") | sub("\\+00:00$"; "Z") | fromdateiso8601;
  [ .engine, .connection, .last_tick_ts,
    (if .updated_at != null and .last_tick_ts != null
       then ((.updated_at - (.last_tick_ts | epoch)) * 10 | round / 10) else "" end),
    (.greeks_complete | num), (.greeks_total | num), (.oi_present | num), (.oi_missing | num),
    .chain_source, .spot_source, .tasty_connected,
    (.tasty_rate_limited | num), (.tasty_stream_errors | num), (.tasty_reconnects | num),
    (.tasty_kpi.today.drops | num), (.memory_rss_mb | num) ]
  | map(if . == null then "" else tostring end) | join(",")'
STATUS_EMPTY="unreachable,,,,,,,,,,,,,,,"

started_iso="$(date -u +%FT%TZ)"
start_engine_follow "$started_iso"
start_gateway_follow "$started_iso"
read -r prev_busy prev_steal prev_iowait prev_total < <(read_cpu)
last_iso="$started_iso"
warn "start, konec $END_ISO, výstup $OUT_DIR/rth-$day-*"

while :; do
  now="$(date -u +%s)"
  target=$(( now / 60 * 60 + SAMPLE_SECOND ))
  (( target <= now )) && target=$(( target + 60 ))
  (( target > end_epoch )) && break
  sleep $(( target - now ))
  ts="$(date -u +%FT%TZ)"

  kill -0 "$engine_pid" 2>/dev/null || { warn "čtení logu enginu skončilo, obnovuji"; start_engine_follow "$last_iso"; }
  kill -0 "$gateway_pid" 2>/dev/null || { warn "čtení logu Gateway skončilo, obnovuji"; start_gateway_follow "$last_iso"; }
  last_iso="$ts"

  read -r busy steal iowait total < <(read_cpu)
  dt=$(( total - prev_total ))
  if (( dt > 0 )); then
    cpu="$(awk -v b=$(( busy - prev_busy )) -v s=$(( steal - prev_steal )) -v w=$(( iowait - prev_iowait )) -v t="$dt" \
      'BEGIN{printf "%.1f,%.1f,%.1f", 100*b/t, 100*s/t, 100*w/t}')"
  else
    cpu=",,"
  fi
  prev_busy=$busy prev_steal=$steal prev_iowait=$iowait prev_total=$total

  load1="$(cut -d' ' -f1 /proc/loadavg)"
  mem="$(free -m | awk '/^Mem:/{printf "%d,%d,%d,%d,%.1f", $2, $3, $7, $6, 100*($2-$7)/$2} /^Swap:/{sw=$3} END{printf ",%d", sw}')"
  if [[ -r /sys/block/zram0/mm_stat ]]; then
    zram="$(awk '{printf "%.1f,%.1f", $1/1048576, $3/1048576}' /sys/block/zram0/mm_stat)"
  else
    zram=","
  fi

  if body="$(curl -sf -m 10 "$STATUS_URL")" && status="$(jq -r "$STATUS_JQ" <<<"$body")"; then
    :
  else
    warn "/status neodpověděl nebo nejde číst"
    status="$STATUS_EMPTY"
  fi

  echo "$ts,$cpu,$load1,$mem,$zram,$status,$(container_state "$ENGINE_CTR"),$(container_state "$GATEWAY_CTR")" >>"$host_csv"

  if stats="$(docker stats --no-stream --format '{{.Name}};{{.CPUPerc}};{{.MemUsage}}')"; then
    awk -F';' -v ts="$ts" '
      function mib(v,  n, u) {
        n = v + 0; u = v; sub(/^[0-9.]+/, "", u)
        if (u == "GiB") return n * 1024
        if (u == "MiB") return n
        if (u == "KiB") return n / 1024
        if (u == "B") return n / 1048576
        return ""
      }
      {
        name = $1; sub(/^gex-/, "", name); sub(/-[0-9]+$/, "", name)
        cpu = $2; sub(/%/, "", cpu)
        split($3, m, " / ")
        printf "%s,%s,%s,%.1f\n", ts, name, cpu, mib(m[1])
      }' <<<"$stats" >>"$docker_csv"
  else
    warn "docker stats selhal"
  fi
done
warn "konec měření"
