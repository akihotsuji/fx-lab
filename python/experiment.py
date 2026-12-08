"""Compare one bar-close rule with entry fills from a local trade list.

Candle timestamps are bar OPEN times in UTC Unix milliseconds. The signal
becomes known at the close of that bar. A fill, for the supported
next-bar-open model, is the open of the following contiguous bar. Those
two clock readings can be the same instant and still name different bars.
"""
import csv
import hashlib
import json
import math
import subprocess
from collections import namedtuple
from datetime import datetime, timezone
from pathlib import Path

Bar = namedtuple('Bar', 'open_ms open_price high low close')
SCHEMA_VERSION = 1
PRICE_EPS_PIPS = 1e-6
KNOWN_TIMEFRAMES = {'M1': 60000, 'M5': 300000, 'M15': 900000, 'H1': 3600000}
DEFAULT_DATASET = 'fixtures/sample/dataset.json'
DEFAULT_HYPOTHESIS = 'experiments/hypotheses/bb_band_close.json'
DEFAULT_SCORING = 'experiments/scoring.json'
DEFAULT_TRIALS = 'logs/trials'
CANDIDATE_FIELDS = (
    'signal_bar_open_ms', 'signal_time_ms', 'fill_bar_open_ms', 'fill_time_ms',
    'direction', 'fill_price', 'signal_close', 'band_mean', 'band_upper', 'band_lower',
)
UNFILLED_FIELDS = (
    'signal_bar_open_ms', 'signal_time_ms', 'direction', 'signal_close', 'reason',
)
MISMATCH_FIELDS = (
    'kind', 'note', 'fill_time_ms', 'direction', 'trade_id', 'reference_price',
    'candidate_fill_price', 'candidate_signal_bar_open_ms', 'candidate_signal_time_ms',
    'fill_open', 'fill_high', 'fill_low', 'fill_close',
    'signal_open', 'signal_high', 'signal_low', 'signal_close',
)
MISMATCH_NOTES = {
    'missed': '元の取引にあるが、候補ルールは同じ約定時刻と方向を出していない',
    'extra': '候補ルールが出したが、元の取引にない',
    'price': '約定時刻と方向は一致し、価格差が許容を超えた',
}


