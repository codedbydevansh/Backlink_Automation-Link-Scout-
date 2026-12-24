"""SEC-03, SEC-04, SEC-05: each container gets only what it needs, and there are no default
passwords. What the containers can really do is checked in tests/e2e/test_docker_stack.py."""

from __future__ import annotations

import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
OURS = ("migrate", "app", "dashboard", "worker", "scheduler", "cli")
KEYS = {"SERPAPI_KEY", "DATAFORSEO_LOGIN", "DATAFORSEO_PASSWORD", "ALERT_WEBHOOK_URL"}


@pytest.fixture(scope="module")
def services() -> dict:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    return yaml.safe_load(text)["services"]


def test_no_default_passwords(services) -> None:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for name in ("POSTGRES_PASSWORD", "REDIS_PASSWORD"):
        uses = re.findall(rf"\$\{{{name}[^}}]*\}}", text)
        assert uses and all(u.startswith(f"${{{name}:?") for u in uses)  # missing = error
    assert "--requirepass" in services["redis"]["command"]


@pytest.mark.parametrize("name", OURS)
def test_our_containers_are_locked_in(services, name) -> None:
    service = services[name]
    assert service["read_only"] is True and service["cap_drop"] == ["ALL"]
    assert "no-new-privileges:true" in service["security_opt"]
    assert service["mem_limit"] and service["pids_limit"]
    assert "privileged" not in service and "env_file" not in service
    assert "prospector_app:" in service["environment"]["DATABASE_URL"]  # not the administrator


def test_who_gets_which_secret(services) -> None:
    def real(name: str) -> set[str]:
        env = services[name]["environment"]
        return {k for k in env if k in KEYS | {"DASHBOARD_PASSWORD"} and ":+" not in env[k]}

    assert real("worker") == real("scheduler") == KEYS
    assert real("dashboard") == {"DASHBOARD_PASSWORD"}  # keys: only whether they are there
    assert real("app") == real("migrate") == set()


def test_only_the_command_line_sees_the_project_folder(services) -> None:
    for name in set(OURS) - {"cli"}:
        mounts = services[name]["volumes"]
        assert mounts[0]["source"] == "./config.yaml" and mounts[0]["read_only"] is True
        assert mounts[1:] in ([], ["./data:/data"])
    assert services["cli"]["profiles"] == ["cli"]  # never started by "up"


def test_only_db_setup_reaches_the_administrator(services) -> None:
    text = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    assert text.count("pgsocket:/var/run/postgresql") == 2  # the server and db-setup
    assert services["db-setup"]["network_mode"] == "none"
    assert services["backup"]["environment"]["PGUSER"] == "prospector_app"


# ------------------------------------------------------------------- make-secrets

SH, POWERSHELL = shutil.which("sh"), shutil.which("powershell")
RUNNERS = {
    "sh": [SH, str(ROOT / "scripts" / "make-secrets.sh")],
    "ps1": [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(ROOT / "scripts" / "make-secrets.ps1")],
}  # fmt: skip


def make_secrets(kind: str, file: Path) -> tuple[dict[str, str], str]:
    command = RUNNERS[kind]
    if command[0] is None:
        pytest.skip(f"no {kind} here")
    path = file.as_posix() if kind == "sh" else str(file)
    done = subprocess.run([*command, path], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    lines = file.read_text(encoding="utf-8").splitlines()
    return dict(line.split("=", 1) for line in lines if "=" in line), done.stdout


@pytest.mark.parametrize("kind", RUNNERS)
def test_make_secrets(tmp_path, kind) -> None:
    file = tmp_path / ".env"
    file.write_text(
        "# my notes\nDATAFORSEO_PASSWORD='a=b $c'\nREDIS_PORT=17000\nPOSTGRES_PASSWORD=\n"
        "DATABASE_URL=postgresql+psycopg://prospector:prospector@localhost:55432/prospector\n"
        "REDIS_URL=redis://localhost:17000/0",  # no line end
        encoding="utf-8",
    )
    values, output = make_secrets(kind, file)
    database, redis = values["POSTGRES_PASSWORD"], values["REDIS_PASSWORD"]
    assert re.fullmatch(r"[0-9a-f]{48}", database) and re.fullmatch(r"[0-9a-f]{48}", redis)
    assert database != redis
    assert values["DATABASE_URL"] == (
        f"postgresql+psycopg://prospector_app:{database}@localhost:55432/prospector"
    )
    assert values["REDIS_URL"] == f"redis://:{redis}@localhost:17000/0"
    assert values["DATAFORSEO_PASSWORD"] == "'a=b $c'"
    assert file.read_text(encoding="utf-8").startswith("# my notes\n")
    assert database not in output and redis not in output  # never shown
    assert make_secrets(kind, file)[0] == values  # again: nothing changes


@pytest.mark.parametrize("kind", RUNNERS)
def test_make_secrets_starts_from_nothing_and_respects_other_servers(tmp_path, kind) -> None:
    values, _ = make_secrets(kind, tmp_path / ".env")
    assert set(values) == {"POSTGRES_PASSWORD", "REDIS_PASSWORD", "DATABASE_URL", "REDIS_URL"}
    file = tmp_path / "other.env"
    mine = {
        "DATABASE_URL": "postgresql+psycopg://me:pw@localhost:5432/mine",
        "REDIS_URL": "redis://cache.example.com:6379/0",
        "POSTGRES_PASSWORD": "chosen",
    }
    file.write_text("".join(f"{k}={v}\n" for k, v in mine.items()), encoding="utf-8")
    values, _ = make_secrets(kind, file)
    assert {k: values[k] for k in mine} == mine


def test_images_and_actions_are_pinned() -> None:
    """SEC-09: a tag can be moved to other content, a digest cannot."""
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    uses = re.findall(r"uses: (\S+)", workflow)
    assert uses and all(re.search(r"@[0-9a-f]{40}$", u) for u in uses)
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    dockerfile = (ROOT / "Dockerfile").read_text(encoding="utf-8")
    images = re.findall(r"(?:postgres|redis):\d\S*alpine\S*", compose + workflow)
    images += re.findall(r"^FROM (\S+:\S+)", dockerfile, re.M)
    images += re.findall(r"--from=(\S+:\S+)", dockerfile)
    named = [i for i in images if "@" not in i]
    # the only mention without a digest is the comment that tells how to look one up
    assert named == ["postgres:16-alpine"] and len(images) > 6


def test_the_browser_needs_no_special_rights() -> None:
    text = (ROOT / "docker-compose.browser.yml").read_text(encoding="utf-8")
    services = yaml.safe_load(text)["services"]
    assert set(services) == {"worker"}
    assert not {"privileged", "cap_add"} & set(services["worker"])
    assert services["worker"]["security_opt"] == ["seccomp:./deploy/chromium-seccomp.json"]
    profile = json.loads((ROOT / "deploy" / "chromium-seccomp.json").read_text(encoding="utf-8"))
    blocked = {n for rule in profile["syscalls"] for n in rule["names"]}
    assert {"mount", "bpf", "ptrace", "keyctl", "setns", "kexec_load", "io_uring_setup"} <= blocked
