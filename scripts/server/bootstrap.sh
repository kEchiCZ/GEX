#!/usr/bin/env bash
# Bootstrap Linux serveru GEXLens (#1802, ADR-0063): Ubuntu 24.04, amd64 i arm64, idempotentní.
# Stejný skript pro Oracle Cloud A1 i plán B (jiný poskytovatel): firewall volí podle toho,
# co image má (iptables image Oracle se zachovají, jinde UFW), cesty žádného poskytovatele.
#
# Spuštění (jako root) jako systemd jednotka, aby přežila výpadek SSH (ADMIN-MANUAL kap. 14):
#   ssh ubuntu@<host> sudo systemd-run --wait --collect --unit=gex-bootstrap \
#     -p StandardOutput=append:/var/log/gex-bootstrap.log -p StandardError=inherit \
#     /bin/bash <cesta>/bootstrap.sh [--close-public-ssh]
#   První běh: skript přes scp do /home/ubuntu a dočasné veřejné SSH; další běhy z klonu
#   /srv/gexlens/scripts/server/ přes Tailscale SSH; --close-public-ssh, až Tailscale SSH z PC
#   funguje (před vložením tajemství). Proměnné prostředí přes `systemd-run -E NAZEV=hodnota`.
#
# Každý krok mění systém jen při rozdílu proti cíli a hlásí „ZMĚNA“; na konci počet změn
# a kroky pro vlastníka. Druhý běh bez nových balíků v archivu = 0 změn.
#
# Co dělá:
#   - apt full-upgrade, pásmo Europe/Prague, hostname, zram swap (zstd, 25 % RAM);
#   - unattended-upgrades bez rebootu a bez Dockeru (balíky Dockeru apt-mark hold a na blacklistu,
#     needrestart Docker ani containerd nerestartuje; Docker jen ručně v pauze Globexu, kap. 14);
#   - journald strop 500 MB, Docker Engine + compose plugin z download.docker.com, log limity;
#   - uživatel gex ve skupině docker (přístup jen přes Tailscale SSH, žádný klíč) a ve skupině
#     gexlens s gid 10001 = skupina kontejnerů (#542), přes ni zapisuje do data/local a data/reports;
#   - Tailscale z pkgs.tailscale.com; po přihlášení vlastníka Tailscale SSH a
#     `tailscale serve` HTTPS 443 → 127.0.0.1:8080 (nginx stacku);
#   - firewall: na veřejném rozhraní nic dovnitř (do zavření jen dočasné 22), DOCKER-USER zahodí
#     vše z veřejného rozhraní do kontejnerů (past řetězce DOCKER před UFW, #542);
#   - sshd bez hesel; uživatel restic jen pro sftp z PC (#1805, #1851): port 2222 jen v tailnetu
#     (port 22 adresy tailnetu obsluhuje Tailscale SSH), chroot /srv/restic, bez shellu a docker;
#     ve skupině gexlens kvůli repu /srv/restic/repo (2770), které sdílí s ops serveru (F19a);
#   - PowerShell 7 a uv (tarball s ověřeným sha256, stejné verze jako PC);
#   - /srv/gexlens: git clone, data/ pro uid 10001 (#542), .env 600 a secrets/ 700 prázdné
#     (hodnoty vkládá vlastník), data/local/instance.json s rolí prohlížení (epocha 0);
#     data/local, data/reports a data/logs 2775 10001:10001 jako po startu kontejnerů (stav Gateway,
#     #1850; log enginu při nasazení, #1968), data/local/versions 755 (revize služeb, #1807);
#   - .venv repa pro úlohy hostitele (`uv sync`, bez dev závislostí, #1850);
#   - jednotky systemd ze scripts/systemd/ do /etc/systemd/system (#1567): zapne úklid Dockeru
#     (sobota 08:00), službu Gateway podle role a přepínače IBKR (#1850) a hlídač serveru po 5 min
#     (#1806); walk-forward zapíná až migrace F12 #1809 (Rozhodnuto 9. 12. v #1094, 2 A);
#   - pravidlo sudo pro hlídač serveru: gex smí jen `systemctl restart docker` (#1806, 2 A).
# Co nedělá: tajemství, `tailscale up` (přihlášení vlastníka), stack a IB Gateway (F6 #1803).
#
# Proměnné prostředí:
#   GEX_HOSTNAME          jméno stroje a uzlu v tailnetu, výchozí gex-server
#   GEX_ROOT              adresář repa, výchozí /srv/gexlens
#   GEX_REPO_URL          výchozí https://github.com/kEchiCZ/GEX.git (veřejné repo)
#   GEX_SSH_CIDR          jen UFW (plán B) do zavření veřejného SSH: zdroj dočasného 22, x.x.x.x/32
#   GEX_RESTIC_PUBKEY     veřejný klíč PC pro uživatele restic (bez něj zůstane stávající soubor)
#   GEX_TEMP_KEY_COMMENT  komentář dočasného klíče PC, který --close-public-ssh odebere, výchozí gex-pc
set -euo pipefail

