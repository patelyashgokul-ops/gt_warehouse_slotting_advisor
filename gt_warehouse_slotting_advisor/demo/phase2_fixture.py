"""Optional demo builder. Call create_demo(env) from an Odoo shell on a disposable
gt_slotting_p2_demo_* database. No automatic installation hook, scheduler or commit.
"""
from datetime import timedelta
from odoo import fields
from odoo.exceptions import ValidationError


def create_demo(env):
    if not env.su or not env.cr.dbname.startswith(('gt_slotting_p2_demo_', 'gt_slotting_p3_demo_', 'gt_slotting_p4_', 'gt_slotting_p5_', 'gt_slotting_p6_')):
        raise ValidationError('This fixture requires an explicitly named disposable gt_slotting_p2_demo_*, gt_slotting_p3_demo_* or gt_slotting_p4_* database in a superuser shell.')
    company = env['res.company'].create({'name': 'Isolated Phase 2 Slotting Demo'})
    local = env(context=dict(env.context, allowed_company_ids=[company.id]))
    warehouse = local['stock.warehouse'].search([('company_id', '=', company.id)], limit=1)
    if not warehouse:
        warehouse = local['stock.warehouse'].create({'name': 'Demo warehouse', 'code': 'WH', 'company_id': company.id})
    warehouse.write({'code': 'WH', 'name': 'Demo warehouse'})
    other = local['stock.warehouse'].create({'name': 'Independent second demo warehouse', 'code': 'WH2', 'company_id': company.id})
    manager = local['res.users'].create(dict(name='Demo Slotting Manager', login='phase2_demo_manager_%s' % company.id,
        company_id=company.id, company_ids=[(6, 0, [company.id])],
        slotting_warehouse_ids=[(6, 0, [warehouse.id, other.id])],
        group_ids=[(6, 0, [env.ref('base.group_user').id, env.ref('stock.group_stock_manager').id,
                            env.ref('gt_warehouse_slotting_advisor.group_manager').id])]))
    racks, bins = [], []
    for letter, accessibility in zip('ABC', ('easy', 'normal', 'difficult')):
        location = local['stock.location'].create(dict(name='Rack ' + letter, usage='view',
            location_id=warehouse.lot_stock_id.id, company_id=company.id))
        rack = local['gt.slotting.location.profile'].create(dict(company_id=company.id, warehouse_id=warehouse.id,
            location_id=location.id, profile_type='rack', max_weight=100 if letter == 'A' else 1000,
            accessibility=accessibility, access_seconds=10 if letter == 'A' else 30 if letter == 'B' else 60))
        racks.append(rack)
        for number in range(1, 4):
            loc = local['stock.location'].create(dict(name='Bin %s-%02d' % (letter, number), usage='internal',
                location_id=location.id, company_id=company.id))
            local['gt.slotting.location.profile'].create(dict(company_id=company.id, warehouse_id=warehouse.id,
                location_id=loc.id, rack_id=rack.id, length=1, width=1, height=1, volume=1, max_weight=500,
                accessibility=accessibility, access_seconds=rack.access_seconds, destination_eligible=True))
            bins.append(loc)
    names = ['USB Cable', 'Mobile Charger', 'Wireless Mouse', 'Keyboard', 'Printer Stand',
             'Industrial Motor', 'Packaging Material', 'Slow-Moving Spare Part']
    products = local['product.product'].create([dict(name=name, company_id=company.id, is_storable=True,
        tracking='lot' if i == 7 else False) for i, name in enumerate(names)])
    for i, product in enumerate(products):
        local['gt.slotting.product.profile'].create(dict(company_id=company.id, product_id=product.id,
            length=0 if i == 6 else 0.5, width=0.5, height=0.5, weight=0 if i == 5 else 10 if i == 4 else 2,
            volume=0.01, measurement_source='Controlled demonstration measurements', reviewed_date=fields.Date.today(),
            storage_requirement='ordinary', storage_eligible=i not in (5, 6)))
    supplier, customer = env.ref('stock.stock_location_suppliers'), env.ref('stock.stock_location_customers')
    lot = local['stock.lot'].create({'name': 'DEMO-LOT-01', 'product_id': products[7].id, 'company_id': company.id})
    package = local['stock.package'].create({})  # deliberately unmeasured
    owner = local['res.partner'].create({'name': 'Demo consignor', 'company_id': company.id})
    yesterday = fields.Date.today() - timedelta(days=1)

    def transfer(product, qty, source, destination, operation, *, received_package=None, owner_record=None, lot_record=None, done=True):
        picking = local['stock.picking'].create(dict(company_id=company.id, picking_type_id=operation.id,
            location_id=source.id, location_dest_id=destination.id))
        move = local['stock.move'].create(dict(company_id=company.id, product_id=product.id, product_uom_qty=qty,
            uom_id=product.uom_id.id, picking_id=picking.id, location_id=source.id, location_dest_id=destination.id))
        picking.action_confirm()
        if not done:
            picking.action_assign()
            return picking
        move.move_line_ids.unlink()
        local['stock.move.line'].create(dict(company_id=company.id, move_id=move.id, picking_id=picking.id,
            product_id=product.id, uom_id=product.uom_id.id, location_id=source.id, location_dest_id=destination.id,
            quantity=qty, picked=True, result_package_id=received_package.id if received_package else False,
            owner_id=owner_record.id if owner_record else False, lot_id=lot_record.id if lot_record else False))
        picking.button_validate()
        if picking.state != 'done':
            raise ValidationError('Demo transfer did not complete using standard inventory invariants.')
        picking.date_done = '%s 12:00:00' % yesterday
        return picking

    source_bins = [bins[6], bins[3], bins[4], bins[5], bins[1], bins[2], bins[7], bins[0]]
    for i, (product, location) in enumerate(zip(products, source_bins)):
        transfer(product, 101 if i == 3 else 40, supplier, location, warehouse.in_type_id,
                 received_package=package if i == 6 else None, owner_record=owner if i == 5 else None,
                 lot_record=lot if i == 7 else None)
    transfer(products[0], 20, supplier, bins[8], warehouse.in_type_id)
    transfer(products[0], 20, supplier, other.lot_stock_id, other.in_type_id)
    for product, count, location in zip(products, (10, 6, 2, 1, 1), source_bins):
        for _ in range(count):
            transfer(product, 1, location, customer, warehouse.out_type_id)
    transfer(products[0], 1, bins[8], customer, warehouse.out_type_id)
    transfer(products[1], 5, source_bins[1], customer, warehouse.out_type_id, done=False)
    policy = local['gt.slotting.policy'].create(dict(name='Demo physical picking policy', company_id=company.id,
        warehouse_id=warehouse.id, picking_type_ids=[(6, 0, [warehouse.out_type_id.id])], manager_id=manager.id))
    run = local['gt.slotting.run'].with_user(manager).create(dict(name='Isolated Phase 2 demonstration', company_id=company.id,
        warehouse_id=warehouse.id, policy_id=policy.id, date_start=yesterday - timedelta(days=29), date_end=yesterday,
        working_days=20, analysis_tz='UTC', source_bin_ids=[(6, 0, [b.id for b in bins])]))
    run.action_run()
    if run.state != 'completed':
        raise ValidationError(run.failure_summary)
    return run