def load_json(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def sha256_file(path):
    digest = hashlib.sha256()
    digest.update(Path(path).read_bytes())
    return digest.hexdigest()


def canonical_hash(payload):
    blob = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
    return hashlib.sha256(blob.encode()).hexdigest()


def display_path(path, root):
    resolved = Path(path).resolve()
    try:
        return str(resolved.relative_to(Path(root).resolve()))
    except ValueError:
        return str(resolved)


def git_state(root):
    try:
        sha = subprocess.check_output(
            ['git', '-C', str(root), 'rev-parse', 'HEAD'],
            text=True, stderr=subprocess.DEVNULL).strip() or None
        dirty = bool(subprocess.check_output(
            ['git', '-C', str(root), 'status', '--porcelain'],
            text=True, stderr=subprocess.DEVNULL).strip())
        return sha, dirty
    except (OSError, subprocess.CalledProcessError):
        return None, None


def require(mapping, keys, label):
    missing = [key for key in keys if key not in mapping]
    if missing:
        raise ValueError(f'{label} に必要な項目がありません: {", ".join(missing)}')


def resolve_manifest_path(root, manifest_path, relative):
    path = Path(relative)
    if path.is_absolute():
        return path
    return Path(manifest_path).resolve().parent / path


def load_dataset(root, dataset_path):
    path = Path(dataset_path)
    if not path.is_absolute():
        path = Path(root) / path
    dataset = load_json(path)
    require(dataset, (
        'schema_version', 'id', 'symbol', 'source', 'timeframe', 'timeframe_ms',
        'timezone', 'bar_time_meaning', 'pip_size', 'candles', 'trades',
        'trade_time_meaning', 'order_processing',
    ), 'データセット')
    if dataset['schema_version'] != SCHEMA_VERSION:
        raise ValueError('データセットの schema_version は 1 です')
    if dataset['timezone'] != 'UTC':
        raise ValueError('タイムゾーンは UTC にしてください。変換後の時刻だけをファイルに入れます')
    if dataset['bar_time_meaning'] != 'open':
        raise ValueError('bar_open_ms は足の始値時刻です。終値時刻のファイルは受け付けません')
    if dataset['trade_time_meaning'] != 'fill_bar_open':
        raise ValueError('取引履歴の時刻は約定足の始値時刻（fill_bar_open）です')
    if dataset['order_processing'] != 'next_bar_open':
        raise ValueError('対応している約定モデルは next_bar_open（次足の始値）だけです')
    timeframe_ms = dataset['timeframe_ms']
    if not isinstance(timeframe_ms, int) or timeframe_ms <= 0:
        raise ValueError('timeframe_ms は正の整数です')
    known = KNOWN_TIMEFRAMES.get(dataset['timeframe'])
    if known is not None and known != timeframe_ms:
        raise ValueError(f'{dataset["timeframe"]} の timeframe_ms は {known} です')
    pip_size = float(dataset['pip_size'])
    if not math.isfinite(pip_size) or pip_size <= 0:
        raise ValueError('pip_size は正の数です')
    if not str(dataset['symbol']).strip() or not str(dataset['source']).strip():
        raise ValueError('symbol と source は空にできません')
    candles = resolve_manifest_path(root, path, dataset['candles'])
    trades = resolve_manifest_path(root, path, dataset['trades'])
    return dataset, path, candles, trades, timeframe_ms, pip_size


def load_hypothesis(root, hypothesis_path, overrides):
    path = Path(hypothesis_path)
    if not path.is_absolute():
        path = Path(root) / path
    hypothesis = load_json(path)
    require(hypothesis, ('id', 'rule', 'parameters'), '仮説')
    if hypothesis['rule'] != 'bb_band_close':
        raise ValueError(f'未対応のルールです: {hypothesis["rule"]}')
    parameters = dict(hypothesis['parameters'])
    require(parameters, ('length', 'sigma', 'price'), 'パラメータ')
    applied = {}
    for item in overrides:
        if '=' not in item:
            raise ValueError(f'--set は key=value です: {item}')
        key, raw = item.split('=', 1)
        if key not in ('length', 'sigma', 'price'):
            raise ValueError(f'変更できないパラメータです: {key}')
        if key == 'length':
            value = int(raw, 10)
        elif key == 'sigma':
            value = float(raw)
        else:
            value = raw
        parameters[key] = value
        applied[key] = value
    length = parameters['length']
    if isinstance(length, float) and length.is_integer():
        length = int(length)
    if not isinstance(length, int) or isinstance(length, bool) or length < 2:
        raise ValueError('length は 2 以上の整数です')
    sigma = float(parameters['sigma'])
    if not math.isfinite(sigma) or sigma <= 0:
        raise ValueError('sigma は正の数です')
    if parameters['price'] != 'close':
        raise ValueError('このルールが使う価格は close だけです。高値安値では判定しません')
    normalized = {'length': length, 'sigma': sigma, 'price': 'close'}
    hypothesis = dict(hypothesis)
    hypothesis['parameters'] = normalized
    return hypothesis, path, applied


def load_scoring(root, scoring_path):
    path = Path(scoring_path)
    if not path.is_absolute():
        path = Path(root) / path
    scoring = load_json(path)
    require(scoring, ('schema_version', 'id', 'match', 'price_tolerance_pips'), '採点')
    if scoring['schema_version'] != SCHEMA_VERSION:
        raise ValueError('採点の schema_version は 1 です')
    if list(scoring['match']) != ['fill_time_ms', 'direction']:
        raise ValueError('採点の対応キーは fill_time_ms と direction です')
    tolerance = float(scoring['price_tolerance_pips'])
    if not math.isfinite(tolerance) or tolerance < 0:
        raise ValueError('price_tolerance_pips は 0 以上です')
    scoring = dict(scoring)
    scoring['price_tolerance_pips'] = tolerance
    return scoring, path


def read_table(path):
    with open(path, newline='', encoding='utf-8-sig') as handle:
        reader = csv.DictReader(handle)
        if not reader.fieldnames:
            raise ValueError(f'CSV の見出しがありません: {path}')
        fields = [name.strip() for name in reader.fieldnames]
        rows = []
        for raw in reader:
            row = {key.strip(): ('' if value is None else value.strip()) for key, value in raw.items() if key is not None}
            if any(row.values()):
                rows.append(row)
    return fields, rows


def parse_ms(value, label):
    if not isinstance(value, str) or not value.isdigit():
        raise ValueError(f'{label} は 0 以上の整数ミリ秒です: {value!r}')
    return int(value)


def parse_price(value, label):
    try:
        price = float(value)
    except (TypeError, ValueError) as error:
        raise ValueError(f'{label} が数値ではありません: {value!r}') from error
    if not math.isfinite(price) or price <= 0:
        raise ValueError(f'{label} は正の有限値です: {value!r}')
    return price


def read_bars(path, timeframe_ms):
    fields, rows = read_table(path)
    missing = [name for name in ('bar_open_ms', 'open', 'high', 'low', 'close') if name not in fields]
    if missing:
        raise ValueError(f'ローソク足に必要な列がありません: {", ".join(missing)}')
    bars = []
    for row in rows:
        open_ms = parse_ms(row['bar_open_ms'], 'bar_open_ms')
        if open_ms % timeframe_ms:
            raise ValueError(f'bar_open_ms が時間足の境界ではありません: {open_ms}')
        prices = {name: parse_price(row[name], name) for name in ('open', 'high', 'low', 'close')}
        if prices['high'] < max(prices['open'], prices['close'], prices['low']) or prices['low'] > min(prices['open'], prices['close'], prices['high']):
            raise ValueError(f'高値安値が矛盾しています: {open_ms}')
        bars.append(Bar(open_ms, prices['open'], prices['high'], prices['low'], prices['close']))
    opens = [bar.open_ms for bar in bars]
    if opens != sorted(set(opens)):
        raise ValueError('ローソク足は bar_open_ms の昇順で、重複なく並べてください')
    return bars


def read_trades(path):
    fields, rows = read_table(path)
    missing = [name for name in ('trade_id', 'fill_time_ms', 'direction', 'fill_price') if name not in fields]
    if missing:
        raise ValueError(f'取引履歴に必要な列がありません: {", ".join(missing)}')
    trades = []
    seen = set()
    for row in rows:
        trade_id = row['trade_id']
        if not trade_id:
            raise ValueError('trade_id が空です')
        if trade_id in seen:
            raise ValueError(f'trade_id が重複しています: {trade_id}')
        seen.add(trade_id)
        direction = row['direction']
        if direction not in ('buy', 'sell'):
            raise ValueError('direction は buy または sell です。TradingView の Entry long は buy、Entry short は sell に置き換えてください')
        trades.append({
            'trade_id': trade_id,
            'fill_time_ms': parse_ms(row['fill_time_ms'], 'fill_time_ms'),
            'direction': direction,
            'fill_price': parse_price(row['fill_price'], 'fill_price'),
        })
    return trades


def population_bands(closes, sigma):
    count = len(closes)
    mean = sum(closes) / count
    variance = sum((price - mean) ** 2 for price in closes) / count
    if variance <= 0:
        return mean, mean, mean, 0.0
    stdev = math.sqrt(variance)
    return mean, mean + sigma * stdev, mean - sigma * stdev, stdev


def run_bb_band_close(bars, parameters, timeframe_ms, pip_size):
    """Signal on a completed close. Fill at the next bar's open, never its high or low."""
    length = parameters['length']
    sigma = parameters['sigma']
    epsilon = PRICE_EPS_PIPS * pip_size
    candidates = []
    unfilled = []
    for index in range(length - 1, len(bars)):
        window = [bars[cursor].close for cursor in range(index - length + 1, index + 1)]
        mean, upper, lower, stdev = population_bands(window, sigma)
        if stdev <= 0:
            continue
        close = bars[index].close
        above = close >= upper - epsilon
        below = close <= lower + epsilon
        if above == below:
            continue
        direction = 'sell' if above else 'buy'
        signal_bar = bars[index]
        signal_time = signal_bar.open_ms + timeframe_ms
        base = {
            'signal_bar_open_ms': signal_bar.open_ms,
            'signal_time_ms': signal_time,
            'direction': direction,
            'signal_close': close,
            'band_mean': mean,
            'band_upper': upper,
            'band_lower': lower,
        }
        next_index = index + 1
        contiguous = next_index < len(bars) and bars[next_index].open_ms == signal_time
        if not contiguous:
            unfilled.append({
                'signal_bar_open_ms': signal_bar.open_ms,
                'signal_time_ms': signal_time,
                'direction': direction,
                'signal_close': close,
                'reason': 'no_next_bar' if next_index >= len(bars) else 'gap',
            })
            continue
        fill_bar = bars[next_index]
        candidates.append({
            **base,
            'fill_bar_open_ms': fill_bar.open_ms,
            'fill_time_ms': fill_bar.open_ms,
            'fill_price': fill_bar.open_price,
        })
    return candidates, unfilled


def prices_match(left, right, pip_size, tolerance_pips):
    return abs(left - right) <= tolerance_pips * pip_size + 1e-12


def score(candidates, trades, bars, pip_size, tolerance_pips):
    by_open = {bar.open_ms: bar for bar in bars}
    grouped_trades = {}
    grouped_candidates = {}
    for trade in trades:
        grouped_trades.setdefault((trade['fill_time_ms'], trade['direction']), []).append(trade)
    for candidate in candidates:
        grouped_candidates.setdefault((candidate['fill_time_ms'], candidate['direction']), []).append(candidate)
    mismatches = []
    matched = price_mismatch = 0
    for key in sorted(set(grouped_trades) | set(grouped_candidates)):
        refs = grouped_trades.get(key, [])
        found = grouped_candidates.get(key, [])
        for trade, candidate in zip(refs, found):
            if prices_match(trade['fill_price'], candidate['fill_price'], pip_size, tolerance_pips):
                matched += 1
            else:
                price_mismatch += 1
                mismatches.append(mismatch_row('price', trade, candidate, by_open))
        for trade in refs[len(found):]:
            mismatches.append(mismatch_row('missed', trade, None, by_open))
        for candidate in found[len(refs):]:
            mismatches.append(mismatch_row('extra', None, candidate, by_open))
    mismatches.sort(key=lambda row: (row['fill_time_ms'], row['kind'], row['trade_id'], row['direction']))
    counts = {
        'reference_entries': len(trades),
        'candidate_entries': len(candidates),
        'matched': matched,
        'missed': len(trades) - matched - price_mismatch,
        'extra': len(candidates) - matched - price_mismatch,
        'price_mismatch': price_mismatch,
    }
    return counts, mismatches


def bar_cells(bar, prefix):
    if bar is None:
        return {f'{prefix}_open': '', f'{prefix}_high': '', f'{prefix}_low': '', f'{prefix}_close': ''}
    return {
        f'{prefix}_open': bar.open_price,
        f'{prefix}_high': bar.high,
        f'{prefix}_low': bar.low,
        f'{prefix}_close': bar.close,
    }


def mismatch_row(kind, trade, candidate, by_open):
    fill_time = trade['fill_time_ms'] if trade else candidate['fill_time_ms']
    direction = trade['direction'] if trade else candidate['direction']
    signal_open = candidate['signal_bar_open_ms'] if candidate else None
    row = {
        'kind': kind,
        'note': MISMATCH_NOTES[kind],
        'fill_time_ms': fill_time,
        'direction': direction,
        'trade_id': trade['trade_id'] if trade else '',
        'reference_price': trade['fill_price'] if trade else '',
        'candidate_fill_price': candidate['fill_price'] if candidate else '',
        'candidate_signal_bar_open_ms': candidate['signal_bar_open_ms'] if candidate else '',
        'candidate_signal_time_ms': candidate['signal_time_ms'] if candidate else '',
    }
    row.update(bar_cells(by_open.get(fill_time), 'fill'))
    row.update(bar_cells(by_open.get(signal_open), 'signal'))
    return row


def format_cell(value):
    if value is None or value == '':
        return ''
    if isinstance(value, float):
        return format(value, '.10g')
    return value


def write_csv(path, fieldnames, rows):
    with open(path, 'w', newline='', encoding='utf-8') as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames, extrasaction='ignore', lineterminator='\n')
        writer.writeheader()
        for row in rows:
            writer.writerow({key: format_cell(row.get(key, '')) for key in fieldnames})


