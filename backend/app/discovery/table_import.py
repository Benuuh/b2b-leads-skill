"""CSV/XLSX table import with provenance (multisource-1).

Tables must carry: source URL, collection time, filter condition, file hash
and a stable row locator (worksheet + row number). Macros, formulas and
external links are refused; they are never executed. Header mapping is by
name (duplicate headers get deterministic suffixes in the preserved raw row).
This is a file importer for public data downloaded by the user/agent, not a
directory crawler.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
import re
import zipfile

from ..errors import AppError
from . import adapters, registry, service

MAX_TABLE_BYTES = 50 * 1024 * 1024
MAX_TABLE_ROWS = 50000
TABLE_IMPORT_VERSION = 'table-import-1'

TEMPLATES = {
    'outdoor_retailer_buyers': {
        'required': ('name', 'city', 'region', 'country', 'category'),
        'fields': {
            'name': ('RETAILER',),
            'city': ('CITY',),
            'region': ('STATE',),
            'country': ('COUNTRY',),
            'category': ('CORE CATEORY', 'CORE CATEGORY'),
        },
    },
    'canada_importers': {
        'required': ('name', 'city', 'region'),
        'fields': {
            'name': ('Company name',),
            'city': ('City',),
            'region': ('Province',),
            'postal_code': ('Postal code',),
        },
    },
}


def _norm(value) -> str:
    return re.sub(r'\s+', ' ', str(value or '').strip())


def _key(value) -> str:
    return _norm(value).casefold()


def _parse_collected(value) -> datetime:
    try:
        parsed = datetime.fromisoformat(str(value).replace('Z', '+00:00'))
    except (ValueError, TypeError):
        raise AppError('VALIDATION_ERROR', '--collected-at 必须是带时区的 ISO 时间') from None
    if not parsed.tzinfo:
        raise AppError('VALIDATION_ERROR', '--collected-at 必须带时区')
    if parsed > datetime.now(timezone.utc) + timedelta(minutes=5):
        raise AppError('VALIDATION_ERROR', '--collected-at 不能在未来')
    return parsed


def _read_csv(path: Path) -> tuple[str, list[list[str]]]:
    raw = path.read_bytes()
    text = None
    for encoding in ('utf-8-sig', 'gb18030'):
        try:
            text = raw.decode(encoding)
            break
        except UnicodeDecodeError:
            continue
    if text is None:
        raise AppError('SOURCE_PARSE_ERROR', 'CSV 文件没有可识别的文本编码（试过 UTF-8 与 GB18030）')
    reader = csv.reader(io.StringIO(text, newline=''))
    rows = []
    for index, row in enumerate(reader, start=1):
        if index > MAX_TABLE_ROWS + 1:
            raise AppError('SOURCE_PARSE_ERROR', f'CSV 超过 {MAX_TABLE_ROWS} 行上限')
        rows.append([_norm(cell) for cell in row])
    if not rows:
        raise AppError('SOURCE_PARSE_ERROR', 'CSV 文件为空')
    return 'csv', rows


def _read_xlsx(path: Path, sheet: str | None) -> tuple[str, list[list[str]]]:
    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except zipfile.BadZipFile:
        raise AppError('SOURCE_PARSE_ERROR', 'XLSX 文件不是有效的 zip 容器') from None
    lowered = [name.lower() for name in names]
    if any('vbaproject.bin' in name for name in lowered):
        raise AppError('UNSAFE_TABLE', '表格含宏（vbaProject.bin），按规则拒绝导入')
    if any('externallinks/' in name or 'externalconnections' in name for name in lowered):
        raise AppError('UNSAFE_TABLE', '表格含外部链接，按规则拒绝导入')
    try:
        from openpyxl import load_workbook
        workbook = load_workbook(path, read_only=True, data_only=False, keep_links=False)
    except Exception as error:
        raise AppError('SOURCE_PARSE_ERROR', f'XLSX 无法读取: {type(error).__name__}') from error
    try:
        if sheet is not None:
            if sheet not in workbook.sheetnames:
                raise AppError('SOURCE_PARSE_ERROR', f'工作表不存在: {sheet}；可用: {workbook.sheetnames}')
            worksheet = workbook[sheet]
        else:
            worksheet = workbook[workbook.sheetnames[0]]
        rows = []
        for index, values in enumerate(worksheet.iter_rows(values_only=False), start=1):
            if index > MAX_TABLE_ROWS + 1:
                raise AppError('SOURCE_PARSE_ERROR', f'工作表超过 {MAX_TABLE_ROWS} 行上限')
            row = []
            for cell in values:
                if getattr(cell, 'data_type', None) == 'f':
                    raise AppError('UNSAFE_TABLE', '表格含公式，按规则拒绝导入；请另存为数值后再导入')
                value = cell.value
                row.append('' if value is None else _norm(value))
            rows.append(row)
        if not rows:
            raise AppError('SOURCE_PARSE_ERROR', '工作表为空')
        return worksheet.title, rows
    finally:
        workbook.close()


def _unique_headers(header: list[str]) -> list[str]:
    """Preserve duplicates in the raw row; make dict keys deterministic."""
    counts: dict[str, int] = {}
    result = []
    for value in header:
        name = _norm(value) or 'column'
        key = name.casefold()
        counts[key] = counts.get(key, 0) + 1
        result.append(name if counts[key] == 1 else f'{name} ({counts[key]})')
    return result


def _column_map(header: list[str], template: str | None, mapping: dict | None) -> dict[str, int]:
    """Resolve template/mapping column names to zero-based column indexes."""
    keys = [_key(item) for item in header]
    result: dict[str, int] = {}
    if mapping:
        if not isinstance(mapping, dict) or not mapping:
            raise AppError('VALIDATION_ERROR', 'mapping 必须是非空对象：字段名 -> 列名')
        for field, column in mapping.items():
            wanted = _key(column)
            try:
                result[str(field)] = keys.index(wanted)
            except ValueError:
                raise AppError('SOURCE_PARSE_ERROR', f'映射字段 {field} 的列 {column!r} 不在表头中') from None
        if 'name' not in result:
            raise AppError('VALIDATION_ERROR', 'mapping 至少需要 name 列')
        return result
    template = template or 'generic'
    if template not in TEMPLATES:
        raise AppError('VALIDATION_ERROR', f'未知表格模板: {template}',
                       details={'supported': list(TEMPLATES)})
    definition = TEMPLATES[template]
    for field, aliases in definition['fields'].items():
        for alias in aliases:
            wanted = _key(alias)
            found = next((index for index, key in enumerate(keys)
                          if key == wanted or (wanted == 'postal code' and key.startswith(wanted))
                          or (wanted == 'company name' and key.startswith(wanted))), None)
            if found is not None:
                result[field] = found
                break
    missing = [field for field in definition['required'] if field not in result]
    if missing:
        raise AppError('SOURCE_PARSE_ERROR',
                       f'{registry.source_label(template)} 表头缺少必需列: {missing}（模板或表头可能已变化）',
                       details={'missing_fields': missing, 'header': header})
    return result


def _parse_filters(text: str, header: list[str]) -> list[tuple[int, list[str]]]:
    """``COLUMN=v1|v2;COLUMN2=v`` becomes exact, case-insensitive row filters.

    Free text without '=' is recorded as a descriptive filter condition only.
    """
    keys = [_key(item) for item in header]
    conditions: list[tuple[int, list[str]]] = []
    for part in re.split(r'[;；]', str(text or '')):
        if '=' not in part:
            continue
        column, values = part.split('=', 1)
        column_key = _key(column)
        if column_key not in keys:
            raise AppError('VALIDATION_ERROR',
                           f'筛选条件列 {column!r} 不在表头中；表头为 {header}')
        wanted = [item.strip().casefold() for item in values.split('|') if item.strip()]
        conditions.append((keys.index(column_key), wanted))
    return conditions


def _row_matches(cells: list[str], conditions: list[tuple[int, list[str]]]) -> bool:
    for index, wanted in conditions:
        value = (cells[index] if index < len(cells) else '').strip().casefold()
        if value not in wanted:
            return False
    return True


def import_table(run_id: str, file_path, *, source: str, source_url: str,
                 collected_at: str, filters: str, template: str | None = None,
                 mapping: dict | None = None, sheet: str | None = None,
                 dataset_version: str | None = None, role: str | None = None,
                 limit: int = 5000, extra_fields: dict | None = None) -> dict:
    """Import a downloaded public table as source records for a run.

    All provenance inputs are mandatory. Rows that fail the exact filter are
    counted (``filtered_out``) and not stored; their original file hash and
    filter text remain in the returned summary.
    """
    if source not in registry.SOURCE_REGISTRY:
        raise AppError('VALIDATION_ERROR', f'未知数据源: {source}',
                       details={'supported': list(registry.SOURCE_IDS)})
    template = template or source
    if template not in TEMPLATES and not mapping:
        template = 'generic' if template not in TEMPLATES else template
    path = Path(file_path)
    if not path.is_file():
        raise AppError('VALIDATION_ERROR', f'表格文件不存在: {path}')
    size = path.stat().st_size
    if size > MAX_TABLE_BYTES:
        raise AppError('VALIDATION_ERROR', f'表格超过 {MAX_TABLE_BYTES // (1024 * 1024)} MiB 上限')
    suffix = path.suffix.lower()
    if suffix not in {'.csv', '.xlsx'}:
        raise AppError('UNSUPPORTED_TABLE_TYPE',
                       '只接受 .csv 或 .xlsx；.xlsm/.xls 等带宏或旧格式不接受')
    from app.web.security import normalize_url
    try:
        source_url = normalize_url(str(source_url))
    except Exception as error:
        raise AppError('INVALID_URL', f'来源网址必须是公开 HTTP(S) 地址: {error}') from error
    when = _parse_collected(collected_at)
    conditions_text = str(filters or '').strip()
    if not conditions_text:
        raise AppError('VALIDATION_ERROR',
                       '表格导入必须提供 --filter（来源筛选条件；即使不过滤也要说明范围）')
    with open(path, 'rb') as stream:
        file_hash = hashlib.sha256(stream.read()).hexdigest()
    if suffix == '.csv':
        sheet_name, rows = _read_csv(path)
    else:
        sheet_name, rows = _read_xlsx(path, sheet)
    header = _unique_headers(rows[0])
    data_rows = rows[1:]
    columns = _column_map(header, template if template in TEMPLATES else None, mapping)
    conditions = _parse_filters(conditions_text, header)
    version = dataset_version or f'{template or source}:{when.date().isoformat()}:{file_hash[:12]}'
    role_value = role or (registry.SOURCE_REGISTRY[source].get('roles') or ['entity'])[0]
    template_fields = {key: value for key, value in (extra_fields or {}).items()
                       if value not in (None, '')}
    if template_fields.get('partner') and not template_fields.get('origin'):
        template_fields['origin'] = template_fields['partner']
    records = []
    filtered_out = 0

    def cell(row, name):
        index = columns.get(name)
        return row[index] if index is not None and index < len(row) else ''

    for row_number, row in enumerate(data_rows, start=2):
        if not any(str(value).strip() for value in row):
            continue
        if conditions and not _row_matches(row, conditions):
            filtered_out += 1
            continue
        name = cell(row, 'name').strip()
        if not name:
            filtered_out += 1
            continue
        if len(records) >= limit:
            break
        city = cell(row, 'city').strip()
        region = cell(row, 'region').strip()
        country_value = cell(row, 'country').strip() if 'country' in columns else ''
        country = adapters._iso2(country_value) if country_value else ''
        category = cell(row, 'category').strip() if 'category' in columns else ''
        locator = f'{sheet_name}!row:{row_number}' if suffix == '.xlsx' else f'csv:row:{row_number}'
        excerpt = ' | '.join(f'{header[index]}: {row[index]}'
                             for index in range(min(len(header), len(row))))
        extra = {
            'template': template, 'file_hash': file_hash, 'worksheet': sheet_name,
            'row_locator': locator, 'filters': conditions_text,
            'dataset_version': version, 'source_excerpt': excerpt[:4000],
            'import_version': TABLE_IMPORT_VERSION,
            **template_fields,
        }
        if category:
            extra['category'] = category
        if 'postal_code' in columns:
            extra['postal_code'] = cell(row, 'postal_code').strip() or None
        identity = adapters._stable_token(version, conditions_text, name.casefold(),
                                          city.casefold(), region.casefold(), role_value)
        records.append({
            'record_kind': 'entity', 'source': source,
            'source_ref': f'import:{source}:{identity[:28]}',
            'identity_key': identity, 'name': name[:500], 'country': country or None,
            'city': city[:255] or None, 'region': region[:255] or None, 'role': role_value,
            'dataset_version': version, 'source_url': source_url, 'collected_at': when.isoformat(),
            'fields': extra,
            'raw': {'headers': header, 'row': [str(cell_value) for cell_value in row],
                    'row_number': row_number, 'file_hash': file_hash, 'worksheet': sheet_name},
        })
    query = {'file_hash': file_hash, 'worksheet': sheet_name, 'filters': conditions_text,
             'template': template, 'source_url': source_url, 'dataset_version': version,
             'extra_fields': template_fields}
    for key in ('hs', 'partner', 'year'):
        if template_fields.get(key) not in (None, ''):
            query[key] = template_fields[key]
    result = service.ingest_records(run_id, source, records,
                                    query={**query, 'limit': limit},
                                    query_hash=service._hash(query),
                                    started=when)
    return {
        **result, 'file_hash': file_hash, 'worksheet': sheet_name,
        'template': template, 'dataset_version': version,
        'total_data_rows': len([row for row in data_rows if any(str(v).strip() for v in row)]),
        'filtered_out': filtered_out, 'import_version': TABLE_IMPORT_VERSION,
        'note': ('表格行只进未核实池；官网取证与 advance 仍然必须。'
                 '原始行、表头、工作表、文件哈希和行定位保存在 envelope 与 fields 中。'),
    }
