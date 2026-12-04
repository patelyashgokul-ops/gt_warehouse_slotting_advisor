"""Small native-stock fixture for independently committed concurrency tests only."""
import uuid
from odoo import fields


def build_case(env, case):
    if not env.cr.dbname.startswith(('gt_slotting_p4_', 'gt_slotting_p5_', 'gt_slotting_p6_')):
        raise RuntimeError('Committed concurrency fixtures require a disposable gt_slotting_p4/p5/p6 database.')
    token = uuid.uuid4().hex[:10]
    company = env['res.company'].create({'name':'P4 concurrency '+token})
    local = env(context={'allowed_company_ids':[company.id]})
    warehouse = local['stock.warehouse'].search([('company_id','=',company.id)],limit=1)
    if not warehouse:
        warehouse=local['stock.warehouse'].create(dict(name='P4 warehouse',code='P4',company_id=company.id))
    warehouse.int_type_id.active=True
    users=local['res.users'].create([dict(name='Concurrent manager '+str(i),login=token+str(i),
        company_id=company.id,company_ids=[(6,0,[company.id])],slotting_warehouse_ids=[(6,0,[warehouse.id])],
        group_ids=[(6,0,[env.ref('base.group_user').id,env.ref('stock.group_stock_manager').id,
            env.ref('gt_warehouse_slotting_advisor.group_manager').id])]) for i in range(2)])
    racks=local['stock.location'].create([dict(name='Source rack',usage='view',location_id=warehouse.lot_stock_id.id,company_id=company.id),
        dict(name='Destination rack',usage='view',location_id=warehouse.lot_stock_id.id,company_id=company.id)])
    rack_profiles=local['gt.slotting.location.profile'].create([dict(company_id=company.id,warehouse_id=warehouse.id,
        location_id=loc.id,profile_type='rack',max_weight=100 if case=='rack' and n==1 else 2000) for n,loc in enumerate(racks)])
    sources=local['stock.location'].create([dict(name='Source '+str(i),usage='internal',location_id=racks[0].id,company_id=company.id) for i in range(2)])
    destinations=local['stock.location'].create([dict(name='Destination '+str(i),usage='internal',location_id=racks[1].id,company_id=company.id) for i in range(2 if case=='rack' else 1)])
    for loc in sources | destinations:
        is_source=loc in sources
        local['gt.slotting.location.profile'].create(dict(company_id=company.id,warehouse_id=warehouse.id,location_id=loc.id,
            rack_id=rack_profiles[0 if is_source else 1].id,length=1,width=1,height=1,volume=1,
            max_weight=1000 if is_source else 200 if case in ('source','mixing') else 100,
            mixing_policy='mixed' if case=='destination' else 'single',accessibility='normal' if is_source else 'easy',
            access_seconds=35 if is_source else 10,destination_eligible=not is_source))
    products=local['product.product'].create([dict(name='P4 SKU '+str(i),company_id=company.id,is_storable=True) for i in range(2)])
    local['gt.slotting.product.profile'].create([dict(company_id=company.id,product_id=p.id,length=.1,width=.1,height=.1,
        volume=.001,weight=1,measurement_source='Measured concurrency fixture',reviewed_date=fields.Date.today(),
        storage_requirement='ordinary',storage_eligible=True) for p in products])
    supplier=env.ref('stock.stock_location_suppliers')
    customer=env.ref('stock.stock_location_customers')

    def transfer(product, quantity, source, destination, operation, done=True):
        picking=local['stock.picking'].create(dict(company_id=company.id,picking_type_id=operation.id,location_id=source.id,location_dest_id=destination.id))
        move=local['stock.move'].create(dict(picking_id=picking.id,company_id=company.id,product_id=product.id,
            product_uom_qty=quantity,uom_id=product.uom_id.id,location_id=source.id,location_dest_id=destination.id))
        if done:
            picking.action_confirm()
            picking.action_assign()
            move.quantity=quantity
            move.picked=True
            picking.button_validate()
            assert picking.state=='done'
            picking.date_done='2026-11-15 12:00:00'
        return picking

    for p,source,qty in zip(products,sources,(71,61)):
        transfer(p,qty,supplier,source,warehouse.in_type_id)
        transfer(p,1,source,customer,warehouse.out_type_id)
    policy=local['gt.slotting.policy'].create(dict(name='P4 concurrent policy',company_id=company.id,warehouse_id=warehouse.id,
        manager_id=users[0].id,picking_type_ids=[(6,0,[warehouse.out_type_id.id])],hourly_labor_cost=10,
        projection_working_days=26,relocation_minutes=0,additional_expense=0,minimum_benefit=.01))
    manager_env=local(user=users[0].id, su=False)
    recs=[]
    for i in range(2):
        index=0 if case in ('source','same','transfer','reservation','inbound') else i
        run=manager_env['gt.slotting.run'].create(dict(company_id=company.id,warehouse_id=warehouse.id,policy_id=policy.id,
            source_bin_ids=[(6,0,[sources[index].id])],date_start='2026-11-01',date_end='2026-11-30',analysis_tz='UTC',working_days=1))
        run.action_run()
        assert run.state=='completed', run.failure_summary
        plan=manager_env['gt.slotting.plan']._generate(run,forced={(products[index].id,sources[index].id):destinations[i if case=='rack' else 0].id})
        rec=plan.recommendation_ids.filtered(lambda r:r.product_id==products[index] and r.source_id==sources[index])
        assert rec.state=='recommended',rec.reason
        recs.append(rec.id)
    if case in ('same','transfer','reservation','inbound'):
        recs[1]=recs[0]
    rec=manager_env['gt.slotting.recommendation'].browse(recs[0])
    if case in ('transfer','inbound'):
        rec.action_approve()
    if case=='inbound':
        rec.action_create_transfer()
        rec.picking_id.action_confirm()
        rec.picking_id.action_assign()
        rec.picking_id.move_ids.picked=True
    operation=None
    if case=='reservation':
        operation=transfer(products[0],25,sources[0],customer,warehouse.out_type_id,done=False)
        operation.action_confirm()
        operation.do_unreserve()
    return dict(company=company.id,warehouse=warehouse.id,policy=policy.id,users=users.ids,recs=recs,
        operation=operation.id if operation else None,picking=rec.picking_id.id,
        receipt_product=products[1].id,supplier=supplier.id,destination=destinations[0].id,
        receipt_type=warehouse.in_type_id.id)
