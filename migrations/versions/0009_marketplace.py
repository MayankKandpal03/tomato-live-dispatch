"""marketplace"""

# ADDED: Alembic revision 0009.
import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "dishes",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("restaurant_id", sa.Uuid(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("name_key", sa.String(), nullable=False),
        sa.Column("description", sa.String(), nullable=False),
        sa.Column("daily_quantity", sa.Integer(), nullable=False),
        sa.Column("portion_size", sa.Double(), nullable=False),
        sa.Column("unit", sa.String(), nullable=False),
        sa.Column("grams_per_piece", sa.Integer(), nullable=True),
        sa.Column("portion_g", sa.Integer(), nullable=False),
        sa.Column("price", sa.Integer(), nullable=False),
        sa.Column("available", sa.Boolean(), nullable=False),
        sa.Column("stock_day", sa.Date(), nullable=False),
        sa.Column("sold", sa.Integer(), server_default="0", nullable=False),
        sa.Column("held", sa.Integer(), server_default="0", nullable=False),
        sa.CheckConstraint("price > 0 AND portion_g > 0", name="dish_positive"),
        sa.CheckConstraint(
            "sold >= 0 AND held >= 0 AND sold + held <= daily_quantity", name="dish_stock"
        ),
        sa.ForeignKeyConstraint(
            ["restaurant_id"],
            ["restaurants.id"],
        ),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("restaurant_id", "name_key", name="distinct_dish"),
    )
    op.add_column(
        "activations", sa.Column("price", sa.Integer(), server_default="0", nullable=False)
    )
    op.add_column("orders", sa.Column("sandbox_id", sa.Uuid(), nullable=True))
    op.add_column("orders", sa.Column("load_g", sa.Integer(), server_default="0", nullable=False))
    op.add_column("orders", sa.Column("pickup_address", sa.String(), nullable=True))
    op.add_column("restaurants", sa.Column("owner_name", sa.String(), nullable=True))
    op.add_column("restaurants", sa.Column("description", sa.String(), nullable=True))
    op.add_column("restaurants", sa.Column("cuisine", sa.String(), nullable=True))
    op.add_column("restaurants", sa.Column("opens_at", sa.String(), nullable=True))
    op.add_column("restaurants", sa.Column("closes_at", sa.String(), nullable=True))
    op.add_column("riders", sa.Column("sandbox_id", sa.Uuid(), nullable=True))
    op.add_column(
        "riders", sa.Column("max_load_g", sa.Integer(), server_default="15000", nullable=False)
    )
    op.add_column("riders", sa.Column("load_g", sa.Integer(), server_default="0", nullable=False))
    op.add_column("users", sa.Column("phone", sa.String(), nullable=True))
    op.add_column("users", sa.Column("age", sa.Integer(), nullable=True))
    op.add_column("users", sa.Column("address", sa.String(), nullable=True))
    op.add_column("users", sa.Column("vehicle", sa.String(), nullable=True))
    op.add_column("users", sa.Column("sandbox_id", sa.Uuid(), nullable=True))

    op.execute(
        "UPDATE users SET sandbox_id='00000000-0000-0000-0000-000000000000' WHERE email IS NULL"
    )
    op.execute("UPDATE riders SET sandbox_id=u.sandbox_id FROM users u WHERE riders.id=u.id")
    op.execute(
        "UPDATE orders SET sandbox_id=u.sandbox_id FROM users u WHERE orders.customer_id=u.id"
    )
    op.create_check_constraint(
        "rider_weight", "riders", "load_g >= 0 AND load_g <= max_load_g AND max_load_g > 0"
    )
    op.drop_constraint("rider_capacity", "riders", type_="check")
    # Keep existing assignments intact. Block the migration until old oversized trips finish.
    op.execute("UPDATE riders SET capacity=2 WHERE capacity>2")
    op.create_check_constraint("rider_capacity", "riders", "capacity BETWEEN 1 AND 2")
    rebuild_indexes(
        "status IN ('PLACED','ACCEPTED','READY','PICKED_UP') AND rider_id IS NOT NULL",
        "next_dispatch_at IS NOT NULL AND rider_id IS NULL",
    )


def rebuild_indexes(active: str, due: str) -> None:
    op.drop_index("rider_orders", table_name="orders")
    op.drop_index("due_dispatch", table_name="orders")
    op.create_index("rider_orders", "orders", ["rider_id"], postgresql_where=sa.text(active))
    op.create_index("due_dispatch", "orders", ["next_dispatch_at"], postgresql_where=sa.text(due))


def downgrade() -> None:
    rebuild_indexes("status IN ('READY','PICKED_UP')", "status='READY' AND rider_id IS NULL")
    op.drop_constraint("rider_weight", "riders", type_="check")
    op.drop_constraint("rider_capacity", "riders", type_="check")
    op.create_check_constraint("rider_capacity", "riders", "capacity BETWEEN 1 AND 5")
    op.drop_column("users", "sandbox_id")
    op.drop_column("users", "vehicle")
    op.drop_column("users", "address")
    op.drop_column("users", "age")
    op.drop_column("users", "phone")
    op.drop_column("riders", "load_g")
    op.drop_column("riders", "max_load_g")
    op.drop_column("riders", "sandbox_id")
    op.drop_column("restaurants", "closes_at")
    op.drop_column("restaurants", "opens_at")
    op.drop_column("restaurants", "cuisine")
    op.drop_column("restaurants", "description")
    op.drop_column("restaurants", "owner_name")
    op.drop_column("orders", "pickup_address")
    op.drop_column("orders", "load_g")
    op.drop_column("orders", "sandbox_id")
    op.drop_column("activations", "price")
    op.drop_table("dishes")
