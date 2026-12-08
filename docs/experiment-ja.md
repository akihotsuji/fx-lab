# 足データでの候補ルール

ローソク足と取引履歴をローカルファイルから読み、候補ルールを1件実行し、元のエントリーと突き合わせます。ティック配信もJForexも使いません。`python/replay.py` のティック接触モデルとは別の仮説です。足の高値・安値から足の中の順序は推測しません。

## 1コマンド

リポジトリのルートで実行します。

```sh
python tools/run_experiment.py
```

標準の入力は次です。

| 役割 | パス |
| --- | --- |
| データセット | `fixtures/sample/dataset.json` |
| ローソク足 | `fixtures/sample/usdjpy_m5_bars.csv` |
| 取引履歴 | `fixtures/sample/tradingview_trades.csv` |
| 仮説 | `experiments/hypotheses/bb_band_close.json` |
| 採点 | `experiments/scoring.json` |

標準の保存先は `logs/trials/<試行ID>/` です。`logs/trials/index.jsonl` に索引が追記され、`logs/trials/latest.txt` が最新のディレクトリを指します。`logs/` はGitの対象外です。別のマシンで続きを見るときは、このディレクトリと入力ファイルを一緒に持っていきます。

```sh
python tools/run_experiment.py --list
```

## このサンプルが表しているもの

| 項目 | 値 |
| --- | --- |
| 銘柄 | USDJPY |
| 配信元 | synthetic。TradingViewやブローカーの配信ではない |
| 時間足 | M5（300000ミリ秒） |
| タイムゾーン | UTC |
| 足の時刻 | 始値時刻。`bar_open_ms` は区間の開始であり、終値時刻ではない |
| 1pip | 0.01（USDJPY） |
| シグナル時刻 | 条件を満たした足の終値が確定した時刻。`signal_time_ms = その足の bar_open_ms + 300000` |
| 約定時刻 | 次の連続した足の始値。`fill_time_ms` はその足の `bar_open_ms`、価格はその `open` |
| 仮説 | 終値のボリンジャーバンド20期間・母標準偏差・±3σ。上側は売り、下側は買い |
| 採点 | 約定時刻と方向が一致し、価格差が0.1pip以内なら一致 |

連続した足では `signal_time_ms` と `fill_time_ms` は同じ境界の時刻です。指している足は1本ずれます。取引履歴の時刻は約定時刻です。シグナル足の始値時刻や終値で揃えると、不一致になります。

サンプルの `tv-matched` はルールの売りと一致します。`tv-unreproduced` はルールが出せない買いです。ルールだけが出す買いも不一致として残します。成績でも実在の取引でもありません。

## 仮説だけを変える

データと採点はそのままです。

```sh
python tools/run_experiment.py --set sigma=2
python tools/run_experiment.py --hypothesis experiments/hypotheses/bb_band_close_sigma2.json
```

各試行の `conditions.json` に仮説、パラメータ、データのSHA-256、採点定義、比較キーを残します。比較キーは試行時刻を含みません。同じデータ・同じ仮説・同じ採点なら同じキーです。

## 試行ディレクトリ

| ファイル | 内容 |
| --- | --- |
| `conditions.json` | 銘柄、配信元、時間足、時刻の意味、仮説、パラメータ、入力ハッシュ |
| `result.json` | 一致数、不一致数 |
| `mismatches.csv` | 不一致の足。種別、約定時刻、方向、価格、シグナル時刻、その足のOHLC |
| `candidate_trades.csv` | 候補の約定。シグナル足と約定足を別の列で持つ |
| `unfilled_signals.csv` | 次の足が無い、または欠落しているため約定させなかったシグナル |
| `summary.txt` | 実行時の表示 |

`mismatches.csv` の `kind` は `missed`（元にあって候補にない）、`extra`（候補にあって元にない）、`price`（時刻と方向は一致し価格差が許容を超えた）です。

## 実データの置き場所

実ファイルはリポジトリに入れません。`.gitignore` の `/data/` に置きます。

```text
data/usdjpy/m5/dataset.json
data/usdjpy/m5/bars.csv
data/usdjpy/m5/trades.csv
```

```sh
python tools/run_experiment.py --dataset data/usdjpy/m5/dataset.json
```

`dataset.json` の `candles` と `trades` は、そのファイルから見た相対パスです。`schema_version` は 1、`timezone` は `UTC`、`bar_time_meaning` は `open`、`trade_time_meaning` は `fill_bar_open`、`order_processing` は `next_bar_open` だけを受け付けます。銘柄、配信元、時間足はファイルに書き、省略しません。

配信元には、チャートに表示されている名前をそのまま書きます（例: `TradingView`、配信元が分かれば `OANDA` や `FXCM`）。サンプルの `synthetic` を実データの名前として使わないでください。

### ローソク足 `bars.csv`

| 列 | 意味 |
| --- | --- |
| `bar_open_ms` | 足の始値時刻。UTCのUnixミリ秒。時間足の境界で、昇順・重複なし |
| `open` | 始値 |
| `high` | 高値 |
| `low` | 安値 |
| `close` | 終値。ルールが使うのはこの列だけ |

TradingViewの足の `time` は、通常その足の開始時刻（秒）です。ミリ秒にするには1000倍します。チャートのタイムゾーンがUTCでない場合は、UTCに直してから数値にします。JSTの時計の数字をUTCのミリ秒として入れないでください。終値の時刻を `bar_open_ms` に入れないでください。

### 取引履歴 `trades.csv`

エントリーだけを残します。決済行は入れません。

| 列 | 意味 |
| --- | --- |
| `trade_id` | 取引番号。ファイル内で重複しない |
| `fill_time_ms` | 約定時刻。約定した足の始値時刻を、UTCのUnixミリ秒にしたもの |
| `direction` | `buy` または `sell` |
| `fill_price` | 約定価格 |

TradingViewの約定一覧では、Entry long を `buy`、Entry short を `sell` にします。Date/Time はチャートのタイムゾーンでの約定足の時刻です。シグナルが出た足の時刻ではありません。標準のストラテジー（`process_orders_on_close` がオフ）では、確定足の終了時に出た注文は次の足の始値で約定し、一覧の時刻はその約定足です。

## ルールの中身

終値の窓は、判定する足を含む直近 `length` 本です。標準偏差は本数で割る母標準偏差で、TradingViewの `ta.stdev` と同じ定義です。分散が0のときはシグナルを出しません。接触の許容は1e-6pipです。

次の足の始値時刻が `signal_time_ms` と一致しない場合（系列の末尾、または欠落）は約定させず、`unfilled_signals.csv` に理由 `no_next_bar` または `gap` を残します。欠落した足は補いません。
