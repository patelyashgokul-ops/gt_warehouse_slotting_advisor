"""Opt-in advisory demonstration extending the existing isolated physical fixtures."""
from .phase2_fixture import create_demo


def create_planning_demo(env):
    run = create_demo(env)
    local = run.env
    policy = run.policy_id
    policy.write({'hourly_labor_cost':10,'projection_working_days':26,'relocation_minutes':0,
                  'additional_expense':0,'minimum_benefit':0.01})
    rack_location = local['stock.location'].create(dict(name='Planning demonstration rack',usage='view',
        location_id=run.warehouse_id.lot_stock_id.id,company_id=run.company_id.id))
    rack = local['gt.slotting.location.profile'].create(dict(company_id=run.company_id.id,
        warehouse_id=run.warehouse_id.id,location_id=rack_location.id,profile_type='rack',max_weight=2000))
    for i in range(3):
        location = local['stock.location'].create(dict(name='Nearby alternative %s' % (i+1),usage='internal',
            location_id=rack_location.id,company_id=run.company_id.id))
        local['gt.slotting.location.profile'].create(dict(company_id=run.company_id.id,
            warehouse_id=run.warehouse_id.id,location_id=location.id,rack_id=rack.id,
            length=1,width=1,height=1,volume=1,max_weight=500,access_seconds=15+i,
            accessibility='easy',destination_eligible=True))
    before = local['stock.quant'].search([('company_id','=',run.company_id.id)]).read(['quantity','reserved_quantity'])
    transfers = local['stock.picking'].search([('company_id','=',run.company_id.id)]).ids
    action = run.action_generate_recommendations()
    plan = local['gt.slotting.plan'].browse(action['res_id'])
    assert before == local['stock.quant'].search([('company_id','=',run.company_id.id)]).read(['quantity','reserved_quantity'])
    assert transfers == local['stock.picking'].search([('company_id','=',run.company_id.id)]).ids
    return plan
