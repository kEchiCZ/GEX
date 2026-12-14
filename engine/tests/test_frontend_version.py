"""Revize frontendu do `/instance` (#1807, F10a; Rozhodnuto 14. 12. 4 A v #1094).

`docker/frontend-version.sh` běží v image nginx z `/docker-entrypoint.d/` a zapisuje
`data/local/versions/frontend.json`. Test ho pouští shellem a soubor čte tatáž funkce jako
API (`read_service_versions`), takže formát nemůže od ostatních služeb ujet. Entrypoint nginx
běží se `set -e`: skript musí skončit 0 i tehdy, když zapsat nejde. Bez `sh` se přeskočí.
"""

from __future__ import annotations

import datetime as dt
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from gexlens_engine.instance import read_service_versions

REPO = Path(__file__).resolve().parents[2]
SCRIPT = REPO / "docker" / "frontend-version.sh"
SH = shutil.which("sh")

pytestmark = pytest.mark.skipif(SH is None, reason="sh není v PATH")

SHA40 = "8e122b7e32972f81bb62851d900702b8848b856d"


def _run(versions_dir: Path, sha: str | None) -> subprocess.CompletedProcess[str]:
    env = {**os.environ, "GEXLENS_VERSIONS_DIR": versions_dir.as_posix()}
    env.pop("GEXLENS_BUILD_SHA", None)
    if sha is not None:
        env["GEXLENS_BUILD_SHA"] = sha
    assert SH is not None
    return subprocess.run(
        [SH, SCRIPT.as_posix()],
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=30,
        check=False,
        env=env,
    )


def test_writes_revision_readable_by_api(tmp_path: Path) -> None:
    versions = tmp_path / "local" / "versions"
    versions.mkdir(parents=True)
    before = dt.datetime.now(dt.UTC).replace(microsecond=0)
    done = _run(versions, SHA40)
    assert done.returncode == 0, done.stderr
    frontend = read_service_versions(tmp_path)["frontend"]
    assert frontend.build_sha == SHA40
    assert before - dt.timedelta(seconds=1) <= frontend.started_at <= dt.datetime.now(dt.UTC)
    assert [p.name for p in versions.iterdir()] == ["frontend.json"]  # žádný dočasný soubor


@pytest.mark.parametrize("sha", [None, "", "dev", "8e122b7; rm -rf /", '8e1"22'])
def test_anything_but_git_revision_is_dev(tmp_path: Path, sha: str | None) -> None:
    versions = tmp_path / "local" / "versions"
    versions.mkdir(parents=True)
    assert _run(versions, sha).returncode == 0
    assert read_service_versions(tmp_path)["frontend"].build_sha == "dev"


def test_missing_directory_does_not_stop_nginx(tmp_path: Path) -> None:
    done = _run(tmp_path / "local" / "versions", SHA40)
    assert done.returncode == 0
    assert "chybí" in done.stderr
    assert not (tmp_path / "local").exists()


def test_image_runs_script_from_entrypoint_and_compose_mounts_only_versions() -> None:
    dockerfile = (REPO / "docker" / "frontend.Dockerfile").read_text(encoding="utf-8")
    assert "/docker-entrypoint.d/40-gexlens-version.sh" in dockerfile
    assert "ENV GEXLENS_BUILD_SHA=$VITE_BUILD_SHA" in dockerfile
    compose = (REPO / "compose.yml").read_text(encoding="utf-8")
    frontend = compose[compose.index("\n  frontend:") :]
    assert "- ./data/local/versions:/gexlens/versions" in frontend
    assert "- ./data:" not in frontend  # nic dalšího z data/ frontend nevidí
