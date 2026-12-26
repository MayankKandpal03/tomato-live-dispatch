# ADDED: Public auth and the private seed share one email namespace.
import time
from uuid import uuid4

import jwt
import pytest
from conftest import bearer
from pydantic import SecretStr
from sqlalchemy import update

from app.core.db import Database
from app.core.errors import AppError
from app.modules.auth.models import Rider
from app.modules.auth.service import seed_admin


async def test_registration_login_and_seed(client, service_settings):
    email = f"User-{uuid4()}@example.com"
    data = {
        "phone": "9876543210",
        "age": 26,
        "address": "14 Main Street",
        "home_lat": 24.0,
        "home_lng": 77.0,
        "role": "customer",
        "email": email,
        "name": "Test",
        "password": "test12345",
    }
    path = "/api/auth/register"
    for extra in [
        {"role": "admin"},
        {"home_lat": None},
        {"role": "rider", "capacity": 6},
        {"role": "restaurant"},
        {"name": "  "},
        {"password": "123"},
    ]:
        assert (await client.post(path, json=data | extra)).status_code == 422
    result = await client.post(path, json=data | {"unknown": True})
    assert result.status_code == 201
    assert set(result.json()) == {"id", "role"}
    assert (await client.post(path, json=data | {"email": email.lower()})).status_code == 409
    r = await client.post("/api/auth/login", json=data)
    token = r.json()
    assert "bearer" == token["token_type"] and token["expires_in"] == 3600
    me = await client.get(
        "/api/auth/me", headers={"Authorization": "Bearer " + token["access_token"]}
    )
    assert (
        me.json().items()
        >= (
            result.json() | {"email": email.lower(), "name": "Test", "address": data["address"]}
        ).items()
    )
    for bad in ({"password": "incorrect"}, {"email": "absent@example.org"}):
        assert (await client.post("/api/auth/login", json=data | bad)).status_code == 401
    db = Database(service_settings)
    try:
        service_settings.admin_email = email
        service_settings.admin_password = SecretStr(data["password"])
        with pytest.raises(AppError, match="another role"):
            await seed_admin(db, service_settings)
        service_settings.admin_email = f"admin-{email}"
        assert await seed_admin(db, service_settings) == await seed_admin(db, service_settings)
    finally:
        await db.engine.dispose()


async def test_disabled_hook(api):
    url = "/api/eval/actors"
    assert (await api.post(url, json={})).status_code == 404
    assert url not in (await api.get("/openapi.json")).json()["paths"]


async def test_eval_contract_and_capacity(client, cohort, service_settings):
    url = "/api/eval/actors"
    assert {k: len(v) for k, v in cohort.items()} == {"riders": 3, "customers": 2, "restaurants": 2}
    for kind, items in cohort.items():
        first = items[0]
        assert set(first) == ({"id", "token", "capacity"} if kind == "riders" else {"id", "token"})
        me = await client.get("/api/auth/me", headers=bearer(first))
        assert me.json()["id"] == first["id"] and me.json()["role"] == kind[:-1]
        claims = jwt.decode(
            first["token"], service_settings.jwt_secret.get_secret_value(), algorithms=["HS256"]
        )
        assert claims["exp"] - claims["iat"] == 86400
    data = {"riders": 0, "restaurants": 0, "customers": 0, "near": {"lat": 0, "lng": 0}}
    assert (await client.post(url, json=data)).json() == {k: [] for k in cohort}
    for bad in [
        {"customers": 501},
        {"riders": True},
        {"near": {"lat": 86, "lng": 0}},
        {"rider_capacity": 0},
    ]:
        assert (await client.post(url, json=data | bad)).status_code == 422
    db = Database(service_settings)
    rider = cohort["riders"][0]
    try:

        async def overfill(session):
            await session.execute(
                update(Rider)
                .where(Rider.id == rider["id"])
                .values(active_orders=2, reserved_slots=1)
            )

        with pytest.raises(AppError, match="Capacity"):
            await db.transaction(overfill)
    finally:
        await db.engine.dispose()


async def test_missing_expired_and_invalid_tokens(client, service_settings):
    now = int(time.time())
    claims = {"sub": str(uuid4()), "role": "rider", "iat": now - 100, "exp": now + 20}
    key = service_settings.jwt_secret.get_secret_value()
    tokens = ["bad", jwt.encode(claims, key * 2, algorithm="HS384")]
    for override in [{"exp": now - 11}, {"role": "owner"}, {"sub": "bad"}, {"iat": now + 40}]:
        tokens.append(jwt.encode(claims | override, key, algorithm="HS256"))
    for token in ["", *tokens]:
        r = await client.get("/api/auth/me", headers={"Authorization": f"Bearer {token}"})
        assert r.status_code == 401
        assert r.json()["error"]["code"] == "UNAUTHENTICATED"
