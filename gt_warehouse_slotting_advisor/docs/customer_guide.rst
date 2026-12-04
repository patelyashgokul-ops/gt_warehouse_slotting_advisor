Warehouse Slotting Advisor - Customer Guide
===========================================

Golok Technology · Odoo 20 Community · USD 179 · OPL-1
Support: patelyash.gokul@gmail.com

This guide describes the implemented MVP. Read installation.rst for installation,
upgrades and support, and calculation_reference.rst for formulas and examples.
Check RELEASE_STATUS.rst before deploying a release candidate.

Getting started
---------------
Install the custom addon with the standard Inventory and Discuss/mail dependencies.
Use a supported Odoo 20 Community installation. Back up
your database before an ordinary production upgrade. Test configuration and stock
execution in a disposable database first.

An administrator assigns Warehouse Slotting roles and explicit Authorized slotting
warehouses on each user. Company access and standard Inventory permissions remain
separate. Warehouse authorization does not grant standard stock permissions.

* Viewer: read authorized completed analyses, dashboard and permitted reports.
* Planner: generate analyses, advisory plans/revisions and controlled comparisons.
  Standard Inventory read permissions are required to analyze stock.
* Manager: configure physical profiles/policies, decide recommendations and create
  draft internal transfers when standard stock permissions permit.
* Stock operator: use authorized standard stock operations. An operator without an
  advisor role cannot read confidential recommendation calculations or dashboard.

Native export also requires Odoo's standard Export permission. Viewer access alone
does not grant that permission. Standard transfer timestamps/details require
standard Inventory access; protected recommendation completion remains reportable.

Open Inventory → Warehouse Slotting → Configuration → Slotting Policies. Choose
the exact company, warehouse and physical collection operation types. Select a
responsible manager. Define lookback and working days, cumulative ABC thresholds,
estimated labor rate, relocation expense, projection working days, minimum net
benefit and maximum payback working days. These are assumptions, not measured costs.

Create company-specific product variant physical profiles. Provide measured unit
length, width, height, weight and usable volume per inventory unit. Record the
measurement source and review date. Explicit standard-product measurements use
native Odoo unit conversion. Complete ordinary-storage requirements before enabling
eligibility. Missing measurements block affected decisions.

Configure existing internal leaf locations as bins and nonoverlapping parent
locations as racks. Define dimensions, usable volume, supported gross load, fixed
load, storage restrictions and mixing policy. Specify estimated access seconds per
physical pick. Racks have configured load limits; these are not structural safety
certificates. Unknown load/capacity is not treated as unlimited.

Operational workflow
--------------------
1. Under Planning → Analysis Runs, create a historical request. Explicitly select
   physical source bins, local timezone, inclusive dates ending before today and
   positive working days no greater than the window length. Run Analysis.
2. Review product velocity and ABC classification. A physical pick event follows
   the documented completed picking/product/source definition, rather than quantity
   or raw move-line count. Packing, returns, advisor relocations and unrelated legs
   are excluded. No reliable history is Unclassified, not proof of slow demand.
3. Review physical occupancy, parent-rack loads and Data Quality Exceptions. Correct
   source configuration or Inventory records through their standard interfaces.
   Acknowledge only records review ownership; it never bypasses a safety check.
4. Generate Recommendations. Open the immutable plan revision, source recommendation
   and candidate comparison. Only the selected destination contributes to scenario
   totals. New assumptions or a different destination require a new revision.
5. Review estimated labor value, relocation cost, net projected benefit and payback
   working days. Feasibility is checked independently of financial eligibility.
6. A Manager opens Manager Decision and approves a valid recommendation. Live stock,
   source conflicts, bin and rack capacity and assumptions are revalidated. Approval
   creates an advisor capacity commitment; it does not reserve or move physical stock.
7. Create Internal Transfer creates exactly one linked standard draft internal
   transfer. Repeating creation opens the existing transfer, including a cancelled
   historical link. It does not confirm, reserve or validate the transfer.
