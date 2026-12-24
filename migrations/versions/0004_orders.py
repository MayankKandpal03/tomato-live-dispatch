"""orders"""

# ADDED: Alembic revision 0004.
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "orders",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("customer_id", sa.Uuid(), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column("rider_id", sa.Uuid(), nullable=True),
        sa.Column(
            "status",
            sa.Enum(
                "PLACED",
                "ACCEPTED",
                "READY",
                "PICKED_UP",
                "DELIVERED",
                "CANCELLED",
                name="status",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column(
            "payment_status",
            sa.Enum(
                "PENDING",
                "PAID",
                "REFUND_PENDING",
                "REFUNDED",
                name="paymentstatus",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("items", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("subtotal", sa.BigInteger(), nullable=False),
        sa.Column("delivery_fee", sa.BigInteger(), nullable=False),
        sa.Column("waived_amount", sa.BigInteger(), nullable=False),
        sa.Column("total", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(), server_default="INR", nullable=False),
        sa.Column("distance_m", sa.Integer(), nullable=False),
        sa.Column("plan", sa.String(), nullable=False),
        sa.Column("pricing_version", sa.Integer(), nullable=False),
        sa.Column("pickup_lat", sa.Double(), nullable=False),
        sa.Column("pickup_lng", sa.Double(), nullable=False),
        sa.Column("drop_lat", sa.Double(), nullable=False),
        sa.Column("drop_lng", sa.Double(), nullable=False),
        sa.Column("note", sa.String(), nullable=True),
        sa.Column("address", sa.String(), nullable=True),
        sa.Column("prep_minutes", sa.Integer(), nullable=False),
        sa.Column("version", sa.Integer(), server_default="1", nullable=False),
        sa.Column("dispatch_attempts", sa.Integer(), server_default="0", nullable=False),
        sa.Column("next_dispatch_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("promised_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("paid_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("accepted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ready_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("assigned_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("picked_up_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("cancelled_by", sa.String(), nullable=True),
        sa.Column("cancel_reason", sa.String(), nullable=True),
        sa.Column("cancellation_version", sa.Integer(), nullable=True),
        sa.Column("cancellation_fee", sa.BigInteger(), nullable=True),
        sa.Column("refundable_amount", sa.BigInteger(), nullable=True),
        sa.Column("batched_with", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "subtotal >= 0 AND delivery_fee >= 0 AND waived_amount >= 0 AND "
            "distance_m >= 0 AND total = subtotal + delivery_fee",
            name="order_bill",
        ),
        sa.ForeignKeyConstraint(
            ["customer_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
        ),
        sa.ForeignKeyConstraint(
            ["rider_id"],
            ["riders.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("customer_orders", "orders", ["customer_id", "created_at", "id"], unique=False)
    op.create_index(
        "due_dispatch",
        "orders",
        ["next_dispatch_at"],
        unique=False,
        postgresql_where=sa.text("status='READY' AND rider_id IS NULL"),
    )
    op.create_index("kitchen_orders", "orders", ["restaurant_id", "status"], unique=False)
    op.create_index(
        "rider_orders",
        "orders",
        ["rider_id"],
        unique=False,
        postgresql_where=sa.text("status IN ('READY','PICKED_UP')"),
    )
    op.create_table(
        "idempotency_keys",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("request_hash", sa.String(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=True),
        sa.Column("response", postgresql.JSONB(astext_type=sa.Text()), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("user_id", "key"),
    )
    op.create_index(
        op.f("ix_idempotency_keys_expires_at"), "idempotency_keys", ["expires_at"], unique=False
    )
    op.create_table(
        "order_events",
        sa.Column("id", sa.BigInteger(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("actor_id", sa.Uuid(), nullable=True),
        sa.Column("actor_role", sa.String(), nullable=False),
        sa.Column("data", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("event_order", "order_events", ["order_id", "id"], unique=False)
    op.create_index(
        "event_unpublished",
        "order_events",
        ["id"],
        unique=False,
        postgresql_where=sa.text("published_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index(
        "event_unpublished",
        table_name="order_events",
        postgresql_where=sa.text("published_at IS NULL"),
    )
    op.drop_index("event_order", table_name="order_events")
    op.drop_table("order_events")
    op.drop_index(op.f("ix_idempotency_keys_expires_at"), table_name="idempotency_keys")
    op.drop_table("idempotency_keys")
    op.drop_index(
        "rider_orders",
        table_name="orders",
        postgresql_where=sa.text("status IN ('READY','PICKED_UP')"),
    )
    op.drop_index("kitchen_orders", table_name="orders")
    op.drop_index(
        "due_dispatch",
        table_name="orders",
        postgresql_where=sa.text("status='READY' AND rider_id IS NULL"),
    )
    op.drop_index("customer_orders", table_name="orders")
    op.drop_table("orders")
