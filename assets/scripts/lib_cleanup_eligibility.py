"""Shared eligibility logic for scheduled and manual workflow/source bead cleanup.

Rules enforced identically by cleanup-stale-source-beads.sh and workflow-cleanup/run.sh:
1. Convoy cleanup requires positive synthetic ownership (gc.synthetic=true or gc.synthetic_kind).
2. Source-bead closure requires EVERY associated workflow to be closed with gc.outcome == "pass".
3. Candidates referenced by any open work or younger than min_age_seconds are refused.
"""

from __future__ import annotations

import re
import time
from datetime import datetime, timezone
from typing import Any


def parse_ts(val: Any) -> float | None:
    if not val:
        return None
    s = str(val).strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except Exception:
        return None


def is_synthetic_convoy(bead: dict[str, Any]) -> bool:
    btype = str(bead.get("issue_type") or bead.get("type") or "").lower()
    if btype != "convoy":
        return False
    meta = bead.get("metadata") or {}
    if str(meta.get("gc.synthetic") or "").lower() == "true":
        return True
    if str(meta.get("gc.synthetic_kind") or "").strip():
        return True
    return False


def synthetic_convoy_source_id(bead: dict[str, Any]) -> str | None:
    meta = bead.get("metadata") or {}
    for k in ("gc.drain_member_id", "gc.source_bead_id"):
        v = str(meta.get(k) or "").strip()
        if v:
            return v
    title = str(bead.get("title") or "").strip()
    m = re.match(r"^input convoy for ([A-Za-z0-9_.-]+)$", title)
    if m:
        return m.group(1)
    return None


def is_owned_workflow(
    wf: dict[str, Any],
    owned_formulas: set[str] | None,
    owned_prefixes: set[str] | None,
) -> bool:
    """Return True when a workflow bead belongs to this pack."""
    if owned_formulas is None and owned_prefixes is None:
        return True
    meta = wf.get("metadata") or {}
    formula_raw = str(meta.get("gc.formula") or meta.get("gc.formula_name") or "").strip()
    bp = str(meta.get("gc.var.binding_prefix") or "").strip()
    if owned_prefixes is not None and bp and bp not in owned_prefixes:
        return False
    if owned_formulas is not None:
        if not formula_raw:
            return bool(owned_prefixes and bp in owned_prefixes)
        _, _, leaf = formula_raw.rpartition(".")
        if formula_raw not in owned_formulas and leaf not in owned_formulas:
            return False
    return True


