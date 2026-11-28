"""Negative checks against an extracted actual paced diagnostic snapshot."""
import argparse
import copy
import importlib.util
import json
from pathlib import Path
import shutil
import tempfile
import unittest

spec = importlib.util.spec_from_file_location('verify_paced', Path(__file__).with_name('verify-paced.py'))
verifier = importlib.util.module_from_spec(spec)
spec.loader.exec_module(verifier)
parser = argparse.ArgumentParser(description=__doc__)
parser.add_argument('--root', type=Path, required=True)
args = parser.parse_args()


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name) / 'snapshot'
        shutil.copytree(args.root, self.root)
        self.rows = json.loads((self.root / 'results.json').read_text())

    def tearDown(self):
        self.temp.cleanup()

    def write_rows(self, rows):
        (self.root / 'results.json').write_text(json.dumps(rows))

    def test_partial_scope(self):
        result = verifier.audit(self.root, True)
        self.assertFalse(result['complete'])
        self.assertFalse(result['product_or_http_superiority_qualified'])
        self.assertFalse(result['maximum_capacity_qualified'])
        self.assertTrue(result['resource_scope_includes_warmup'])
        with self.assertRaisesRegex(ValueError, 'incomplete'):
            verifier.audit(self.root)

    def test_corrupted_case(self):
        changes = [
            lambda r: r.update(image='changed'),
            lambda r: r.update(executable_sha256='changed'),
            lambda r: r.update(resource_scope='measurement only'),
            lambda r: r.update(proxy_rss_peak_bytes=0),
            lambda r: r.update(memory_events='oom 1\noom_kill 0'),
            lambda r: r['result'].update(errors=1),
            lambda r: r['result'].update(requests=1),
            lambda r: r['result'].update(offered_requests_per_second=1),
            lambda r: r['result'].update(scheduled_p99_ms=-1),
            lambda r: r['host_cores']['cpu0'].update(busy_percent=-1),
        ]
        for change in changes:
            with self.subTest(change=change):
                rows = copy.deepcopy(self.rows)
                change(rows[0])
                self.write_rows(rows)
                with self.assertRaises(ValueError):
                    verifier.audit(self.root, True)

    def test_duplicate_and_failed_terminal(self):
        self.write_rows(self.rows + [self.rows[0]])
        with self.assertRaisesRegex(ValueError, 'duplicate'):
            verifier.audit(self.root, True)
        self.write_rows(self.rows)
        (self.root / 'terminal.json').write_text(json.dumps({'complete': False, 'windows': len(self.rows)}))
        with self.assertRaisesRegex(ValueError, 'terminal'):
            verifier.audit(self.root, True)

    def test_corrupted_runtime(self):
        row = self.rows[0]
        path = self.root / ('%d-%d-%s-runtime.json' % (row['rate'], row['repeat'], row['variant']))
        original = json.loads(path.read_text())
        for key, value in [('uid', ['0'] * 4), ('cap_eff', '1'), ('nnp', '0'),
                           ('swap_max', 'max'), ('cpu_max', '100000 100000')]:
            with self.subTest(key=key):
                record = copy.deepcopy(original)
                record[key] = value
                path.write_text(json.dumps(record))
                with self.assertRaises(ValueError):
                    verifier.audit(self.root, True)


unittest.main(argv=['test_verify_paced.py'])
