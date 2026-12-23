"""Noční záloha restic a stav zálohy (F7a #1804, gexlens_api.ops).

restic, PG ani pg_dump se tu nevolají: repo a databáze jsou podvrhy se zápisem
volání, `Restic` se testuje nad podvrženým `subprocess.run`. Živé ověření (dvě
noci, `restic restore latest` a obnova F3) je v #1804.
"""

from __future__ import annotations

import datetime as dt
import io
import json
import re
import shlex
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import gexlens_api.ops as ops
from gexlens_api.full_backup import EXCLUDED_DIRS

# Středa 2. 12. 2026 23:15 SEČ; neděle 6. 12. pro prune a check
WEDNESDAY = dt.datetime(2026, 12, 2, 22, 15, tzinfo=dt.UTC)
SUNDAY = dt.datetime(2026, 12, 6, 22, 15, tzinfo=dt.UTC)
SUMMARY = {
    "message_type": "summary",
    "snapshot_id": "a1b2c3d4" * 8,
    "data_added": 312_000_000,
    "total_bytes_processed": 11_300_000_000,
}


class FakeRepository:
    def __init__(self, *, fail: ops.OpsError | None = None, bad_dump: set[str] | None = None):
        self.calls: list[tuple[Any, ...]] = []
        self.fail = fail
        self.bad_dump = bad_dump or set()

    def backup(self, root: PurePosixPath, tag: str) -> dict[str, Any]:
        self.calls.append(("backup", str(root), tag))
        if self.fail is not None:
            raise self.fail
        return dict(SUMMARY)

    def backup_command(
        self, filename: str, tag: str, command: Sequence[str], env: Mapping[str, str]
    ) -> str:
        self.calls.append(("backup_command", filename, tag, list(command)))
        return f"snap-{filename}"

    def verify_dump(self, snapshot_id: str, filename: str) -> None:
        self.calls.append(("verify_dump", snapshot_id, filename))
        if filename in self.bad_dump:
            raise ops.OpsError(f"pg_restore nepřečetl dump {filename} ze snapshotu: useknutý")

    def forget(self, *, prune: bool) -> None:
        self.calls.append(("forget", prune))

    def check(self) -> None:
        self.calls.append(("check",))


class FakeDatabases:
    def __init__(self, names: list[str]):
        self.names = list(names)
        self.dropped: list[str] = []

    def pred_names(self) -> list[str]:
        return list(self.names)

    def dump_command(self, name: str) -> tuple[list[str], dict[str, str]]:
        return ["pg_dump", f"--dbname={name}"], {}

    def drop(self, name: str) -> None:
        self.dropped.append(name)
        self.names.remove(name)


@pytest.fixture
def data_dir(tmp_path: Path) -> Path:
    path = tmp_path / "snapshot" / "data"
    (path / "local").mkdir(parents=True)
    return path


def _set_role(data_dir: Path, role: str) -> None:
    body = {"role": role, "epoch": 1, "changed_at": "2026-12-03T12:54:30Z"}
    (data_dir / "local" / "instance.json").write_text(json.dumps(body), encoding="utf-8")


def _status(data_dir: Path) -> dict[str, Any]:
    body: dict[str, Any] = json.loads(
        (data_dir / "local" / ops.STATUS_FILE).read_text(encoding="utf-8")
    )
    return body


def _write_status(data_dir: Path, **fields: object) -> None:
    (data_dir / "local" / ops.STATUS_FILE).write_text(json.dumps(fields), encoding="utf-8")


def _run(
    data_dir: Path,
    *,
    reason: str | None = None,
    now: dt.datetime = WEDNESDAY,
    repository: FakeRepository | None = None,
    databases: FakeDatabases | None = None,
    repo_env: bool = True,
) -> tuple[ops.Outcome, FakeRepository, list[PurePosixPath]]:
    repo = repository or FakeRepository()
    metas: list[PurePosixPath] = []
    environ = {ops.REPOSITORY_ENV: "/repo"} if repo_env else {}
    if reason is not None:
        environ[ops.SKIP_REASON_ENV] = reason
    outcome = ops.run_nightly(
        data_dir,
        environ,
        now=now,
        repository=repo,
        databases=databases or FakeDatabases([]),
        make_meta=metas.append,
    )
    return outcome, repo, metas


