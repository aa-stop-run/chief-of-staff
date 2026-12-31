"""The default verification against the real Docker (opt-in with CHIEF_DOCKER_TESTS=1; skipped without it or without Docker).

Every test makes its own compose project with a random name, on the `alpine` image, without ports or volumes, and takes it down
at the end: nothing else on the machine is touched."""
import os
import subprocess
import sys
import uuid
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "scripts"))
import composecheck  # noqa: E402
import dockerstack  # noqa: E402
import install  # noqa: E402
import installverify  # noqa: E402

pytestmark = [pytest.mark.docker,
              pytest.mark.skipif(os.environ.get("CHIEF_DOCKER_TESTS") != "1", reason="opt-in: CHIEF_DOCKER_TESTS=1"),
              pytest.mark.skipif(not dockerstack.docker_bin(), reason="Docker is not installed")]


def _service(name, command, extra=""):
    return f"""  {name}:
    image: alpine
    init: true
    stop_grace_period: 1s
    command: ["sh", "-c", "{command}"]
{extra}"""


STACKS = {
    "stays up": (_service("web", "sleep 600"), True, "«web» 1/1 running"),
    "dies": (_service("web", "sleep 8; exit 3"), False, "«web» 0/1 up; exited with code 3"),
    "restart loop": (_service("web", "sleep 2; exit 1", "    restart: always\n"), False, "«web» 0/1 up;"),
    "unhealthy": (_service("web", "sleep 600", '    healthcheck:\n      test: ["CMD", "false"]\n      interval: 1s\n      retries: 1\n'),
                  False, "«web» 0/1 up; unhealthy"),
    "expected task": (_service("mig", "true") + _service("web", "sleep 600",
                                                         "    depends_on:\n      mig:\n        condition: service_completed_successfully\n"),
                      True, "«mig» finished with exit code 0, as another service expects"),
    "task not declared": (_service("mig", "true"), False, "service_completed_successfully"),
}


@pytest.fixture
def folder(tmp_path):
    yield tmp_path
    if (tmp_path / "compose.yaml").exists():
        subprocess.run([dockerstack.docker_bin(), "compose", "down", "--remove-orphans"], cwd=tmp_path, capture_output=True,
                       timeout=120, env={**os.environ, "S": "8000"})


def _write(folder, services):
    (folder / "compose.yaml").write_text(f"name: chief-check-{uuid.uuid4().hex[:10]}\nservices:\n{services}", encoding="utf-8")


@pytest.mark.parametrize("case", list(STACKS))
def test_real_stack(folder, case):
    services, passes, said = STACKS[case]
    _write(folder, services)
    subprocess.run([dockerstack.docker_bin(), "compose", "up", "-d"], cwd=folder, check=True, capture_output=True, timeout=300)
    res = installverify.run(install.DEFAULT_VERIFY["command"], folder, 120 if passes else 45)
    assert res["ok"] is passes and said in res["output"], res["output"]


def test_a_real_broken_compose_never_shows_the_value(folder, monkeypatch):
    monkeypatch.setenv("S", "s3cr3t-value")
    _write(folder, _service("web", "sleep 600", '    ports: ["${S}"]\n'))
    ins = install.Installer()
    res = ins._install(str(folder), "compose", {"expect": {"command": []}})
    assert res == {"ok": False, "output": dockerstack.UNREADABLE.format(1)}
    ok, lines = composecheck.check(folder)
    assert not ok and lines == [dockerstack.UNREADABLE.format(1)]
