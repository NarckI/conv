"""The optional Tk window. All Tk calls stay on the main thread."""
from __future__ import annotations

import os
import subprocess
import tkinter as tk
from collections import Counter
from pathlib import Path
from tkinter import filedialog, font, messagebox, ttk

from tkinterdnd2 import COPY, DND_FILES, REFUSE_DROP

from .cli import unique
from .gui import Conversion, common_targets
from .system import MACOS, WINDOWS, find

INK, MUTED, LINE = "#152b3c", "#51677a", "#d5dfe6"
ACCENT, TINT, ERROR = "#006e66", "#edf9f6", "#ae382c"


def open_folder(folder: Path):
    if not folder.is_dir():
        raise OSError("The result folder no longer exists.")
    if WINDOWS:
        os.startfile(folder)
    else:
        tool = "open" if MACOS else "xdg-open"
        subprocess.Popen([find(tool) or tool, str(folder)])


def style_window():
    style = ttk.Style()
    style.theme_use("clam")
    body = font.nametofont("TkDefaultFont")
    bold = (body.actual("family"), body.actual("size"), "bold")
    style.configure(".", background="white", foreground=INK, bordercolor=LINE,
                    lightcolor="white", darkcolor="white", focuscolor=ACCENT)
    style.configure("Title.TLabel", font=(bold[0], 17, "bold"))
    style.configure("TButton", padding=(12, 7), width=0, font=bold)
    style.map("TButton", background=[("active", TINT)], foreground=[("disabled", "#8796a3")])
    style.configure("Action.TButton", foreground="white", background=ACCENT, padding=(22, 9), relief="flat")
    style.map("Action.TButton", foreground=[("disabled", "#eef3f6")],
              background=[("disabled", "#80949e"), ("active", "#00544d")])
    style.configure("TCheckbutton", indicatorbackground="white", indicatorforeground=ACCENT)
    style.map("TCheckbutton", background=[("active", "white")])
    style.configure("TEntry", padding=7)
    style.configure("TCombobox", padding=7, arrowsize=16)
    for name in ("TEntry", "TCombobox"):
        style.map(name, fieldbackground=[("disabled", "#f6f8fa"), ("readonly", "white")])
    style.configure("Treeview", rowheight=body.metrics("linespace") + 16)
    style.configure("Treeview.Heading", background="#f3f6f9", foreground=MUTED, font=bold,
                    padding=(6, 7), relief="flat")
    style.map("Treeview", background=[("selected", "#d6efea")], foreground=[("selected", INK)])
    style.configure("Horizontal.TProgressbar", background=ACCENT, troughcolor="#e4ecef",
                    bordercolor="#e4ecef", lightcolor=ACCENT, darkcolor=ACCENT, arrowsize=6)


