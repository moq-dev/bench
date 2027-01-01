"""Contract tests for the declarative A/V metric and epoch registry."""
import json
import os
import subprocess
import sys
import unittest

from grader.av import registry
from grader import report, stamp
from publish import run
from runner import bundle, quick


class AVRegistry(unittest.TestCase):
    def test_every_consumer_uses_the_same_metric_keys(self):
        self.assertEqual(set(run.CATALOG["metrics"]), set(registry.METRICS))
        report_keys = {f"{section}.{path}" for section, paths in bundle.METRICS.items() for path in paths}
        self.assertEqual(report_keys, {key for key, metric in registry.METRICS.items() if not metric.get("derived")})
        self.assertEqual(tuple(quick.AV_METRICS), registry.quick())
        self.assertEqual([table["keys"] for table in registry.tables()], [
            ["video.freeze_pct", "video.max_freeze_ms", "video.cadence_jitter_ms", "video.unreadable_frames",
             "video.frames_received_pct", "video.effective_fps", "video.vmaf.mean", "video.vmaf.p05",
             "link.bitrate_bps", "link.offered_bitrate_bps", "video.latency_ms.p50", "video.latency_ms.p95",
             "video.latency_ms.p99", "video.recovery.time_to_720p_ms", "video.recovery.time_to_latency_ms"],
            ["audio.audio_coverage_pct", "audio.silence_pct", "audio.underruns", "audio.visqol_mos",
             "audio.clicks", "audio.buzz_ms", "audio.true_peak_dbtp", "audio.clipped_samples",
             "audio.loudness_lufs", "audio.dnsmos_sig", "audio.dnsmos_bak", "audio.dnsmos_ovr",
             "audio.latency_ms.p50", "audio.latency_ms.p95", "audio.latency_ms.p99"],
            ["av_sync.lip_sync_ms.p05", "av_sync.lip_sync_ms.p50", "av_sync.lip_sync_ms.p95",
             "av_sync.lip_sync_ms.abs_p95", "av_sync.lip_sync_ms.p99", "av_sync.within_10ms_pct",
             "av_sync.within_45ms_pct", "startup.time_to_first_frame_ms", "startup.time_to_720p_ms",
             "startup.time_to_first_audio_ms"],
            ["resources.sender.cpu_per_s", "resources.sender.peak_rss_mb", "resources.receiver.cpu_per_s",
             "resources.receiver.peak_rss_mb", "resources.server.cpu_per_s", "resources.server.peak_rss_mb"],
        ])

    def test_staged_epoch_selects_its_policy_without_changing_active(self):
        self.assertEqual(registry.ACTIVE, 1)
        self.assertEqual(registry.STAGED, 2)
        child = subprocess.run(
            [sys.executable, "-c", "from grader import report; from runner import common; print(report.EPOCH, report.SCHEMA_VERSION, common.POLICY['warmup_s'])"],
            env={**os.environ, "BENCH_AV_EPOCH": "2"},
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(child.stdout.strip(), "2 16 30")

    def test_each_epoch_plays_its_own_clip(self):
        # Runs name their clip from schema 16, so the published ones stay as they were.
        show = ("import json; from publish import run; from runner.common import CLIP; "
                "data = run.describe({}, {cell: dict(status='missing', reason='') for cell in run.matrix()}, "
                "'2020-01-01T0000Z-abcdef0', 'abcdef0', 'preview', {}); print(json.dumps([CLIP, data.get('clip')]))")
        for epoch, expected in (("1", ["sintel", None]), ("2", ["tears-of-steel", "tears-of-steel"])):
            with self.subTest(epoch=epoch):
                child = subprocess.run([sys.executable, "-c", show], env={**os.environ, "BENCH_AV_EPOCH": epoch},
                                       check=True, capture_output=True, text=True)
                self.assertEqual(json.loads(child.stdout), expected)
                self.assertIn(expected[0], stamp.CLIPS)

    def test_staged_registry_propagates_to_publish_and_validation(self):
        child = subprocess.run(
            [sys.executable, "-c", """
from grader.av import registry
probe = 'video.staged_probe_ms'
registry.SCHEMA['metrics'][probe] = {
    'label': 'Staged probe', 'unit': 'ms', 'better': 'none', 'about': 'test-only staged metric',
    'table': 'video', 'order': 99, 'since_schema': 15, 'type': 'number', 'min': 0, 'max': 1000,
    'column': {'label': 'Staged probe', 'order': 99, 'chart': ['quality']},
}
assert probe not in registry.metrics(14)
selected = registry.metrics(15)
assert probe in selected
registry.METRICS = selected
original_scores = registry.SCORES
registry.SCORES = {probe: selected[probe]}
assert registry.validate({'video': {probe.rsplit('.', 1)[1]: 1}}, False)[probe] == 1
registry.SCORES = original_scores | {probe: selected[probe]}
from publish import run
assert probe in run.CATALOG['metrics']
assert probe in {key for table in registry.tables() for key in table['keys']}
assert probe in {column['key'] for column in registry.columns(15)}
print('staged registry propagated')
"""],
            env={**os.environ, "BENCH_AV_EPOCH": "2"},
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(child.stdout.strip(), "staged registry propagated")

    def test_schema_additions_do_not_change_retained_layouts_or_pairs(self):
        child = subprocess.run(
            [sys.executable, "-c", """
from grader.av import registry
original = registry.SCHEMA['metrics']
registry.SCHEMA['metrics'] = {
    **original,
    'video.staged_coverage': {
        'label': 'Staged coverage', 'unit': '%', 'better': 'higher', 'about': 'test-only',
        'table': 'video', 'order': 100, 'since_schema': 15, 'type': 'number', 'min': 0, 'max': 100,
        'column': {'label': 'Staged coverage', 'order': 100, 'chart': ['quality']},
        'quick': {'label': 'staged coverage', 'order': 100},
    },
    'audio.underruns': {
        **original['audio.underruns'],
        'column': {'label': 'Audio gaps', 'order': 14, 'since_schema': 15},
        'quick': {'label': 'gaps', 'order': 14, 'since_schema': 15},
    },
    'video.vmaf.mean': {
        **original['video.vmaf.mean'],
        'with': [*original['video.vmaf.mean']['with'], 'video.staged_coverage'],
    },
}
try:
    old = registry.metrics(14)
    assert 'video.staged_coverage' not in old
    assert 'video.staged_coverage' not in old['video.vmaf.mean']['with']
    assert 'audio.underruns' not in {column['key'] for column in registry.columns(14)}
    assert 'audio.underruns' not in {key for _, key in registry.quick(14)}
    assert 'audio.underruns' in {column['key'] for column in registry.columns(15)}
    assert 'audio.underruns' in {key for _, key in registry.quick(15)}
    registry.SCHEMA['metrics']['audio.visqol_mos'] = {
        **registry.SCHEMA['metrics']['audio.visqol_mos'],
        'with': ['audio.underruns'],
    }
    try:
        registry.metrics(14)
    except ValueError as error:
        assert 'audio.visqol_mos' in str(error)
    else:
        raise AssertionError('a visible column without its staged pair was accepted')
    registry.SCHEMA['metrics']['video.staged_coverage'] = {
        **registry.SCHEMA['metrics']['video.staged_coverage'], 'with': ['video.missing_metric']
    }
    try:
        registry.metrics(14)
    except ValueError as error:
        assert 'video.missing_metric' in str(error)
    else:
        raise AssertionError('unknown pair was accepted')
finally:
    registry.SCHEMA['metrics'] = original
print('retained layouts preserved')
"""],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(child.stdout.strip(), "retained layouts preserved")

    def test_dynamic_metric_checks_its_leaf_on_stationary_profiles(self):
        child = subprocess.run(
            [sys.executable, "-c", """
from grader.av import registry
original = registry.SCHEMA['metrics']
probe = 'video.latency_ms.after_drop_p95'
registry.SCHEMA['metrics'] = {
    **original,
    probe: {
        'label': 'After-drop delay', 'unit': 'ms', 'better': 'lower', 'about': 'test-only',
        'table': 'video', 'order': 100, 'since_schema': 15, 'type': 'number', 'min': 0,
        'dynamic': True,
    },
}
try:
    selected = registry.metrics(15)
    registry.SCORES = {probe: selected[probe]}
    assert registry.validate({'video': {'latency_ms': {}}}, False) == {}
    try:
        registry.validate({'video': {'latency_ms': {'after_drop_p95': 1}}}, False)
    except ValueError as error:
        assert probe in str(error)
    else:
        raise AssertionError('stationary dynamic metric was accepted')
finally:
    registry.SCHEMA['metrics'] = original
print('dynamic leaf checked')
"""],
            check=True,
            capture_output=True,
            text=True,
        )
        self.assertEqual(child.stdout.strip(), "dynamic leaf checked")


if __name__ == "__main__":
    unittest.main()
