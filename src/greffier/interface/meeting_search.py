"""Local meeting search in a window that can be closed while it is scanning."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from collections.abc import Callable
from tkinter import ttk
from typing import TYPE_CHECKING

from greffier.application.search import DEFAULT_LIMIT, Match, SearchResult, find, terms
from greffier.interface.readable import clock

if TYPE_CHECKING:
    from greffier.domain.meeting import StoredMeeting
    from greffier.interface.style import Palette
    from greffier.ports.outbound import MeetingStore


class MeetingSearch(tk.Toplevel):
    def __init__(
        self, parent: tk.Tk, store: MeetingStore, subject: Callable[[StoredMeeting], str],
        choose: Callable[[str], None], says: Callable[..., str], colours: Palette,
    ) -> None:
        super().__init__(parent, background=colours.board)
        self.transient(parent)
        self.title(says("recherche.titre"))
        self.geometry("760x440")
        self.minsize(480, 340)
        self.store = store
        self.subject = subject
        self.choose = choose
        self.says = says
        self.halt = threading.Event()
        self.results: queue.Queue[SearchResult | OSError] = queue.Queue()
        self.matches: list[Match] = []
        self.polling: str | None = None

        body = tk.Frame(self, background=colours.board, padx=16, pady=14)
        body.pack(fill="both", expand=True)
        body.columnconfigure(0, weight=1)
        body.rowconfigure(2, weight=1)
        tk.Label(body, text=says("recherche.mots"), anchor="w", background=colours.board,
                 foreground=colours.ink).grid(row=0, column=0, sticky="ew")
        self.query = ttk.Entry(body)
        self.query.grid(row=1, column=0, sticky="ew", pady=(0, 8))
        self.button = ttk.Button(body, text=says("recherche.bouton"), command=self.start_search)
        self.button.grid(row=1, column=1, columnspan=2, sticky="ew", padx=(8, 0), pady=(0, 8))
        self.rows = ttk.Treeview(body, columns=("meeting", "source", "passage"), show="headings",
                                 selectmode="browse", style="Greffier.Treeview", height=7)
        for key, width in (("meeting", 220), ("source", 130), ("passage", 310)):
            self.rows.heading(key, text=says(f"recherche.{key}"), anchor="w")
            self.rows.column(key, width=width, minwidth=80, stretch=key == "passage")
        self.rows.grid(row=2, column=0, columnspan=2, sticky="nsew")
        scrollbar = ttk.Scrollbar(body, command=self.rows.yview)
        scrollbar.grid(row=2, column=2, sticky="ns")
        self.rows.configure(yscrollcommand=scrollbar.set)

        self.passage = tk.Text(body, height=5, wrap="word", state="disabled",
                               background=colours.board, foreground=colours.ink)
        self.passage.grid(row=3, column=0, columnspan=3, sticky="ew", pady=8)
        self.status = tk.Label(body, anchor="w", justify="left", background=colours.board,
                               foreground=colours.ink_pale, wraplength=320)
        self.status.grid(row=4, column=0, sticky="w")
        self.open_button = ttk.Button(body, text=says("recherche.ouvrir"),
                                      command=self.open_selected, state="disabled")
        self.open_button.grid(row=4, column=1, columnspan=2, sticky="e", padx=(8, 0))
        self.query.bind("<Return>", lambda _event: self.start_search())
        self.rows.bind("<<TreeviewSelect>>", lambda _event: self.show_selected())
        self.rows.bind("<Double-1>", lambda _event: self.open_selected())
        self.rows.bind("<Return>", lambda _event: self.open_selected())
        self.bind("<Escape>", lambda _event: self.destroy())
        self.query.focus_set()

    def start_search(self) -> None:
        if self.polling is not None:
            return
        words = terms(self.query.get())
        self.rows.delete(*self.rows.get_children())
        self.matches = []
        self.show_selected()
        if not words:
            self.status.configure(text=self.says("recherche.mots"))
            return
        self.button.state(["disabled"])
        self.query.state(["disabled"])
        self.status.configure(text=self.says("recherche.en_cours"))

        def scan() -> None:
            try:
                result = find(self.store, words, self.subject, cancelled=self.halt.is_set)
            except OSError as trouble:
                self.results.put(trouble)
            else:
                self.results.put(result)

        threading.Thread(target=scan, daemon=True).start()
        self.polling = self.after(40, self.collect)

    def collect(self) -> None:
        try:
            result = self.results.get_nowait()
        except queue.Empty:
            self.polling = self.after(40, self.collect)
            return
        self.polling = None
        self.button.state(["!disabled"])
        self.query.state(["!disabled"])
        if isinstance(result, OSError):
            self.status.configure(text=self.says("recherche.echec", detail=result))
            return

        self.matches = result.matches
        for index, match in enumerate(result.matches):
            self.rows.insert("", "end", iid=str(index), values=(
                match.title, self.source_of(match), match.text,
            ))
        status = self.says("recherche.aucun")
        if result.truncated:
            status = self.says("recherche.limite", count=DEFAULT_LIMIT)
        elif result.matches:
            status = self.says("recherche.resultats", count=len(result.matches))
        if result.unreadable:
            status += " " + self.says("recherche.illisibles", count=result.unreadable)
        self.status.configure(text=status)

    def source_of(self, match: Match) -> str:
        if match.start is None:
            return self.says("recherche.sujet")
        speaker = f" · {match.speaker}" if match.speaker else ""
        return clock(match.start) + speaker

    def selected(self) -> Match | None:
        selected = self.rows.selection()
        return self.matches[int(selected[0])] if selected else None

    def show_selected(self) -> None:
        match = self.selected()
        self.open_button.state(["!disabled"] if match else ["disabled"])
        self.passage.configure(state="normal")
        self.passage.delete("1.0", "end")
        if match:
            self.passage.insert("1.0", f"{match.identifier} · {self.source_of(match)}\n\n"
                                       f"{match.text}")
        self.passage.configure(state="disabled")

    def open_selected(self) -> None:
        match = self.selected()
        if match:
            self.destroy()
            self.choose(match.identifier)

    def destroy(self) -> None:
        self.halt.set()
        if self.polling is not None:
            self.after_cancel(self.polling)
        super().destroy()
