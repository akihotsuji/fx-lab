"""サンプルの足と取引履歴で候補ルールを1件実行し、試行を保存する。"""
import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python'))
from experiment import (DEFAULT_DATASET, DEFAULT_HYPOTHESIS, DEFAULT_SCORING, DEFAULT_TRIALS,
                        execute, format_trial_list, list_trials)


def parser():
    tool = argparse.ArgumentParser(description=__doc__)
    tool.add_argument('--dataset', default=DEFAULT_DATASET)
    tool.add_argument('--hypothesis', default=DEFAULT_HYPOTHESIS)
    tool.add_argument('--scoring', default=DEFAULT_SCORING)
    tool.add_argument('--set', dest='overrides', action='append', default=[])
    tool.add_argument('--trials-dir', default=DEFAULT_TRIALS)
    tool.add_argument('--list', action='store_true')
    return tool


def main(argv=None):
    args = parser().parse_args(argv)
    if args.list:
        print(format_trial_list(list_trials(ROOT, args.trials_dir)), end='')
        return 0
    report = execute(ROOT, args.dataset, args.hypothesis, args.scoring, args.overrides, args.trials_dir)
    print(report['summary'], end='')
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        print(f'エラー: {error}', file=sys.stderr)
        sys.exit(1)
