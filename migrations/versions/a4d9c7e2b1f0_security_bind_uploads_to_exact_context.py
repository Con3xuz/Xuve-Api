"""security: bind uploads to exact service/order context

Revision ID: a4d9c7e2b1f0
Revises: f3a7b2c1d4e5
Create Date: 2026-04-22 00:00:00.000000

Adds optional service_id/order_id references to user_uploads so access control
can validate the exact resource context associated with each uploaded file.
"""

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "a4d9c7e2b1f0"
down_revision: Union[str, Sequence[str], None] = "f3a7b2c1d4e5"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column(
        "user_uploads",
        sa.Column("service_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.add_column(
        "user_uploads",
        sa.Column("order_id", postgresql.UUID(as_uuid=True), nullable=True),
    )
    op.create_foreign_key(
        "fk_user_uploads_service_id_services",
        "user_uploads",
        "services",
        ["service_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_foreign_key(
        "fk_user_uploads_order_id_orders",
        "user_uploads",
        "orders",
        ["order_id"],
        ["id"],
        ondelete="SET NULL",
    )
    op.create_index("ix_user_uploads_service_id", "user_uploads", ["service_id"])
    op.create_index("ix_user_uploads_order_id", "user_uploads", ["order_id"])


def downgrade() -> None:
    op.drop_index("ix_user_uploads_order_id", table_name="user_uploads")
    op.drop_index("ix_user_uploads_service_id", table_name="user_uploads")
    op.drop_constraint(
        "fk_user_uploads_order_id_orders",
        "user_uploads",
        type_="foreignkey",
    )
    op.drop_constraint(
        "fk_user_uploads_service_id_services",
        "user_uploads",
        type_="foreignkey",
    )
    op.drop_column("user_uploads", "order_id")
    op.drop_column("user_uploads", "service_id")
