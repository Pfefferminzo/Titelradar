from __future__ import annotations

from pathlib import Path
import hashlib
import math
import queue
import subprocess
import tkinter as tk
from tkinter import messagebox, simpledialog, ttk

from .config import AppConfig
from .pipeline import ScanPipeline
from .storage import AuditStore


class AppGUI:
    def __init__(
        self,
        root: tk.Tk,
        cfg: AppConfig,
        store: AuditStore,
        pipeline: ScanPipeline,
        event_queue: "queue.Queue[str]",
    ) -> None:
        self.root = root
        self.cfg = cfg
        self.store = store
        self.pipeline = pipeline
        self.event_queue = event_queue

        self.root.title("Titelradar")
        self.root.geometry("1450x820")

        self.status_var = tk.StringVar(value="Bereit")
        self.preview_title_var = tk.StringVar(value="Keine Auswahl")
        self.preview_page_var = tk.StringVar(value="Seite -/-")
        self.preview_photo: tk.PhotoImage | None = None

        self._preview_row: object | None = None
        self._preview_current_page = 1
        self._preview_total_pages = 1

        self._build_layout()
        self.refresh_all()
        self._poll_events()

    def _build_layout(self) -> None:
        top = ttk.Frame(self.root)
        top.pack(fill=tk.X, padx=10, pady=8)

        ttk.Label(top, textvariable=self.status_var).pack(side=tk.LEFT)
        ttk.Button(top, text="Aktualisieren", command=self.refresh_all).pack(side=tk.RIGHT)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill=tk.BOTH, expand=True, padx=10, pady=8)

        self.inbox_frame = ttk.Frame(self.notebook)
        self.review_frame = ttk.Frame(self.notebook)
        self.processed_frame = ttk.Frame(self.notebook)
        self.error_frame = ttk.Frame(self.notebook)
        self.rejected_frame = ttk.Frame(self.notebook)
        self.correspondents_frame = ttk.Frame(self.notebook)

        self.notebook.add(self.inbox_frame, text="Inbox")
        self.notebook.add(self.review_frame, text="Review")
        self.notebook.add(self.processed_frame, text="Processed")
        self.notebook.add(self.error_frame, text="Error")
        self.notebook.add(self.rejected_frame, text="Rejected")
        self.notebook.add(self.correspondents_frame, text="Korrespondenten")

        self.inbox_tree = self._build_tree(self.inbox_frame, ("name", "size", "mtime"))
        self.processed_tree = self._build_tree(
            self.processed_frame,
            ("job_id", "source", "final_title", "final_path", "updated_at"),
        )
        self.processed_tree.configure(selectmode="extended")
        self._build_processed_actions(self.processed_frame)
        self.error_tree = self._build_tree(
            self.error_frame,
            ("job_id", "source", "error", "updated_at"),
        )
        self.rejected_tree = self._build_tree(
            self.rejected_frame,
            ("job_id", "source", "reason", "updated_at"),
        )
        self.correspondents_tree = self._build_tree(
            self.correspondents_frame,
            ("id", "name", "usage", "updated_at"),
        )

        self._build_review_area(self.review_frame)
        self._build_correspondent_actions(self.correspondents_frame)
        self._build_events_panel()

    def _build_review_area(self, parent: ttk.Frame) -> None:
        pane = ttk.Panedwindow(parent, orient=tk.HORIZONTAL)
        pane.pack(fill=tk.BOTH, expand=True)

        left = ttk.Frame(pane)
        right = ttk.Frame(pane)
        pane.add(left, weight=3)
        pane.add(right, weight=2)

        self.review_tree = self._build_tree(
            left,
            ("job_id", "source", "suggested", "confidence", "reasons"),
        )
        self.review_tree.bind("<<TreeviewSelect>>", self._on_review_selection_change)
        self._build_review_actions(left)

        self._build_review_preview(right)

    def _build_review_preview(self, parent: ttk.Frame) -> None:
        header = ttk.Frame(parent)
        header.pack(fill=tk.X, padx=8, pady=(8, 4))

        ttk.Label(header, text="Mini-Vorschau", font=("TkDefaultFont", 11, "bold")).pack(side=tk.LEFT)

        nav = ttk.Frame(header)
        nav.pack(side=tk.RIGHT)
        ttk.Button(nav, text="<", width=3, command=lambda: self._change_preview_page(-1)).pack(side=tk.LEFT, padx=2)
        ttk.Label(nav, textvariable=self.preview_page_var).pack(side=tk.LEFT, padx=4)
        ttk.Button(nav, text=">", width=3, command=lambda: self._change_preview_page(1)).pack(side=tk.LEFT, padx=2)

        title_row = ttk.Frame(parent)
        title_row.pack(fill=tk.X, padx=8, pady=(0, 4))
        ttk.Label(title_row, textvariable=self.preview_title_var).pack(side=tk.LEFT)

        self.preview_image_label = ttk.Label(parent, anchor=tk.CENTER)
        self.preview_image_label.pack(fill=tk.BOTH, expand=False, padx=8, pady=(0, 8))

        self.preview_text = tk.Text(parent, height=20, wrap=tk.WORD)
        self.preview_text.pack(fill=tk.BOTH, expand=True, padx=8, pady=(0, 8))
        self.preview_text.configure(state=tk.DISABLED)

    def _build_tree(self, parent: ttk.Frame, columns: tuple[str, ...]) -> ttk.Treeview:
        frame = ttk.Frame(parent)
        frame.pack(fill=tk.BOTH, expand=True)
        tree = ttk.Treeview(frame, columns=columns, show="headings", height=14)
        for c in columns:
            tree.heading(c, text=c)
            tree.column(c, width=220, anchor=tk.W)
        ybar = ttk.Scrollbar(frame, orient=tk.VERTICAL, command=tree.yview)
        tree.configure(yscroll=ybar.set)
        tree.pack(side=tk.LEFT, fill=tk.BOTH, expand=True)
        ybar.pack(side=tk.RIGHT, fill=tk.Y)
        return tree

    def _build_review_actions(self, parent: ttk.Frame) -> None:
        actions = ttk.Frame(parent)
        actions.pack(fill=tk.X, padx=4, pady=4)

        ttk.Button(actions, text="Approve", command=self._approve_selected).pack(side=tk.LEFT, padx=4)
        ttk.Button(actions, text="Reject", command=self._reject_selected).pack(side=tk.LEFT, padx=4)
        ttk.Button(actions, text="Retry OCR", command=self._retry_ocr_selected).pack(side=tk.LEFT, padx=4)
        ttk.Button(actions, text="Retry LLM", command=self._retry_llm_selected).pack(side=tk.LEFT, padx=4)

    def _build_processed_actions(self, parent: ttk.Frame) -> None:
        actions = ttk.Frame(parent)
        actions.pack(fill=tk.X, padx=4, pady=4)

        ttk.Button(
            actions,
            text="Löschen",
            command=self._delete_processed_selected,
        ).pack(side=tk.LEFT, padx=4)

    def _build_correspondent_actions(self, parent: ttk.Frame) -> None:
        actions = ttk.Frame(parent)
        actions.pack(fill=tk.X, padx=4, pady=4)

        ttk.Button(actions, text="Hinzufügen", command=self._add_correspondent).pack(side=tk.LEFT, padx=4)
        ttk.Button(actions, text="Umbenennen", command=self._rename_correspondent).pack(side=tk.LEFT, padx=4)
        ttk.Button(actions, text="Löschen", command=self._delete_correspondent).pack(side=tk.LEFT, padx=4)

    def _build_events_panel(self) -> None:
        panel = ttk.LabelFrame(self.root, text="Events")
        panel.pack(fill=tk.BOTH, expand=False, padx=10, pady=(0, 10))
        self.events = tk.Text(panel, height=8)
        self.events.pack(fill=tk.BOTH, expand=True)

    def refresh_all(self) -> None:
        self._refresh_inbox()
        self._refresh_review()
        self._refresh_processed()
        self._refresh_error()
        self._refresh_rejected()
        self._refresh_correspondents()

    def _refresh_inbox(self) -> None:
        self._clear_tree(self.inbox_tree)
        entries = sorted([p for p in self.cfg.paths.inbox.iterdir() if p.is_file()])
        for p in entries:
            stat = p.stat()
            self.inbox_tree.insert("", tk.END, values=(p.name, stat.st_size, int(stat.st_mtime)))

    def _refresh_review(self) -> None:
        self._clear_tree(self.review_tree)
        rows = self.store.list_by_status("review")
        for r in rows:
            self.review_tree.insert(
                "",
                tk.END,
                values=(
                    r["job_id"],
                    Path(r["source_path"]).name,
                    r["suggested_title"] or "",
                    f"{float(r['confidence'] or 0.0):.2f}",
                    r["reasons"] or "",
                ),
            )
        self._clear_preview()

    def _refresh_processed(self) -> None:
        self._clear_tree(self.processed_tree)
        rows = self.store.list_by_status("processed")
        for r in rows:
            self.processed_tree.insert(
                "",
                tk.END,
                values=(
                    r["job_id"],
                    r["source_name"],
                    r["final_title"] or "",
                    r["final_path"] or "",
                    r["updated_at"],
                ),
            )

    def _refresh_error(self) -> None:
        self._clear_tree(self.error_tree)
        rows = self.store.list_by_status("error")
        for r in rows:
            self.error_tree.insert(
                "",
                tk.END,
                values=(r["job_id"], r["source_name"], r["error"] or "", r["updated_at"]),
            )

    def _refresh_rejected(self) -> None:
        self._clear_tree(self.rejected_tree)
        rows = self.store.list_by_status("rejected")
        for r in rows:
            self.rejected_tree.insert(
                "",
                tk.END,
                values=(r["job_id"], r["source_name"], r["error"] or "", r["updated_at"]),
            )

    def _refresh_correspondents(self) -> None:
        self._clear_tree(self.correspondents_tree)
        rows = self.store.list_correspondents()
        for r in rows:
            self.correspondents_tree.insert(
                "",
                tk.END,
                values=(r.id, r.name, r.usage_count, r.updated_at),
            )

    @staticmethod
    def _clear_tree(tree: ttk.Treeview) -> None:
        for item in tree.get_children():
            tree.delete(item)

    def _selected_review_job_id(self, *, warn: bool = True) -> str | None:
        selected = self.review_tree.selection()
        if not selected:
            if warn:
                messagebox.showwarning("Review", "Bitte zuerst einen Review-Eintrag auswählen.")
            return None
        values = self.review_tree.item(selected[0], "values")
        if not values:
            return None
        return str(values[0])

    def _selected_correspondent_id(self) -> int | None:
        selected = self.correspondents_tree.selection()
        if not selected:
            messagebox.showwarning("Korrespondenten", "Bitte zuerst einen Eintrag auswählen.")
            return None
        values = self.correspondents_tree.item(selected[0], "values")
        if not values:
            return None
        return int(values[0])

    def _selected_processed_job_ids(self) -> list[str]:
        selected = self.processed_tree.selection()
        if not selected:
            messagebox.showwarning(
                "Processed",
                "Bitte zuerst mindestens ein verarbeitetes Dokument auswählen.",
            )
            return []
        out: list[str] = []
        for item in selected:
            values = self.processed_tree.item(item, "values")
            if values:
                out.append(str(values[0]))
        return out

    def _approve_selected(self) -> None:
        job_id = self._selected_review_job_id()
        if not job_id:
            return

        row = self.store.get_by_job_id(job_id)
        suggested = (row["suggested_title"] or "").strip() if row else ""
        title = simpledialog.askstring(
            "Approve Review",
            "Titel bestätigen oder ändern:",
            initialvalue=suggested,
            parent=self.root,
        )
        if title is None:
            return

        while True:
            ok, msg = self.pipeline.approve_review(job_id, title_override=title)
            if ok:
                self.status_var.set(msg)
                break

            if "existiert bereits" not in msg:
                messagebox.showerror("Approve fehlgeschlagen", msg)
                self.status_var.set(msg)
                break

            messagebox.showwarning("Namenskonflikt", msg)
            title = simpledialog.askstring(
                "Neuen Titel eingeben",
                "Dateiname existiert bereits. Bitte neuen Titel eingeben:",
                parent=self.root,
            )
            if title is None:
                break

        self.refresh_all()

    def _reject_selected(self) -> None:
        job_id = self._selected_review_job_id()
        if not job_id:
            return

        reason = simpledialog.askstring(
            "Reject Review",
            "Grund (optional):",
            initialvalue="Manuell abgelehnt",
            parent=self.root,
        )
        ok, msg = self.pipeline.reject_review(job_id, reason or "Manuell abgelehnt")
        if ok:
            self.status_var.set(msg)
        else:
            messagebox.showerror("Reject fehlgeschlagen", msg)
            self.status_var.set(msg)
        self.refresh_all()

    def _retry_ocr_selected(self) -> None:
        job_id = self._selected_review_job_id()
        if not job_id:
            return
        self.status_var.set("Retry OCR (Ultra) läuft...")
        self._append_event(f"{job_id}: Retry OCR (Ultra) gestartet")
        self.root.update_idletasks()
        ok, msg = self.pipeline.retry_ocr(job_id)
        self._append_event(f"{job_id}: {msg}")
        self.status_var.set(msg)
        if not ok:
            messagebox.showerror("Retry OCR", msg)
        self.refresh_all()

    def _retry_llm_selected(self) -> None:
        job_id = self._selected_review_job_id()
        if not job_id:
            return
        self.status_var.set("Retry LLM läuft...")
        self._append_event(f"{job_id}: Retry LLM gestartet")
        self.root.update_idletasks()
        ok, msg, suggestions = self.pipeline.retry_llm(job_id)
        self._append_event(f"{job_id}: {msg}")
        self.status_var.set(msg)
        if not ok:
            messagebox.showerror("Retry LLM", msg)
            self.refresh_all()
            return

        chosen = self._choose_llm_suggestion(suggestions)
        if chosen:
            ok2, msg2 = self.pipeline.set_review_suggested_title(
                job_id,
                chosen,
                extra_reason="Vorschlag manuell aus Retry LLM ausgewählt",
            )
            self.status_var.set(msg2)
            self._append_event(f"{job_id}: {msg2}")
            if not ok2:
                messagebox.showerror("Retry LLM", msg2)
        self.refresh_all()

    def _add_correspondent(self) -> None:
        name = simpledialog.askstring("Korrespondent hinzufügen", "Name:", parent=self.root)
        if name is None:
            return
        self.store.learn_correspondent(name, increment=False)
        self.status_var.set("Korrespondent gespeichert")
        self.refresh_all()

    def _rename_correspondent(self) -> None:
        corr_id = self._selected_correspondent_id()
        if corr_id is None:
            return
        rows = self.store.list_correspondents()
        current = next((r.name for r in rows if r.id == corr_id), "")
        new_name = simpledialog.askstring(
            "Korrespondent umbenennen",
            "Neuer Name:",
            initialvalue=current,
            parent=self.root,
        )
        if new_name is None:
            return
        ok, msg = self.store.rename_correspondent(corr_id, new_name)
        if not ok:
            messagebox.showerror("Umbenennen", msg)
        self.status_var.set(msg)
        self.refresh_all()

    def _choose_llm_suggestion(self, suggestions: list[str]) -> str | None:
        if not suggestions:
            return None

        dialog = tk.Toplevel(self.root)
        dialog.title("LLM-Vorschläge auswählen")
        dialog.transient(self.root)
        dialog.grab_set()
        dialog.geometry("900x260")

        ttk.Label(dialog, text="Bitte einen Vorschlag wählen oder unten anpassen:").pack(
            anchor=tk.W, padx=10, pady=(10, 6)
        )

        choice = tk.StringVar(value=suggestions[0])
        for s in suggestions[:3]:
            ttk.Radiobutton(dialog, text=s, value=s, variable=choice).pack(
                anchor=tk.W, padx=14, pady=2
            )

        ttk.Label(dialog, text="Eigener Titel (optional):").pack(anchor=tk.W, padx=10, pady=(8, 2))
        custom = tk.StringVar(value="")
        entry = ttk.Entry(dialog, textvariable=custom)
        entry.pack(fill=tk.X, padx=10, pady=(0, 10))

        result: dict[str, str | None] = {"value": None}

        def _confirm() -> None:
            val = custom.get().strip() or choice.get().strip()
            result["value"] = val or None
            dialog.destroy()

        def _cancel() -> None:
            result["value"] = None
            dialog.destroy()

        btns = ttk.Frame(dialog)
        btns.pack(fill=tk.X, padx=10, pady=(0, 10))
        ttk.Button(btns, text="Übernehmen", command=_confirm).pack(side=tk.RIGHT, padx=4)
        ttk.Button(btns, text="Abbrechen", command=_cancel).pack(side=tk.RIGHT, padx=4)

        dialog.wait_window()
        return result["value"]

    def _delete_correspondent(self) -> None:
        corr_id = self._selected_correspondent_id()
        if corr_id is None:
            return
        if not messagebox.askyesno("Löschen", "Korrespondent wirklich löschen?"):
            return
        self.store.delete_correspondent(corr_id)
        self.status_var.set("Korrespondent gelöscht")
        self.refresh_all()

    def _delete_processed_selected(self) -> None:
        job_ids = self._selected_processed_job_ids()
        if not job_ids:
            return

        if not messagebox.askyesno(
            "Dokument löschen",
            (
                f"{len(job_ids)} fertige(s) Dokument(e) wirklich löschen?\n"
                "Diese Aktion entfernt die Dateien vom Datenträger."
            ),
        ):
            return

        ok_count = 0
        failed: list[str] = []
        for job_id in job_ids:
            ok, msg = self.pipeline.delete_processed(job_id)
            self._append_event(f"{job_id}: {msg}")
            if ok:
                ok_count += 1
            else:
                failed.append(f"{job_id}: {msg}")

        if failed:
            messagebox.showerror("Löschen", "\n".join(failed[:8]))
        self.status_var.set(f"Gelöscht: {ok_count}, Fehler: {len(failed)}")
        self.refresh_all()

    def _on_review_selection_change(self, _event: object | None = None) -> None:
        job_id = self._selected_review_job_id(warn=False)
        if not job_id:
            self._clear_preview()
            return
        row = self.store.get_by_job_id(job_id)
        if row is None:
            self._clear_preview()
            return

        self._preview_row = row
        src = Path(str(row["source_path"]))
        self._preview_total_pages = self._detect_total_pages(src, str(row["ocr_text"] or ""))
        self._preview_current_page = 1
        self._render_preview_current_page()

    def _change_preview_page(self, delta: int) -> None:
        if self._preview_row is None:
            return
        nxt = self._preview_current_page + delta
        nxt = max(1, min(self._preview_total_pages, nxt))
        if nxt == self._preview_current_page:
            return
        self._preview_current_page = nxt
        self._render_preview_current_page()

    def _render_preview_current_page(self) -> None:
        if self._preview_row is None:
            self._clear_preview()
            return

        row = self._preview_row
        src = Path(str(row["source_path"]))
        self.preview_title_var.set(src.name)
        self.preview_page_var.set(f"Seite {self._preview_current_page}/{self._preview_total_pages}")

        ocr_text = str(row["ocr_text"] or "")
        page_excerpt = self._extract_ocr_page_excerpt(ocr_text, self._preview_current_page)
        details = [
            f"Pfad: {src}",
            f"Status: {row['status']}",
            f"Confidence: {float(row['confidence'] or 0.0):.2f}",
            f"Vorschlag: {row['suggested_title'] or ''}",
            f"Reason: {row['reasons'] or ''}",
            "",
            f"OCR-Auszug Seite {self._preview_current_page}:",
            page_excerpt or "(kein OCR-Text gespeichert)",
        ]
        self._set_preview_text("\n".join(details))

        photo = self._load_preview_image(src, self._preview_current_page)
        photo = self._fit_preview_photo(photo)
        self.preview_photo = photo
        if photo is not None:
            self.preview_image_label.configure(image=photo, text="")
        else:
            self.preview_image_label.configure(image="", text="Keine Bildvorschau verfügbar")

    def _detect_total_pages(self, src: Path, ocr_text: str) -> int:
        text_pages = max(1, ocr_text.count("\f") + 1) if ocr_text else 1
        if src.suffix.lower() != ".pdf":
            return text_pages
        gs_pages = self._get_pdf_page_count(src)
        return max(text_pages, gs_pages)

    def _get_pdf_page_count(self, src: Path) -> int:
        cmd = [
            "gs",
            "-q",
            "-dNOSAFER",
            "-dNODISPLAY",
            "-c",
            f"({src}) (r) file runpdfbegin pdfpagecount = quit",
        ]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            return 1
        try:
            return max(1, int((proc.stdout or "").strip().splitlines()[-1]))
        except Exception:
            return 1

    def _extract_ocr_page_excerpt(self, ocr_text: str, page: int) -> str:
        if not ocr_text:
            return ""
        parts = ocr_text.split("\f")
        idx = max(0, min(len(parts) - 1, page - 1))
        return parts[idx][:2000]

    def _clear_preview(self) -> None:
        self._preview_row = None
        self._preview_current_page = 1
        self._preview_total_pages = 1
        self.preview_title_var.set("Keine Auswahl")
        self.preview_page_var.set("Seite -/-")
        self.preview_photo = None
        self.preview_image_label.configure(image="", text="")
        self._set_preview_text("")

    def _set_preview_text(self, txt: str) -> None:
        self.preview_text.configure(state=tk.NORMAL)
        self.preview_text.delete("1.0", tk.END)
        self.preview_text.insert("1.0", txt)
        self.preview_text.configure(state=tk.DISABLED)

    def _load_preview_image(self, path: Path, page: int) -> tk.PhotoImage | None:
        if not path.exists() or not path.is_file():
            return None

        if path.suffix.lower() == ".png":
            try:
                return tk.PhotoImage(file=str(path))
            except tk.TclError:
                pass

        thumb_dir = Path("/tmp/titelradar_preview")
        thumb_dir.mkdir(parents=True, exist_ok=True)

        if path.suffix.lower() == ".pdf":
            key = hashlib.sha1(f"{path}:{path.stat().st_mtime_ns}:{page}".encode("utf-8")).hexdigest()
            out = thumb_dir / f"pdf_{key}.png"
            if not out.exists():
                cmd = [
                    "gs",
                    "-q",
                    "-dNOPAUSE",
                    "-dBATCH",
                    "-dSAFER",
                    "-sDEVICE=png16m",
                    "-r96",
                    f"-dFirstPage={page}",
                    f"-dLastPage={page}",
                    f"-sOutputFile={out}",
                    str(path),
                ]
                proc = subprocess.run(cmd, capture_output=True, text=True)
                if proc.returncode != 0 or not out.exists():
                    return None
            try:
                return tk.PhotoImage(file=str(out))
            except tk.TclError:
                return None

        cmd = ["qlmanage", "-t", "-s", "500", "-o", str(thumb_dir), str(path)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        if proc.returncode != 0:
            return None

        direct = thumb_dir / f"{path.name}.png"
        candidate: Path | None = direct if direct.exists() else None
        if candidate is None:
            matches = sorted(thumb_dir.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
            if matches:
                candidate = matches[0]

        if candidate is None or not candidate.exists():
            return None

        try:
            return tk.PhotoImage(file=str(candidate))
        except tk.TclError:
            return None

    def _fit_preview_photo(self, photo: tk.PhotoImage | None) -> tk.PhotoImage | None:
        if photo is None:
            return None
        max_w = 520
        max_h = 330
        w = photo.width()
        h = photo.height()
        if w <= 0 or h <= 0:
            return photo

        sx = max(1, math.ceil(w / max_w))
        sy = max(1, math.ceil(h / max_h))
        factor = max(sx, sy)
        if factor <= 1:
            return photo
        return photo.subsample(factor, factor)

    def _append_event(self, msg: str) -> None:
        self.events.insert(tk.END, f"{msg}\n")
        self.events.see(tk.END)

    def _poll_events(self) -> None:
        drained = False
        while True:
            try:
                msg = self.event_queue.get_nowait()
            except queue.Empty:
                break
            drained = True
            self.events.insert(tk.END, f"{msg}\n")
            self.events.see(tk.END)

        if drained:
            self.refresh_all()

        self.root.after(1000, self._poll_events)
