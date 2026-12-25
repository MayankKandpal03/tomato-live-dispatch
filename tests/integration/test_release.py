# ADDED: Exercise a fresh volume and the image's real entrypoint only on request.
import asyncio
import os
import secrets
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from uuid import uuid4

import httpx
import pytest

pytestmark = pytest.mark.release


class Release:
    def __init__(self, override: Path) -> None:
        self.command = [
            "docker",
            "compose",
            "--env-file",
            "/dev/null",
            "-p",
            f"release_{uuid4().hex}",
            "-f",
            "docker-compose.yml",
            "-f",
            str(override),
        ]
        self.env = {
            key: value
            for key, value in os.environ.items()
            if key in {"PATH", "HOME", "DOCKER_HOST", "DOCKER_CONTEXT", "DOCKER_CONFIG"}
        }
        for key in ("POSTGRES_PASSWORD", "JWT_SECRET", "WEBHOOK_SECRET"):
            self.env[key] = secrets.token_hex(32)

    async def compose(self, *args: str) -> str:
        result = await asyncio.to_thread(
            subprocess.run,
            [*self.command, *args],
            env=self.env,
            check=True,
            stdout=subprocess.PIPE,
            text=True,
            timeout=300,
        )
        return result.stdout.strip()

    async def uid(self, service: str) -> int:
        status = await self.compose("exec", "-T", service, "cat", "/proc/1/status")
        return int(next(row for row in status.splitlines() if row.startswith("Uid:")).split()[2])

    async def revision(self) -> str:
        return await self.compose("exec", "-T", "api", "alembic", "current")

    async def restart(self, service: str) -> None:
        await self.compose("restart", service)

    async def status(self, path: str) -> int:
        address = await self.compose("port", "api", "8000")
        async with httpx.AsyncClient(base_url=f"http://{address}", trust_env=False) as client:
            async with asyncio.timeout(20):
                while True:
                    try:
                        response = await client.get(path)
                        if response.status_code != 503:
                            return response.status_code
                    except httpx.TransportError:
                        pass
                    await asyncio.sleep(0.25)


@pytest.fixture
async def release(tmp_path: Path) -> AsyncIterator[Release]:
    override = tmp_path / "ports.yml"
    override.write_text(
        "services:\n"
        "  postgres:\n    ports: !reset []\n"
        "  redis:\n    ports: !reset []\n"
        '  api:\n    ports: !override ["127.0.0.1::8000"]\n'
    )
    stack = Release(override)
    try:
        await stack.compose(
            "up", "-d", "--build", "--wait", "--wait-timeout", "60", "api", "worker"
        )
        yield stack
    finally:
        await stack.compose("down", "--volumes", "--rmi", "local")


async def test_restart(release: Release) -> None:
    assert await release.uid("api") != 0
    rev = await release.revision()
    await release.restart("api")
    assert rev.endswith("(head)") and await release.revision() == rev
    assert await release.status("/ready") == 200
    address = await release.compose("port", "api", "8000")
    # A perfectly healthy server with the actor hook disabled must fail grading.
    result = await asyncio.to_thread(
        subprocess.run,
        ["bash", "scripts/check_release.sh", "http://" + address],
        env={**release.env, "EVAL_WEBHOOK_SECRET": release.env["WEBHOOK_SECRET"]},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode != 0 and "/api/eval/actors returned HTTP 404" in result.stderr
    await release.compose("stop", "worker")
    async with (
        httpx.AsyncClient(base_url="http://" + address, trust_env=False) as client,
        asyncio.timeout(18),
    ):
        while (await client.get("/ready")).status_code == 200:  # noqa: ASYNC110
            await asyncio.sleep(0.5)
        assert (await client.get("/ready")).status_code == 503
        assert (await client.get("/health")).status_code == 200
    await release.compose("start", "worker")
    assert await release.status("/ready") == 200
