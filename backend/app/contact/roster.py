"""Build the immutable roster before visiting any source."""
import csv
import hashlib
import io
import json
from pathlib import Path

from openpyxl import load_workbook

from app.errors import AppError
from app.schemas import ContactSpec, ContactRow
from app.contact.contract import RULE


def digest(value):
    raw = value if isinstance(value, bytes) else json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode()
    return hashlib.sha256(raw).hexdigest()


def require(condition, code, **details):
    if not condition:
        raise AppError(code, '补全批次校验失败，请根据错误码和位置检查输入', details=details)


def _cell(cell):
    value = cell.value
    if isinstance(value, int) and cell.number_format and not cell.number_format.strip('0'):
        return str(value).zfill(len(cell.number_format))
    return value


def _table(rows):
    header = [str(v or '').strip() for v in next(rows, ())]
    require(header and len(header) == len(set(header)), 'INVALID_HEADER')
    result = []
    for number, row in enumerate(rows, 2):
        require(len(row) <= len(header), 'EXTRA_CELLS', row=number)
        if any(v is not None and v != '' for v in row):
            result.append((number, dict(zip(header, row))))
    return result


def _source(spec, parent):
    if spec.rows is not None:
        return digest(spec.rows), 'rows', list(enumerate(spec.rows, 1))
    path = parent / spec.input_file
    require(path.stat().st_size <= 32 * 1024**2, 'INPUT_TOO_LARGE')
    raw = path.read_bytes()
    suffix = path.suffix.lower()
    if suffix == '.xlsx':
        book = load_workbook(io.BytesIO(raw), read_only=True, data_only=False, keep_links=False)
        try:
            require(not spec.sheet or spec.sheet in book.sheetnames, 'UNKNOWN_SHEET')
            sheet = book[spec.sheet] if spec.sheet else book.active
            rows = _table(([_cell(c) for c in r] for r in sheet))
            return digest(raw), sheet.title, rows
        finally:
            book.close()
    if suffix == '.csv':
        rows = _table(csv.reader(io.StringIO(raw.decode('utf-8-sig'), newline='')))
        return digest(raw), 'csv', rows
    require(suffix == '.json', 'UNSUPPORTED_ROSTER')
    data = json.loads(raw.decode('utf-8-sig'))
    rows = data.get('rows') if isinstance(data, dict) else data
    require(isinstance(rows, list), 'INVALID_ROSTER')
    return digest(raw), 'rows', list(enumerate(rows, 1))


def roster(payload, parent=Path('.')):
    spec = ContactSpec.model_validate(payload)
    sha, sheet, source = _source(spec, parent)
    require(0 < len(source) <= 50000, 'ROSTER_SIZE')
    require(all(isinstance(row, dict) for _, row in source), 'INVALID_ROW')
    headers = set().union(*(row.keys() for _, row in source))
    cols = {key: spec.columns.get(key, key) for key in ContactRow.model_fields
            if key in spec.columns or key in headers}
    require(('company_name' in cols or 'input_id' in cols) and set(cols.values()) <= headers and set(spec.columns) <= set(cols)
            and len(set(cols.values())) == len(cols), 'COLUMN_MAPPING')
    seen, entities, rows, a_ids = {}, {}, [], []
    for number, raw in source:
        item = {k: raw[v] for k, v in cols.items() if raw.get(v) is not None}
        for k in ('input_id', 'phone', 'business_grade'):
            if k in item:
                item[k] = str(item[k])
        for k in ('country_code', 'city'):
            item[k] = item.get(k) or getattr(spec, k)
        if isinstance(item.get('aliases'), str):
            try:
                item['aliases'] = json.loads(item['aliases'])
            except json.JSONDecodeError:
                item['aliases'] = [item['aliases']]
        row = ContactRow.model_validate(item).model_dump(mode='json')
        if not row['input_id'].strip():
            row['input_id'] = ''
        uid = row['input_id'] or 'I' + digest([sha, sheet, number])[:24]
        require(uid not in seen, 'DUPLICATE_ID', row=number, first_row=seen.get(uid), sheet=sheet)
        seen[uid] = number
        if row['business_grade'] == 'A':
            a_ids.append(uid)
        # Only an exact full name (including branch), country and city may share work.
        key = [row['company_name'].strip(), row['country_code'], row['city']]
        if not key[0]:
            key.append(uid)
        eid = 'E' + digest(key)[:24]
        row.update(input_id=uid, entity_id=eid, duplicate_of=entities.get(eid), source_row=number)
        entities.setdefault(eid, uid)
        rows.append(row)
    return dict(spec.model_dump(mode='json', exclude={'rows', 'input_file'}), rows=rows,
                original_a_ids=a_ids, input_hash=sha, sheet=sheet, columns=cols, rule_version=RULE)


def difference(old, new):
    def index(spec):
        return {r['input_id']: digest({k: v for k, v in r.items() if k != 'source_row'})
                for r in spec['rows']}
    x, y = index(old), index(new)
    return {'added': sorted(y.keys()-x.keys()), 'removed': sorted(x.keys()-y.keys()),
            'changed': sorted(k for k in x.keys() & y.keys() if x[k] != y[k])}
