import csv
import json
import math
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python'))
sys.path.insert(0, str(ROOT / 'tools'))
from experiment import (execute, format_summary, list_trials, population_bands,
                        read_bars, run_bb_band_close, score)
from run_experiment import parser

T0 = 1704067200000
TF = 300000


def bar(index, close, open_price=None, high=None, low=None):
    open_price = close if open_price is None else open_price
    high = max(open_price, close) if high is None else high
    low = min(open_price, close) if low is None else low
    return (T0 + index * TF, open_price, high, low, close)


def write_case(directory, bars, trades, length=3, sigma=1.0, **dataset):
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / 'bars.csv').open('w', newline='') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(['bar_open_ms', 'open', 'high', 'low', 'close'])
        writer.writerows(bars)
    with (directory / 'trades.csv').open('w', newline='') as handle:
        writer = csv.writer(handle, lineterminator='\n')
        writer.writerow(['trade_id', 'fill_time_ms', 'direction', 'fill_price'])
        writer.writerows(trades)
    body = {
        'schema_version': 1,
        'id': 'case',
        'symbol': 'USDJPY',
        'source': 'synthetic',
        'timeframe': 'M5',
        'timeframe_ms': TF,
        'timezone': 'UTC',
        'bar_time_meaning': 'open',
        'pip_size': 0.01,
        'candles': 'bars.csv',
        'trades': 'trades.csv',
        'trade_time_meaning': 'fill_bar_open',
        'order_processing': 'next_bar_open',
    }
    body.update(dataset)
    (directory / 'dataset.json').write_text(json.dumps(body), encoding='utf-8')
    (directory / 'hypothesis.json').write_text(json.dumps({
        'id': 'bb_band_close',
        'rule': 'bb_band_close',
        'parameters': {'length': length, 'sigma': sigma, 'price': 'close'},
    }), encoding='utf-8')
    return directory / 'dataset.json', directory / 'hypothesis.json'


