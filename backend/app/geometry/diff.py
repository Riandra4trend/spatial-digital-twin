"""Differences between two layouts: moved, added, removed and resized objects (DT-FR-41)."""
from __future__ import annotations

import math
from typing import Any

from ..schemas.layout import Layout, normalize_angle


def diff_layouts(base: Layout, other: Layout, pos_tol: float = 0.02, rot_tol: float = math.radians(1.0),
                 size_tol: float = 0.01) -> dict[str, Any]:
    a, b = base.object_map(), other.object_map()
    added = [oid for oid in b if oid not in a]
    removed = [oid for oid in a if oid not in b]
    moved, rotated, resized, changed = [], [], [], []
    for oid in a.keys() & b.keys():
        oa, ob = a[oid], b[oid]
        shift = math.dist(oa.position, ob.position)
        if shift > pos_tol or oa.level != ob.level:
            moved.append({"id": oid, "from": oa.position, "to": ob.position, "distance": round(shift, 3)})
        if abs(normalize_angle(oa.rotation - ob.rotation)) > rot_tol:
            rotated.append({"id": oid, "from": oa.rotation, "to": ob.rotation})
        if any(abs(x - y) > size_tol for x, y in zip(oa.size, ob.size)):
            resized.append({"id": oid, "from": oa.size, "to": ob.size})
        if oa.library_id != ob.library_id or oa.label != ob.label or oa.category != ob.category:
            changed.append(oid)

    def coll(name: str) -> dict[str, list[str]]:
        ea = {e.id: e for e in getattr(base, name)}
        eb = {e.id: e for e in getattr(other, name)}
        mod = [i for i in ea.keys() & eb.keys() if ea[i].model_dump() != eb[i].model_dump()]
        return {"added": [i for i in eb if i not in ea], "removed": [i for i in ea if i not in eb], "changed": mod}

    arch = {name: coll(name) for name in ("walls", "openings", "zones", "columns", "rooms", "key_points")}
    n_arch = sum(len(v) for c in arch.values() for v in c.values())
    return {
        "objects": {"added": added, "removed": removed, "moved": moved, "rotated": rotated, "resized": resized,
                    "changed": changed},
        "architecture": arch,
        "summary": {"added": len(added), "removed": len(removed), "moved": len(moved), "rotated": len(rotated),
                    "resized": len(resized), "changed": len(changed), "architecture_changes": n_arch},
    }
