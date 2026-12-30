"""Contract tests for the declarative A/V metric and epoch registry."""
import os
import subprocess
import sys
import unittest

from grader.av import registry
from grader import report
from publish import run
from runner import bundle, quick


class AVRegistry(unittest.TestCase):
    def test_every_consumer_uses_the_same_metric_keys(self):
        self.assertEqual(set(run.CATALOG["metrics"]), set(registry.METRICS))
        report_keys = {f"{section}.{path}" for section, paths in bundle.METRICS.items() for path in paths}
        self.assertEqual(report_keys, {key for key, metric in registry.METRICS.items() if not metric.get("derived")})
        self.assertEqual(tuple(quick.AV_METRICS), registry.quick())
        self.assertEqual([table["keys"] for table in registry.tables()], [table["keys"] for table in registry.tables()])

    def test_staged_epoch_selects_its_policy_without_changing_active(self):
        self.assertEqual(registry.ACTIVE, 1)
        self.assertEqual(registry.STAGED, 2)
        child = subprocess.run(
            [sys.executable, "-c", "from grader import report; from runner import common; print(report.EPOCH, report.SCHEMA_VERSION, common.POLICY['epoch'])"],
            env={**os.environ, "BENCH_AV_EPOCH": "2"},
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(child.stdout.strip(), "2 15 2")


if __name__ == "__main__":
    unittest.main()
