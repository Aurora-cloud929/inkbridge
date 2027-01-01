"""
Zero-external-dependency Tkinter desktop GUI for InkBridge (.app / .exe).
"""

from __future__ import annotations

import queue
import threading
from pathlib import Path
from typing import List

from . import __version__, convert
from .formats import FORMAT_EXTENSIONS, detect_format


def main() -> int:
    try:
        import tkinter as tk
        from tkinter import filedialog, messagebox, scrolledtext, ttk
    except Exception as exc:
        print(f"Tkinter GUI unavailable in this Python environment: {exc}")
        return 1

    root = tk.Tk()
    root.title(f"InkBridge v{__version__} — 华为笔记 ↔ GoodNotes 6 ↔ Notein ↔ StarNote ↔ OneNote")
    root.geometry("890x550")
    root.minsize(830, 480)

    files_var: List[Path] = []
    out_dir_var = tk.StringVar(value="")
    target_var = tk.StringVar(value="goodnotes")
    stroke_mode_var = tk.StringVar(value="vector")
    log_q: "queue.Queue[str]" = queue.Queue()
    running = {"active": False}

    def enqueue(msg: str) -> None:
        log_q.put(msg)

    def poll_log() -> None:
        while True:
            try:
                line = log_q.get_nowait()
            except queue.Empty:
                break
            log_box.configure(state="normal")
            log_box.insert("end", line + "\n")
            log_box.see("end")
            log_box.configure(state="disabled")
        root.after(120, poll_log)

    def refresh_file_list() -> None:
        listbox.delete(0, "end")
        for p in files_var:
            listbox.insert("end", str(p))
        count_lbl.configure(text=f"已选 {len(files_var)} 个文件")

    def add_files() -> None:
        chosen = filedialog.askopenfilenames(
            title="选择笔记文件 (.hinote / .goodnotes / .in / .note / .onenote.zip)",
            filetypes=[
                ("Supported Notebooks", "*.hinote *.hinote.bin *.goodnotes *.in *.note *.onenote.zip *.xml"),
                ("Huawei Notes", "*.hinote *.hinote.bin"),
                ("GoodNotes 6", "*.goodnotes"),
                ("Notein", "*.in"),
                ("StarNote", "*.note"),
                ("OneNote Kit / XML", "*.onenote.zip *.xml"),
                ("All Files", "*.*"),
            ],
        )
        for c in chosen:
            p = Path(c)
            if p not in files_var:
                files_var.append(p)
        refresh_file_list()

    def add_folder() -> None:
        folder = filedialog.askdirectory(title="选择包含笔记的文件夹")
        if not folder:
            return
        for p in sorted(Path(folder).rglob("*")):
            if not p.name.startswith("._") and p.is_file() and any(
                p.name.lower().endswith(suf) for suf in (".onenote.zip", ".hinote", ".hinote.bin", ".goodnotes", ".in", ".note")
            ):
                if p not in files_var:
                    files_var.append(p)
        refresh_file_list()

    def clear_files() -> None:
        files_var.clear()
        refresh_file_list()

    def choose_out_dir() -> None:
        folder = filedialog.askdirectory(title="选择输出目录（留空则输出到原文件同目录）")
        if folder:
            out_dir_var.set(folder)

    def start_convert() -> None:
        if running["active"]:
            return
        if not files_var:
            messagebox.showwarning("提示", "请先添加至少一个笔记文件。")
            return
        running["active"] = True
        convert_btn.configure(state="disabled")
        target_fmt = target_var.get()
        stroke_mode = stroke_mode_var.get()
        out_dir = Path(out_dir_var.get()).expanduser() if out_dir_var.get().strip() else None
        selected = list(files_var)

        def worker() -> None:
            ok_n = 0
            err_n = 0
            ext = FORMAT_EXTENSIONS[target_fmt]
            enqueue(f"=== 开始转换 ({len(selected)} 个文件 -> {target_fmt}) ===")
            if target_fmt == "onenote":
                enqueue("已导出为 OneNote 可编辑墨迹导入包 (.onenote.zip)。在 Windows 解压运行 Import.cmd 即可生成原生 .one 分区，也可直接转回其他 4 种格式。")
            for idx, src in enumerate(selected, 1):
                try:
                    src_fmt = detect_format(src)
                    stem = src.name
                    for suf in (".onenote.zip", ".hinote.bin", ".hinote", ".goodnotes", ".note", ".in", ".xml"):
                        if stem.lower().endswith(suf):
                            stem = stem[: -len(suf)]
                            break
                    if out_dir is not None:
                        out_dir.mkdir(parents=True, exist_ok=True)
                        dst = out_dir / f"{stem}{ext}"
                    else:
                        dst = src.with_name(f"{stem}{ext}")
                    if dst.resolve() == src.resolve():
                        dst = dst.with_name(f"{stem}_converted{ext}")
                    res = convert(
                        src,
                        target_fmt,
                        dst,
                        source_format=src_fmt,
                        stroke_mode=stroke_mode,
                        verify=True,
                    )
                    st = res["stats"]
                    enqueue(
                        f"[{idx}/{len(selected)}] OK  {src.name} ({src_fmt}->{target_fmt}) -> {dst.name} | "
                        f"页={st['pages']} 笔画={st['strokes']} 图={st['images']} PDF底图={st['pdf_bg_pages']} "
                        f"({st['size_mb']} MB, {res['elapsed_s']}s)"
                    )
                    for warning in res["warnings"]:
                        enqueue(f"  {warning}")
                    ok_n += 1
                except Exception as exc:
                    enqueue(f"[{idx}/{len(selected)}] ERR {src.name}: {exc}")
                    err_n += 1
            enqueue(f"=== 完成：成功 {ok_n}，失败 {err_n} ===")
            root.after(0, lambda: (convert_btn.configure(state="normal"), running.update(active=False)))

        threading.Thread(target=worker, daemon=True).start()

    # Layout
    pad = {"padx": 10, "pady": 6}
    top = ttk.Frame(root)
    top.pack(fill="x", **pad)
    ttk.Label(
        top,
        text="InkBridge — 五大主流手写笔记 20 向可编辑墨迹互转（华为笔记 ↔ GoodNotes 6 ↔ Notein ↔ StarNote ↔ OneNote）",
        font=("Helvetica", 12, "bold"),
    ).pack(anchor="w")

    btn_row = ttk.Frame(root)
    btn_row.pack(fill="x", **pad)
    ttk.Button(btn_row, text="添加文件...", command=add_files).pack(side="left", padx=(0, 6))
    ttk.Button(btn_row, text="添加文件夹...", command=add_folder).pack(side="left", padx=(0, 6))
    ttk.Button(btn_row, text="清空列表", command=clear_files).pack(side="left")
    count_lbl = ttk.Label(btn_row, text="已选 0 个文件")
    count_lbl.pack(side="right")

    listbox = tk.Listbox(root, height=8, selectmode="extended")
    listbox.pack(fill="both", expand=False, padx=10, pady=(0, 6))

    opts = ttk.LabelFrame(root, text="转换选项")
    opts.pack(fill="x", **pad)

    row1 = ttk.Frame(opts)
    row1.pack(fill="x", padx=8, pady=5)
    ttk.Label(row1, text="目标格式:").pack(side="left")
    for label, val in (
        ("GoodNotes 6 (.goodnotes)", "goodnotes"),
        ("华为笔记 (.hinote)", "hinote"),
        ("Notein 一笔记 (.in)", "notein"),
        ("StarNote (.note)", "starnote"),
        ("OneNote 导入包", "onenote"),
    ):
        ttk.Radiobutton(row1, text=label, value=val, variable=target_var).pack(side="left", padx=8)

    row2 = ttk.Frame(opts)
    row2.pack(fill="x", padx=8, pady=5)
    ttk.Label(row2, text="输出目录:").pack(side="left")
    ttk.Entry(row2, textvariable=out_dir_var).pack(side="left", fill="x", expand=True, padx=6)
    ttk.Button(row2, text="选择...", command=choose_out_dir).pack(side="left")

    action_row = ttk.Frame(root)
    action_row.pack(fill="x", **pad)
    convert_btn = ttk.Button(action_row, text="开始转换", command=start_convert)
    convert_btn.pack(side="left")
    ttk.Label(action_row, text="留空输出目录将保存到原文件同目录").pack(side="left", padx=12)

    log_box = scrolledtext.ScrolledText(root, height=11, state="disabled")
    log_box.pack(fill="both", expand=True, padx=10, pady=(0, 10))

    poll_log()
    root.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
