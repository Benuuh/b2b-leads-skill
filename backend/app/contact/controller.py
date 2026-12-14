"""Contact-only lifecycle under the Skill's managed artifact root.

Advisory locks serialize writers across controller processes. No research Run,
Job or Company is created, migrated, requalified or sent through retention.
"""
from datetime import datetime, timezone
import json
from pathlib import Path
import re
import stat
from time import monotonic

from sqlalchemy import text
from app.config import settings
from app.errors import AppError
from app.persistence import transaction
from app.release import versions
from app.runs._core import _delivery_lock, _suppressions
from . import delivery, engine
from .contract import RULE
from .roster import digest, require, roster

BUNDLE = ('main.jsonl','evidence.jsonl','attempts.jsonl','sources.jsonl','progress.html',
          'followup.jsonl','contacts.xlsx','manifest.json')


def register(commands):
    parser = commands.add_parser('contact-enrich', help='按原始名单补全企业公开联系方式')
    actions = parser.add_subparsers(dest='action', required=True)
    actions.add_parser('list')
    for name in ('create','plan','process','pause','status','export'):
        sub = actions.add_parser(name)
        sub.add_argument('--run', required=True)
        if name == 'create':
            sub.add_argument('--spec-json', type=Path, required=True)
            sub.add_argument('--previous')
        if name == 'process':
            sub.add_argument('--input-json', type=Path)
            sub.add_argument('--reviews-json', type=Path)
            sub.add_argument('--fetch', action='store_true')
            sub.add_argument('--resume', action='store_true')


def root():
    return Path(settings.artifact_root).resolve() / 'contact_enrich'


def folder(run):
    require(re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,79}', run) and not re.fullmatch(
        r'con|nul|aux|prn|com[1-9]|lpt[1-9]',run,re.I), 'INVALID_RUN_ID')
    base = root()
    path = base/run
    require(base.resolve().parent==base.parent and path.resolve().parent==base.resolve(), 'INVALID_RUN_PATH')
    return path


def revoke(directory):
    """Only unlink known artifacts owned by this mode. Keep private checkpoints."""
    require(directory.resolve().parent == directory.parent.resolve(), 'INVALID_RUN_PATH')
    for name in reversed(BUNDLE):
        (directory/name).unlink(missing_ok=True)


def revoke_all():
    if root().is_dir():
        for snapshot in root().glob('*/snapshot.json'):
            path = folder(snapshot.parent.name)
            revoke(path/'export')
            (path/'progress.html').unlink(missing_ok=True)


def load(path):
    require((path/'state.json').is_file(),'RUN_NOT_FOUND')
    state = json.loads((path/'state.json').read_text(encoding='utf-8'))
    snapshot = json.loads((path/'snapshot.json').read_text(encoding='utf-8'))
    require(digest(snapshot)==state['snapshot_hash'] and snapshot['rule_version']==RULE,
            'SNAPSHOT_MISMATCH')
    state['spec'] = snapshot
    require(state['run_id']==path.name, 'RUN_ID_MISMATCH')
    return state


def persist(path, state):
    delivery.write(path/'state.json', delivery.encode({k:v for k,v in state.items() if k!='spec'}))


def dispatch(args, read_json):
    if args.action == 'list':
        return {'runs':[p.parent.name for p in sorted(root().glob('*/state.json'))]}
    path = folder(args.run)
    incoming = roster(read_json(args.spec_json),args.spec_json.parent) if args.action=='create' else None
    with transaction() as session:
        session.execute(text('SELECT pg_advisory_xact_lock(7334004,hashtext(:name))'),
                        {'name':args.run.lower()})
        if incoming is not None and not (path/'state.json').exists():
            previous = load(folder(args.previous))['spec'] if args.previous else None
            state = engine.start(args.run, incoming, previous)
            state['created_with'] = versions()
            path.mkdir(parents=True,exist_ok=True)
            snapshot = path/'snapshot.json'
            if snapshot.exists():
                require(json.loads(snapshot.read_text(encoding='utf-8'))==incoming,'SNAPSHOT_MISMATCH')
            else:
                delivery.write(snapshot, delivery.encode(incoming))
                snapshot.chmod(stat.S_IREAD | stat.S_IRGRP)
            persist(path,state)
        else:
            state = load(path)
            if incoming is not None:
                require(digest(incoming)==state['snapshot_hash'],'NEW_SNAPSHOT_REQUIRED')
        rules = _suppressions(session)
        now = datetime.now(timezone.utc)
        if args.action == 'pause':
            state['paused'] = True
            persist(path,state)
        if args.action == 'process':
            payload = read_json(args.input_json) if args.input_json else {}
            if args.resume:
                state['paused'] = False
            last = monotonic()

            def checkpoint():
                nonlocal last
                persist(path,state)
                if monotonic()-last >= 5:
                    info, _ = delivery.status(state,rules,datetime.now(timezone.utc))
                    delivery.progress(path/'progress.html',info)
                    last = monotonic()

            if payload:
                engine.process(state,payload,rules,now,allow_fetch=args.fetch,save=checkpoint)
            require(not state['paused'],'RUN_PAUSED')
            if args.reviews_json:
                engine.review(state,read_json(args.reviews_json)['reviews'],rules,datetime.now(timezone.utc))
            persist(path,state)
        _delivery_lock(session)
        rules = _suppressions(session)
        now = datetime.now(timezone.utc)
        try:
            summary, _ = delivery.status(state,rules,now)
            if args.action == 'plan':
                summary['work'] = engine.plan(state,rules,now)
            if args.action in ('export','process','pause'):
                output = path/'export'
                revoke(output)
                delivery.export(state,rules,now,output)
                summary['directory'] = str(output)
        except AppError as exc:
            revoke(path/'export')
            delivery.write(path/'qa-failed.json',delivery.encode(exc.body()))
            raise
        (path/'qa-failed.json').unlink(missing_ok=True)
        delivery.progress(path/'progress.html',summary)
        summary.update(progress=str(path/'progress.html'),difference=state['difference'],
                       snapshot_hash=state['snapshot_hash'])
        return summary