# ── Kdy se nezálohuje ────────────────────────────────────────────────


def test_prohlizeni_preskoci_bez_zapisu_do_repa(data_dir: Path) -> None:
    _set_role(data_dir, "viewer")
    outcome, repo, metas = _run(data_dir)
    assert repo.calls == [] and metas == []
    assert outcome.alerts == [] and outcome.exit_code == 0
    status = _status(data_dir)
    assert (status["result"], status["reason"]) == ("skipped", "prohlížení")
    assert status["since"] is None  # 72 h se v prohlížení nepočítá


def test_bez_nastaveneho_repa_nic_nezapise_ani_neupozorni(data_dir: Path) -> None:
    outcome, repo, metas = _run(data_dir, reason="nenastaveno", repo_env=False)
    assert repo.calls == [] and metas == []
    assert outcome.alerts == []
    assert _status(data_dir)["reason"] == "nenastaveno"


def test_nepripojeny_t7_preskoci_a_upozorni_az_po_72_h(data_dir: Path) -> None:
    first, repo, metas = _run(data_dir, reason="nepřipojeno", repo_env=False)
    assert repo.calls == [] and metas == []
    assert first.alerts == [] and first.status["result"] == "skipped"
    since = first.status["since"]
    later, _, _ = _run(
        data_dir, reason="nepřipojeno", repo_env=False, now=WEDNESDAY + dt.timedelta(hours=71)
    )
    assert later.alerts == [] and later.status["since"] == since
    stale, _, _ = _run(
        data_dir, reason="nepřipojeno", repo_env=False, now=WEDNESDAY + dt.timedelta(hours=73)
    )
    assert len(stale.alerts) == 1
    assert "neproběhla (nepřipojeno)" in stale.alerts[0]
    assert "zatím žádný snapshot" in stale.alerts[0]


def test_72_h_od_posledniho_snapshotu(data_dir: Path) -> None:
    last = WEDNESDAY - dt.timedelta(hours=80)
    _write_status(
        data_dir,
        result="ok",
        since="2026-11-01T22:15:00Z",
        last_success=last.isoformat().replace("+00:00", "Z"),
        snapshot_id="f" * 64,
    )
    outcome, _, _ = _run(data_dir, reason="nepřipojeno", repo_env=False)
    assert len(outcome.alerts) == 1
    assert "(nepřipojeno)" in outcome.alerts[0] and "(80 h)" in outcome.alerts[0]
    assert outcome.status["snapshot_id"] == "f" * 64  # poslední úspěch zůstává ve stavu


def test_prechod_z_nenastaveno_nehlasi_stary_snapshot_hned(data_dir: Path) -> None:
    old = "2026-11-01T22:15:00Z"
    _write_status(data_dir, result="skipped", reason="nenastaveno", since=None, last_success=old)
    outcome, _, _ = _run(data_dir, reason="nepřipojeno", repo_env=False)
    assert outcome.alerts == []
    assert outcome.status["since"] == "2026-12-02T22:15:00Z"


def test_neplatna_cesta_repa_je_chyba_hned(data_dir: Path) -> None:
    outcome, repo, _ = _run(data_dir, reason="neplatná cesta", repo_env=False)
    assert repo.calls == []
    assert outcome.exit_code == 1 and outcome.status["result"] == "error"
    assert outcome.alerts == ["Noční záloha restic: neplatná cesta."]


def test_bez_repa_v_prostredi_je_chyba_ne_zapis_jinam(data_dir: Path) -> None:
    outcome, repo, metas = _run(data_dir, repo_env=False)
    assert repo.calls == [] and metas == []
    assert outcome.exit_code == 1
    assert "RESTIC_REPOSITORY chybí" in outcome.alerts[0]


def test_necitelna_role_upozorni_a_zalohuje_jako_aktivni(data_dir: Path) -> None:
    (data_dir / "local" / "instance.json").write_text("{", encoding="utf-8")
    outcome, repo, _ = _run(data_dir)
    assert outcome.status["result"] == "ok"
    assert "roli stroje nejde přečíst" in outcome.alerts[0]
    assert repo.calls[0][0] == "backup"


# ── Záloha ───────────────────────────────────────────────────────────


