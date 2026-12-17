# Data dictionary

Generated from the import schema. Required columns must be present and non-empty.

## Time convention

Work calendars and the single time convention used across the engine.

Convention (applies everywhere):
- Time is an integer calendar-day index counted from the project's ``origin`` date.
- An activity occupies working days only. ``start`` is the index of its first
  working day; ``finish`` is exclusive: the index after its last working day.
- A zero-duration milestone has ``start == finish`` on a working day.
- Lags are calendar days added to the predecessor's exclusive finish; the
  successor then rolls forward to its own next working day.
- Durations and float are counted in working days of the activity's calendar.
- Milestone variance and recovery are reported in calendar days.

## projects

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Project identifier |
| name | text | yes | Project name |
| timezone | text | yes | IANA timezone of site records |
| status_date | date | yes | Data date; progress after it is ignored |
| baseline_start | date | yes | Baseline start; day 0 of the time index |
| contract_completion | date | yes | Contractual completion date |
| calendar_id | id | yes | Default project work calendar |
| finish_activity_id | id | yes | Milestone activity that marks completion |
| currency | text | yes | Reporting currency; must be AED |
| duration_unit | text | yes | Duration unit; must be working_day |
| synthetic | bool | yes | true for generated records |

## calendars

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| calendar_id | id | yes | Calendar identifier |
| name | text | yes | Calendar name |
| working_weekdays | text | yes | Comma list of Mon..Sun |

## calendar_exceptions

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| calendar_id | id | yes | Calendar |
| date | date | yes | Exception date |
| working | bool | yes | true = working day override, false = non-working |
| reason | text | no | Reason |

## milestones

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| milestone_id | id | yes | Milestone identifier |
| name | text | yes | Milestone name |
| activity_id | id | yes | Milestone activity |
| contract_date | date | yes | Contractual date |
| baseline_date | date | yes | Baseline date |

## activities

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| activity_id | id | yes | Task identifier |
| wbs | text | yes | WBS code |
| name | text | yes | Activity name |
| kind | enum:task|milestone|gate | yes | Activity type |
| calendar_id | id | yes | Work calendar |
| baseline_duration | int | yes | Baseline duration, working days |
| duration | int | yes | Current planned duration, working days |
| baseline_start | date | no | Baseline start |
| baseline_finish | date | no | Baseline finish (last working day) |
| trade | text | no | Trade |
| zone | text | no | Zone or floor group |

## dependencies

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| dependency_id | id | yes | Link identifier |
| predecessor_id | id | yes | Predecessor activity |
| successor_id | id | yes | Successor activity |
| type | enum:FS | yes | Relationship type; only FS is supported |
| lag_days | int | yes | Lag in calendar days after predecessor finish |

## activity_modes

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| mode_id | id | yes | Approved alternative execution mode |
| activity_id | id | yes | Activity |
| name | text | yes | Mode description |
| duration | int | yes | Duration in this mode, working days |
| premium_per_day_aed | money | yes | Incremental AED per working day |
| fixed_cost_aed | money | yes | One-off incremental AED |
| approved | bool | yes | Approved for use in recovery planning |

## resources

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| resource_id | id | yes | Resource identifier |
| name | text | yes | Name |
| kind | enum:crew|equipment | yes | Crew or equipment |
| skill | text | yes | Skill or equipment class |
| capacity | int | yes | Units available per day |
| calendar_id | id | yes | Resource calendar |
| subcontractor | text | no | Subcontractor name |
| available_from | date | no | Window start |
| available_to | date | no | Window end (inclusive) |

## allocations

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| activity_id | id | yes | Activity |
| mode_id | id | yes | NORMAL or an activity mode |
| resource_id | id | yes | Resource |
| units | int | yes | Units used per day |

## resource_options

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| option_id | id | yes | Option identifier |
| resource_id | id | yes | Resource receiving extra capacity |
| extra_units | int | yes | Extra units |
| window_start | date | yes | First day |
| window_end | date | yes | Last day (inclusive) |
| mobilisation_aed | money | yes | One-off mobilisation charge |
| daily_rate_aed | money | yes | Charge per calendar day of the window |
| description | text | yes | Description |
| approved | bool | yes | Approved for use in recovery planning |

## progress

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| record_id | id | yes | Progress record |
| activity_id | id | yes | Activity |
| record_date | date | yes | Date of record |
| actual_start | date | no | Actual start |
| actual_finish | date | no | Actual finish |
| remaining_duration | int | no | Remaining working days |
| percent_complete | float | yes | 0-100 |
| quantity_done | float | no | Installed quantity |
| quantity_total | float | no | Total quantity |
| quantity_unit | text | no | Unit |
| evidence_id | id | yes | Supporting evidence reference |

## approved_changes

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| change_id | id | yes | Change identifier |
| activity_id | id | yes | Activity |
| duration_delta | int | yes | Added working days |
| approved_on | date | yes | Approval date |
| evidence_id | id | yes | Evidence |
| description | text | no | Description |

## orders

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| order_id | id | yes | Purchase order |
| item | text | yes | Item |
| supplier | text | yes | Supplier |
| quantity | int | yes | Ordered quantity |
| unit | text | yes | Unit |
| order_date | date | yes | Order date |
| supplier_lead_days | int | yes | Quoted lead time, calendar days |
| baseline_eta | date | yes | ETA in the baseline |
| revised_eta | date | yes | Latest supplier ETA |
| revision_date | date | no | When the ETA was revised |
| eta_confidence | text | yes | confirmed | supplier_estimate |
| evidence_id | id | yes | Evidence |

## delivery_options

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| option_id | id | yes | Delivery option |
| order_id | id | yes | Order |
| name | text | yes | Name |
| charge_aed | money | yes | Incremental delivery charge |
| is_default | bool | yes | Current committed option |
| approved | bool | yes | Permitted alternative |

## deliveries

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| delivery_id | id | yes | Delivery line |
| order_id | id | yes | Order |
| option_id | id | yes | Delivery option |
| planned_date | date | yes | Delivery date |
| quantity | int | yes | Quantity |
| unit | text | yes | Unit; must match order |

## material_links

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| order_id | id | yes | Order |
| activity_id | id | yes | Installation activity |
| quantity_required | int | yes | Quantity needed before start |
| sequence | int | yes | Allocation order |

## gates

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| gate_id | id | yes | Gate |
| activity_id | id | yes | Gate activity |
| name | text | yes | Name |
| kind | enum:inspection|safety | yes | Inspection or safety gate |
| responsible_role | text | yes | Role that signs off |
| status | enum:passed|pending|failed | yes | Status |
| evidence_id | id | yes | Evidence |
| earliest_review_slot | date | no | Earliest review slot for unresolved gates |
| baseline_slot | date | no | Slot assumed in the baseline |

## resequence_options

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| option_id | id | yes | Option |
| name | text | yes | Name |
| fixed_cost_aed | money | yes | One-off cost |
| description | text | yes | Description |
| approved | bool | yes | Approved alternative logic |

## resequence_links

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| option_id | id | yes | Option |
| replaces_dependency_id | id | yes | Recorded link this replaces |
| predecessor_id | id | yes | Replacement predecessor |
| successor_id | id | yes | Successor |
| lag_days | int | yes | Lag, calendar days |

## costs

| Column | Type | Required | Description |
|---|---|---|---|
| project_id | id | yes | Owning project |
| item_id | id | yes | Cost line |
| category | enum:baseline|commitment|budget_revision | yes | Category |
| amount_aed | money | yes | Amount |
| basis | text | yes | Payment basis |
| description | text | yes | Description |
| effective_date | date | yes | Effective date |
