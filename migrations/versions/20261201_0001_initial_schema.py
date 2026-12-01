"""Initial schema: tables, TimescaleDB hypertable and the append-only audit log.

Revision ID: 0001
Revises:
Create Date: 2026-12-01

Data lifecycle policies (compression, retention) are deliberately not part of
the schema; ``pressline.persistence.policies.apply_data_policies`` manages them
per environment.

Enum columns are ``varchar`` with a ``CHECK`` constraint. The allowed values are
spelled out here instead of imported from the domain, so that this migration
keeps creating exactly the schema of revision 0001 when the domain evolves.
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

ROLE = ("operator", "qa", "admin")
SOURCE = ("opcua", "csv", "rest")
BATCH_STATE = ("PLANNED", "RUNNING", "COMPLETED", "RELEASED", "REJECTED")
ALARM_CODE = (
    "WEIGHT_OUT_OF_SPEC",
    "FORCE_LIMIT",
    "EJECTION_HIGH",
    "SPC_RULE_1",
    "SPC_RULE_2",
    "SPC_RULE_3",
    "SPC_RULE_5",
    "STATION_DEVIATION",
    "DATA_GAP",
)
SEVERITY = ("LOW", "MEDIUM", "HIGH")
ALARM_STATE = ("OPEN", "ACKNOWLEDGED")
SIGNATURE_MEANING = ("REVIEWED", "RELEASED", "REJECTED")

# audit_log is append-only at the database level. Row triggers reject UPDATE
# and DELETE; TRUNCATE fires no row triggers and needs a statement trigger.
AUDIT_LOG_GUARD = (
    """
    CREATE FUNCTION audit_log_reject_modification() RETURNS trigger
    LANGUAGE plpgsql AS $$
    BEGIN
        RAISE EXCEPTION 'audit_log is append-only: % is not allowed', TG_OP
            USING ERRCODE = 'insufficient_privilege',
                  HINT = 'Audit entries can only be inserted.';
    END;
    $$
    """,
    """
    CREATE TRIGGER audit_log_no_update_or_delete
        BEFORE UPDATE OR DELETE ON audit_log
        FOR EACH ROW EXECUTE FUNCTION audit_log_reject_modification()
    """,
    """
    CREATE TRIGGER audit_log_no_truncate
        BEFORE TRUNCATE ON audit_log
        FOR EACH STATEMENT EXECUTE FUNCTION audit_log_reject_modification()
    """,
)


def _one_of(column: str, values: Sequence[str], *, name: str) -> sa.CheckConstraint:
    allowed = ", ".join(f"'{value}'" for value in values)
    return sa.CheckConstraint(f"{column} IN ({allowed})", name=name)


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS timescaledb")
    op.create_table(
        "machines",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("station_count", sa.Integer(), nullable=False),
        sa.Column("last_revolution_id", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("station_count > 0", name=op.f("ck_machines_station_count_positive")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_machines")),
        sa.UniqueConstraint("code", name=op.f("uq_machines_code")),
    )
    op.create_table(
        "products",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("code", sa.Text(), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("target_weight_mg", sa.Double(), nullable=False),
        sa.Column("weight_lsl_mg", sa.Double(), nullable=False),
        sa.Column("weight_usl_mg", sa.Double(), nullable=False),
        sa.Column("main_force_min_kn", sa.Double(), nullable=False),
        sa.Column("main_force_max_kn", sa.Double(), nullable=False),
        sa.Column("ejection_force_max_n", sa.Double(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "main_force_min_kn < main_force_max_kn", name=op.f("ck_products_force_limits_ordered")
        ),
        sa.CheckConstraint(
            "weight_lsl_mg < weight_usl_mg", name=op.f("ck_products_weight_limits_ordered")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_products")),
        sa.UniqueConstraint("code", name=op.f("uq_products_code")),
    )
    op.create_table(
        "rejected_records",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        _one_of("source", SOURCE, name=op.f("ck_rejected_records_source")),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_rejected_records")),
    )
    op.create_table(
        "users",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("username", sa.Text(), nullable=False),
        sa.Column("full_name", sa.Text(), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        _one_of("role", ROLE, name=op.f("ck_users_role")),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("username", name=op.f("uq_users_username")),
    )
    op.create_table(
        "api_keys",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("name", sa.Text(), nullable=False),
        sa.Column("key_prefix", sa.Text(), nullable=False),
        sa.Column("key_hash", sa.Text(), nullable=False),
        sa.Column("created_by", sa.BigInteger(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_api_keys_created_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_api_keys")),
    )
    op.create_index(op.f("ix_api_keys_key_prefix"), "api_keys", ["key_prefix"], unique=False)
    op.create_table(
        "audit_log",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor_user_id", sa.BigInteger(), nullable=True),
        sa.Column("actor_label", sa.Text(), nullable=False),
        sa.Column("action", sa.Text(), nullable=False),
        sa.Column("entity_type", sa.Text(), nullable=False),
        sa.Column("entity_id", sa.Text(), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("prev_hash", sa.CHAR(length=64), nullable=False),
        sa.Column("hash", sa.CHAR(length=64), nullable=False),
        sa.CheckConstraint("hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_audit_log_hash_is_hex_sha256")),
        sa.CheckConstraint(
            "prev_hash ~ '^[0-9a-f]{64}$'", name=op.f("ck_audit_log_prev_hash_is_hex_sha256")
        ),
        sa.ForeignKeyConstraint(
            ["actor_user_id"], ["users.id"], name=op.f("fk_audit_log_actor_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_audit_log")),
        sa.UniqueConstraint("hash", name=op.f("uq_audit_log_hash")),
    )
    op.create_index(
        "ix_audit_log_entity_type_entity_id_id",
        "audit_log",
        ["entity_type", "entity_id", "id"],
        unique=False,
    )
    for statement in AUDIT_LOG_GUARD:
        op.execute(statement)
    op.create_table(
        "batches",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("batch_number", sa.Text(), nullable=False),
        sa.Column("product_id", sa.BigInteger(), nullable=False),
        sa.Column("machine_id", sa.BigInteger(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        _one_of("state", BATCH_STATE, name=op.f("ck_batches_batch_state")),
        sa.Column("planned_quantity", sa.Integer(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("decided_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.BigInteger(), nullable=False),
        sa.Column("started_by", sa.BigInteger(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "planned_quantity > 0", name=op.f("ck_batches_planned_quantity_positive")
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_batches_created_by_users")
        ),
        sa.ForeignKeyConstraint(
            ["machine_id"], ["machines.id"], name=op.f("fk_batches_machine_id_machines")
        ),
        sa.ForeignKeyConstraint(
            ["product_id"], ["products.id"], name=op.f("fk_batches_product_id_products")
        ),
        sa.ForeignKeyConstraint(
            ["started_by"], ["users.id"], name=op.f("fk_batches_started_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_batches")),
        sa.UniqueConstraint("batch_number", name=op.f("uq_batches_batch_number")),
    )
    op.create_index(
        "uq_batches_one_running_per_machine",
        "batches",
        ["machine_id"],
        unique=True,
        postgresql_where=sa.text("state = 'RUNNING'"),
    )
    op.create_table(
        "alarms",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("batch_id", sa.BigInteger(), nullable=True),
        sa.Column("machine_id", sa.BigInteger(), nullable=False),
        sa.Column("code", sa.String(), nullable=False),
        _one_of("code", ALARM_CODE, name=op.f("ck_alarms_alarm_code")),
        sa.Column("severity", sa.String(), nullable=False),
        _one_of("severity", SEVERITY, name=op.f("ck_alarms_severity")),
        sa.Column("station", sa.Integer(), nullable=True),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column(
            "details",
            postgresql.JSONB(astext_type=sa.Text()),
            server_default=sa.text("'{}'::jsonb"),
            nullable=False,
        ),
        sa.Column("raised_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        _one_of("state", ALARM_STATE, name=op.f("ck_alarms_alarm_state")),
        sa.Column("acknowledged_by", sa.BigInteger(), nullable=True),
        sa.Column("acknowledged_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("ack_comment", sa.Text(), nullable=True),
        sa.CheckConstraint(
            "(state = 'OPEN' AND acknowledged_by IS NULL AND acknowledged_at IS NULL)"
            " OR (state = 'ACKNOWLEDGED' AND acknowledged_by IS NOT NULL"
            " AND acknowledged_at IS NOT NULL AND ack_comment IS NOT NULL)",
            name=op.f("ck_alarms_acknowledgement_consistent"),
        ),
        sa.ForeignKeyConstraint(
            ["acknowledged_by"], ["users.id"], name=op.f("fk_alarms_acknowledged_by_users")
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["batches.id"], name=op.f("fk_alarms_batch_id_batches")
        ),
        sa.ForeignKeyConstraint(
            ["machine_id"], ["machines.id"], name=op.f("fk_alarms_machine_id_machines")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_alarms")),
    )
    op.create_index("ix_alarms_batch_id", "alarms", ["batch_id"], unique=False)
    op.create_index("ix_alarms_machine_id_state", "alarms", ["machine_id", "state"], unique=False)
    op.create_index("ix_alarms_raised_at", "alarms", ["raised_at"], unique=False)
    op.create_table(
        "revolutions",
        sa.Column("machine_id", sa.BigInteger(), nullable=False),
        sa.Column("revolution_id", sa.BigInteger(), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("batch_id", sa.BigInteger(), nullable=True),
        sa.Column("turret_speed_rpm", sa.Double(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        _one_of("source", SOURCE, name=op.f("ck_revolutions_source")),
        sa.Column("station_count", sa.Integer(), nullable=False),
        sa.Column("weight_mean_mg", sa.Double(), nullable=False),
        sa.Column("weight_std_mg", sa.Double(), nullable=False),
        sa.Column("main_force_mean_kn", sa.Double(), nullable=False),
        sa.CheckConstraint("station_count > 0", name=op.f("ck_revolutions_station_count_positive")),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["batches.id"], name=op.f("fk_revolutions_batch_id_batches")
        ),
        sa.ForeignKeyConstraint(
            ["machine_id"], ["machines.id"], name=op.f("fk_revolutions_machine_id_machines")
        ),
        sa.PrimaryKeyConstraint("machine_id", "revolution_id", name=op.f("pk_revolutions")),
    )
    op.create_index(
        "ix_revolutions_batch_id_revolution_id",
        "revolutions",
        ["batch_id", "revolution_id"],
        unique=False,
    )
    op.create_table(
        "signatures",
        sa.Column("id", sa.BigInteger(), sa.Identity(always=False), nullable=False),
        sa.Column("user_id", sa.BigInteger(), nullable=False),
        sa.Column("batch_id", sa.BigInteger(), nullable=False),
        sa.Column("meaning", sa.String(), nullable=False),
        _one_of("meaning", SIGNATURE_MEANING, name=op.f("ck_signatures_signature_meaning")),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("signed_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("audit_log_id", sa.BigInteger(), nullable=False),
        sa.ForeignKeyConstraint(
            ["audit_log_id"], ["audit_log.id"], name=op.f("fk_signatures_audit_log_id_audit_log")
        ),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["batches.id"], name=op.f("fk_signatures_batch_id_batches")
        ),
        sa.ForeignKeyConstraint(
            ["user_id"], ["users.id"], name=op.f("fk_signatures_user_id_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_signatures")),
        sa.UniqueConstraint("audit_log_id", name=op.f("uq_signatures_audit_log_id")),
    )
    op.create_index("ix_signatures_batch_id", "signatures", ["batch_id"], unique=False)
    op.create_table(
        "measurements",
        sa.Column("ts", sa.DateTime(timezone=True), nullable=False),
        sa.Column("machine_id", sa.BigInteger(), nullable=False),
        sa.Column("batch_id", sa.BigInteger(), nullable=True),
        sa.Column("revolution_id", sa.BigInteger(), nullable=False),
        sa.Column("station", sa.Integer(), nullable=False),
        sa.Column("pre_force_kn", sa.Double(), nullable=False),
        sa.Column("main_force_kn", sa.Double(), nullable=False),
        sa.Column("ejection_force_n", sa.Double(), nullable=False),
        sa.Column("weight_mg", sa.Double(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        _one_of("source", SOURCE, name=op.f("ck_measurements_source")),
        sa.ForeignKeyConstraint(
            ["batch_id"], ["batches.id"], name=op.f("fk_measurements_batch_id_batches")
        ),
        sa.ForeignKeyConstraint(
            ["machine_id", "revolution_id"],
            ["revolutions.machine_id", "revolutions.revolution_id"],
            name=op.f("fk_measurements_machine_id_revolution_id_revolutions"),
        ),
    )
    # Hypertable partitioned on ts in 1 day chunks. No default ts index: the
    # unique index and (batch_id, ts) cover every query.
    op.execute(
        "SELECT create_hypertable('measurements', by_range('ts', INTERVAL '1 day'),"
        " create_default_indexes => false)"
    )
    op.create_index("ix_measurements_batch_id_ts", "measurements", ["batch_id", "ts"], unique=False)
    op.create_index(
        "uq_measurements_machine_id_revolution_id_station_ts",
        "measurements",
        ["machine_id", "revolution_id", "station", "ts"],
        unique=True,
    )


def downgrade() -> None:
    op.drop_index("uq_measurements_machine_id_revolution_id_station_ts", table_name="measurements")
    op.drop_index("ix_measurements_batch_id_ts", table_name="measurements")
    op.drop_table("measurements")
    op.drop_index("ix_signatures_batch_id", table_name="signatures")
    op.drop_table("signatures")
    op.drop_index("ix_revolutions_batch_id_revolution_id", table_name="revolutions")
    op.drop_table("revolutions")
    op.drop_index("ix_alarms_raised_at", table_name="alarms")
    op.drop_index("ix_alarms_machine_id_state", table_name="alarms")
    op.drop_index("ix_alarms_batch_id", table_name="alarms")
    op.drop_table("alarms")
    op.drop_index(
        "uq_batches_one_running_per_machine",
        table_name="batches",
        postgresql_where=sa.text("state = 'RUNNING'"),
    )
    op.drop_table("batches")
    op.drop_index("ix_audit_log_entity_type_entity_id_id", table_name="audit_log")
    op.drop_table("audit_log")  # drops its triggers too
    op.execute("DROP FUNCTION audit_log_reject_modification()")
    op.drop_index(op.f("ix_api_keys_key_prefix"), table_name="api_keys")
    op.drop_table("api_keys")
    op.drop_table("users")
    op.drop_table("rejected_records")
    op.drop_table("products")
    op.drop_table("machines")
    # The timescaledb extension stays: it is database infrastructure that other
    # objects may use, and re-creating it in a live session is not supported.