def iso_utc(milliseconds):
    return datetime.fromtimestamp(milliseconds / 1000, timezone.utc).strftime('%Y-%m-%dT%H:%M:%SZ')


def format_summary(report):
    dataset = report['dataset']
    parameters = report['hypothesis']['parameters']
    counts = report['counts']
    source = dataset['source']
    if dataset.get('source_detail'):
        source = f'{source}（{dataset["source_detail"]}）'
    lines = [
        f'試行 {report["trial_id"]}',
        f'比較キー {report["comparison_key"]}',
        '',
        f'銘柄: {dataset["symbol"]}',
        f'配信元: {source}',
        f'時間足: {dataset["timeframe"]}（{dataset["timeframe_ms"]} ms）',
        'タイムゾーン: UTC',
        '足の時刻: 始値時刻（bar_open_ms）。終値時刻は bar_open_ms + 時間足',
        'シグナル時刻: 条件を満たした足の終値が確定した時刻（signal_time_ms）',
        '約定時刻: 次の連続した足の始値（fill_time_ms）。価格はその足の open',
        '区別: 連続した足では signal_time_ms と fill_time_ms は同じ境界時刻で、対象の足は1本ずれる',
        f'仮説: {report["hypothesis"]["id"]}  rule={report["hypothesis"]["rule"]}  length={parameters["length"]} sigma={parameters["sigma"]} price={parameters["price"]}',
        'git: ' + (report['git_sha'] or '不明') + ('（未コミットの変更あり）' if report['git_dirty'] else ''),
        f'データ: {report["dataset_path"]}',
        f'採点: {report["scoring_path"]}（{report["scoring"]["id"]}、許容 {report["scoring"]["price_tolerance_pips"]} pips）',
        f'ローソク足: {report["bar_count"]} 本'
        + (f'  {iso_utc(report["first_bar_open_ms"])} から {iso_utc(report["last_bar_open_ms"])}' if report['bar_count'] else ''),
        f'元の約定: {counts["reference_entries"]}',
        f'候補の約定: {counts["candidate_entries"]}',
        f'一致: {counts["matched"]}',
        f'元にあって候補にない: {counts["missed"]}',
        f'候補にあって元にない: {counts["extra"]}',
        f'価格不一致: {counts["price_mismatch"]}',
        f'未約定シグナル: {counts["unfilled_signals"]}',
        '',
        f'保存先: {report["trial_dir"]}',
        '  conditions.json  条件',
        '  result.json  件数',
        '  mismatches.csv  不一致の足',
        '  candidate_trades.csv  候補の約定',
        '  summary.txt  この表示',
    ]
    if dataset.get('notes'):
        lines.extend(['', f'注記: {dataset["notes"]}'])
    if dataset['source'] == 'synthetic':
        lines.extend(['', '注意: 入力は合成データです。実市場や実口座の結果ではありません。'])
    return '\n'.join(lines) + '\n'