8. An authorized standard operator confirms, reserves, marks the entire approved
   quantity picked and validates through the normal Inventory workflow. Exact product,
   inventory UoM, source, destination, quantity and capacity are checked again.
9. Review actual standard completion and fulfilled commitment, then Audit History.
   Completed recommendations require verified full native execution. Approval alone
   is never completion. Cancellation and stale/blocked states remain visible.

Management reporting
--------------------
The Dashboard defaults to an authorized warehouse's latest completed analysis,
never an incomplete or failed run. Company/warehouse, analysis/revision, date,
ABC/category and workflow filters are validated on the server. The run/revision
selectors show a bounded recent set; native Analysis Runs retains older history.
Refresh reloads data without generating analysis, planning, approval or stock work.

Analysis and stock snapshot times are displayed in UTC. Capacity, readiness,
velocity and ABC figures describe those historical snapshots. Workflow states and
the separately labeled current active-commitment count describe current records.
The dashboard does not silently recompute physical capacity at refresh time.

KPI cards link to their defining record domains. Physical pick totals come from
one summary per product variant. ABC product share and physical-pick-event share
are separate observed distributions. Their percentages are not the policy's
cumulative classification thresholds. Tooltips explain KPI definitions.

Bin Capacity lists known physical occupancy separately from pending inbound and
additional approved commitments at analysis time. The existing obligation ledger
counts a linked advisor transfer once. Projected volume equals physical volume +
pending inbound volume + additional advisor commitment volume. Rack additional
load follows the same ledger and does not count a covered same-rack movement twice.
Use a new analysis for a fresh projected snapshot. Detailed JSON preserves original
measurements and explicit null/unknown values.

Weighted configured-bin utilization = sum known occupied volume / sum compatible
known configured volume × 100. Coverage and incomplete data are disclosed. Do not
average bin percentages. Missing metrics display a dash/unknown state. Capacity
export replaces undefined derived values with Not available, rather than zero.

Financial totals use one selected company currency and one plan revision/projection
period. Proposed, currently approved/unexecuted and completed relocation estimates
are separate stages. Cancelled/rejected/superseded proposals are excluded from
ordinary opportunities. Other historical revisions remain available explicitly.
Portfolio payback = eligible relocation cost / positive daily estimated labor
value. Individual payback days and ROI percentages are never added. Legacy rows
without captured raw portfolio metrics have unavailable hours/payback.

Estimated Financial Impact uses native recommendation lists; use the dashboard for
authorized, period-compatible portfolio totals. Native financial graph/pivot
aggregation is disabled to avoid mixed currencies and incompatible periods.
Velocity graph/pivot views aggregate physical event counts, with run scope visible.
Capacity charts count readiness states; they do not add raw utilization percentages.

Use native list search, group-by, saved filters and Export for authorized records.
Always retain run, warehouse, currency, UoM, completeness and projection context when
reviewing exports. A concise Estimated Warehouse Improvement Summary is available
through the analysis Print menu as native printable HTML; use the browser's print
function. No external reporting service or accounting entry is involved.

Before/after comparison
-----------------------
Use Analytics → Generate Comparison as a Planner. Select the warehouse, two
completed analyses and one completed relocation per product in the fixed cohort.
Validate assumptions before generating the immutable report.

The baseline must end before all selected relocations complete, and follow-up must
begin after their completion. Both windows must use the same company, warehouse,
source scope, physical-pick definition, operation scope, timezone, financial and
physical-layout/accessibility assumptions and compatible captured UoM semantics.
Each selected product needs positive reliable history in both windows. The MVP
rejects an incomplete cohort instead of silently dropping products. Legacy runs
without the required snapshots cannot produce a reliable comparison.

Estimated total effort = physical events × configured source access seconds.
Average estimated seconds per pick = estimated effort / physical events. Daily
estimates use the actual snapshot working-day count for each window. Fixed-demand
normalization sums each product's baseline daily events × (baseline average access
seconds − follow-up average access seconds). Normalized improvement divides that
sum by baseline cohort daily estimated effort. This preserves the baseline product
demand mix. Raw daily effort and per-pick improvement are different metrics.

