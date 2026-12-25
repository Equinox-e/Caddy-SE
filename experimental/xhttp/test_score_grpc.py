"""Unit tests for the unified gRPC scorecard."""
import csv
from pathlib import Path
import runpy
import tempfile
import unittest

here = Path(__file__).resolve().parent
compare = runpy.run_path(str(here / "score-grpc.py"))["compare"]


class Scorecard(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "pairs.csv"
        with (here / "grpc-pairs.csv").open(newline="", encoding="utf-8") as f:
            self.rows = [r for r in csv.DictReader(f) if r["series"] == "baseline" and "C" in r["cores_5_6"]]

    def scores(self):
        with self.path.open("w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=self.rows[0], lineterminator="\n")
            writer.writeheader()
            writer.writerows(self.rows)
        return list(compare(self.path))

    def test_exact_thresholds_and_latency_phase(self):
        for row in self.rows:
            for field in ("stack_cpu_us", "stack_peak_bytes"):
                row[field] = 80 if row["role"] == "S" else 100
            for field in ("total_p99_us", "headers_p99_us", "body_p99_us"):
                row[field] = 50
        self.assertEqual([s[-1] for s in self.scores()], [True, True])
        self.rows[0]["body_p99_us"] = 51
        self.assertEqual([s[-1] for s in self.scores()], [False, True])

    def test_missing_reverse(self):
        del self.rows[2:]
        with self.assertRaises(ValueError):
            self.scores()

    def test_duplicate(self):
        self.rows.append(self.rows[0])
        with self.assertRaises(ValueError):
            self.scores()

    def test_invalid_sample(self):
        for key, value in (("xray_gc", "10"), ("core", "4"), ("mbps", "nan"),
                           ("mbps", "100"), ("requests", "100"), ("bytes", "1"),
                           ("throttled_us", "1"), ("stack_peak_bytes", "0")):
            with self.subTest(key=key):
                previous = self.rows[0][key]
                self.rows[0][key] = value
                with self.assertRaises(ValueError):
                    self.scores()
                self.rows[0][key] = previous


if __name__ == "__main__":
    unittest.main()
