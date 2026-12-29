"""Datos del comprador para dejar la factura lista, sin emitirla.

Revision ID: 081
Revises: 080
"""

from __future__ import annotations

import sqlalchemy as sa
from alembic import op

revision = "081"
down_revision = "080"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("orders", sa.Column("invoice_requested", sa.Boolean(), nullable=False, server_default=sa.false()))
    op.add_column("orders", sa.Column("invoice_id_type", sa.String(4), nullable=False, server_default=""))
    op.add_column("orders", sa.Column("invoice_number", sa.String(32), nullable=False, server_default=""))
    op.add_column("orders", sa.Column("invoice_name", sa.String(160), nullable=False, server_default=""))
    op.add_column("orders", sa.Column("invoice_email", sa.String(180), nullable=False, server_default=""))
    op.add_column("orders", sa.Column("invoice_done", sa.Boolean(), nullable=False, server_default=sa.false()))


def downgrade() -> None:
    op.drop_column("orders", "invoice_done")
    op.drop_column("orders", "invoice_email")
    op.drop_column("orders", "invoice_name")
    op.drop_column("orders", "invoice_number")
    op.drop_column("orders", "invoice_id_type")
    op.drop_column("orders", "invoice_requested")
