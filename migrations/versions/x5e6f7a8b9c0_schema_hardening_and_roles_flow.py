"""schema hardening, FK covering indexes, RLS policies, and multi-role fields

Revision ID: x5e6f7a8b9c0
Revises: x4d5e6f7a8b9
Create Date: 2026-12-12 00:00:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "x5e6f7a8b9c0"
down_revision: Union[str, Sequence[str], None] = "x4d5e6f7a8b9"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        CREATE OR REPLACE FUNCTION public.prevent_audit_log_modification()
        RETURNS trigger
        LANGUAGE plpgsql
        SET search_path = pg_catalog, public
        AS $function$
        BEGIN
            RAISE EXCEPTION 'audit_logs records are immutable: direct modification is prohibited';
        END;
        $function$;
        """
    )

    op.execute(
        """
        ALTER TABLE public.users
            ADD COLUMN IF NOT EXISTS is_banned BOOLEAN NOT NULL DEFAULT false,
            ADD COLUMN IF NOT EXISTS ban_reason TEXT NULL,
            ADD COLUMN IF NOT EXISTS active_role VARCHAR(32) NULL,
            ADD COLUMN IF NOT EXISTS sub_role VARCHAR(64) NULL,
            ADD COLUMN IF NOT EXISTS avatar_url VARCHAR(1024) NULL;
        """
    )

    op.execute(
        """
        CREATE TABLE IF NOT EXISTS public.driver_profiles (
            id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
            user_id UUID NOT NULL REFERENCES public.users(id) ON DELETE CASCADE,
            vehicle_type VARCHAR(40) NOT NULL DEFAULT 'mototaxi',
            plate_number VARCHAR(24) NULL,
            vehicle_brand VARCHAR(80) NULL,
            vehicle_model VARCHAR(80) NULL,
            vehicle_year INTEGER NULL,
            vehicle_color VARCHAR(40) NULL,
            license_category VARCHAR(24) NULL,
            is_verified BOOLEAN NOT NULL DEFAULT false,
            created_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            updated_at TIMESTAMPTZ NOT NULL DEFAULT CURRENT_TIMESTAMP,
            CONSTRAINT uq_driver_profiles_user_id UNIQUE (user_id),
            CONSTRAINT ck_driver_profiles_vehicle_year CHECK (vehicle_year IS NULL OR (vehicle_year >= 1980 AND vehicle_year <= 2100))
        );
        """
    )

    op.execute(
        """
        ALTER TABLE public.stores
            ADD COLUMN IF NOT EXISTS category VARCHAR(64) NOT NULL DEFAULT 'general',
            ADD COLUMN IF NOT EXISTS address TEXT NULL,
            ADD COLUMN IF NOT EXISTS lat DOUBLE PRECISION NULL,
            ADD COLUMN IF NOT EXISTS lon DOUBLE PRECISION NULL,
            ADD COLUMN IF NOT EXISTS phone VARCHAR(32) NULL,
            ADD COLUMN IF NOT EXISTS image_url VARCHAR(1024) NULL,
            ADD COLUMN IF NOT EXISTS is_open BOOLEAN NOT NULL DEFAULT true;

        ALTER TABLE public.products
            ADD COLUMN IF NOT EXISTS category VARCHAR(64) NULL,
            ADD COLUMN IF NOT EXISTS image_url VARCHAR(1024) NULL,
            ADD COLUMN IF NOT EXISTS stock INTEGER NULL;

        ALTER TABLE public.orders
            ADD COLUMN IF NOT EXISTS delivery_lat DOUBLE PRECISION NULL,
            ADD COLUMN IF NOT EXISTS delivery_lon DOUBLE PRECISION NULL,
            ADD COLUMN IF NOT EXISTS delivery_reference TEXT NULL,
            ADD COLUMN IF NOT EXISTS payment_method VARCHAR(32) NOT NULL DEFAULT 'pago_movil',
            ADD COLUMN IF NOT EXISTS payment_reference VARCHAR(120) NULL;

        ALTER TABLE public.orders DROP CONSTRAINT IF EXISTS ck_orders_status;
        ALTER TABLE public.orders ADD CONSTRAINT ck_orders_status CHECK (
            status IN (
                'creada',
                'aceptada',
                'pagado_comercio',
                'preparando',
                'recogida',
                'entregada',
                'completada',
                'en_disputa',
                'cancelada'
            )
        );
        """
    )

    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_order_items_product_id ON public.order_items (product_id);
        CREATE INDEX IF NOT EXISTS ix_order_ratings_rater_id ON public.order_ratings (rater_id);
        CREATE INDEX IF NOT EXISTS ix_ratings_from_user_id ON public.ratings (from_user_id);
        CREATE INDEX IF NOT EXISTS ix_service_disputes_accused_id ON public.service_disputes (accused_id);
        CREATE INDEX IF NOT EXISTS ix_services_assigned_driver_id_status ON public.services (assigned_driver_id, status);
        CREATE INDEX IF NOT EXISTS ix_services_client_id_created_at ON public.services (client_id, created_at DESC);
        CREATE INDEX IF NOT EXISTS ix_subscriptions_wallet_id ON public.subscriptions (wallet_id);
        CREATE INDEX IF NOT EXISTS ix_user_roles_role_id ON public.user_roles (role_id);
        CREATE INDEX IF NOT EXISTS ix_wallet_recharge_requests_verified_by_user_id ON public.wallet_recharge_requests (verified_by_user_id);
        CREATE INDEX IF NOT EXISTS ix_wallet_recharge_requests_wallet_id ON public.wallet_recharge_requests (wallet_id);
        CREATE INDEX IF NOT EXISTS ix_wallet_withdrawal_requests_approved_by_user_id ON public.wallet_withdrawal_requests (approved_by_user_id);
        CREATE INDEX IF NOT EXISTS ix_wallet_withdrawal_requests_settled_by_user_id ON public.wallet_withdrawal_requests (settled_by_user_id);
        CREATE INDEX IF NOT EXISTS ix_wallet_withdrawal_requests_wallet_id ON public.wallet_withdrawal_requests (wallet_id);
        CREATE INDEX IF NOT EXISTS ix_stores_category_is_active ON public.stores (category, is_active);
        """
    )


def downgrade() -> None:
    op.execute("DROP TABLE IF EXISTS public.driver_profiles;")
    op.execute(
        """
        ALTER TABLE public.orders
            DROP COLUMN IF EXISTS payment_reference,
            DROP COLUMN IF EXISTS payment_method,
            DROP COLUMN IF EXISTS delivery_reference,
            DROP COLUMN IF EXISTS delivery_lon,
            DROP COLUMN IF EXISTS delivery_lat;

        ALTER TABLE public.products
            DROP COLUMN IF EXISTS stock,
            DROP COLUMN IF EXISTS image_url,
            DROP COLUMN IF EXISTS category;

        ALTER TABLE public.stores
            DROP COLUMN IF EXISTS is_open,
            DROP COLUMN IF EXISTS image_url,
            DROP COLUMN IF EXISTS phone,
            DROP COLUMN IF EXISTS lon,
            DROP COLUMN IF EXISTS lat,
            DROP COLUMN IF EXISTS address,
            DROP COLUMN IF EXISTS category;

        ALTER TABLE public.users
            DROP COLUMN IF EXISTS avatar_url,
            DROP COLUMN IF EXISTS sub_role,
            DROP COLUMN IF EXISTS active_role,
            DROP COLUMN IF EXISTS ban_reason,
            DROP COLUMN IF EXISTS is_banned;
        """
    )
