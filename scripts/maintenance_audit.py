"""Offline maintenance triage. No imports of writers, network calls or data writes.

Findings are investigation leads, not publication guards or notification decisions.
Run: python scripts/maintenance_audit.py --root . [--previous-root PATH]
"""
import argparse
import hashlib
import json
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
from active_holdings_coverage import MANUAL, RETIRED  # noqa: E402  PO 核准下架／改人工下載的代號
from rank_visibility import hidden_with_volume  # noqa: E402  pure function, no writer/network


FILES = ('_base.json', 'market.json', 'active_flow.json', 'dividend_calendar.json')
METRICS = ('price', 'yld', 'ma20', 'ma60', 'ret1y', 'ret1m', 'signal')


def rows(document, filename):
    value = document.get('etfs')
    if filename in ('_base.json', 'market.json'):
        if not isinstance(value, list) or not value:
            raise ValueError('etfs must be a nonempty list')
        pairs = []
        for row in value:
            if not isinstance(row, dict) or not isinstance(row.get('code'), str):
                raise ValueError('invalid ETF identity')
            pairs.append((row['code'], row))
    else:
        if not isinstance(value, dict):
            raise ValueError('etfs must be an object')
        pairs = list(value.items())
        if any(not isinstance(k, str) or not isinstance(v, dict) for k, v in pairs):
            raise ValueError('invalid ETF map')
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ValueError('duplicate ETF identity')
    return result


def audit(root, previous_root=None):
    root = Path(root)
    findings, snapshots, records, previous = [], {}, {}, {}

    def add(kind, code=None, **details):
        # No wall clock in the ID: reruns of the same symptom deduplicate.
        identity = json.dumps([kind, code, details.get('file'), details.get('field'),
                               details.get('ex_date')], ensure_ascii=True)
        findings.append(dict(id=hashlib.sha256(identity.encode()).hexdigest()[:20],
                             kind=kind, code=code, action='investigate', **details))

    def read(directory, name):
        raw = (directory / 'data' / name).read_bytes()
        doc = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(doc, dict):
            raise ValueError('root must be an object')
        return doc, rows(doc, name), hashlib.sha256(raw).hexdigest()

    for name in FILES:
        try:
            doc, indexed, sha = read(root, name)
            records[name] = indexed
            snapshots[name] = {'sha256': sha, 'count': len(indexed),
                               'updated': doc.get('updated', doc.get('_meta', {}).get('last_updated'))}
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            add('input_unavailable', file=name, error=str(exc))
        if previous_root is not None:
            try:
                _, previous[name], _ = read(Path(previous_root), name)
            except (OSError, ValueError, TypeError, AttributeError) as exc:
                add('previous_input_unavailable', file=name, error=str(exc))

    for name in ('_base.json', 'market.json'):
        current = records.get(name, {})
        old = previous.get(name, {})
        for code in sorted(old.keys() - current.keys()):
            if name in records:
                add('pool_member_removed', code, file=name)
        for code, row in sorted(current.items()):
            if row.get('indicator_status') == 'insufficient_history':
                add('insufficient_history', code, file=name,
                    listing_date=row.get('listing_date'), signal=row.get('signal'))
            if code in old:
                for field in METRICS:
                    # Zero is a value. Missing fields are not silently treated as null.
                    if field in old[code] and old[code][field] is not None and row.get(field) is None:
                        add('value_became_unknown', code, file=name, field=field,
                            previous=old[code][field], current_field_present=field in row)

    # Data exists but the front-end rank page would hide it (2026-12-18 00406A incident).
    if 'market.json' in records:
        try:
            market_doc = json.loads((root / 'data' / 'market.json').read_bytes().decode('utf-8-sig'))
            for h in hidden_with_volume(market_doc):
                add('rank_hidden_with_volume', h['code'], file='market.json',
                    cur_vol=h['cur_vol'], mis_time=h['mis_time'], reason=h['reason'])
        except (OSError, ValueError) as exc:
            add('rank_visibility_unchecked', file='market.json', error=str(exc))

    if '_base.json' in records and 'market.json' in records:
        base_codes, market_codes = set(records['_base.json']), set(records['market.json'])
        for code in sorted(base_codes - market_codes):
            add('base_member_missing_from_market', code)
        for code in sorted(market_codes - base_codes):
            add('market_member_missing_from_base', code)

    for code, row in sorted(records.get('active_flow.json', {}).items()):
        if row.get('fetched') is False and code not in MANUAL:
            add('holdings_fetch_failed', code, data_date=row.get('data_date'), reason=row.get('reason'))
        elif not isinstance(row.get('fetched'), bool):
            add('holdings_fetch_status_unknown', code, data_date=row.get('data_date'))
    # A missing active-flow row is a coverage lead, not proof an adapter is absent.
    if 'active_flow.json' in records:
        for code, row in sorted(records.get('_base.json', {}).items()):
            if str(row.get('name', '')).startswith('主動') and code not in records['active_flow.json'] and code not in RETIRED and code not in MANUAL:
                add('active_coverage_needs_check', code, name=row.get('name'))

    return {'schema_version': 1, 'mode': 'read_only_triage', 'snapshots': snapshots,
            'previous_comparison': previous_root is not None,
            'quota_status': 'unknown', 'findings': findings,
            'limits': ['No source requests, freshness calendar, Actions or public-site verification.',
                       'No automatic repair, notification, merge or publication.',
                       'No findings does not establish overall system health.']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', type=Path, default=Path(__file__).resolve().parent.parent)
    parser.add_argument('--previous-root', type=Path)
    args = parser.parse_args()
    report = audit(args.root, args.previous_root)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 2 if any(f['kind'].endswith('input_unavailable') for f in report['findings']) else 0


if __name__ == '__main__':
    raise SystemExit(main())