def test_aktivni_stroj_zalohuje_koren_snimku_a_zapise_stav(data_dir: Path) -> None:
    _set_role(data_dir, "active")
    outcome, repo, metas = _run(data_dir)
    root = str(PurePosixPath(data_dir.parent.as_posix()))
    assert metas == [PurePosixPath(root)]
    assert repo.calls == [("backup", root, "nightly"), ("forget", False)]
    assert outcome.alerts == [] and outcome.exit_code == 0
    status = _status(data_dir)
    assert status["result"] == "ok" and status["reason"] is None
    assert status["snapshot_id"] == SUMMARY["snapshot_id"]
    assert (status["added_bytes"], status["total_bytes"]) == (312_000_000, 11_300_000_000)
    assert status["last_success"] == status["last_run"] == "2026-12-02T22:15:00Z"


def test_v_nedeli_prune_a_kontrola_dat(data_dir: Path) -> None:
    _, repo, _ = _run(data_dir, now=SUNDAY)
    assert repo.calls[1:] == [("forget", True), ("check",)]


def test_repo_s_heslem_je_chyba_ve_stavu_a_upozorneni(data_dir: Path) -> None:
    # Záloha běží s --insecure-no-password (Rozhodnuto 6. 12. B); repo založené
    # s heslem restic odmítne kódem 12
    last = "2026-12-01T22:15:00Z"
    _write_status(data_dir, result="ok", since=last, last_success=last)
    failure = ops._restic_failure("backup", 12, b"Fatal: wrong password or no key found\n")
    outcome, repo, _ = _run(data_dir, repository=FakeRepository(fail=failure))
    assert outcome.exit_code == 1
    status = _status(data_dir)
    assert status["result"] == "error"
    assert status["reason"].startswith("repo restic je založené s heslem")
    assert status["last_success"] == "2026-12-01T22:15:00Z"
    assert outcome.alerts == [f"Noční záloha restic selhala: {status['reason']}"]
    assert ("forget", False) not in repo.calls  # po chybě zálohy se retence nespouští


def test_neocekavana_chyba_metadat_je_chyba_ne_pad(data_dir: Path) -> None:
    def broken(_root: PurePosixPath) -> None:
        raise OSError("pg_dump nedoběhl")

    outcome = ops.run_nightly(
        data_dir,
        {ops.REPOSITORY_ENV: "/repo"},
        now=WEDNESDAY,
        repository=FakeRepository(),
        databases=FakeDatabases([]),
        make_meta=broken,
    )
    assert outcome.exit_code == 1
    assert "OSError: pg_dump nedoběhl" in outcome.alerts[0]


def test_chyba_retence_po_zaloze_drzi_novy_snapshot(data_dir: Path) -> None:
    class ForgetFails(FakeRepository):
        def forget(self, *, prune: bool) -> None:
            raise ops.OpsError("repo restic je zamčené jiným během: lock")

    outcome, _, _ = _run(data_dir, repository=ForgetFails())
    assert outcome.exit_code == 1 and outcome.status["result"] == "error"
    # Snapshot vznikl: 72 h ani `stale` ho nesmí přehlédnout
    assert outcome.status["snapshot_id"] == SUMMARY["snapshot_id"]
    assert outcome.status["last_success"] == "2026-12-02T22:15:00Z"
    assert "zamčené" in outcome.alerts[0]


def test_poskozeny_stav_zalohu_nezastavi(data_dir: Path) -> None:
    (data_dir / "local" / ops.STATUS_FILE).write_text("{", encoding="utf-8")
    outcome, repo, _ = _run(data_dir)
    assert outcome.status["result"] == "ok" and repo.calls[0][0] == "backup"
    assert "nejde přečíst" in outcome.alerts[0]
    assert _status(data_dir)["result"] == "ok"  # přepsaný platným stavem


def test_snimek_jen_na_aktivnim_stroji_s_repem(data_dir: Path) -> None:
    repo = FakeRepository()
    metas: list[PurePosixPath] = []
    env = {ops.REPOSITORY_ENV: "/repo"}
    snapshot_id = ops.run_snapshot(data_dir, env, repository=repo, make_meta=metas.append)
    assert snapshot_id == SUMMARY["snapshot_id"]
    assert repo.calls == [("backup", data_dir.parent.as_posix(), "snapshot")]
    with pytest.raises(ops.OpsError, match="RESTIC_REPOSITORY"):
        ops.run_snapshot(data_dir, {}, repository=repo, make_meta=metas.append)
    _set_role(data_dir, "viewer")
    with pytest.raises(ops.OpsError, match="jen aktivní stroj"):
        ops.run_snapshot(data_dir, env, repository=repo, make_meta=metas.append)
    assert len(metas) == 1  # odmítnutý snímek nic nezapsal
    assert not (data_dir / "local" / ops.STATUS_FILE).exists()  # stav je jen noční zálohy


