"""Launcher window and background delivery-day build coordination."""

from __future__ import annotations

import queue
import threading
import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from tkinter import messagebox, ttk

from nem_curve_explorer.config import (
    SUPPORTED_REGIONS,
    parse_delivery_date,
    validate_region_id,
)
from nem_curve_explorer.curves.service import CurveService
from nem_curve_explorer.models import BuildResult, BuildStatus
from nem_curve_explorer.ui.day_window import DeliveryDayWindow

BuildDayCallable = Callable[[date], BuildResult]


@dataclass(frozen=True, slots=True)
class RegionSession:
    """Region-bound application dependencies used by one launcher selection."""

    service: CurveService
    build_day: BuildDayCallable


RegionSessionFactory = Callable[[str], RegionSession]


def region_option_label(region_id: str) -> str:
    """Return the accessible launcher label for one supported NEM region."""
    canonical = validate_region_id(region_id)
    option = next(item for item in SUPPORTED_REGIONS if item.region_id == canonical)
    return f"{option.display_name} — {option.region_id}"


def region_id_from_label(label: str) -> str:
    """Map a displayed combobox value back to its canonical region ID."""
    for option in SUPPORTED_REGIONS:
        if label == region_option_label(option.region_id):
            return option.region_id
    raise ValueError(f"Unknown state / NEM region selection: {label!r}")


class RegionSessionManager:
    """Resolve and retain dependencies for the launcher's selected region."""

    def __init__(
        self,
        region_id: str,
        session: RegionSession,
        factory: RegionSessionFactory | None = None,
    ) -> None:
        self._factory = factory
        self.region_id = validate_region_id(region_id)
        self.session = self._validated_session(self.region_id, session)

    @staticmethod
    def _validated_session(region_id: str, session: RegionSession) -> RegionSession:
        service_region = validate_region_id(session.service.region_id)
        if service_region != region_id:
            raise ValueError(
                f"Region session mismatch: selected {region_id}, service uses {service_region}."
            )
        return session

    @property
    def can_switch(self) -> bool:
        return self._factory is not None

    def select(self, region_id: str) -> RegionSession:
        """Select a region without mutating an already-open region session."""
        canonical = validate_region_id(region_id)
        if canonical == self.region_id:
            return self.session
        if self._factory is None:
            raise ValueError("This launcher was not given a region-session factory.")
        session = self._validated_session(canonical, self._factory(canonical))
        self.region_id = canonical
        self.session = session
        return session


class BuildEventKind(StrEnum):
    STARTED = "STARTED"
    PROGRESS = "PROGRESS"
    FINISHED = "FINISHED"
    FAILED = "FAILED"


@dataclass(frozen=True, slots=True)
class BuildEvent:
    """Worker-to-main-thread message; it contains no Tk objects."""

    kind: BuildEventKind
    message: str
    result: BuildResult | None = None
    error: Exception | None = None


def run_build_worker(
    build_day: BuildDayCallable,
    delivery_date: date,
    events: queue.Queue[BuildEvent],
) -> None:
    """Call the injected builder and communicate exclusively through a queue."""
    events.put(
        BuildEvent(
            BuildEventKind.STARTED,
            f"Building delivery day {delivery_date.isoformat()} in a background worker.",
        )
    )
    # The CLI passes a bound ``DayBuilder.build_day`` method. Wire that
    # builder's existing progress hook into the same worker-to-Tk queue while
    # preserving any caller-supplied logging callback. Plain injected
    # functions remain valid and simply have no phase hook to attach.
    progress_owner = getattr(build_day, "__self__", None)
    has_progress_hook = progress_owner is not None and hasattr(progress_owner, "progress")
    previous_progress = progress_owner.progress if has_progress_hook else None

    def report_progress(message: str) -> None:
        text = str(message)
        events.put(BuildEvent(BuildEventKind.PROGRESS, text))
        if callable(previous_progress):
            previous_progress(text)

    # Preserve the exact builder failure for the main-thread dialog and
    # restore its progress collaborator before publishing the terminal event.
    try:
        if has_progress_hook:
            progress_owner.progress = report_progress
        try:
            result = build_day(delivery_date)
        finally:
            if has_progress_hook:
                progress_owner.progress = previous_progress
    except Exception as exc:
        events.put(
            BuildEvent(
                BuildEventKind.FAILED,
                f"Build failed for {delivery_date.isoformat()}: {exc}",
                error=exc,
            )
        )
        return
    events.put(
        BuildEvent(
            BuildEventKind.FINISHED,
            result.summary,
            result=result,
        )
    )


