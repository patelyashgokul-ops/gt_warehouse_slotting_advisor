Warehouse Slotting Advisor ? Phase 1
====================================
Publisher: Golok Technology | Version 20.0.1.0.0 | Odoo 20 Community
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
in meters, cubic meters and kilograms per inventory UoM. Zero means unknown.
Incomplete profiles cannot be eligible. Enter reviewed measurements and a
measurement source; ordinary storage is the only supported eligibility class.
Standard product weight/volume can be used through explicit unit conversion.
No standard product measurements, stock, locations or strategies are modified.

Define nonoverlapping parent racks first, then internal leaf bins. A bin's
usable volume cannot exceed the rectangular dimensional envelope. Rack/bin
limits are configuration, not an engineering safety certification. Existing
Odoo storage category restrictions remain in force for later planning.

No analysis, recommendation, transfer or scheduler is implemented in Phase 1.
Planners currently have read access; their generation privileges arrive later.
The future workflow architecture and acceptance baseline are retained in .test.

Tests and release
-----------------
See .test/warehouse_slotting_advisor/commands.ps1 and traceability.md.
Use disposable databases only. Final publication: NOT READY TO PUBLISH.
License declared OPL-1; final legal compatibility and branding review is Phase 6.
