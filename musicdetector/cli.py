"""Command line interface."""

from __future__ import annotations

import argparse
import json
import os
import sys

from . import __version__, config, core, sources
from .local import iter_audio_files, read_local
from .textutil import norm


def _setup_console():
    for s in (sys.stdout, sys.stderr):
        try:
            s.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="musicdetector",
        description="ファイル名やタグから曲を特定し、メタタグ・ジャケット・歌詞をネットから取得します。"
                    "既定はプレビューのみ。--write で実際に書き込みます。",
    )
    p.add_argument("paths", nargs="*", help="音楽ファイルまたはフォルダ")
    p.add_argument("--set-acoustid-key", metavar="KEY",
                   help="AcoustID の API キーを設定ファイルに保存して終了")
    p.add_argument("-r", "--recursive", action="store_true", help="フォルダを再帰的に処理")
    p.add_argument("-w", "--write", action="store_true", help="タグをファイルに書き込む")
    p.add_argument("-i", "--interactive", action="store_true",
                   help="1曲ずつ確認してから書き込む (--write を含む)")
    p.add_argument("-f", "--force", action="store_true",
                   help="既存のタグ/ジャケット/歌詞も上書きする (既定は空欄のみ埋める)")
    p.add_argument("--min-score", type=float, default=0.72,
                   help="この一致度未満の曲は書き込まない (0-1, 既定 0.72)")
    p.add_argument("--accept-title-only", action="store_true",
                   help="曲名だけで一致した(アーティスト未確認の)曲も確認なしで書き込む")
    p.add_argument("--country", default="JP,US",
                   help="iTunes ストアの国 (カンマ区切り, 既定 JP,US)")
    p.add_argument("--no-musicbrainz", action="store_true", help="MusicBrainz を使わない")
    p.add_argument("--no-cover", action="store_true", help="ジャケットを取得しない")
    p.add_argument("--no-lyrics", action="store_true", help="歌詞を取得しない")
    p.add_argument("--no-lrc", action="store_true",
                   help="同期歌詞があっても .lrc ファイルを作らない")
    p.add_argument("--embed-synced", action="store_true",
                   help="タイムスタンプ付き(LRC形式)の歌詞をタグに埋め込む")
    p.add_argument("--cover-file", action="store_true",
                   help="ジャケットを <曲名>.jpg として横に保存する")
    p.add_argument("--artist", help="アーティスト名を手動指定 (推測より優先)")
    p.add_argument("--title", help="曲名を手動指定 (推測より優先)")
    p.add_argument("--top", type=int, default=3, help="候補を何件表示するか (既定 3)")
    p.add_argument("--json", action="store_true", help="結果を JSON で出力")
    p.add_argument("-v", "--verbose", action="store_true", help="推測した検索語なども表示")
    p.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return p


def _fmt_dur(sec):
    if not sec:
        return "?"
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


def _opts(args) -> core.Options:
    return core.Options(
        force=args.force,
        countries=[c.strip() for c in args.country.split(",") if c.strip()],
        use_musicbrainz=not args.no_musicbrainz, cover=not args.no_cover,
        lyrics=not args.no_lyrics, lrc=not args.no_lrc, embed_synced=args.embed_synced,
        cover_file=args.cover_file)


