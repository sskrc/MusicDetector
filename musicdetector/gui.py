"""Tkinter GUI: drop files, review matches, edit if needed, then write."""

from __future__ import annotations

import dataclasses
import io
import os
import queue
import sys
import threading
import tkinter as tk
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from tkinter import filedialog, messagebox, ttk
from typing import Optional

from . import __version__, config, core, sources
from .local import AUDIO_EXTS, iter_audio_files, read_local
from .models import Lyrics, Match
from .writer import lrc_to_plain

try:
    from PIL import Image, ImageTk
except ImportError:  # cover preview is optional
    Image = ImageTk = None

try:
    from tkinterdnd2 import DND_FILES, TkinterDnD
except ImportError:  # drag & drop is optional
    TkinterDnD = None

MIN_SCORE = 0.72
COVER_SIZE = 260
FORM_FIELDS = [("title", "曲名"), ("artist", "アーティスト"), ("album", "アルバム"),
               ("album_artist", "アルバムアーティスト"), ("year", "年"), ("genre", "ジャンル"),
               ("track_number", "トラック番号"), ("disc_number", "ディスク番号")]


PLAN_LABELS = {"title": "曲名", "artist": "アーティスト", "album": "アルバム",
               "album_artist": "アルバムアーティスト", "track_number": "トラック番号",
               "track_total": "トラック番号", "disc_number": "ディスク番号",
               "disc_total": "ディスク番号", "year": "年", "genre": "ジャンル",
               "cover": "ジャケット", "lyrics": "歌詞", ".lrc": ".lrc ファイル",
               "cover-file": "ジャケット画像ファイル"}


@dataclass
class Item:
    path: str
    status: str = "待機中"
    tag: str = ""  # row colour: ok / warn / err / done
    analysis: Optional[core.Analysis] = None
    match: Optional[Match] = None
    lyrics: Optional[Lyrics] = None
    cover: Optional[tuple] = None  # (bytes, mime)
    edits: dict = field(default_factory=dict)
    busy: bool = False
    note: str = ""

    @property
    def name(self) -> str:
        return os.path.basename(self.path)

    def confident(self) -> bool:
        return bool(self.match and self.analysis and self.match.score >= MIN_SCORE
                    and self.analysis.artist_confirmed(self.match))