def test_koren_snimku_musi_byt_rodic_data(tmp_path: Path) -> None:
    assert ops.snapshot_root(Path("/snapshot/data")) == PurePosixPath("/snapshot")
    with pytest.raises(ops.OpsError):
        ops.snapshot_root(tmp_path / "jinde")


def test_vynechane_adresare_jako_uplna_zaloha() -> None:
    args = ops.exclude_args(PurePosixPath("/snapshot"))
    excluded = {args[i + 1] for i in range(0, len(args), 2)}
    assert excluded == {f"/snapshot/data/{rel}" for rel in EXCLUDED_DIRS} | {"*.tmp"}
    assert "/snapshot/data/ticks" in excluded and "/snapshot/data/backup/tmp" in excluded


# ── Pojistné DB z výměny DB ──────────────────────────────────────────

PRED = [f"gexlens_pred_202612{day:02d}_231500" for day in (1, 2, 3, 4)]


def test_uklid_nechava_dve_nejnovejsi_a_starsi_uklada_overene(data_dir: Path) -> None:
    databases = FakeDatabases(list(reversed(PRED)))
    outcome, repo, _ = _run(data_dir, databases=databases)
    assert databases.dropped == PRED[:2]
    assert sorted(databases.names) == PRED[2:]
    first = f"{PRED[0]}.dump"
    dumped = ("backup_command", first, "pred-obnovou", ["pg_dump", f"--dbname={PRED[0]}"])
    assert dumped in repo.calls
    assert ("verify_dump", f"snap-{first}", first) in repo.calls
    assert outcome.alerts == [] and outcome.status["warning"] is None


def test_bez_overeneho_dumpu_db_zustane(data_dir: Path) -> None:
    databases = FakeDatabases(PRED)
    repo = FakeRepository(bad_dump={f"{PRED[0]}.dump"})
    outcome, _, _ = _run(data_dir, databases=databases, repository=repo)
    assert databases.dropped == [PRED[1]]
    assert PRED[0] in databases.names
    assert outcome.status["result"] == "ok"  # snapshot noci je v pořádku
    assert "pojistné DB zůstaly" in outcome.alerts[0] and PRED[0] in outcome.alerts[0]


def test_dve_a_mene_pojistnych_db_se_nesahaji() -> None:
    databases = FakeDatabases(PRED[:2])
    repo = FakeRepository()
    result = ops.cleanup_pred_databases(databases, repo)
    assert result.dropped == [] and result.kept == PRED[:2]
    assert repo.calls == []


# ── restic ───────────────────────────────────────────────────────────


def _completed(returncode: int, stdout: str = "", stderr: bytes = b"") -> Any:
    return subprocess.CompletedProcess([], returncode, stdout.encode(), stderr)


