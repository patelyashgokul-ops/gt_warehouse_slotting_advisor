"""Opt-in real ORM benchmark; never activated by a scheduler."""
import json
import logging
import platform
import time
import faulthandler
from pathlib import Path
from unittest.mock import patch

from odoo.tests import tagged
from .test_configuration import SlottingFixture
from . import test_analytics

_logger = logging.getLogger(__name__)


@tagged('post_install', '-at_install', '-standard', 'slotting_benchmark', '-slotting_phase1')
class TestBenchmark(SlottingFixture):
    request = test_analytics.TestAnalytics.request
    stock = test_analytics.TestAnalytics.stock

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.users['planner'].write({'group_ids': [(4, cls.env.ref('stock.group_stock_user').id)]})

    def test_batch_1000_products_100_bins_10000_done_lines(self):
        phase='phase_06' if self.cr.dbname.startswith('gt_slotting_p6_') else 'phase_05' if self.cr.dbname.startswith('gt_slotting_p5_') else 'phase_04'
        diagnostic_path=Path('.test/warehouse_slotting_advisor')/phase/'performance_thread.txt'
        diagnostic_path.parent.mkdir(parents=True,exist_ok=True)
        diagnostic=diagnostic_path.open('w')
        self.addCleanup(diagnostic.close)
        faulthandler.dump_traceback_later(90,repeat=True,file=diagnostic)
        self.addCleanup(faulthandler.cancel_dump_traceback_later)
        setup_start = time.monotonic()
        run = self.request()
        locations = self.env['stock.location'].create([dict(name='Benchmark bin %04d' % i,
            usage='internal', company_id=self.company.id, location_id=self.rack.id) for i in range(100)])
        products = self.env['product.product'].create([dict(name='Benchmark SKU %05d' % i, is_storable=True) for i in range(1000)])
        self.Product.create([dict(company_id=self.company.id, product_id=p.id, length=0.1, width=0.1,
            height=0.1, weight=1, volume=0.001, measurement_source='Benchmark controlled measurement',
            reviewed_date='2026-11-01', storage_requirement='ordinary', storage_eligible=True) for p in products])
        rack = self.Location.create(dict(company_id=self.company.id, warehouse_id=self.warehouse.id,
            location_id=self.rack.id, profile_type='rack', max_weight=100000))
        self.Location.create([dict(company_id=self.company.id, warehouse_id=self.warehouse.id,
            location_id=loc.id, rack_id=rack.id, length=10, width=10, height=10,
            volume=1000, max_weight=10000, access_seconds=10, accessibility='easy', destination_eligible=True) for loc in locations])
        run.write({'source_bin_ids': [(6, 0, locations.ids)]})
        mapping = {p.id: locations[i % len(locations)] for i, p in enumerate(products)}
        for product in products:
            self.stock(product=product, location=mapping[product.id], qty=20)
        customer = self.env.ref('stock.stock_location_customers')
        picking = self.env['stock.picking'].create(dict(picking_type_id=self.warehouse.out_type_id.id,
            location_id=self.warehouse.lot_stock_id.id, location_dest_id=customer.id))
        moves = self.env['stock.move'].create([dict(product_id=p.id, product_uom_qty=10,
            uom_id=p.uom_id.id, picking_id=picking.id, location_id=mapping[p.id].id,
            location_dest_id=customer.id) for p in products])
        picking.action_confirm()
        moves.move_line_ids.unlink()
        for offset in range(0, len(moves), 100):
            self.env['stock.move.line'].create([dict(move_id=m.id, picking_id=picking.id,
                product_id=m.product_id.id, uom_id=m.uom_id.id, quantity=1, picked=True,
                location_id=m.location_id.id, location_dest_id=customer.id) for m in moves[offset:offset + 100] for _ in range(10)])
            _logger.info('PHASE4_BENCH_STAGE historical_lines_created=%s setup_seconds=%.3f',min(offset+100,len(moves))*10,time.monotonic()-setup_start)
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        picking.date_done = '2026-11-15 12:00:00'
        done_lines = self.env['stock.move.line'].search_count([('picking_id', '=', picking.id), ('state', '=', 'done')])
        setup_seconds = time.monotonic() - setup_start
        self.env.flush_all()
        self.env.invalidate_all()
        before_count = self.cr.sql_log_count
        start = time.monotonic()
        run.action_run()
        elapsed = time.monotonic() - start
        queries = self.cr.sql_log_count - before_count
        self.assertEqual(run.state, 'completed', run.failure_summary)
        self.assertEqual(run.total_products, 1000)
        self.assertEqual(run.total_events, 1000)
        self.assertEqual(sum(run.velocity_ids.mapped('quantity')), 10000)
        _logger.info('SLOTTING_BENCHMARK %s', json.dumps(dict(products=1000, configured_bins=100,
            analyzed_internal_locations=run.total_bins, completed_move_lines=done_lines, events=run.total_events,
            setup_seconds=round(setup_seconds, 3), analysis_seconds=round(elapsed, 3), analysis_queries=queries,
            python=platform.python_version(), platform=platform.platform(),
            limitation='Single analyzed warehouse; full 10000/1000/100000 multi-company benchmark remains Phase 6')))
        profiles = self.Location.search([('location_id', 'in', locations.ids)])
        profiles.write({'mixing_policy': 'mixed'})
        profiles.filtered(lambda p: locations.ids.index(p.location_id.id) % 2 == 0).write({'access_seconds': 35})
        run.policy_id.with_user(self.users['manager']).write({'hourly_labor_cost': 1000,
            'projection_working_days': 26, 'relocation_minutes': 0, 'additional_expense': 0})
        before_count = self.cr.sql_log_count
        start = time.monotonic()
        action = run.action_generate_recommendations()
        plan = self.env['gt.slotting.plan'].browse(action['res_id'])
        self.assertEqual(plan.recommended_count, 500)
        self.assertEqual(plan.blocked_count, 500)
        if self.cr.dbname.startswith('gt_slotting_p5_'):
            dashboard=self.env['gt.slotting.dashboard'].with_user(self.users['viewer'])
            self.env.invalidate_all()
            queries_before=self.cr.sql_log_count
            started=time.monotonic()
            result=dashboard.get_dashboard(dict(company_id=self.company.id,warehouse_id=self.warehouse.id,run_id=run.id))
            dashboard_seconds=time.monotonic()-started
            self.assertEqual(next(k['value'] for k in result['kpis'] if k['key']=='products'),1000)
            self.assertLessEqual(len(result['top_products']),10)
            _logger.info('P5_DASHBOARD_BENCHMARK %s',json.dumps(dict(products=1000,configured_bins=100,
                historical_move_lines=done_lines,dashboard_seconds=dashboard_seconds,
                dashboard_queries=self.cr.sql_log_count-queries_before,payload_bytes=len(json.dumps(result,default=str)))))
        _logger.info('PHASE3_BENCHMARK %s', json.dumps(dict(products=1000, configured_bins=100,
            historical_move_lines=done_lines, sources=plan.evaluated_sources,
            evaluated_candidates=plan.evaluated_candidates, recommended=plan.recommended_count,
            blocked=plan.blocked_count, planning_seconds=time.monotonic()-start,
            planning_queries=self.cr.sql_log_count-before_count,
            limitation='1000/100/10000 measured; full 10000/1000/100000 remains untested')))
        self.users['manager'].write({'group_ids':[(4,self.env.ref('stock.group_stock_user').id)]})
        rec=plan.recommendation_ids.filtered(lambda r:r.state=='recommended')[:1].with_user(self.users['manager'])
        commitment_times=[]
        commitment_model=type(self.env['gt.slotting.commitment'])
        acquire=commitment_model._acquire
        def measured_acquire(model, recommendation, evidence):
            started=time.monotonic()
            result=acquire(model,recommendation,evidence)
            commitment_times.append(time.monotonic()-started)
            return result
        with patch.object(commitment_model,'_acquire',measured_acquire):
            start=time.monotonic()
            rec.action_approve()
            approval_seconds=time.monotonic()-start
        start=time.monotonic()
        rec.action_create_transfer()
        draft_seconds=time.monotonic()-start
        relocation=rec.picking_id
        relocation.action_confirm()
        relocation.action_assign()
        relocation.move_ids.picked=True
        start=time.monotonic()
        relocation._slotting_guard(final=True)
        guard_seconds=time.monotonic()-start
        start=time.monotonic()
        relocation.button_validate()
        execution_seconds=time.monotonic()-start
        self.assertEqual(rec.workflow_state,'completed')
        self.assertEqual(rec.actual_quantity,10)
        _logger.info('PHASE4_BENCHMARK %s',json.dumps(dict(products=1000,configured_bins=100,historical_move_lines=done_lines,
            approval_seconds=approval_seconds,commitment_seconds=commitment_times[0],draft_seconds=draft_seconds,
            guard_seconds=guard_seconds,execution_seconds=execution_seconds,actual_quantity=rec.actual_quantity)))
