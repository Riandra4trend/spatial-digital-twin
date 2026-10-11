"""What-if simulation (PRD DT-FR-60..64): scenario = layout option + demand + staffing + service times.

Public API::

    from app.sim import run_scenario, run_single, compare, calibrate, TEMPLATES
    template = TEMPLATES["cafe_service"]
    result = run_scenario(layout, template.default_config())     # 10 seeds in parallel → KPI ranges

Modules: ``schemas`` (models), ``demand`` (arrivals, PRD 1 history), ``geometry`` (walking network, queue slots),
``crowd`` (Weidmann walking speed, Fruin hotspots), ``runtime`` (SimPy building blocks), ``templates`` (café,
retail, event, warehouse), ``engine`` (seeds, workers, aggregation), ``compare``, ``calibration`` and ``movement``
(evacuation check, optional JuPedSim). All numbers come from the simulator.
"""
from __future__ import annotations

from .calibration import calibrate
from .compare import compare
from .demand import generate_arrivals, history_profile, profile_from_history
from .engine import prepare, run_scenario, run_single
from .schemas import (
    ENGINE_VERSION, DemandProfile, Distribution, KpiRange, ObservedMetrics, RunResult, ScenarioConfig,
    ScenarioValidationError, SimulationResult, Staffing,
)
from .templates import TEMPLATES, get_template, templates_for

__all__ = [
    "ENGINE_VERSION", "TEMPLATES", "DemandProfile", "Distribution", "KpiRange", "ObservedMetrics", "RunResult",
    "ScenarioConfig", "ScenarioValidationError", "SimulationResult", "Staffing", "calibrate", "compare",
    "generate_arrivals", "get_template", "history_profile", "prepare", "profile_from_history", "run_scenario",
    "run_single", "templates_for",
]
