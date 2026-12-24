"""payments"""

# ADDED: Alembic revision 0005.
import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "webhook_events",
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("signature_hash", sa.String(), nullable=False),
        sa.Column("type", sa.String(), nullable=False),
        sa.Column("payload", JSONB(), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.ForeignKeyConstraint(["order_id"], ["orders.id"], initially="DEFERRED", deferrable=True),
        sa.PrimaryKeyConstraint("event_id"),
        sa.UniqueConstraint("signature_hash"),
    )
    op.create_index(
        op.f("ix_webhook_events_order_id"), "webhook_events", ["order_id"], unique=False
    )
    op.create_table(
        "mock_refunds",
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("amount >= 0", name="valid_refund"),
        sa.ForeignKeyConstraint(
            ["event_id"],
            ["webhook_events.event_id"],
        ),
        sa.PrimaryKeyConstraint("event_id"),
    )
    op.create_index(
        op.f("ix_mock_refunds_completed_at"), "mock_refunds", ["completed_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_mock_refunds_completed_at"), table_name="mock_refunds")
    op.drop_table("mock_refunds")
    op.drop_index(op.f("ix_webhook_events_order_id"), table_name="webhook_events")
    op.drop_table("webhook_events")
