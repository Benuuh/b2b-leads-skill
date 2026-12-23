"""Multisource discovery: record kinds, market stats, events and company links.

Additive only. Existing discovery evidence is preserved; the new uniqueness
constraint refuses to install if legacy duplicates exist, rather than deleting
any original row.
"""
revision = 'skill_v2_005'
down_revision = 'skill_v2_004'
branch_labels = None
depends_on = None


def upgrade():
    from app.persistence import _ensure_multisource_schema
    from alembic import op
    _ensure_multisource_schema(op.get_bind())


def downgrade():
    raise RuntimeError(
        'Destructive downgrade is disabled; restore an isolated pre-upgrade '
        'backup or keep this additive revision. Old code never reads the new tables.')
