Warehouse Slotting Advisor - Release 20.0.6.0.0
==============================================

Golok Technology | Odoo 20 Community | USD 179 | OPL-1
Support: patelyash.gokul@gmail.com

Customer instructions are in docs/installation.rst, docs/customer_guide.rst and
docs/calculation_reference.rst. Read RELEASE_STATUS.rst before using a release
candidate. Phase 6 verification and exact artifact evidence are retained under
.test/warehouse_slotting_advisor/phase_06/. The acceptance baseline is unchanged.

The development notes below are retained as historical evidence; current release
status and the customer guides supersede their dated phase-completion statements.

Historical development notes
=============================

Warehouse Slotting Advisor - Phase 4
====================================
Publisher: Golok Technology | Version 20.0.4.0.0 | Odoo 20 Community
Support / Schedule Demo: patelyash.gokul@gmail.com

Configuration
-------------
Install with stock and mail. As an administrator assign Slotting Viewer,
Planner or Manager and authorized slotting warehouses on the user form.
These roles do not grant stock operator permissions. Product profiles apply
within their company; policy and location profiles also require explicit
warehouse authorization.

Inventory > Warehouse Slotting > Configuration contains policies, rack/bin
profiles and product variant profiles. Enter normalized physical measurements
in meters, cubic meters and kilograms per inventory UoM. Zero product measurements
mean unknown. Location limits can explicitly be marked known at zero.
Incomplete profiles cannot be eligible. Enter reviewed measurements and a
measurement source; ordinary storage is the only supported eligibility class.
Standard product weight/volume can be used through explicit unit conversion.
No standard product measurements, stock, locations or strategies are modified.

Define nonoverlapping parent racks first, then internal leaf bins. A bin's
usable volume cannot exceed the rectangular dimensional envelope. Rack/bin
limits are configuration, not an engineering safety certification. Existing
Odoo storage category restrictions remain in force for later planning.

Analysis
--------
Planners with standard inventory read permissions can create an Analysis Run.
Select the company, warehouse, active policy, exact physical collection bins,
historical local dates, IANA timezone and explicit analysis working days. Complete
the period before today. Select only the actual physical pick operation types.
Internal collection is supported through the warehouse's standard Pick operation
and an unambiguous linked customer delivery flow. Ambiguous movements are flagged.

Run Analysis creates immutable velocity, warehouse product, bin, rack and exception
snapshots. Failed calculations roll back partial results. Create a new run after
correcting data; acknowledgements never clear blocking conditions. Viewers can read
authorized completed results. Warehouse scope revocation takes effect immediately.

Events count a completed picking/product variant/exact source location once, even
with multiple lots or move lines. Quantity is already normalized by standard Odoo.
ABC ranks physical events with stable ID ties and cumulative-before thresholds.
No reliable events means Unclassified, with a distinct zero/unreliable reason.

Physical occupancy includes reservations, ownership, tracking and packages. Unknown
measurements block usable capacity. Negative quants never offset positive occupancy.
External package dimensions plus measured shipping gross weight replace contained
weight and volume once at the outermost current container. Missing package data
blocks capacity; fixed handling loads belong in the location profile.

Capacity is an analytical estimate, never a reservation or engineering certification.
The service validates fixed orientation, bin volume/load, aggregate rack load,
category descendants, mixing and applicable standard storage category restrictions.
Full-source relocation eligibility excludes reservations, tracking, packages and
third-party ownership. No recommendations, transfers or schedulers are created by
analysis. Phase 3 adds advisory planning with simulated capacity allocations.

The supported service interfaces are documented in
.test/warehouse_slotting_advisor/phase_02/integration_contract.rst.

Tests and release
-----------------
See .test/warehouse_slotting_advisor/phase_02/commands.ps1 and the original
.test/warehouse_slotting_advisor/traceability.md. The canonical AC-01 through AC-35
baseline remains .test/acceptance_criteria.md.
Use disposable databases only. Final publication: NOT READY TO PUBLISH.
License declared OPL-1; final legal compatibility and branding review is Phase 6.

Phase 3 advisory planning
-------------------------
From a completed Analysis Run, an authorized Planner can select Generate
Recommendations. Review Slotting Plans, Recommendations and Planning Data Quality
Exceptions under Inventory / Warehouse Slotting. The analysis period and source-bin
pick history are historical; plan generation refreshes physical stock and pending
inbound transfers. Reserved, tracked, packaged, owned or otherwise unsupported source
stock blocks the complete source SKU. Unknown physical capacity blocks destinations.

Each source has up to three deterministic, physically and financially eligible bins.
Only the selected bin consumes capacity within that advisory scenario. Alternatives
are generation-time snapshots, not reservations. Recalculate New Revision on a plan
or an alternative to refresh all affected allocations while preserving prior results.
Old independent plans do not consume live capacity. Latest Revision identifies the
current scenario version; old calculations remain immutable.

