# ADDED: One PostgreSQL snapshot compares the counters and their source rows.
from uuid import UUID

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.dispatch.models import Offer
from app.modules.orders.models import Order


async def invariants(db: AsyncSession) -> dict[str, int]:
    query = text("""
        WITH open_orders AS (
          SELECT rider_id, count(*) AS n,sum(load_g) AS weight FROM orders
          WHERE rider_id IS NOT NULL AND status IN ('PLACED','ACCEPTED','READY','PICKED_UP')
          GROUP BY rider_id
        ), pending AS (
          SELECT f.rider_id,count(*) AS n,sum(a.load_g) AS weight FROM offers f
          JOIN orders a ON f.order_id=a.id
          WHERE f.status='PENDING' GROUP BY f.rider_id
        )
        SELECT
          count(*) FILTER (WHERE active_orders <> coalesce(o.n,0)) AS active_mismatch,
          count(*) FILTER (WHERE reserved_slots <> coalesce(p.n,0)) AS reserved_mismatch,
          count(*) FILTER (WHERE active_orders + reserved_slots > capacity
             OR r.load_g > r.max_load_g
             OR r.load_g <> coalesce(o.weight,0)+coalesce(p.weight,0)) AS over_capacity,
          (SELECT count(*) FROM orders a LEFT JOIN offers f
           ON f.order_id=a.id AND f.status='ACCEPTED'
           WHERE a.rider_id IS DISTINCT FROM f.rider_id) AS assignment_mismatch,
          (SELECT count(*) FROM (SELECT order_id FROM offers
            WHERE status IN ('PENDING','ACCEPTED') GROUP BY order_id HAVING count(*)>1
          ) dup) AS duplicate_orders
        FROM riders r LEFT JOIN open_orders o ON r.id=o.rider_id
        LEFT JOIN pending p ON r.id=p.rider_id
    """)
    counts = dict((await db.execute(query)).mappings().one())
    return {**counts, "violations": sum(counts.values())}


# ADDED: Server-side timing keeps polling and client clock skew out of dispatch latency.
async def timings(db: AsyncSession, ids: list[UUID]) -> list[dict[str, object]]:
    rows = await db.execute(
        select(
            Order.id,
            Order.ready_at,
            Offer.created_at,
            Offer.responded_at,
            Offer.status,
            Offer.rider_id,
        )
        .join(Offer, Offer.order_id == Order.id)
        .where(Order.id.in_(ids))
        .order_by(Offer.created_at)
    )
    return [
        dict(
            order_id=uid,
            ready_at=ready,
            offered_at=created,
            responded_at=responded,
            status=status,
            rider_id=rider,
        )
        for uid, ready, created, responded, status, rider in rows
    ]