readonly HOSTNAME_WANT=${GEX_HOSTNAME:-gex-server}
readonly ROOT=${GEX_ROOT:-/srv/gexlens}
readonly REPO_URL=${GEX_REPO_URL:-https://github.com/kEchiCZ/GEX.git}
readonly TEMP_KEY_COMMENT=${GEX_TEMP_KEY_COMMENT:-gex-pc}
readonly TZ_WANT=Europe/Prague
readonly APP_UID=10001 # uživatel a skupina kontejnerů engine, api a news-engine (#542)
readonly APP_GROUP=gexlens # jméno skupiny s gid APP_UID na hostiteli (#1850, Rozhodnuto 11. 12. v #1094, A)
readonly RESTIC_USER=restic RESTIC_CHROOT=/srv/restic RESTIC_HOME=/var/lib/restic-sftp RESTIC_PORT=2222
readonly SERVE_TARGET=http://127.0.0.1:8080
readonly DOCKER_PKGS=(docker-ce docker-ce-cli docker-ce-rootless-extras docker-buildx-plugin docker-compose-plugin containerd.io)
readonly STATE_DIR=/etc/gexlens
readonly CLOSED_MARKER=$STATE_DIR/public-ssh-closed
readonly PWSH_VERSION=7.6.9 UV_VERSION=0.11.26
# Jednotky zapnuté bootstrapem: úklid Dockeru (#1567), služba Gateway (#1850, Rozhodnuto 10. 12. v #1094, 4 A),
# její časovač každých 5 min (#1976, Rozhodnuto 12. 12. v #1094, 2 A), hlídač serveru (#1806) a snímek teď
# z požadavku sync_snapshot (F19b #2067, Rozhodnuto 22. 12. v #1094, 2 A)
readonly UNITS_ENABLE=(gexlens-docker-cleanup.timer gexlens-gateway.path gexlens-gateway.timer gexlens-watchdog.timer gexlens-sync-snapshot.path)
# Pravidlo sudo hlídače serveru (#1806, Rozhodnuto 14. 12. v #1094, 2 A): jen restart zaseknutého Dockeru
readonly WATCHDOG_SUDOERS=/etc/sudoers.d/gexlens-watchdog

CHANGES=0
TODO=()
APT_UPDATED=0
APT_OPTS=(-y -q -o Dpkg::Options::=--force-confdef -o Dpkg::Options::=--force-confold)
ARCH='' CODENAME='' PUB_IF='' FIREWALL='' TS_STATE='' TS_DNS=''
CLOSE_PUBLIC_SSH=0

log() { printf '[bootstrap] %s\n' "$*"; }
die() {
  log "CHYBA: $*"
  exit 1
}
changed() {
  CHANGES=$((CHANGES + 1))
  log "ZMĚNA: $*"
}
todo() { TODO+=("$*"); }

# Vlastník jako uid:gid. stat %U vypíše UNKNOWN pro uid bez jména (10001 z image, #542),
# porovnání podle jmen by se proto nikdy neshodlo.
numeric_owner() {
  local user=${1%%:*} group=${1##*:} uid gid
  uid=$(id -u "$user" 2>/dev/null) || uid=$user
  gid=$(getent group "$group" | cut -d: -f3) || true
  printf '%s:%s' "$uid" "${gid:-$group}"
}

# Zapíše stdin do souboru jen při rozdílu obsahu, práv nebo vlastníka. 0 = změněno, 1 = beze změny.
put_file() {
  local path=$1 mode=$2 owner=$3 tmp
  tmp=$(mktemp)
  cat >"$tmp"
  if [[ -f $path ]] && cmp -s "$tmp" "$path" && [[ $(stat -c '%a %u:%g' "$path") == "$mode $(numeric_owner "$owner")" ]]; then
    rm -f "$tmp"
    return 1
  fi
  install -D -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" "$tmp" "$path"
  rm -f "$tmp"
  changed "$path"
}

# Adresář s právy a vlastníkem (bez rekurze: data se nepřevlastňují).
ensure_dir() {
  local path=$1 mode=$2 owner=$3
  if [[ -d $path && $(stat -c '%a %u:%g' "$path") == "$mode $(numeric_owner "$owner")" ]]; then return 0; fi
  install -d -m "$mode" -o "${owner%%:*}" -g "${owner##*:}" "$path"
  changed "adresář $path ($mode $owner)"
}

apt_update() {
  ((APT_UPDATED)) && return 0
  apt-get update -q >/dev/null
  APT_UPDATED=1
}

ensure_pkgs() {
  local missing=() p
  for p in "$@"; do
    # formát dpkg-query, ne proměnná shellu; „hold ok installed“ po apt-mark hold je také nainstalováno
    # shellcheck disable=SC2016
    dpkg-query -W -f='${Status}' "$p" 2>/dev/null | grep -q ' ok installed$' || missing+=("$p")
  done
  ((${#missing[@]})) || return 0
  apt_update
  apt-get install "${APT_OPTS[@]}" "${missing[@]}" >/dev/null
  changed "balíky ${missing[*]}"
}

preflight() {
  ((EUID == 0)) || die "spusť jako root (sudo)"
  # shellcheck source=/dev/null
  . /etc/os-release
  [[ ${ID:-} == ubuntu && ${VERSION_ID:-} == 24.04 ]] || die "podporované je jen Ubuntu 24.04 (je ${ID:-?} ${VERSION_ID:-?})"
  CODENAME=${VERSION_CODENAME:-}
  [[ -n $CODENAME ]] || die "/etc/os-release bez VERSION_CODENAME"
  ARCH=$(dpkg --print-architecture)
  [[ $ARCH == amd64 || $ARCH == arm64 ]] || die "nepodporovaná architektura $ARCH"
  PUB_IF=$(ip -4 route show default | awk '{print $5; exit}')
  [[ -n $PUB_IF ]] || die "nenašel jsem veřejné rozhraní (výchozí route IPv4)"
  if [[ -f /etc/iptables/rules.v4 ]] && grep -q 'InstanceServices' /etc/iptables/rules.v4; then
    FIREWALL=oracle-iptables
  else
    FIREWALL=ufw
  fi
  [[ -f $CLOSED_MARKER ]] && CLOSE_PUBLIC_SSH=1
  log "Ubuntu $VERSION_ID $ARCH, veřejné rozhraní $PUB_IF, firewall $FIREWALL"
}

stage_upgrade() {
  apt_update
  local n
  n=$(apt-get -s full-upgrade | grep -c '^Inst ') || true
  if ((n > 0)); then
    apt-get full-upgrade "${APT_OPTS[@]}" >/dev/null
    changed "apt full-upgrade ($n balíků)"
  fi
  [[ -f /var/run/reboot-required ]] && todo "restart serveru kvůli aktualizaci (sudo reboot) — mimo otevřený trh, jen bez běžícího sběru"
  return 0
}

stage_base() {
  ensure_pkgs ca-certificates curl gnupg git python3 zram-tools unattended-upgrades needrestart libicu74
  if [[ $(timedatectl show -p Timezone --value) != "$TZ_WANT" ]]; then
    timedatectl set-timezone "$TZ_WANT"
    changed "pásmo $TZ_WANT"
  fi
  if [[ $(hostnamectl hostname) != "$HOSTNAME_WANT" ]]; then
    hostnamectl set-hostname "$HOSTNAME_WANT"
    changed "hostname $HOSTNAME_WANT"
  fi
  modprobe -q zram || die "jádro $(uname -r) nemá modul zram (zram-tools by nefungoval)"
  # zramswap z balíku zram-tools 0.3 čte /etc/default/zramswap; bez něj tiše běží s výchozími
  # lz4 a 256 MiB. Stav se proto ověřuje na zařízení, ne podle zapsaného souboru.
  local algo restart=0
  put_file /etc/default/zramswap 644 root:root <<'EOF' && restart=1
# GEXLens bootstrap (#1802): swap v RAM se zstd, 25 % paměti (kryje špičky RTH, ADMIN-MANUAL kap. 14)
ALGO=zstd
PERCENT=25
PRIORITY=100
EOF
  algo=$(zramctl --noheadings --output ALGORITHM /dev/zram0 2>/dev/null | tr -d '[:space:]')
  if ((restart)) || [[ $algo != zstd ]]; then
    systemctl restart zramswap
    changed "zramswap s konfigurací (zstd, 25 % RAM)"
    algo=$(zramctl --noheadings --output ALGORITHM /dev/zram0 2>/dev/null | tr -d '[:space:]')
  fi
  [[ $algo == zstd ]] || die "zram0 neběží se zstd (journalctl -u zramswap)"
}

stage_updates_policy() {
  put_file /etc/apt/apt.conf.d/52gexlens-unattended-upgrades 644 root:root <<'EOF' || true
// GEXLens bootstrap (#1802): bez automatického rebootu; Docker jen ručně v pauze Globexu
APT::Periodic::Update-Package-Lists "1";
APT::Periodic::Unattended-Upgrade "1";
Unattended-Upgrade::Automatic-Reboot "false";
Unattended-Upgrade::Package-Blacklist {
    "docker-ce";
    "docker-ce-cli";
    "docker-ce-rootless-extras";
    "docker-buildx-plugin";
    "docker-compose-plugin";
    "containerd.io";
};
EOF
  put_file /etc/needrestart/conf.d/50-gexlens.conf 644 root:root <<'EOF' || true
# GEXLens bootstrap (#1802): Docker a containerd po aktualizaci knihoven nerestartovat
# (restart Dockeru = výpadek sběru); restart jen ručně v pauze Globexu.
$nrconf{override_rc}{qr(^docker)} = 0;
$nrconf{override_rc}{qr(^containerd)} = 0;
EOF
  if put_file /etc/systemd/journald.conf.d/50-gexlens.conf 644 root:root <<'EOF'; then
# GEXLens bootstrap (#1802): strop journalu
[Journal]
SystemMaxUse=500M
EOF
    systemctl restart systemd-journald
  fi
}

stage_docker() {
  if [[ ! -f /etc/apt/keyrings/docker.asc ]]; then
    install -d -m 755 /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod 644 /etc/apt/keyrings/docker.asc
    changed "klíč repa Docker"
  fi
  if put_file /etc/apt/sources.list.d/docker.list 644 root:root <<EOF; then
deb [arch=$ARCH signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $CODENAME stable
EOF
    APT_UPDATED=0
  fi
  ensure_pkgs docker-ce docker-ce-cli containerd.io docker-buildx-plugin docker-compose-plugin
  # Hold: `apt full-upgrade` dalších běhů bootstrapu ani unattended-upgrades Docker neaktualizují
  # (postinst restartuje daemon = výpadek sběru); ručně v pauze Globexu (ADMIN-MANUAL kap. 14).
  local pkg held
  held=$(apt-mark showhold)
  for pkg in "${DOCKER_PKGS[@]}"; do
    dpkg-query -W -f='${Status}' "$pkg" 2>/dev/null | grep -q ' ok installed$' || continue
    grep -qx "$pkg" <<<"$held" && continue
    apt-mark hold "$pkg" >/dev/null
    changed "apt-mark hold $pkg"
  done
  if put_file /etc/docker/daemon.json 644 root:root <<'EOF'; then
{
  "log-driver": "json-file",
  "log-opts": { "max-size": "50m", "max-file": "5" }
}
EOF
    if [[ -z $(docker ps -q 2>/dev/null) ]]; then
      systemctl restart docker
    else
      todo "restart Dockeru kvůli /etc/docker/daemon.json ručně v pauze Globexu (běží kontejnery)"
    fi
  fi
  systemctl is-enabled --quiet docker || {
    systemctl enable --now docker
    changed "docker enable"
  }
}

stage_user() {
  if ! id gex >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash --groups docker gex
    changed "uživatel gex (skupina docker)"
  elif ! id -nG gex | tr ' ' '\n' | grep -qx docker; then
    usermod -aG docker gex
    changed "gex do skupiny docker"
  fi
  # docker/entrypoint.sh (#542) při každém startu kontejnerů předá vše v data/ s jiným vlastníkem
  # nebo skupinou na 10001:10001. Vlastní skupina gex by v data/local a data/reports nevydržela,
  # gex proto zapisuje jako člen skupiny s gid 10001 (#1850, Rozhodnuto 11. 12. v #1094, A).
  # Služba s User=gex bere doplňkové skupiny z databáze skupin při každém startu (systemd.exec).
  local name_of_gid gid_of_name
  name_of_gid=$(getent group "$APP_UID" | cut -d: -f1) || true
  gid_of_name=$(getent group "$APP_GROUP" | cut -d: -f3) || true
  if [[ -z $name_of_gid && -z $gid_of_name ]]; then
    groupadd -g "$APP_UID" "$APP_GROUP"
    changed "skupina $APP_GROUP (gid $APP_UID)"
  elif [[ $name_of_gid != "$APP_GROUP" || $gid_of_name != "$APP_UID" ]]; then
    die "gid $APP_UID má skupina '${name_of_gid:--}' a skupina $APP_GROUP má gid '${gid_of_name:--}', čekám $APP_GROUP = $APP_UID: oprav ručně (groupmod), pak bootstrap znovu"
  fi
  if ! id -nG gex | tr ' ' '\n' | grep -qx "$APP_GROUP"; then
    usermod -aG "$APP_GROUP" gex
    changed "gex do skupiny $APP_GROUP"
  fi
}

ts_refresh() {
  read -r TS_STATE TS_DNS < <(tailscale status --json 2>/dev/null | python3 -c '
import json, sys
try:
    d = json.load(sys.stdin)
except ValueError:
    d = {}
print(d.get("BackendState") or "Unknown", ((d.get("Self") or {}).get("DNSName") or "-").rstrip("."))
') || true
  TS_STATE=${TS_STATE:-Unknown}
}

stage_tailscale() {
  if [[ ! -f /usr/share/keyrings/tailscale-archive-keyring.gpg ]]; then
    curl -fsSL "https://pkgs.tailscale.com/stable/ubuntu/$CODENAME.noarmor.gpg" \
      -o /usr/share/keyrings/tailscale-archive-keyring.gpg
    chmod 644 /usr/share/keyrings/tailscale-archive-keyring.gpg
    changed "klíč repa Tailscale"
  fi
  if put_file /etc/apt/sources.list.d/tailscale.list 644 root:root <<EOF; then
deb [signed-by=/usr/share/keyrings/tailscale-archive-keyring.gpg] https://pkgs.tailscale.com/stable/ubuntu $CODENAME main
EOF
    APT_UPDATED=0
  fi
  ensure_pkgs tailscale
  systemctl is-enabled --quiet tailscaled || {
    systemctl enable --now tailscaled
    changed "tailscaled enable"
  }
  ts_refresh
  if [[ $TS_STATE != Running ]]; then
    todo "vlastník: sudo tailscale up --ssh --hostname=$HOSTNAME_WANT (přihlášení v prohlížeči), pak bootstrap znovu"
    return 0
  fi
  local run_ssh
  run_ssh=$(tailscale debug prefs | python3 -c 'import json, sys; print(json.load(sys.stdin).get("RunSSH", False))')
  if [[ $run_ssh != True ]]; then
    tailscale set --ssh
    changed "Tailscale SSH zapnuto"
  fi
  if ! tailscale serve status --json 2>/dev/null | python3 -c '
import json, sys
target = sys.argv[1]
text = sys.stdin.read().strip()
web = (json.loads(text) if text else {}).get("Web") or {}
ok = any(h.get("Proxy") == target for site in web.values() for h in (site.get("Handlers") or {}).values())
sys.exit(0 if ok else 1)
' "$SERVE_TARGET"; then
    if timeout 60 tailscale serve --bg --https=443 "$SERVE_TARGET" >/dev/null; then
      changed "tailscale serve https://$TS_DNS → $SERVE_TARGET"
    else
      todo "vlastník: v admin konzoli Tailscale zapnout MagicDNS a HTTPS Certificates, pak bootstrap znovu (tailscale serve selhal)"
    fi
  fi
}

# DOCKER-USER: z veřejného rozhraní do kontejnerů jen odpovědi na spojení zevnitř (#542).
docker_user_live() {
  local want have
  want=$(printf '%s\n' "-N DOCKER-USER" \
    "-A DOCKER-USER -i $PUB_IF -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN" \
    "-A DOCKER-USER -i $PUB_IF -j DROP" \
    "-A DOCKER-USER -j RETURN")
  iptables -N DOCKER-USER 2>/dev/null || true
  have=$(iptables -S DOCKER-USER)
  [[ $have == "$want" ]] && return 0
  iptables -F DOCKER-USER
  iptables -A DOCKER-USER -i "$PUB_IF" -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
  iptables -A DOCKER-USER -i "$PUB_IF" -j DROP
  iptables -A DOCKER-USER -j RETURN
  changed "iptables DOCKER-USER (živě)"
}

stage_firewall() {
  if [[ $FIREWALL == oracle-iptables ]]; then
    # Image Oracle: INPUT končí REJECT a pouští jen 22 a služby 169.254.0.0/16; UFW se nepoužívá
    # (Oracle ho na svých image nedoporučuje). Pravidla pro boot nese /etc/iptables/rules.v4.
    local rules=/etc/iptables/rules.v4 tmp
    if ! grep -q '^-A DOCKER-USER -i .* -j DROP' "$rules"; then
      tmp=$(mktemp)
      awk -v ifc="$PUB_IF" '
        /^\*filter/ { print; print ":DOCKER-USER - [0:0]"; in_filter = 1; next }
        in_filter && /^COMMIT/ {
          print "-A DOCKER-USER -i " ifc " -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN"
          print "-A DOCKER-USER -i " ifc " -j DROP"
          print "-A DOCKER-USER -j RETURN"
          in_filter = 0
        }
        { print }' "$rules" >"$tmp"
      cat "$tmp" >"$rules" # přepis obsahu, práva a vlastník souboru zůstanou
      rm -f "$tmp"
      changed "$rules: DOCKER-USER"
    fi
    docker_user_live
    return 0
  fi

  # Jiný poskytovatel (plán B): UFW nepouští nic dovnitř kromě tailnetu.
  ensure_pkgs ufw
  local status
  status=$(ufw status verbose)
  if ! grep -q 'Default: deny (incoming), allow (outgoing)' <<<"$status"; then
    ufw default deny incoming >/dev/null
    ufw default allow outgoing >/dev/null
    changed "ufw výchozí deny incoming / allow outgoing"
  fi
  if ! grep -q 'Anywhere on tailscale0' <<<"$status"; then
    ufw allow in on tailscale0 >/dev/null
    changed "ufw allow in on tailscale0"
  fi
  if ((!CLOSE_PUBLIC_SSH)) && ! grep -q 'gex-temp-ssh' <<<"$(ufw status)"; then
    [[ ${GEX_SSH_CIDR:-} =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}/32$ ]] ||
      die "UFW bez Tailscale SSH: nastav GEX_SSH_CIDR=<IP PC>/32, jinak by zapnutí UFW zavřelo SSH"
    ufw allow from "$GEX_SSH_CIDR" to any port 22 proto tcp comment gex-temp-ssh >/dev/null
    changed "ufw dočasně 22 z $GEX_SSH_CIDR"
  fi
  local after_changed=0
  if ! grep -q 'DOCKER-USER' /etc/ufw/after.rules; then
    cat >>/etc/ufw/after.rules <<EOF

# GEXLens bootstrap (#1802): z veřejného rozhraní do kontejnerů jen odpovědi (past DOCKER před UFW, #542)
*filter
:DOCKER-USER - [0:0]
-A DOCKER-USER -i $PUB_IF -m conntrack --ctstate RELATED,ESTABLISHED -j RETURN
-A DOCKER-USER -i $PUB_IF -j DROP
-A DOCKER-USER -j RETURN
COMMIT
EOF
    changed "/etc/ufw/after.rules: DOCKER-USER"
    after_changed=1
  fi
  if ! grep -q '^Status: active' <<<"$(ufw status)"; then
    ufw --force enable >/dev/null
    changed "ufw enable"
  elif ((after_changed)); then
    ufw reload >/dev/null
  fi
  docker_user_live
}

# `restic init` z PC (ADMIN-MANUAL kap. 14) založí soubory a adresáře repa jen pro uživatele
# restic. Srovná je na skupinová: adresáře g+rwx se setgid, soubory g+r. Restic ≥ 0.14 pak podle
# práv souboru config zakládá i nové soubory čitelné pro skupinu (dokumentace restic, „Group
# accessible repositories“). Mění jen odchylky, jako entrypoint kontejnerů (#542).
restic_repo_group() {
  local repo=$RESTIC_CHROOT/repo n
  if [[ ! -f $repo/config ]]; then
    todo "repo restic serveru: restic init z PC, pak bootstrap znovu kvůli právům (ADMIN-MANUAL kap. 14, #1851)"
    return 0
  fi
  n=$(find "$repo" \( ! -group "$APP_GROUP" -o -type d ! -perm -2070 -o -type f ! -perm -040 \) -printf . | wc -c)
  ((n)) || return 0
  chgrp -R "$APP_GROUP" "$repo"
  find "$repo" -type d -exec chmod g+rwxs {} +
  find "$repo" -type f -exec chmod g+r {} +
  changed "repo restic $repo: skupina $APP_GROUP a skupinová práva ($n položek)"
}

stage_sshd() {
  if ! id "$RESTIC_USER" >/dev/null 2>&1; then
    useradd --system --home-dir "$RESTIC_HOME" --create-home --shell /usr/sbin/nologin "$RESTIC_USER"
    changed "uživatel $RESTIC_USER (jen sftp)"
  fi
  ensure_dir "$RESTIC_CHROOT" 755 root:root # chroot musí patřit rootovi a nesmí být zapisovatelný
  # Repo serveru (F19a #1851, Rozhodnuto 22. 12. v #1094, 1 A): zapisuje do něj ops serveru
  # (uid 10001 = skupina gexlens, compose.server.yml) i PC přes sftp jako restic. Sdílená
  # skupina a setgid: nové soubory dostanou skupinu repa, ne primární skupinu zapisujícího.
  # bez roury do grep -q: s pipefail by SIGPIPE pro tr dal falešné „není ve skupině“ (SC2337)
  if ! grep -qx "$APP_GROUP" < <(id -nG "$RESTIC_USER" | tr ' ' '\n'); then
    usermod -aG "$APP_GROUP" "$RESTIC_USER"
    changed "$RESTIC_USER do skupiny $APP_GROUP"
  fi
  ensure_dir "$RESTIC_CHROOT/repo" 2770 "$RESTIC_USER:$APP_GROUP"
  restic_repo_group
  ensure_dir "$RESTIC_HOME/.ssh" 700 "$RESTIC_USER:$RESTIC_USER"
  if [[ -n ${GEX_RESTIC_PUBKEY:-} ]]; then
    [[ $GEX_RESTIC_PUBKEY =~ ^ssh-(ed25519|rsa)\ [A-Za-z0-9+/=]+( .*)?$ ]] || die "GEX_RESTIC_PUBKEY není veřejný SSH klíč"
    # bez roury: put_file v subshellu by změnu nezapočítal do CHANGES
    put_file "$RESTIC_HOME/.ssh/authorized_keys" 600 "$RESTIC_USER:$RESTIC_USER" <<<"restrict $GEX_RESTIC_PUBKEY" || true
  else
    [[ -f $RESTIC_HOME/.ssh/authorized_keys ]] \
      || put_file "$RESTIC_HOME/.ssh/authorized_keys" 600 "$RESTIC_USER:$RESTIC_USER" </dev/null || true
    [[ -s $RESTIC_HOME/.ssh/authorized_keys ]] \
      || todo "klíč PC pro uživatele $RESTIC_USER: bootstrap s GEX_RESTIC_PUBKEY='<veřejný klíč>' (#1804, #1851)"
  fi

  if put_file /etc/ssh/sshd_config.d/10-gexlens.conf 644 root:root <<EOF; then
# GEXLens bootstrap (#1802) — spravuje scripts/server/bootstrap.sh, ruční úpravy přepíše.
PasswordAuthentication no
KbdInteractiveAuthentication no
PermitRootLogin no
# 22: veřejné SSH jen dočasně do Tailscale SSH (na adrese tailnetu port 22 obsluhuje tailscaled).
# $RESTIC_PORT: sftp pro restic z PC; veřejné rozhraní ho nepustí firewall, v tailnetu projde.
Port 22
Port $RESTIC_PORT
Match LocalPort $RESTIC_PORT
    AllowUsers $RESTIC_USER
Match User $RESTIC_USER
    ForceCommand internal-sftp
    ChrootDirectory $RESTIC_CHROOT
    AuthenticationMethods publickey
    AllowTcpForwarding no
    AllowAgentForwarding no
    AllowStreamLocalForwarding no
    X11Forwarding no
    PermitTTY no
    PermitTunnel no
EOF
    sshd -t || die "sshd -t odmítl konfiguraci (/etc/ssh/sshd_config.d/10-gexlens.conf)"
    if systemctl is-active --quiet ssh.socket; then
      # Ubuntu 24.04: porty z sshd_config převezme ssh.socket až po daemon-reload (generátor)
      systemctl daemon-reload
      systemctl restart ssh.socket
    fi
    systemctl try-reload-or-restart ssh.service
  fi
  ss -ltnH "sport = :$RESTIC_PORT" | grep -q LISTEN || die "sshd neposlouchá na portu $RESTIC_PORT"
}

install_tarball() { # url sha256 cílový adresář
  local url=$1 sha=$2 dest=$3 tmp
  tmp=$(mktemp)
  curl -fsSL "$url" -o "$tmp"
  echo "$sha  $tmp" | sha256sum -c --quiet - || die "nesedí sha256 $url"
  rm -rf "$dest"
  install -d -m 755 "$dest"
  tar -xzf "$tmp" -C "$dest"
  rm -f "$tmp"
}

stage_tools() {
  local pa psha ua usha have
  case $ARCH in
    amd64)
      pa=x64 psha=1da6d6d6035d651f20e70ddee7c4c15ac6ab8b9fb40ee92240d91263f28a884b
      ua=x86_64 usha=6426a73c3837e6e2483ee344cbc00f36394d179afcba6183cb77437e67db4af0
      ;;
    arm64)
      pa=arm64 psha=02eb9991af447c7e7fe881acde195961afd397c40b8eb1c2b3856b84ec2d85f2
      ua=aarch64 usha=befa1a59c91e96eb601b0fd9a97c03dd666f17baba644b2b4db9c59a767e387e
      ;;
  esac
  # proměnná PowerShellu, ne shellu
  # shellcheck disable=SC2016
  have=$(/usr/bin/pwsh -NoProfile -Command '$PSVersionTable.PSVersion.ToString()' 2>/dev/null) || true
  if [[ $have != "$PWSH_VERSION" ]]; then
    install_tarball "https://github.com/PowerShell/PowerShell/releases/download/v$PWSH_VERSION/powershell-$PWSH_VERSION-linux-$pa.tar.gz" \
      "$psha" /opt/microsoft/powershell/7
    chmod 755 /opt/microsoft/powershell/7/pwsh
    ln -sfn /opt/microsoft/powershell/7/pwsh /usr/bin/pwsh
    changed "PowerShell $PWSH_VERSION"
  fi
  have=$(/usr/local/bin/uv --version 2>/dev/null | awk '{print $2}') || true
  if [[ $have != "$UV_VERSION" ]]; then
    local tmpdir
    tmpdir=$(mktemp -d)
    install_tarball "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-$ua-unknown-linux-gnu.tar.gz" \
      "$usha" "$tmpdir/uv"
    install -m 755 "$tmpdir/uv/uv-$ua-unknown-linux-gnu/uv" "$tmpdir/uv/uv-$ua-unknown-linux-gnu/uvx" /usr/local/bin/
    rm -rf "$tmpdir"
    changed "uv $UV_VERSION"
  fi
}

stage_repo() {
  ensure_dir "$ROOT" 755 gex:gex
  if [[ ! -d $ROOT/.git ]]; then
    [[ -z $(ls -A "$ROOT") ]] || die "$ROOT není prázdný a není to git repo"
    sudo -u gex git clone -q "$REPO_URL" "$ROOT"
    changed "git clone $REPO_URL → $ROOT"
  fi
  ensure_dir "$ROOT/data" 755 "$APP_UID:$APP_UID"
  # Do data/local a data/reports zapisují kontejnery (uid 10001) i gex: v data/local stav stroje
  # API a stav Gateway služba Gateway (#1850), data/reports je verzovaný (git clone ho založí pro
  # gex) a píše do něj engine (KPI tasty) i gex (walk-forward, git pull). Vlastník a skupina
  # 10001 jako po entrypointu kontejnerů (#542), gex zapisuje přes skupinu gexlens (stage_user);
  # setgid dá novým souborům skupinu 10001 (Rozhodnuto 11. 12. v #1094, A; nahrazuje F18 3 A).
  ensure_dir "$ROOT/data/local" 2775 "$APP_UID:$APP_UID"
  ensure_dir "$ROOT/data/reports" 2775 "$APP_UID:$APP_UID"
  # Log enginu před každým nasazením (deploy-engine-offhours.ps1, #1056) ukládá gex: týž vzor (#1968).
  ensure_dir "$ROOT/data/logs" 2775 "$APP_UID:$APP_UID"
  # Revize služeb pro /instance (#1848, #1807). Založit předem: chybějící zdroj mountu frontendu
  # by Docker založil jako root a engine ani API by do něj revizi nezapsaly.
  ensure_dir "$ROOT/data/local/versions" 755 "$APP_UID:$APP_UID"
  ensure_dir "$ROOT/secrets" 700 gex:gex
  if [[ ! -f $ROOT/.env ]]; then
    put_file "$ROOT/.env" 600 gex:gex </dev/null || true
  elif [[ $(stat -c '%a %U:%G' "$ROOT/.env") != "600 gex:gex" ]]; then
    chown gex:gex "$ROOT/.env"
    chmod 600 "$ROOT/.env"
    changed "$ROOT/.env práva 600 gex:gex"
  fi
  # Stav stroje (#1847): server začíná v prohlížení, PC bez souboru zůstává aktivní (ADR-0063 bod 3).
  if [[ ! -f $ROOT/data/local/instance.json ]]; then
    put_file "$ROOT/data/local/instance.json" 644 "$APP_UID:$APP_UID" \
      <<<"{\"role\": \"viewer\", \"epoch\": 0, \"changed_at\": \"$(date -u +%Y-%m-%dT%H:%M:%SZ)\"}" || true
  fi
  # Adresa UI v tailnetu (kap. 14); hodnotu nastavenou ručně nepřepisuje, obsah .env nevypisuje.
  if [[ $TS_STATE == Running && $TS_DNS != - ]] && ! grep -q '^GEXLENS_ALLOWED_ORIGINS=' "$ROOT/.env"; then
    [[ ! -s $ROOT/.env || $(tail -c 1 "$ROOT/.env" | od -An -c | tr -d ' ') == '\n' ]] || echo >>"$ROOT/.env"
    echo "GEXLENS_ALLOWED_ORIGINS=https://$TS_DNS" >>"$ROOT/.env"
    changed ".env: GEXLENS_ALLOWED_ORIGINS=https://$TS_DNS"
  fi
}

# Python z .venv repa pro úlohy hostitele (#1850, Rozhodnuto 10. 12. v #1094, 2 A): roli a přepínač
# IBKR čte služba Gateway parserem enginu, zavřený trh `marketclock` (Test-MarketClosed). Podle
# uv.lock bez dev závislostí; změnu zámku po `git pull` dorovná další běh bootstrapu.
stage_venv() {
  local uv=(sudo -u gex -H /usr/local/bin/uv --directory "$ROOT" sync --all-packages --no-dev --frozen)
  if "${uv[@]}" --check -q >/dev/null 2>&1; then return 0; fi
  if "${uv[@]}" -q; then
    changed "$ROOT/.venv (uv sync --all-packages --no-dev --frozen)"
  else
    todo "uv sync v $ROOT selhal (služba Gateway bez .venv roli nepřečte): oprav příčinu, pak bootstrap znovu"
  fi
}

# Jednotky systemd z klonu (#1567, Rozhodnuto 9. 12. v #1094, 1 A): instalace jen při rozdílu,
# cesta /srv/gexlens v jednotkách se nahradí GEX_ROOT. Zapíná jen UNITS_ENABLE; ostatní časovače
# (walk-forward) jen nainstaluje, zapne je migrace F12 #1809 (2 A). Nic nevypíná.
stage_units() {
  local src unit content reload=0
  for src in "$ROOT"/scripts/systemd/*.service "$ROOT"/scripts/systemd/*.timer "$ROOT"/scripts/systemd/*.path; do
    [[ -f $src ]] || continue
    # Přes proměnnou, ne rourou: put_file v podshellu roury by nezapočítal změnu do CHANGES
    content=$(sed "s#/srv/gexlens#$ROOT#g" "$src")
    if put_file "/etc/systemd/system/${src##*/}" 644 root:root <<<"$content"; then
      reload=1
    fi
  done
  if ((reload)); then systemctl daemon-reload; fi
  for unit in "${UNITS_ENABLE[@]}"; do
    [[ -f /etc/systemd/system/$unit ]] || die "jednotka $unit chybí v $ROOT/scripts/systemd/"
    if ! systemctl is-enabled --quiet "$unit" || ! systemctl is-active --quiet "$unit"; then
      systemctl enable --now "$unit"
      changed "systemctl enable --now $unit"
    fi
  done
}

# Hlídač serveru (#1806, Rozhodnuto 14. 12. v #1094, 2 A) restartuje zaseknutý Docker jako gex přes
# `sudo -n systemctl restart docker`; jiný příkaz pravidlo nepovoluje. Obsah se před zápisem ověří
# `visudo -c`: vadný soubor v /etc/sudoers.d by vyřadil sudo celého stroje.
stage_watchdog_sudo() {
  local content tmp
  content='# GEXLens bootstrap (#1806): hlídač serveru (gexlens-watchdog) smí jen restartovat zaseknutý Docker
gex ALL=(root) NOPASSWD: /usr/bin/systemctl restart docker'
  tmp=$(mktemp)
  printf '%s\n' "$content" >"$tmp"
  if ! visudo -cqf "$tmp"; then
    rm -f "$tmp"
    die "pravidlo sudo hlídače neprošlo visudo -c"
  fi
  rm -f "$tmp"
  put_file "$WATCHDOG_SUDOERS" 440 root:root <<<"$content" || true
}

# Po ověřeném Tailscale SSH z PC: dočasný klíč PC pryč a veřejné 22 zavřít (Rozhodnuto 19. 11., #1802).
close_public_ssh() {
  ts_refresh
  [[ $TS_STATE == Running ]] || die "Tailscale neběží, veřejné SSH nezavírám (byl by to jediný přístup)"
  [[ $(tailscale debug prefs | python3 -c 'import json, sys; print(json.load(sys.stdin).get("RunSSH", False))') == True ]] ||
    die "Tailscale SSH není zapnuté, veřejné SSH nezavírám"
  local f keys=0 rules_closed=0
  for f in /root/.ssh/authorized_keys /home/*/.ssh/authorized_keys; do
    [[ -f $f ]] || continue
    if grep -q " $TEMP_KEY_COMMENT\$" "$f"; then
      sed -i "/ $TEMP_KEY_COMMENT\$/d" "$f"
      changed "$f: odebrán dočasný klíč $TEMP_KEY_COMMENT"
      keys=$((keys + 1))
    fi
  done
  if [[ $FIREWALL == oracle-iptables ]]; then
    local rules=/etc/iptables/rules.v4 line tmp
    local -a rule
    while IFS= read -r line; do
      tmp=$(mktemp)
      grep -vxF -- "$line" "$rules" >"$tmp" || true
      cat "$tmp" >"$rules" # přepis obsahu, práva a vlastník souboru zůstanou
      rm -f "$tmp"
      changed "$rules: odebráno $line"
      rules_closed=$((rules_closed + 1))
    done < <(grep -E '^-A INPUT .*--dport 22 .*-j ACCEPT$' "$rules" || true)
    # živě zvlášť: i pravidlo, které v rules.v4 není (ruční zásah)
    while IFS= read -r line; do
      read -r -a rule <<<"${line#-A }"
      iptables -D "${rule[@]}"
      changed "iptables (živě): odebráno $line"
      rules_closed=$((rules_closed + 1))
    done < <(iptables -S INPUT | grep -E '^-A INPUT .*--dport 22 .*-j ACCEPT$' || true)
  else
    local num
    while num=$(ufw status numbered | awk -F'[][]' '/gex-temp-ssh/ {gsub(/ /, "", $2); print $2; exit}') && [[ -n $num ]]; do
      ufw --force delete "$num" >/dev/null
      changed "ufw: smazáno dočasné 22"
      rules_closed=$((rules_closed + 1))
    done
  fi
  if [[ ! -f $CLOSED_MARKER ]] && ((keys == 0 || rules_closed == 0)); then
    log "VAROVÁNÍ: první zavření nenašlo dočasný klíč $TEMP_KEY_COMMENT (nalezeno $keys) nebo pravidlo 22 ($rules_closed) — ověř authorized_keys a firewall ručně"
  fi
  if [[ ! -f $CLOSED_MARKER ]]; then
    install -d -m 755 "$STATE_DIR"
    date -u +%Y-%m-%dT%H:%M:%SZ >"$CLOSED_MARKER"
    changed "$CLOSED_MARKER"
  fi
  CLOSE_PUBLIC_SSH=1
  todo "Oracle: smazat ingress 22 v Security Listu VCN (konzole nebo OCI CLI), pak nmap -Pn -p- <veřejná IP> zvenku = 0 otevřených TCP portů"
  todo "PC: smazat soubory dočasného klíče ~/.ssh/id_ed25519 a id_ed25519.pub (Rozhodnuto 19. 11.)"
}

main() {
  exec </dev/null # nic se neptá; při běhu přes `bash -s` nesmí příkazy číst zbytek skriptu
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_MODE=l
  case ${1:-} in
    '') ;;
    --close-public-ssh) CLOSE_PUBLIC_SSH=2 ;;
    -h | --help)
      sed -n '2,/^set -euo pipefail$/{/^set -euo pipefail$/!p}' "$0"
      exit 0
      ;;
    *) die "neznámý parametr $1 (jen --close-public-ssh)" ;;
  esac
  local close_requested=$((CLOSE_PUBLIC_SSH == 2))
  CLOSE_PUBLIC_SSH=0
  preflight
  stage_upgrade
  stage_base
  stage_updates_policy
  stage_docker
  stage_user
  stage_tailscale
  stage_firewall
  stage_sshd
  stage_tools
  stage_repo
  stage_venv
  stage_units
  stage_watchdog_sudo
  ((close_requested)) && close_public_ssh
  ((CLOSE_PUBLIC_SSH)) || todo "po ověření Tailscale SSH z PC: bootstrap --close-public-ssh (před vložením tajemství)"
  log "Hotovo: změn $CHANGES"
  local t
  for t in "${TODO[@]}"; do log "ZBÝVÁ: $t"; done
}

main "$@"
