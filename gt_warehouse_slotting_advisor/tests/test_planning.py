"""Phase 3 backend integration; source stock is created only by fixture helpers."""
import json
import logging
import time
from copy import deepcopy
from unittest.mock import patch

from odoo import Command
from odoo.tests import tagged
from odoo.exceptions import AccessError, ValidationError

from .test_configuration import SlottingFixture
from .test_analytics import TestAnalytics
from ..models.planning_math import financial, rank_key, deduplicate
from ..models.obligations import Ledger

_logger = logging.getLogger(__name__)


@tagged('post_install', '-at_install', 'slotting_phase3')
class TestPlanning(SlottingFixture):
    request = TestAnalytics.request
    physical_profile = TestAnalytics.physical_profile
    storage = TestAnalytics.storage
    stock = TestAnalytics.stock
    pick = TestAnalytics.pick
    execute = TestAnalytics.execute

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for role in ('planner', 'manager'):
            cls.users[role].write({'group_ids': [Command.link(cls.env.ref('stock.group_stock_user').id)]})
        cls.customer = cls.env.ref('stock.stock_location_customers')
        cls.product.write({'is_storable': True})

    def setup_plan(self, alternatives=3, **policy):
        run = self.request(working_days=1)
        self.physical_profile()
        rack = self.storage()
        source = self.Location.search([('location_id', '=', self.bin.id)])
        source.write({'access_seconds': 35})
        for n in range(alternatives - 1):
            loc = self.env['stock.location'].create(dict(name='Alternative %s' % n, usage='internal',
                location_id=self.rack.id, company_id=self.company.id))
            self.location(location_id=loc.id, rack_id=rack.id, length=2, width=2, height=2,
                volume=2, max_weight=500, access_seconds=15+n, accessibility='easy', destination_eligible=True)
        self.stock(qty=200)
        self.pick(quantities=[1])
        run.policy_id.with_user(self.users['manager']).write(dict(hourly_labor_cost=10,
            projection_working_days=26, relocation_minutes=0, additional_expense=0, **policy))
        self.execute(run)
        return run

    def generate(self, run):
        action = run.action_generate_recommendations()
        return self.env['gt.slotting.plan'].browse(action['res_id']).with_user(self.users['planner'])

    def safety(self):
        return dict(quants=self.env['stock.quant'].search([]).read(['quantity','reserved_quantity']),
                    moves=self.env['stock.move'].search([]).ids,
                    transfers=self.env['stock.picking'].search([]).ids,
                    putaway=self.env['stock.putaway.rule'].search([]).read())

    def test_T347_T357_usb_calculation(self):
        p = dict(hourly_labor_cost=10, projection_working_days=26, relocation_minutes=90,
                 additional_expense=5, minimum_benefit=1, maximum_payback_days=30)
        f = financial(120, 35, 15, p)
        for key, expected in dict(seconds_saved=20, daily_minutes=40, projected_hours=52/3,
                labor_value=520/3, labor_hours=1.5, labor_cost=15, relocation_cost=20,
                net_benefit=460/3, daily_value=20/3, payback=3, roi=2300/3).items():
            with self.subTest(key=key):
                self.assertAlmostEqual(f[key], expected, places=9)
        self.assertTrue(f['eligible'])
        self.assertEqual(self.company.currency_id.round(f['labor_value']), 173.33)
        _logger.info('PHASE3_USB %s', json.dumps(f))

    def test_T358_T365_financial_edges(self):
        p = dict(hourly_labor_cost=10, projection_working_days=26, relocation_minutes=0,
                 additional_expense=0, minimum_benefit=1, maximum_payback_days=30)
        zero = financial(120,35,15,p)
        self.assertEqual(zero['payback'],0)
        self.assertIsNone(zero['roi'])
        for changes, reason in [({'hourly_labor_cost':0},'NON_POSITIVE_DAILY_BENEFIT'),
            ({'additional_expense':200},'NON_POSITIVE_NET_BENEFIT'),
            ({'minimum_benefit':200},'MINIMUM_BENEFIT_NOT_MET'),
            ({'additional_expense':20,'maximum_payback_days':2},'MAXIMUM_PAYBACK_EXCEEDED'),
            ({'hourly_labor_cost':float('nan')},'INVALID_FINANCIAL_ASSUMPTIONS')]:
            with self.subTest(changes=changes):
                f = financial(120,35,15,dict(p,**changes))
                self.assertFalse(f['eligible'])
                self.assertIn(reason,f['reasons'])
        self.assertIsNone(financial(0,35,15,p)['payback'])
        # Thresholds compare raw values; currency rounding cannot manufacture eligibility.
        raw = financial(1,35,15,dict(p, minimum_benefit=1.444444445))
        self.assertIn('MINIMUM_BENEFIT_NOT_MET',raw['reasons'])

    def test_T301_T309_T340_T341_T372_T378_T380_T400_T404_three_alternatives(self):
        run = self.setup_plan()
        before = self.safety()
        plan = self.generate(run)
        rec = plan.recommendation_ids
        self.assertEqual(rec.state, 'recommended')
        self.assertEqual(rec.quantity,199)
        self.assertEqual(rec.picks_per_day,1)
        self.assertEqual(len(rec.candidate_ids),3)
        self.assertEqual(rec.candidate_ids.filtered('selected').destination_id, rec.destination_id)
        self.assertEqual(len(plan.snapshot['simulated']),1)
        self.assertEqual(plan.labor_value,rec.labor_value)
        self.assertTrue(plan.snapshot['final_replay_passed'])
        self.assertEqual(before,self.safety())
        self.assertEqual(plan.with_user(self.users['viewer'])._read_group([],[],['net_benefit:sum'])[0][0],plan.net_benefit)
        _logger.info('PHASE3_THREE_CANDIDATES %s', json.dumps(rec.snapshot))
        _logger.info('PHASE3_STOCK_SAFETY unchanged=True quants=%s transfers=%s moves=%s',len(before['quants']),len(before['transfers']),len(before['moves']))

    def test_T302_T307_source_restrictions(self):
        run = self.setup_plan()
        q = self.env['stock.quant'].search([('product_id','=',self.product.id),('location_id','=',self.bin.id)])
        previous = None
        for updates, code in [({'reserved_quantity':1},'SOURCE_RESERVED_STOCK'),
                              ({'quantity':-1,'reserved_quantity':0},'NEGATIVE_STOCK')]:
            with self.subTest(code=code):
                q.write(updates)
                plan = run.env['gt.slotting.plan']._generate(run,predecessor=previous)
                previous = plan
                self.assertEqual(plan.recommendation_ids.state,'blocked')
                self.assertIn(code,plan.recommendation_ids.snapshot['reasons'])

    def test_T303_T306_unsupported_stock(self):
        for field, value, reason in [('tracking','lot','SOURCE_TRACKED_STOCK')]:
            run = self.setup_plan()
            self.product.write({field:value})
            rec = self.generate(run).recommendation_ids
            self.assertEqual(rec.state,'blocked')
            self.assertIn(reason,rec.snapshot['reasons'])

    def test_T304_T305_packaged_and_owned(self):
        run = self.setup_plan()
        q = self.env['stock.quant'].search([('product_id','=',self.product.id),('location_id','=',self.bin.id)])
        partner = self.env['res.partner'].create({'name':'External owner'})
        q.write({'owner_id':partner.id})
        rec = self.generate(run).recommendation_ids
        self.assertIn('SOURCE_UNSUPPORTED_OWNER',rec.snapshot['reasons'])
        self.assertEqual(rec.state,'blocked')

    def test_T306_missing_dimensions(self):
        run = self.setup_plan()
        self.Product.search([('product_id','=',self.product.id)]).write({'storage_eligible':False,'length':0})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('MISSING_PRODUCT_LENGTH',rec.snapshot['reasons'])

    def test_T308_T311_live_and_history(self):
        run = self.setup_plan()
        self.stock(qty=11)
        plan = self.generate(run)
        self.assertEqual(plan.recommendation_ids.quantity,210)
        self.assertIn('SOURCE_STOCK_CHANGED',plan.recommendation_ids.snapshot['warnings'])
        self.stock(location=self.destination,qty=10)
        new = self.env['gt.slotting.plan']._generate(run,predecessor=plan)
        rec = new.recommendation_ids.filtered(lambda r:r.source_id==self.destination)
        self.assertEqual(rec.state,'blocked')
        self.assertIn('NO_RELIABLE_PICK_HISTORY',rec.snapshot['reasons'])

    def test_T310_T346_initial_idempotence(self):
        run = self.setup_plan()
        one = self.generate(run)
        self.assertEqual(self.generate(run),one)
        self.assertEqual(self.env['gt.slotting.plan'].search_count([('run_id','=',run.id)]),1)
        # SQL UNIQUE(run_id,revision) is the second layer behind transaction advisory locking.
        self.assertEqual(len(one.recommendation_ids),1)
        with self.env.registry.cursor() as concurrent:
            concurrent.execute('SELECT pg_try_advisory_xact_lock(%s,%s)',[5403,run.id])
            self.assertFalse(concurrent.fetchone()[0])

    def test_T312_T318_live_destination_filters(self):
        run = self.setup_plan()
        profile = self.Location.search([('location_id','=',self.destination.id)])
        profile.write({'destination_eligible':False})
        self.destination.write({'active':False})
        plan = self.generate(run)
        self.assertEqual(len(plan.recommendation_ids.candidate_ids),2)
        self.assertNotIn(self.destination,plan.recommendation_ids.candidate_ids.destination_id)
        self.assertNotIn(self.bin,plan.recommendation_ids.candidate_ids.destination_id)
        self.assertTrue(all(c.warehouse_id==self.warehouse and c.company_id==self.company for c in plan.recommendation_ids.candidate_ids))

    def test_T319_T327_hard_constraints(self):
        run = self.setup_plan(alternatives=1)
        dp = self.Location.search([('location_id','=',self.destination.id)])
        dp.write({'volume':0.05})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('BIN_OVER_CAPACITY',rec.snapshot['rejected'])

    def test_T322_cross_rack_load(self):
        run = self.setup_plan(alternatives=1)
        other = self.env['stock.location'].create(dict(name='Overloaded destination rack',usage='view',
            location_id=self.warehouse.lot_stock_id.id,company_id=self.company.id))
        rack = self.location(location_id=other.id,profile_type='rack',max_weight=60)
        dp = self.Location.search([('location_id','=',self.destination.id)])
        dp.write({'destination_eligible':False,'rack_id':False})
        self.destination.write({'location_id':other.id})
        dp.write({'rack_id':rack.id,'destination_eligible':True})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('RACK_OVER_CAPACITY',rec.snapshot['rejected'])
        _logger.info('PHASE3_RACK_BLOCK bin_limit=500 required=398 rack_limit=60 %s',json.dumps(rec.snapshot['rejected']))

    def test_T323_same_rack_no_double_count(self):
        run = self.setup_plan(alternatives=1)
        rack = self.Location.search([('location_id','=',self.rack.id)])
        rack.write({'max_weight':400})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'recommended')
        self.assertEqual(rec.candidate_ids.snapshot['racks'][0]['projected_weight'],398)

    def test_T324_category_restriction(self):
        run = self.setup_plan(alternatives=1)
        other = self.env['product.category'].create({'name':'Not allowed'})
        self.Location.search([('location_id','=',self.destination.id)]).write({'category_ids':[Command.set(other.ids)]})
        rec = self.generate(run).recommendation_ids
        self.assertIn('CATEGORY_RESTRICTION',rec.snapshot['rejected'])

    def inbound(self, destination=None, qty=100, product=None, source=None, **kw):
        return self.env['stock.move'].create(dict(product_id=(product or self.product).id,
            product_uom_qty=qty,uom_id=(product or self.product).uom_id.id,
            location_id=(source or self.env.ref('stock.stock_location_suppliers')).id,
            location_dest_id=(destination or self.destination).id,company_id=self.company.id,**kw))

    def test_T328_T334_T336_pending_demand_and_lines(self):
        run = self.setup_plan(alternatives=1)
        move = self.inbound(qty=100)
        self.env['stock.move.line'].create(dict(move_id=move.id,product_id=self.product.id,
            uom_id=self.product.uom_id.id,quantity=40,location_id=move.location_id.id,
            location_dest_id=self.destination.id,company_id=self.company.id))
        obligations = self.env['gt.slotting.obligations']._collect(run)
        self.assertEqual(sum(o['quantity'] for o in obligations),100)
        self.assertEqual(len(obligations),2)
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('BIN_OVER_CAPACITY',rec.snapshot['rejected'])
        _logger.info('PHASE3_PENDING_INBOUND %s',json.dumps(obligations))

    def test_T330_cancelled_excluded(self):
        run = self.setup_plan(alternatives=1)
        move = self.inbound(qty=1000)
        move._action_cancel()
        self.assertEqual(self.env['gt.slotting.obligations']._collect(run),[])
        self.assertEqual(self.generate(run).recommendation_ids.state,'recommended')

    def test_T335_unknown_inbound(self):
        run = self.setup_plan(alternatives=1)
        unknown = self.env['product.product'].create({'name':'Unknown incoming','is_storable':True})
        self.inbound(product=unknown)
        rec = self.generate(run).recommendation_ids
        self.assertIn('UNKNOWN_INBOUND_CAPACITY',rec.snapshot['rejected'])
        self.assertEqual(rec.state,'blocked')

    def test_T337_same_rack_pending(self):
        run = self.setup_plan(alternatives=1)
        self.inbound(qty=20,source=self.bin)
        plan = self.generate(run)
        self.assertEqual(plan.recommendation_ids.state,'recommended')
        self.assertEqual(plan.recommendation_ids.candidate_ids.snapshot['racks'][0]['projected_weight'],398)

    def test_T338_T339_T342_T345_competing_sources(self):
        run = self.setup_plan(alternatives=1)
        other_product = self.env['product.product'].create({'name':'Competing SKU','is_storable':True})
        self.physical_profile(product=other_product)
        self.stock(product=other_product,qty=200)
        self.pick(product=other_product,quantities=[1])
        # Historical refresh is a new analysis, never an edit to the completed run.
        vals = dict(company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,
            date_start=run.date_start,date_end=run.date_end,working_days=1,source_bin_ids=[Command.set(self.bin.ids)])
        run2 = self.env['gt.slotting.run'].with_user(self.users['planner']).create(vals)
        self.execute(run2)
        self.Location.search([('location_id','=',self.destination.id)]).write({'mixing_policy':'mixed'})
        plan = self.generate(run2)
        self.assertEqual(plan.recommended_count,1)
        self.assertEqual(plan.blocked_count,1)
        self.assertEqual(len(plan.snapshot['simulated']),1)
        self.assertIn('BIN_OVER_CAPACITY',plan.recommendation_ids.filtered(lambda r:r.state=='blocked').snapshot['rejected'])
        _logger.info('PHASE3_COMPETING %s',json.dumps(plan.snapshot['simulated']))

    def test_T343_T381_T389_history_and_revision(self):
        run = self.setup_plan()
        plan = self.generate(run)
        old = deepcopy(plan.read()[0])
        old_rec = deepcopy(plan.recommendation_ids.snapshot)
        run.policy_id.with_user(self.users['manager']).write({'hourly_labor_cost':20})
        alternative = plan.recommendation_ids.candidate_ids.filtered(lambda c:c.rank==2)
        action = alternative.action_evaluate_revision()
        revised = self.env['gt.slotting.plan'].browse(action['res_id'])
        self.assertEqual(revised.revision,2)
        self.assertEqual(revised.predecessor_id,plan)
        self.assertEqual(revised.recommendation_ids.destination_id,alternative.destination_id)
        current = plan.read()[0]
        old.pop('is_latest',None)
        current.pop('is_latest',None)
        self.assertEqual(current,old)
        self.assertEqual(plan.recommendation_ids.snapshot,old_rec)
        self.assertEqual(revised.snapshot['policy']['hourly_labor_cost'],20)
        for model in [plan,plan.recommendation_ids,alternative]:
            self.rejects(lambda model=model:model.write({'snapshot':{}}))
            self.rejects(lambda model=model:model.unlink())
        _logger.info('PHASE3_HISTORY old_plan=%s new_plan=%s preserved=True',plan.id,revised.id)

    def test_T344_obligation_deduplication(self):
        standard = dict(key='sml:1',kind='pending',quantity=5)
        linked = dict(key='advisor:1',kind='approved',quantity=5,standard_keys=['sml:1'])
        self.assertEqual(deduplicate([standard,linked]),[standard])
        self.assertEqual(len(deduplicate([standard,dict(linked,standard_keys=[])])),2)
        with self.assertRaises(ValueError):
            deduplicate([standard,dict(linked,standard_keys=['sml:1','move:2:residual'])])

    def test_T366_T371_ranking_ties(self):
        base = dict(destination_id=5,margin=0.5,financial=dict(net_benefit=10,payback=2,seconds_saved=20))
        for change in [dict(destination_id=4),dict(margin=0.6),
                       dict(financial=dict(base['financial'],seconds_saved=21)),
                       dict(financial=dict(base['financial'],payback=1)),
                       dict(financial=dict(base['financial'],net_benefit=11))]:
            candidate = dict(base,**change)
            self.assertLess(rank_key(candidate),rank_key(base))
        self.assertEqual(rank_key(base),rank_key(deepcopy(base)))

    def test_T361_T375_negative_benefit(self):
        run = self.setup_plan(alternatives=1)
        run.policy_id.with_user(self.users['manager']).write({'additional_expense':100})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertFalse(rec.candidate_ids)
        self.assertIn('NON_POSITIVE_NET_BENEFIT',rec.snapshot['rejected'])
        _logger.info('PHASE3_NEGATIVE_BENEFIT %s',json.dumps(rec.snapshot['rejected']))

    def test_T390_failed_generation_atomic(self):
        run = self.setup_plan()
        model = type(self.env['gt.slotting.measurement'])
        with patch.object(model,'_validate_placement',side_effect=ValidationError('Injected validation failure')):
            self.rejects(lambda:self.generate(run))
        self.assertFalse(self.env['gt.slotting.plan'].search([('run_id','=',run.id)]))
        candidate = type(self.env['gt.slotting.candidate'])
        with patch.object(candidate,'_insert',side_effect=ValidationError('Injected persistence failure')):
            with self.assertRaises(ValidationError):
                self.generate(run)
        self.assertFalse(self.env['gt.slotting.plan'].search([('run_id','=',run.id)]))

    def test_T391_T399_security_boundaries(self):
        run = self.setup_plan()
        for role in ['viewer','operator','unauthorized']:
            self.rejects(lambda role=role:run.with_user(self.users[role]).action_generate_recommendations())
        plan = self.generate(run)
        for model in ['gt.slotting.plan','gt.slotting.recommendation','gt.slotting.candidate']:
            self.rejects(lambda model=model:self.env[model].with_user(self.users['planner']).with_context(default_state='completed').create({'snapshot':{}}))
        self.rejects(lambda:plan.write({'state':'completed'}))
        self.rejects(lambda:plan.recommendation_ids.write({'state':'approved'}))
        self.users['planner'].write({'slotting_warehouse_ids':[Command.clear()]})
        self.rejects(lambda:plan.read(['snapshot']))
        self.rejects(lambda:plan.recommendation_ids.read(['snapshot']))
        self.assertFalse(self.env['gt.slotting.plan'].with_user(self.users['planner']).search([]))

    def test_planning_measurement(self):
        run = self.setup_plan()
        queries = self.cr.sql_log_count
        start = time.monotonic()
        plan = self.generate(run)
        _logger.info('PHASE3_PERFORMANCE %s',json.dumps(dict(sources=plan.evaluated_sources,
            evaluated_candidates=plan.evaluated_candidates, recommendations=plan.recommended_count,
            blocked=plan.blocked_count,seconds=time.monotonic()-start,queries=self.cr.sql_log_count-queries,
            limitation='Small functional fixture only; representative benchmark required separately')))

    def test_T304_packaged_source(self):
        run = self.setup_plan()
        package = self.env['stock.package'].create({})
        self.stock(qty=1,package_id=package)
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('SOURCE_PACKAGED_STOCK',rec.snapshot['reasons'])

    def test_T314_T315_destination_semantics(self):
        run = self.setup_plan(alternatives=1)
        child = self.env['stock.location'].create(dict(name='Sub-bin',usage='internal',
            location_id=self.destination.id,company_id=self.company.id))
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertFalse(rec.candidate_ids)
        self.assertNotIn(child,rec.candidate_ids.destination_id)

    def test_T314_noninternal_destination(self):
        run = self.setup_plan(alternatives=1)
        self.destination.write({'usage':'customer'})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertFalse(rec.candidate_ids)

    def test_T319_dimension_fit_end_to_end(self):
        run = self.setup_plan(alternatives=1)
        self.Product.search([('product_id','=',self.product.id)]).write({'length':3})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('INVALID_PRODUCT_MEASUREMENTS',rec.snapshot['rejected'])

    def test_T321_weight_limit_end_to_end(self):
        run = self.setup_plan(alternatives=1)
        self.Location.search([('location_id','=',self.destination.id)]).write({'max_weight':100})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('BIN_OVER_CAPACITY',rec.snapshot['rejected'])

    def test_T325_mixing_end_to_end(self):
        run = self.setup_plan(alternatives=1)
        other = self.env['product.product'].create({'name':'Incompatible occupant','is_storable':True})
        self.physical_profile(product=other)
        self.stock(product=other,location=self.destination,qty=1)
        rec = self.generate(run).recommendation_ids.filtered(lambda r:r.source_id==self.bin)
        self.assertEqual(rec.state,'blocked')
        self.assertIn('MIXING_RESTRICTION',rec.snapshot['rejected'])

    def test_T326_native_storage_end_to_end(self):
        run = self.setup_plan(alternatives=1)
        category = self.env['stock.storage.category'].create(dict(name='Native SKU cap',max_weight=1000,
            allow_new_product='mixed',product_capacity_ids=[Command.create(dict(product_id=self.product.id,quantity=100))]))
        self.destination.write({'storage_category_id':category.id})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('STORAGE_CATEGORY_RESTRICTION',rec.snapshot['rejected'])

    def test_T327_unknown_rack_capacity(self):
        run = self.setup_plan(alternatives=1)
        self.Location.search([('location_id','=',self.rack.id)]).write({'max_weight':0})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('UNKNOWN_PHYSICAL_LOAD',rec.snapshot['rejected'])

    def test_T331_T333_actual_partial_receipt_backorder(self):
        run = self.setup_plan(alternatives=1)
        picking = self.env['stock.picking'].create(dict(picking_type_id=self.warehouse.in_type_id.id,
            location_id=self.env.ref('stock.stock_location_suppliers').id,
            location_dest_id=self.destination.id,company_id=self.company.id))
        move = self.inbound(qty=100,picking_id=picking.id)
        picking.action_confirm()
        move.move_line_ids.unlink()
        self.env['stock.move.line'].create(dict(move_id=move.id,picking_id=picking.id,product_id=self.product.id,
            uom_id=self.product.uom_id.id,quantity=40,picked=True,location_id=move.location_id.id,
            location_dest_id=self.destination.id,company_id=self.company.id))
        picking.with_context(skip_backorder=True).button_validate()
        self.assertEqual(picking.state,'done')
        backorder = self.env['stock.picking'].search([('backorder_id','=',picking.id)])
        self.assertTrue(backorder)
        obligations = self.env['gt.slotting.obligations']._collect(run)
        self.assertEqual(sum(o['quantity'] for o in obligations),60)
        live = self.env['gt.slotting.measurement']._measure(run,run._locations())
        self.assertEqual(live['skus'][(self.product.id,self.destination.id)]['physical'],40)
        self.assertTrue(all(o['move_id'] not in picking.move_ids.ids for o in obligations))

    def test_T336_outbound_never_releases_capacity(self):
        run = self.setup_plan(alternatives=1)
        self.stock(location=self.destination,qty=100)
        self.inbound(source=self.destination,destination=self.customer,qty=100)
        rec = self.generate(run).recommendation_ids.filtered(lambda r:r.source_id==self.bin)
        self.assertEqual(rec.state,'blocked')
        self.assertIn('BIN_OVER_CAPACITY',rec.snapshot['rejected'])

    def test_T342_incoming_mixing(self):
        run = self.setup_plan(alternatives=1)
        other = self.env['product.product'].create({'name':'Incoming incompatible','is_storable':True})
        self.physical_profile(product=other)
        self.inbound(product=other,qty=1)
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('MIXING_RESTRICTION',rec.snapshot['rejected'])

    def test_unknown_parent_inbound(self):
        run = self.setup_plan(alternatives=1)
        self.inbound(destination=self.rack,qty=1)
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertIn('UNKNOWN_INBOUND_CAPACITY',rec.snapshot['rejected'])

    def test_T373_single_candidate(self):
        run = self.setup_plan(alternatives=1)
        self.assertEqual(len(self.generate(run).recommendation_ids.candidate_ids),1)

    def test_T396_T397_company_scope(self):
        run = self.setup_plan()
        plan = self.generate(run)
        viewer = self.users['viewer']
        viewer.write({'company_ids':[Command.link(self.other_company.id)]})
        scope = dict(allowed_company_ids=self.other_company.ids)
        for model in [plan,plan.recommendation_ids,plan.recommendation_ids.candidate_ids]:
            self.rejects(lambda model=model:model.with_user(viewer).with_context(**scope).read(['snapshot']))
        self.assertFalse(self.env['gt.slotting.plan'].with_user(viewer).with_context(**scope)._read_group([],[],['net_benefit:sum'])[0][0])

    def test_T309_source_frequency_separate_from_warehouse(self):
        run = self.setup_plan()
        self.stock(location=self.destination,qty=100)
        for _ in range(3):
            self.pick(bins=[self.destination],quantities=[1])
        self.Location.search([('location_id','=',self.destination.id)]).write({'access_seconds':30,'mixing_policy':'mixed'})
        run2 = self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,
            date_start=run.date_start,date_end=run.date_end,working_days=1,
            source_bin_ids=[Command.set([self.bin.id,self.destination.id])]))
        self.execute(run2)
        self.assertEqual(run2.summary_ids.events,4)
        plan = self.generate(run2)
        self.assertEqual(plan.recommendation_ids.filtered(lambda r:r.source_id==self.bin).picks_per_day,1)
        self.assertEqual(plan.recommendation_ids.filtered(lambda r:r.source_id==self.destination).picks_per_day,3)

    def test_T311_depleted_source_is_blocked(self):
        run = self.setup_plan()
        self.stock(qty=-199)
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'blocked')
        self.assertEqual(rec.physical_quantity,0)
        self.assertIn('SOURCE_QUANTITY_UNAVAILABLE',rec.snapshot['reasons'])

    def test_T371_T377_deterministic_revisions_and_priority(self):
        run = self.setup_plan(alternatives=4)
        one = self.generate(run)
        two = self.env['gt.slotting.plan']._generate(run,predecessor=one)
        self.assertEqual(len(one.recommendation_ids.candidate_ids),3)
        self.assertEqual(one.recommendation_ids.snapshot['candidates'],two.recommendation_ids.snapshot['candidates'])
        self.assertEqual(one.snapshot['source_order'],two.snapshot['source_order'])
        self.assertFalse(one.is_latest)
        self.assertTrue(two.is_latest)
        self.assertEqual(self.env['gt.slotting.plan'].search([('is_latest','=',True),('run_id','=',run.id)]),two)

    def test_T376_best_financial_but_physically_invalid(self):
        run = self.setup_plan()
        self.Location.search([('location_id','=',self.destination.id)]).write({'max_weight':100})
        rec = self.generate(run).recommendation_ids
        self.assertEqual(rec.state,'recommended')
        self.assertNotEqual(rec.destination_id,self.destination)
        self.assertEqual(len(rec.candidate_ids),2)
        self.assertEqual(rec.destination_access_seconds,15)

    def test_T385_T386_product_and_rack_history(self):
        run = self.setup_plan()
        plan = self.generate(run)
        snapshot = deepcopy(plan.recommendation_ids.snapshot)
        self.Product.search([('product_id','=',self.product.id)]).write({'length':3})
        self.Location.search([('location_id','=',self.rack.id)]).write({'max_weight':300})
        revision = self.env['gt.slotting.plan']._generate(run,predecessor=plan)
        self.assertEqual(plan.recommendation_ids.snapshot,snapshot)
        self.assertEqual(revision.recommendation_ids.state,'blocked')
        self.assertEqual(revision.recommendation_ids.snapshot['product']['length'],3)

    def test_freshness_contract(self):
        run = self.setup_plan()
        rec = self.generate(run).recommendation_ids
        self.assertTrue(rec._revalidate_live()['eligible'])
        self.stock(qty=1)
        live = rec._revalidate_live()
        self.assertFalse(live['eligible'])
        self.assertIn('SOURCE_STOCK_CHANGED',live['reasons'])

    def test_T339_sibling_bins_share_rack_limit(self):
        run = self.setup_plan(alternatives=2)
        second = self.env['product.product'].create({'name':'Shared rack competitor','is_storable':True})
        self.physical_profile(product=second)
        self.stock(product=second,qty=200)
        self.pick(product=second,quantities=[1])
        dest_profiles = self.Location.search([('profile_type','=','bin'),('location_id','!=',self.bin.id)])
        parent = self.env['stock.location'].create(dict(name='Shared target rack',usage='view',
            location_id=self.warehouse.lot_stock_id.id,company_id=self.company.id))
        rack = self.location(location_id=parent.id,profile_type='rack',max_weight=600)
        for dp in dest_profiles:
            dp.write({'destination_eligible':False,'rack_id':False})
            self.env['stock.location'].browse(dp.location_id.id).write({'location_id':parent.id})
            dp.write({'destination_eligible':True,'rack_id':rack.id,'mixing_policy':'mixed'})
        run2 = self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,
            date_start=run.date_start,date_end=run.date_end,working_days=1,source_bin_ids=[Command.set(self.bin.ids)]))
        self.execute(run2)
        plan = self.generate(run2)
        self.assertEqual(plan.recommended_count,1)
        self.assertEqual(plan.blocked_count,1)
        self.assertIn('INSUFFICIENT_RACK_LOAD',plan.recommendation_ids.filtered(lambda r:r.state=='blocked').snapshot['rejected'])

    def test_T345_incoming_destination_cannot_be_outgoing_source(self):
        run = self.setup_plan(alternatives=1)
        self.stock(location=self.destination,qty=10)
        self.pick(bins=[self.destination],quantities=[1])
        run2 = self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,
            date_start=run.date_start,date_end=run.date_end,working_days=1,
            source_bin_ids=[Command.set([self.bin.id,self.destination.id])]))
        self.execute(run2)
        plan = self.generate(run2)
        blocked = plan.recommendation_ids.filtered(lambda r:r.source_id==self.destination)
        self.assertEqual(blocked.state,'blocked')
        self.assertIn('CONFLICTING_RELOCATION_CHAIN',blocked.snapshot['reasons'])
        sources = set(o['source_id'] for o in plan.snapshot['simulated'])
        targets = set(o['destination_id'] for o in plan.snapshot['simulated'])
        self.assertFalse(sources & targets)

    def test_pending_uom_conversion_and_picked_not_done(self):
        run = self.setup_plan(alternatives=1)
        dozen = self.env['uom.uom'].create(dict(name='Pending dozen',relative_uom_id=self.product.uom_id.id,relative_factor=12))
        move = self.inbound(qty=10)
        move.write({'uom_id':dozen.id})
        self.env['stock.move.line'].create(dict(move_id=move.id,product_id=self.product.id,
            uom_id=dozen.id,quantity=2,picked=True,location_id=move.location_id.id,
            location_dest_id=self.destination.id,company_id=self.company.id))
        obligations = self.env['gt.slotting.obligations']._collect(run)
        self.assertEqual(sum(o['quantity'] for o in obligations),120)
        self.assertEqual(sorted(o['quantity'] for o in obligations),[24,96])

    def test_class_b_is_financially_eligible(self):
        run = self.setup_plan(alternatives=1)
        other = self.env['product.product'].create({'name':'Higher event count','is_storable':True})
        self.physical_profile(product=other)
        self.stock(product=other,qty=100)
        for _ in range(10):
            self.pick(product=other,quantities=[1])
        self.Location.search([('location_id','=',self.destination.id)]).write({'mixing_policy':'mixed','max_weight':1000})
        self.Location.search([('location_id','=',self.rack.id)]).write({'max_weight':2000})
        run2 = self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,
            date_start=run.date_start,date_end=run.date_end,working_days=1,source_bin_ids=[Command.set(self.bin.ids)]))
        self.execute(run2)
        rec = self.generate(run2).recommendation_ids.filtered(lambda r:r.product_id==self.product)
        self.assertEqual(rec.abc,'b')
        self.assertEqual(rec.state,'recommended')