class Window:
    def __init__(self, root, router, files=()):
        self.root, self.router = root, router
        self.files = []
        self.folder = None
        self.job = None
        self.closing = False
        self.replace = tk.BooleanVar()
        self.destination = tk.StringVar()
        self.details = {}

        root.title("conv · File converter")
        root.configure(background="white")
        root.minsize(600, 440)
        style_window()
        panel = ttk.Frame(root, padding=(24, 20))
        panel.pack(fill="both", expand=True)
        panel.columnconfigure(0, weight=1)
        panel.rowconfigure(1, weight=1)

        header = ttk.Frame(panel)
        header.grid(sticky="ew", pady=(0, 16))
        logo = tk.Canvas(header, width=34, height=34, background=ACCENT, highlightthickness=0)
        logo.pack(side="left", padx=(0, 11))
        for x, y in [(7, 12), (27, 22)]:
            logo.create_line(x, y, 34 - x, y, fill="white", width=2, arrow="last", arrowshape=(6, 7, 4))
        ttk.Label(header, text="File converter", style="Title.TLabel").pack(side="left")
        self.add = ttk.Button(header, text="Add files…", command=self.choose_files)
        self.add.pack(side="right")
        self.clear = ttk.Button(header, text="Clear", command=lambda: self.set_files([]))
        self.remove = ttk.Button(header, text="Remove", command=self.remove_files)

        self.file_list(panel)
        self.settings(panel)
        footer = ttk.Frame(panel)
        footer.grid(row=4, column=0, sticky="ew")
        self.action = ttk.Button(footer, text="Convert", style="Action.TButton", command=self.run_or_cancel)
        self.action.pack(side="right")
        self.open = ttk.Button(footer, text="Open folder", command=self.show_folder)
        self.summary = ttk.Label(footer, foreground=MUTED, wraplength=320)
        self.summary.pack(side="left")

        root.drop_target_register(DND_FILES)
        root.dnd_bind("<<DropEnter>>", self.drag)
        root.dnd_bind("<<DropPosition>>", lambda e: REFUSE_DROP if self.job else COPY)
        root.dnd_bind("<<DropLeave>>", lambda e: self.empty.configure(background=TINT))
        root.dnd_bind("<<Drop>>", self.drop)
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.set_files([])
        self.add_files(files)

    def file_list(self, panel):
        box = ttk.Frame(panel)
        box.grid(row=1, sticky="nsew")
        self.table = table = ttk.Treeview(box, columns=("name", "status", "detail"), show="headings", height=6)
        for name, title, width in [("name", "File", 252), ("status", "Status", 118), ("detail", "Details", 230)]:
            table.heading(name, text=title, anchor="w")
            table.column(name, width=width, stretch=name != "status")
        scroll = ttk.Scrollbar(box, command=table.yview)
        table.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        table.pack(fill="both", expand=True)
        for status, color in [("Failed", ERROR), ("Warning", "#955313"), ("Done", ACCENT),
                              ("Cancelled", MUTED), ("Converting", "#1459ad")]:
            table.tag_configure(status, foreground=color)
        table.bind("<<TreeviewSelect>>", self.enable_remove)
        table.bind("<Delete>", self.remove_files)
        table.bind("<Double-1>", self.show_details)
        table.bind("<Return>", self.show_details)

        self.empty = tk.Canvas(box, background=TINT, highlightthickness=1, highlightbackground="#9bcfc6",
                               width=1, height=1, cursor="hand2")
        self.empty.bind("<Configure>", self.draw_drop_zone)
        self.empty.bind("<Button-1>", self.choose_files)
        self.hint = ttk.Label(panel, foreground=MUTED)
        self.hint.grid(row=2, sticky="w", pady=(7, 16))

    def draw_drop_zone(self, event):
        canvas = self.empty
        canvas.delete("all")
        x, y = event.width // 2, event.height // 2
        canvas.create_line(x, y - 50, x, y - 19, fill=ACCENT, width=3, arrow="last", arrowshape=(9, 11, 6))
        canvas.create_line(x - 20, y - 21, x - 20, y - 10, x + 20, y - 10, x + 20, y - 21, fill=ACCENT, width=3)
        canvas.create_text(x, y + 20, text="Drop files here", font="TkHeadingFont 15 bold", fill=INK)
        canvas.create_text(x, y + 49, text="or click to choose files", fill=MUTED)

    def settings(self, panel):
        form = ttk.Frame(panel)
        form.grid(row=3, sticky="ew", pady=(0, 16))
        form.columnconfigure(1, weight=1)
        ttk.Label(form, text="Convert to").grid(row=0, column=0, sticky="w", pady=(0, 5))
        ttk.Label(form, text="Save in").grid(row=0, column=1, sticky="w", padx=16, pady=(0, 5))
        self.format = ttk.Combobox(form, width=13, state="readonly")
        self.format.grid(row=1, column=0, sticky="ew")
        self.format.bind("<<ComboboxSelected>>", self.ready)
        self.path = ttk.Entry(form, state="readonly", textvariable=self.destination, width=18)
        self.path.grid(row=1, column=1, sticky="ew", padx=(16, 8))
        self.browse = ttk.Button(form, text="Browse…", command=self.choose_folder)
        self.browse.grid(row=1, column=2)
        self.overwrite = ttk.Checkbutton(form, text="Replace existing files", variable=self.replace)
        self.overwrite.grid(row=2, column=1, columnspan=2, sticky="w", padx=14, pady=(10, 0))
        self.progress = ttk.Progressbar(form, length=1)
        self.progress.grid(row=3, columnspan=3, sticky="ew", pady=(15, 0))

    def drag(self, event):
        if self.job:
            return REFUSE_DROP
        self.empty.configure(background="#d4f3eb")
        return COPY

    def drop(self, event):
        self.empty.configure(background=TINT)
        if self.job:
            return REFUSE_DROP
        self.add_files(map(Path, self.root.tk.splitlist(event.data)))
        return COPY

    def choose_files(self, event=None):
        self.add_files(map(Path, filedialog.askopenfilenames(parent=self.root, title="Choose files")))

    def add_files(self, paths):
        valid, skipped = [], []
        for path in paths:
            if os.path.isfile(path):
                valid.append(path.absolute())
            else:
                skipped.append(path.name)
        files = unique(self.files + valid)
        if files != self.files:
            self.set_files(files)
        if skipped:
            messagebox.showwarning("Could not add files", "Choose files that exist. Folders are skipped.\n\n"
                                   + "\n".join(skipped[:5]), parent=self.root)

    def enable_remove(self, event=None):
        self.remove.configure(state="normal" if self.table.selection() and not self.job else "disabled")

    def remove_files(self, event=None):
        if not self.job:
            selected = set(self.table.selection())
            self.set_files([f for f in self.files if str(f) not in selected])

    def set_files(self, files):
        self.files = files
        self.table.delete(*self.table.get_children())
        for f in files:
            self.table.insert("", "end", iid=str(f), values=(f.name, "Ready", ""))
        if files:
            self.empty.place_forget()
            self.clear.pack(side="right", padx=8)
            self.remove.pack(side="right")
            if not self.folder:
                self.set_folder(files[0].parent)
        else:
            self.clear.pack_forget()
            self.remove.pack_forget()
            self.empty.place(relwidth=1, relheight=1)
            self.set_folder(None)
        choices = common_targets(self.router, files)
        self.format.configure(values=choices, state="readonly" if choices else "disabled")
        if self.format.get() not in choices:
            prompt = "Choose format" if choices else ""
            self.format.set(choices[0] if len(choices) == 1 else prompt)
        self.ready()

    def set_folder(self, folder):
        self.folder = folder
        shown = folder
        if folder and not WINDOWS and folder.is_relative_to(Path.home()):
            shown = Path("~") / folder.relative_to(Path.home())
        self.destination.set(str(shown) if shown else "")
        self.path.xview_moveto(1)

    def choose_folder(self):
        path = filedialog.askdirectory(parent=self.root, title="Save in", initialdir=self.folder)
        if path:
            self.set_folder(Path(path))
            self.ready()

    def ready(self, event=None):
        self.open.pack_forget()
        self.enable_remove()
        self.replace.set(False)
        self.progress.configure(value=0, maximum=max(1, len(self.files)))
        if self.details:
            for f in self.files:
                self.table.item(str(f), values=(f.name, "Ready", ""), tags=())
            self.details.clear()
        state = "normal" if self.format.current() >= 0 else "disabled"
        self.action.configure(state=state)
        self.overwrite.configure(state=state)
        self.hint.configure(text="Double-click a file for details." if self.files else
                            "Only formats available for every file will appear below.")
        if self.files and not self.format["values"]:
            text = ("No converter available for this file." if len(self.files) == 1 else
                    "No shared format. Remove a file to continue.")
            self.summary.configure(text=text, foreground=ERROR)
        else:
            count = len(self.files)
            text = f"{count} file{'s' if count != 1 else ''} ready" if count else "Add files to get started."
            self.summary.configure(text=text, foreground=MUTED)

    def busy(self, running):
        for widget in (self.add, self.clear, self.browse, self.overwrite):
            widget.configure(state="disabled" if running else "normal")
        self.enable_remove()
        self.format.configure(state="disabled" if running else "readonly")
        self.action.configure(text="Cancel" if running else "Convert", state="normal")

    def run_or_cancel(self):
        if self.job:
            self.cancel()
            return
        try:
            self.job = Conversion(self.router, self.files, self.format.get(), self.folder, self.replace.get())
        except (OSError, RuntimeError) as e:
            messagebox.showerror("Could not start conversion", str(e), parent=self.root)
            return
        self.busy(True)
        self.open.pack_forget()
        self.progress.configure(value=0)
        self.summary.configure(text="Starting…", foreground=MUTED)
        for src in self.files:
            self.update_row(src, "Waiting", "")
        self.root.after(50, self.poll)

    def update_row(self, src, status, detail):
        if status == "Failed":
            detail = detail.replace("use -y to overwrite", "select Replace existing files to overwrite")
            detail = detail.replace("another folder (-o)", "another folder")
        self.details[src] = (status, detail)
        shown = detail.split("\n", 1)[0]
        if status == "Failed":
            if "already exists (" in detail:
                shown = "Output already exists"
            elif "would write the same file" in detail:
                shown = "Duplicate output name"
            else:
                shown = shown.replace(str(self.folder) + os.sep, "")
        self.table.item(str(src), values=(src.name, status, shown), tags=(status,))
        if status == "Converting":
            self.table.see(str(src))

    def poll(self):
        updates, finished = self.job.poll()
        for update in updates:
            self.update_row(*update)
        cancelled = self.job.stop.is_set()
        if finished:
            self.job = None
            if self.closing:
                self.root.destroy()
                return
            remaining = ("Cancelled", "") if cancelled else ("Failed", "The converter stopped unexpectedly.")
            for src, (status, _) in self.details.items():
                if status in ("Waiting", "Converting"):
                    self.update_row(src, *remaining)
            self.busy(False)
            self.replace.set(False)
        counts = Counter(status for status, _ in self.details.values())
        saved = counts["Done"] + counts["Warning"]
        self.progress.configure(value=saved + counts["Failed"])
        if finished:
            parts = [f"{saved} converted"]
            for status in ("Warning", "Failed", "Cancelled"):
                if counts[status]:
                    label = "with warnings" if status == "Warning" else status.lower()
                    parts.append(f"{counts[status]} {label}")
            self.summary.configure(text=" · ".join(parts), foreground=ERROR if counts["Failed"] else ACCENT)
            if saved:
                self.open.pack(side="right", padx=10)
        else:
            if not cancelled:
                self.summary.configure(text=f"{saved + counts['Failed']} of {len(self.files)} finished")
            self.root.after(50, self.poll)

    def show_details(self, event):
        if self.table.focus():
            src = Path(self.table.focus())
            status, detail = self.details.get(src, ("Ready", ""))
            messagebox.showinfo(status, f"{src}\n\n{detail}".strip(), parent=self.root)

    def show_folder(self):
        try:
            open_folder(self.folder)
        except OSError as e:
            messagebox.showerror("Could not open the folder", str(e), parent=self.root)

    def cancel(self):
        self.job.stop.set()
        self.action.configure(state="disabled")
        self.summary.configure(text="Cancelling…")

    def close(self):
        if self.job:
            self.closing = True
            self.cancel()
        else:
            self.root.destroy()
