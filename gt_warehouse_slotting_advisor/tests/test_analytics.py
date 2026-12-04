"""Phase 2 integration tests using the Phase 1 company, warehouse and role fixtures."""
from datetime import datetime, timedelta
from unittest.mock import patch
import hashlib
import json
import logging
import time

from odoo import fields
from odoo.tests import TransactionCase, tagged, Form
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import mute_logger

from .test_configuration import SlottingFixture
from ..models.calculations import classify, capacity

_logger = logging.getLogger(__name__)


@tagged('post_install', '-at_install', 'slotting_phase2')
class TestAnalytics(SlottingFixture):
    def test_P6_midnight_fold_counts_both_physical_events(self):
        run=self.request(date_start='2026-11-01',date_end='2026-11-01',analysis_tz='America/Havana',working_days=1)
        self.stock(qty=100)
        for stamp in ['2026-11-01 03:30:00','2026-11-01 04:30:00','2026-11-01 05:30:00']:
            self.pick(quantities=[1],date=stamp)
        self.execute(run)
        self.assertEqual(run.total_events,2)
        self.assertEqual(run._utc_boundaries(),(datetime(2026,11,1,4),datetime(2026,11,2,5)))

    def test_P6_midnight_gap_uses_first_real_local_instant(self):
        run=self.request(date_start='2018-11-04',date_end='2018-11-04',analysis_tz='America/Sao_Paulo',working_days=1)
        self.stock(qty=100)
        for stamp in ['2018-11-04 02:30:00','2018-11-04 03:30:00']:
            self.pick(quantities=[1],date=stamp)
        self.execute(run)
        self.assertEqual(run.total_events,1)
        self.assertEqual(run._utc_boundaries(),(datetime(2018,11,4,3),datetime(2018,11,5,2)))

    def test_P6_new_analysis_form_keeps_service_outputs_readonly(self):
        policy=self.policy(picking_type_ids=[(6,0,[self.warehouse.out_type_id.id])])
        with Form(self.env['gt.slotting.run'].with_user(self.users['planner']),
                  view=self.env.ref('gt_warehouse_slotting_advisor.view_run_form')) as form:
            form.warehouse_id=self.warehouse
            form.policy_id=policy
            form.source_bin_ids.add(self.bin)
            form.date_start='2026-11-01'
            form.date_end='2026-11-30'
            form.working_days=20
            form.analysis_tz='UTC'
        self.assertEqual(form.record.state,'draft')
        self.assertEqual(form.record.requested_by,self.users['planner'])
        self.assertEqual(form.record.total_events,0)


    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for role in ('planner', 'manager'):
            cls.users[role].write({'group_ids': [(4, cls.env.ref('stock.group_stock_user').id)]})
        cls.customer = cls.env.ref('stock.stock_location_customers')
        cls.product.write({'is_storable': True})

    def request(self, **kw):
        policy = self.policy(picking_type_ids=[(6, 0, [self.warehouse.out_type_id.id])])
        vals = dict(warehouse_id=self.warehouse.id, company_id=self.company.id,
                    policy_id=policy.id, date_start='2026-11-01', date_end='2026-11-30',
                    source_bin_ids=[(6, 0, [self.bin.id, self.destination.id])],
                    analysis_tz='UTC', working_days=20)
        vals.update(kw)
        return self.env['gt.slotting.run'].with_user(self.users['planner']).create(vals)

    def physical_profile(self, product=None, **kw):
        vals = dict(product_id=(product or self.product).id, length=0.1, width=0.1, height=0.1,
                    weight=2, volume=0.001, measurement_source='Measured', reviewed_date='2026-11-01',
                    storage_requirement='ordinary', storage_eligible=True)
        vals.update(kw)
        return self.profile(**vals)

    def storage(self, limit=1000):
        rack = self.location(location_id=self.rack.id, profile_type='rack', max_weight=limit)
        for loc in (self.bin, self.destination):
            self.location(location_id=loc.id, rack_id=rack.id, length=2, width=2, height=2,
                          volume=2, max_weight=500, access_seconds=10, accessibility='easy', destination_eligible=True)
        return rack

    def stock(self, product=None, location=None, qty=100, **kw):
        # Standard quant service for controlled fixture stock; analysis never calls this.
        return self.env['stock.quant']._update_available_quantity(product or self.product, location or self.bin, qty, **kw)

    def pick(self, product=None, bins=None, quantities=None, state='done', operation=None,
             destination=None, date='2026-11-15 12:00:00', uom=None, lots=None):
        product = product or self.product
        bins = bins or [self.bin]
        quantities = quantities or [5] * len(bins)
        operation = operation or self.warehouse.out_type_id
        destination = destination or self.customer
        picking = self.env['stock.picking'].create(dict(picking_type_id=operation.id,
            location_id=bins[0].id, location_dest_id=destination.id, company_id=self.company.id))
        move = self.env['stock.move'].create(dict(
            product_id=product.id, product_uom_qty=sum(quantities), uom_id=(uom or product.uom_id).id,
            picking_id=picking.id, location_id=bins[0].id, location_dest_id=destination.id,
            company_id=self.company.id))
        if state == 'draft':
            return picking
        picking.action_confirm()
        if state == 'cancel':
            picking.action_cancel()
            return picking
        if state == 'assigned':
            picking.action_assign()
            return picking
        move.move_line_ids.unlink()
        self.env['stock.move.line'].create([dict(move_id=move.id, picking_id=picking.id,
            product_id=product.id, uom_id=(uom or product.uom_id).id,
            location_id=loc.id, location_dest_id=destination.id, quantity=qty, picked=True,
            lot_id=lots[i].id if lots else False,
            company_id=self.company.id) for i, (loc, qty) in enumerate(zip(bins, quantities))])
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        picking.write({'date_done': date})
        return picking

    def execute(self, run):
        run.action_run()
        self.assertEqual(run.state, 'completed', run.failure_summary)
        return run

    def test_T201_T204_T210_T212_events_and_stock_safety(self):
        run = self.request()
        self.physical_profile()
        self.storage()
        self.stock(qty=100)
        self.pick(bins=[self.bin, self.bin, self.bin], quantities=[5, 3, 2])
        for state in ('draft', 'cancel', 'assigned'):
            self.pick(state=state)
        self.pick(quantities=[7])
        quant_before = self.env['stock.quant'].search([]).read(['quantity', 'reserved_quantity', 'product_id', 'location_id'])
        transfers_before = self.env['stock.picking'].search([]).ids
        schedulers_before = self.env['ir.cron'].search([]).read(['active'])
        self.execute(run)
        row = run.velocity_ids.filtered(lambda r: r.product_id == self.product and r.location_id == self.bin)
        self.assertEqual(row.events, 2)
        self.assertEqual(row.quantity, 17)
        self.assertEqual(quant_before, self.env['stock.quant'].search([]).read(['quantity', 'reserved_quantity', 'product_id', 'location_id']))
        self.assertEqual(transfers_before, self.env['stock.picking'].search([]).ids)
        self.assertEqual(schedulers_before, self.env['ir.cron'].search([]).read(['active']))
        _logger.info('SLOTTING_STOCK_SAFETY %s', json.dumps(dict(
            quant_digest_before=hashlib.sha256(json.dumps(quant_before, sort_keys=True).encode()).hexdigest(),
            quant_digest_after=hashlib.sha256(json.dumps(self.env['stock.quant'].search([]).read(['quantity', 'reserved_quantity', 'product_id', 'location_id']), sort_keys=True).encode()).hexdigest(),
            transfers_before=transfers_before, transfers_after=self.env['stock.picking'].search([]).ids,
            scheduler_states_unchanged=True)))

    def test_T211_T218_T219_T220_T221_scopes_and_boundaries(self):
        run = self.request(analysis_tz='Asia/Kolkata', date_start='2026-11-15', date_end='2026-11-15', working_days=1)
        self.stock(qty=100)
        self.stock(location=self.destination, qty=100)
        self.pick(bins=[self.bin, self.destination], quantities=[5, 6], date='2026-11-14 18:30:00')
        self.pick(date='2026-11-15 18:30:00')
        self.pick(date='2026-11-14 18:29:59')
        self.stock(location=self.warehouse2.lot_stock_id, qty=100)
        self.pick(bins=[self.warehouse2.lot_stock_id], operation=self.warehouse2.out_type_id, date='2026-11-14 18:30:00')
        self.execute(run)
        self.assertEqual(run.total_events, 2)
        self.assertEqual(sum(run.velocity_ids.mapped('quantity')), 11)
        self.assertEqual(run.total_products, 1)
        other_policy = self.policy(warehouse_id=self.warehouse2.id,
                                  picking_type_ids=[(6, 0, [self.warehouse2.out_type_id.id])])
        other_run = self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            company_id=self.company.id, warehouse_id=self.warehouse2.id, policy_id=other_policy.id,
            date_start=run.date_start, date_end=run.date_end, analysis_tz=run.analysis_tz, working_days=1,
            source_bin_ids=[(6, 0, [self.warehouse2.lot_stock_id.id])]))
        self.execute(other_run)
        self.assertEqual(other_run.summary_ids.events, 1)
        self.assertEqual(other_run.summary_ids.quantity, 5)

    def test_T208_T209_T213_T215_T222_internal_relationships(self):
        run = self.request()
        self.warehouse.write({'delivery_steps': 'pick_ship'})
        run.policy_id.with_user(self.users['manager']).write({'picking_type_ids': [(4, self.warehouse.int_type_id.id), (4, self.warehouse.pick_type_id.id)]})
        self.stock(qty=100)
        ambiguous = self.pick(operation=self.warehouse.int_type_id, destination=self.destination)
        physical = self.pick(operation=self.warehouse.pick_type_id, destination=self.destination)
        dispatch = self.pick(bins=[self.destination])
        physical.move_ids.write({'move_dest_ids': [(4, dispatch.move_ids.id)]})
        self.execute(run)
        self.assertEqual(run.total_events, 1)  # selected dispatch leg must not duplicate collection
        self.assertTrue(run.exception_ids.filtered(lambda e: e.code == 'AMBIGUOUS_PICK_OPERATION'))
        self.assertEqual(run.summary_ids.abc, 'unclassified')

    def test_T216_T217_normalized_uom(self):
        run = self.request()
        self.stock(qty=100)
        dozen = self.env['uom.uom'].create({'name': 'Phase2 dozen', 'relative_uom_id': self.product.uom_id.id, 'relative_factor': 12})
        self.pick(quantities=[2], uom=dozen)
        self.execute(run)
        self.assertEqual(run.velocity_ids.quantity, 24)
        self.assertEqual(run.total_events, 1)

    def test_T223_T226_T229_abc_complete_algorithm(self):
        events = {1: 500, 2: 300, 3: 100, 4: 70, 5: 30, 6: 0}
        self.assertEqual([r['abc'] for r in classify(events).values()], ['a', 'a', 'b', 'b', 'c', 'unclassified'])
        self.assertEqual(classify({3: 1, 2: 1, 1: 1}, 30, 60)[1]['abc'], 'a')
        self.assertEqual(classify({3: 1, 2: 1, 1: 1}, 30, 60)[2]['abc'], 'b')
        self.assertEqual(classify({1: 10})[1]['abc'], 'a')
        self.assertEqual(classify({}), {})

    def test_T227_T228_T230_T234_summaries_and_zero_history(self):
        run = self.request()
        self.stock(qty=100)
        self.stock(location=self.destination, qty=100)
        other = self.env['product.product'].create({'name': 'No observed history', 'is_storable': True})
        self.stock(product=other)
        self.pick(bins=[self.bin, self.destination], quantities=[5, 5])
        self.product.active = False
        other.active = False
        self.execute(run)
        rows = run.velocity_ids.filtered(lambda v: v.product_id == self.product)
        self.assertEqual(set(rows.mapped('abc')), {'a'})
        self.assertEqual(run.summary_ids.filtered(lambda v: v.product_id == self.product).events, 2)
        self.assertEqual(run.summary_ids.filtered(lambda v: v.product_id == other).abc, 'unclassified')
        self.assertEqual(run.summary_ids.filtered(lambda v: v.product_id == other).history_status, 'zero')
        self.rejects(lambda: self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            policy_id=run.policy_id.id, company_id=self.company.id, warehouse_id=self.warehouse.id,
            source_bin_ids=[(6, 0, [self.bin.id])],
            date_start='2026-11-01', date_end='2026-11-30', working_days=0)))

    def test_T235_T238_T249_T253_occupancy_and_limits(self):
        run = self.request()
        self.physical_profile(volume=0.01, length=0.5, width=0.5, height=0.5)
        self.storage()
        self.stock(qty=100)
        quant = self.env['stock.quant'].search([('product_id', '=', self.product.id), ('location_id', '=', self.bin.id)])
        quant.write({'reserved_quantity': 35})
        self.execute(run)
        row = run.occupancy_ids.filtered(lambda r: r.location_id == self.bin)
        self.assertAlmostEqual(row.occupied_weight, 200)
        self.assertAlmostEqual(row.occupied_volume, 1)
        self.assertAlmostEqual(row.measurements['remaining_volume'], 1)
        self.assertAlmostEqual(row.measurements['volume_utilization'], 50)
        _logger.info('SLOTTING_BIN_SAMPLE %s', json.dumps(row.measurements))
        sku = self.env['gt.slotting.measurement'].source_eligibility(run.id, self.product.id, self.bin.id)
        self.assertEqual(sku['unreserved'], 65)
        self.assertEqual(sku['unsupported'], 35)
        self.assertEqual(sku['executable'], 0)
        self.assertEqual(capacity(2, 500, 1.2, 300)['remaining_weight'], 200)
        self.assertEqual(capacity(2, 500, 2, 500)['readiness'], 'full')
        self.assertEqual(capacity(2, 500, 3, 500, complete=False)['readiness'], 'over')
        self.assertEqual(capacity(None, 500, 0, 0)['volume_utilization'], None)
        self.assertEqual(capacity(0, 500, 1, 0)['readiness'], 'over')
        self.assertEqual(capacity(0, 500, 0, 0)['volume_utilization'], None)

    def test_T244_T248_T259_missing_data_negative_stock(self):
        run = self.request()
        self.profile(length=1, width=1, height=1, volume=0.1)
        self.storage()
        self.stock(qty=10)
        other = self.env['product.product'].create({'name': 'Negative stock anomaly', 'is_storable': True})
        self.stock(product=other, qty=-2)
        self.execute(run)
        codes = set(run.exception_ids.mapped('code'))
        self.assertTrue({'MISSING_PRODUCT_WEIGHT', 'NEGATIVE_STOCK', 'INCOMPLETE_OCCUPANCY', 'UNKNOWN_PHYSICAL_LOAD'} <= codes)
        row = run.occupancy_ids.filtered(lambda r: r.location_id == self.bin)
        self.assertFalse(row.complete)
        self.assertIsNone(row.measurements['remaining_weight'])
        self.assertFalse(run.rack_ids.complete)
        proposed = self.env['gt.slotting.measurement'].with_user(self.users['planner']).validate_placement(
            run.id, self.product.id, 10, self.bin.id, self.destination.id)
        self.assertFalse(proposed['eligible'])
        self.assertIsNone(proposed['required_weight'])
        _logger.info('SLOTTING_MISSING_WEIGHT %s', json.dumps(run.exception_ids.filtered(lambda e: e.code == 'MISSING_PRODUCT_WEIGHT')[:1].read(['code', 'severity', 'title', 'detail', 'product_id', 'location_id'])))

    def test_T254_T261_racks_and_full_source(self):
        run = self.request()
        self.physical_profile()
        rack = self.storage(limit=210)
        self.stock(qty=100)
        self.execute(run)
        self.assertEqual(run.rack_ids.occupied_weight, 200)
        service = self.env['gt.slotting.measurement']
        eligibility = service.source_eligibility(run.id, self.product.id, self.bin.id)
        self.assertTrue(eligibility['eligible'])
        self.assertEqual(eligibility['executable'], 100)
        same = service.with_user(self.users['planner']).validate_placement(run.id, self.product.id, 100, self.bin.id, self.destination.id)
        self.assertTrue(same['eligible'], same)
        self.assertEqual(same['available_rack_load'], 10)
        rack2loc = self.env['stock.location'].create(dict(name='Other rack', usage='view', location_id=self.warehouse.lot_stock_id.id, company_id=self.company.id))
        rack2 = self.location(location_id=rack2loc.id, profile_type='rack', max_weight=100)
        # Move destination profile/location into the second rack through normal configuration.
        self.destination.location_id = rack2loc
        dp = self.Location.search([('location_id', '=', self.destination.id)])
        dp.write({'rack_id': rack2.id})
        cross = service.with_user(self.users['planner']).validate_placement(run.id, self.product.id, 100, self.bin.id, self.destination.id)
        self.assertIn('RACK_OVER_CAPACITY', cross['reasons'])
        self.assertGreater(cross['available_bin_weight'], cross['required_weight'])
        _logger.info('SLOTTING_RACK_SAMPLE %s', json.dumps(cross))

    def test_T264_T267_unsupported_quant_union(self):
        run = self.request()
        self.physical_profile()
        self.storage()
        owner = self.env['res.partner'].create({'name': 'Consignor'})
        package = self.env['stock.package'].create({})
        self.stock(qty=10, owner_id=owner, package_id=package)
        self.stock(qty=5, owner_id=owner)
        self.execute(run)
        sku = self.env['gt.slotting.measurement'].source_eligibility(run.id, self.product.id, self.bin.id)
        self.assertEqual(sku['physical'], 15)
        self.assertEqual(sku['unsupported'], 15)
        self.assertEqual(sku['executable'], 0)
        self.assertTrue({'PACKAGED_STOCK_PRESENT', 'THIRD_PARTY_OWNED_STOCK'} <= set(sku['reasons']))
        row = run.occupancy_ids.filtered(lambda r: r.location_id == self.bin)
        self.assertFalse(row.complete)
        self.assertEqual(row.occupied_weight, 10)  # known loose consigned stock remains included
        self.assertEqual(len(run.exception_ids.filtered(lambda r: r.code == 'THIRD_PARTY_OWNED_STOCK')), 1)

    def test_T268_T275_compatibility(self):
        run = self.request()
        pp = self.physical_profile()
        self.storage()
        self.stock(qty=10)
        self.execute(run)
        service = self.env['gt.slotting.measurement'].with_user(self.users['planner'])
        def check(destination=None):
            return service.validate_placement(run.id, self.product.id, 10, self.bin.id, (destination or self.destination).id)
        pp.write({'length': 3})
        self.assertIn('INVALID_PRODUCT_MEASUREMENTS', check()['reasons'])
        pp.write({'length': 0.1})
        category = self.env['product.category'].create({'name': 'Restricted'})
        dp = self.Location.search([('location_id', '=', self.destination.id)])
        dp.write({'category_ids': [(6, 0, [category.id])]})
        self.assertIn('CATEGORY_RESTRICTION', check()['reasons'])
        child_category = self.env['product.category'].create({'name': 'Allowed descendant', 'parent_id': category.id})
        self.product.categ_id = child_category
        self.assertNotIn('CATEGORY_RESTRICTION', check()['reasons'])
        dp.write({'category_ids': [(5, 0, 0)]})
        other = self.env['product.product'].create({'name': 'Different SKU', 'is_storable': True})
        self.physical_profile(product=other)
        self.stock(product=other, location=self.destination, qty=1)
        self.assertIn('MIXING_RESTRICTION', check()['reasons'])
        dp.write({'mixing_policy': 'category'})
        self.assertIn('MIXING_RESTRICTION', check()['reasons'])
        other.categ_id = child_category
        self.assertTrue(check()['eligible'])
        dp.write({'mixing_policy': 'single'})
        standard = self.env['stock.storage.category'].create({'name': 'Standard zero-load restriction', 'max_weight': 0})
        self.destination.storage_category_id = standard
        self.assertIn('STORAGE_CATEGORY_RESTRICTION', check()['reasons'])
        standard.write({'max_weight': 10000, 'allow_new_product': 'same'})
        self.assertIn('STORAGE_CATEGORY_RESTRICTION', check()['reasons'])
        standard.write({'allow_new_product': 'mixed', 'product_capacity_ids': [(0, 0, {'product_id': self.product.id, 'quantity': 5})]})
        self.assertIn('STORAGE_CATEGORY_RESTRICTION', check()['reasons'])
        self.product.weight = 2
        standard.write({'max_weight': 30, 'capacity_ids': [(5, 0, 0)]})
        pending = self.pick(bins=[self.env.ref('stock.stock_location_suppliers')], quantities=[10],
            destination=self.destination, operation=self.warehouse.in_type_id, state='assigned')
        forged = service.with_context(exclude_sml_ids=set(pending.move_line_ids.ids)).validate_placement(
            run.id, self.product.id, 10, self.bin.id, self.destination.id)
        self.assertIn('STORAGE_CATEGORY_RESTRICTION', forged['reasons'])
        pending.action_cancel()
        self.destination.storage_category_id = False
        self.stock(product=other, location=self.destination, qty=-1)
        projected = service.validate_placements(run.id, [dict(product_id=self.product.id, quantity=10,
            source_id=self.bin.id, destination_id=self.destination.id,
            obligations=[dict(product_id=other.id, quantity=1)])])[0]
        self.assertIn('MIXING_RESTRICTION', projected['reasons'])
        self.destination.active = False
        self.assertIn('INVALID_LOCATION_PROFILE', check()['reasons'])
        self.assertIn('INVALID_LOCATION_PROFILE', check(self.bin)['reasons'])
        self.assertIn('WAREHOUSE_SCOPE_MISMATCH', check(self.warehouse2.lot_stock_id)['reasons'])
        self.rejects(lambda: check(self.warehouse_b.lot_stock_id))

    def test_T276_T284_T287_T290_security_and_immutability(self):
        run = self.request()
        self.stock(qty=10)
        self.rejects(lambda: run.with_user(self.users['viewer']).action_run())
        self.rejects(lambda: run.with_context(slotting_internal=True).write({'state': 'completed'}))
        self.execute(run)
        for role in ('manager', 'planner', 'viewer'):
            self.rejects(lambda role=role: run.with_user(self.users[role]).write({'total_events': 42}))
            self.rejects(lambda role=role: run.occupancy_ids.with_user(self.users[role]).write({'occupied_weight': 42}))
        self.rejects(lambda: run.unlink())
        self.rejects(lambda: run.action_run())
        self.rejects(lambda: self.env['gt.slotting.occupancy.line'].with_user(self.users['manager']).with_context(slotting_internal=True).create({'run_id': run.id, 'location_id': self.bin.id}))
        self.rejects(lambda: run.occupancy_ids.with_user(self.users['manager']).unlink())
        old = run.configuration.copy()
        run.policy_id.with_user(self.users['manager']).write({'abc_a': 70})
        self.assertEqual(old, run.configuration)
        exception = run.exception_ids.filtered(lambda e: e.severity == 'blocking')[:1]
        exception.with_user(self.users['manager']).action_acknowledge()
        self.assertEqual(exception.severity, 'blocking')
        self.assertFalse(self.env['gt.slotting.measurement'].source_eligibility(run.id, self.product.id, self.bin.id)['eligible'])
        self.users['planner'].write({'slotting_warehouse_ids': [(6, 0, [self.warehouse2.id])]})
        scoped = self.env['gt.slotting.run'].with_user(self.users['planner'])
        self.assertFalse(scoped.search([('id', '=', run.id)]))
        self.assertFalse(scoped._read_group([('id', '=', run.id)], ['warehouse_id'], ['__count']))
        self.rejects(lambda: run.with_user(self.users['planner']).export_data(['name']))
        self.rejects(lambda: run.with_user(self.users['planner']).action_run())

    @mute_logger('odoo.addons.gt_warehouse_slotting_advisor.models.analytics')
    def test_T286_failure_rolls_back_partial_snapshots(self):
        run = self.request()
        model = type(self.env['gt.slotting.measurement'])
        original = model._store
        def fail(service, request, live):
            original(service, request, live)
            raise ValidationError('Deliberate transactional failure')
        with patch.object(model, '_store', fail):
            run.action_run()
        self.assertEqual(run.state, 'failed')
        self.assertFalse(run.occupancy_ids)
        self.assertFalse(run.exception_ids)
        self.assertFalse(run.summary_ids)

    def test_empty_warehouse(self):
        run = self.request()
        self.execute(run)
        self.assertEqual(run.total_events, 0)
        self.assertEqual(run.total_products, 0)
        self.assertFalse(run.summary_ids)

    def test_T205_T207_returns_adjustments_and_scrap(self):
        run = self.request()
        self.stock(qty=100)
        delivery = self.pick(quantities=[5])
        customer_return = delivery._create_return()
        customer_return.move_ids.product_uom_qty = 5
        customer_return.action_confirm()
        customer_return.action_assign()
        customer_return.move_ids.quantity = 5
        customer_return.move_ids.picked = True
        customer_return.button_validate()
        self.assertEqual(customer_return.state, 'done')
        customer_return.date_done = '2026-11-16 12:00:00'
        vendor = self.env.ref('stock.stock_location_suppliers')
        receipt = self.pick(bins=[vendor], destination=self.bin, operation=self.warehouse.in_type_id)
        vendor_return = receipt._create_return()
        vendor_return.move_ids.product_uom_qty = 5
        vendor_return.action_confirm()
        vendor_return.action_assign()
        vendor_return.move_ids.quantity = 5
        vendor_return.move_ids.picked = True
        vendor_return.button_validate()
        vendor_return.date_done = '2026-11-17 12:00:00'
        quant = self.env['stock.quant'].search([('product_id', '=', self.product.id), ('location_id', '=', self.bin.id)])
        quant.with_context(inventory_mode=True).write({'inventory_quantity': 150})
        quant.action_apply_inventory()
        scrap = self.env['stock.move'].create(dict(product_id=self.product.id, product_uom_qty=1,
            uom_id=self.product.uom_id.id, location_id=self.bin.id,
            location_dest_id=self.company.scrap_location_id.id))
        scrap._action_confirm()
        scrap.quantity = 1
        scrap.action_scrap()
        self.execute(run)
        self.assertEqual(run.total_events, 1)
        self.assertEqual(run.summary_ids.quantity, 5)

    def test_T210_T239_T264_lot_serial_physical_stock(self):
        run = self.request()
        self.product.tracking = 'lot'
        lots = self.env['stock.lot'].create([{'name': n, 'product_id': self.product.id, 'company_id': self.company.id} for n in ('P2-L1', 'P2-L2')])
        self.physical_profile()
        self.storage()
        for lot in lots:
            self.stock(qty=10, lot_id=lot)
        self.pick(bins=[self.bin, self.bin], quantities=[3, 2], lots=lots)
        serial = self.env['product.product'].create({'name': 'Serial item', 'is_storable': True, 'tracking': 'serial'})
        sn = self.env['stock.lot'].create({'name': 'P2-S1', 'product_id': serial.id, 'company_id': self.company.id})
        self.physical_profile(product=serial)
        self.stock(product=serial, qty=1, lot_id=sn)
        self.execute(run)
        self.assertEqual(run.summary_ids.filtered(lambda r: r.product_id == self.product).events, 1)
        self.assertEqual(run.summary_ids.filtered(lambda r: r.product_id == self.product).quantity, 5)
        row = run.occupancy_ids.filtered(lambda r: r.location_id == self.bin)
        self.assertEqual(row.occupied_weight, 32)
        for product in (self.product, serial):
            sku = self.env['gt.slotting.measurement'].source_eligibility(run.id, product.id, self.bin.id)
            self.assertIn('TRACKED_STOCK_PRESENT', sku['reasons'])
            self.assertEqual(sku['executable'], 0)

    def test_T241_T243_nested_packages_measured_once(self):
        run = self.request()
        self.physical_profile()
        self.storage()
        pt = self.env['stock.package.type'].create(dict(name='Measured outer container', packaging_length=1000, width=1000, height=1000))
        outer = self.env['stock.package'].create({'package_type_id': pt.id, 'shipping_weight': 30})
        inner = self.env['stock.package'].create({'parent_package_id': outer.id, 'package_type_id': pt.id, 'shipping_weight': 20})
        self.stock(qty=5, package_id=inner)
        self.stock(qty=5, package_id=outer)
        self.execute(run)
        row = run.occupancy_ids.filtered(lambda r: r.location_id == self.bin)
        self.assertTrue(row.complete, row.measurements)
        self.assertAlmostEqual(row.occupied_weight, 30)
        self.assertAlmostEqual(row.occupied_volume, 1)

    def test_T254_T258_unprofiled_descendants_and_overload(self):
        run = self.request()
        self.physical_profile()
        self.storage(limit=100)
        child = self.env['stock.location'].create(dict(name='Unprofiled physical location', usage='internal', location_id=self.rack.id, company_id=self.company.id))
        self.stock(qty=10)
        self.stock(location=child, qty=50)
        self.execute(run)
        self.assertEqual(run.rack_ids.occupied_weight, 120)
        self.assertEqual(run.rack_ids.readiness, 'over')
        self.assertEqual(run.rack_ids.measurements['remaining_weight'], -20)
        self.assertTrue(run.exception_ids.filtered(lambda r: r.code == 'RACK_OVER_CAPACITY'))

    def test_T281_T282_T284_cross_company_backend_access(self):
        run = self.request()
        self.execute(run)
        manager = self.users['manager']
        manager.write({'company_ids': [(4, self.other_company.id)], 'slotting_warehouse_ids': [(4, self.warehouse_b.id)]})
        policy = self.env['gt.slotting.policy'].with_company(self.other_company).create(dict(
            name='Company B policy', company_id=self.other_company.id, warehouse_id=self.warehouse_b.id,
            picking_type_ids=[(6, 0, [self.warehouse_b.out_type_id.id])], manager_id=manager.id))
        foreign = self.env['gt.slotting.run'].with_company(self.other_company).create(dict(
            company_id=self.other_company.id, warehouse_id=self.warehouse_b.id, policy_id=policy.id,
            date_start='2026-11-01', date_end='2026-11-30', working_days=20,
            source_bin_ids=[(6, 0, [self.warehouse_b.lot_stock_id.id])]))
        self.env['gt.slotting.location.profile'].with_company(self.other_company).create(dict(
            company_id=self.other_company.id, warehouse_id=self.warehouse_b.id,
            location_id=self.warehouse_b.lot_stock_id.id, profile_type='rack', max_weight=100))
        self.env['stock.quant'].with_company(self.other_company)._update_available_quantity(self.product, self.warehouse_b.lot_stock_id, 10)
        foreign.action_run()
        self.assertEqual(foreign.state, 'completed')
        planner = self.env['gt.slotting.run'].with_user(self.users['planner'])
        self.assertFalse(planner.search([('id', '=', foreign.id)]))
        self.assertFalse(planner._read_group([('id', '=', foreign.id)], ['warehouse_id'], ['__count']))
        self.rejects(lambda: foreign.with_user(self.users['planner']).export_data(['name']))
        for model in ('gt.slotting.occupancy.line', 'gt.slotting.exception', 'gt.slotting.rack.line', 'gt.slotting.velocity.line', 'gt.slotting.product.summary'):
            self.assertTrue(self.env[model].search([('run_id', '=', foreign.id)]))
            scoped = self.env[model].with_user(self.users['planner'])
            self.assertFalse(scoped.search([('run_id', '=', foreign.id)]))
            self.assertFalse(scoped._read_group([('run_id', '=', foreign.id)], ['company_id'], ['__count']))
        self.rejects(lambda: planner.create(dict(company_id=self.other_company.id, warehouse_id=self.warehouse_b.id,
            policy_id=policy.id, date_start='2026-11-01', date_end='2026-11-30', working_days=20,
            source_bin_ids=[(6, 0, [self.warehouse_b.lot_stock_id.id])])))

    def test_T287_T289_correction_requires_new_run_and_dedup(self):
        run = self.request()
        pp = self.profile(length=1, width=1, height=1, volume=0.01)
        self.storage()
        self.stock(qty=10)
        self.execute(run)
        old = run.occupancy_ids.filtered(lambda r: r.location_id == self.bin)
        self.assertFalse(old.complete)
        codes = run.exception_ids.mapped('scope_key')
        self.assertEqual(len(codes), len(set(codes)))
        pp.write(dict(weight=2, measurement_source='Measured', reviewed_date='2026-11-01', storage_requirement='ordinary', storage_eligible=True))
        new = self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            company_id=self.company.id, warehouse_id=self.warehouse.id, policy_id=run.policy_id.id,
            date_start=run.date_start, date_end=run.date_end, working_days=20,
            source_bin_ids=[(6, 0, run.source_bin_ids.ids)]))
        self.execute(new)
        self.assertTrue(new.occupancy_ids.filtered(lambda r: r.location_id == self.bin).complete)
        self.assertFalse(old.complete)

    def test_context_defaults_cannot_forge_outputs(self):
        run = self.request()
        new = self.env['gt.slotting.run'].with_user(self.users['planner']).with_context(
            default_state='completed', default_total_events=900, default_requested_by=self.users['manager'].id).create(dict(
                company_id=self.company.id, warehouse_id=self.warehouse.id, policy_id=run.policy_id.id,
                date_start=run.date_start, date_end=run.date_end, working_days=20,
                source_bin_ids=[(6, 0, run.source_bin_ids.ids)]))
        self.assertEqual(new.state, 'draft')
        self.assertEqual(new.total_events, 0)
        self.assertEqual(new.requested_by, self.users['planner'])
        self.physical_profile()
        self.storage()
        self.stock(qty=10)
        self.physical_profile(active=False, weight=0.01)
        caller = self.env['gt.slotting.measurement'].with_user(self.users['planner']).with_context(active_test=False)
        live = caller.live_occupancy(run.id)
        self.assertEqual(live['bins'][self.bin.id]['occupied_weight'], 20)
        proposed = caller.validate_placement(run.id, self.product.id, 10, self.bin.id, self.destination.id)
        self.assertEqual(proposed['required_weight'], 20)

    def test_T285_database_backed_concurrency(self):
        run = self.request()
        with self.registry.cursor() as holder:
            holder.execute('SELECT pg_try_advisory_xact_lock(%s, %s)', [5402, run.policy_id.id])
            self.assertTrue(holder.fetchone()[0])
            self.rejects(lambda: run.action_run())
            self.assertEqual(run.state, 'draft')
        self.execute(run)

    def test_warehouse_abc_variants_and_sample_evidence(self):
        run = self.request()
        attribute = self.env['product.attribute'].create({'name': 'Phase2 independent variant'})
        values = self.env['product.attribute.value'].create([{'name': n, 'attribute_id': attribute.id} for n in 'ABCDEF'])
        template = self.env['product.template'].create(dict(name='ABC sample variants', is_storable=True,
            attribute_line_ids=[(0, 0, {'attribute_id': attribute.id, 'value_ids': [(6, 0, values.ids)]})]))
        products = template.product_variant_ids.sorted('id')
        bins = self.env['stock.location'].create([dict(name='ABC source %02d' % i, usage='internal',
            location_id=self.rack.id, company_id=self.company.id) for i in range(50)])
        run.source_bin_ids = bins | self.bin
        picking = self.env['stock.picking'].create(dict(picking_type_id=self.warehouse.out_type_id.id,
            location_id=self.warehouse.lot_stock_id.id, location_dest_id=self.customer.id))
        for product, count in zip(products, (50, 30, 10, 7, 3, 0)):
            if not count:
                self.stock(product=product, qty=10)
                continue
            move = self.env['stock.move'].create(dict(product_id=product.id, product_uom_qty=count + (9 if product == products[0] else 0),
                uom_id=product.uom_id.id, picking_id=picking.id, location_id=bins[0].id, location_dest_id=self.customer.id))
            for i, loc in enumerate(bins[:count]):
                quantities = [5, 3, 2] if product == products[0] and i == 0 else [1]
                self.stock(product=product, location=loc, qty=20)
                self.env['stock.move.line'].create([dict(product_id=product.id, move_id=move.id, picking_id=picking.id,
                    uom_id=product.uom_id.id, location_id=loc.id, location_dest_id=self.customer.id, quantity=q, picked=True) for q in quantities])
        picking.action_confirm()
        picking.button_validate()
        self.assertEqual(picking.state, 'done')
        picking.date_done = '2026-11-15 12:00:00'
        self.execute(run)
        self.assertEqual(run.total_events, 100)
        summary = run.summary_ids.sorted('product_id')
        self.assertEqual(summary.mapped('abc'), ['a', 'a', 'b', 'b', 'c', 'unclassified'])
        split = run.velocity_ids.filtered(lambda r: r.product_id == products[0] and r.location_id == bins[0])
        self.assertEqual(split.events, 1)
        self.assertEqual(split.quantity, 10)
        _logger.info('SLOTTING_PICK_SAMPLE %s', json.dumps(dict(
            picking=picking.name, move_lines=[5, 3, 2], events=split.events, quantity=split.quantity, product=products[0].display_name, source=bins[0].display_name)))
        _logger.info('SLOTTING_ABC_SAMPLE %s', json.dumps(summary.read(['product_id', 'events', 'abc', 'event_share', 'cumulative_share', 'history_status'])))
        run.policy_id.with_user(self.users['manager']).write({'abc_a': 30, 'abc_b': 60})
        custom = self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            company_id=self.company.id, warehouse_id=self.warehouse.id, policy_id=run.policy_id.id,
            date_start=run.date_start, date_end=run.date_end, working_days=20, source_bin_ids=[(6, 0, run.source_bin_ids.ids)]))
        self.execute(custom)
        self.assertEqual(custom.summary_ids.sorted('product_id').mapped('abc'), ['a', 'b', 'c', 'c', 'c', 'unclassified'])

    def test_unknown_zero_and_overfilled_location_limits(self):
        run = self.request()
        self.physical_profile()
        self.storage()
        self.stock(qty=10)
        dp = self.Location.search([('location_id', '=', self.destination.id)])
        dp.write({'destination_eligible': False, 'volume': 0})
        self.execute(run)
        row = run.occupancy_ids.filtered(lambda r: r.location_id == self.destination)
        self.assertIsNone(row.measurements['volume_limit'])
        self.assertIsNone(row.measurements['volume_utilization'])
        dp.write({'volume_limit_known': True})
        live = self.env['gt.slotting.measurement'].live_occupancy(run.id)
        self.assertEqual(live['bins'][self.destination.id]['measurements']['volume_limit'], 0)
        self.stock(location=self.destination, qty=1)
        live = self.env['gt.slotting.measurement'].live_occupancy(run.id)
        self.assertEqual(live['bins'][self.destination.id]['readiness'], 'over')
        self.assertLess(live['bins'][self.destination.id]['measurements']['remaining_volume'], 0)

    def test_missing_volume_and_rack_limit_block(self):
        run = self.request()
        self.profile(length=1, width=1, height=1, weight=2)
        rack = self.storage()
        rack.write({'max_weight': 0})
        self.stock(qty=10)
        self.execute(run)
        self.assertTrue({'MISSING_PRODUCT_VOLUME', 'MISSING_RACK_LOAD_LIMIT'} <= set(run.exception_ids.mapped('code')))
        self.assertFalse(run.occupancy_ids.filtered(lambda r: r.location_id == self.bin).complete)
        self.assertIsNone(run.rack_ids.measurements['remaining_weight'])

    @mute_logger('odoo.addons.gt_warehouse_slotting_advisor.models.analytics')
    def test_hidden_quants_cannot_appear_as_free_capacity(self):
        run = self.request()
        self.physical_profile()
        self.storage()
        self.stock(qty=10)
        self.env['ir.access'].create(dict(name='Test restricted stock rows',
            model_id=self.env['ir.model']._get('stock.quant').id, operation='r',
            domain="[('product_id', '!=', %d)]" % self.product.id))
        service = self.env['gt.slotting.measurement'].with_user(self.users['planner'])
        self.rejects(lambda: service.live_occupancy(run.id))
        run.action_run()
        self.assertEqual(run.state, 'failed')
        self.assertFalse(run.occupancy_ids)

    @mute_logger('odoo.addons.gt_warehouse_slotting_advisor.models.analytics')
    def test_hidden_picks_cannot_appear_as_zero_history(self):
        run = self.request()
        self.stock(qty=10)
        self.pick()
        self.env['ir.access'].create(dict(name='Test restricted history rows',
            model_id=self.env['ir.model']._get('stock.move.line').id, operation='r',
            domain="[('product_id', '!=', %d)]" % self.product.id))
        run.action_run()
        self.assertEqual(run.state, 'failed')
        self.assertFalse(run.summary_ids)

    def test_standard_stock_rejects_nonfinite_quantity(self):
        run = self.request()
        self.physical_profile()
        self.storage()
        self.stock(qty=10)
        quant = self.env['stock.quant'].search([('product_id', '=', self.product.id), ('location_id', '=', self.bin.id)])
        # The installed Odoo 20 Float conversion rejects this before it reaches SQL.
        with self.assertRaises((ValueError, ValidationError)), self.cr.savepoint():
            quant.write({'quantity': float('nan')})
        self.execute(run)
        row = run.occupancy_ids.filtered(lambda r: r.location_id == self.bin)
        self.assertTrue(row.complete)
        self.assertEqual(row.occupied_weight, 20)

    @mute_logger('odoo.addons.gt_warehouse_slotting_advisor.models.analytics')
    def test_standard_inventory_permission_required_and_viewer_scope(self):
        run = self.request()
        self.assertFalse(self.env['gt.slotting.run'].with_user(self.users['viewer']).search([('id', '=', run.id)]))
        self.users['planner'].write({'group_ids': [(3, self.env.ref('stock.group_stock_user').id)]})
        run.action_run()
        self.assertEqual(run.state, 'failed')
        self.assertFalse(run.occupancy_ids)
        self.rejects(lambda: run.with_user(self.users['unauthorized']).action_run())
