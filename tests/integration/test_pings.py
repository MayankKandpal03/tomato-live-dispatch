# ADDED: A delayed device and a fresh server timestamp are independent.
from uuid import UUID

from conftest import bearer
from sqlalchemy import event

from app.modules.auth.schemas import Point
from app.modules.riders import location_store
from app.modules.riders.jobs import expire_riders


async def test_ping_publishes_only_in_its_database(state, cohort, ping):
    rider = cohort["riders"][0]
    db = state.redis.connection_pool.connection_kwargs["db"]
    async with state.redis.pubsub() as bus:
        await bus.subscribe(f"evt:tracking:{db}")
        assert (await bus.get_message(timeout=1))["type"] == "subscribe"
        await ping(rider)
        message = await bus.get_message(timeout=1)
        assert message["channel"] == f"evt:tracking:{db}".encode()
        assert message["data"] == rider["id"].encode()


async def test_location_access_and_sql(client, state, cohort, ping):
    first, second, _ = cohort["riders"]
    path = f"/api/riders/{first['id']}/location"
    for actor in (second, cohort["customers"][0]):
        response = await client.post(path, json={"lat": 1, "lng": 2}, headers=bearer(actor))
        assert response.status_code == 403
    for lat, lng in ((0, 0), (85.1, 0), (0, 181)):
        assert (await ping(first, lat, lng)).status_code == 422
    statements = []
    event.listen(
        state.db.engine.sync_engine, "before_cursor_execute", lambda *args: statements.append(args)
    )
    assert (await ping(first, 0, 10)).json() == {"received": True, "online": True}
    assert statements == []


async def test_late_ping_silence_and_return(state, clock, cohort, ping):
    first, second, _ = cohort["riders"]
    uid = UUID(first["id"])
    origin = Point(lat=28.61, lng=77.2)
    start = clock.now()
    await ping(first, ts=300)
    clock.advance(59)
    await ping(first, 1, 2, ts=299)
    pos = await location_store.position(state.redis, uid, clock.now(), 60)
    assert (pos.point, pos.observed_at, pos.seen_at) == (origin, start, clock.now())
    clock.advance(59)
    await ping(second, 28.62, 77.2)
    hits = await location_store.nearby(state.redis, origin, 5000, 1, clock.now(), 60)
    assert str(hits[0].rider_id) == second["id"]  # stale GPS despite a later heartbeat
    clock.advance(1)
    hits = await location_store.nearby(state.redis, origin, 5000, 1, clock.now(), 60)
    assert str(hits[0].rider_id) == second["id"]
    await expire_riders(state.db, state.redis, clock, 60)
    assert await state.redis.zscore(location_store.GEO, str(uid)) is None
    assert (await location_store.position(state.redis, uid, clock.now(), 60)).seen_at is None
    await ping(first, 2, 1, ts=300)
    assert (await location_store.position(state.redis, uid, clock.now(), 60)).point == origin


async def test_nearby_cannot_combine_old_coordinates_and_a_new_ping(
    state, clock, cohort, ping, monkeypatch
):
    moving, close, _ = cohort["riders"]
    await ping(moving)
    clock.advance(61)
    await ping(close, 28.62)
    execute = state.redis.execute_command

    async def interleave(*args, **kwargs):
        result = await execute(*args, **kwargs)
        monkeypatch.setattr(state.redis, "execute_command", execute)
        await ping(moving, 28.72)
        return result

    monkeypatch.setattr(state.redis, "execute_command", interleave)
    hits = await location_store.nearby(
        state.redis, Point(lat=28.61, lng=77.2), 5000, 50, clock.now(), 60
    )
    assert [str(hit.rider_id) for hit in hits] == [close["id"]]


async def test_future_clock_cannot_freeze_dispatch(state, clock, cohort, ping):
    rider = cohort["riders"][0]
    await ping(rider, ts=int(clock.now().timestamp()) + 3600)
    clock.advance(1)
    await ping(rider, 28.72, ts=int(clock.now().timestamp()))
    sample = await location_store.position(state.redis, UUID(rider["id"]), clock.now(), 60)
    assert sample.point.lat == 28.72


async def test_device_timestamp_units(state, clock, cohort, ping):
    rider = cohort["riders"][0]
    now = int(clock.now().timestamp())
    for lat, ts in (
        (28.62, now - 3),
        (28.63, (now - 2) * 1000),
        (28.64, now - 1 + 0.5),
        (28.65, now * 1000 - 200),
    ):
        assert (await ping(rider, lat, ts=ts)).status_code == 200
        sample = await location_store.position(state.redis, UUID(rider["id"]), clock.now(), 60)
        assert sample.point.lat == lat
    for ts in (True, "5", -1, -0.1):
        assert (await ping(rider, ts=ts)).status_code == 422