Access seconds, labor rates and relocation labor are explicit assumptions. Estimated
labor value is not guaranteed cash savings. ROI is undefined when relocation cost is
zero; payback and financial totals apply to selected recommendations. No stock
transfer, reservation, approval, global capacity acquisition or execution is provided
in Phase 3. Manager approval and execution require live Phase 4 revalidation.

The implementation/financial/capacity/security contract and reproducible commands are
in .test/warehouse_slotting_advisor/phase_03/architecture.rst and commands.ps1.
Optional demo: demo.phase3_fixture.create_planning_demo(env), restricted to named
disposable demo databases. It extends the Phase 2 fixture and creates no advisor
relocation transfers. The full completion report and measured evidence are in the
same phase_03 directory. Publication remains NOT READY TO PUBLISH.

Phase 4 controlled relocation
-----------------------------
Managers review the Approval Queue, run Revalidate and use Manager Decision to
approve, reject, defer or cancel. Rejection, deferral and cancellation need a
meaningful reason. Approval acquires a capacity obligation after checking current
full-source stock, exact locations, bin/rack capacity, incoming stock and financial
assumptions. It creates no physical movement or stock reservation. Original
calculations remain immutable; material changes require a new revision. New
revisions never silently supersede active approved or executing relocations.

Create Internal Transfer needs both manager authorization and standard Inventory
creation rights. Configure an active warehouse-specific Internal Transfers operation
type. The one linked transfer starts draft. Repeated requests return the existing
transfer, including its cancelled historical record; replacements require a new
recommendation. Capacity Commitments and Audit History are read-only.

Stock operators follow standard Odoo confirmation, reservation and validation.
Administrators must explicitly assign the operator's allowed slotting warehouses;
this does not grant financial access or new standard Inventory permissions. Execute
the entire approved loose, untracked, company-owned SKU to the one approved bin.
Changing product, demand, UoM, locations, ownership, packages or advisor linkage is
blocked. Partial completion, excess quantities, backorders and duplication are
unsupported. The relocation's own legitimate reservations are recognized; unrelated
reservations block it. Current stock and capacity are checked before physical
execution, including lower-level stock completion entry points.

Completion and commitment fulfillment require actual matching native stock
evidence. Revalidate can persist a stale reason; stale transfers keep their capacity
obligation until safely cancelled. Use the manager decision workflow to cancel
unfinished transfers with a reason. Completed moves cannot be erased or reversed
by the advisor. Reconcile Status detects inconsistent evidence without moving stock.

Audit success events share business transactions. Exceptions that roll back cannot
promise durable failure audit rows; diagnostic server logs retain the blocked
operation's reason. Audit protection covers application authorization, not database
administrators. Generic internal review activities contain no financial assumptions.

Warehouse transaction fences also coordinate supported ordinary stock quantity and
reservation mutations. They do not enforce advisor bin/rack capacity on unrelated
Inventory movements. Large or heavily contended warehouses need measured validation.
No automatic transfer execution, scheduled analysis, final dashboard or accounting
savings entries are introduced. Estimated labor value remains an estimate after a
relocation completes. Phase 4 evidence and the Phase 5 interface contract are under
.test/warehouse_slotting_advisor/phase_04/. Publication: NOT READY TO PUBLISH.

Phase 5 management and automation layer
---------------------------------------
Version 20.0.5.0.0 extends those earlier checkpoints with a native OWL dashboard,
authorized server-side aggregates, historical physical/projected capacity reports,
execution and financial review lists, event graph/pivot views, native export,
printable HTML summary and immutable fixed-cohort before/after comparisons.

Dashboard Refresh only reads records. Select one company and a completed analysis /
planning revision; do not combine overlapping historical windows, currencies or
projection periods. Observed physical pick counts, configured estimated access
effort and projected labor value are separate metrics. Historical missing data is
unavailable rather than zero. Current commitments are labeled separately from
analysis-time capacity. No guaranteed or measured employee savings are claimed.

Optional daily/weekly/monthly analysis reuses the existing analysis/planning
services under an explicitly authorized non-superuser execution identity. Both
policy and native cron are disabled by default. An administrator must explicitly
enable the cron as well as the policy. No scheduled operation approves a proposal,
acquires an approved commitment, creates a transfer, reserves or moves stock.
Stable occurrence identities, database uniqueness, the warehouse transaction fence
and bounded missed-run handling protect retries. Native cron progress owns commits;
diagnostic durability follows its real transaction boundaries.

Optional generic internal activities summarize new analyses/plans and operational
review. Recipient authorization and activity identity are checked; completing a
task does not resolve a stock restriction. Ordinary unlinked transfers preserve
native recomputation/backorder behavior while sharing the stock mutation fence.

Customer workflow and limitations: docs/customer_guide.rst.
Phase 5 implementation, tests, real UI screenshots, source/API evidence, measured
performance and the Phase 6 handoff: .test/warehouse_slotting_advisor/phase_05/.
Final publication remains NOT READY TO PUBLISH; Apps Store design, release ZIP,
license review and final customer acceptance belong to Phase 6.
