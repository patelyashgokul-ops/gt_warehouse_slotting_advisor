Optional Phase 2 fixtures are in phase2_fixture.py. Nothing is loaded automatically.
create_demo(env) requires a superuser shell on a disposable database whose name
starts gt_slotting_p2_demo_. It creates a separate demo company, manager, two
warehouses, three racks, nine bins and the eight requested named products.
Receipts, deliveries and reservations use standard stock workflows. It does not
commit: the shell caller owns the disposable demonstration transaction.

The opt-in slotting_demo test executes and validates the builder, then rolls back
its data. See .test/warehouse_slotting_advisor/phase_02/commands.ps1.
Never run fixture code against customer databases. No scheduler is created.
