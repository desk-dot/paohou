"""Synthetic fixtures for long-term workflow tests, never real running evidence."""
from pathlib import Path
import tempfile
import unittest

from longterm_store import LongTermStore

RAW = {"total_distance_km": 5, "total_duration_s": 1500, "cadence_spm": 170}
META = {"run_date": "2026-11-01", "purpose": "轻松跑", "route": "合成操场", "weather": "合成晴", "effort": 3}
PARTIAL = {"splits": [{"distance_km": 1, "pace": "6:00"}]}


class StoreFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="paohou-longterm-test-")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.store = LongTermStore(self.folder / "runs.sqlite3")

    def run_row(self, stamp="2026-11-01", seconds=1500, distance=5, **metadata):
        run_id = self.store.add(RAW | {"total_distance_km": distance, "total_duration_s": seconds},
                                **(META | {"run_date": stamp} | metadata))
        return next(row for row in self.store.enriched_runs() if row["id"] == run_id)

    def entity(self, kind, payload):
        ident, _ = self.store.save_entity(kind, payload)
        return self.store.get_entity(ident)

    def plan(self, start="2026-11-01", end="2026-11-30"):
        return self.entity("plan", {"name": "合成月度安排", "start_date": start, "end_date": end})

    def session(self, plan=None, stamp="2026-11-01", **extra):
        return self.entity("session", {"title": "合成自行安排", "date": stamp,
                                      "plan_id": plan["id"] if plan else "", **extra})