Negative improvement is retained. Zero denominators are undefined. Configured access
seconds are not measured employee picking-cycle durations. The comparison does not
establish that relocation caused every observed change.

Optional automation
-------------------
Both the policy's Automatic analysis setting and the global Warehouse Slotting:
optional advisory analysis Scheduled Action are disabled on installation. An
authorized manager configures the policy; an administrator explicitly enables the
native Scheduled Action when desired. Upgrades preserve an administrator's explicit
native-cron choice through noupdate configuration.

Select an active, non-superuser execution identity with Planner, standard Inventory,
company and explicit warehouse permissions. Choose physical source bins, daily /
weekly / monthly frequency, preferred local hour and IANA timezone. Weekly schedules
use a selected weekday; monthly schedules clamp the selected day at month end and
restore that day in longer months. Repeated DST hours use standard time once; skipped
times advance to the first valid local minute. Lookback and working-day assumptions
reuse the policy. Optional advisory plan generation and internal activities are
independent controls. Notifications are disabled by default.

Only the latest due occurrence is processed after an outage. Earlier missed periods
are recorded as skipped, never successful. Review Scheduled Execution History for
actual attempts, linked analyses/plans and concise failure summaries. Up to 50 due
operations are processed per native-cron invocation; other due policies are handled
on subsequent calls. The native scheduler owns transactions and progress commits.
Failure evidence is durable only if the native transaction commits; a whole-job
rollback leaves server diagnostics, not a promised persistent failure row.

Successful analysis is reused if optional planning fails. Safe retries use the same
scheduled occurrence identity. Execution never approves recommendations, acquires
approved commitments, creates transfers, reserves inventory or changes stock.
If execution identity access is revoked, processing is blocked rather than elevated.

Optional internal activities summarize an analysis and a new plan, then identify
specific approval/execution/deferred/stale review work. Repeated pending activities
are deduplicated; workflow transitions remove obsolete advisor tasks. Scheduled
failure activities update on a successful retry. Recipients must be authorized
responsible managers. Activity text contains no labor-rate or benefit amounts.
Closing an activity never resolves stock/capacity restrictions by itself.

Limitations and troubleshooting
-------------------------------
There is no autonomous stock movement, partial relocation, multi-bin splitting,
cross-warehouse execution, tracked/packaged/consigned relocation execution,
geometric packing, certified rack engineering, AI forecasting, route optimization,
measured employee surveillance or guaranteed financial savings. No accounting,
payroll or timesheet entry represents these estimates. Ordinary unrelated Inventory
workflows remain standard; the advisor does not enforce universal warehouse capacity.

* Missing dimensions/weight/volume: complete reviewed product/bin profiles and run
  a new analysis. Unknown package or fixed load requires actual warehouse review.
* Missing rack limits: enter a supported configured load estimate with appropriate
  warehouse engineering input. Do not interpret software estimates as certification.
* No valid history: check historical dates, exact source bins and physical operation
  types. Internal collection must have an unambiguous customer-delivery relationship.
* Reserved stock: resolve its standard reservation in its own operation. The advisor
  does not silently unreserve another transfer or reduce the approved quantity.
* Capacity conflict: inspect physical stock, pending inbound and active commitments.
  Review the affected native movement; do not bypass a blocking exception.
* Stale proposal: review material changes and generate a fresh analysis/revision.
  Historical financial snapshots do not change when labor rates change.
* Blocked transfer: verify exact full quantity, locations, ownership, loose untracked
  stock and current capacity. Use controlled manager cancellation when appropriate.
* Scheduler failure: verify active policy/warehouse, execution user and manager scope,
  selected bins, dates/timezone and stock permissions. Review logs and safely retry.
* Access error: ask an administrator to verify role, company, explicit warehouse,
  standard Inventory and Export permissions. Hiding a menu does not grant access.
