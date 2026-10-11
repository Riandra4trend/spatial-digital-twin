"""Scenario templates per space type (DT-FR-60).

Each template documents its model in its module docstring and in :meth:`Template.assumptions` (plain language,
with the scenario's own numbers), validates layouts with clear messages and declares its KPIs.
"""
from __future__ import annotations

from ..schemas import ScenarioValidationError
from .base import KpiSpec, SeatManager, Template
from .cafe import CafeServiceTemplate
from .event import EventArrivalTemplate
from .retail import RetailCheckoutTemplate
from .warehouse import WarehousePickingTemplate

TEMPLATES: dict[str, Template] = {t.id: t for t in (
    CafeServiceTemplate(), RetailCheckoutTemplate(), EventArrivalTemplate(), WarehousePickingTemplate(),
)}


def get_template(template_id: str) -> Template:
    """The template with this id; raises :class:`ScenarioValidationError` listing the available ones."""
    try:
        return TEMPLATES[template_id]
    except KeyError:
        raise ScenarioValidationError([f"Unknown template '{template_id}'; available: {', '.join(TEMPLATES)}."]
                                      ) from None


def templates_for(space_type: str) -> list[Template]:
    """Templates meant for a space type (all of them for 'other')."""
    if space_type == "other":
        return list(TEMPLATES.values())
    return [t for t in TEMPLATES.values() if space_type in t.space_types]


__all__ = ["TEMPLATES", "KpiSpec", "SeatManager", "Template", "get_template", "templates_for"]