class ExperimentTests(unittest.TestCase):
    def test_population_band_matches_hand_calculation(self):
        mean, upper, lower, stdev = population_bands([10.0, 10.0, 13.0], 1.0)
        self.assertAlmostEqual(mean, 11.0)
        self.assertAlmostEqual(stdev, math.sqrt(2))
        self.assertAlmostEqual(upper, 11.0 + math.sqrt(2))
        self.assertAlmostEqual(lower, 11.0 - math.sqrt(2))

    def test_signal_fills_next_open_not_signal_close_or_high(self):
        bars = [
            bar(0, 10),
            bar(1, 10),
            bar(2, 13, open_price=10, high=13, low=10),
            bar(3, 12, open_price=12.5, high=12.5, low=12),
        ]
        with tempfile.TemporaryDirectory() as directory:
            dataset, hypothesis = write_case(directory, bars, [
                ('match-1', T0 + 3 * TF, 'sell', 12.5),
                ('miss-1', T0 + TF, 'buy', 10),
            ])
            report = execute(ROOT, dataset, hypothesis, ROOT / 'experiments/scoring.json', trials_dir=Path(directory) / 'trials')
        self.assertEqual(len(report['candidates']), 1)
        candidate = report['candidates'][0]
        self.assertEqual(candidate['direction'], 'sell')
        self.assertEqual(candidate['signal_bar_open_ms'], T0 + 2 * TF)
        self.assertEqual(candidate['signal_time_ms'], T0 + 3 * TF)
        self.assertEqual(candidate['fill_bar_open_ms'], T0 + 3 * TF)
        self.assertEqual(candidate['fill_time_ms'], T0 + 3 * TF)
        self.assertNotEqual(candidate['signal_bar_open_ms'], candidate['fill_bar_open_ms'])
        self.assertAlmostEqual(candidate['fill_price'], 12.5)
        self.assertAlmostEqual(candidate['signal_close'], 13)
        self.assertAlmostEqual(candidate['band_upper'], 11 + math.sqrt(2))
        self.assertEqual(report['counts']['matched'], 1)
        self.assertEqual(report['counts']['missed'], 1)
        self.assertEqual(report['counts']['extra'], 0)
        kinds = {(row['kind'], row['trade_id']) for row in report['mismatches']}
        self.assertIn(('missed', 'miss-1'), kinds)

    def test_trade_stamped_on_the_signal_bar_is_not_a_fill(self):
        bars = [bar(0, 10), bar(1, 10), bar(2, 13, open_price=10, high=13, low=10), bar(3, 12, open_price=12.5, high=12.5, low=12)]
        with tempfile.TemporaryDirectory() as directory:
            dataset, hypothesis = write_case(directory, bars, [
                ('too-early', T0 + 2 * TF, 'sell', 13),
            ])
            report = execute(ROOT, dataset, hypothesis, ROOT / 'experiments/scoring.json', trials_dir=Path(directory) / 'trials')
        self.assertEqual(report['counts']['matched'], 0)
        self.assertEqual(report['counts']['missed'], 1)
        self.assertEqual(report['counts']['extra'], 1)

    def test_high_outside_the_band_does_not_signal(self):
        closes = [10.0, 12.0, 11.0]
        _, upper, lower, _ = population_bands(closes, 1.0)
        self.assertGreater(30, upper)
        self.assertGreater(closes[2], lower)
        self.assertLess(closes[2], upper)
        bars = [bar(0, 10), bar(1, 12), bar(2, 11, high=30, low=10), bar(3, 11)]
        candidates, unfilled = run_bb_band_close(
            read_bars_in_memory(bars), {'length': 3, 'sigma': 1.0, 'price': 'close'}, TF, 0.01)
        self.assertEqual(candidates, [])
        self.assertEqual(unfilled, [])

    def test_flat_closes_do_not_signal(self):
        bars = [bar(index, 5) for index in range(4)]
        candidates, unfilled = run_bb_band_close(
            read_bars_in_memory(bars), {'length': 3, 'sigma': 3.0, 'price': 'close'}, TF, 0.01)
        self.assertEqual(candidates, [])
        self.assertEqual(unfilled, [])

    def test_gap_does_not_invent_a_fill(self):
        bars = [bar(0, 10), bar(1, 10), bar(2, 13, open_price=10, high=13, low=10), bar(4, 12, open_price=12.5, high=12.5, low=12)]
        candidates, unfilled = run_bb_band_close(
            read_bars_in_memory(bars), {'length': 3, 'sigma': 1.0, 'price': 'close'}, TF, 0.01)
        self.assertEqual(candidates, [])
        self.assertEqual(unfilled[0]['reason'], 'gap')
        self.assertEqual(unfilled[0]['signal_time_ms'], T0 + 3 * TF)

    def test_fill_ignores_later_bar_extremes(self):
        original = [bar(0, 10), bar(1, 10), bar(2, 13, open_price=10, high=13, low=10), bar(3, 12, open_price=12.5, high=12.5, low=12)]
        changed = [bar(0, 10), bar(1, 10), bar(2, 13, open_price=10, high=13, low=10), bar(3, 1, open_price=12.5, high=999, low=1)]
        parameters = {'length': 3, 'sigma': 1.0, 'price': 'close'}
        before, _ = run_bb_band_close(read_bars_in_memory(original), parameters, TF, 0.01)
        after, _ = run_bb_band_close(read_bars_in_memory(changed), parameters, TF, 0.01)
        self.assertEqual(before[0]['direction'], after[0]['direction'])
        self.assertEqual(before[0]['fill_price'], after[0]['fill_price'])
        inside = [bar(0, 10), bar(1, 14), bar(2, 12, open_price=10, high=30, low=10), bar(3, 12, open_price=12.5, high=12.5, low=12)]
        _, upper, lower, _ = population_bands([10.0, 14.0, 12.0], 1.0)
        self.assertLess(lower, 12.0)
        self.assertGreater(upper, 12.0)
        none_found, _ = run_bb_band_close(read_bars_in_memory(inside), parameters, TF, 0.01)
        self.assertEqual(none_found, [])

    def test_price_tolerance_is_in_pips(self):
        candidate = [{
            'fill_time_ms': T0, 'direction': 'buy', 'fill_price': 150.0,
            'signal_bar_open_ms': T0 - TF, 'signal_time_ms': T0,
        }]
        near = [{'trade_id': 'near', 'fill_time_ms': T0, 'direction': 'buy', 'fill_price': 150.0005}]
        far = [{'trade_id': 'far', 'fill_time_ms': T0, 'direction': 'buy', 'fill_price': 150.002}]
        matched, rows = score(candidate, near, [], 0.01, 0.1)
        self.assertEqual(matched['matched'], 1)
        self.assertEqual(rows, [])
        missed, rows = score(candidate, far, [], 0.01, 0.1)
        self.assertEqual(missed['price_mismatch'], 1)
        self.assertEqual(missed['matched'], 0)
        self.assertEqual(rows[0]['kind'], 'price')

    def test_sample_trial_separates_signal_and_fill_and_saves_disagreements(self):
        with tempfile.TemporaryDirectory() as directory:
            report = execute(ROOT, trials_dir=directory)
            again = execute(ROOT, trials_dir=directory)
            self.assertEqual(report['comparison_key'], again['comparison_key'])
            self.assertNotEqual(report['trial_id'], again['trial_id'])
            saved = Path(directory) / report['trial_id']
            self.assertTrue((saved / 'conditions.json').is_file())
            self.assertTrue((saved / 'mismatches.csv').is_file())
            conditions = json.loads((saved / 'conditions.json').read_text(encoding='utf-8'))
        self.assertEqual(conditions['dataset']['symbol'], 'USDJPY')
        self.assertEqual(conditions['dataset']['source'], 'synthetic')
        self.assertEqual(conditions['dataset']['timeframe'], 'M5')
        self.assertEqual(conditions['dataset']['timezone'], 'UTC')
        self.assertEqual(conditions['dataset']['bar_time_meaning'], 'open')
        self.assertEqual(conditions['dataset']['trade_time_meaning'], 'fill_bar_open')
        self.assertEqual(conditions['scoring']['id'], 'entry_fill_bar_v1')
        self.assertEqual(report['counts'], {
            'reference_entries': 2, 'candidate_entries': 2, 'matched': 1,
            'missed': 1, 'extra': 1, 'price_mismatch': 0, 'unfilled_signals': 0,
        })
        self.assertEqual(
            [(row['direction'], row['fill_time_ms']) for row in report['candidates']],
            [('sell', T0 + 21 * TF), ('buy', T0 + 23 * TF)])
        for candidate in report['candidates']:
            self.assertEqual(candidate['signal_time_ms'], candidate['fill_time_ms'])
            self.assertEqual(candidate['signal_bar_open_ms'] + TF, candidate['fill_time_ms'])
            self.assertNotEqual(candidate['signal_bar_open_ms'], candidate['fill_bar_open_ms'])
            self.assertNotEqual(candidate['fill_price'], candidate['signal_close'])
        missed = [row for row in report['mismatches'] if row['kind'] == 'missed']
        extra = [row for row in report['mismatches'] if row['kind'] == 'extra']
        self.assertEqual([row['trade_id'] for row in missed], ['tv-unreproduced'])
        self.assertEqual(missed[0]['fill_time_ms'], T0 + 8 * TF)
        self.assertEqual(extra[0]['direction'], 'buy')
        self.assertEqual(extra[0]['fill_time_ms'], T0 + 23 * TF)
        self.assertNotEqual(extra[0]['candidate_signal_bar_open_ms'], extra[0]['fill_time_ms'])
        text = format_summary(report)
        for phrase in ('USDJPY', 'synthetic', 'M5', 'UTC', '始値', 'シグナル時刻', '約定時刻', 'tv-unreproduced'):
            if phrase == 'tv-unreproduced':
                self.assertIn(phrase, report['dataset']['notes'])
            else:
                self.assertIn(phrase, text)

    def test_parameter_change_keeps_the_same_data_and_scoring(self):
        with tempfile.TemporaryDirectory() as directory:
            base = execute(ROOT, trials_dir=directory)
            shifted = execute(ROOT, overrides=['sigma=2'], trials_dir=directory)
            alternate = execute(ROOT, hypothesis='experiments/hypotheses/bb_band_close_sigma2.json', trials_dir=directory)
        self.assertEqual(base['candles_sha256'], shifted['candles_sha256'])
        self.assertEqual(base['trades_sha256'], shifted['trades_sha256'])
        self.assertEqual(base['scoring_sha256'], shifted['scoring_sha256'])
        self.assertEqual(base['scoring_path'], shifted['scoring_path'])
        self.assertNotEqual(base['comparison_key'], shifted['comparison_key'])
        self.assertEqual(shifted['hypothesis']['parameters']['sigma'], 2.0)
        self.assertEqual(shifted['counts']['candidate_entries'], 3)
        self.assertEqual(shifted['counts']['matched'], 1)
        self.assertEqual(shifted['counts']['missed'], 1)
        self.assertEqual(shifted['counts']['extra'], 2)
        self.assertEqual(alternate['counts']['candidate_entries'], 3)
        self.assertEqual(alternate['scoring_sha256'], base['scoring_sha256'])
        self.assertNotEqual(alternate['comparison_key'], shifted['comparison_key'])

    def test_cli_sample_and_list(self):
        with tempfile.TemporaryDirectory() as directory:
            completed = subprocess.run(
                [sys.executable, str(ROOT / 'tools/run_experiment.py'), '--trials-dir', directory],
                cwd=ROOT, check=True, capture_output=True, text=True)
            listed = subprocess.run(
                [sys.executable, str(ROOT / 'tools/run_experiment.py'), '--list', '--trials-dir', directory],
                cwd=ROOT, check=True, capture_output=True, text=True)
            self.assertEqual(len(list_trials(ROOT, directory)), 1)
        self.assertIn('約定時刻', completed.stdout)
        self.assertIn('不一致の足', completed.stdout)
        self.assertIn('一致 1', listed.stdout)
        self.assertEqual(parser().parse_args([]).dataset, 'fixtures/sample/dataset.json')

    def test_rejects_close_time_dataset_and_bad_direction(self):
        with tempfile.TemporaryDirectory() as directory:
            dataset, hypothesis = write_case(directory, [bar(0, 10)], [], bar_time_meaning='close')
            with self.assertRaises(ValueError):
                execute(ROOT, dataset, hypothesis, ROOT / 'experiments/scoring.json', trials_dir=Path(directory) / 'trials')
            dataset, hypothesis = write_case(Path(directory) / 'trades', [bar(0, 10)], [('x', T0, 'Entry long', 10)])
            with self.assertRaises(ValueError) as caught:
                execute(ROOT, dataset, hypothesis, ROOT / 'experiments/scoring.json', trials_dir=Path(directory) / 'trials')
        self.assertIn('Entry long', str(caught.exception))


def read_bars_in_memory(rows):
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / 'bars.csv'
        with path.open('w', newline='') as handle:
            writer = csv.writer(handle, lineterminator='\n')
            writer.writerow(['bar_open_ms', 'open', 'high', 'low', 'close'])
            writer.writerows(rows)
        return read_bars(path, TF)


if __name__ == '__main__':
    unittest.main()
