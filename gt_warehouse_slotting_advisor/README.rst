Warehouse Slotting Advisor - Phase 2
====================================
Publisher: Golok Technology | Version 20.0.2.0.0 | Odoo 20 Community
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
analysis. Phase 3 owns candidate discovery, ranking and capacity commitments.

The supported service interfaces are documented in
.test/warehouse_slotting_advisor/phase_02/integration_contract.rst.

Tests and release
-----------------
See .test/warehouse_slotting_advisor/phase_02/commands.ps1 and the original
.test/warehouse_slotting_advisor/traceability.md. The canonical AC-01 through AC-35
baseline remains .test/acceptance_criteria.md.
Use disposable databases only. Final publication: NOT READY TO PUBLISH.
License declared OPL-1; final legal compatibility and branding review is Phase 6.
