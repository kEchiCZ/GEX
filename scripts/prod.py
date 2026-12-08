"""Kontrola produkce na PC nebo serveru jedním příkazem — cílová instance (#1858, F26).

Jediný zdroj cíle pro skripty, které čtou produkci: API, docker a PG jdou na PC přímo,
na server přes SSH (Rozhodnuto 8. 12. v #1094, 1 A). Adresa serveru je jen v proměnné
`GEXLENS_SERVER_SSH` (`uživatel@stroj`), nikdy v gitu: repo je veřejné. Pro Claude Code
ji drží negitovaný `.claude/settings.local.json` (klíč `env`). Bez `--target` míří
příkaz na PC, stejně jako každý skript bez `--target` (ADMIN-MANUAL kap. 14).

Všechno je jen čtení: `api` dělá GET a `psql` drží celé spojení v `default_transaction_read_only`,
takže zápis skončí chybou PG. Chyba spojení nebo dotazu = nenulový kód a hláška na stderr.

    python scripts/prod.py --target server api status         # také instance, backup/status
    python scripts/prod.py revize                             # běžící kontejnery a revize image
    python scripts/prod.py --target server logy engine --since 15m --tail 50
    python scripts/prod.py psql "select count(*) from setups"

Jiný skript bere pomocníka importem (`scripts/` je při spuštění skriptu na `sys.path`):
`from prod import api_get` — tak `compare_server_pc_1803.py`.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import urllib.request
from typing import Literal

Target = Literal["pc", "server"]
TARGETS: tuple[Target, ...] = ("pc", "server")

SERVER_ENV = "GEXLENS_SERVER_SSH"
# Host port API je na obou strojích stejný (compose.yml: 127.0.0.1:8010 → 8000).
# Na server se nejde přes `tailscale serve`, ale přes SSH na jeho loopback (Rozhodnuto 1 A).
API_BASE = "http://127.0.0.1:8010"
PG_CONTAINER = "gex-postgres-1"
PG_READ_ONLY = "PGOPTIONS=-c default_transaction_read_only=on"
TIMEOUT_S = 60
# `uživatel@stroj` nebo jen `stroj`; nic, co by ssh četl jako volbu nebo co by rozdělil shell
_SSH_DEST = re.compile(r"^(?:[A-Za-z0-9][A-Za-z0-9._-]*@)?[A-Za-z0-9][A-Za-z0-9.-]*$")


class TargetError(RuntimeError):
    """Cíl nejde použít nebo příkaz na něm selhal — volající končí s hláškou, ne tiše."""


def server_ssh() -> str:
    """SSH cíl serveru z `GEXLENS_SERVER_SSH`; chybějící nebo podivná hodnota = chyba."""
    dest = os.environ.get(SERVER_ENV, "").strip()
    if not dest:
        raise TargetError(
            f"{SERVER_ENV} není nastavené — doplň `uživatel@stroj` serveru "
            "(adresa je v CLAUDE.local.md, ADMIN-MANUAL kap. 14)"
        )
    if not _SSH_DEST.match(dest):
        raise TargetError(f"{SERVER_ENV} nemá tvar `uživatel@stroj`")
    return dest


def command(target: Target, argv: list[str]) -> list[str]:
    """Příkaz pro cíl: na PC beze změny, na server zabalený do ssh.

    ssh předá vzdálenému shellu jeden řetězec, proto se každý argument quotuje (POSIX
    shell serveru). `BatchMode` = bez dotazu na heslo: Tailscale SSH jde bez něj.
    """
    if target == "pc":
        return list(argv)
    if target == "server":
        return ["ssh", "-o", "BatchMode=yes", server_ssh(), shlex.join(argv)]
    raise TargetError(f"neznámý cíl {target!r}, povolené {', '.join(TARGETS)}")


def run(
    target: Target, argv: list[str], *, timeout: float = TIMEOUT_S, merge_stderr: bool = False
) -> bytes:
    """Spustí příkaz na cíli a vrátí stdout; nenulový kód = `TargetError` s poslední řádkou chyby.

    `merge_stderr`: stderr do výstupu (docker logs píše stderr kontejneru na stderr).
    """
    proc = subprocess.run(  # noqa: S603
        command(target, argv),
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT if merge_stderr else subprocess.PIPE,
        timeout=timeout,
        check=False,
    )
    if proc.returncode != 0:
        err = (proc.stdout if merge_stderr else proc.stderr).decode("utf-8", "replace")
        lines = err.strip().splitlines()
        why = lines[-1] if lines else "bez chybového výstupu"
        # na serveru vrací kód 255 i samo ssh (spojení), proto „ssh → příkaz“
        what = argv[0] if target == "pc" else f"ssh → {argv[0]}"
        raise TargetError(f"{target}: {what} skončil kódem {proc.returncode}: {why}")
    return bytes(proc.stdout)


def api_get(target: Target, path: str, *, timeout: float = TIMEOUT_S) -> bytes:
    """GET na API cíle. Na PC přímo, na serveru `curl` na jeho loopback přes SSH."""
    if not path.startswith("/"):
        raise TargetError(f"cesta API musí začínat '/': {path!r}")
    url = API_BASE + path
    if target == "pc":
        try:
            with urllib.request.urlopen(url, timeout=timeout) as resp:  # noqa: S310
                return bytes(resp.read())
        except OSError as exc:  # URLError, HTTPError i timeout jsou OSError
            raise TargetError(f"pc: GET {path} selhal: {exc}") from exc
    # -f: HTTP chyba = nenulový kód, ne tělo chybové stránky jako výsledek
    return run(target, ["curl", "-sSf", "-m", str(int(timeout)), url], timeout=timeout + 30)


def psql_argv(sql: str) -> list[str]:
    """psql v kontejneru PG jen pro čtení — zápis skončí `cannot execute … read-only`."""
    return [
        "docker", "exec", "-e", PG_READ_ONLY, PG_CONTAINER,
        "psql", "-X", "-v", "ON_ERROR_STOP=1", "-U", "gexlens", "-d", "gexlens", "-c", sql,
    ]  # fmt: skip


def container(service: str) -> str:
    """`engine` → `gex-engine-1`; plné jméno `gex-…` projde beze změny."""
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", service):
        raise TargetError(f"neplatné jméno služby {service!r}")
    return service if service.startswith("gex-") else f"gex-{service}-1"


REVISION_FORMAT = (
    '{{.Name}} {{.Config.Image}} {{index .Config.Labels "org.opencontainers.image.revision"}}'
    " {{.State.Status}} {{.State.StartedAt}} restartů={{.RestartCount}}"
)


def revisions(target: Target) -> bytes:
    """Běžící služby projektu `gex` (bez one-off kontejnerů typu `ops`) a jejich revize.

    Co běží, se bere z kontejneru, nikdy z lokálního tagu `latest` (#1939).
    """
    names = run(
        target,
        ["docker", "ps", "--filter", "label=com.docker.compose.project=gex",
         "--filter", "label=com.docker.compose.oneoff=False", "--format", "{{.Names}}"],
    ).decode("utf-8").split()  # fmt: skip
    if not names:
        raise TargetError(f"{target}: žádný běžící kontejner projektu gex")
    return run(target, ["docker", "inspect", "-f", REVISION_FORMAT, *sorted(names)])


def cli_path(arg: str) -> str:
    """Cesta API z příkazové řádky: `status` i `/status` → `/status`.

    Git Bash přepíše argument začínající `/` na cestu Windows (`/status` →
    `C:/Program Files/Git/status`); takovou cestu nejde opravit, jen odmítnout s návodem.
    """
    if re.match(r"^[A-Za-z]:[\\/]", arg):
        raise TargetError(
            f"cesta API {arg!r} je cesta Windows — Git Bash přepisuje argument začínající '/'; "
            "piš ji bez úvodního lomítka, např. `api status`"
        )
    return "/" + arg.lstrip("/")


def _write(data: bytes) -> None:
    sys.stdout.buffer.write(data if data.endswith(b"\n") or not data else data + b"\n")
    sys.stdout.buffer.flush()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--target", choices=TARGETS, default="pc", help="výchozí pc")
    sub = parser.add_subparsers(dest="cmd", required=True)
    api = sub.add_parser("api", help="GET na API, např. status, instance, backup/status")
    api.add_argument("path")
    sub.add_parser("revize", help="běžící kontejnery, image, revize, start")
    logs = sub.add_parser("logy", help="docker logs služby (engine, api, news-engine, …)")
    logs.add_argument("service")
    logs.add_argument("--since", default="15m")
    logs.add_argument("--tail", type=int, default=200)
    psql = sub.add_parser("psql", help="SQL dotaz jen pro čtení")
    psql.add_argument("sql")
    args = parser.parse_args(argv)
    target: Target = args.target
    # stdout jde v bajtech (_write); hláška na stderr by na Windows šla kódovou stránkou konzole
    reconfigure = getattr(sys.stderr, "reconfigure", None)
    if reconfigure is not None:
        reconfigure(encoding="utf-8", errors="replace")

    try:
        if args.cmd == "api":
            body = api_get(target, cli_path(args.path))
            try:
                parsed = json.loads(body)
            except ValueError:
                _write(body)
            else:
                _write(json.dumps(parsed, ensure_ascii=False, indent=2).encode("utf-8"))
        elif args.cmd == "revize":
            _write(revisions(target))
        elif args.cmd == "logy":
            cmd = ["docker", "logs", "--since", args.since, "--tail", str(args.tail)]
            _write(run(target, [*cmd, container(args.service)], merge_stderr=True))
        else:
            _write(run(target, psql_argv(args.sql)))
    except (TargetError, subprocess.TimeoutExpired) as exc:
        print(f"chyba: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
