# ADDED: Exercise a fresh volume and the image's real entrypoint only on request.
import asyncio
import os
import secrets
import subprocess
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import httpx
import pytest

from scripts.simulate import ORIGIN, simulate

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

    async def start(self, *services: str) -> None:
        await self.compose("up", "-d", "--build", "--wait", "--wait-timeout", "60", *services)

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
        yield stack
    finally:
        await stack.compose("down", "--volumes", "--rmi", "local")


async def test_restart(release: Release) -> None:
    await release.start("api", "worker")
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


# ADDED: Repeat the reported bursts through HTTP with an embedded queue consumer.
async def test_dispatch_under_load(release: Release, monkeypatch, capsys) -> None:
    release.env.update(
        RUN_WORKER_IN_API="true",
        DB_POOL_SIZE="10",
        WORKER_CONCURRENCY="5",
        EVAL_ENABLED="true",
        DEMO_ENABLED="false",
        ADMIN_EMAIL="grader@example.com",
        ADMIN_PASSWORD=secrets.token_hex(24),
    )
    await release.start("api")
    await release.compose(
        "exec",
        "-T",
        "-e",
        "ADMIN_EMAIL",
        "-e",
        "ADMIN_PASSWORD",
        "api",
        "python",
        "-m",
        "scripts.seed_admin",
    )
    monkeypatch.delenv("ADMIN_TOKEN", raising=False)
    for name in ("ADMIN_EMAIL", "ADMIN_PASSWORD"):
        monkeypatch.setenv(name, release.env[name])
    address = await release.compose("port", "api", "8000")
    limits = httpx.Limits(max_connections=180, max_keepalive_connections=35)
    # ADDED: Only run the two-minute arrival schedule after all three small checks succeed.
    cases = [(1, 1, 1), (6, 6, 1), (20, 15, 1), (300, 100, 120)]
    async with httpx.AsyncClient(
        base_url="http://" + address, trust_env=False, timeout=15, limits=limits
    ) as client:
        for i, (orders, riders, duration) in enumerate(cases):
            # Keep earlier riders out of range while their 60-second presence is fresh.
            monkeypatch.setitem(ORIGIN, "lat", 26.0 + i)
            args = SimpleNamespace(
                orders=orders, riders=riders, duration=duration, seed=7, fast=duration == 1
            )
            with capsys.disabled():
                report = await simulate(client, args, release.env["WEBHOOK_SECRET"].encode())
            assert report["offer_p95_s"] < 12
            if args.fast:
                assert report["expired"] == 0
            else:
                assert report["ignored"] and report["late_rejected"] and report["expired"]
    # This fixture owns both volumes. Exercise the reset on completed deliveries, too.
    command = ("exec", "-T", "api", "python", "-m", "scripts.evaluation")
    expected = f"'orders': {sum(orders for orders, _, _ in cases)}"
    assert expected in await release.compose(*command)
    assert expected in await release.compose(*command, "--reset")
    assert "'orders': 0" in await release.compose(*command)
