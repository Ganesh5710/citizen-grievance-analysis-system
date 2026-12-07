"""
Standalone CLI runner for Cloud Scheduler / Cron:
  - 4-hour unassigned escalations (with vacancy skip)
  - 4-tier SLA breach escalations & 7-day auto-close
  - Duration-aware priority aging

Usage:
    python scripts/run_escalations.py
"""

from pathlib import Path
import sys

PROJECT_ROOT = Path(__file__).resolve().parent.parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

import core.database as _db  # noqa: F401 — ensure schema initialized
from core.oversight import run_unassigned_escalation_check
from core.privacy import purge_expired_personal_data
from core.sla import run_escalation_check, run_priority_aging_check


def main() -> int:
    unassigned = run_unassigned_escalation_check()
    sla_summary = run_escalation_check()
    aged = run_priority_aging_check()
    retention = purge_expired_personal_data()
    print(
        f"Escalation run complete: "
        f"unassigned_escalated={len(unassigned)}, "
        f"level_1={sla_summary['escalated_to_1']}, "
        f"level_2={sla_summary['escalated_to_2']}, "
        f"level_3={sla_summary.get('escalated_to_3', 0)}, "
        f"auto_closed={sla_summary['auto_closed']}, "
        f"priority_aged={len(aged)}, "
        f"retention_anonymized={retention['anonymized_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
