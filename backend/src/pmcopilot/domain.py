"""In-memory project dataset used by the scheduling, cost and validation engines."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

FILS_PER_AED = 100


def aed_to_fils(value: str | Decimal | int) -> int:
    """Exact AED -> fils. Rejects more than two decimal places instead of rounding."""
    try:
        amount = Decimal(str(value).strip().replace(",", ""))
    except InvalidOperation as exc:
        raise ValueError(f"invalid AED amount '{value}'") from exc
    if not amount.is_finite():
        raise ValueError(f"invalid AED amount '{value}'")
    fils = amount * FILS_PER_AED
    if fils != fils.to_integral_value():
        raise ValueError(f"AED amount '{value}' has more than two decimal places")
    return int(fils)


def fils_to_aed(fils: int) -> Decimal:
    return (Decimal(fils) / FILS_PER_AED).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)


@dataclass(frozen=True)
class Project:
    project_id: str
    name: str
    timezone: str
    status_date: date
    baseline_start: date
    contract_completion: date
    calendar_id: str
    finish_activity_id: str
    currency: str = "AED"
    duration_unit: str = "working_day"
    synthetic: bool = True


@dataclass(frozen=True)
class Milestone:
    milestone_id: str
    name: str
    activity_id: str
    contract_date: date
    baseline_date: date


@dataclass(frozen=True)
class Activity:
    activity_id: str
    wbs: str
    name: str
    kind: str  # task | milestone | gate | delivery
    calendar_id: str
    baseline_duration: int
    duration: int  # current planned duration before progress
    trade: str = ""
    zone: str = ""
    baseline_start: date | None = None
    baseline_finish: date | None = None


@dataclass(frozen=True)
class Dependency:
    dependency_id: str
    predecessor_id: str
    successor_id: str
    lag_days: int = 0
    rel_type: str = "FS"


@dataclass(frozen=True)
class Mode:
    mode_id: str
    activity_id: str
    name: str
    duration: int
    premium_per_day_fils: int
    fixed_fils: int
    approved: bool = True
    is_default: bool = False

    def cost_fils(self) -> int:
        return self.premium_per_day_fils * self.duration + self.fixed_fils


@dataclass(frozen=True)
class Resource:
    resource_id: str
    name: str
    kind: str  # crew | equipment
    skill: str
    capacity: int
    calendar_id: str
    subcontractor: str = ""
    available_from: date | None = None
    available_to: date | None = None  # inclusive last day


@dataclass(frozen=True)
class Allocation:
    activity_id: str
    mode_id: str
    resource_id: str
    units: int


@dataclass(frozen=True)
class ResourceOption:
    option_id: str
    resource_id: str
    extra_units: int
    window_start: date
    window_end: date  # inclusive
    mobilisation_fils: int
    daily_rate_fils: int
    description: str
    approved: bool = True

    def cost_fils(self) -> int:
        days = (self.window_end - self.window_start).days + 1
        return self.mobilisation_fils + self.daily_rate_fils * days


@dataclass(frozen=True)
class ProgressRecord:
    record_id: str
    activity_id: str
    record_date: date
    actual_start: date | None
    actual_finish: date | None
    remaining_duration: int | None
    percent_complete: float
    quantity_done: float | None
    quantity_total: float | None
    quantity_unit: str
    evidence_id: str


@dataclass(frozen=True)
class ApprovedChange:
    change_id: str
    activity_id: str
    duration_delta: int
    approved_on: date
    evidence_id: str
    description: str = ""


@dataclass(frozen=True)
class Order:
    order_id: str
    item: str
    supplier: str
    quantity: int
    unit: str
    order_date: date
    supplier_lead_days: int
    baseline_eta: date
    revised_eta: date
    revision_date: date | None
    evidence_id: str
    eta_confidence: str = "supplier_estimate"


@dataclass(frozen=True)
class DeliveryOption:
    option_id: str
    order_id: str
    name: str
    charge_fils: int
    is_default: bool
    approved: bool = True


@dataclass(frozen=True)
class Delivery:
    delivery_id: str
    order_id: str
    option_id: str
    planned_date: date
    quantity: int


@dataclass(frozen=True)
class MaterialLink:
    order_id: str
    activity_id: str
    quantity_required: int
    sequence: int


@dataclass(frozen=True)
class Gate:
    gate_id: str
    activity_id: str
    name: str
    kind: str  # inspection | safety
    responsible_role: str
    status: str  # passed | pending | failed
    evidence_id: str
    earliest_review_slot: date | None
    baseline_slot: date | None = None


@dataclass(frozen=True)
class ResequenceOption:
    option_id: str
    name: str
    fixed_fils: int
    description: str
    approved: bool = True


@dataclass(frozen=True)
class ResequenceLink:
    option_id: str
    replaces_dependency_id: str
    predecessor_id: str
    successor_id: str
    lag_days: int


@dataclass(frozen=True)
class CostItem:
    item_id: str
    category: str  # baseline | commitment | budget_revision
    amount_fils: int
    basis: str
    description: str
    effective_date: date


@dataclass
class ProjectData:
    project: Project
    calendars: dict[str, object]  # calendar_id -> CalendarSpec
    milestones: list[Milestone] = field(default_factory=list)
    activities: dict[str, Activity] = field(default_factory=dict)
    dependencies: list[Dependency] = field(default_factory=list)
    modes: list[Mode] = field(default_factory=list)
    resources: dict[str, Resource] = field(default_factory=dict)
    allocations: list[Allocation] = field(default_factory=list)
    resource_options: list[ResourceOption] = field(default_factory=list)
    progress: list[ProgressRecord] = field(default_factory=list)
    changes: list[ApprovedChange] = field(default_factory=list)
    orders: dict[str, Order] = field(default_factory=dict)
    delivery_options: list[DeliveryOption] = field(default_factory=list)
    deliveries: list[Delivery] = field(default_factory=list)
    material_links: list[MaterialLink] = field(default_factory=list)
    gates: list[Gate] = field(default_factory=list)
    resequence_options: list[ResequenceOption] = field(default_factory=list)
    resequence_links: list[ResequenceLink] = field(default_factory=list)
    cost_items: list[CostItem] = field(default_factory=list)

    def recovery_budget_fils(self) -> int:
        """Latest approved acceleration budget revision, or 0 when none is recorded."""
        revisions = sorted(
            (c for c in self.cost_items if c.category == "budget_revision"),
            key=lambda c: (c.effective_date, c.item_id),
        )
        return revisions[-1].amount_fils if revisions else 0

    def latest_progress(self) -> dict[str, ProgressRecord]:
        """Most recent progress record per activity at or before the status date."""
        out: dict[str, ProgressRecord] = {}
        for rec in sorted(self.progress, key=lambda r: (r.record_date, r.record_id)):
            if rec.record_date <= self.project.status_date:
                out[rec.activity_id] = rec
        return out

    def modes_for(self, activity_id: str) -> list[Mode]:
        return [m for m in self.modes if m.activity_id == activity_id]

    def gate_for_activity(self, activity_id: str) -> Gate | None:
        for g in self.gates:
            if g.activity_id == activity_id:
                return g
        return None