def process(path: str, args, out) -> dict:
    res: dict = {"path": path, "status": "", "match": None, "candidates": [], "written": []}
    opts = _opts(args)
    info = read_local(path)
    if info.error:
        res["status"] = "unsupported"
        res["error"] = info.error
        out(f"  ✗ {info.error}")
        return res
    res["duration"] = info.duration
    cur = info.tags
    out(f"  現在のタグ: {cur.get('artist', '-')} / {cur.get('title', '-')}"
        f"  (長さ {_fmt_dur(info.duration)}, ジャケット{'あり' if info.has_cover else 'なし'},"
        f" 歌詞{'あり' if info.has_lyrics else 'なし'})")

    a = core.identify(path, opts, artist=args.artist, title=args.title, info=info,
                      log=(lambda s: out("  " + s)) if args.verbose else (lambda s: None))
    if a.fingerprint_error and not args.verbose:
        out(f"  指紋照合エラー (ファイル名で続行): {a.fingerprint_error}")
    if args.verbose:
        for q in a.queries:
            out(f"    推測[{q.source} {q.weight:.2f}]: {q}")
    if not a.queries:
        res["status"] = "no_query"
        out("  ✗ ファイル名にもタグにも手がかりがありません。音声指紋での判定が必要です"
            " (README 参照) か、--artist/--title で指定してください")
        return res
    ranked, best = a.ranked, a.best
    res["candidates"] = [{"artist": m.artist, "title": m.title, "album": m.album,
                          "score": round(m.score, 3), "source": m.source}
                         for m in ranked[: args.top]]
    if not best:
        res["status"] = "not_found"
        out("  ✗ 見つかりませんでした")
        return res

    for i, m in enumerate(ranked[: args.top]):
        mark = "→" if i == 0 else " "
        out(f"  {mark} {m.score:.2f}  {m.artist} - {m.title}  [{m.album or '-'}"
            f"{', ' + m.year if m.year else ''}] {_fmt_dur(m.duration)} ({m.source})")
    res["match"] = {**best.tag_dict(), "score": round(best.score, 3), "source": best.source,
                    "cover_url": best.cover_url}
    artist_confirmed = a.artist_confirmed()
    res["artist_confirmed"] = artist_confirmed
    for k in ("title", "artist"):
        if cur.get(k) and norm(cur[k]) != norm(getattr(best, k)):
            out(f"  ※ 既存の{k}「{cur[k]}」は検索結果「{getattr(best, k)}」と異なります"
                " (置き換えるなら --force)")

    if best.score < args.min_score:
        res["status"] = "low_confidence"
        out(f"  ! 一致度 {best.score:.2f} が --min-score {args.min_score} 未満のためスキップ。"
            " --artist/--title で指定するか --min-score を下げてください")
        return res

    ly = None
    if opts.lyrics:
        ly = core.fetch_lyrics(best, info.duration)
        if ly is None:
            out("  歌詞: 見つかりませんでした")
        elif ly.instrumental and not (ly.plain or ly.synced):
            out("  歌詞: インスト曲")
        else:
            n = len([ln for ln in (ly.synced or ly.plain or "").splitlines() if ln.strip()])
            out(f"  歌詞: {'同期あり' if ly.synced else '同期なし'} {n}行 (LRCLIB)")
        res["lyrics"] = None if ly is None else {
            "synced": bool(ly.synced), "plain": bool(ly.plain), "instrumental": ly.instrumental}

    plan = core.make_plan(a, best, ly, opts)
    items = plan.items()
    if not items and not opts.cover_file:
        res["status"] = "up_to_date"
        out("  ✓ 書き込む項目はありません (既存タグを保持。上書きは --force)")
        return res
    out(f"  書き込み項目: {', '.join(items)}")

    do_write = args.write or args.interactive
    if do_write and not artist_confirmed and not args.interactive and not args.accept_title_only:
        res["status"] = "needs_confirm"
        res["planned"] = items
        out("  ! ファイル名に曲名しかなく、アーティストを確認できません。同名の別の曲の可能性があるため"
            "書き込みません。-i で確認するか --artist で指定、または --accept-title-only を付けてください")
        return res
    if args.interactive:
        try:
            ans = input("  書き込みますか? [y/N] ").strip().lower()
        except EOFError:
            ans = ""
        do_write = ans in ("y", "yes")
    if not do_write:
        res["status"] = "preview"
        res["planned"] = items
        return res

    try:
        written = core.apply(a, best, ly, plan, opts, log=lambda s: out("  " + s))
    except Exception as e:
        res["status"] = "write_error"
        res["error"] = str(e)
        out(f"  ✗ 書き込み失敗: {e}")
        return res
    res["status"] = "written"
    res["written"] = written
    out(f"  ✓ 書き込み完了: {', '.join(written)}")
    return res


def main(argv=None) -> int:
    _setup_console()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.set_acoustid_key is not None:
        path = config.set("acoustid_api_key", args.set_acoustid_key.strip())
        print(f"AcoustID の API キーを保存しました: {path}")
        tool = sources.fingerprint_tool()
        print(f"指紋の計算に使うツール: {tool or '見つかりません (fpcalc か chromaprint 対応の ffmpeg が必要)'}")
        return 0
    if not args.paths:
        parser.error("音楽ファイルまたはフォルダを指定してください")
    files = list(iter_audio_files(args.paths, args.recursive))
    if not files:
        print("音楽ファイルが見つかりません", file=sys.stderr)
        return 1
    out = (lambda s: print(s, file=sys.stderr)) if args.json else print
    results = []
    for i, path in enumerate(files, 1):
        out(f"\n[{i}/{len(files)}] {path}")
        try:
            results.append(process(path, args, out))
        except KeyboardInterrupt:
            raise
        except Exception as e:  # keep going with the other files
            out(f"  ✗ エラー: {e}")
            results.append({"path": path, "status": "error", "error": str(e)})

    counts: dict[str, int] = {}
    for r in results:
        counts[r["status"]] = counts.get(r["status"], 0) + 1
    labels = {"written": "書き込み", "preview": "プレビュー", "up_to_date": "変更なし",
              "low_confidence": "一致度不足", "not_found": "未検出", "unsupported": "未対応",
              "error": "エラー", "write_error": "書き込み失敗", "no_query": "検索語なし",
              "needs_confirm": "要確認(曲名のみ一致)"}
    out("\n結果: " + ", ".join(f"{labels.get(k, k)} {v}" for k, v in counts.items()))
    if counts.get("preview"):
        out("※ プレビューのみです。書き込むには --write (確認しながらなら -i) を付けてください")
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