class LauncherWindow:
    """Window 1: choose, build, and open completed delivery days."""

    def __init__(
        self,
        root: tk.Tk,
        service: CurveService,
        build_day: BuildDayCallable,
        default_delivery_date: date,
        *,
        region_session_factory: RegionSessionFactory | None = None,
        default_region_id: str | None = None,
        day_window_factory: Callable[..., object] = DeliveryDayWindow,
    ) -> None:
        self.root = root
        initial_region_id = validate_region_id(default_region_id or service.region_id)
        self._region_sessions = RegionSessionManager(
            initial_region_id,
            RegionSession(service, build_day),
            region_session_factory,
        )
        self.region_id = initial_region_id
        self.service = self._region_sessions.session.service
        self._build_day = self._region_sessions.session.build_day
        self._day_window_factory = day_window_factory
        self._events: queue.Queue[BuildEvent] = queue.Queue()
        self._worker: threading.Thread | None = None
        self._poll_id: str | None = None
        self._days: tuple[date, ...] = ()
        self._day_windows: list[object] = []

        root.title("NEM Curve Vintage Explorer")
        root.minsize(620, 440)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(4, weight=1)
        root.rowconfigure(6, weight=1)
        root.protocol("WM_DELETE_WINDOW", self._on_close)

        ttk.Label(root, text="NEM Curve Vintage Explorer").grid(
            row=0, column=0, sticky="nsew", padx=2, pady=2
        )
        ttk.Label(
            root,
            text=(
                "Historical regional price-response curves in NEM time "
                "(fixed AEST / UTC+10). These are not generator bid stacks."
            ),
            wraplength=760,
        ).grid(row=1, column=0, sticky="nsew", padx=2, pady=2)

        build_frame = ttk.Frame(root)
        build_frame.grid(row=2, column=0, sticky="nsew", padx=2, pady=2)
        build_frame.columnconfigure(1, weight=1)
        ttk.Label(build_frame, text="State / NEM region").grid(
            row=0, column=0, sticky="nsew", padx=2, pady=2
        )
        self.region_var = tk.StringVar(value=region_option_label(self.region_id))
        region_values = tuple(region_option_label(item.region_id) for item in SUPPORTED_REGIONS)
        self.region_selector = ttk.Combobox(
            build_frame,
            textvariable=self.region_var,
            values=region_values,
            state="readonly" if self._region_sessions.can_switch else tk.DISABLED,
        )
        self.region_selector.grid(row=0, column=1, columnspan=2, sticky="nsew", padx=2, pady=2)
        self.region_selector.bind("<<ComboboxSelected>>", self._on_region_selected)
        ttk.Label(build_frame, text="Date Entry").grid(
            row=1, column=0, sticky="nsew", padx=2, pady=2
        )
        self.date_var = tk.StringVar(value=default_delivery_date.isoformat())
        self.date_entry = ttk.Entry(build_frame, textvariable=self.date_var)
        self.date_entry.grid(row=1, column=1, sticky="nsew", padx=2, pady=2)
        self.build_button = ttk.Button(
            build_frame, text="Download / Build Day", command=self.start_build
        )
        self.build_button.grid(row=1, column=2, sticky="nsew", padx=2, pady=2)

        self.progress = ttk.Progressbar(root, mode="indeterminate")
        self.progress.grid(row=3, column=0, sticky="nsew", padx=2, pady=2)

        days_frame = ttk.Frame(root)
        days_frame.grid(row=4, column=0, sticky="nsew", padx=2, pady=2)
        days_frame.columnconfigure(0, weight=1)
        days_frame.rowconfigure(1, weight=1)
        ttk.Label(days_frame, text="Locally available delivery days for selected region").grid(
            row=0, column=0, columnspan=2, sticky="nsew", padx=2, pady=2
        )
        self.day_list = tk.Listbox(days_frame, exportselection=False)
        self.day_list.grid(row=1, column=0, sticky="nsew", padx=2, pady=2)
        scrollbar = ttk.Scrollbar(days_frame, orient=tk.VERTICAL, command=self.day_list.yview)
        scrollbar.grid(row=1, column=1, sticky="ns", padx=2, pady=2)
        self.day_list.configure(yscrollcommand=scrollbar.set)
        self.day_list.bind("<Double-Button-1>", self._open_selected_event)

        self.open_button = ttk.Button(root, text="Open Day", command=self.open_selected_day)
        self.open_button.grid(row=5, column=0, sticky="nsew", padx=2, pady=2)

        self.status_text = tk.Text(root, height=7, wrap=tk.WORD)
        self.status_text.grid(row=6, column=0, sticky="nsew", padx=2, pady=2)
        self._append_status("Ready. Launching the application does not rebuild data.")
        self.refresh_available_days()

    def _on_region_selected(self, _event: tk.Event[tk.Misc] | None = None) -> None:
        """Switch only the launcher's dependencies; existing windows stay fixed."""
        previous_region = self.region_id
        try:
            selected_region = region_id_from_label(self.region_var.get())
            session = self._region_sessions.select(selected_region)
        except Exception as exc:
            self.region_var.set(region_option_label(previous_region))
            self._append_status(f"Unable to select region: {exc}")
            messagebox.showerror("Region selection error", str(exc), parent=self.root)
            return
        self.region_id = selected_region
        self.service = session.service
        self._build_day = session.build_day
        self._append_status(
            f"Selected {region_option_label(self.region_id)}; local days are region-specific."
        )
        self.refresh_available_days()

    def _append_status(self, message: str) -> None:
        self.status_text.configure(state=tk.NORMAL)
        self.status_text.insert(tk.END, message.rstrip() + "\n")
        self.status_text.see(tk.END)
        self.status_text.configure(state=tk.DISABLED)

    def refresh_available_days(self) -> tuple[date, ...]:
        """Refresh only from successful build records exposed by the service."""
        try:
            days = self.service.available_delivery_days()
        except (FileNotFoundError, OSError) as exc:
            days = ()
            self._append_status(f"No processed delivery-day database is available yet: {exc}")
        # A corrupt or incompatible database is a fatal browsing failure.
        except Exception as exc:
            days = ()
            self._append_status(f"Unable to read completed delivery days: {exc}")
            messagebox.showerror("Available days error", str(exc), parent=self.root)
        self._days = tuple(days)
        self.day_list.delete(0, tk.END)
        for day in self._days:
            self.day_list.insert(tk.END, day.isoformat())
        self.open_button.configure(state=tk.NORMAL if self._days else tk.DISABLED)
        return self._days

    def start_build(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            self._append_status("A delivery-day build is already running.")
            return
        try:
            delivery_date = parse_delivery_date(self.date_var.get())
        except ValueError as exc:
            messagebox.showerror("Invalid delivery date", str(exc), parent=self.root)
            return
        self.build_button.configure(state=tk.DISABLED)
        self.region_selector.configure(state=tk.DISABLED)
        self.progress.start()
        self._append_status(
            f"Build region fixed as {self.region_id} for {delivery_date.isoformat()}."
        )
        self._worker = threading.Thread(
            target=run_build_worker,
            args=(self._build_day, delivery_date, self._events),
            name=f"build-{delivery_date.isoformat()}",
            daemon=False,
        )
        self._worker.start()
        self._schedule_poll()

    def _schedule_poll(self) -> None:
        if self._poll_id is None:
            self._poll_id = self.root.after(100, self._poll_events)

    def _poll_events(self) -> None:
        self._poll_id = None
        finished = False
        while True:
            try:
                event = self._events.get_nowait()
            except queue.Empty:
                break
            self._append_status(event.message)
            if event.kind is BuildEventKind.FINISHED:
                finished = True
                result = event.result
                if result is not None and result.region_id != self.region_id:
                    message = (
                        f"Build returned region {result.region_id}, but the selected region "
                        f"was {self.region_id}."
                    )
                    self._append_status(message)
                    messagebox.showerror("Build failed", message, parent=self.root)
                elif result is not None and result.status is BuildStatus.SUCCESS:
                    self._append_status(
                        f"Successful build: {result.target_count} targets, "
                        f"{result.as_of_state_count} as-of states; "
                        f"manifest {result.manifest_path}; database {result.database_path}."
                    )
                    self.refresh_available_days()
                else:
                    summary = result.summary if result is not None else "no BuildResult returned"
                    messagebox.showerror("Build failed", summary, parent=self.root)
            elif event.kind is BuildEventKind.FAILED:
                finished = True
                messagebox.showerror("Build failed", event.message, parent=self.root)
        worker_alive = self._worker is not None and self._worker.is_alive()
        if finished or not worker_alive:
            self.progress.stop()
            self.build_button.configure(state=tk.NORMAL)
            self.region_selector.configure(
                state="readonly" if self._region_sessions.can_switch else tk.DISABLED
            )
        else:
            self._schedule_poll()

    def selected_day(self) -> date | None:
        selection = self.day_list.curselection()
        return self._days[selection[0]] if selection else None

    def open_selected_day(self) -> object | None:
        delivery_date = self.selected_day()
        if delivery_date is None:
            self._append_status("Select a completed local delivery day first.")
            return None
        try:
            child = self._day_window_factory(
                self.root,
                self.service,
                delivery_date,
                region_id=self.region_id,
            )
        except Exception as exc:  # fatal service/window construction failure
            message = f"Unable to open delivery day {delivery_date.isoformat()}: {exc}"
            self._append_status(message)
            messagebox.showerror("Open day error", message, parent=self.root)
            return None
        self._day_windows.append(child)
        return child

    def _open_selected_event(self, _event: tk.Event[tk.Misc]) -> None:
        self.open_selected_day()

    def _on_close(self) -> None:
        if self._worker is not None and self._worker.is_alive():
            messagebox.showwarning(
                "Build still running",
                "The active build must finish before the launcher can close safely.",
                parent=self.root,
            )
            return
        self.root.destroy()


def launch_ui(
    service: CurveService,
    build_day: BuildDayCallable,
    default_delivery_date: date,
    *,
    region_session_factory: RegionSessionFactory | None = None,
    default_region_id: str | None = None,
) -> None:
    """Create the launcher; dependencies are explicit and injected by the CLI."""
    root = tk.Tk()
    LauncherWindow(
        root,
        service,
        build_day,
        default_delivery_date,
        region_session_factory=region_session_factory,
        default_region_id=default_region_id,
    )
    root.mainloop()
