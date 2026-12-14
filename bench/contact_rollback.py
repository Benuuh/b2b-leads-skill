"""Exercise both real bundles in temporary directories and compare legacy XLSX cells."""
from hashlib import sha256
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def export_digest(bundle, fixture):
    sys.path[:0] = [str(bundle/'backend'),str(fixture/'backend/tests')]
    from test_delivery import company, NOW
    from app.delivery.exporting import build_export
    from openpyxl import load_workbook
    rows = [company('one'),company('two',channel='phone'),company('three',channel='none')]
    book,_,_,manifest = build_export(rows,{'batch_id':'legacy'},language='zh',now=NOW)
    workbook = load_workbook(io.BytesIO(book),read_only=True)
    contents = {sheet.title: list(sheet.values) for sheet in workbook}
    workbook.close()
    assert manifest['row_counts']['companies'] and manifest['row_counts']['contacts']
    print(sha256(json.dumps(contents,sort_keys=True).encode()).hexdigest())


def exercise(baseline):
    sys.path.insert(0,str(ROOT/'scripts'))
    import skill_release
    env = dict(os.environ, PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1')
    for key in ('SCA_PROJECT_ROOT','DATABASE_URL','SCA_DATABASE_URL','SCA_ARTIFACT_ROOT'):
        env.pop(key,None)
    with tempfile.TemporaryDirectory(prefix='contact-rollback-') as folder:
        project = Path(folder)/'project'
        dest = Path(folder)/'installed'
        summary=[]
        for source in (baseline, ROOT, None):
            if source:
                for name,content in skill_release.source_files(source).items():
                    path=project/name
                    path.parent.mkdir(parents=True,exist_ok=True)
                    path.write_bytes(content)
            skill_release.install(project,dest, None if source else summary[0]['release'])
            marker=json.loads((dest/'project.json').read_text(encoding='utf8'))
            bundle=Path(marker['release_root'])
            manifest=skill_release.verify_bundle(bundle,marker['release_id'])
            assert not any(p.startswith(('data/','.tmp/','.env')) for p in manifest['files'])
            def command(*args):
                return subprocess.run([sys.executable,'-B',*args],capture_output=True,env=env,
                                      check=True,encoding='utf8',timeout=40).stdout
            caps=json.loads(command(dest/'scripts/control.py','capabilities'))
            assert ('contact_enrich' in caps) == (source==ROOT)
            fingerprint=command(__file__,'--export',bundle,baseline).strip()
            summary.append(dict(version=caps['core_version'],release=marker['release_id'],
                                legacy_cells_sha256=fingerprint,files=len(manifest['files'])))
        assert summary[0]==summary[2] and summary[0]['version']=='2.9.2' and summary[1]['version']=='2.10.0'
        assert len({v['legacy_cells_sha256'] for v in summary})==1
        print(json.dumps(summary))


if __name__=='__main__':
    if sys.argv[1]=='--export':
        export_digest(Path(sys.argv[2]),Path(sys.argv[3]))
    else:
        exercise(Path(sys.argv[1]).resolve())
