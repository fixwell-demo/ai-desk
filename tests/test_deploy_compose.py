"""The policy points of the server that deploy/compose.yml has to keep to."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

COMPOSE = Path(__file__).resolve().parents[1] / "deploy" / "compose.yml"
PROJECT = "ai-desk"
HOST = "ai.fixwelldemo.com"
# From the contract of the server: docs/deploying-a-project.md in fixwell-demo/infra.
SERVICE_KEYS = {
    "image",
    "command",
    "entrypoint",
    "environment",
    "env_file",
    "healthcheck",
    "depends_on",
    "labels",
    "networks",
    "volumes",
    "restart",
    "profiles",
    "expose",
    "working_dir",
    "init",
    "stop_signal",
    "stop_grace_period",
    "user",
    "read_only",
    "tmpfs",
    "shm_size",
    "cap_drop",
    "mem_limit",
    "mem_reservation",
    "memswap_limit",
    "cpus",
    "cpu_shares",
    "pids_limit",
    "security_opt",
    "network_mode",
}
NAME = rf"{PROJECT}(-[a-z0-9-]+)?"
TRAEFIK_LABELS = (
    r"traefik\.enable",
    r"traefik\.docker\.network",
    rf"traefik\.http\.routers\.{NAME}\.(rule|entrypoints|tls|service|middlewares)",
    rf"traefik\.http\.services\.{NAME}\.loadbalancer\."
    r"(server\.port|server\.scheme|passhostheader|healthcheck\.(path|interval|timeout))",
    rf"traefik\.http\.middlewares\.{NAME}\.(ratelimit|stripprefix)\..+",
)
SECRET_NAME = re.compile(r"SECRET|PASSWORD|TOKEN|KEY")
FROM_ENV = re.compile(r"\$\{[A-Z_]+:-\}")
# "yes" when the variable has a value, so never the value.
PRESENCE = re.compile(r"\$\{[A-Z_]+:\+yes\}")
URL_PASSWORD = re.compile(r"://[^:/@]+:(?P<password>[^@]*)@")


@pytest.fixture(scope="module")
def compose() -> dict[str, Any]:
    return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))


def services(compose: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return compose["services"]


def labels(service: dict[str, Any]) -> dict[str, str]:
    return dict(label.split("=", 1) for label in service.get("labels", []))


def test_the_services(compose: dict[str, Any]) -> None:
    assert set(compose) == {"services", "networks", "volumes"}
    assert set(services(compose)) == {"ai-desk", "db", "migrate", "reset"}
    assert compose["networks"] == {"edge": {"external": True}, "internal": None}
    assert compose["volumes"] == {"db": None, "uploads": None}


def test_only_the_app_is_on_edge(compose: dict[str, Any]) -> None:
    on_edge = [name for name, s in services(compose).items() if "edge" in s["networks"]]

    assert on_edge == [PROJECT]


@pytest.mark.parametrize("name", ["ai-desk", "db", "migrate", "reset"])
def test_service_keys_and_hardening(compose: dict[str, Any], name: str) -> None:
    service = services(compose)[name]

    assert set(service) <= SERVICE_KEYS
    assert not {"ports", "build", "env_file", "privileged", "cap_add"} & set(service)
    assert service["cap_drop"] == ["ALL"]
    assert service["security_opt"] == ["no-new-privileges:true"]
    assert service["mem_limit"]
    assert service["user"].split(":")[0] not in ("0", "root")
    for volume in service.get("volumes", []):
        assert volume.split(":")[0] in compose["volumes"], "no bind mounts"


@pytest.mark.parametrize("name", ["ai-desk", "migrate", "reset"])
def test_the_image_is_the_tagged_one(compose: dict[str, Any], name: str) -> None:
    service = services(compose)[name]

    assert service["image"] == "ghcr.io/fixwell-demo/ai-desk:${IMAGE_TAG:?}"
    assert service["read_only"] is True


def test_the_database_image_is_pinned(compose: dict[str, Any]) -> None:
    assert re.fullmatch(r"postgres:17-alpine@sha256:[0-9a-f]{64}", services(compose)["db"]["image"])


def test_the_route(compose: dict[str, Any]) -> None:
    found = labels(services(compose)[PROJECT])

    for key in found:
        assert any(re.fullmatch(pattern, key) for pattern in TRAEFIK_LABELS), key
    assert found["traefik.http.routers.ai-desk.rule"] == f"Host(`{HOST}`)"
    assert found["traefik.http.routers.ai-desk.entrypoints"] == "websecure"
    assert found["traefik.http.routers.ai-desk.tls"] == "true"
    assert found["traefik.docker.network"] == "edge"
    assert found["traefik.http.services.ai-desk.loadbalancer.server.port"] == "8000"
    assert not [key for key in found if key.endswith(".middlewares")]
    for other in ("db", "migrate", "reset"):
        assert not labels(services(compose)[other])
    assert services(compose)[PROJECT]["healthcheck"]["test"]


def test_the_app_never_holds_the_admin_login(compose: dict[str, Any]) -> None:
    app = services(compose)[PROJECT]

    # The image's own command, which serves and does nothing else.
    assert not {"command", "entrypoint"} & set(app)
    assert "ADMIN_DATABASE_URL" not in app["environment"]
    for value in app["environment"].values():
        assert "ai_desk_admin" not in value and "POSTGRES_PASSWORD" not in value
    holders = [
        name
        for name, service in services(compose).items()
        if any("POSTGRES_PASSWORD" in value for value in service["environment"].values())
    ]
    assert holders == ["db", "migrate", "reset"]


def test_the_database_is_prepared_once_before_the_app(compose: dict[str, Any]) -> None:
    migrate = services(compose)["migrate"]

    assert migrate["command"] == ["/app/docker/migrate.sh"]
    assert migrate["restart"] == "no"
    assert migrate["networks"] == ["internal"]
    assert "profiles" not in migrate
    assert set(migrate["environment"]) == {
        "ADMIN_DATABASE_URL",
        "DATABASE_URL",
        "MCP_DB_READONLY_URL",
        "IP_HASH_SECRET_SET",
    }
    # Told that the app's secret is there, without being given it.
    assert migrate["environment"]["IP_HASH_SECRET_SET"] == "${IP_HASH_SECRET:+yes}"  # noqa: S105
    # The image's check asks the web server, which this service does not run: a slow
    # migration must not be reported as unhealthy while it works.
    assert migrate["healthcheck"] == {"disable": True}
    assert migrate["depends_on"] == {"db": {"condition": "service_healthy"}}
    assert services(compose)[PROJECT]["depends_on"] == {
        "db": {"condition": "service_healthy"},
        "migrate": {"condition": "service_completed_successfully"},
    }


def test_the_reset_runs_only_when_asked(compose: dict[str, Any]) -> None:
    reset = services(compose)["reset"]

    assert reset["profiles"] == ["reset"]
    assert reset["command"] == ["python", "-m", "ai_desk.maintenance", "reset"]
    assert set(reset["environment"]) == {"DATABASE_URL"}


def test_no_value_in_the_file_is_a_secret(compose: dict[str, Any]) -> None:
    for service in services(compose).values():
        for name, value in service.get("environment", {}).items():
            if url := URL_PASSWORD.search(value):
                assert FROM_ENV.fullmatch(url["password"]), name
            elif SECRET_NAME.search(name) and not PRESENCE.fullmatch(value):
                assert FROM_ENV.fullmatch(value), name


def test_only_the_tag_is_required_to_resolve_the_file() -> None:
    assert re.findall(r"\$\{(\w+):?\?", COMPOSE.read_text(encoding="utf-8")) == [
        "IMAGE_TAG",
        "IMAGE_TAG",
        "IMAGE_TAG",
    ]


def test_every_action_is_pinned_to_a_commit() -> None:
    workflow = (COMPOSE.parents[1] / ".github" / "workflows" / "ci.yml").read_text("utf-8")
    used = re.findall(r"uses: (.+)", workflow)

    assert used
    for action in used:
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40} # v\d+\.\d+\.\d+", action), action


def test_only_the_publishing_job_may_write_packages() -> None:
    workflow = yaml.safe_load(
        (COMPOSE.parents[1] / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    )
    jobs = workflow["jobs"]
    main_only = "github.event_name == 'push' && github.ref == 'refs/heads/main'"

    assert workflow["permissions"] == {"contents": "read"}
    writers = [name for name, job in jobs.items() if "write" in job.get("permissions", {}).values()]
    assert writers == ["publish"]
    assert jobs["publish"]["if"] == jobs["deploy"]["if"] == main_only
    assert jobs["publish"]["needs"] == ["check", "build"]
    assert jobs["deploy"]["needs"] == ["check", "build", "publish"]
