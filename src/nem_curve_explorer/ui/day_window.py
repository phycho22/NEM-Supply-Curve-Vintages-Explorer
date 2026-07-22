"""Delivery-day target list window."""

from __future__ import annotations

import tkinter as tk
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, datetime
from tkinter import messagebox, ttk

from nem_curve_explorer.config import delivery_targets, target_label, validate_region_id
from nem_curve_explorer.curves.service import CurveService, TargetCapability
from nem_curve_explorer.ui.curve_window import CurveWindow


@dataclass(frozen=True, slots=True)
class CapabilityRow:
    """One visible row mapped back to its exact fixed target."""

    target_datetime: datetime
    text: str


def format_capability_row(capability: TargetCapability, delivery_date: date) -> str:
    """Use plain, unambiguous target and capability text."""
    interval = target_label(capability.target_datetime, delivery_date)
    detail = capability.detail.strip()
    suffix = "" if not detail or detail == "available" else f" — {detail}"
    return f"{interval}  {capability.label}{suffix}"


def complete_capability_rows(
    delivery_date: date,
    capabilities: tuple[TargetCapability, ...],
) -> tuple[CapabilityRow, ...]:
    """Keep all 288 target rows even when a service capability is absent."""
    by_target = {capability.target_datetime: capability for capability in capabilities}
    rows: list[CapabilityRow] = []
    for target in delivery_targets(delivery_date):
        capability = by_target.get(target)
        if capability is None:
            capability = TargetCapability(
                target_datetime=target,
                label="No available curve",
                detail="no persisted capability state",
            )
        rows.append(
            CapabilityRow(
                target_datetime=target,
                text=format_capability_row(capability, delivery_date),
            )
        )
    return tuple(rows)


class DeliveryDayWindow:
    """Window 2: all five-minute interval endings for one completed day."""

    def __init__(
        self,
        master: tk.Misc,
        service: CurveService,
        delivery_date: date,
        *,
        region_id: str | None = None,
        curve_window_factory: Callable[..., object] = CurveWindow,
    ) -> None:
        self.service = service
        self.region_id = validate_region_id(region_id or service.region_id)
        if validate_region_id(service.region_id) != self.region_id:
            raise ValueError(
                f"Delivery-day region {self.region_id} does not match "
                f"service region {service.region_id}."
            )
        self.delivery_date = delivery_date
        self._curve_window_factory = curve_window_factory
        try:
            capabilities = service.target_capabilities(delivery_date)
        except Exception as exc:  # fatal service/database failure at the UI boundary
            messagebox.showerror("Delivery day error", str(exc), parent=master)
            capabilities = ()
        self.rows = complete_capability_rows(delivery_date, capabilities)
        self._curve_windows: list[object] = []

        self.window = tk.Toplevel(master)
        self.window.title(
            f"NEM Curve Vintage Explorer — {self.region_id} delivery day "
            f"{delivery_date.isoformat()}"
        )
        self.window.minsize(560, 420)
        self.window.columnconfigure(0, weight=1)
        self.window.rowconfigure(2, weight=1)

        ttk.Label(
            self.window,
            text=(
                f"{self.region_id} delivery day {delivery_date.isoformat()} — "
                "288 interval endings in NEM time (fixed AEST / UTC+10)"
            ),
        ).grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        ttk.Label(
            self.window,
            text=(
                "Regional price-response curves only; these are not generator bid stacks. "
                "Opening an interval fixes its delivery target."
            ),
            wraplength=760,
        ).grid(row=1, column=0, sticky="nsew", padx=2, pady=2)

        list_frame = ttk.Frame(self.window)
        list_frame.grid(row=2, column=0, sticky="nsew", padx=2, pady=2)
        list_frame.columnconfigure(0, weight=1)
        list_frame.rowconfigure(0, weight=1)
        self.target_list = tk.Listbox(list_frame, exportselection=False)
        self.target_list.grid(row=0, column=0, sticky="nsew", padx=2, pady=2)
        scrollbar = ttk.Scrollbar(list_frame, orient=tk.VERTICAL, command=self.target_list.yview)
        scrollbar.grid(row=0, column=1, sticky="ns", padx=2, pady=2)
        self.target_list.configure(yscrollcommand=scrollbar.set)
        for row in self.rows:
            self.target_list.insert(tk.END, row.text)
        self.target_list.bind("<Double-Button-1>", self._open_selected_event)

        action_frame = ttk.Frame(self.window)
        action_frame.grid(row=3, column=0, sticky="nsew", padx=2, pady=2)
        action_frame.columnconfigure(0, weight=1)
        ttk.Button(action_frame, text="Open Interval", command=self.open_selected).grid(
            row=0, column=0, sticky="nsew", padx=2, pady=2
        )
        self.status_var = tk.StringVar(value="Select an interval ending.")
        ttk.Label(action_frame, textvariable=self.status_var).grid(
            row=1, column=0, sticky="nsew", padx=2, pady=2
        )

    def selected_target(self) -> datetime | None:
        selection = self.target_list.curselection()
        return self.rows[selection[0]].target_datetime if selection else None

    def open_selected(self) -> object | None:
        target = self.selected_target()
        if target is None:
            self.status_var.set("Select one of the 288 interval endings first.")
            return None
        try:
            child = self._curve_window_factory(
                self.window,
                self.service,
                target,
                region_id=self.region_id,
            )
        except Exception as exc:  # fatal service/window construction failure
            message = f"Unable to open fixed target {target.isoformat()}: {exc}"
            self.status_var.set(message)
            messagebox.showerror("Open interval error", message, parent=self.window)
            return None
        self._curve_windows.append(child)
        self.status_var.set(f"Opened fixed target {target.isoformat()}.")
        return child

    def _open_selected_event(self, _event: tk.Event[tk.Misc]) -> None:
        self.open_selected()


# A concise alias is useful to callers while the explicit class name remains
# visible in architecture and traceability documentation.
DayWindow = DeliveryDayWindow
