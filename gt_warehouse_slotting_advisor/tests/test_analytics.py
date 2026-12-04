"""Phase 2 integration tests using the Phase 1 company, warehouse and role fixtures."""
from datetime import timedelta
from unittest.mock import patch
import time

from odoo import fields
from odoo.tests import TransactionCase, tagged
from odoo.exceptions import AccessError, ValidationError

from .test_configuration import TestConfiguration
from ..models.calculations import classify, capacity


@tagged('post_install', '-at_install', 'slotting_phase2')
class TestAnalytics(TransactionCase):
    policy = TestConfiguration.policy
    location = TestConfiguration.location
    profile = TestConfiguration.profile
    rejects = TestConfiguration.rejects

    @classmethod
    def setUpClass(cls):
        TestConfiguration.setUpClass.__func__(cls)
        for role in ('planner', 'manager'):
            cls.users[role].write({'group_ids': [(4, cls.env.ref('stock.group_stock_user').id)]})
        cls.customer = cls.env.ref('stock.stock_location_customers')
        cls.product.write({'is_storable': True})

    def request(self, **kw):
        policy = self.policy(picking_type_ids=[(6, 0, [self.warehouse.out_type_id.id])])
        vals = dict(warehouse_id=self.warehouse.id, company_id=self.company.id,
                    policy_id=policy.id, date_start='2026-11-01', date_end='2026-11-30',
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
             destination=None, date='2026-11-15 12:00:00', uom=None):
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
            company_id=self.company.id) for loc, qty in zip(bins, quantities)])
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

    def test_T211_T218_T219_T220_T221_scopes_and_boundaries(self):
        run = self.request(analysis_tz='Asia/Kolkata', date_start='2026-11-15', date_end='2026-11-15', working_days=1)
        self.stock(qty=100)
        self.stock(location=self.destination, qty=100)
        self.pick(bins=[self.bin, self.destination], quantities=[5, 6], date='2026-11-14 18:30:00')
        self.pick(date='2026-11-15 18:30:00')
        self.pick(date='2026-11-14 18:29:59')
        self.execute(run)
        self.assertEqual(run.total_events, 2)
        self.assertEqual(sum(run.velocity_ids.mapped('quantity')), 11)
        self.assertEqual(run.total_products, 1)

    def test_T208_T209_T213_T215_T222_internal_relationships(self):
        run = self.request()
        run.policy_id.with_user(self.users['manager']).write({'picking_type_ids': [(4, self.warehouse.int_type_id.id)]})
        self.stock(qty=100)
        ambiguous = self.pick(operation=self.warehouse.int_type_id, destination=self.destination)
        physical = self.pick(operation=self.warehouse.int_type_id, destination=self.destination)
        dispatch = self.pick(bins=[self.destination])
        physical.move_ids.write({'move_dest_ids': [(4, dispatch.move_ids.id)]})
        self.execute(run)
        self.assertEqual(run.total_events, 2)  # physical collection + a separate source-bin dispatch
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
        self.execute(run)
        rows = run.velocity_ids.filtered(lambda v: v.product_id == self.product)
        self.assertEqual(set(rows.mapped('abc')), {'a'})
        self.assertEqual(run.summary_ids.filtered(lambda v: v.product_id == self.product).events, 2)
        self.assertEqual(run.summary_ids.filtered(lambda v: v.product_id == other).abc, 'unclassified')
        self.assertEqual(run.summary_ids.filtered(lambda v: v.product_id == other).history_status, 'zero')
        self.rejects(lambda: self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            policy_id=run.policy_id.id, company_id=self.company.id, warehouse_id=self.warehouse.id,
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
        sku = self.env['gt.slotting.measurement'].source_eligibility(run.id, self.product.id, self.bin.id)
        self.assertEqual(sku['unreserved'], 65)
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

    def test_T254_T261_racks_and_full_source(self):
        run = self.request()
        self.physical_profile()
        rack = self.storage(limit=210)
        self.stock(qty=100)
        self.execute(run)
        self.assertEqual(run.rack_ids.occupied_weight, 200)
        service = self.env['gt.slotting.measurement']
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

    def test_T264_T267_unsupported_quant_union(self):
        run = self.request()
        self.physical_profile()
        self.storage()
        owner = self.env['res.partner'].create({'name': 'Consignor'})
        package = self.env['stock.package'].create({})
        self.stock(qty=10, owner_id=owner, package_id=package)
        self.execute(run)
        sku = self.env['gt.slotting.measurement'].source_eligibility(run.id, self.product.id, self.bin.id)
        self.assertEqual(sku['physical'], 10)
        self.assertEqual(sku['unsupported'], 10)
        self.assertEqual(sku['executable'], 0)
        self.assertTrue({'PACKAGED_STOCK_PRESENT', 'THIRD_PARTY_OWNED_STOCK'} <= set(sku['reasons']))
        row = run.occupancy_ids.filtered(lambda r: r.location_id == self.bin)
        self.assertFalse(row.complete)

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
        dp.write({'category_ids': [(5, 0, 0)]})
        other = self.env['product.product'].create({'name': 'Different SKU', 'is_storable': True})
        self.physical_profile(product=other)
        self.stock(product=other, location=self.destination, qty=1)
        self.assertIn('MIXING_RESTRICTION', check()['reasons'])
        standard = self.env['stock.storage.category'].create({'name': 'Standard zero-load restriction', 'max_weight': 0})
        self.destination.storage_category_id = standard
        self.assertIn('STORAGE_CATEGORY_RESTRICTION', check()['reasons'])
        self.destination.active = False
        self.assertIn('INVALID_LOCATION_PROFILE', check()['reasons'])
        self.assertIn('INVALID_LOCATION_PROFILE', check(self.bin)['reasons'])
        self.assertIn('WAREHOUSE_SCOPE_MISMATCH', check(self.warehouse2.lot_stock_id)['reasons'])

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
        old = run.configuration.copy()
        run.policy_id.with_user(self.users['manager']).write({'abc_a': 70})
        self.assertEqual(old, run.configuration)
        exception = run.exception_ids.filtered(lambda e: e.severity == 'blocking')[:1]
        exception.with_user(self.users['manager']).action_acknowledge()
        self.assertEqual(exception.severity, 'blocking')
        self.users['planner'].write({'slotting_warehouse_ids': [(6, 0, [self.warehouse2.id])]})
        scoped = self.env['gt.slotting.run'].with_user(self.users['planner'])
        self.assertFalse(scoped.search([('id', '=', run.id)]))
        self.assertFalse(scoped._read_group([('id', '=', run.id)], ['warehouse_id'], ['__count']))
        self.rejects(lambda: run.with_user(self.users['planner']).export_data(['name']))
        self.rejects(lambda: run.with_user(self.users['planner']).action_run())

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