def find_eligible_cleanup_targets(
    beads: list[dict[str, Any]],
    min_age_seconds: int,
    protected_ids: set[str] | None = None,
    now_ts: float | None = None,
    owned_formulas: set[str] | None = None,
    owned_prefixes: set[str] | None = None,
    failed_source_ids: set[str] | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[str]]:
    """Return (eligible_convoys, eligible_sources, refusals).

    Each item in eligible_convoys / eligible_sources is:
      {"id": str, "kind": "synthetic_convoy" | "source_bead", "workflow_ids": list[str], "reason": str}
    """
    now = now_ts if now_ts is not None else time.time()
    protected = set(protected_ids or ())
    failed_sources = set(failed_source_ids or ())
    by_id: dict[str, dict[str, Any]] = {b["id"]: b for b in beads if b.get("id")}

    # Map workflow root -> open child count
    open_children_by_root: dict[str, int] = {}
    wf_by_convoy: dict[str, list[dict[str, Any]]] = {}
    wf_by_source: dict[str, list[dict[str, Any]]] = {}

    for b in beads:
        meta = b.get("metadata") or {}
        rid = str(meta.get("gc.root_bead_id") or "").strip()
        if rid and b.get("status") != "closed":
            open_children_by_root[rid] = open_children_by_root.get(rid, 0) + 1
        if meta.get("gc.kind") != "workflow":
            continue
        for key in ("gc.input_convoy_id", "gc.var.convoy_id"):
            cid = str(meta.get(key) or "").strip()
            if cid:
                wf_by_convoy.setdefault(cid, []).append(b)
        src = str(meta.get("gc.source_bead_id") or "").strip()
        if src:
            wf_by_source.setdefault(src, []).append(b)

    refusals: list[str] = []
    convoys_by_source: dict[str, list[dict[str, Any]]] = {}
    eligible_convoys: list[dict[str, Any]] = []
    closing_convoy_ids: set[str] = set()

    for cid, wfs in sorted(wf_by_convoy.items()):
        c = by_id.get(cid)
        if not c or c.get("status") == "closed":
            if c and is_synthetic_convoy(c):
                src_id = synthetic_convoy_source_id(c)
                if src_id:
                    convoys_by_source.setdefault(src_id, []).append(c)
            continue

        if not is_synthetic_convoy(c):
            refusals.append(f"{cid}: non-synthetic convoy; skipped orphan cleanup")
            continue

        src_id = synthetic_convoy_source_id(c)
        if src_id:
            convoys_by_source.setdefault(src_id, []).append(c)

        if cid in protected:
            refusals.append(f"{cid}: still referenced by open work; skipped orphan cleanup")
            continue
        if not all(is_owned_workflow(w, owned_formulas, owned_prefixes) for w in wfs):
            refusals.append(f"{cid}: associated workflow is not owned by this pack; skipped orphan cleanup")
            continue
        if not all(w.get("status") == "closed" for w in wfs):
            continue
        if any(open_children_by_root.get(w["id"], 0) > 0 for w in wfs if w.get("id")):
            continue
        ts_list = [parse_ts(w.get("closed_at") or w.get("updated_at")) for w in wfs]
        if any(t is None for t in ts_list):
            refusals.append(f"{cid}: workflow closure timestamp unavailable; skipped")
            continue
        latest = max(t for t in ts_list if t is not None)
        if (now - latest) < min_age_seconds:
            continue
        closing_convoy_ids.add(cid)
        eligible_convoys.append({
            "id": cid,
            "kind": "synthetic_convoy",
            "workflow_ids": sorted({w["id"] for w in wfs if w.get("id")}),
            "reason": "Auto-cleanup: all attached workflows are closed",
        })

    # Collect open references excluding convoys being closed right now.
    open_refs: set[str] = set(protected)
    for b in beads:
        if b.get("status") == "closed" or b.get("id") in closing_convoy_ids:
            continue
        meta = b.get("metadata") or {}
        for k in ("gc.drain_member_id", "gc.source_bead_id", "gc.parent_bead_id"):
            v = str(meta.get(k) or "").strip()
            if v:
                open_refs.add(v)
        parent = str(b.get("parent") or "").strip()
        if parent:
            open_refs.add(parent)

    candidate_sources = set(convoys_by_source.keys()) | set(wf_by_source.keys())
    eligible_sources: list[dict[str, Any]] = []

    for src_id in sorted(candidate_sources):
        src = by_id.get(src_id)
        if not src or src.get("status") != "open":
            continue
        if src_id in open_refs:
            refusals.append(f"{src_id}: still referenced by open work; skipped source cleanup")
            continue
        if src_id in failed_sources:
            refusals.append(f"{src_id}: associated workflow in another store did not pass; preserving open source bead")
            continue
        if src.get("closed_at"):
            refusals.append(f"{src_id}: source bead has prior closed_at (reopened); preserving open source bead")
            continue

        attached_wfs: dict[str, dict[str, Any]] = {}
        convoys_done = True
        for c in convoys_by_source.get(src_id, []):
            cid = c.get("id") or ""
            if c.get("status") != "closed" and cid not in closing_convoy_ids:
                convoys_done = False
            for w in wf_by_convoy.get(cid, []):
                if w.get("id"):
                    attached_wfs[w["id"]] = w
        for w in wf_by_source.get(src_id, []):
            if w.get("id"):
                attached_wfs[w["id"]] = w

        if not convoys_done or not attached_wfs:
            continue

        wlist = list(attached_wfs.values())
        if not all(is_owned_workflow(w, owned_formulas, owned_prefixes) for w in wlist):
            refusals.append(f"{src_id}: associated workflow is not owned by this pack; preserving open source bead")
            continue
        if not all(w.get("status") == "closed" for w in wlist):
            continue
        if any(open_children_by_root.get(w["id"], 0) > 0 for w in wlist if w.get("id")):
            continue
        if not all((w.get("metadata") or {}).get("gc.outcome") == "pass" for w in wlist):
            refusals.append(f"{src_id}: associated workflow did not pass (gc.outcome != pass); preserving open source bead")
            continue

        ts_list = [parse_ts(w.get("closed_at") or w.get("updated_at")) for w in wlist]
        src_ts = parse_ts(src.get("updated_at"))
        if any(t is None for t in ts_list) or src_ts is None:
            refusals.append(f"{src_id}: timestamp unavailable; skipped source cleanup")
            continue
        latest_wf = max(t for t in ts_list if t is not None)
        if src_ts > latest_wf:
            refusals.append(f"{src_id}: source bead updated after latest workflow closed; preserving open source bead")
            continue
        if (now - latest_wf) < min_age_seconds or (now - src_ts) < min_age_seconds:
            continue

        eligible_sources.append({
            "id": src_id,
            "kind": "source_bead",
            "convoy_ids": sorted({c["id"] for c in convoys_by_source.get(src_id, []) if c.get("id")}),
            "workflow_ids": sorted(attached_wfs.keys()),
            "reason": "Auto-cleanup: all attached workflows passed and closed",
        })

    return eligible_convoys, eligible_sources, refusals
