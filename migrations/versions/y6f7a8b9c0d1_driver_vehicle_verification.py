"""driver vehicle verification fields (photo, status, rejection reason, reviewer)

Revision ID: y6f7a8b9c0d1
Revises: x5e6f7a8b9c0
Create Date: 2026-12-22 22:15:00.000000
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "y6f7a8b9c0d1"
down_revision: Union[str, Sequence[str], None] = "x5e6f7a8b9c0"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute(
        """
        ALTER TABLE public.driver_profiles
            ADD COLUMN IF NOT EXISTS vehicle_photo_url VARCHAR(1024) NULL,
            ADD COLUMN IF NOT EXISTS verification_status VARCHAR(24) NOT NULL DEFAULT 'unsubmitted',
            ADD COLUMN IF NOT EXISTS verification_rejection_reason TEXT NULL,
            ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ NULL,
            ADD COLUMN IF NOT EXISTS verified_by UUID NULL REFERENCES public.users(id) ON DELETE SET NULL;
        """
    )

    op.execute(
        """
        DO $$
        BEGIN
            IF NOT EXISTS (
                SELECT 1
                FROM pg_constraint
                WHERE conname = 'ck_driver_profiles_verification_status'
            ) THEN
                ALTER TABLE public.driver_profiles
                    ADD CONSTRAINT ck_driver_profiles_verification_status
                    CHECK (verification_status IN ('unsubmitted', 'pending', 'approved', 'rejected'));
            END IF;
        END $$;
        """
    )

    op.execute(
        """
        UPDATE public.driver_profiles
        SET verification_status = 'approved',
            verified_at = COALESCE(verified_at, updated_at, now())
        WHERE is_verified = true AND verification_status = 'unsubmitted';
        """
    )

    op.execute(
        """
        CREATE INDEX IF NOT EXISTS ix_driver_profiles_verification_status
            ON public.driver_profiles (verification_status);
        """
    )


def downgrade() -> None:
    op.execute("DROP INDEX IF EXISTS public.ix_driver_profiles_verification_status;")
    op.execute(
        """
        ALTER TABLE public.driver_profiles
            DROP CONSTRAINT IF EXISTS ck_driver_profiles_verification_status,
            DROP COLUMN IF EXISTS verified_by,
            DROP COLUMN IF EXISTS verified_at,
            DROP COLUMN IF EXISTS verification_rejection_reason,
            DROP COLUMN IF EXISTS verification_status,
            DROP COLUMN IF EXISTS vehicle_photo_url;
        """
    )
