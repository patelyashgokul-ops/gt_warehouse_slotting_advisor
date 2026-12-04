"""Phase 4 genuine native stock integration; grouped logical acceptance scenarios."""
from copy import deepcopy
import json
import logging
import time
from unittest.mock import patch

from odoo import Command
from odoo.tests import tagged
from odoo.exceptions import AccessError, ValidationError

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
