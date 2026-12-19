"""The VST3 plug-in browser window (list, folders, favourites, search, drag into folders)."""
import os
import tkinter as tk
from tkinter import filedialog, simpledialog, ttk

import plugindb
import theme
from theme import C, FONT
from widgets import Btn, FlatMenu


class PluginBrowser:
    """VST3 browser: a full list, or expandable folders by vendor, category, install folder
    or the user's own folders, with favourites, search, hiding, and editable categories."""
    MODES = [("Flat", "flat"), ("Vendor", "vendor"), ("Category", "category"), ("Folder", "folder"),
             ("User", "user")]

    def __init__(self, app, btn):
        self.app, self.btn, self.db = app, btn, app.plugdb
        self.inst = getattr(btn, "instrument", False)
        if not self.db.paths:
            self.db.paths = plugindb.find_plugins(self.db.roots)
        self.iid_path = {}
        self._drag = None
        self._scan_seen = app.scan_state
        win = self.win = tk.Toplevel(app.root, bg=C["panel"])
        win.title(f"{btn.owner} – VST3 instrument (MIDI)" if self.inst
                  else f"{btn.owner} – insert {btn.i + 1}: plug-in")
        win.transient(app.root)
        win.geometry(f"{int(520 * theme.UI)}x{int(640 * theme.UI)}")
        win.minsize(int(380 * theme.UI), int(360 * theme.UI))
        win.protocol("WM_DELETE_WINDOW", self.close)

        top = tk.Frame(win, bg=C["panel"])
        top.pack(fill="x", padx=10, pady=(10, 4))
        tk.Label(top, text="Search", bg=C["panel"], fg=C["text"]).pack(side="left")
        self.q = tk.StringVar()
        ent = tk.Entry(top, textvariable=self.q, bg=C["black"], fg=C["text"], insertbackground=C["text"],
                       relief="flat")
        ent.pack(side="left", fill="x", expand=True, padx=6)
        self.q.trace_add("write", lambda *_: self.refill())

        modes = tk.Frame(win, bg=C["panel"])
        modes.pack(fill="x", padx=10, pady=(0, 6))
        tk.Label(modes, text="Sort by", bg=C["panel"], fg=C["dim"], font=(FONT, 8, "bold")).pack(side="left")
        self.mode_btns = {}
        for label, key in self.MODES:
            b = Btn(modes, label, lambda k=key: self.set_mode(k), font=(FONT, 8, "bold"), padx=6, pady=1)
            b.pack(side="left", padx=2)
            self.mode_btns[key] = b

        mid = tk.Frame(win, bg=C["panel"])
        mid.pack(fill="both", expand=True, padx=10)
        self.tree = ttk.Treeview(mid, columns=("info",), style="N.Treeview", selectmode="browse")
        self.tree.column("#0", width=int(300 * theme.UI), stretch=True)
        self.tree.column("info", width=int(160 * theme.UI), stretch=False)
        self.tree.tag_configure("folder", foreground=C["amber"], font=(FONT, 9, "bold"))
        self.tree.tag_configure("hidden", foreground=C["dim"])
        sb = ttk.Scrollbar(mid, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=sb.set)
        self.tree.pack(side="left", fill="both", expand=True)
        sb.pack(side="left", fill="y")
        self.tree.bind("<Double-Button-1>", self._double)
        self.tree.bind("<Return>", lambda e: self.load())
        self.tree.bind("<Button-3>", self._context)
        self.tree.bind("<ButtonPress-1>", self._press, add="+")
        self.tree.bind("<B1-Motion>", self._motion, add="+")
        self.tree.bind("<ButtonRelease-1>", self._release, add="+")
        self.tree.bind("<<TreeviewOpen>>", lambda e: self.win.after_idle(self._remember_open))
        self.tree.bind("<<TreeviewClose>>", lambda e: self.win.after_idle(self._remember_open))

        sf = tk.Frame(win, bg=C["panel"])
        sf.pack(fill="x", padx=10, pady=(6, 0))
        bf = tk.Frame(win, bg=C["panel"])
        bf.pack(fill="x", padx=10, pady=8)
        self.show_hidden = tk.BooleanVar(value=False)
        tk.Checkbutton(sf, text="Show hidden", variable=self.show_hidden, command=self.refill, bg=C["panel"],
                       fg=C["text"], selectcolor=C["black"], activebackground=C["panel"],
                       activeforeground=C["text"]).pack(side="left")
        self.info = tk.Label(sf, text="", bg=C["panel"], fg=C["dim"], font=(FONT, 8))
        self.info.pack(side="left", padx=8)
        tk.Label(sf, text="Right-click a plug-in to organise it", bg=C["panel"], fg=C["dim"],
                 font=(FONT, 8)).pack(side="right")
        Btn(bf, "Cancel", self.close).pack(side="right", padx=3)
        Btn(bf, "Load", self.load).pack(side="right", padx=3)
        Btn(bf, "Browse…", self.browse).pack(side="right", padx=3)
        Btn(bf, "Rescan", self.rescan).pack(side="right", padx=3)
        self.refill()
        ent.focus_set()
        self._poll()

    # ---------------------------------------------------------------- data
    @property
    def mode(self):
        return self.db.data.get("sort", "category")

    def set_mode(self, key):
        self._remember_open()
        self.db.data["sort"] = key
        self.refill()

    def _wanted(self):
        want = "instrument" if self.inst else "fx"
        hidden = set(self.db.data["hidden"])
        needle = self.q.get().strip().lower()
        out = []
        for p in self.db.paths:
            i = self.db.info(p)
            if i["kind"] != want or (p in hidden and not self.show_hidden.get()):
                continue
            if needle and needle not in i["name"].lower() and needle not in i["vendor"].lower() \
                    and needle not in i["category"].lower():
                continue
            out.append((p, i))
        return out

    def _folder(self, parent, key, label):
        iid = "F:" + key
        is_open = key in self.db.data.setdefault("open", {}).get(self.mode, []) or bool(self.q.get().strip())
        self.tree.insert(parent, "end", iid=iid, text="  " + label, open=is_open, tags=("folder",))
        return iid

    def _add(self, parent, p, i, info):
        iid = f"P{len(self.iid_path)}"
        self.iid_path[iid] = p
        tags = ("hidden",) if p in self.db.data["hidden"] else ()
        star = "★ " if p in self.db.data["favorites"] else ""
        self.tree.insert(parent, "end", iid=iid, text=star + i["name"], values=(info,), tags=tags)

    def refill(self):
        tree = self.tree
        sel = self.selected()
        tree.delete(*tree.get_children())
        self.iid_path.clear()
        mode = self.mode
        for k, b in self.mode_btns.items():
            b.set_on(k == mode)
        items = self._wanted()
        key_name = lambda pi: pi[1]["name"].lower()
        heading = {"flat": "Vendor", "vendor": "Category", "category": "Vendor", "folder": "Vendor",
                   "user": "Category"}[mode]
        tree.heading("#0", text="Plug-in")
        tree.heading("info", text=heading)
        info_of = (lambda i: i["category"]) if heading == "Category" else (lambda i: i["vendor"])
        favs = [pi for pi in items if pi[0] in self.db.data["favorites"]]
        if favs:
            f = self._folder("", "★", "★ Favorites")
            for p, i in sorted(favs, key=key_name):
                self._add(f, p, i, info_of(i))
        if mode == "flat":
            for p, i in sorted(items, key=key_name):
                self._add("", p, i, info_of(i))
        elif mode in ("vendor", "category"):
            groups = {}
            for p, i in items:
                groups.setdefault(i[mode], []).append((p, i))
            order = plugindb.INST_CATEGORIES if self.inst else plugindb.FX_CATEGORIES
            def gkey(g):
                if mode == "category":
                    return (g == "Other", order.index(g) if g in order else len(order), g.lower())
                return (g == "Unknown vendor", g.lower())
            for g in sorted(groups, key=gkey):
                f = self._folder("", f"{mode}:{g}", g)
                for p, i in sorted(groups[g], key=key_name):
                    self._add(f, p, i, info_of(i))
        elif mode == "folder":
            groups, loose = {}, []
            for p, i in items:
                rel = self._rel_dir(p)
                (groups.setdefault(rel, []) if rel else loose).append((p, i))
            for g in sorted(groups, key=str.lower):
                f = self._folder("", f"folder:{g}", g)
                for p, i in sorted(groups[g], key=key_name):
                    self._add(f, p, i, info_of(i))
            for p, i in sorted(loose, key=key_name):
                self._add("", p, i, info_of(i))
        else:  # user folders, then whatever isn't sorted yet
            folders = self.db.data["folders"]
            inside = set()
            for g in sorted(folders, key=str.lower):
                f = self._folder("", f"user:{g}", g)
                for p, i in sorted(((p, i) for p, i in items if p in folders[g]), key=key_name):
                    self._add(f, p, i, info_of(i))
                    inside.add(p)
            for p, i in sorted(((p, i) for p, i in items if p not in inside), key=key_name):
                self._add("", p, i, info_of(i))
        if sel is not None:
            for iid, p in self.iid_path.items():
                if p == sel:
                    tree.selection_set(iid)
                    tree.see(iid)
                    break
        self._update_info(len(items))

    def _rel_dir(self, p):
        d = os.path.dirname(p)
        for r in self.db.roots:
            try:
                rel = os.path.relpath(d, r)
            except ValueError:
                continue
            if not rel.startswith(".."):
                return "" if rel == "." else rel
        return d

    def _update_info(self, n=None):
        if n is not None:
            self._count = n
        st = self.app.scan_state
        txt = f"{self._count} plug-ins"
        if st is not None:
            txt += f"  ·  reading plug-in info {st[0]}/{st[1]}…" if st[1] else "  ·  reading plug-in info…"
        self.info.configure(text=txt)

    def _poll(self):
        if not self.win.winfo_exists():
            return
        st = self.app.scan_state
        if self._scan_seen is not None and st is None:
            self.refill()  # the scan has just finished: categories and vendors are final
        self._scan_seen = st
        self._update_info()
        self.win.after(400, self._poll)

    def _remember_open(self):
        try:
            opened = [iid[2:] for iid in self.tree.get_children("") if iid.startswith("F:")
                      and self.tree.item(iid, "open")]
        except tk.TclError:
            return
        if not self.q.get().strip():
            self.db.data.setdefault("open", {})[self.mode] = opened

    def selected(self):
        sel = self.tree.selection()
        return self.iid_path.get(sel[0]) if sel else None

    # ------------------------------------------------------------- actions
    def close(self):
        self._remember_open()
        self.db.save()
        self.win.destroy()

    def load(self, path=None):
        p = path or self.selected()
        if not p:
            return
        self.close()
        self.app.load_vst3_into(self.btn, p)

    def _double(self, e):
        iid = self.tree.identify_row(e.y)
        if iid in self.iid_path:
            self.load(self.iid_path[iid])
            return "break"

    def browse(self):
        p = filedialog.askopenfilename(parent=self.win, title="VST3 instrument" if self.inst else "VST3 plug-in",
                                       filetypes=[("VST3", "*.vst3"), ("All", "*.*")])
        if p:
            self.db.add_path(os.path.normpath(p))
            self.load(os.path.normpath(p))

    def rescan(self):
        self.db.paths = plugindb.find_plugins(self.db.roots)
        self.app.start_plugin_scan()
        self._scan_seen = self.app.scan_state
        self.refill()

    # --------------------------------------------------------- organising
    def _ask(self, title, prompt, initial=""):
        return simpledialog.askstring(title, prompt, initialvalue=initial, parent=self.win)

    def _context(self, e):
        iid = self.tree.identify_row(e.y)
        m = FlatMenu(self.win, tearoff=0)
        if iid in self.iid_path:
            self.tree.selection_set(iid)
            p = self.iid_path[iid]
            i = self.db.info(p)
            m.add_command(label=f"Load {i['name']}", command=lambda: self.load(p))
            m.add_separator()
            fav = p in self.db.data["favorites"]
            m.add_command(label="Remove from Favorites" if fav else "Add to Favorites",
                          command=lambda: (self.db.toggle("favorites", p), self.refill()))
            cats = FlatMenu(m, tearoff=0)
            known = plugindb.INST_CATEGORIES if self.inst else plugindb.FX_CATEGORIES
            extra = sorted({self.db.info(x)["category"] for x in self.db.paths} - set(known))
            for c in known + extra:
                cats.add_radiobutton(label=c, value=c, variable=tk.StringVar(value=i["category"]),
                                     command=lambda c=c: self._set(p, category=c))
            cats.add_separator()
            cats.add_command(label="New category…", command=lambda: self._new_category(p))
            cats.add_command(label="Automatic", command=lambda: self._reset(p, "category"))
            m.add_cascade(label="Category", menu=cats)
            m.add_command(label="Vendor…", command=lambda: self._edit_vendor(p, i["vendor"]))
            kind = FlatMenu(m, tearoff=0)
            kind.add_command(label="Effect", command=lambda: self._set(p, kind="fx"))
            kind.add_command(label="Instrument", command=lambda: self._set(p, kind="instrument"))
            m.add_cascade(label="Type", menu=kind)
            fm = FlatMenu(m, tearoff=0)
            for g in sorted(self.db.data["folders"], key=str.lower):
                fm.add_command(label=g, command=lambda g=g: self._move(p, g))
            if self.db.data["folders"]:
                fm.add_separator()
            fm.add_command(label="New folder…", command=lambda: self._move(p, self._new_folder()))
            if self.db.user_folder(p):
                fm.add_command(label="Take out of its folder", command=lambda: self._move(p, None))
            m.add_cascade(label="Move to folder (User)", menu=fm)
            hid = p in self.db.data["hidden"]
            m.add_command(label="Show" if hid else "Hide", command=lambda: (self.db.toggle("hidden", p), self.refill()))
        elif iid.startswith("F:user:"):
            g = iid[len("F:user:"):]
            m.add_command(label="New folder…", command=lambda: (self._new_folder(), self.refill()))
            m.add_command(label="Rename folder…", command=lambda: self._rename_folder(g))
            m.add_command(label="Delete folder", command=lambda: self._delete_folder(g))
        else:
            m.add_command(label="New folder (User view)…", command=lambda: (self._new_folder(), self.set_mode("user")))
        m.tk_popup(e.x_root, e.y_root)

    def _set(self, p, **kw):
        self.db.set_override(p, **kw)
        self.refill()

    def _reset(self, p, key):
        self.db.data["overrides"].get(p, {}).pop(key, None)
        self.db.save()
        self.refill()

    def _new_category(self, p):
        c = self._ask("Category", "New category name:")
        if c and c.strip():
            self._set(p, category=c.strip())

    def _edit_vendor(self, p, cur):
        v = self._ask("Vendor", "Vendor name:", cur)
        if v and v.strip():
            self._set(p, vendor=v.strip())

    def _new_folder(self):
        g = self._ask("New folder", "Folder name:")
        if g and g.strip():
            g = g.strip()
            self.db.data["folders"].setdefault(g, [])
            opened = self.db.data.setdefault("open", {}).setdefault("user", [])
            if "user:" + g not in opened:
                opened.append("user:" + g)
            self.db.save()
            return g
        return None

    def _move(self, p, g):
        if g is None and not self.db.user_folder(p):
            return
        self.db.move_to_folder(p, g)
        self.refill()

    def _rename_folder(self, g):
        n = self._ask("Rename folder", "New name:", g)
        if n and n.strip() and n.strip() != g:
            f = self.db.data["folders"]
            f[n.strip()] = f.pop(g, []) + f.get(n.strip(), [])
            self.db.save()
            self.refill()

    def _delete_folder(self, g):
        self.db.data["folders"].pop(g, None)  # its plug-ins go back to the unsorted list
        self.db.save()
        self.refill()

    # ------------------------------------------------- drag to a user folder
    def _press(self, e):
        iid = self.tree.identify_row(e.y)
        self._drag = iid if iid in self.iid_path and self.mode == "user" else None
        self._dragging = False

    def _motion(self, e):
        if self._drag and not self._dragging:
            self._dragging = True
            self.tree.configure(cursor="fleur")

    def _release(self, e):
        if not self._drag or not getattr(self, "_dragging", False):
            self._drag = None
            return
        self.tree.configure(cursor="")
        p = self.iid_path[self._drag]
        self._drag = None
        self._dragging = False
        tgt = self.tree.identify_row(e.y)
        if not tgt:
            folder = None
        elif tgt.startswith("F:"):
            folder = tgt
        else:
            folder = self.tree.parent(tgt) or None
        if folder == "F:★":
            if p not in self.db.data["favorites"]:
                self.db.toggle("favorites", p)
            self.refill()
        elif folder and folder.startswith("F:user:"):
            self._move(p, folder[len("F:user:"):])
        elif folder is None:
            self._move(p, None)


# ============================================================== application
