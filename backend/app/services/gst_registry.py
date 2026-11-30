"""GST registration status lookup behind one interface.

The prototype ships `SimulatedRegistry` (a local file, clearly labelled). Structural GSTIN
validation is real and separate (app.utils.gstin). Nothing here ever claims a live verification.
A production adapter (authorised GSP / GSTN API) implements the same `lookup` method.
"""
from __future__ import annotations

import json
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path


@dataclass
class RegistryResult:
    available: bool
    source: str  # "simulated-file" | "disabled"
    status: str | None = None  # Active | Cancelled | Suspended | None (not found)
    legal_name: str | None = None
    as_of: str | None = None
    note: str = ""


class SimulatedRegistry:
    source = "simulated-file"

    def __init__(self, path: Path):
        data = json.loads(path.read_text(encoding="utf-8"))
        self.as_of = data.get("as_of")
        self._by_gstin = {r["gstin"]: r for r in data["registrations"]}

    def lookup(self, gstin: str) -> RegistryResult:
        rec = self._by_gstin.get(gstin)
        note = "SIMULATED registry (local file) — not a live GSTN verification"
        if rec is None:
            return RegistryResult(available=False, source=self.source, as_of=self.as_of,
                                  note=f"GSTIN not present in the {note}")
        return RegistryResult(available=True, source=self.source, status=rec["status"], legal_name=rec["legal_name"],
                              as_of=self.as_of, note=note)


class DisabledRegistry:
    source = "disabled"

    def lookup(self, gstin: str) -> RegistryResult:
        return RegistryResult(available=False, source=self.source, note="GST registry verification is disabled in settings")


@lru_cache
def _simulated(path: str) -> SimulatedRegistry:
    return SimulatedRegistry(Path(path))


def get_registry(mode: str, data_dir: Path):
    if mode == "simulated":
        return _simulated(str(data_dir / "tax_reference" / "gst_registry_simulated.json"))
    return DisabledRegistry()
