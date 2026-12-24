# ADDED: The interactive mock is separate from the grader's actor flag.
from uuid import uuid4

from conftest import bearer


async def test_web_entry_and_demo_disabled(client, cohort):
    page = await client.get("/")
    assert page.status_code == 200 and "/assets/app.js" in page.text
    assert (await client.get("/assets/ride.svg")).status_code == 200
    assert (await client.get("/demo/")).status_code == 200
    endpoint = f"/api/demo/orders/{uuid4()}/pay"
    assert (await client.post(endpoint, headers=bearer(cohort["customers"][0]))).status_code == 404


async def test_demo_payment_requires_owner(client, state, place, cohort):
    from app.modules.eval import demo

    client._transport.app.include_router(demo.router)
    order = await place()
    owner, other = cohort["customers"]
    path = f"/api/demo/orders/{order['id']}/pay"
    assert (await client.post(path, headers=bearer(other))).status_code == 404
    assert (await client.post(path, headers=bearer(owner))).status_code == 200
    assert (await client.post(path, headers=bearer(owner))).status_code == 409
    current = await client.get("/api/orders/" + order["id"], headers=bearer(owner))
    assert current.json()["payment_status"] == "PAID"
