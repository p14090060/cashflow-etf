"""Offline tests of maintenance triage; only temporary synthetic snapshots."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest

SCRIPT = Path(__file__).resolve().parents[1] / 'scripts' / 'maintenance_audit.py'
spec = importlib.util.spec_from_file_location('maintenance_audit', SCRIPT)
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / 'now'
        self.old = Path(self.tmp.name) / 'old'
        for root in (self.root, self.old):
            (root / 'data').mkdir(parents=True)
            self.write(root, '_base.json', {'etfs': [{'code': '0050', 'price': 0, 'ret1y': 1}]})
            self.write(root, 'market.json', {'etfs': [{'code': '0050', 'price': 0, 'ret1y': 1}]})
            self.write(root, 'active_flow.json', {'etfs': {}})
            self.write(root, 'dividend_calendar.json', {'etfs': {}})

    def write(self, root, name, body):
        (root / 'data' / name).write_text(json.dumps(body), encoding='utf-8')

    def findings(self, previous=False):
        return module.audit(self.root, self.old if previous else None)['findings']

    def test_zero_is_a_value(self):
        self.assertEqual(self.findings(True), [])

    def test_zero_becomes_null_detected(self):
        self.write(self.root, '_base.json', {'etfs': [{'code': '0050', 'price': None, 'ret1y': 1}]})
        f = self.findings(True)
        self.assertEqual([(x['kind'], x.get('field')) for x in f], [('value_became_unknown', 'price')])

    def test_real_return_field_detected(self):
        self.write(self.root, 'market.json', {'etfs': [{'code': '0050', 'price': 0, 'ret1y': None}]})
        self.assertEqual(self.findings(True)[0]['field'], 'ret1y')

    def test_first_failure_investigates_without_four_day_wait(self):
        self.write(self.root, 'active_flow.json', {'etfs': {'00413A': {'fetched': False, 'data_date': '2026-12-01'}}})
        f = self.findings()
        self.assertEqual(f[0]['kind'], 'holdings_fetch_failed')
        self.assertEqual(f[0]['action'], 'investigate')

    def test_coverage_is_not_claimed_missing_adapter(self):
        self.write(self.root, '_base.json', {'etfs': [{'code': '00419A', 'name': '\u4e3b\u52d5TEST'}]})
        self.assertIn('active_coverage_needs_check', [x['kind'] for x in self.findings()])

    def test_removal_detected_and_no_pool_limit(self):
        self.write(self.old, '_base.json', {'etfs': [{'code': str(i)} for i in range(205)]})
        removed = [x for x in self.findings(True) if x['kind'] == 'pool_member_removed']
        self.assertEqual(len(removed), 205)

    def test_empty_pool_not_healthy(self):
        self.write(self.root, '_base.json', {'etfs': []})
        self.assertIn('input_unavailable', [x['kind'] for x in self.findings()])

    def test_duplicate_code_not_silently_overwritten(self):
        self.write(self.root, 'market.json', {'etfs': [{'code': '0050'}, {'code': '0050'}]})
        self.assertIn('input_unavailable', [x['kind'] for x in self.findings()])

    def test_corrupt_previous_not_silently_skipped(self):
        (self.old / 'data' / 'market.json').write_text('{', encoding='utf-8')
        self.assertIn('previous_input_unavailable', [x['kind'] for x in self.findings(True)])

    def test_rerun_stable_and_inputs_unchanged(self):
        self.write(self.root, 'active_flow.json', {'etfs': {'X': {'fetched': False}}})
        before = {p: p.read_bytes() for p in self.root.rglob('*.json')}
        self.assertEqual(self.findings(), self.findings())
        self.assertEqual(before, {p: p.read_bytes() for p in before})


if __name__ == '__main__':
    unittest.main()
