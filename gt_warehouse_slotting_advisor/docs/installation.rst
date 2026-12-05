Installation and support
========================

Warehouse Slotting Advisor by Golok Technology
Technical name: gt_warehouse_slotting_advisor. Release: 20.0.6.0.0.
Commercial price: USD 179. License: OPL-1; see LICENSE.

Requirements
------------
Odoo 20 Community with its standard Inventory (stock) and Discuss (mail) modules.
Enterprise is outside the supported scope. No external service, API key, remote
tracking, additional bundled Python library or accounting integration is required.
Use an Odoo-supported Python/PostgreSQL installation. The release evidence records
the precise tested source revision and platform; this is not a compatibility
guarantee for every later Odoo build.

Windows verification of this candidate encountered an upstream attachment
filestore garbage-collection defect in the recorded Odoo revision. Automated
regression checks use Odoo's supported database attachment storage. Odoo core
was not patched. Have your Odoo administrator verify the chosen attachment
storage backend and operating system before production deployment.

Administrator installation
-------------------------
1. Back up the database and filestore. Test installation in a separate database.
2. Extract the customer ZIP. Place the single gt_warehouse_slotting_advisor folder
   directly inside a configured custom addons directory. Do not nest two folders
   with that name. Restart Odoo after changing the addons path.
3. Open Apps, update the Apps list in developer mode and search Warehouse Slotting
   Advisor. Install it. Odoo installs its declared standard dependencies.
4. In Settings / Users, assign Viewer, Planner or Manager and explicit Authorized
   slotting warehouses. Retain appropriate allowed companies and standard Inventory
   permissions. Native export also requires Odoo's Export permission.
   Product physical profiles are shared company measurements. Access requires an
   authorized warehouse in that company; an advisor role or company access alone
   is insufficient. Warehouse-owned policies, analyses and plans use exact
   warehouse scope.
5. Follow customer_guide.rst to configure one warehouse and reviewed physical data.
   Neither installation nor scheduling defaults move stock. Both scheduling controls
   start disabled. No commercial demonstration inventory loads automatically.

Before relocation, a standard Inventory administrator should enable Storage
Locations in Inventory / Configuration / Settings when location navigation is
needed. In Inventory / Configuration / Operation Types, include Archived records
and verify the selected warehouse's Internal Transfers operation type is active.
Unarchive it if appropriate. It must be an internal operation of that exact company
and warehouse. The advisor does not activate native operation types automatically.
An inactive type blocks draft-transfer creation with a configuration message.

Upgrading
---------
Back up first. Test the proposed build against a copy of your database and
filestore, including a completed relocation and outstanding approvals. Replace
the addon directory, restart Odoo and use Apps / Upgrade. Do not edit historical
snapshots to make them resemble new analyses. Create new analyses when assumptions
or physical information changes. Version 20.0.6.0.0 follows development build
20.0.5.0.0 so Odoo can distinguish the final release checkpoint.

An upgrade is blocked if an earlier build contains duplicate active policies or
physical profiles for the same company/resource. On the previous build, have an
authorized Manager review the measurements and archive the duplicate configuration
through its normal form. Retain the correct active profile and historical reports,
back up again, then retry. Do not delete stock transactions or alter snapshots.

Uninstalling
------------
Export any advisor history you need to retain and back up the database and
filestore. Uninstallation removes advisor-specific configuration and history.
Standard Inventory transactions must remain in Odoo. Review outstanding advisor
commitments and cancel outstanding linked relocations through the Manager workflow
before uninstalling. Never cancel or reverse a completed relocation merely to
uninstall. Reinstallation creates fresh advisor configuration; it does not restore
deleted historical advisor reports. Restore a backup when historical recovery is
required.

Support
-------
Publisher: Golok Technology. Email: patelyash.gokul@gmail.com.
Include Odoo version/build, addon version, warehouse configuration relevant to the
issue, reproduction steps, expected and actual results, sanitized logs and relevant
screenshots. Do not send database passwords, access tokens, private customer
information or other credentials. Reproduce on sanitized test data where possible.

Troubleshooting additions
-------------------------
* Negative stock: reconcile the underlying Inventory discrepancy through standard
  stock procedures, then rerun analysis. Negative quantities do not free capacity.
* Unknown package occupancy: review measured outer dimensions and gross shipping
  weight. Nested packages are counted at the outermost container once. Unsupported
  package relocation stays blocked even when occupancy is known.
* Duplicate source commitment: inspect the existing approved recommendation and its
  native transfer. Finish or cancel it through controlled workflows, then generate
  a new plan. Do not delete commitments or alter protected states.
* Partial quantity: this MVP supports only the complete approved eligible source
  SKU. Do not try to create a backorder or split the advisor transfer. Resolve the
  business requirement using an ordinary independent Inventory workflow and obtain
  a new advisor analysis afterward.

For current publication limitations consult RELEASE_STATUS.rst supplied with a
release candidate. A release candidate is not an approved production publication.
