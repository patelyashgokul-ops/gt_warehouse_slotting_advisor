"""Phase 4 genuine native stock integration; grouped logical acceptance scenarios."""
from copy import deepcopy
import json
import logging
import time
from unittest.mock import patch

from odoo import Command
from odoo.tests import tagged
from odoo.exceptions import AccessError, ValidationError
from odoo.service.model import call_kw

from .test_configuration import SlottingFixture
from .test_planning import TestPlanning

_logger = logging.getLogger(__name__)


@tagged('post_install', '-at_install', 'slotting_phase4')
class TestApproval(SlottingFixture):
    request = TestPlanning.request
    physical_profile = TestPlanning.physical_profile
    storage = TestPlanning.storage
    stock = TestPlanning.stock
    pick = TestPlanning.pick
    execute = TestPlanning.execute
    setup_plan = TestPlanning.setup_plan
    generate = TestPlanning.generate
    safety = TestPlanning.safety

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for role in ('planner', 'manager'):
            cls.users[role].write({'group_ids': [Command.link(cls.env.ref('stock.group_stock_user').id)]})
        cls.users['operator'].write({'group_ids':[Command.link(cls.env.ref('base.group_allow_export').id)]})
        cls.customer = cls.env.ref('stock.stock_location_customers')
        cls.product.write({'is_storable': True})

    def recommendation(self):
        return self.generate(self.setup_plan(alternatives=1)).recommendation_ids.with_user(self.users['manager'])

    def approved(self):
        rec = self.recommendation()
        rec.action_approve()
        return rec

    def transfer(self):
        rec = self.approved()
        rec.action_create_transfer()
        return rec, rec.picking_id.with_user(self.users['operator'])

    def qty(self, location):
        return sum(self.env['stock.quant'].search([('product_id','=',self.product.id),('location_id','=',location.id)]).mapped('quantity'))

    def test_P4_T001_T015_T017_T042_T043_T112_approval(self):
        rec = self.recommendation()
        original = deepcopy(rec.snapshot)
        before = self.safety()
        start = time.monotonic()
        rec.action_approve('Reviewed stock and capacity')
        elapsed = time.monotonic() - start
        self.assertEqual(rec.workflow_state, 'approved')
        self.assertEqual(rec.commitment_id.state, 'active')
        self.assertTrue(rec.approval_evidence['live']['eligible'])
        self.assertEqual(rec.approval_evidence['quantity'], 199)
        rec.action_approve()
        self.assertEqual(rec.env['gt.slotting.commitment'].search_count([('recommendation_id','=',rec.id)]), 1)
        self.assertEqual(len(rec.audit_ids.filtered(lambda a:a.event_type=='RECOMMENDATION_APPROVED')), 1)
        self.assertEqual(before, self.safety())
        self.assertEqual(original, rec.snapshot)
        _logger.info('PHASE4_APPROVAL %s', json.dumps(dict(id=rec.id, seconds=elapsed, evidence=rec.approval_evidence)))

    def test_P4_T002_T007_T127_authorization(self):
        rec = self.recommendation()
        for role in ('viewer','planner','operator','unauthorized'):
            with self.subTest(role=role):
                self.rejects(lambda: rec.with_user(self.users[role]).with_context(slotting_service=True, sudo=True).action_approve())
        self.rejects(lambda: rec.write({'workflow_state':'approved'}))
        self.rejects(lambda: rec.write({'state':'recommended','approved_by':self.users['manager'].id}))
        self.rejects(lambda: rec.with_user(self.users['manager']).with_context(allowed_company_ids=[self.other_company.id]).action_approve())
        self.users['manager'].write({'slotting_warehouse_ids':[Command.clear()]})
        self.rejects(rec.action_approve)

    def test_P4_T008_T012_T044_T045_T113_T114_decisions(self):
        rec = self.recommendation()
        self.rejects(rec.action_reject)
        self.rejects(lambda:rec.action_defer(' '))
        rec.action_defer('Review next week', '2026-12-11')
        self.assertEqual(rec.workflow_state,'deferred')
        self.assertFalse(rec.commitment_id)
        rec.action_reject('Capacity priority changed')
        self.assertEqual(rec.workflow_state,'rejected')
        self.assertFalse(rec.commitment_id)
        self.rejects(rec.action_approve)
        self.assertTrue({'RECOMMENDATION_REJECTED','RECOMMENDATION_DEFERRED'} <= set(rec.audit_ids.mapped('event_type')))

    def test_P4_T013_T014_T128_financial_and_snapshot(self):
        rec = self.recommendation()
        snapshot = deepcopy(rec.snapshot)
        rec.plan_id.run_id.policy_id.write({'hourly_labor_cost':0})
        self.rejects(rec.action_approve)
        rec.action_revalidate()
        self.assertEqual(rec.workflow_state,'stale')
        self.assertIn('STALE_ANALYSIS',rec.validation_evidence['reasons'])
        changes=rec.validation_evidence['changed_values']['policy']
        self.assertEqual(changes['previous']['hourly_labor_cost'],10)
        self.assertEqual(changes['current']['hourly_labor_cost'],0)
        self.assertEqual(rec.snapshot,snapshot)
        self.rejects(lambda:rec.write({'snapshot':{}}))

    def test_P4_T018_T020_source_quantity(self):
        rec = self.recommendation()
        self.assertTrue(rec._live_evidence()['eligible'])
        for delta in (-10, 20):
            with self.subTest(delta=delta):
                self.stock(qty=delta)
                self.rejects(rec.action_approve)
        self.assertFalse(rec.commitment_id)

    def test_P4_T021_T027_unrelated_reservation(self):
        rec = self.recommendation()
        unrelated = self.pick(quantities=[25],state='assigned')
        self.assertEqual(sum(unrelated.move_line_ids.mapped('quantity_product_uom')),25)
        self.rejects(rec.action_approve)
        rec.action_revalidate()
        self.assertIn('RESERVED_STOCK_PRESENT',rec.validation_evidence['reasons'])
        self.assertEqual(rec.workflow_state,'stale')
        self.assertFalse(rec.commitment_id)
        _logger.info('PHASE4_RESERVED source=%s reserved=25 blocked=True', rec.source_id.id)

    def test_P4_T029_T032_T040_capacity(self):
        rec = self.recommendation()
        self.stock(location=self.destination,qty=60)
        self.rejects(rec.action_approve)
        self.assertFalse(rec.commitment_id)

    def test_P4_T030_T076_creation_failure_atomic(self):
        rec = self.approved()
        with self.cr.savepoint() as savepoint:
            self.stock(location=self.destination,qty=60)
            self.rejects(rec.action_create_transfer)
            self.assertEqual(rec.workflow_state,'approved')
            self.assertFalse(rec.picking_id)
            self.assertEqual(rec.commitment_id.state,'active')
            savepoint.rollback()
        model = type(self.env['stock.picking'])
        with patch.object(model,'create',side_effect=ValidationError('Injected create failure')):
            self.rejects(rec.action_create_transfer)
        self.assertEqual(rec.workflow_state,'approved')
        self.assertEqual(rec.commitment_id.state,'active')
        self.assertFalse(rec.picking_id)
        self.assertFalse(rec.audit_ids.filtered(lambda a:a.event_type=='TRANSFER_CREATED'))
        rec.action_create_transfer()
        self.assertEqual(rec.picking_id.state,'draft')

    def test_P4_T041_T050_T065_T075_T115_T118_draft(self):
        rec = self.approved()
        before = self.safety()['quants']
        start = time.monotonic()
        action = rec.action_create_transfer()
        elapsed = time.monotonic()-start
        picking = rec.picking_id
        self.assertEqual(picking.state,'draft')
        self.assertEqual(picking.company_id,self.company)
        self.assertEqual(picking.picking_type_id,self.warehouse.int_type_id)
        self.assertEqual(picking.location_id,self.bin)
        self.assertEqual(picking.location_dest_id,self.destination)
        self.assertEqual(picking.move_ids.product_id,self.product)
        self.assertEqual(picking.move_ids.product_qty,199)
        self.assertFalse(picking.move_line_ids)
        self.assertEqual(before,self.safety()['quants'])
        self.assertEqual(rec.action_create_transfer()['res_id'],action['res_id'])
        obligations=rec.env['gt.slotting.obligations']._collect(rec.plan_id.run_id)
        self.assertEqual(sum(o['quantity'] for o in obligations if o['destination_id']==self.destination.id),199)
        self.assertTrue(rec._live_evidence(picking)['eligible'])
        self.assertEqual(len(rec.audit_ids.filtered(lambda a:a.event_type=='TRANSFER_CREATED')),1)
        _logger.info('PHASE4_DRAFT id=%s repeated_id=%s seconds=%s quantity=199 state=draft',picking.id,action['res_id'],elapsed)

    def test_P4_T077_T084_T092_transfer_tampering(self):
        rec,picking = self.transfer()
        move = picking.move_ids
        for vals in ({'product_uom_qty':1},{'location_id':self.destination.id},
                {'location_dest_id':self.bin.id},{'product_id':self.product_b.id}, {'picking_id':False}, {'state':'done'}):
            with self.subTest(vals=vals):
                self.rejects(lambda:move.write(vals))
        self.rejects(lambda:picking.write({'slotting_recommendation_id':False}))
        self.rejects(lambda:picking.with_context(slotting_service=True).write({'location_dest_id':self.bin.id}))
        self.rejects(picking.copy)
        self.rejects(move.copy)
        self.rejects(move.unlink)
        self.rejects(lambda:self.env['stock.move'].create(dict(picking_id=picking.id,product_id=self.product.id,
            product_uom_qty=1,uom_id=self.product.uom_id.id,location_id=self.bin.id,location_dest_id=self.destination.id)))

    def test_P4_T026_T085_T089_T099_T102_T111_T116_full_native_workflow(self):
        rec,picking = self.transfer()
        original=deepcopy(rec.snapshot)
        source_before,dest_before=self.qty(self.bin),self.qty(self.destination)
        self.assertEqual(rec.workflow_state,'transfer_created')
        picking.action_confirm()
        self.assertEqual(rec.workflow_state,'in_progress')
        picking.action_assign()
        self.assertEqual(picking.state,'assigned')
        self.assertEqual(sum(picking.move_line_ids.mapped('quantity_product_uom')),199)
        self.assertTrue(rec._live_evidence(picking.sudo())['eligible'])
        picking.move_ids.write({'picked':True})
        start=time.monotonic()
        picking.button_validate()
        elapsed=time.monotonic()-start
        rec.invalidate_recordset()
        self.assertEqual(picking.state,'done')
        self.assertEqual(rec.workflow_state,'completed')
        self.assertEqual(rec.commitment_id.state,'fulfilled')
        self.assertEqual(self.qty(self.bin),source_before-199)
        self.assertEqual(self.qty(self.destination),dest_before+199)
        self.assertFalse(picking.backorder_ids)
        self.assertEqual(original,rec.snapshot)
        self.assertTrue({'RECOMMENDATION_GENERATED','RECOMMENDATION_APPROVED','TRANSFER_CREATED',
            'TRANSFER_COMPLETED','COMMITMENT_FULFILLED'}<=set(rec.audit_ids.mapped('event_type')))
        self.rejects(lambda:picking.move_line_ids.write({'quantity':1}))
        self.assertFalse(rec.env['gt.slotting.obligations']._collect(rec.plan_id.run_id))
        _logger.info('PHASE4_EXECUTION %s',json.dumps(dict(source_before=source_before,source_after=self.qty(self.bin),
            destination_before=dest_before,destination_after=self.qty(self.destination),seconds=elapsed,
            events=rec.audit_ids.mapped('event_type'))))

    def test_P4_T031_T095_T096_capacity_changed_execution(self):
        rec,picking = self.transfer()
        picking.action_confirm()
        picking.action_assign()
        self.stock(location=self.destination,qty=60)
        before=self.safety()['quants']
        picking.move_ids.write({'picked':True})
        self.rejects(picking.button_validate)
        self.assertEqual(before,self.safety()['quants'])
        self.assertNotEqual(picking.state,'done')
        self.assertEqual(rec.commitment_id.state,'linked')
        _logger.info('PHASE4_CAPACITY_CHANGED blocked=True stock_unchanged=True')

    def test_P4_T090_T094_partial_excess_and_low_level(self):
        rec,picking = self.transfer()
        picking.action_confirm()
        picking.action_assign()
        line=picking.move_line_ids
        self.rejects(lambda:line.write({'location_dest_id':self.bin.id}))
        self.rejects(line._action_done)
        for qty in (80,210):
            line.write({'quantity':qty,'picked':True})
            before=self.safety()['quants']
            self.rejects(picking.button_validate)
            self.rejects(picking.move_ids._action_done)
            self.assertEqual(before,self.safety()['quants'])
            self.assertFalse(picking.backorder_ids)
        self.assertEqual(self.qty(self.bin),199)
        self.assertEqual(self.qty(self.destination),0)
        _logger.info('PHASE4_PARTIAL blocked=True physical_source=199 physical_destination=0 backorders=0')

    def test_P4_T104_T108_T117_cancel(self):
        rec,picking = self.transfer()
        self.rejects(rec.action_cancel)
        approval=deepcopy(rec.approval_evidence)
        rec.action_cancel('Warehouse priorities changed')
        self.assertEqual(picking.state,'cancel')
        self.assertEqual(rec.workflow_state,'cancelled')
        self.assertEqual(rec.commitment_id.state,'released')
        self.assertEqual(rec.approval_evidence,approval)
        self.assertFalse(rec.env['gt.slotting.obligations']._collect(rec.plan_id.run_id))
        self.assertEqual(rec.action_create_transfer()['res_id'],picking.id)
        self.assertEqual(len(rec.audit_ids.filtered(lambda a:a.event_type=='TRANSFER_CANCELLED')),1)

    def test_P4_T054_T119_T122_T125_T127_audit_security(self):
        rec=self.approved()
        for role in ('viewer','manager','operator'):
            for operation in ('write','unlink'):
                record=rec.audit_ids[:1].with_user(self.users[role])
                self.rejects(lambda:getattr(record,operation)({'reason':'fake'}) if operation=='write' else record.unlink())
            self.rejects(lambda:self.env['gt.slotting.audit'].with_user(self.users[role]).with_context(internal=True).create({}))
        self.rejects(lambda:rec.commitment_id.write({'state':'released'}))
        self.rejects(lambda:self.env['gt.slotting.commitment'].with_user(self.users['manager']).create({}))
        self.rejects(lambda:rec.with_user(self.users['operator']).read(['net_benefit']))
        self.rejects(lambda:rec.audit_ids.with_user(self.users['operator']).read())

    def test_P4_T123_approval_audit_rollback(self):
        rec=self.recommendation()
        model=type(self.env['gt.slotting.audit'])
        with patch.object(model,'_emit',side_effect=ValidationError('Injected audit storage failure')):
            self.rejects(rec.action_approve)
        self.assertEqual(rec.workflow_state,'pending')
        self.assertFalse(rec.commitment_id)
        self.assertEqual(rec.env['gt.slotting.commitment'].search_count([('recommendation_id','=',rec.id)]),0)

    def test_P4_T097_unrelated_standard_inventory(self):
        self.setup_plan(alternatives=1)
        before=self.qty(self.bin)
        picking=self.pick(quantities=[7])
        self.assertEqual(picking.state,'done')
        self.assertEqual(self.qty(self.bin),before-7)
        _logger.info('PHASE4_UNRELATED_STANDARD_TRANSFER id=%s quantity=7 state=done',picking.id)

    def test_P4_T022_T025_T028_execution_source_mutations(self):
        rec,picking=self.transfer()
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked=True
        quant=self.env['stock.quant'].search([('product_id','=',self.product.id),('location_id','=',self.bin.id)])
        owner=self.env['res.partner'].create({'name':'External owner'})
        package=self.env['stock.package'].create({})
        mutations=[(self.product,{'tracking':'lot'}),(quant,{'owner_id':owner.id}),
            (quant,{'package_id':package.id}),(quant,{'quantity':-1}),(quant,{'quantity':210})]
        for record,values in mutations:
            with self.subTest(values=values), self.cr.savepoint() as sp:
                record.write(values)
                self.rejects(picking.button_validate)
                self.assertEqual(rec.commitment_id.state,'linked')
                self.assertNotEqual(picking.state,'done')
                sp.rollback()
        self.assertTrue(rec._live_evidence(picking.sudo())['eligible'])

    def test_P4_T032_T039_capacity_and_compatibility_mutations(self):
        rec,picking=self.transfer()
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked=True
        product_profile=self.Product.search([('product_id','=',self.product.id)])
        dest_profile=self.Location.search([('location_id','=',self.destination.id)])
        other_category=self.env['product.category'].create({'name':'Restricted category'})
        mutations=[(product_profile,{'length':3}), (self.destination,{'active':False}),
            (dest_profile,{'category_ids':[Command.set(other_category.ids)]}),
            (dest_profile,{'mixing_policy':'mixed'}),(dest_profile,{'fixed_load_known':False}),
            (dest_profile.rack_id,{'max_weight':100})]
        for record,values in mutations:
            with self.subTest(values=values),self.cr.savepoint() as sp:
                record.write(values)
                self.rejects(picking.button_validate)
                self.assertEqual(self.qty(self.bin),199)
                sp.rollback()
        # The source and destination share a rack: the approved load is not added
        # to its existing physical rack load a second time.
        with self.cr.savepoint() as sp:
            dest_profile.rack_id.write({'max_weight':450})
            # Rack max change is operationally safe but historical profile change
            # is still evaluated by the fresh capacity calculation.
            result=rec._live_evidence(picking.sudo())
            self.assertNotIn('RACK_OVER_CAPACITY',result['reasons'])
            sp.rollback()

    def test_P4_T037_standard_storage_and_self_deduplication(self):
        run=self.setup_plan(alternatives=1)
        category=self.env['stock.storage.category'].create(dict(name='Native bounded storage',max_weight=500,allow_new_product='same'))
        self.destination.storage_category_id=category
        rec=self.generate(run).recommendation_ids.with_user(self.users['manager'])
        rec.action_approve()
        rec.action_create_transfer()
        picking=rec.picking_id.with_user(self.users['operator'])
        picking.action_confirm()
        picking.action_assign()
        self.assertTrue(rec._live_evidence(picking.sudo())['eligible'])
        picking.move_ids.picked=True
        with self.cr.savepoint() as sp:
            category.max_weight=100
            self.rejects(picking.button_validate)
            sp.rollback()
        picking.button_validate()
        self.assertEqual(picking.state,'done')

    def test_P4_T040_pending_inbound_and_unrelated_reserved_execution(self):
        rec=self.recommendation()
        inbound=self.pick(quantities=[60],state='draft',destination=self.destination)
        self.rejects(rec.action_approve)
        inbound.action_cancel()
        rec.action_approve()
        rec.action_create_transfer()
        picking=rec.picking_id.with_user(self.users['operator'])
        picking.action_confirm()
        picking.action_assign()
        picking.do_unreserve()
        unrelated=self.pick(quantities=[25],state='assigned')
        self.assertEqual(sum(unrelated.move_line_ids.mapped('quantity_product_uom')),25)
        self.rejects(picking.action_assign)
        self.assertEqual(rec.commitment_id.state,'linked')

    def test_P4_T053_stale_transfer_keeps_obligation(self):
        rec,picking=self.transfer()
        rec.plan_id.run_id.policy_id.write({'hourly_labor_cost':11})
        rec.action_revalidate()
        self.assertEqual(rec.workflow_state,'stale')
        self.assertEqual(rec.commitment_id.state,'linked')
        self.assertEqual(sum(o['quantity'] for o in rec.env['gt.slotting.obligations']._collect(rec.plan_id.run_id)
            if o['destination_id']==self.destination.id),199)
        self.rejects(picking.action_confirm)
        self.rejects(lambda:rec.action_defer('Review next month'))
        rec.action_cancel('Policy changed; rebuild recommendation')
        self.assertEqual(rec.commitment_id.state,'released')

    def test_P4_T083_T084_context_default_and_batch_integrity(self):
        rec,picking=self.transfer()
        self.rejects(lambda:self.env['stock.move'].with_context(default_picking_id=picking.id).create(dict(
            product_id=self.product.id,product_uom_qty=1,uom_id=self.product.uom_id.id,
            location_id=self.bin.id,location_dest_id=self.destination.id,company_id=self.company.id)))
        self.rejects(lambda:self.env['stock.picking'].with_context(default_slotting_recommendation_id=rec.id).create(dict(
            picking_type_id=self.warehouse.int_type_id.id,location_id=self.bin.id,location_dest_id=self.destination.id)))
        self.rejects(lambda:(picking.move_ids | self.env['stock.move']).write({'product_uom_qty':1}))
        self.assertEqual(len(picking.move_ids),1)
        from ..models.stock_execution import stock_service
        with stock_service():
            # Simulate a nested ordinary native workflow. Its technical state
            # capability must not authorize caller-supplied advisor defaults.
            self.rejects(lambda:self.env['stock.picking'].with_user(self.users['operator']).with_context(
                default_slotting_recommendation_id=rec.id,default_slotting_commitment_id=rec.commitment_id.id).create(dict(
                    picking_type_id=self.warehouse.int_type_id.id,company_id=self.company.id,
                    location_id=self.bin.id,location_dest_id=self.destination.id)))
            self.rejects(lambda:picking.write({'slotting_recommendation_id':False}))

    def test_P4_T093_T098_backorder_and_uom_integrity(self):
        rec,picking=self.transfer()
        picking.action_confirm()
        picking.action_assign()
        self.rejects(lambda:picking._create_backorder(from_manual_backorder=True))
        self.rejects(lambda:picking.move_ids._split(20))
        self.rejects(lambda:picking.move_line_ids.write({'uom_id':self.env.ref('uom.product_uom_kgm').id}))
        self.assertFalse(picking.backorder_ids)
        self.assertEqual(self.qty(self.bin),199)

    def test_P4_T103_T109_T110_reconciliation_detects_without_moving(self):
        rec,picking=self.transfer()
        before=self.safety()['quants']
        rec.action_reconcile()
        rec.action_reconcile()
        self.assertEqual(rec.workflow_state,'transfer_created')
        model=type(picking)
        with patch.object(model,'_slotting_sync',side_effect=ValidationError('Inconsistent inventory evidence')):
            rec.action_reconcile()
        self.assertEqual(rec.workflow_state,'blocked')
        self.assertIn('INCONSISTENT_STOCK_EVIDENCE',rec.validation_evidence['reasons'])
        self.assertEqual(before,self.safety()['quants'])
        self.assertEqual(rec.commitment_id.state,'linked')

    def test_P4_T122_T125_T126_scope_and_operational_link(self):
        rec,picking=self.transfer()
        operator=self.users['operator']
        self.assertTrue(picking.with_user(operator).slotting_relocation)
        self.rejects(lambda:picking.with_user(operator).read(['slotting_recommendation_id']))
        self.rejects(lambda:picking.with_user(operator).export_data(['slotting_recommendation_id/net_benefit']))
        self.users['viewer'].write({'slotting_warehouse_ids':[Command.clear()]})
        for model in ('gt.slotting.audit','gt.slotting.commitment','gt.slotting.recommendation'):
            recordset=self.env[model].with_user(self.users['viewer'])
            self.assertFalse(recordset.search([('warehouse_id','=',self.warehouse.id)]))
            self.assertEqual(recordset._read_group([('warehouse_id','=',self.warehouse.id)],[],['__count'])[0][0],0)
        self.users['operator'].write({'slotting_warehouse_ids':[Command.clear()]})
        self.rejects(picking.action_confirm)

    def test_P4_T010_T012_revision_and_active_history(self):
        rec=self.recommendation()
        original=deepcopy(rec.snapshot)
        action=rec.plan_id.action_revision()
        self.assertEqual(rec.workflow_state,'superseded')
        self.rejects(rec.action_approve)
        latest=rec.env['gt.slotting.plan'].browse(action['res_id']).recommendation_ids
        latest.action_approve()
        latest.plan_id.action_revision()
        self.assertEqual(latest.workflow_state,'approved')
        self.assertEqual(latest.commitment_id.state,'active')
        self.assertEqual(rec.snapshot,original)
        self.assertEqual(len(rec.audit_ids.filtered(lambda a:a.event_type=='RECOMMENDATION_SUPERSEDED')),1)

    def test_P4_T105_approved_without_transfer_cancellation(self):
        rec=self.approved()
        rec.action_cancel('Relocation no longer required')
        self.assertEqual(rec.workflow_state,'cancelled')
        self.assertEqual(rec.commitment_id.state,'released')
        self.assertFalse(rec.picking_id)
        self.rejects(rec.action_create_transfer)

    def test_usb_cable_100_full_demonstration(self):
        run=self.setup_plan(alternatives=1)
        self.stock(qty=-99)
        self.product.name='USB Cable'
        self.bin.name='C-05'
        self.rack.name='Rack-C'
        rack_location=self.env['stock.location'].create(dict(name='Rack-A',usage='view',
            location_id=self.warehouse.lot_stock_id.id,company_id=self.company.id))
        rack=self.location(location_id=rack_location.id,profile_type='rack',max_weight=1000)
        self.destination.write({'name':'A-02','location_id':rack_location.id})
        self.Location.search([('location_id','=',self.destination.id)]).write({'rack_id':rack.id,'access_seconds':15})
        rec=self.generate(run).recommendation_ids.with_user(self.users['manager'])
        self.assertEqual(rec.quantity,100)
        original=deepcopy(rec.snapshot)
        before=(self.qty(self.bin),self.qty(self.destination))
        rec.action_approve('Reviewed USB Cable full-source relocation')
        self.assertEqual(before,(self.qty(self.bin),self.qty(self.destination)))
        rec.action_create_transfer()
        self.assertEqual(before,(self.qty(self.bin),self.qty(self.destination)))
        picking=rec.picking_id.with_user(self.users['operator'])
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked=True
        picking.button_validate()
        rec.invalidate_recordset()
        self.assertEqual((self.qty(self.bin),self.qty(self.destination)),(0,100))
        self.assertEqual(rec.workflow_state,'completed')
        self.assertEqual(rec.actual_quantity,100)
        self.assertEqual(rec.commitment_id.state,'fulfilled')
        self.assertEqual(rec.snapshot,original)
        full_audit=rec.env['gt.slotting.audit'].search([('run_id','=',run.id)])
        self.assertTrue({'ANALYSIS_GENERATED','PLAN_GENERATED','RECOMMENDATION_GENERATED',
            'RECOMMENDATION_APPROVED','TRANSFER_CREATED','TRANSFER_COMPLETED'} <= set(full_audit.mapped('event_type')))
        self.rejects(lambda:rec.action_cancel('Cannot erase a completed relocation'))
        self.rejects(lambda:self.env['stock.move.line'].with_context(default_move_id=picking.move_ids.id,
            default_picking_id=picking.id).create(dict(product_id=self.product.id,uom_id=self.product.uom_id.id,
                location_id=self.bin.id,location_dest_id=self.destination.id,quantity=1)))
        _logger.info('PHASE4_USB100 %s',json.dumps(dict(product='USB Cable',source=rec.source_id.complete_name,
            destination=rec.destination_id.complete_name,quantity=100,source_before=before[0],destination_before=before[1],
            source_after=self.qty(self.bin),destination_after=self.qty(self.destination),transfer=picking.id,
            state=picking.state,commitment=rec.commitment_id.state,events=full_audit.mapped('event_type'))))

    def test_P4_T084_T127_actual_import_and_rpc(self):
        rec,picking=self.transfer()
        move=picking.move_ids
        self.rejects(lambda:call_kw(move,'write',[move.ids,{'location_dest_id':self.bin.id}],{'context':{'slotting_service':True}}))
        self.rejects(lambda:call_kw(rec,'_workflow_write',[rec.ids,{'workflow_state':'completed'}],{}))
        self.rejects(lambda:call_kw(self.env['gt.slotting.audit'],'_emit',[rec.id,'FAKE'],{}))
        xmlid=move.export_data(['id'])['datas'][0][0]
        result=move.load(['id','product_uom_qty'],[[xmlid,'1']])
        self.assertTrue(result['messages'])
        self.assertEqual(move.product_uom_qty,199)
        self.assertEqual(picking.location_dest_id,self.destination)

    def test_P4_T006_T011_T122_cross_company_and_blocked(self):
        rec=self.approved()
        user=self.env['res.users'].create(dict(name='Other company manager',login='p4_other_company_manager',
            company_id=self.other_company.id,company_ids=[Command.set(self.other_company.ids)],
            slotting_warehouse_ids=[Command.set(self.warehouse_b.ids)],group_ids=[Command.set([
                self.env.ref('base.group_user').id,self.env.ref('stock.group_stock_user').id,
                self.env.ref('gt_warehouse_slotting_advisor.group_manager').id])]))
        self.rejects(lambda:rec.with_user(user).action_approve())
        self.rejects(lambda:self.env['gt.slotting.decision'].with_user(user).create(dict(
            recommendation_id=rec.id,decision='approve')))
        self.rejects(lambda:rec.audit_ids.with_user(user).read())
        for model in ('gt.slotting.audit','gt.slotting.commitment','gt.slotting.recommendation'):
            scoped=self.env[model].with_user(user)
            self.assertFalse(scoped.search([('company_id','=',self.company.id)]))
            self.assertEqual(scoped._read_group([('company_id','=',self.company.id)],[],['__count'])[0][0],0)
        rec.action_cancel('Close fixture commitment')
        self.product.tracking='lot'
        action=rec.plan_id.action_revision()
        blocked=rec.env['gt.slotting.plan'].browse(action['res_id']).recommendation_ids
        self.assertEqual(blocked.state,'blocked')
        self.rejects(blocked.action_approve)

    def test_P4_T103_real_inconsistent_completed_evidence(self):
        rec,picking=self.transfer()
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked=True
        picking.button_validate()
        self.assertEqual(rec.workflow_state,'completed')
        before=(self.qty(self.bin),self.qty(self.destination))
        # Deliberate test-only corruption simulates external/admin damage. No
        # quant changes, and public application writes remain prohibited.
        self.cr.execute('UPDATE stock_move SET product_uom_qty=198 WHERE id=%s',[picking.move_ids.id])
        self.env.invalidate_all()
        rec.action_reconcile()
        self.assertEqual(rec.workflow_state,'blocked')
        self.assertEqual(rec.validation_evidence['reasons'],['INCONSISTENT_STOCK_EVIDENCE'])
        self.assertEqual(before,(self.qty(self.bin),self.qty(self.destination)))

    def test_manager_wizard_revalidates_after_preview(self):
        rec=self.recommendation()
        rec.action_revalidate()
        wizard=self.env['gt.slotting.decision'].with_user(self.users['manager']).create(dict(
            recommendation_id=rec.id,decision='approve',reason='Reviewed current physical stock'))
        self.assertEqual(wizard.quantity,199)
        self.assertEqual(wizard.source_id,self.bin)
        self.assertEqual(wizard.destination_id,self.destination)
        self.assertEqual(wizard.net_benefit,rec.net_benefit)
        self.stock(qty=-1)
        self.rejects(wizard.action_apply)
        self.assertFalse(rec.commitment_id)
        self.stock(qty=1)
        wizard.action_apply()
        self.assertEqual(rec.workflow_state,'approved')
        self.assertEqual(rec.commitment_id.state,'active')
        count=self.env['mail.activity'].sudo().search_count([('res_model','=','gt.slotting.recommendation'),('res_id','=',rec.id)])
        rec.action_approve()
        self.assertEqual(count,self.env['mail.activity'].sudo().search_count([('res_model','=','gt.slotting.recommendation'),('res_id','=',rec.id)]))

    def test_P4_T127_archived_profile_context_cannot_bypass(self):
        run=self.setup_plan(alternatives=1)
        old=self.Product.search([('product_id','=',self.product.id)])
        old.write({'active':False,'length':3})
        small=self.physical_profile()
        rec=self.generate(run).recommendation_ids.with_user(self.users['manager'])
        self.assertEqual(rec.state,'recommended')
        original=deepcopy(rec.snapshot)
        small.write({'active':False})
        old.write({'active':True})
        hostile=rec.with_context(active_test=False,slotting_service=True)
        evidence=hostile._live_evidence()
        self.assertFalse(evidence['eligible'])
        self.assertIn('INVALID_PRODUCT_MEASUREMENTS',evidence['reasons'])
        self.rejects(hostile.action_approve)
        self.assertFalse(rec.commitment_id)
        self.assertEqual(rec.snapshot,original)
        revised=rec.env['gt.slotting.plan'].with_context(active_test=False)._generate(run,predecessor=rec.plan_id)
        self.assertEqual(revised.recommendation_ids.state,'blocked')

    def test_execution_audit_failure_rolls_back_physical_stock(self):
        rec,picking=self.transfer()
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked=True
        before=self.safety()['quants']
        audit_model=type(self.env['gt.slotting.audit'])
        emit=audit_model._emit
        def fail_completion(audit,record,event,*args,**kwargs):
            if event=='TRANSFER_COMPLETED':
                raise ValidationError('Injected final execution audit storage failure')
            return emit(audit,record,event,*args,**kwargs)
        with patch.object(audit_model,'_emit',fail_completion):
            self.rejects(picking.button_validate)
        self.assertEqual(before,self.safety()['quants'])
        self.assertEqual(picking.state,'assigned')
        self.assertEqual(rec.workflow_state,'in_progress')
        self.assertEqual(rec.commitment_id.state,'linked')
        self.assertFalse(rec.audit_ids.filtered(lambda a:a.event_type in ('TRANSFER_COMPLETED','COMMITMENT_FULFILLED')))
        picking.button_validate()
        self.assertEqual(rec.workflow_state,'completed')
        self.assertEqual(self.qty(self.bin),0)
        self.assertEqual(self.qty(self.destination),199)