def allocate_trial_dir(parent, trial_id):
    parent.mkdir(parents=True, exist_ok=True)
    path = parent / trial_id
    suffix = 2
    while path.exists():
        path = parent / f'{trial_id}-{suffix}'
        suffix += 1
    path.mkdir()
    return path


def execute(root, dataset=DEFAULT_DATASET, hypothesis=DEFAULT_HYPOTHESIS, scoring=DEFAULT_SCORING, overrides=(), trials_dir=DEFAULT_TRIALS):
    root = Path(root)
    dataset_body, dataset_path, candles_path, trades_path, timeframe_ms, pip_size = load_dataset(root, dataset)
    hypothesis_body, hypothesis_path, applied = load_hypothesis(root, hypothesis, overrides)
    scoring_body, scoring_path = load_scoring(root, scoring)
    bars = read_bars(candles_path, timeframe_ms)
    trades = read_trades(trades_path)
    candidates, unfilled = run_bb_band_close(bars, hypothesis_body['parameters'], timeframe_ms, pip_size)
    counts, mismatches = score(candidates, trades, bars, pip_size, scoring_body['price_tolerance_pips'])
    counts['unfilled_signals'] = len(unfilled)
    created = datetime.now(timezone.utc)
    revision, dirty = git_state(root)
    trial_id = created.strftime('%Y%m%dT%H%M%SZ') + '-' + hypothesis_body['id']
    key_payload = {
        'schema_version': SCHEMA_VERSION,
        'hypothesis_id': hypothesis_body['id'],
        'rule': hypothesis_body['rule'],
        'parameters': hypothesis_body['parameters'],
        'dataset_id': dataset_body['id'],
        'candles_sha256': sha256_file(candles_path),
        'trades_sha256': sha256_file(trades_path),
        'scoring_id': scoring_body['id'],
        'match': scoring_body['match'],
        'price_tolerance_pips': scoring_body['price_tolerance_pips'],
        'pip_size': pip_size,
        'timeframe_ms': timeframe_ms,
        'bar_time_meaning': dataset_body['bar_time_meaning'],
        'trade_time_meaning': dataset_body['trade_time_meaning'],
        'order_processing': dataset_body['order_processing'],
    }
    trials_root = Path(trials_dir)
    if not trials_root.is_absolute():
        trials_root = root / trials_root
    trial_path = allocate_trial_dir(trials_root, trial_id)
    report = {
        'schema_version': SCHEMA_VERSION,
        'trial_id': trial_path.name,
        'created_at': created.strftime('%Y-%m-%dT%H:%M:%SZ'),
        'comparison_key': canonical_hash(key_payload),
        'git_sha': revision,
        'git_dirty': dirty,
        'hypothesis': hypothesis_body,
        'hypothesis_path': display_path(hypothesis_path, root),
        'parameter_overrides': applied,
        'dataset': dataset_body,
        'dataset_path': display_path(dataset_path, root),
        'candles_path': display_path(candles_path, root),
        'trades_path': display_path(trades_path, root),
        'candles_sha256': key_payload['candles_sha256'],
        'trades_sha256': key_payload['trades_sha256'],
        'scoring': scoring_body,
        'scoring_path': display_path(scoring_path, root),
        'scoring_sha256': sha256_file(scoring_path),
        'bar_count': len(bars),
        'first_bar_open_ms': bars[0].open_ms if bars else None,
        'last_bar_open_ms': bars[-1].open_ms if bars else None,
        'counts': counts,
        'trial_dir': display_path(trial_path, root),
    }
    conditions = {key: report[key] for key in (
        'schema_version', 'trial_id', 'created_at', 'comparison_key', 'git_sha', 'git_dirty',
        'hypothesis', 'hypothesis_path', 'parameter_overrides', 'dataset', 'dataset_path',
        'candles_path', 'trades_path', 'candles_sha256', 'trades_sha256', 'scoring',
        'scoring_path', 'scoring_sha256',
    )}
    conditions['clock'] = {
        'timezone': 'UTC',
        'bar_time_meaning': 'open',
        'signal_time_ms': 'close time of the signal bar (bar_open_ms + timeframe_ms)',
        'fill_time_ms': 'open time of the next contiguous bar',
    }
    result = {'trial_id': report['trial_id'], 'comparison_key': report['comparison_key'], **counts, 'files': {
        'conditions': 'conditions.json',
        'result': 'result.json',
        'mismatches': 'mismatches.csv',
        'candidate_trades': 'candidate_trades.csv',
        'unfilled_signals': 'unfilled_signals.csv',
        'summary': 'summary.txt',
    }}
    summary = format_summary(report)
    (trial_path / 'conditions.json').write_text(json.dumps(conditions, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (trial_path / 'result.json').write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    (trial_path / 'summary.txt').write_text(summary, encoding='utf-8')
    write_csv(trial_path / 'candidate_trades.csv', CANDIDATE_FIELDS, candidates)
    write_csv(trial_path / 'unfilled_signals.csv', UNFILLED_FIELDS, unfilled)
    write_csv(trial_path / 'mismatches.csv', MISMATCH_FIELDS, mismatches)
    index_row = {
        'trial_id': report['trial_id'],
        'created_at': report['created_at'],
        'path': report['trial_dir'],
        'comparison_key': report['comparison_key'],
        'hypothesis_id': hypothesis_body['id'],
        'dataset_id': dataset_body['id'],
        'scoring_id': scoring_body['id'],
        **counts,
    }
    with (trials_root / 'index.jsonl').open('a', encoding='utf-8') as index:
        index.write(json.dumps(index_row, ensure_ascii=False, sort_keys=True) + '\n')
    (trials_root / 'latest.txt').write_text(report['trial_dir'] + '\n', encoding='utf-8')
    report['summary'] = summary
    report['mismatches'] = mismatches
    report['candidates'] = candidates
    return report


def list_trials(root, trials_dir=DEFAULT_TRIALS):
    trials_root = Path(trials_dir)
    if not trials_root.is_absolute():
        trials_root = Path(root) / trials_root
    index = trials_root / 'index.jsonl'
    if not index.exists():
        return []
    return [json.loads(line) for line in index.read_text(encoding='utf-8').splitlines() if line.strip()]


def format_trial_list(rows):
    if not rows:
        return '保存された試行はありません。\n'
    lines = []
    for row in rows:
        lines.append(
            f'{row["trial_id"]}  一致 {row["matched"]}  不一致 {row["missed"] + row["extra"] + row["price_mismatch"]}  '
            f'キー {row["comparison_key"][:12]}  {row["path"]}'
        )
    return '\n'.join(lines) + '\n'
