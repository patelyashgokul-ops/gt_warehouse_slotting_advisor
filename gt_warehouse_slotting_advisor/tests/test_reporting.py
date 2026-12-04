"""Phase 5 ORM/native-stock integration; logical scenarios grouped by invariant."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
import logging
import time
from unittest.mock import patch

from odoo import Command, fields
from odoo.tests import tagged
from odoo.exceptions import AccessError, ValidationError

from .test_configuration import SlottingFixture
from .test_approval import TestApproval
from ..models.comparison import effort_metrics
from ..models.scheduling import occurrence_at

_logger=logging.getLogger(__name__)


@tagged('post_install','-at_install','slotting_phase5')
class TestReporting(SlottingFixture):
    def test_P6_undefined_financial_values_are_not_exported_as_zero(self):
        run=self.setup_plan(alternatives=1)
        plan=self.generate(run)
        rec=plan.recommendation_ids.filtered(lambda r:r.state=='recommended')[:1]
        self.assertFalse(rec.roi_defined)
        self.assertEqual(rec.export_data(['roi','payback'])['datas'],[['Not available',0.0]])
        self.assertEqual(rec.candidate_ids[:1].export_data(['roi'])['datas'],[['Not available']])
        run.policy_id.with_user(self.users['manager']).write({'hourly_labor_cost':0})
        revised=self.env['gt.slotting.plan'].browse(plan.action_revision()['res_id'])
        blocked=revised.recommendation_ids[:1]
        self.assertFalse(blocked.snapshot_metrics_known)
        self.assertEqual(blocked.export_data(['payback','labor_value','net_benefit'])['datas'],
                         [['Not available','Not available','Not available']])
    def test_P6_capacity_60_85_and_linked_obligation_once(self):
        run=self.setup_plan(alternatives=1)
        self.stock(qty=1)  # 199 remaining after the real historical pick -> full source 200.
        self.stock(location=self.destination,qty=1200)
        profiles=self.Location.search([('warehouse_id','=',self.warehouse.id)])
        profiles.filtered(lambda p:p.profile_type=='bin').write({'max_weight':10000})
        profiles.filtered(lambda p:p.profile_type=='rack').write({'max_weight':20000})
        self.pick(bins=[self.env.ref('stock.stock_location_suppliers')],quantities=[300],
            operation=self.warehouse.in_type_id,destination=self.destination,state='draft')
        rec=self.generate(run).recommendation_ids.filtered(lambda r:r.source_id==self.bin).with_user(self.users['manager'])
        self.assertEqual(rec.quantity,200);rec.action_approve()
        def snapshot():
            fresh=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
                company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,
                source_bin_ids=[Command.set(run.source_bin_ids.ids)],date_start=run.date_start,
                date_end=run.date_end,analysis_tz='UTC',working_days=1))
            self.execute(fresh)
            dest=fresh.occupancy_ids.filtered(lambda b:b.location_id==self.destination)
            self.assertAlmostEqual(dest.occupied_volume,1.2)
            self.assertAlmostEqual(dest.pending_volume,.3)
            self.assertAlmostEqual(dest.committed_volume,.2)
            self.assertAlmostEqual(dest.volume_utilization,60)
            self.assertAlmostEqual(dest.projected_utilization,85)
            return dest
        before=snapshot();rec.action_create_transfer();after=snapshot()
        self.assertAlmostEqual(before.projected_volume,after.projected_volume)
        _logger.info('P6_CAPACITY_60_85 %s',json.dumps(dict(physical=after.occupied_volume,
            pending=after.pending_volume,distinct_commitment=after.committed_volume,
            physical_utilization=after.volume_utilization,projected_utilization=after.projected_utilization,
            linked_transfer_counted_once=True)))

    request=TestApproval.request
    physical_profile=TestApproval.physical_profile
    storage=TestApproval.storage
    stock=TestApproval.stock
    pick=TestApproval.pick
    execute=TestApproval.execute
    setup_plan=TestApproval.setup_plan
    generate=TestApproval.generate
    safety=TestApproval.safety
    recommendation=TestApproval.recommendation
    approved=TestApproval.approved
    transfer=TestApproval.transfer
    qty=TestApproval.qty

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        for role in ('planner','manager'):
            cls.users[role].write({'group_ids':[Command.link(cls.env.ref('stock.group_stock_user').id)]})
        for user in cls.users.values():
            user.write({'group_ids':[Command.link(cls.env.ref('base.group_allow_export').id)]})
        cls.customer=cls.env.ref('stock.stock_location_customers')
        cls.product.write({'is_storable':True})

    def dashboard(self,**filters):
        return self.env['gt.slotting.dashboard'].with_user(self.users['viewer']).get_dashboard(dict(dict(company_id=self.company.id,warehouse_id=self.warehouse.id),**filters))

    def cards(self,data):
        return {k['key']:k['value'] for k in data['kpis']}

    def test_P5_T001_T007_T018_T020_dashboard_scope_and_empty(self):
        self.assertTrue(self.dashboard()['empty'])
        for role in ('unauthorized','operator'):
            self.rejects(lambda:self.env['gt.slotting.dashboard'].with_user(self.users[role]).get_dashboard())
        for values in [[],False,dict(company_id=0),dict(company_id=True),dict(company_id=self.other_company.id),dict(warehouse_id=self.warehouse_b.id),dict(warehouse_id=999999999),dict(run_id=-1),dict(plan_id='1'),dict(abc='x'),dict(date_start='bad'),dict(date_start='2026-12-03',date_end='2026-12-01')]:
            self.rejects(lambda:self.env['gt.slotting.dashboard'].with_user(self.users['viewer']).get_dashboard(values))
        draft=self.request()
        self.rejects(lambda:self.dashboard(run_id=draft.id))
        draft.action_cancel()
        self.assertTrue(self.dashboard()['empty'])

    def test_P5_T008_T012_T016_T017_T033_T043_distinct_and_finance(self):
        run=self.setup_plan()
        plan=self.generate(run)
        data=self.dashboard()
        self.assertEqual(data['run_id'],run.id)
        self.assertEqual(self.cards(data)['products'],1)
        self.assertEqual(self.cards(data)['events'],1)
        self.assertEqual(sum(a['product_share'] for a in data['abc']),100)
        self.assertEqual(sum(a['event_share'] for a in data['abc']),100)
        proposed=data['financial']['stages']['proposed']
        rec=plan.recommendation_ids.filtered(lambda r:r.state=='recommended')
        self.assertGreater(len(rec.candidate_ids),1)
        self.assertAlmostEqual(proposed['net_benefit'],sum(rec.mapped('net_benefit')))
        self.assertNotAlmostEqual(proposed['net_benefit'],sum(rec.candidate_ids.mapped('net_benefit')))
        self.assertIsNotNone(proposed['payback'])
        for card in data['kpis']:
            self.assertEqual(self.env[card['action']['res_model']].with_user(self.users['viewer']).search_count(card['action']['domain']), card['value'] if card['key']!='daily_events' else 1)
        revised=self.env['gt.slotting.plan'].browse(plan.action_revision()['res_id'])
        self.assertEqual(self.dashboard()['plan_id'],revised.id)
        self.assertEqual(self.dashboard()['financial']['stages']['proposed']['net_benefit'],proposed['net_benefit'])
        self.assertFalse(self.env['account.move'].search_count([]) if 'account.move' in self.env else False)
        _logger.info('P5_DASHBOARD_SAMPLE %s',json.dumps(data,default=str))

    def test_P5_T009_T012_multi_bin_abc_independent_shares(self):
        run=self.request()
        self.physical_profile();self.storage();self.stock(qty=200);self.stock(location=self.destination,qty=100)
        for n in range(4):self.pick(bins=[self.bin,self.destination],quantities=[1,1])
        p=self.env['product.product'].create({'name':'No history product','is_storable':True})
        self.stock(product=p,qty=1)
        self.execute(run)
        data=self.dashboard()
        self.assertEqual(self.cards(data)['products'],2)
        # One completed picking/product/source is one physical event: four picks
        # across each of two sources => eight, never repeated warehouse counts.
        self.assertEqual(self.cards(data)['events'],8)
        nohistory=next(a for a in data['abc'] if a['key']=='unclassified')
        self.assertEqual(nohistory['product_share'],50)
        self.assertEqual(nohistory['event_share'],0)
        _logger.info('P5_ABC_INDEPENDENT_SAMPLE %s',json.dumps(data['abc']))
        event_card=next(c for c in data['kpis'] if c['key']=='events')
        self.assertEqual(sum(self.env[event_card['action']['res_model']].with_user(self.users['viewer']).search(event_card['action']['domain']).mapped('events')),8)

    def test_P5_T021_T032_capacity_obligations_and_unknown(self):
        rec=self.approved()
        run=rec.plan_id.run_id
        values=dict(company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,
            source_bin_ids=[Command.set(run.source_bin_ids.ids)],date_start=run.date_start,date_end=run.date_end,
            analysis_tz='UTC',working_days=run.working_days)
        snapshot=self.env['gt.slotting.run'].with_user(self.users['planner']).create(values)
        self.execute(snapshot)
        dest=snapshot.occupancy_ids.filtered(lambda b:b.location_id==self.destination)
        self.assertAlmostEqual(dest.occupied_volume,0)
        self.assertAlmostEqual(dest.committed_volume,0.199)
        self.assertAlmostEqual(dest.projected_volume,0.199)
        self.assertAlmostEqual(dest.projected_utilization,9.95)
        rack=snapshot.rack_ids
        self.assertAlmostEqual(rack.additional_weight,0) # same-rack full-source relocation
        rec.action_create_transfer()
        self.pick(bins=[self.env.ref('stock.stock_location_suppliers')],quantities=[40],operation=self.warehouse.in_type_id,destination=self.destination,state='draft')
        linked=self.env['gt.slotting.run'].with_user(self.users['planner']).create(values)
        self.execute(linked)
        linked_dest=linked.occupancy_ids.filtered(lambda b:b.location_id==self.destination)
        self.assertAlmostEqual(linked_dest.pending_volume,.04)
        self.assertAlmostEqual(linked_dest.committed_volume,.199)
        self.assertAlmostEqual(linked_dest.projected_volume,.239)
        self.assertEqual(linked.rack_ids.projected_weight,rack.projected_weight+80)
        _logger.info('P5_CAPACITY_SAMPLE %s',json.dumps(dict(bin=dest.read()[0],rack=rack.read()[0]),default=str))

    def test_P5_T019_T029_T031_data_quality(self):
        run=self.request();self.storage();self.stock(qty=10)
        self.execute(run)
        self.assertTrue(run.exception_ids.filtered(lambda e:e.code=='MISSING_PRODUCT_WEIGHT'))
        self.assertFalse(self.dashboard()['capacity']['complete'])
        self.assertTrue(self.dashboard()['issues'])
        self.assertTrue(run.exception_ids.mapped('corrective_action'))
        rows=run.occupancy_ids.with_user(self.users['viewer']).export_data(['location_id/name','volume_utilization','complete'])['datas']
        self.assertTrue(any(row[1]=='Not available' for row in rows))

    def test_P5_T045_T064_independent_arithmetic(self):
        m=effort_metrics(100,120,4000,3000,1,1)
        self.assertEqual(m['baseline_seconds_per_pick'],40)
        self.assertEqual(m['followup_seconds_per_pick'],25)
        self.assertEqual(m['effort_per_pick_improvement'],37.5)
        self.assertEqual(m['daily_effort_improvement'],25)
        self.assertEqual(100*(40-25),1500)
        self.assertEqual(1500/60,25)
        worse=effort_metrics(100,100,2500,4000,1,1)
        self.assertLess(worse['effort_per_pick_improvement'],0)
        zero=effort_metrics(0,0,0,0,1,1)
        self.assertIsNone(zero['effort_per_pick_improvement'])
        self.assertIsNone(zero['daily_effort_improvement'])

    def completed_cohort(self):
        # Real native completion at a controlled historical clock, never a state write.
        rec,picking=self.transfer()
        picking.action_confirm();picking.action_assign();picking.move_ids.picked=True
        with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,1,12)):
            picking.button_validate()
        self.assertEqual(picking.state,'done')
        self.assertEqual(rec.workflow_state,'completed')
        self.assertEqual(rec.commitment_id.state,'fulfilled')
        self.assertEqual(self.qty(self.bin),0)
        self.assertEqual(self.qty(self.destination),199)
        self.pick(bins=[self.destination],quantities=[1],date='2026-12-02 12:00:00')
        baseline=rec.plan_id.run_id
        followup=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(company_id=self.company.id,
            warehouse_id=self.warehouse.id,policy_id=baseline.policy_id.id,source_bin_ids=[Command.set(baseline.source_bin_ids.ids)],
            date_start='2026-12-02',date_end='2026-12-03',analysis_tz='UTC',working_days=1))
        self.execute(followup)
        return rec,baseline,followup

    def test_P5_T015_T045_T064_full_stock_comparison_workflow(self):
        rec,baseline,followup=self.completed_cohort()
        model=self.env['gt.slotting.comparison'].with_user(self.users['planner'])
        comparison=model._generate(baseline,followup,rec)
        self.assertEqual(comparison.baseline_events,1)
        self.assertEqual(comparison.followup_events,1)
        self.assertEqual(comparison.baseline_seconds_per_pick,35)
        self.assertEqual(comparison.followup_seconds_per_pick,10)
        self.assertEqual(comparison.normalized_daily_seconds_saved,25)
        self.assertAlmostEqual(comparison.normalized_improvement,100*25/35)
        self.assertEqual(self.cards(self.dashboard(run_id=baseline.id))['completed'],1)
        old=deepcopy(comparison.snapshot)
        self.Location.search([('location_id','=',self.destination.id)]).write({'access_seconds':12})
        self.assertEqual(comparison.snapshot,old)
        self.rejects(lambda:comparison.write({'normalized_improvement':100}))
        self.rejects(comparison.unlink)
        self.rejects(lambda:model.create({}))
        self.rejects(lambda:model._prepare(followup,baseline,rec))
        self.rejects(lambda:model._prepare(baseline,followup,self.env['gt.slotting.recommendation']))
        self.rejects(lambda:model.with_user(self.users['viewer'])._generate(baseline,followup,rec))
        _logger.info('P5_END_TO_END_COMPARISON %s',json.dumps(dict(comparison=comparison.read()[0],source=self.qty(self.bin),destination=self.qty(self.destination),transfer=picking_data(rec.picking_id)),default=str))

    def enable_schedule(self):
        policy=self.policy(picking_type_ids=[Command.set([self.warehouse.out_type_id.id])],lookback_days=30,analysis_working_days=20)
        self.physical_profile();self.storage();self.stock(qty=100);self.pick(quantities=[1])
        with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,1)):
            policy.write(dict(execution_user_id=self.users['planner'].id,schedule_source_ids=[Command.set([self.bin.id,self.destination.id])],
                schedule_generate_plan=True,scheduled_analysis=True,notify_manager=True))
        return policy

    def test_P5_T065_T072_schedule_defaults_and_calendar(self):
        self.assertFalse(self.env.ref('gt_warehouse_slotting_advisor.cron_slotting_analysis').active)
        self.assertFalse(self.policy().scheduled_analysis)
        now=datetime(2026,12,4,3)
        self.assertEqual(occurrence_at(now,'UTC','daily',2),datetime(2026,12,4,2))
        self.assertEqual(occurrence_at(now,'Asia/Kolkata','daily',2),datetime(2026,12,3,20,30))
        self.assertEqual(occurrence_at(now,'UTC','weekly',2,weekday=0),datetime(2026,11,30,2))
        self.assertEqual(occurrence_at(datetime(2027,2,28,4),'UTC','monthly',2,monthday=31),datetime(2027,2,28,2))
        self.assertEqual(occurrence_at(datetime(2027,2,28,4),'UTC','monthly',2,monthday=31,future=True),datetime(2027,3,31,2))
        self.assertEqual(occurrence_at(datetime(2026,11,1,8),'America/New_York','daily',1),datetime(2026,11,1,6))
        self.assertEqual(occurrence_at(datetime(2026,11,1,5,30),'America/New_York','daily',1,future=True),datetime(2026,11,1,6))
        self.assertEqual(occurrence_at(datetime(2026,3,8,8),'America/New_York','daily',2),datetime(2026,3,8,7))

    def test_P5_T068_T088_scheduler_idempotent_no_stock_effects(self):
        policy=self.enable_schedule()
        before=self.safety()
        start=time.monotonic()
        job=policy._scheduled_occurrence(datetime(2026,12,4,3))
        duration=time.monotonic()-start
        self.assertEqual(job.state,'completed',job.failure_summary)
        self.assertEqual(job.run_id.state,'completed')
        self.assertTrue(job.plan_id)
        self.assertEqual(job.run_id.requested_by,self.users['planner'])
        self.assertEqual(job,policy._scheduled_occurrence(datetime(2026,12,4,3)))
        self.assertEqual(before,self.safety())
        self.assertFalse(job.plan_id.recommendation_ids.filtered(lambda r:r.approved_at or r.commitment_id or r.picking_id))
        self.assertEqual(self.env['gt.slotting.schedule.execution'].search_count([('policy_id','=',policy.id)]),1)
        self.rejects(lambda:policy.with_user(self.users['planner']).write({'schedule_hour':3}))
        self.rejects(lambda:job.with_user(self.users['manager']).write({'state':'completed'}))
        self.rejects(lambda:job.with_user(self.users['manager']).unlink())
        _logger.info('P5_SCHEDULER_SAMPLE %s',json.dumps(dict(execution=job.read()[0],seconds=duration,no_stock_effects=before==self.safety()),default=str))

    def test_P5_T076_T083_failure_and_safe_plan_retry(self):
        policy=self.enable_schedule()
        model=type(self.env['gt.slotting.plan'])
        with patch.object(model,'_generate',side_effect=ValidationError('Injected optional planning failure')):
            job=policy._scheduled_occurrence(datetime(2026,12,4,3))
        self.assertEqual(job.state,'plan_failed')
        run=job.run_id
        self.assertEqual(run.state,'completed')
        retry=policy._scheduled_occurrence(datetime(2026,12,4,3))
        self.assertEqual(retry.run_id,run)
        self.assertEqual(retry.state,'completed')
        policy.write({'schedule_hour':1})
        self.users['planner'].write({'slotting_warehouse_ids':[Command.clear()]})
        # A new due occurrence at an earlier hour is a different job, with invalid
        # execution permissions; no stock privileges are elevated to make it pass.
        failure=policy._scheduled_occurrence(datetime(2026,12,4,4))
        self.assertEqual(failure.state,'failed')
        self.assertEqual(job.run_id,run)
        self.assertEqual(run.state,'completed')
        self.assertTrue(failure.failure_summary)

    def test_P5_T089_T098_optional_authorized_activities(self):
        rec=self.recommendation()
        policy=rec.plan_id.run_id.policy_id
        self.assertFalse(rec.activity_ids)
        policy.write({'notify_manager':True})
        rec._review_activity('Slotting recommendation awaits approval')
        rec._review_activity('Slotting recommendation awaits approval')
        self.assertEqual(len(rec.plan_id.activity_ids),1)
        rec.action_defer('Review stock',fields.Date.today()+timedelta(days=2))
        self.assertEqual(rec.activity_ids.date_deadline,fields.Date.today()+timedelta(days=2))
        self.assertEqual(rec.activity_ids.user_id,self.users['manager'])
        self.assertNotIn(str(policy.hourly_labor_cost),rec.activity_ids.summary)
        rec.activity_ids.sudo().unlink()
        self.assertEqual(rec.workflow_state,'deferred')
        self.rejects(lambda:rec.with_user(self.users['operator']).export_data(['hourly_labor_cost','net_benefit']))
        self.users['manager'].active = False
        rec._review_activity('Slotting relocation requires review')
        self.assertFalse(rec.activity_ids)

    def test_P5_T047_T100_T109_report_edges_and_unknown_duration_export(self):
        rec, baseline, followup = self.completed_cohort()
        policy = self.policy(warehouse_id=self.warehouse2.id,
            picking_type_ids=[Command.set([self.warehouse2.out_type_id.id])])
        other = self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(
            company_id=self.company.id, warehouse_id=self.warehouse2.id, policy_id=policy.id,
            source_bin_ids=[Command.set([self.warehouse2.lot_stock_id.id])],
            date_start='2026-12-02', date_end='2026-12-03', working_days=1, analysis_tz='UTC'))
        self.execute(other)
        comparison = self.env['gt.slotting.comparison'].with_user(self.users['planner'])
        self.rejects(lambda: comparison._prepare(baseline, other, rec))
        wizard = self.env['gt.slotting.comparison.wizard'].with_user(self.users['planner']).create(dict(
            warehouse_id=self.warehouse.id, baseline_id=baseline.id, followup_id=followup.id,
            recommendation_ids=[Command.set(rec.ids)]))
        self.rejects(lambda: wizard.with_user(self.users['viewer']).action_generate())
        for model in ('gt.slotting.product.summary', 'gt.slotting.velocity.line'):
            self.assertTrue(self.env[model].with_user(self.users['viewer']).get_views(
                [(False, 'graph'), (False, 'pivot')], {}))
        pending = self.generate(followup).recommendation_ids[:1]
        values = pending.with_user(self.users['manager']).export_data(
            ['name', 'approval_to_transfer_hours', 'transfer_to_completion_hours', 'approval_to_completion_hours'])['datas']
        self.assertEqual(values, [[pending.name, 'Not available', 'Not available', 'Not available']])
        self.assertEqual(pending.with_user(self.users['viewer']).export_data(['name'])['datas'], [[pending.name]])

    def test_P5_T089_T091_T094_actual_capacity_summary_activity(self):
        run = self.request()
        run.policy_id.with_user(self.users['manager']).write({'notify_manager': True})
        self.physical_profile()
        self.storage()
        self.stock(qty=3000)
        self.execute(run)
        alerts = run.exception_ids.filtered(lambda e: e.code in ('BIN_OVER_CAPACITY', 'RACK_OVER_CAPACITY'))
        self.assertTrue(alerts)
        self.assertEqual(len(run.activity_ids), 1)
        self.assertIn('%s capacity exceptions' % len(alerts), run.activity_ids.summary)
        self.assertEqual(run.activity_ids.user_id, self.users['manager'])
        self.rejects(run.action_run)
        self.assertEqual(len(run.activity_ids), 1)
        run.activity_ids.action_feedback(feedback='Reviewed; configuration requires attention')
        self.assertTrue(alerts.exists())
        self.assertTrue(self.dashboard()['issues'])

    def test_P5_T093_T098_stale_activity_cannot_restore_approval(self):
        rec = self.approved()
        rec.plan_id.run_id.policy_id.with_user(self.users['manager']).write({'notify_manager': True})
        self.stock(qty=-1)
        rec.action_revalidate()
        self.assertEqual(rec.workflow_state, 'stale')
        self.assertEqual(len(rec.activity_ids), 1)
        self.assertEqual(rec.activity_ids.user_id, self.users['manager'])
        rec.activity_ids.action_feedback(feedback='Acknowledged')
        self.assertEqual(rec.workflow_state, 'stale')
        self.rejects(rec.action_create_transfer)

    def test_P5_T099_T114_views_exports_and_scope_revocation(self):
        rec=self.recommendation()
        for role in ('viewer','planner','manager'):
            data=rec.with_user(self.users[role]).export_data(['name','product_id/name','net_benefit'])['datas']
            self.assertEqual(len(data),1)
            self.assertEqual(data[0][0],rec.name)
        self.rejects(lambda:rec.with_user(self.users['operator']).export_data(['name','net_benefit']))
        self.users['viewer'].write({'slotting_warehouse_ids':[Command.clear()]})
        self.rejects(lambda:rec.with_user(self.users['viewer']).export_data(['name','net_benefit']))
        self.rejects(lambda:self.dashboard())
        for model in ('gt.slotting.product.summary','gt.slotting.velocity.line','gt.slotting.occupancy.line','gt.slotting.rack.line','gt.slotting.recommendation','gt.slotting.comparison','gt.slotting.schedule.execution'):
            views=self.env[model].with_user(self.users['manager']).get_views([(False,'list'),(False,'form'),(False,'search')],{})
            self.assertTrue(views)
        fields_info=self.env['gt.slotting.recommendation'].fields_get()
        for name in ['payback','roi']:
            self.assertFalse(fields_info[name].get('aggregator'))
        self.assertTrue(self.env['stock.picking'].with_user(self.users['operator']).get_views([(False,'list')],{}))

    def test_P5_T006_T007_failed_run_never_default_and_unauthorized_ids(self):
        run=self.setup_plan(alternatives=1)
        model=type(self.env['gt.slotting.measurement'])
        failed=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(company_id=self.company.id,
            warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,source_bin_ids=[Command.set(run.source_bin_ids.ids)],
            date_start=run.date_start,date_end=run.date_end,working_days=1,analysis_tz='UTC'))
        with patch.object(model,'_measure',side_effect=ValidationError('Deliberate measurement failure')):
            failed.action_run()
        self.assertEqual(failed.state,'failed')
        self.assertEqual(self.dashboard()['run_id'],run.id)
        self.rejects(lambda:self.dashboard(run_id=failed.id))
        plan=self.generate(run)
        self.rejects(lambda:self.dashboard(warehouse_id=self.warehouse2.id,plan_id=plan.id))

    def test_P5_T030_T031_weighted_capacity_and_warning_evidence(self):
        run=self.request()
        self.physical_profile(volume=.01,weight=1,length=.3,width=.3,height=.3)
        rack=self.storage(limit=500)
        a=self.Location.search([('location_id','=',self.bin.id)])
        b=self.Location.search([('location_id','=',self.destination.id)])
        a.write(dict(volume=1,length=1,width=1,height=1))
        b.write(dict(volume=9,length=3,width=3,height=1))
        self.stock(qty=90);self.stock(location=self.destination,qty=450)
        self.execute(run)
        data=self.dashboard()
        self.assertAlmostEqual(data['capacity']['volume_utilization'],54)
        self.assertAlmostEqual(run.occupancy_ids.filtered(lambda b:b.location_id==self.bin).volume_utilization,90)
        self.assertAlmostEqual(run.occupancy_ids.filtered(lambda b:b.location_id==self.destination).volume_utilization,50)
        self.assertEqual(run.rack_ids.readiness,'over')
        self.assertTrue(run.exception_ids.filtered(lambda e:e.code=='RACK_OVER_CAPACITY'))
        self.assertEqual(run.rack_ids.occupied_weight,540)
        self.assertEqual(self.cards(data)['gt.slotting.rack.lineover'],1)
        _logger.info('P5_WEIGHTED_RACK_WARNING %s',json.dumps(dict(capacity=data['capacity'],rack=run.rack_ids.read()[0]),default=str))
        self.pick(bins=[self.env.ref('stock.stock_location_suppliers')],quantities=[11],operation=self.warehouse.in_type_id,destination=self.bin)
        over=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(company_id=self.company.id,
            warehouse_id=self.warehouse.id,policy_id=run.policy_id.id,source_bin_ids=[Command.set(run.source_bin_ids.ids)],
            date_start=run.date_start,date_end=run.date_end,working_days=run.working_days,analysis_tz='UTC'))
        self.execute(over)
        self.assertEqual(self.cards(self.dashboard(run_id=over.id))['gt.slotting.occupancy.lineover'],1)

    def test_P5_T046_T048_T052_T061_T062_incomparable_actual_runs(self):
        rec,baseline,followup=self.completed_cohort()
        comparison=self.env['gt.slotting.comparison'].with_user(self.users['planner'])
        self.rejects(lambda:comparison._prepare(followup,baseline,rec))
        policy=baseline.policy_id.with_user(self.users['manager'])
        policy.write({'picking_type_ids':[Command.set([self.warehouse.int_type_id.id])]})
        incompatible=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(company_id=self.company.id,
            warehouse_id=self.warehouse.id,policy_id=policy.id,source_bin_ids=[Command.set(baseline.source_bin_ids.ids)],
            date_start=followup.date_start,date_end=followup.date_end,working_days=1,analysis_tz='UTC'))
        self.execute(incompatible)
        self.rejects(lambda:comparison._prepare(baseline,incompatible,rec))
        policy.write({'picking_type_ids':[Command.set([self.warehouse.out_type_id.id])]})
        self.Location.search([('location_id','=',self.destination.id)]).write({'access_seconds':12})
        changed=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(company_id=self.company.id,
            warehouse_id=self.warehouse.id,policy_id=policy.id,source_bin_ids=[Command.set(baseline.source_bin_ids.ids)],
            date_start=followup.date_start,date_end=followup.date_end,working_days=1,analysis_tz='UTC'))
        self.execute(changed)
        self.rejects(lambda:comparison._prepare(baseline,changed,rec))

    def test_P5_T102_T108_cross_company_export_and_print(self):
        own=self.request();self.execute(own)
        user=self.env['res.users'].create(dict(name='Company B report manager',login='p5_company_b_manager',
            company_id=self.other_company.id,company_ids=[Command.set([self.other_company.id])],
            slotting_warehouse_ids=[Command.set([self.warehouse_b.id])],group_ids=[Command.set([
                self.env.ref('base.group_user').id,self.env.ref('stock.group_stock_user').id,
                self.env.ref('gt_warehouse_slotting_advisor.group_manager').id])]))
        other=self.env(user=user.id,context={'allowed_company_ids':[self.other_company.id]},su=False)
        policy=other['gt.slotting.policy'].create(dict(name='Restricted Company B',company_id=self.other_company.id,
            warehouse_id=self.warehouse_b.id,manager_id=user.id,picking_type_ids=[Command.set([self.warehouse_b.out_type_id.id])]))
        run=other['gt.slotting.run'].create(dict(company_id=self.other_company.id,warehouse_id=self.warehouse_b.id,
            policy_id=policy.id,source_bin_ids=[Command.set([self.warehouse_b.lot_stock_id.id])],date_start='2026-11-01',date_end='2026-11-30',working_days=20,analysis_tz='UTC'))
        run.action_run();self.assertEqual(run.state,'completed')
        viewer=self.users['viewer']
        self.assertEqual(own.with_user(viewer).export_data(['name'])['datas'],[[own.name]])
        self.rejects(lambda:run.with_user(viewer).export_data(['name','configuration']))
        report=self.env['report.gt_warehouse_slotting_advisor.warehouse_summary'].with_user(viewer)
        self.assertEqual(report._get_report_values([own.id])['doc_ids'],[own.id])
        self.rejects(lambda:report._get_report_values([run.id]))
        self.rejects(lambda:self.env['gt.slotting.comparison'].with_user(self.users['planner'])._prepare(own,run,self.env['gt.slotting.recommendation']))
        self.rejects(lambda:report.with_user(self.users['operator'])._get_report_values([own.id]))
        html=self.env['ir.actions.report'].with_user(viewer)._render_qweb_html('gt_warehouse_slotting_advisor.warehouse_summary',[own.id])[0]
        self.assertIn(b'Estimated Warehouse Improvement Summary',html)
        self.assertIn(b'One summary per distinct product variant',html)
        _logger.info('P5_EXPORT_SECURITY authorized=%s denied_company=%s printable_bytes=%s',own.id,run.company_id.id,len(html))

    def test_P5_T013_T015_T033_T044_lifecycle_financial_partition(self):
        run=self.setup_plan(alternatives=1)
        run.policy_id.with_user(self.users['manager']).write(dict(hourly_labor_cost=1000,relocation_minutes=6,additional_expense=1,minimum_benefit=.01))
        plan=self.generate(run)
        rec=plan.recommendation_ids.filtered(lambda r:r.state=='recommended').with_user(self.users['manager'])
        self.assertEqual(len(rec),1)
        data=self.dashboard()
        financial=data['financial']['stages']['proposed']
        self.assertAlmostEqual(financial['labor_value'],180.56)
        self.assertAlmostEqual(financial['relocation_cost'],101)
        self.assertAlmostEqual(financial['net_benefit'],79.56)
        self.assertAlmostEqual(financial['projected_hours'],26*25/3600)
        self.assertAlmostEqual(financial['payback'],101/(25/3600*1000))
        rec.action_approve()
        data=self.dashboard()
        self.assertEqual(self.cards(data)['completed'],0)
        self.assertEqual(data['financial']['stages']['proposed']['net_benefit'],0)
        self.assertEqual(data['financial']['stages']['approved']['net_benefit'],79.56)
        rec.action_create_transfer()
        p=rec.picking_id
        p.action_confirm();p.action_assign();p.move_ids.picked=True;p.button_validate()
        data=self.dashboard()
        self.assertEqual(data['financial']['stages']['approved']['net_benefit'],0)
        self.assertEqual(data['financial']['stages']['completed']['net_benefit'],79.56)
        self.assertEqual(self.cards(data)['completed'],1)
        self.assertEqual(rec.actual_quantity,rec.quantity)

    def test_P5_T067_T076_T079_T083_disabled_failure_and_rollback(self):
        policy=self.enable_schedule()
        before=self.safety()
        now=datetime(2026,12,4,3)
        with self.cr.savepoint() as sp:
            job=policy._scheduled_occurrence(now)
            self.assertEqual(job.state,'completed')
            self.assertEqual(job.skipped_occurrences,3)
            sp.rollback()
        self.env.invalidate_all()
        self.assertFalse(self.env['gt.slotting.schedule.execution'].search([('policy_id','=',policy.id)]))
        success=policy._scheduled_occurrence(now)
        self.assertEqual(success.state,'completed')
        policy.write({'schedule_hour':1})
        model=type(self.env['gt.slotting.measurement'])
        with patch.object(model,'_measure',side_effect=ValidationError('Deliberate scheduled measurement failure')):
            failed=policy._scheduled_occurrence(now)
        self.assertEqual(failed.state,'failed')
        self.assertEqual(failed.run_id.state,'failed')
        self.assertEqual(success.run_id.state,'completed')
        self.assertEqual(before,self.safety())
        policy.write({'scheduled_analysis':False})
        self.assertFalse(policy._scheduled_occurrence(now))
        self.rejects(lambda:policy.with_user(self.users['planner']).with_context(internal=True,sudo=True).write({'scheduled_analysis':True}))

    def test_P5_T080_T082_T095_T097_revoked_recipient_and_execution_permissions(self):
        policy=self.enable_schedule()
        self.users['planner'].write({'group_ids':[Command.unlink(self.env.ref('stock.group_stock_user').id)]})
        job=policy._scheduled_occurrence(datetime(2026,12,4,3))
        self.assertEqual(job.state,'failed')
        self.assertFalse(job.run_id)
        self.assertEqual(job.activity_ids.user_id,self.users['manager'])
        self.assertFalse(job.activity_ids.filtered(lambda a:'labor' in (a.summary or '').lower()))
        self.users['manager'].write({'slotting_warehouse_ids':[Command.clear()]})
        policy.sudo()._notify_schedule(job)
        self.assertFalse(job.activity_ids)
        self.rejects(lambda:job.with_user(self.users['operator']).export_data(['failure_summary','run_id/configuration']))

    def test_P5_T049_T050_T052_T058_T061_clean_window_and_cohort_rejections(self):
        rec,baseline,followup=self.completed_cohort()
        comparison=self.env['gt.slotting.comparison'].with_user(self.users['planner'])
        def after(start,end,source_ids=None):
            run=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(company_id=self.company.id,
                warehouse_id=self.warehouse.id,policy_id=baseline.policy_id.id,
                source_bin_ids=[Command.set(source_ids or baseline.source_bin_ids.ids)],date_start=start,date_end=end,working_days=1,analysis_tz='UTC'))
            self.execute(run)
            return run
        during=after('2026-12-01','2026-12-03')
        self.rejects(lambda:comparison._prepare(baseline,during,rec))
        zero=after('2026-12-03','2026-12-03')
        self.rejects(lambda:comparison._prepare(baseline,zero,rec))
        changed_scope=after('2026-12-02','2026-12-03',[self.destination.id])
        self.rejects(lambda:comparison._prepare(baseline,changed_scope,rec))
        unfinished=self.generate(followup).recommendation_ids[:1]
        self.rejects(lambda:comparison._prepare(baseline,followup,unfinished))
        self.rejects(lambda:comparison._prepare(baseline,followup,rec|unfinished))

    def test_P5_T038_T043_weighted_portfolio_not_individual_payback(self):
        original=self.setup_plan(alternatives=2)
        self.Location.search([('warehouse_id','=',self.warehouse.id),('profile_type','=','bin')]).write({'mixing_policy':'mixed'})
        second=self.env['product.product'].create({'name':'Portfolio product two','is_storable':True})
        self.physical_profile(product=second);self.stock(product=second,qty=20)
        self.pick(product=second,quantities=[1]);self.pick(product=second,quantities=[1])
        original.policy_id.with_user(self.users['manager']).write(dict(hourly_labor_cost=100,relocation_minutes=6,additional_expense=1,minimum_benefit=.01))
        run=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(company_id=self.company.id,
            warehouse_id=self.warehouse.id,policy_id=original.policy_id.id,source_bin_ids=[Command.set(original.source_bin_ids.ids)],
            date_start=original.date_start,date_end=original.date_end,working_days=1,analysis_tz='UTC'))
        self.execute(run)
        plan=self.generate(run)
        recs=plan.recommendation_ids.filtered(lambda r:r.state=='recommended')
        self.assertEqual(len(recs),2)
        portfolio=self.dashboard(run_id=run.id)['financial']['stages']['proposed']
        self.assertAlmostEqual(portfolio['relocation_cost'],22)
        self.assertAlmostEqual(portfolio['payback'],22/(3*25/3600*100))
        self.assertNotAlmostEqual(portfolio['payback'],sum(recs.mapped('payback')))
        self.assertNotAlmostEqual(portfolio['payback'],sum(recs.mapped('payback'))/2)
        _logger.info('P5_PORTFOLIO_SAMPLE %s',json.dumps(portfolio,default=str))

    def test_P5_T041_T042_period_partition_and_context_security(self):
        plan=self.generate(self.setup_plan(alternatives=1))
        old=deepcopy(plan.snapshot)
        plan.run_id.policy_id.with_user(self.users['manager']).write({'projection_working_days':90})
        revision=self.env['gt.slotting.plan'].browse(plan.action_revision()['res_id'])
        data=self.dashboard()
        self.assertEqual(data['plan_id'],revision.id)
        self.assertEqual(data['projection_days'],90)
        self.assertEqual(plan.snapshot,old)
        self.assertEqual(plan.snapshot['policy']['projection_working_days'],26)
        self.assertEqual(data['financial']['stages']['proposed']['net_benefit'],revision.net_benefit)
        for f in [dict(company_id=[self.company.id,self.other_company.id]),dict(plan_id=[plan.id,revision.id])]:
            self.rejects(lambda:self.env['gt.slotting.dashboard'].with_user(self.users['viewer']).get_dashboard(f))
        for role in ('operator','unauthorized'):
            self.rejects(lambda:self.env['gt.slotting.dashboard'].with_user(self.users[role]).with_context(sudo=True,slotting_service=True).get_dashboard())
        self.assertFalse(self.env['gt.slotting.recommendation'].fields_get()['labor_value'].get('aggregator'))

    def test_P5_T081_two_company_native_scheduler_isolation(self):
        policy=self.enable_schedule()
        user=self.env['res.users'].create(dict(name='Scheduled Company B manager',login='p5_schedule_company_b',
            company_id=self.other_company.id,company_ids=[Command.set([self.other_company.id])],
            slotting_warehouse_ids=[Command.set([self.warehouse_b.id])],group_ids=[Command.set([
                self.env.ref('base.group_user').id,self.env.ref('stock.group_stock_user').id,
                self.env.ref('gt_warehouse_slotting_advisor.group_manager').id])]))
        other=self.env(user=user.id,context={'allowed_company_ids':[self.other_company.id]},su=False)
        with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,1)):
            policy_b=other['gt.slotting.policy'].create(dict(name='Company B schedule',company_id=self.other_company.id,
                warehouse_id=self.warehouse_b.id,manager_id=user.id,execution_user_id=user.id,
                picking_type_ids=[Command.set([self.warehouse_b.out_type_id.id])],schedule_source_ids=[Command.set([self.warehouse_b.lot_stock_id.id])],scheduled_analysis=True))
        before=self.safety()
        with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,4,3)):
            self.env['gt.slotting.policy']._cron_analyze()
        jobs=self.env['gt.slotting.schedule.execution'].search([('policy_id','in',[policy.id,policy_b.id])])
        self.assertEqual(len(jobs),2)
        self.assertTrue(all(j.state=='completed' for j in jobs))
        for j in jobs:
            self.assertEqual(j.company_id,j.run_id.company_id)
            self.assertEqual(j.warehouse_id,j.run_id.warehouse_id)
            self.assertEqual(j.run_id.requested_by,j.policy_id.execution_user_id)
        self.assertEqual(before,self.safety())
        self.rejects(lambda:jobs.filtered(lambda j:j.company_id==self.other_company).with_user(self.users['viewer']).export_data(['run_id/name']))

    def test_P5_T013_T014_T020_stale_and_blocked_workflow_cards(self):
        rec=self.recommendation()
        rec.action_defer('Review next working day',fields.Date.today()+timedelta(days=1))
        self.assertEqual(self.cards(self.dashboard())['deferred'],1)
        rec.action_approve()
        self.assertEqual(self.cards(self.dashboard())['approved'],1)
        self.pick(quantities=[1])
        rec.action_revalidate()
        self.assertEqual(rec.workflow_state,'stale')
        self.assertEqual(self.cards(self.dashboard())['stale'],1)
        self.assertTrue(rec.commitment_id)
        rec.plan_id.action_revision()
        current=self.cards(self.dashboard())
        self.assertGreater(current['blocked_calculation'],0)
        self.assertEqual(current['pending'],0)

    def test_P5_T053_T058_fixed_product_mix_real_native_cohort(self):
        initial=self.setup_plan(alternatives=2)
        source=self.Location.search([('location_id','=',self.bin.id)])
        source.write({'mixing_policy':'mixed'})
        second=self.env['product.product'].create(dict(name='Comparison cohort second SKU',is_storable=True))
        self.physical_profile(product=second);self.stock(product=second,qty=20)
        self.pick(product=second,quantities=[1]);self.pick(product=second,quantities=[1])
        initial.policy_id.with_user(self.users['manager']).write({'minimum_benefit':.01})
        bins=self.Location.search([('warehouse_id','=',self.warehouse.id),('profile_type','=','bin')]).location_id
        values=dict(company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=initial.policy_id.id,
            source_bin_ids=[Command.set(bins.ids)],date_start='2026-11-01',date_end='2026-11-30',working_days=1,analysis_tz='UTC')
        baseline=self.env['gt.slotting.run'].with_user(self.users['planner']).create(values);self.execute(baseline)
        recs=self.generate(baseline).recommendation_ids.filtered(lambda r:r.state=='recommended').with_user(self.users['manager'])
        self.assertEqual(len(recs),2)
        for rec in recs:
            rec.action_approve();rec.action_create_transfer()
            p=rec.picking_id;p.action_confirm();p.action_assign();p.move_ids.picked=True
            with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,1,12)):
                p.button_validate()
        primary=recs.filtered(lambda r:r.product_id==self.product)
        secondary=recs.filtered(lambda r:r.product_id==second)
        self.assertEqual(primary.destination_access_seconds,15)
        self.assertEqual(secondary.destination_access_seconds,10)
        for _ in range(3):self.pick(bins=[primary.destination_id],quantities=[1],date='2026-12-02 12:00:00')
        self.pick(product=second,bins=[secondary.destination_id],quantities=[1],date='2026-12-02 12:00:00')
        followup=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(values,date_start='2026-12-02',date_end='2026-12-03'))
        self.execute(followup)
        result=self.env['gt.slotting.comparison'].with_user(self.users['planner'])._generate(baseline,followup,recs)
        self.assertEqual(result.baseline_events,3);self.assertEqual(result.followup_events,4)
        self.assertAlmostEqual(result.baseline_daily_seconds,105)
        self.assertAlmostEqual(result.followup_daily_seconds,55)
        self.assertAlmostEqual(result.normalized_daily_seconds_saved,70)
        self.assertAlmostEqual(result.normalized_improvement,100*70/105)
        self.assertAlmostEqual(result.daily_effort_improvement,100*50/105)
        _logger.info('P5_FIXED_COHORT_SAMPLE %s',json.dumps(result.read()[0],default=str))

    def test_P5_T059_actual_deterioration_is_retained(self):
        initial=self.setup_plan(alternatives=1)
        self.stock(location=self.destination,qty=20)
        for _ in range(3):self.pick(bins=[self.destination],quantities=[1])
        values=dict(company_id=self.company.id,warehouse_id=self.warehouse.id,policy_id=initial.policy_id.id,
            source_bin_ids=[Command.set(initial.source_bin_ids.ids)],date_start='2026-11-01',date_end='2026-11-30',working_days=1,analysis_tz='UTC')
        baseline=self.env['gt.slotting.run'].with_user(self.users['planner']).create(values);self.execute(baseline)
        rec=self.generate(baseline).recommendation_ids.filtered(lambda r:r.state=='recommended').with_user(self.users['manager'])
        self.assertEqual(len(rec),1)
        rec.action_approve();rec.action_create_transfer()
        p=rec.picking_id;p.action_confirm();p.action_assign();p.move_ids.picked=True
        with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,1,12)):p.button_validate()
        self.pick(bins=[self.env.ref('stock.stock_location_suppliers')],quantities=[5],operation=self.warehouse.in_type_id,destination=self.bin,date='2026-12-02 09:00:00')
        self.pick(quantities=[1],date='2026-12-02 12:00:00')
        followup=self.env['gt.slotting.run'].with_user(self.users['planner']).create(dict(values,date_start='2026-12-02',date_end='2026-12-03'))
        self.execute(followup)
        result=self.env['gt.slotting.comparison'].with_user(self.users['planner'])._generate(baseline,followup,rec)
        self.assertAlmostEqual(result.baseline_seconds_per_pick,16.25)
        self.assertEqual(result.followup_seconds_per_pick,35)
        self.assertAlmostEqual(result.normalized_daily_seconds_saved,-75)
        self.assertLess(result.normalized_improvement,0)
        self.assertGreater(result.daily_effort_improvement,0)

    def test_historical_category_filter_survives_live_category_removal(self):
        original=self.env['product.category'].create({'name':'Captured historic category'})
        self.product.categ_id=original
        run=self.setup_plan(alternatives=1)
        self.assertEqual(self.cards(self.dashboard(category_id=original.id))['products'],1)
        current=self.env['product.category'].create({'name':'Current category'})
        self.product.categ_id=current
        original_id=original.id
        original.unlink()
        data=self.dashboard(category_id=original_id)
        self.assertEqual(self.cards(data)['products'],1)
        self.assertEqual(data['categories'][0]['name'],'Captured historic category')
        self.assertEqual(data['run_id'],run.id)
        self.rejects(lambda:self.dashboard(category_id=current.id))

    def test_complete_26_step_business_workflow(self):
        rec, baseline, followup = self.completed_cohort()
        comparison = self.env['gt.slotting.comparison'].with_user(self.users['planner'])._generate(
            baseline, followup, rec)
        self.assertEqual(self.cards(self.dashboard(run_id=baseline.id))['completed'], 1)
        policy = baseline.policy_id.with_user(self.users['manager'])
        with patch.object(fields.Datetime, 'now', return_value=datetime(2026, 12, 1)):
            policy.write(dict(scheduled_analysis=True, execution_user_id=self.users['planner'].id,
                schedule_source_ids=[Command.set(baseline.source_bin_ids.ids)], schedule_generate_plan=True,
                lookback_days=30, analysis_working_days=20, notify_manager=True))
        before = self.safety()
        run_count = self.env['gt.slotting.run'].search_count([('warehouse_id', '=', self.warehouse.id)])
        plan_count = self.env['gt.slotting.plan'].search_count([('warehouse_id', '=', self.warehouse.id)])
        job = policy._scheduled_occurrence(datetime(2026, 12, 4, 3))
        self.assertEqual(job.state, 'completed', job.failure_summary)
        self.assertEqual(job.run_id.state, 'completed')
        self.assertTrue(job.plan_id)
        self.assertEqual(job, policy._scheduled_occurrence(datetime(2026, 12, 4, 3)))
        self.assertEqual(self.env['gt.slotting.run'].search_count([('warehouse_id', '=', self.warehouse.id)]), run_count + 1)
        self.assertEqual(self.env['gt.slotting.plan'].search_count([('warehouse_id', '=', self.warehouse.id)]), plan_count + 1)
        self.assertEqual(before, self.safety())
        self.assertFalse(job.plan_id.recommendation_ids.filtered(lambda r: r.approved_at or r.commitment_id or r.picking_id))
        self.assertTrue(job.activity_ids)
        self.assertTrue(self.env['gt.slotting.audit'].search_count([('recommendation_id', '=', rec.id)]))
        _logger.info('P5_COMPLETE_26_STEP_WORKFLOW %s', json.dumps(dict(
            baseline=baseline.id, followup=followup.id, recommendation=rec.id,
            transfer=picking_data(rec.picking_id), approved_quantity=rec.quantity,
            actual_quantity=rec.actual_quantity, source_quantity=self.qty(self.bin),
            destination_quantity=self.qty(self.destination), comparison=comparison.read()[0],
            scheduled_execution=job.id, scheduled_run=job.run_id.id, scheduled_plan=job.plan_id.id,
            replay_idempotent=True, scheduler_no_stock_effects=True), default=str))

    def test_completion_timestamp_uses_native_picking_clock(self):
        rec, picking = self.transfer()
        picking.action_confirm()
        picking.action_assign()
        picking.move_ids.picked = True
        tick = datetime(2026, 12, 1, 12)

        def advancing_clock(*args):
            nonlocal tick
            tick += timedelta(seconds=1)
            return tick

        # Crossing a second between native move and picking completion must not
        # leave an earlier invented advisor timestamp or duplicate audit events.
        with patch.object(fields.Datetime, 'now', side_effect=advancing_clock):
            picking.button_validate()
        self.env.flush_all()
        self.env.invalidate_all()
        self.assertEqual(rec.workflow_state, 'completed')
        self.assertEqual(rec.executed_at, picking.date_done)
        self.assertEqual(rec.actual_quantity, rec.quantity)
        self.assertEqual(rec.commitment_id.state, 'fulfilled')
        self.assertEqual(self.cards(self.dashboard(run_id=rec.plan_id.run_id.id))['completed'], 1)

    def test_authorized_archived_warehouse_history_remains_readable(self):
        run=self.setup_plan(alternatives=1)
        before=self.dashboard(run_id=run.id)
        policy=run.policy_id.with_user(self.users['manager'])
        with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,1)):
            policy.write(dict(scheduled_analysis=True,execution_user_id=self.users['planner'].id,
                schedule_source_ids=[Command.set(run.source_bin_ids.ids)]))
        self.pick(quantities=[199])
        self.warehouse.active=False
        after=self.dashboard(run_id=run.id)
        self.assertEqual(self.cards(after)['products'],self.cards(before)['products'])
        self.assertIn('(archived)',next(w['name'] for w in after['warehouses'] if w['id']==self.warehouse.id))
        job=policy._scheduled_occurrence(datetime(2026,12,4,3))
        self.assertEqual(job.state,'failed')
        self.assertFalse(job.run_id)
        self.assertEqual(run.state,'completed')


def picking_data(picking):
    return dict(id=picking.id,state=picking.state,date_done=picking.date_done,
        lines=picking.move_line_ids.read(['product_id','quantity_product_uom','location_id','location_dest_id','state']))
