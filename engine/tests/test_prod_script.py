"""Pomocník cílové instance `scripts/prod.py` (#1858, F26) — PC přímo, server přes SSH.

Žádný test nevolá docker, ssh ani API: `subprocess.run` a `urlopen` se nahrazují
a kontroluje se, jaký příkaz by šel ven. Hlídá se hlavně: bez `--target` je cíl PC
(dnešní chování skriptů), adresa serveru jen z `GEXLENS_SERVER_SSH`, argumenty projdou
vzdáleným shellem beze změny a psql drží spojení jen pro čtení.
"""

from __future__ import annotations

import importlib.util
import io
import shlex
import subprocess
import sys
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

SCRIPTS = Path(__file__).resolve().parents[2] / "scripts"
HOST = "gex@stroj-test"


def _load(name: str) -> ModuleType:
    # compare_server_pc_1803 importuje `prod` jako sousední modul, stejně jako při spuštění
    if str(SCRIPTS) not in sys.path:
        sys.path.insert(0, str(SCRIPTS))
    spec = importlib.util.spec_from_file_location(name, SCRIPTS / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


prod = _load("prod")


class FakeRun:
    """Náhrada `subprocess.run`: zapamatuje příkazy, vrátí připravený výsledek."""

    def __init__(self, stdout: bytes = b"", returncode: int = 0, stderr: bytes = b"") -> None:
        self.calls: list[list[str]] = []
        self.kwargs: list[dict[str, Any]] = []
        self.stdout, self.returncode, self.stderr = stdout, returncode, stderr

    def __call__(self, argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(list(argv))
        self.kwargs.append(kwargs)
        return subprocess.CompletedProcess(argv, self.returncode, self.stdout, self.stderr)


@pytest.fixture
def server_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(prod.SERVER_ENV, HOST)


@pytest.fixture
def fake_run(monkeypatch: pytest.MonkeyPatch) -> FakeRun:
    fake = FakeRun(stdout=b"ok\n")
    monkeypatch.setattr(prod.subprocess, "run", fake)
    return fake


def _remote(call: list[str]) -> list[str]:
    """Argumenty, jak je uvidí vzdálený shell (ssh jim předá jeden řetězec)."""
    assert call[:4] == ["ssh", "-o", "BatchMode=yes", HOST]
    assert len(call) == 5
    return shlex.split(call[4])


def test_pc_spousti_prikaz_beze_zmeny(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(prod.SERVER_ENV, raising=False)
    argv = ["docker", "ps"]
    assert prod.command("pc", argv) == argv


def test_server_bez_promenne_je_chyba_s_navodem(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv(prod.SERVER_ENV, raising=False)
    with pytest.raises(prod.TargetError, match="GEXLENS_SERVER_SSH není nastavené"):
        prod.command("server", ["docker", "ps"])


@pytest.mark.parametrize(
    "value",
    [
        "-oProxyCommand=calc",
        "gex@stroj; rm -rf /",
        "gex @stroj",
        "gex@-stroj",
        "@stroj",
        "-l@stroj",
    ],
)
def test_server_odmitne_hodnotu_ktera_neni_cil_ssh(
    monkeypatch: pytest.MonkeyPatch, value: str
) -> None:
    monkeypatch.setenv(prod.SERVER_ENV, value)
    with pytest.raises(prod.TargetError, match="nemá tvar"):
        prod.command("server", ["docker", "ps"])


def test_neznamy_cil_je_chyba() -> None:
    with pytest.raises(prod.TargetError, match="neznámý cíl"):
        prod.command("dev", ["docker", "ps"])


def test_psql_na_serveru_projde_shellem_beze_zmeny_a_jen_pro_cteni(server_env: None) -> None:
    sql = """select 'a b' as "x", $$c;d$$ from t where n > 1"""
    argv = prod.psql_argv(sql)
    remote = _remote(prod.command("server", argv))
    assert remote == argv
    assert remote[:5] == ["docker", "exec", "-e", prod.PG_READ_ONLY, prod.PG_CONTAINER]
    assert prod.PG_READ_ONLY == "PGOPTIONS=-c default_transaction_read_only=on"
    assert remote[-1] == sql


def test_api_get_na_serveru_je_curl_na_loopback_pres_ssh(
    server_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRun(stdout=b'{"role": "active"}')
    monkeypatch.setattr(prod.subprocess, "run", fake)
    assert prod.api_get("server", "/instance", timeout=10) == b'{"role": "active"}'
    assert _remote(fake.calls[0]) == ["curl", "-sSf", "-m", "10", "http://127.0.0.1:8010/instance"]
    assert fake.kwargs[0]["timeout"] == 40


def test_api_get_na_pc_jde_primo_bez_ssh(monkeypatch: pytest.MonkeyPatch) -> None:
    urls: list[str] = []

    def fake_urlopen(url: str, timeout: float) -> io.BytesIO:
        urls.append(url)
        return io.BytesIO(b"{}")

    fake = FakeRun()
    monkeypatch.setattr(prod.urllib.request, "urlopen", fake_urlopen)
    monkeypatch.setattr(prod.subprocess, "run", fake)
    assert prod.api_get("pc", "/backup/status") == b"{}"
    assert urls == ["http://127.0.0.1:8010/backup/status"]
    assert fake.calls == []


def test_api_get_na_pc_nedostupne_api_je_chyba(monkeypatch: pytest.MonkeyPatch) -> None:
    def refused(url: str, timeout: float) -> io.BytesIO:
        raise ConnectionRefusedError("odmítnuto")

    monkeypatch.setattr(prod.urllib.request, "urlopen", refused)
    with pytest.raises(prod.TargetError, match="pc: GET /status selhal"):
        prod.api_get("pc", "/status")


def test_api_get_odmitne_cestu_bez_lomitka() -> None:
    with pytest.raises(prod.TargetError, match="musí začínat"):
        prod.api_get("pc", "status")


def test_nenulovy_kod_je_chyba_s_posledni_radkou(
    server_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake = FakeRun(returncode=255, stderr=b"warn\nssh: connect to host stroj-test: timed out\n")
    monkeypatch.setattr(prod.subprocess, "run", fake)
    with pytest.raises(prod.TargetError, match="ssh → docker skončil kódem 255: ssh: connect"):
        prod.run("server", ["docker", "ps"])


@pytest.mark.parametrize(
    ("service", "name"),
    [("engine", "gex-engine-1"), ("news-engine", "gex-news-engine-1"), ("gex-api-1", "gex-api-1")],
)
def test_jmeno_kontejneru(service: str, name: str) -> None:
    assert prod.container(service) == name


@pytest.mark.parametrize("service", ["engine;id", "Engine", "-f", ""])
def test_neplatne_jmeno_sluzby(service: str) -> None:
    with pytest.raises(prod.TargetError, match="neplatné jméno"):
        prod.container(service)


def test_bez_targetu_mira_na_pc(
    monkeypatch: pytest.MonkeyPatch, fake_run: FakeRun, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    monkeypatch.delenv(prod.SERVER_ENV, raising=False)
    assert prod.main(["logy", "engine", "--since", "5m", "--tail", "3"]) == 0
    assert fake_run.calls == [["docker", "logs", "--since", "5m", "--tail", "3", "gex-engine-1"]]
    assert fake_run.kwargs[0]["stderr"] is subprocess.STDOUT
    assert capsysbinary.readouterr().out == b"ok\n"


def test_revize_na_serveru_bere_bezici_kontejnery(
    server_env: None, monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    outputs = iter([b"gex-engine-1\ngex-api-1\n", b"/gex-api-1 img abc running\n"])
    calls: list[list[str]] = []

    def fake(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[bytes]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, next(outputs), b"")

    monkeypatch.setattr(prod.subprocess, "run", fake)
    assert prod.main(["--target", "server", "revize"]) == 0
    ps, inspect = (_remote(c) for c in calls)
    assert "label=com.docker.compose.oneoff=False" in ps
    assert inspect == ["docker", "inspect", "-f", prod.REVISION_FORMAT, "gex-api-1", "gex-engine-1"]
    assert b"/gex-api-1" in capsysbinary.readouterr().out


def test_revize_bez_beziciho_kontejneru_je_chyba(
    fake_run: FakeRun, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_run.stdout = b""
    assert prod.main(["revize"]) == 1
    assert "žádný běžící kontejner" in capsys.readouterr().err


def test_api_vypise_json_citelne(
    monkeypatch: pytest.MonkeyPatch, capsysbinary: pytest.CaptureFixture[bytes]
) -> None:
    monkeypatch.setattr(prod, "api_get", lambda target, path: b'{"stav":"ok"}')
    assert prod.main(["api", "/status"]) == 0
    assert capsysbinary.readouterr().out.decode("utf-8") == '{\n  "stav": "ok"\n}\n'


def test_server_bez_promenne_vrati_kod_1(
    monkeypatch: pytest.MonkeyPatch, fake_run: FakeRun, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(prod.SERVER_ENV, raising=False)
    assert prod.main(["--target", "server", "psql", "select 1"]) == 1
    assert "GEXLENS_SERVER_SSH" in capsys.readouterr().err
    assert fake_run.calls == []


def test_srovnani_server_pc_cte_pres_pomocnika(
    server_env: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    compare = _load("compare_server_pc_1803")
    fake = FakeRun(stdout=b"[]")
    monkeypatch.setattr(prod.subprocess, "run", fake)
    assert compare.Machine("server", "server").json("/levels?symbol=ES") == []
    assert _remote(fake.calls[0])[-1] == "http://127.0.0.1:8010/levels?symbol=ES"


@pytest.mark.parametrize(
    ("arg", "path"),
    [("status", "/status"), ("/instance", "/instance"), ("backup/status", "/backup/status")],
)
def test_cesta_api_z_prikazove_radky(arg: str, path: str) -> None:
    assert prod.cli_path(arg) == path


def test_cesta_prepsana_git_bashem_je_chyba_s_navodem() -> None:
    with pytest.raises(prod.TargetError, match="bez úvodního lomítka"):
        prod.cli_path("C:/Program Files/Git/status")
