# MusicDetector

タグのない音楽ファイルを、ファイル名（とファイル自体の情報）から特定し、ネットから以下を取得して埋め込む CLI ツールです。

- メタタグ（曲名 / アーティスト / アルバム / アルバムアーティスト / トラック番号 / ディスク番号 / 年 / ジャンル）
- ジャケット画像（最大 1200×1200）
- 歌詞（タグに埋め込み。タイムスタンプ付き歌詞があれば `.lrc` ファイルも作成）

対応形式: **MP3 / M4A(AAC, ALAC) / FLAC / OGG Vorbis / Opus**（WAV・WebM などは「未対応」と表示してスキップ）

## しくみ

1. **ファイルを読む**: 既存タグ・曲の長さ・フォルダ名（`アーティスト/アルバム/01 曲名.mp3` の形式に対応）
2. **ファイル名から推測**: `Artist - Title`、`Title / Artist`、`Artist「Title」`、`【MV】…`、
   `[動画ID]`（yt-dlp 形式）、`(Official Music Video)` などの余計な語、先頭のトラック番号を処理して、
   (アーティスト, 曲名) の候補を複数作ります
3. **検索して照合**: iTunes Search API（日本→米国ストア）と MusicBrainz を検索し、
   曲名・アーティスト名の類似度と **曲の長さの一致** から一致度 (0〜1) を計算します。
   ライブ版・カバー・カラオケ・コンピレーション盤は低めに評価します
4. **ジャケット**: iTunes または Cover Art Archive から取得
5. **歌詞**: [LRCLIB](https://lrclib.net) から取得（曲の長さで版を照合）
6. **書き込み**: 既存の値は残し、**空欄だけ** を埋めます（`--force` で上書き）

API キーは不要です（音声指紋を使う場合を除く）。

## セットアップ

```powershell
git clone https://github.com/sskrc/MusicDetector.git
cd MusicDetector
uv venv -p 3.14 .venv
uv pip install -p .venv\Scripts\python.exe -e .
```

## GUI で使う

```powershell
.venv\Scripts\musicdetector-gui.exe
```

（エクスプローラーで `.venv\Scripts\musicdetector-gui.exe` をダブルクリックしても起動します）

1. 音楽ファイルやフォルダをウィンドウに **ドラッグ＆ドロップ**（または「＋ ファイル」「＋ フォルダ」）。追加すると自動で検索します
2. 一覧の「状態」を確認
   - **一致**（緑）: そのまま書き込んで大丈夫
   - **要確認**（橙）: ファイル名が曲名だけで、同名の別の曲の可能性あり → 右の「候補・手動検索」タブで正しい候補を選ぶ
   - **一致度不足 / 未検出 / 手がかりなし**（橙・赤）: 「候補・手動検索」でアーティスト名・曲名を入れて検索
3. 右側でジャケット・タグ・歌詞を確認。タグは「タグ (編集可)」タブで直接直せます
4. 「確実な曲をすべて書き込み」（「一致」の曲だけ）または、選んで「選択を書き込み」

上部のチェックボックスで、既存タグの上書き・ジャケット・歌詞・`.lrc` 作成・同期歌詞の埋め込みを切り替えられます。
「設定」から AcoustID の API キーを登録できます。

## コマンドラインで使う

まずはプレビュー（何も書き換えません）:

```powershell
.venv\Scripts\musicdetector.exe "D:\Music"
```

問題なければ書き込み:

```powershell
.venv\Scripts\musicdetector.exe "D:\Music" -r --write
```

| オプション | 説明 |
|---|---|
| `-w, --write` | 実際に書き込む（付けないとプレビューのみ） |
| `-i, --interactive` | 1 曲ずつ候補を見て y/N で確認してから書き込む |
| `-r, --recursive` | サブフォルダも処理 |
| `--accept-title-only` | ファイル名が曲名だけでアーティストを確認できない一致も、確認なしで書き込む（既定では `-i` か `--artist` 指定が必要） |
| `-f, --force` | 既存のタグ・ジャケット・歌詞も上書き |
| `--min-score 0.72` | 一致度がこれ未満の曲はスキップ |
| `--artist / --title` | 手動で指定（推測がうまくいかないとき） |
| `--country JP,US` | 検索する iTunes ストア |
| `--no-cover / --no-lyrics` | ジャケット / 歌詞を取得しない |
| `--embed-synced` | タイムスタンプ付き歌詞をそのままタグに埋め込む（Poweramp・MusicBee 等向け） |
| `--no-lrc` | `.lrc` ファイルを作らない |
| `--cover-file` | ジャケットを `<ファイル名>.jpg` としても保存 |
| `--json` | 結果を JSON で出力 |
| `-v` | 推測した検索語なども表示 |

## ファイル名にも手がかりがない場合（音声指紋）

`track01.mp3` のように **ファイル名からもタグからも曲が分からない** 場合は、音そのものから曲を特定する
AcoustID（音声指紋）を使えます。設定されていれば自動で使われます。

1. 指紋の計算: **chromaprint 対応の ffmpeg が入っていればそのまま使えます**（`ffmpeg -muxers` に `chromaprint` があれば OK）。
   無い場合は Chromaprint の `fpcalc.exe`（https://acoustid.org/chromaprint ）を PATH に置いてください
2. https://acoustid.org/new-application でアプリを登録して **アプリケーション用の API キー** を取得（無料）。
   ※ https://acoustid.org/api-key に表示される「ユーザー用 API キー」（指紋の投稿用）では検索できません
3. キーを保存（`%APPDATA%\MusicDetector\config.json` に保存されます。環境変数 `ACOUSTID_API_KEY` でも可）:

```powershell
.venv\Scripts\musicdetector.exe --set-acoustid-key "取得したキー"
```

※ AcoustID に登録されていない曲は見つかりません。

## 注意

- 誤認識を防ぐため、既定ではプレビューのみ・空欄だけを埋める動作です。大量のファイルに使う前にプレビューで確認してください。
- MusicBrainz にはまとめて大量に問い合わせる場合、連絡先を User-Agent に含めることが推奨されています。
  必要なら環境変数 `MUSICDETECTOR_CONTACT` に URL かメールアドレスを設定してください。

## ライセンス

[MIT License](LICENSE)