def _fmt_dur(sec):
    if not sec:
        return "?"
    sec = int(round(sec))
    return f"{sec // 60}:{sec % 60:02d}"


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.items: dict[str, Item] = {}
        self.current: Optional[str] = None
        self.ui_q: queue.Queue = queue.Queue()
        self.search_pool = ThreadPoolExecutor(max_workers=2)   # batch identify
        self.action_pool = ThreadPoolExecutor(max_workers=2)   # clicks: candidates, writes
        self._cover_img = None

        root.title(f"MusicDetector {__version__}")
        root.geometry("1280x780")
        root.minsize(980, 600)
        self._style()
        self._build_toolbar()
        self._build_body()
        self._build_statusbar()
        if TkinterDnD is not None:
            root.drop_target_register(DND_FILES)
            root.dnd_bind("<<Drop>>", self._on_drop)
        root.after(100, self._poll)
        root.protocol("WM_DELETE_WINDOW", self._on_close)
        self._update_fp_label()

    # ------------------------------------------------------------------ layout

    def _style(self):
        st = ttk.Style(self.root)
        if "vista" in st.theme_names():
            st.theme_use("vista")
        family = "Yu Gothic UI" if sys.platform == "win32" else "TkDefaultFont"
        self.root.option_add("*Font", (family, 10))
        for name in ("TkDefaultFont", "TkTextFont", "TkHeadingFont", "TkMenuFont"):
            try:
                tk.font.nametofont(name).configure(family=family, size=10)
            except Exception:
                pass
        st.configure("Treeview", rowheight=26)
        st.configure("Big.TLabel", font=(family, 13, "bold"))
        st.configure("Muted.TLabel", foreground="#666")
        st.configure("Accent.TButton", font=(family, 10, "bold"))

    def _build_toolbar(self):
        bar = ttk.Frame(self.root, padding=(8, 8, 8, 4))
        bar.pack(fill="x")
        ttk.Button(bar, text="＋ ファイル", command=self._add_files).pack(side="left")
        ttk.Button(bar, text="＋ フォルダ", command=self._add_folder).pack(side="left", padx=4)
        ttk.Button(bar, text="リストを空にする", command=self._clear).pack(side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10)
        ttk.Button(bar, text="🔍 すべて検索", command=self._search_all).pack(side="left")
        ttk.Button(bar, text="選択を書き込み", command=self._write_selected,
                   style="Accent.TButton").pack(side="left", padx=4)
        ttk.Button(bar, text="確実な曲をすべて書き込み", command=self._write_confident).pack(side="left")
        ttk.Separator(bar, orient="vertical").pack(side="left", fill="y", padx=10)

        self.opt_force = tk.BooleanVar(value=False)
        self.opt_cover = tk.BooleanVar(value=True)
        self.opt_lyrics = tk.BooleanVar(value=True)
        self.opt_lrc = tk.BooleanVar(value=True)
        self.opt_synced = tk.BooleanVar(value=False)
        for text, var in (("既存タグも上書き", self.opt_force), ("ジャケット", self.opt_cover),
                          ("歌詞", self.opt_lyrics), (".lrc 作成", self.opt_lrc),
                          ("同期歌詞を埋め込む", self.opt_synced)):
            ttk.Checkbutton(bar, text=text, variable=var,
                            command=self._refresh_detail).pack(side="left", padx=3)
        ttk.Button(bar, text="設定", command=self._settings).pack(side="right")

    def _build_body(self):
        paned = ttk.PanedWindow(self.root, orient="horizontal")
        paned.pack(fill="both", expand=True, padx=8, pady=4)

        # left: file list
        left = ttk.Frame(paned)
        cols = ("status", "match", "album", "score")
        self.tree = ttk.Treeview(left, columns=cols, show="tree headings", selectmode="extended")
        self.tree.heading("#0", text="ファイル")
        self.tree.heading("status", text="状態")
        self.tree.heading("match", text="判定結果")
        self.tree.heading("album", text="アルバム")
        self.tree.heading("score", text="一致度")
        self.tree.column("#0", width=220, minwidth=120)
        self.tree.column("status", width=96, minwidth=80, stretch=False)
        self.tree.column("match", width=200, minwidth=120)
        self.tree.column("album", width=104, minwidth=80)
        self.tree.column("score", width=56, minwidth=50, stretch=False, anchor="e")
        self.tree.tag_configure("ok", foreground="#0a7d24")
        self.tree.tag_configure("warn", foreground="#b25e00")
        self.tree.tag_configure("err", foreground="#c0262d")
        self.tree.tag_configure("done", foreground="#1f5fbf")
        sb = ttk.Scrollbar(left, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        self.tree.bind("<<TreeviewSelect>>", self._on_select)
        self.tree.bind("<Delete>", lambda e: self._remove_selected())
        self.empty_hint = ttk.Label(
            left, style="Muted.TLabel", justify="center",
            text="ここに音楽ファイルやフォルダをドラッグ＆ドロップ\nまたは「＋ ファイル」「＋ フォルダ」"
            if TkinterDnD else "「＋ ファイル」「＋ フォルダ」で音楽ファイルを追加")
        self.empty_hint.place(relx=0.5, rely=0.45, anchor="center")
        paned.add(left, weight=3)

        # right: details
        right = ttk.Frame(paned, padding=(10, 0, 0, 0))
        paned.add(right, weight=2)
        top = ttk.Frame(right)
        top.pack(fill="x")
        self.cover_lbl = tk.Label(top, width=COVER_SIZE // 8, height=COVER_SIZE // 16,
                                  bg="#e9e9e9", text="ジャケット", fg="#888", relief="flat")
        self.cover_lbl.pack(side="left", anchor="n")
        info = ttk.Frame(top, padding=(12, 0, 0, 0))
        info.pack(side="left", fill="both", expand=True)
        self.d_title = ttk.Label(info, text="", style="Big.TLabel", wraplength=300)
        self.d_title.pack(anchor="w")
        self.d_file = ttk.Label(info, text="ファイルを選択してください", style="Muted.TLabel",
                                wraplength=300)
        self.d_file.pack(anchor="w", pady=(2, 6))
        self.d_current = ttk.Label(info, text="", wraplength=300, justify="left")
        self.d_current.pack(anchor="w")
        self.d_note = ttk.Label(info, text="", wraplength=300, justify="left", foreground="#b25e00")
        self.d_note.pack(anchor="w", pady=(6, 0))
        self.d_plan = ttk.Label(info, text="", wraplength=300, justify="left", style="Muted.TLabel")
        self.d_plan.pack(anchor="w", pady=(6, 0))
        wrapped = (self.d_title, self.d_file, self.d_current, self.d_note, self.d_plan)
        info.bind("<Configure>", lambda e: [w.config(wraplength=max(120, e.width - 16))
                                            for w in wrapped])

        nb = ttk.Notebook(right)
        nb.pack(fill="both", expand=True, pady=(10, 0))

        # tab 1: tags form
        form = ttk.Frame(nb, padding=8)
        nb.add(form, text="タグ (編集可)")
        self.form_vars: dict[str, tk.StringVar] = {}
        for r, (key, label) in enumerate(FORM_FIELDS):
            ttk.Label(form, text=label).grid(row=r, column=0, sticky="w", pady=2)
            v = tk.StringVar()
            ttk.Entry(form, textvariable=v).grid(row=r, column=1, sticky="ew", pady=2)
            self.form_vars[key] = v
        form.columnconfigure(1, weight=1)
        ttk.Button(form, text="このファイルに書き込み", style="Accent.TButton",
                   command=self._write_current).grid(row=len(FORM_FIELDS), column=1,
                                                     sticky="e", pady=(8, 0))

        # tab 2: candidates + manual search
        cand = ttk.Frame(nb, padding=8)
        nb.add(cand, text="候補・手動検索")
        self.cand_list = tk.Listbox(cand, height=8, activestyle="none", exportselection=False)
        self.cand_list.pack(fill="both", expand=True)
        self.cand_list.bind("<<ListboxSelect>>", self._on_candidate)
        ms = ttk.LabelFrame(cand, text="見つからない・違うときは手動で検索", padding=6)
        ms.pack(fill="x", pady=(8, 0))
        self.ms_artist = tk.StringVar()
        self.ms_title = tk.StringVar()
        ttk.Label(ms, text="アーティスト").grid(row=0, column=0, sticky="w")
        ttk.Entry(ms, textvariable=self.ms_artist).grid(row=0, column=1, sticky="ew", padx=4)
        ttk.Label(ms, text="曲名").grid(row=1, column=0, sticky="w")
        e = ttk.Entry(ms, textvariable=self.ms_title)
        e.grid(row=1, column=1, sticky="ew", padx=4, pady=2)
        e.bind("<Return>", lambda ev: self._manual_search())
        ttk.Button(ms, text="検索", command=self._manual_search).grid(row=0, column=2, rowspan=2,
                                                                     sticky="ns")
        ms.columnconfigure(1, weight=1)

        # tab 3: lyrics
        lyf = ttk.Frame(nb, padding=8)
        nb.add(lyf, text="歌詞")
        self.ly_info = ttk.Label(lyf, text="", style="Muted.TLabel")
        self.ly_info.pack(anchor="w")
        self.ly_text = tk.Text(lyf, wrap="word", height=10, relief="flat", bg="#fafafa",
                               padx=6, pady=6)
        lsb = ttk.Scrollbar(lyf, orient="vertical", command=self.ly_text.yview)
        self.ly_text.configure(yscrollcommand=lsb.set, state="disabled")
        self.ly_text.pack(side="left", fill="both", expand=True)
        lsb.pack(side="right", fill="y")

    def _build_statusbar(self):
        bar = ttk.Frame(self.root, padding=(8, 2, 8, 6))
        bar.pack(fill="x")
        self.status = ttk.Label(bar, text="準備完了")
        self.status.pack(side="left")
        self.fp_label = ttk.Label(bar, text="", style="Muted.TLabel")
        self.fp_label.pack(side="right")
        self.progress = ttk.Progressbar(bar, length=200, mode="determinate")
        self.progress.pack(side="right", padx=10)

    # ------------------------------------------------------------------ helpers

    def _opts(self) -> core.Options:
        return core.Options(force=self.opt_force.get(), cover=self.opt_cover.get(),
                            lyrics=self.opt_lyrics.get(), lrc=self.opt_lrc.get(),
                            embed_synced=self.opt_synced.get())

    def _ui(self, fn, *args):
        """Run fn on the Tk thread."""
        self.ui_q.put((fn, args))

    def _poll(self):
        try:
            while True:
                fn, args = self.ui_q.get_nowait()
                try:
                    fn(*args)
                except Exception as e:  # never let a UI update kill the loop
                    print("UI error:", e, file=sys.stderr)
        except queue.Empty:
            pass
        self._update_progress()
        self.root.after(80, self._poll)

    def _update_progress(self):
        total = len(self.items)
        busy = sum(1 for it in self.items.values() if it.busy)
        done = sum(1 for it in self.items.values() if it.status not in ("待機中", "検索中…"))
        self.progress["maximum"] = max(total, 1)
        self.progress["value"] = done
        if busy:
            self.status.config(text=f"処理中… {done}/{total}")

    def _update_fp_label(self):
        if sources.acoustid_key():
            tool = sources.fingerprint_tool()
            self.fp_label.config(text=f"音声指紋: 有効 ({tool})" if tool
                                 else "音声指紋: ffmpeg/fpcalc が見つかりません")
        else:
            self.fp_label.config(text="音声指紋: 無効 (設定から API キーを登録)")

    def _row(self, iid: str):
        it = self.items.get(iid)
        if not it or not self.tree.exists(iid):
            return
        m = it.match
        self.tree.item(iid, text=it.name, tags=(it.tag,), values=(
            it.status,
            f"{m.artist} - {m.title}" if m else "",
            (m.album or "") if m else "",
            f"{m.score:.2f}" if m else ""))
        if iid == self.current:
            self._refresh_detail()

    # ------------------------------------------------------------------ adding files

    def _add_paths(self, paths):
        added = []
        for p in iter_audio_files(paths, recursive=True):
            p = os.path.normpath(p)
            if p in self.items:
                continue
            if os.path.splitext(p)[1].lower() not in AUDIO_EXTS:
                continue
            self.items[p] = Item(path=p)
            self.tree.insert("", "end", iid=p, text=os.path.basename(p), values=("待機中", "", "", ""))
            added.append(p)
        if self.items:
            self.empty_hint.place_forget()
        if added:
            self.status.config(text=f"{len(added)} 曲を追加しました")
            self._search(added)

    def _add_files(self):
        exts = " ".join(f"*{e}" for e in sorted(AUDIO_EXTS))
        paths = filedialog.askopenfilenames(title="音楽ファイルを選択",
                                            filetypes=[("音楽ファイル", exts), ("すべて", "*.*")])
        if paths:
            self._add_paths(list(paths))

    def _add_folder(self):
        d = filedialog.askdirectory(title="フォルダを選択 (サブフォルダも含む)")
        if d:
            self._add_paths([d])

    def _on_drop(self, event):
        self._add_paths(list(self.root.tk.splitlist(event.data)))

    def _clear(self):
        if any(it.busy for it in self.items.values()):
            messagebox.showinfo("MusicDetector", "処理中です。終わってからやり直してください。")
            return
        self.tree.delete(*self.tree.get_children())
        self.items.clear()
        self.current = None
        self._refresh_detail()
        self.empty_hint.place(relx=0.5, rely=0.45, anchor="center")

    def _remove_selected(self):
        for iid in self.tree.selection():
            if not self.items[iid].busy:
                self.tree.delete(iid)
                del self.items[iid]
        if self.current not in self.items:
            self.current = None
            self._refresh_detail()

    # ------------------------------------------------------------------ searching

    def _search_all(self):
        self._search([iid for iid, it in self.items.items() if not it.busy])

    def _search(self, iids, artist=None, title=None):
        opts = self._opts()
        for iid in iids:
            it = self.items[iid]
            it.busy, it.status, it.tag, it.note = True, "検索中…", "", ""
            self._row(iid)
            self.search_pool.submit(self._identify_job, iid, opts, artist, title)

    def _identify_job(self, iid, opts, artist, title):
        it = self.items.get(iid)
        if it is None:
            return
        try:
            info = read_local(it.path)
            a = core.identify(it.path, opts, artist=artist, title=title, info=info)
            m = a.best
            ly = cover = None
            if m and m.score >= 0.5:
                if opts.lyrics:
                    ly = core.fetch_lyrics(m, info.duration)
                cover = sources.download_cover(m) if m.cover_url else None
            self._ui(self._identify_done, iid, a, m, ly, cover, None)
        except Exception as e:
            self._ui(self._identify_done, iid, None, None, None, None, str(e))

    def _identify_done(self, iid, a, m, ly, cover, err):
        it = self.items.get(iid)
        if it is None:
            return
        it.busy = False
        it.analysis, it.match, it.lyrics, it.cover, it.edits = a, m, ly, cover, {}
        if err:
            it.status, it.tag, it.note = "エラー", "err", err
        elif a.info.error:
            it.status, it.tag, it.note = "未対応", "err", a.info.error
        elif not a.queries:
            it.status, it.tag = "手がかりなし", "err"
            it.note = ("ファイル名・タグ・音声指紋のどれでも特定できませんでした。"
                       "「候補・手動検索」で曲名を入れて検索してください。")
        elif m is None:
            it.status, it.tag, it.note = "未検出", "err", "見つかりませんでした。手動検索を試してください。"
        elif m.score < MIN_SCORE:
            it.status, it.tag = "一致度不足", "warn"
            it.note = "一致度が低いです。候補を確認するか手動で検索してください。"
        elif not a.artist_confirmed(m):
            it.status, it.tag = "要確認", "warn"
            it.note = ("ファイル名に曲名しかなく、アーティストを確認できません。"
                       "同名の別の曲かもしれないので候補を確認してください。")
        else:
            it.status, it.tag = "一致", "ok"
        if a and a.fingerprint_error:
            it.note = (it.note + "\n" if it.note else "") + f"音声指紋エラー: {a.fingerprint_error}"
        self._row(iid)
        if not any(x.busy for x in self.items.values()):
            counts = {}
            for x in self.items.values():
                counts[x.status] = counts.get(x.status, 0) + 1
            self.status.config(text="完了: " + ", ".join(f"{k} {v}" for k, v in counts.items()))

    def _manual_search(self):
        if not self.current:
            return
        title = self.ms_title.get().strip()
        artist = self.ms_artist.get().strip() or None
        if not title and not artist:
            messagebox.showinfo("MusicDetector", "曲名かアーティスト名を入力してください。")
            return
        self._search([self.current], artist=artist, title=title or None)

    def _on_candidate(self, _ev=None):
        it = self.items.get(self.current or "")
        sel = self.cand_list.curselection()
        if not it or not it.analysis or not sel:
            return
        m = it.analysis.ranked[sel[0]]
        if m is it.match:
            return
        it.match, it.edits, it.lyrics, it.cover = m, {}, None, None
        it.status, it.tag = "選択済み", "ok"
        it.note = "候補から手動で選びました。"
        it.busy = True
        self._row(self.current)
        opts = self._opts()
        iid = self.current

        def job():
            ly = core.fetch_lyrics(m, it.analysis.info.duration) if opts.lyrics else None
            cover = sources.download_cover(m) if m.cover_url else None
            self._ui(self._candidate_done, iid, m, ly, cover)

        self.action_pool.submit(job)

    def _candidate_done(self, iid, m, ly, cover):
        it = self.items.get(iid)
        if not it or it.match is not m:
            return
        it.lyrics, it.cover, it.busy = ly, cover, False
        self._row(iid)

    # ------------------------------------------------------------------ details panel

    def _on_select(self, _ev=None):
        self._save_form()
        sel = self.tree.selection()
        self.current = sel[0] if len(sel) == 1 else (sel[0] if sel else None)
        self._refresh_detail(reset_form=True)

    def _save_form(self):
        it = self.items.get(self.current or "")
        if not it or not it.match:
            return
        for key, _ in FORM_FIELDS:
            val = self.form_vars[key].get().strip()
            orig = getattr(it.match, key)
            orig = "" if orig is None else str(orig)
            if val != orig:
                it.edits[key] = val
            else:
                it.edits.pop(key, None)

    def _effective_match(self, it: Item) -> Optional[Match]:
        if not it.match:
            return None
        changes = {}
        for k, v in it.edits.items():
            if k in ("track_number", "disc_number"):
                try:
                    changes[k] = int(v) if v else None
                except ValueError:
                    continue
            else:
                changes[k] = v or None
        return dataclasses.replace(it.match, **changes)

    def _refresh_detail(self, reset_form=False):
        it = self.items.get(self.current or "")
        if not it:
            self.d_title.config(text="")
            self.d_file.config(text="ファイルを選択してください")
            for w in (self.d_current, self.d_note, self.d_plan, self.ly_info):
                w.config(text="")
            self._set_cover(None)
            self.cand_list.delete(0, "end")
            self._set_lyrics("")
            for v in self.form_vars.values():
                v.set("")
            return
        m = it.match
        self.d_title.config(text=f"{m.artist} - {m.title}" if m else it.status)
        self.d_file.config(text=it.path)
        a = it.analysis
        if a and not a.info.error:
            t = a.info.tags
            self.d_current.config(text=(
                f"現在のタグ: {t.get('artist', '-')} / {t.get('title', '-')}\n"
                f"長さ {_fmt_dur(a.info.duration)}・ジャケット{'あり' if a.info.has_cover else 'なし'}"
                f"・歌詞{'あり' if a.info.has_lyrics else 'なし'}"))
        else:
            self.d_current.config(text="")
        self.d_note.config(text=it.note)

        if m and a:
            plan = core.make_plan(a, self._effective_match(it), it.lyrics, self._opts())
            items = [PLAN_LABELS.get(x, x) for x in plan.items()]
            self.d_plan.config(text=("書き込み予定: " + "・".join(dict.fromkeys(items))) if items
                               else "書き込む項目はありません (既存タグを保持。上書きは「既存タグも上書き」)")
        else:
            self.d_plan.config(text="")

        self._set_cover(it.cover[0] if it.cover else None,
                        "読み込み中…" if it.busy else ("ジャケットなし" if m else "ジャケット"))

        form_key = (self.current, id(it.match))
        if reset_form or form_key != getattr(self, "_form_key", None):
            self._form_key = form_key
            em = self._effective_match(it)
            for key, _ in FORM_FIELDS:
                val = getattr(em, key) if em else None
                self.form_vars[key].set("" if val is None else str(val))
            if a:
                q = next((q for q in a.queries if q.source == "manual"), None) or \
                    (a.queries[0] if a.queries else None)
                self.ms_artist.set((q.artist or "") if q else "")
                self.ms_title.set(q.title if q else "")

        self.cand_list.delete(0, "end")
        if a:
            for i, c in enumerate(a.ranked[:12]):
                self.cand_list.insert("end", f"{c.score:.2f}  {c.artist} - {c.title}  "
                                             f"[{c.album or '-'}{', ' + c.year if c.year else ''}]"
                                             f"  {_fmt_dur(c.duration)}  ({c.source})")
                if c is m:
                    self.cand_list.selection_set(i)

        ly = it.lyrics
        if it.busy and not ly:
            self.ly_info.config(text="読み込み中…")
            self._set_lyrics("")
        elif ly is None:
            self.ly_info.config(text="歌詞は見つかりませんでした" if m else "")
            self._set_lyrics("")
        elif ly.instrumental and not (ly.plain or ly.synced):
            self.ly_info.config(text="インスト曲 (歌詞なし)")
            self._set_lyrics("")
        else:
            self.ly_info.config(text=f"LRCLIB・{'同期歌詞あり' if ly.synced else '同期なし'}")
            self._set_lyrics(ly.plain or lrc_to_plain(ly.synced or ""))

    def _set_lyrics(self, text):
        self.ly_text.configure(state="normal")
        self.ly_text.delete("1.0", "end")
        self.ly_text.insert("1.0", text)
        self.ly_text.configure(state="disabled")

    def _set_cover(self, data: Optional[bytes], placeholder="ジャケット"):
        if data and Image is not None:
            try:
                img = Image.open(io.BytesIO(data))
                img.thumbnail((COVER_SIZE, COVER_SIZE))
                self._cover_img = ImageTk.PhotoImage(img)
                self.cover_lbl.config(image=self._cover_img, text="", width=COVER_SIZE,
                                      height=COVER_SIZE)
                return
            except Exception:
                pass
        self._cover_img = None
        self.cover_lbl.config(image="", text=placeholder, width=COVER_SIZE // 8,
                              height=COVER_SIZE // 16)

    # ------------------------------------------------------------------ writing

    def _write_current(self):
        if self.current:
            self._save_form()
            self._write([self.current], ask_low=True)

    def _write_selected(self):
        self._save_form()
        self._write(list(self.tree.selection()), ask_low=True)

    def _write_confident(self):
        self._save_form()
        iids = [iid for iid, it in self.items.items()
                if it.confident() and it.status in ("一致",) and not it.busy]
        if not iids:
            messagebox.showinfo("MusicDetector", "書き込める「一致」の曲がありません。\n"
                                "「要確認」「一致度不足」の曲は選んでから「選択を書き込み」してください。")
            return
        if messagebox.askyesno("MusicDetector", f"「一致」の {len(iids)} 曲に書き込みます。よろしいですか?"):
            self._write(iids, ask_low=False)

    def _write(self, iids, ask_low: bool):
        targets = [iid for iid in iids
                   if iid in self.items and self.items[iid].match and not self.items[iid].busy]
        if not targets:
            messagebox.showinfo("MusicDetector", "書き込める曲が選ばれていません (検索結果がある曲を選んでください)。")
            return
        unsure = [self.items[i] for i in targets if not self.items[i].confident()
                  and self.items[i].status != "選択済み" and not self.items[i].edits]
        if ask_low and unsure:
            names = "\n".join(f"・{it.name} → {it.match.artist} - {it.match.title}"
                              for it in unsure[:8])
            more = f"\n…ほか {len(unsure) - 8} 曲" if len(unsure) > 8 else ""
            if not messagebox.askyesno("確認", "次の曲は判定に自信がありません。このまま書き込みますか?\n\n"
                                       + names + more):
                return
        opts = self._opts()
        for iid in targets:
            it = self.items[iid]
            it.busy, it.status = True, "書き込み中…"
            self._row(iid)
            self.action_pool.submit(self._write_job, iid, self._effective_match(it), opts)

    def _write_job(self, iid, m: Match, opts):
        it = self.items.get(iid)
        if it is None:
            return
        try:
            a = it.analysis
            ly = it.lyrics
            if opts.lyrics and ly is None:
                ly = core.fetch_lyrics(m, a.info.duration)
            plan = core.make_plan(a, m, ly, opts)
            if not plan.items():
                self._ui(self._write_done, iid, [], None)
                return
            written = core.apply(a, m, ly, plan, opts, cover_data=it.cover)
            self._ui(self._write_done, iid, written, None)
        except Exception as e:
            self._ui(self._write_done, iid, None, str(e))

    def _write_done(self, iid, written, err):
        it = self.items.get(iid)
        if it is None:
            return
        it.busy = False
        if err:
            it.status, it.tag, it.note = "書き込み失敗", "err", err
        elif not written:
            it.status, it.tag, it.note = "変更なし", "done", "書き込む項目はありませんでした。"
        else:
            it.status, it.tag = "書き込み済み", "done"
            labels = [PLAN_LABELS.get(x, x) for x in written]
            it.note = "書き込みました: " + "・".join(dict.fromkeys(labels))
            if it.analysis:
                it.analysis.info = read_local(it.path)
        self._row(iid)
        if not any(x.busy for x in self.items.values()):
            n = sum(1 for x in self.items.values() if x.status == "書き込み済み")
            self.status.config(text=f"書き込み完了 (書き込み済み {n} 曲)")

    # ------------------------------------------------------------------ settings / close

    def _settings(self):
        win = tk.Toplevel(self.root)
        win.title("設定")
        win.transient(self.root)
        win.resizable(False, False)
        frm = ttk.Frame(win, padding=14)
        frm.pack(fill="both")
        ttk.Label(frm, text="AcoustID API キー (音声指紋で曲を特定するのに使います)").pack(anchor="w")
        key = tk.StringVar(value=config.load().get("acoustid_api_key", ""))
        ttk.Entry(frm, textvariable=key, width=40, show="•").pack(fill="x", pady=4)
        ttk.Label(frm, style="Muted.TLabel", justify="left",
                  text="https://acoustid.org/new-application で無料で取得できます。\n"
                       "※ アプリケーション用のキーが必要です (ユーザー用キーは不可)。").pack(anchor="w")
        tool = sources.fingerprint_tool()
        ttk.Label(frm, text=f"指紋の計算: {tool or '見つかりません (chromaprint 対応の ffmpeg か fpcalc が必要)'}"
                  ).pack(anchor="w", pady=(8, 0))

        def save():
            config.set("acoustid_api_key", key.get().strip())
            self._update_fp_label()
            win.destroy()

        btns = ttk.Frame(frm)
        btns.pack(fill="x", pady=(12, 0))
        ttk.Button(btns, text="保存", command=save, style="Accent.TButton").pack(side="right")
        ttk.Button(btns, text="キャンセル", command=win.destroy).pack(side="right", padx=6)
        win.grab_set()

    def _on_close(self):
        if any(it.busy for it in self.items.values()) and not messagebox.askyesno(
                "MusicDetector", "処理中の曲があります。終了しますか?"):
            return
        self.search_pool.shutdown(wait=False, cancel_futures=True)
        self.action_pool.shutdown(wait=False, cancel_futures=True)
        self.root.destroy()


def main(argv=None) -> int:
    if sys.platform == "win32":
        try:  # crisp text on high-DPI screens
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass
    import tkinter.font  # noqa: F401  (used in _style)
    root = TkinterDnD.Tk() if TkinterDnD is not None else tk.Tk()
    app = App(root)
    args = sys.argv[1:] if argv is None else argv
    if args:
        root.after(200, lambda: app._add_paths(args))
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
