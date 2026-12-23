"""PostgreSQL and artifact boundaries for the single-user Skill core."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import uuid

from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.orm import sessionmaker
from app.config import settings
from app.errors import AppError

_engine = None
_factory = None
SCHEMA_REVISION = 'skill_v2_005'
KNOWN_REVISIONS = ('skill_v2_001', 'skill_v2_002', 'skill_v2_003', 'skill_v2_004', 'skill_v2_005')

# skill_v2_003：数据源适配器的未核实候选池与原始记录信封（spec 2.6 §3.1）。
# skill_v2_004：共享目录页面预算账本。不包含 discovery (run_id, source, source_ref) 唯一约束。
DISCOVERY_TABLES = ('prospect_source_candidates', 'prospect_source_envelopes')
PAGE_BUDGET_TABLES = ('skill_page_reservations',)
# skill_v2_005: multisource record kinds (source records / stats / events / links)
MULTISOURCE_TABLES = ('prospect_market_stats', 'prospect_source_events',
                      'prospect_company_source_links')
MULTISOURCE_COLUMNS = (
    ('record_kind', "varchar(20) NOT NULL DEFAULT 'entity'"),
    ('role', 'varchar(80)'),
    ('region', 'varchar(255)'),
    ('identity_key', 'varchar(128)'),
    ('source_url', 'text'),
    ('collected_at', 'timestamp with time zone'),
    ('dataset_version', 'varchar(120)'),
    ('query_hash', 'varchar(64)'),
    ('fields_json', "jsonb NOT NULL DEFAULT '{}'::jsonb"),
)


def _ensure_multisource_schema(connection):
    """Additive upgrade from 004 to 005 without discarding legacy evidence.

    The uniqueness constraint is what the 2.6 discovery code asked for in a
    comment but never enforced. If a legacy database really contains duplicate
    (run, source, source_ref) rows, stop and report the count: silently deleting
    original evidence is not an acceptable migration.
    """
    from .models import Base
    names = set(inspect(connection).get_table_names())
    missing = [name for name in MULTISOURCE_TABLES if name not in names]
    if missing:
        Base.metadata.create_all(connection, tables=[
            Base.metadata.tables[name] for name in missing])
    columns = {item['name'] for item in inspect(connection).get_columns('prospect_source_candidates')}
    for name, sql_type in MULTISOURCE_COLUMNS:
        if name not in columns:
            connection.execute(text(
                f'ALTER TABLE prospect_source_candidates ADD COLUMN IF NOT EXISTS "{name}" {sql_type}'))
    duplicates = connection.scalar(text(
        'SELECT count(*) FROM (SELECT run_id, source, source_ref '
        'FROM prospect_source_candidates GROUP BY run_id, source, source_ref '
        'HAVING count(*) > 1) AS duplicated'))
    if duplicates:
        raise AppError('MIGRATION_BLOCKED',
                       f'prospect_source_candidates 有 {duplicates} 组重复 (run_id, source, source_ref)；'
                       '原证据仍保留。请先在隔离库核对并合并/改标识，再升级到 skill_v2_005', 409)
    exists = connection.scalar(text(
        "SELECT count(*) FROM pg_constraint WHERE conname = 'uq_prospect_source_candidate_ref'"))
    if not exists:
        connection.execute(text(
            'ALTER TABLE prospect_source_candidates '
            'ADD CONSTRAINT uq_prospect_source_candidate_ref UNIQUE (run_id, source, source_ref)'))


def utcnow():
    return datetime.now(timezone.utc)


def uid(prefix):
    return prefix + '_' + uuid.uuid4().hex


def engine():
    global _engine, _factory
    if _engine is None:
        settings.validate()
        _engine = create_engine(settings.database_url, pool_pre_ping=True, pool_size=5,
            max_overflow=5, connect_args={'connect_timeout': 5,
            'options': '-c lock_timeout=5000 -c statement_timeout=30000'})
        _factory = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def reset_engine():
    global _engine, _factory
    if _engine is not None:
        _engine.dispose()
    _engine = _factory = None


@contextmanager
def transaction():
    engine()
    with _factory() as session:
        with session.begin():
            yield session
        # Filesystem effects follow the successful database commit. A process
        # exit here is safe: the outbox survives for applied maintenance.
        if session.info.get('artifact_deletes_queued'):
            drain_pending_deletes()


def initialize():
    """Prepare the isolated Skill schema; upgrade only its known v2 baseline."""
    from .models import Base
    with engine().begin() as connection:
        connection.execute(text('SELECT pg_advisory_xact_lock(7334002)'))
        names = set(inspect(connection).get_table_names())
        if names:
            if 'alembic_version' not in names:
                raise AppError('LEGACY_DATABASE', '数据库已有旧表；请配置独立的 SCA_DATABASE_URL', 409)
            revision = connection.scalar(text('SELECT version_num FROM alembic_version'))
            if revision not in KNOWN_REVISIONS or \
                    names - set(Base.metadata.tables) - {'alembic_version'}:
                raise AppError('LEGACY_DATABASE', '数据库不是 Skill v2 基线；不会覆盖旧数据库', 409)
            operational = {'skill_host_limits', 'skill_pending_artifact_deletes', 'skill_robots_cache'}
            # Additive tables may be absent on the revision that predates them.
            # Core tables, including skill_maintenance, stay required.
            optional = set()
            if revision == 'skill_v2_001':
                optional |= operational | set(DISCOVERY_TABLES) | set(PAGE_BUDGET_TABLES)
            elif revision == 'skill_v2_002':
                optional |= set(DISCOVERY_TABLES) | set(PAGE_BUDGET_TABLES)
            elif revision == 'skill_v2_003':
                optional |= set(PAGE_BUDGET_TABLES)
            if revision != SCHEMA_REVISION:
                optional |= set(MULTISOURCE_TABLES)
            if set(Base.metadata.tables) - optional - names:
                raise AppError('SCHEMA_INCOMPLETE', 'Skill v2 数据库缺表，请恢复备份或检查迁移', 409)
            if revision == 'skill_v2_001':
                from .schema import add_operational_tables
                add_operational_tables(connection)
                revision = 'skill_v2_002'
                names = set(inspect(connection).get_table_names())
            if set(DISCOVERY_TABLES) - names:
                Base.metadata.create_all(connection, tables=[
                    Base.metadata.tables[name] for name in DISCOVERY_TABLES
                    if name not in names])
                names = set(inspect(connection).get_table_names())
            if set(PAGE_BUDGET_TABLES) - names:
                Base.metadata.create_all(connection, tables=[
                    Base.metadata.tables[name] for name in PAGE_BUDGET_TABLES
                    if name not in names])
            if 'report_hash' not in {column['name'] for column in inspect(connection).get_columns('skill_exports')}:
                raise AppError('SCHEMA_INCOMPLETE', 'Skill v2 数据库缺少报告校验列，请恢复备份或检查迁移', 409)
            if revision != SCHEMA_REVISION:
                _ensure_multisource_schema(connection)
            if revision != SCHEMA_REVISION:
                connection.execute(text('UPDATE alembic_version SET version_num = :revision'), {'revision': SCHEMA_REVISION})
        else:
            Base.metadata.create_all(connection)
            connection.execute(text('CREATE TABLE alembic_version (version_num varchar(32) PRIMARY KEY)'))
            connection.execute(text('INSERT INTO alembic_version VALUES (:revision)'), {'revision': SCHEMA_REVISION})
    return {'schema_revision': SCHEMA_REVISION}


def put(data, suffix='bin'):
    root = Path(settings.artifact_root).resolve()
    root.mkdir(parents=True, exist_ok=True)
    key = uid('object') + '.' + suffix
    path = root / key
    temporary = path.with_suffix(path.suffix + '.tmp')
    with temporary.open('xb') as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)
    return key, hashlib.sha256(data).hexdigest()


def artifact_path(key):
    if not key or Path(key).name != key:
        raise ValueError('Invalid opaque artifact key')
    root = Path(settings.artifact_root).resolve()
    path = (root / key).resolve()
    if path.parent != root:
        raise ValueError('Artifact outside configured namespace')
    return path


def unlink(key):
    if key:
        artifact_path(key).unlink(missing_ok=True)


def queue_artifact_delete(session, key):
    """Record deletion intent atomically with the reference revocation."""
    if not key:
        return
    from .models import PendingArtifactDelete
    artifact_path(key)  # Reject unsafe paths before changing durable state.
    session.execute(insert(PendingArtifactDelete).values(artifact_ref=key)
                    .on_conflict_do_nothing(index_elements=['artifact_ref']))
    session.info['artifact_deletes_queued'] = True


def drain_pending_deletes(limit=100):
    """Best-effort bounded outbox drain; committed revocations stay committed."""
    from .models import PendingArtifactDelete, Snapshot, Export
    engine()
    result = {'deleted': 0, 'failed': 0, 'deferred': 0}
    try:
        # Do not use transaction(): draining must never recursively drain.
        with _factory() as session, session.begin():
            # Backup holds this lock through its consistent snapshot and copy.
            session.execute(text('SELECT pg_advisory_xact_lock(7334003)'))
            rows = list(session.scalars(select(PendingArtifactDelete)
                        .order_by(PendingArtifactDelete.requested_at,
                                  PendingArtifactDelete.artifact_ref)
                        .limit(limit).with_for_update(skip_locked=True)))
            for row in rows:
                key = row.artifact_ref
                # A stale intent must never remove a referenced file, even if
                # another writer reused a key or repaired an export meanwhile.
                referenced = session.scalar(select(Snapshot.id).where(Snapshot.artifact_ref == key).limit(1))
                referenced = referenced or session.scalar(select(Export.id).where(
                    (Export.artifact_ref == key) | (Export.report_ref == key)).limit(1))
                if referenced:
                    result['deferred'] += 1
                    continue
                try:
                    unlink(key)
                except (OSError, ValueError) as exc:
                    row.attempts += 1
                    row.last_error = type(exc).__name__
                    row.updated_at = utcnow()
                    result['failed'] += 1
                else:
                    session.delete(row)
                    result['deleted'] += 1
    except Exception:
        # The intent is durable even if the DB becomes unavailable after the
        # originating commit. Retrying unlink is safe after an uncertain commit.
        result['deferred'] += 1
    return result


def observation_sink(event, payload):
    """Independent transactions at the physical HTTP/DNS/MX send boundary."""
    from .models import Observation
    serializable = {key: value.isoformat() if isinstance(value, datetime) else value
                    for key, value in payload.items() if key != 'workspace_id'}
    with transaction() as session:
        if event.endswith('_start') or event == 'start':
            session.add(Observation(id=payload['id'], run_id=payload.get('run_id') or payload.get('batch_id'),
                job_id=payload.get('job_id'), kind=payload.get('kind', 'http'), state='started',
                started_at=payload.get('started_at', utcnow()), data_json=serializable))
        else:
            row = session.get(Observation, payload['id'], with_for_update=True)
            if row and row.state == 'started':
                row.state = payload.get('state', 'completed')
                row.finished_at = payload.get('finished_at', utcnow())
                row.data_json = {**row.data_json, **serializable}
