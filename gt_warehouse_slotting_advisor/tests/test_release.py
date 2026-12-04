"""Opt-in final release scale benchmark, using genuine standard stock execution."""
import json
import logging
import os
from pathlib import Path
import platform
import time
from odoo.tests import tagged
from .test_configuration import SlottingFixture
from .test_analytics import TestAnalytics

_logger = logging.getLogger(__name__)


@tagged('post_install', '-at_install', '-standard', 'slotting_benchmark', 'slotting_release_benchmark')
class TestReleaseBenchmark(SlottingFixture):
    request = TestAnalytics.request

    def test_10000_products_1000_bins_100000_done_lines(self):
        self.users['planner'].write({'group_ids': [(4, self.env.ref('stock.group_stock_user').id)]})
        self.users['manager'].write({'group_ids': [(4, self.env.ref('stock.group_stock_user').id)]})
        start = time.monotonic()
        customer = self.env.ref('stock.stock_location_customers')
        supplier = self.env.ref('stock.stock_location_suppliers')
        fixture_path = os.environ.get('SLOTTING_RELEASE_FIXTURE_JSON')
        fixture = json.loads(Path(fixture_path).read_text()) if fixture_path else None
        if fixture:
            self.assertTrue(self.cr.dbname.startswith('gt_slotting_p6_'))
            self.assertEqual(fixture['database'], self.cr.dbname)
            self.assertTrue(fixture['complete'])
            self.company = self.env['res.company'].browse(fixture['datasets'][0]['company'])
            self.env = self.env(context=dict(self.env.context, allowed_company_ids=[self.company.id]))
            self.warehouse = self.env['stock.warehouse'].browse(fixture['datasets'][0]['warehouse'])
            self.users = {role: self.env['res.users'].browse(uid) for role, uid in fixture['users'].items()}
            self.Policy = self.env['gt.slotting.policy'].with_user(self.users['manager'])
            self.bin = self.env['stock.location'].browse(fixture['datasets'][0]['locations'][0])
            self.destination = self.env['stock.location'].browse(fixture['datasets'][0]['locations'][50])
            historical = self.env['stock.move.line'].search_count([
                ('picking_id', 'in', fixture['historical_pickings']), ('state', '=', 'done')])
            self.assertEqual(historical, 100000)
            datasets = [(self.env['res.company'].browse(d['company']),
                self.env['stock.warehouse'].browse(d['warehouse']),
                self.env['product.product'].browse(d['products']),
                self.env['stock.location'].browse(d['locations'])) for d in fixture['datasets']]
            self.assertEqual(sum(len(d[2]) for d in datasets), 10000)
            self.assertEqual(sum(len(d[3]) for d in datasets), 1000)
            _logger.info('P6_PERSISTED_NATIVE_FIXTURE %s', json.dumps(dict(
                database=self.cr.dbname, historical_lines=historical, fixture=fixture_path)))
        else:
            datasets = []
        for company, warehouse, count, bins in ([] if fixture else [(self.company, self.warehouse, 8000, 800),
                (self.other_company, self.warehouse_b, 2000, 200)]):
            local = self.env(context={'allowed_company_ids': [company.id]})
            rack_location = local['stock.location'].create(dict(name='Release benchmark rack', usage='view',
                company_id=company.id, location_id=warehouse.lot_stock_id.id))
            rack = local['gt.slotting.location.profile'].create(dict(company_id=company.id,
                warehouse_id=warehouse.id, location_id=rack_location.id, profile_type='rack', max_weight=1000000))
            locations = local['stock.location'].create([dict(name='Release bin %04d' % i, usage='internal',
                company_id=company.id, location_id=rack_location.id) for i in range(bins)])
            local['gt.slotting.location.profile'].create([dict(company_id=company.id, warehouse_id=warehouse.id,
                location_id=loc.id, rack_id=rack.id, length=10, width=10, height=10, volume=1000,
                max_weight=100000, mixing_policy='mixed', access_seconds=35 if i < 50 else 10,
                accessibility='normal', destination_eligible=50 <= i < 100) for i, loc in enumerate(locations)])
            products = local['product.product'].create([dict(name='Release SKU %05d' % i,
                company_id=company.id, is_storable=True) for i in range(count)])
            local['gt.slotting.product.profile'].create([dict(company_id=company.id, product_id=p.id,
                length=.1, width=.1, height=.1, weight=1, volume=.001, storage_requirement='ordinary',
                storage_eligible=True, measurement_source='Synthetic controlled benchmark', reviewed_date='2026-11-01') for p in products])
            mapping = {p.id: locations[i % bins] for i, p in enumerate(products)}
            # Batch receipts avoid one picking per product, without bypassing stock services.
            for offset in range(0, count, 500):
                batch = products[offset:offset + 500]
                receipt = local['stock.picking'].create(dict(picking_type_id=warehouse.in_type_id.id,
                    location_id=supplier.id, location_dest_id=warehouse.lot_stock_id.id))
                moves = local['stock.move'].create([dict(picking_id=receipt.id, product_id=p.id,
                    product_uom_qty=20, uom_id=p.uom_id.id, location_id=supplier.id,
                    location_dest_id=mapping[p.id].id) for p in batch])
                receipt.action_confirm(); receipt.action_assign()
                moves.quantity=20; moves.picked=True; receipt.button_validate()
                self.assertEqual(receipt.state, 'done')
                historical = local['stock.picking'].create(dict(picking_type_id=warehouse.out_type_id.id,
                    location_id=warehouse.lot_stock_id.id, location_dest_id=customer.id))
                moves = local['stock.move'].create([dict(picking_id=historical.id, product_id=p.id,
                    product_uom_qty=10, uom_id=p.uom_id.id, location_id=mapping[p.id].id,
                    location_dest_id=customer.id) for p in batch])
                historical.action_confirm(); moves.move_line_ids.unlink()
                local['stock.move.line'].create([dict(move_id=m.id, picking_id=historical.id,
                    product_id=m.product_id.id, uom_id=m.uom_id.id, quantity=1, picked=True,
                    location_id=m.location_id.id, location_dest_id=customer.id) for m in moves for _ in range(10)])
                historical.button_validate(); self.assertEqual(historical.state, 'done')
                historical.date_done='2026-11-15 12:00:00'
                _logger.info('P6_BENCHMARK_SETUP company=%s products=%s seconds=%.3f',company.id,offset+len(batch),time.monotonic()-start)
            datasets.append((company, warehouse, products, locations))
        company, warehouse, products, locations = datasets[0]
        run=self.request()
        run.write({'source_bin_ids': [(6, 0, locations.ids)]})
        self.env.flush_all(); self.env.invalidate_all()
        timings={'setup_seconds':time.monotonic()-start}; queries={}
        def measure(label, callback):
            before=self.cr.sql_log_count; started=time.monotonic(); result=callback()
            timings[label]=time.monotonic()-started; queries[label]=self.cr.sql_log_count-before
            _logger.info('P6_BENCHMARK_MEASURE %s',json.dumps(dict(label=label,seconds=timings[label],queries=queries[label])))
            return result
        measure('analysis_seconds',run.action_run)
        self.assertEqual(run.state,'completed',run.failure_summary)
        self.assertEqual(run.total_products,8000); self.assertEqual(run.total_events,8000)
        self.assertEqual(sum(run.velocity_ids.mapped('quantity')),80000)
        run.policy_id.with_user(self.users['manager']).write(dict(hourly_labor_cost=1000,
            projection_working_days=26,relocation_minutes=0,additional_expense=0))
        action=measure('planning_seconds',run.action_generate_recommendations)
        plan=self.env['gt.slotting.plan'].browse(action['res_id'])
        self.assertEqual(plan.recommended_count,500)
        measure('revision_seconds',plan.action_revision)
        plan=self.env['gt.slotting.plan'].search([('run_id','=',run.id)],order='revision desc',limit=1)
        self.env.invalidate_all()
        dashboard=self.env['gt.slotting.dashboard'].with_user(self.users['viewer'])
        result=measure('dashboard_seconds',lambda:dashboard.get_dashboard(dict(company_id=company.id,
            warehouse_id=warehouse.id,run_id=run.id)))
        self.assertEqual(next(k['value'] for k in result['kpis'] if k['key']=='products'),8000)
        report=self.env.ref('gt_warehouse_slotting_advisor.action_warehouse_summary')
        if report:
            measure('report_seconds',lambda:report.with_user(self.users['viewer'])._render_qweb_html(report.report_name,[run.id]))
        rec=plan.recommendation_ids.filtered(lambda r:r.state=='recommended')[:1].with_user(self.users['manager'])
        measure('approval_seconds',rec.action_approve)
        measure('draft_transfer_seconds',rec.action_create_transfer)
        picking=rec.picking_id; picking.action_confirm(); picking.action_assign(); picking.move_ids.picked=True
        measure('execution_guard_seconds',lambda:picking._slotting_guard(final=True))
        measure('stock_execution_seconds',picking.button_validate)
        self.assertEqual(rec.workflow_state,'completed'); self.assertEqual(rec.actual_quantity,10)
        _logger.info('P6_FULL_BENCHMARK %s',json.dumps(dict(products=10000,configured_bins=1000,
            completed_historical_move_lines=100000,companies=2,warehouses=2,analyzed_products=8000,
            analyzed_bins=800,plan_revisions=2,recommended=500,destination_bins_per_warehouse=50,
            timings=timings,queries=queries,python=platform.python_version(),platform=platform.platform(),
            limitation='Synthetic local batch workload; no maximum scale or sustained throughput guarantee')))
