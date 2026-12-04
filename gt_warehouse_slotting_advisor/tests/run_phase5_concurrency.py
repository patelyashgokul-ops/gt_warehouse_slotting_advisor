"""Test-only native Odoo scheduler workers, outside the module loader lock."""
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch
import json
import os
from threading import Event

if __name__ == '__main__':
    configuration,database=sys.argv[1:]
    if not database.startswith(('gt_slotting_p5_', 'gt_slotting_p6_')):
        raise RuntimeError('Only disposable Phase 5/6 databases are allowed.')
    sys.path.insert(0,str(Path(os.environ.get('SLOTTING_ODOO_SOURCE', Path(__file__).resolve().parents[3]/'odoo-20.0'))))
    from odoo import api, fields
    from odoo.tools import config
    config.parse_config(['-c',configuration,'-d',database,'--no-http'],setup_logging=True)
    from odoo.orm.registry import Registry
    registry=Registry(database)
    from odoo.addons.gt_warehouse_slotting_advisor.tests.test_concurrency import TestSlottingConcurrency

    class ScheduleRace(unittest.TestCase):
        database=database
        registry=registry
        fixture=TestSlottingConcurrency.fixture
        race=TestSlottingConcurrency.race

        def test_same_occurrence(self):
            data=self.fixture('source')
            with self.registry.cursor() as cr:
                env=api.Environment(cr,1,{'allowed_company_ids':[data['company']]})
                policy=env['gt.slotting.policy'].browse(data['policy'])
                sources=env['gt.slotting.run'].search([('policy_id','=',policy.id)]).source_bin_ids
                with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,1)):
                    policy.write(dict(scheduled_analysis=True,execution_user_id=data['users'][0],
                        schedule_source_ids=[(6,0,sources.ids)],schedule_generate_plan=True))
                before=dict(quants=env['stock.quant'].search([('company_id','=',data['company'])]).read(['quantity','reserved_quantity']),
                    transfers=env['stock.picking'].search_count([('company_id','=',data['company'])]),
                    commitments=env['gt.slotting.commitment'].search_count([('company_id','=',data['company'])]))
                cr.commit()
            def run(env,rec,data):
                job=env['gt.slotting.policy'].browse(data['policy'])._scheduled_occurrence(datetime(2026,12,4,3))
                if job.state != 'completed':
                    raise AssertionError(job.failure_summary)
                return dict(id=job.id,run_id=job.run_id.id,plan_id=job.plan_id.id)
            results=self.race(data,[run,run])
            self.assertTrue(all(r['outcome']=='success' for r in results),results)
            self.assertEqual(results[0]['result'],results[1]['result'])
            with self.registry.cursor() as cr:
                env=api.Environment(cr,1,{'allowed_company_ids':[data['company']]})
                jobs=env['gt.slotting.schedule.execution'].search([('policy_id','=',data['policy'])])
                self.assertEqual(len(jobs),1)
                self.assertEqual(jobs.state,'completed')
                after=dict(quants=env['stock.quant'].search([('company_id','=',data['company'])]).read(['quantity','reserved_quantity']),
                    transfers=env['stock.picking'].search_count([('company_id','=',data['company'])]),
                    commitments=env['gt.slotting.commitment'].search_count([('company_id','=',data['company'])]))
                self.assertEqual(before,after)
                self.assertFalse(jobs.plan_id.recommendation_ids.filtered(lambda r:r.approved_at or r.picking_id or r.commitment_id))
                self.assertEqual(jobs.attempt_count,1)
                print('P5_CONCURRENT_SCHEDULER '+json.dumps(dict(workers=results,identity=jobs.id,no_stock_effects=before==after),default=str))

        def test_manual_analysis_conflict(self):
            data=self.fixture('source')
            with self.registry.cursor() as cr:
                env=api.Environment(cr,1,{'allowed_company_ids':[data['company']]})
                policy=env['gt.slotting.policy'].browse(data['policy'])
                source=env['gt.slotting.run'].search([('policy_id','=',policy.id)],limit=1).source_bin_ids
                with patch.object(fields.Datetime,'now',return_value=datetime(2026,12,1)):
                    policy.write(dict(scheduled_analysis=True,execution_user_id=data['users'][0],schedule_source_ids=[(6,0,source.ids)]))
                manual=env['gt.slotting.run'].with_user(data['users'][0]).create(dict(company_id=data['company'],warehouse_id=data['warehouse'],
                    policy_id=policy.id,source_bin_ids=[(6,0,source.ids)],date_start='2026-11-01',date_end='2026-11-30',analysis_tz='UTC',working_days=1))
                data['manual']=manual.id
                cr.commit()
            held=Event();attempted=Event()
            def manual_operation(env,rec,data):
                env.cr.execute('SELECT pg_advisory_xact_lock(%s,%s)',[5402,data['policy']])
                held.set()
                if not attempted.wait(20):raise AssertionError('Scheduled attempt did not finish')
                run=env['gt.slotting.run'].browse(data['manual']);run.action_run()
                return run.state
            def scheduled_operation(env,rec,data):
                if not held.wait(20):raise AssertionError('Manual analysis did not hold the native policy lock')
                try:
                    job=env['gt.slotting.policy'].browse(data['policy'])._scheduled_occurrence(datetime(2026,12,4,3))
                    return job.state
                finally:
                    attempted.set()
            results=self.race(data,[manual_operation,scheduled_operation])
            self.assertEqual(results[0]['result'],'completed',results)
            self.assertEqual(results[1]['result'],'failed',results)
            with self.registry.cursor() as cr:
                env=api.Environment(cr,data['users'][0],{'allowed_company_ids':[data['company']]})
                job=env['gt.slotting.schedule.execution'].search([('policy_id','=',data['policy'])])
                self.assertEqual(len(job),1)
                self.assertFalse(job.run_id)
                retry=env['gt.slotting.policy'].browse(data['policy'])._scheduled_occurrence(datetime(2026,12,4,3))
                self.assertEqual(job,retry)
                self.assertEqual(retry.state,'completed')
                self.assertNotEqual(retry.run_id.id,data['manual'])
                cr.commit()
                print('P5_MANUAL_SCHEDULE_CONFLICT '+json.dumps(dict(workers=results,safe_retry_job=retry.id,attempts=retry.attempt_count),default=str))
    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(ScheduleRace))
    sys.exit(0 if result.wasSuccessful() else 1)