def test_restic_backup_argumenty_a_souhrn(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    progress = json.dumps({"message_type": "status", "percent_done": 0.5})

    def fake_run(args: list[str], **_kwargs: Any) -> Any:
        seen.append(args)
        return _completed(0, progress + "\n" + json.dumps(SUMMARY) + "\n")

    monkeypatch.setattr("gexlens_api.ops.subprocess.run", fake_run)
    summary = ops.Restic({}).backup(PurePosixPath("/snapshot"), "nightly")
    assert summary["snapshot_id"] == SUMMARY["snapshot_id"]
    args = seen[0]
    assert args[:4] == ["restic", "--insecure-no-password", "backup", "/snapshot"]
    assert {"--json", "--ignore-inode"} <= set(args)
    assert args[args.index("--tag") + 1] == "nightly"
    assert "/snapshot/data/local" in args


@pytest.mark.parametrize(
    ("code", "text"),
    [
        (12, "repo restic je založené s heslem"),
        (10, "repo restic neexistuje"),
        (1, "restic backup skončil s kódem 1"),
    ],
)
def test_restic_chyby_maji_srozumitelny_text(
    monkeypatch: pytest.MonkeyPatch, code: int, text: str
) -> None:
    monkeypatch.setattr(
        "gexlens_api.ops.subprocess.run", lambda *_a, **_k: _completed(code, "", b"Fatal: detail\n")
    )
    with pytest.raises(ops.OpsError, match=text) as caught:
        ops.Restic({}).backup(PurePosixPath("/snapshot"), "nightly")
    assert "Fatal: detail" in str(caught.value)


def test_restic_bez_souhrnu_je_chyba(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("gexlens_api.ops.subprocess.run", lambda *_a, **_k: _completed(0, "nic\n"))
    with pytest.raises(ops.OpsError, match="souhrn"):
        ops.Restic({}).backup(PurePosixPath("/snapshot"), "nightly")


def test_cteni_dumpu_bez_hesla(monkeypatch: pytest.MonkeyPatch) -> None:
    # `restic dump` jde mimo _run; přepínač musí nést i on (Rozhodnuto 6. 12. B)
    seen: list[list[str]] = []

    class FakePopen:
        def __init__(self, args: list[str], **_kwargs: Any) -> None:
            seen.append(args)
            self.stdout = io.BytesIO(b"")
            self.stderr = io.BytesIO(b"")
            self.returncode = 0

        def wait(self) -> int:
            return 0

    monkeypatch.setattr("gexlens_api.ops.subprocess.Popen", FakePopen)
    monkeypatch.setattr("gexlens_api.ops.subprocess.run", lambda *_a, **_k: _completed(0))
    ops.Restic({}).verify_dump("abc", "gexlens.dump")
    assert seen == [["restic", "--insecure-no-password", "dump", "abc", "/gexlens.dump"]]


def test_retence_drzi_pojistne_dumpy(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run(args: list[str], **_kwargs: Any) -> Any:
        seen.append(args)
        return _completed(0)

    monkeypatch.setattr("gexlens_api.ops.subprocess.run", fake_run)
    ops.Restic({}).forget(prune=True)
    args = seen[0]
    assert args[:3] == ["restic", "--insecure-no-password", "forget"]
    assert args[args.index("--keep-tag") + 1] == "pred-obnovou"
    assert args[args.index("--keep-daily") + 1] == "14" and "--prune" in args


# ── Repo serveru přes sftp z PC (F19a #1851) ─────────────────────────


def _peer_setup(data_dir: Path, tmp_path: Path, peer_url: str | None) -> Path:
    if peer_url is not None:
        settings = {"peer_url": peer_url}
        (data_dir / "local" / "instance_settings.json").write_text(
            json.dumps(settings), encoding="utf-8"
        )
    sftp_dir = tmp_path / "peer-sftp"
    sftp_dir.mkdir()
    (sftp_dir / ops.PEER_SFTP_KEY).write_text("klic\n", encoding="utf-8")
    (sftp_dir / ops.PEER_SFTP_KNOWN_HOSTS).write_text("[server]:2222 ssh-ed25519 X\n")
    return sftp_dir


def test_repo_serveru_z_peer_url_a_ssh_jen_s_klicem(data_dir: Path, tmp_path: Path) -> None:
    sftp_dir = _peer_setup(data_dir, tmp_path, "https://server.example.ts.net/")
    restic = ops.peer_restic(data_dir, {"PATH": "/usr/bin"}, sftp_dir=sftp_dir)
    # Host jen z peer_url; dvě lomítka = absolutní /repo v chrootu /srv/restic
    assert restic.environ["RESTIC_REPOSITORY"] == "sftp://restic@server.example.ts.net:2222//repo"
    assert restic.environ["PATH"] == "/usr/bin"
    argv = restic._argv(["snapshots"])
    assert argv[:3] == ["restic", "--insecure-no-password", "-o"]
    assert argv[-1] == "snapshots"
    assert argv[3].startswith("sftp.args=")
    ssh_args = shlex.split(argv[3].removeprefix("sftp.args="))
    assert ssh_args[ssh_args.index("-i") + 1] == str(sftp_dir / "id_ed25519")
    options = {ssh_args[i + 1] for i, arg in enumerate(ssh_args) if arg == "-o"}
    assert {
        "StrictHostKeyChecking=yes",
        "BatchMode=yes",
        "IdentitiesOnly=yes",
        f"UserKnownHostsFile={sftp_dir / 'known_hosts'}",
    } <= options


def test_repo_serveru_bez_peer_url_je_chyba(data_dir: Path, tmp_path: Path) -> None:
    sftp_dir = _peer_setup(data_dir, tmp_path, None)
    with pytest.raises(ops.OpsError, match="chybí peer_url"):
        ops.peer_restic(data_dir, {}, sftp_dir=sftp_dir)


def test_repo_serveru_neplatne_nastaveni_je_chyba(data_dir: Path, tmp_path: Path) -> None:
    sftp_dir = _peer_setup(data_dir, tmp_path, "ftp://server")
    with pytest.raises(ops.OpsError, match="nastavení stroje nejde přečíst"):
        ops.peer_restic(data_dir, {}, sftp_dir=sftp_dir)


@pytest.mark.parametrize("name", ["id_ed25519", "known_hosts"])
@pytest.mark.parametrize("empty", [True, False])
def test_repo_serveru_bez_klice_nebo_known_hosts_je_chyba(
    data_dir: Path, tmp_path: Path, name: str, empty: bool
) -> None:
    # Docker Desktop chybějící zdroj mountu založí jako prázdný adresář: soubor pak chybí
    sftp_dir = _peer_setup(data_dir, tmp_path, "https://server.example.ts.net")
    target = sftp_dir / name
    target.unlink()
    if empty:
        target.write_bytes(b"")
    with pytest.raises(ops.OpsError, match=f"chybí .*{name}.*ADMIN-MANUAL kap. 14"):
        ops.peer_restic(data_dir, {}, sftp_dir=sftp_dir)


def test_peer_check_cte_repo_bez_zamku(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []
    outputs = iter(
        [
            json.dumps({"version": 2, "id": "abc", "chunker_polynomial": "3dea92648f6e83"}),
            json.dumps([{"id": "s1"}, {"id": "s2"}]),
        ]
    )

    def fake_run(args: list[str], **_kwargs: Any) -> Any:
        seen.append(args)
        return _completed(0, next(outputs))

    monkeypatch.setattr("gexlens_api.ops.subprocess.run", fake_run)
    restic = ops.Restic({}, options=("-o", "sftp.args=-i k"))
    described = restic.describe()
    assert described == {"id": "abc", "chunker_polynomial": "3dea92648f6e83", "snapshots": 2}
    assert all("--no-lock" in args and args[2:4] == ["-o", "sftp.args=-i k"] for args in seen)


def test_peer_restic_rucni_prikaz_s_volbami_ssh(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[list[str], dict[str, Any]]] = []

    def fake_run(args: list[str], **kwargs: Any) -> Any:
        seen.append((args, kwargs))
        return _completed(3)

    monkeypatch.setattr("gexlens_api.ops.subprocess.run", fake_run)
    restic = ops.Restic({"RESTIC_REPOSITORY": "sftp://r"}, options=("-o", "sftp.args=-i k"))
    assert restic.interactive(["init", "--copy-chunker-params"]) == 3
    args, kwargs = seen[0]
    assert args == ["restic", "--insecure-no-password", "-o", "sftp.args=-i k", "init"] + [
        "--copy-chunker-params"
    ]
    # výstup jde do konzole, ne do capture
    assert "capture_output" not in kwargs and kwargs["env"]["RESTIC_REPOSITORY"] == "sftp://r"


@pytest.mark.parametrize("argv", [["peer-restic"], ["nightly", "init"], ["peer-check", "x"]])
def test_argumenty_restic_jen_k_peer_restic(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        ops.main(argv)


# ── compose: repo jen přes override, ops se nestaví ani nespouští s up ──

REPO_ROOT = Path(__file__).resolve().parents[2]


def _service_block(text: str, name: str) -> str:
    start = text.index(f"\n  {name}:\n")
    end = text.find("\n\n  ", start + 1)
    return text[start : end if end > 0 else len(text)]


def test_compose_ops_bez_repa_bez_buildu_s_profilem() -> None:
    compose = (REPO_ROOT / "compose.yml").read_text(encoding="utf-8")
    block = _service_block(compose, "ops")
    assert 'profiles: ["ops"]' in block
    assert "build:" not in block and "restart:" not in block and "ports:" not in block
    assert "cpus: 1.0" in block
    assert "- ./data:/snapshot/data" in block
    # T7 nevidí žádná služba compose.yml (stack naběhne bez disku)
    assert "BACKUP_REPO" not in compose and "/repo" not in compose
    assert "RESTIC_" not in compose


def test_override_pripojuje_jen_repo_bez_hesla() -> None:
    # Repo na T7 je bez hesla (Rozhodnuto 6. 12. B); heslo z prostředí by restic
    # s --insecure-no-password odmítl
    override = (REPO_ROOT / "compose.backup-repo.yml").read_text(encoding="utf-8")
    services = override[override.index("services:") :]
    assert services.count("type: bind") == 1
    assert "target: /repo" in services and "create_host_path: false" in services
    assert "${GEXLENS_BACKUP_REPO:?" in services
    assert "RESTIC_PASSWORD" not in services and "secrets" not in services


def test_sftp_override_pripojuje_jen_adresar_klice_pro_cteni() -> None:
    # Kontejner nesmí vidět ostatní secrets/ (heslo IBKR, tokeny)
    override = (REPO_ROOT / "compose.peer-sftp.yml").read_text(encoding="utf-8")
    services = override[override.index("services:") :]
    assert services.count("type: bind") == 1
    assert "source: ./secrets/peer-sftp\n" in services
    assert f"target: {ops.PEER_SFTP_DIR.as_posix()}\n" in services
    assert "read_only: true" in services and "create_host_path: false" in services


def test_ops_serveru_zapisuje_do_repa_serveru() -> None:
    compose = (REPO_ROOT / "compose.server.yml").read_text(encoding="utf-8")
    block = _service_block(compose, "ops")
    assert "RESTIC_REPOSITORY: /repo" in block
    assert "source: /srv/restic/repo" in block and "target: /repo" in block
    assert "create_host_path: false" in block
    # Repo serveru zakládá init z PC; bootstrap mu dá skupinu kontejnerů (uid 10001)
    bootstrap = (REPO_ROOT / "scripts" / "server" / "bootstrap.sh").read_text(encoding="utf-8")
    assert 'ensure_dir "$RESTIC_CHROOT/repo" 2770 "$RESTIC_USER:$APP_GROUP"' in bootstrap
    assert 'usermod -aG "$APP_GROUP" "$RESTIC_USER"' in bootstrap
    assert not re.search(r"^\s*restic\s", bootstrap, re.MULTILINE)


def test_uloha_hostitele_pridava_override_jen_s_hotovym_repem() -> None:
    script = (REPO_ROOT / "scripts" / "backup-nightly.ps1").read_text(encoding="utf-8")
    assert script.count("compose.backup-repo.yml") == 1
    guarded = "if (-not $state) { $files += @('-f', (Join-Path $repo 'compose.backup-repo.yml')) }"
    assert guarded in script
    assert "GEXLENS_BACKUP_SKIP_REASON=$state" in script


# ── Stav a GET /backup/status ────────────────────────────────────────


def _client(data_dir: Path) -> TestClient:
    app = FastAPI()
    app.include_router(ops.build_backup_status_router(data_dir))
    return TestClient(app)


def test_status_bez_behu(data_dir: Path) -> None:
    body = _client(data_dir).get("/backup/status").json()
    assert body["result"] is None and body["stale"] is False and body["machine"]


def test_status_po_chybe_nese_chybu_a_starnuti(data_dir: Path) -> None:
    _write_status(
        data_dir,
        machine="PC",
        result="error",
        reason="repo restic je založené s heslem (záloha běží bez hesla): Fatal: wrong password",
        since="2026-11-01T22:15:00Z",
        last_success="2026-11-02T22:15:00Z",
    )
    body = _client(data_dir).get("/backup/status").json()
    assert body["result"] == "error" and body["reason"].startswith("repo restic je založené")
    assert body["stale"] is True


def test_is_stale() -> None:
    since = "2026-12-01T22:15:00Z"
    now = dt.datetime(2026, 12, 4, 22, 16, tzinfo=dt.UTC)  # 72 h a minuta od since
    assert ops.is_stale({"since": since}, now)
    assert not ops.is_stale({"since": since, "last_success": "2026-12-04T22:15:00Z"}, now)
    assert not ops.is_stale({"since": None, "last_success": "2026-11-01T22:15:00Z"}, now)
