"""offers"""

# ADDED: Alembic revision 0006.
import sqlalchemy as sa
from alembic import op

revision = "0006"
down_revision = "0005"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "offers",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("rider_id", sa.Uuid(), nullable=False),
        sa.Column(
            "status",
            sa.Enum(
                "PENDING",
                "ACCEPTED",
                "DECLINED",
                "EXPIRED",
                "CANCELLED",
                "REPLACED",
                name="offerstatus",
                native_enum=False,
                create_constraint=True,
            ),
            nullable=False,
        ),
        sa.Column("attempt", sa.Integer(), nullable=False),
        sa.Column("distance_m", sa.Double(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("responded_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
        ),
        sa.ForeignKeyConstraint(
            ["rider_id"],
            ["riders.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "one_accepted",
        "offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status='ACCEPTED'"),
    )
    op.create_index(
        "one_pending",
        "offers",
        ["order_id"],
        unique=True,
        postgresql_where=sa.text("status='PENDING'"),
    )
    op.create_index(
        "pending_by_rider",
        "offers",
        ["rider_id"],
        unique=False,
        postgresql_where=sa.text("status='PENDING'"),
    )
    op.create_index(
        "pending_expiry",
        "offers",
        ["expires_at"],
        unique=False,
        postgresql_where=sa.text("status='PENDING'"),
    )
    op.create_index(
        "recent_attempt", "offers", ["order_id", "rider_id", "responded_at"], unique=False
    )


def downgrade() -> None:
    op.drop_index("recent_attempt", table_name="offers")
    op.drop_index(
        "pending_expiry", table_name="offers", postgresql_where=sa.text("status='PENDING'")
    )
    op.drop_index(
        "pending_by_rider", table_name="offers", postgresql_where=sa.text("status='PENDING'")
    )
    op.drop_index("one_pending", table_name="offers", postgresql_where=sa.text("status='PENDING'"))
    op.drop_index(
        "one_accepted", table_name="offers", postgresql_where=sa.text("status='ACCEPTED'")
    )
    op.drop_table("offers")
