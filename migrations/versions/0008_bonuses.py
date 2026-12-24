"""bonuses"""

# ADDED: Alembic revision 0008.
import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "reviews",
        sa.Column("order_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("target_id", sa.Uuid(), nullable=False),
        sa.Column("author_id", sa.Uuid(), nullable=False),
        sa.Column("stars", sa.Integer(), nullable=False),
        sa.Column("comment", sa.String(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("kind IN ('restaurant','rider')", name="valid_kind"),
        sa.CheckConstraint("stars BETWEEN 1 AND 5", name="valid_stars"),
        sa.ForeignKeyConstraint(
            ["author_id"],
            ["users.id"],
        ),
        sa.ForeignKeyConstraint(
            ["order_id"],
            ["orders.id"],
        ),
        sa.ForeignKeyConstraint(
            ["target_id"],
            ["users.id"],
        ),
        sa.PrimaryKeyConstraint("order_id", "kind"),
    )
    op.create_index("target_rating", "reviews", ["kind", "target_id"], unique=False)
    op.add_column("offers", sa.Column("partner_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("offer_partner", "offers", "orders", ["partner_id"], ["id"])
    op.add_column(
        "orders", sa.Column("batch_last", sa.Boolean(), server_default="false", nullable=False)
    )


def downgrade() -> None:
    op.drop_column("orders", "batch_last")
    op.drop_constraint("offer_partner", "offers", type_="foreignkey")
    op.drop_column("offers", "partner_id")
    op.drop_index("target_rating", table_name="reviews")
    op.drop_table("reviews")
