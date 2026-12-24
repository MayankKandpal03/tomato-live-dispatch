# ADDED: One PostgreSQL snapshot compares the counters and their source rows.
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession


async def invariants(db: AsyncSession) -> dict[str, int]:
    query = text("""
        WITH open_orders AS (
          SELECT rider_id, count(*) AS n FROM orders
          WHERE rider_id IS NOT NULL AND status IN ('READY','PICKED_UP') GROUP BY rider_id
        ), pending AS (
          SELECT rider_id, count(*) AS n FROM offers WHERE status='PENDING' GROUP BY rider_id
        )
        SELECT
          count(*) FILTER (WHERE active_orders <> coalesce(o.n,0)) AS active_mismatch,
          count(*) FILTER (WHERE reserved_slots <> coalesce(p.n,0)) AS reserved_mismatch,
          count(*) FILTER (WHERE active_orders + reserved_slots > capacity) AS over_capacity,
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
