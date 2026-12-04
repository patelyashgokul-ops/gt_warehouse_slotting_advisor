"""Independent PostgreSQL transactions, real business operations, whole retry."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier
import json
import logging
import time
import faulthandler
import functools
import os
from pathlib import Path
import subprocess
import sys

from psycopg2.errors import DeadlockDetected, SerializationFailure
from odoo import api
from odoo.exceptions import ValidationError
from odoo.tests import tagged
from odoo.tests.common import BaseCase, get_db_name
from odoo.orm.registry import Registry
from odoo.tools import config

from .concurrency_fixture import build_case

_logger=logging.getLogger(__name__)


def independent_process(method):
    @functools.wraps(method)
    def wrapped(self):
        if os.environ.get('SLOTTING_CONCURRENCY_CHILD') == '1':
            return method(self)
        # Registry startup owns its process-wide RLock until post-install tests
        # finish. A separate fully initialized Odoo process provides real request
        # concurrency without releasing/patching that production registry lock.
        script=Path(__file__).with_name('run_concurrency.py')
        result=subprocess.run([sys.executable,str(script),config['config'],self.database,method.__name__],
            capture_output=True,text=True,timeout=110)
        evidence=Path('.test/warehouse_slotting_advisor/phase_04')/(method.__name__+'.log')
        evidence.parent.mkdir(parents=True,exist_ok=True)
        evidence.write_text(result.stdout+'\n'+result.stderr,encoding='utf-8')
        self.assertEqual(result.returncode,0,result.stdout[-3000:]+result.stderr[-6000:])
    return wrapped


@tagged('post_install','-at_install','slotting_concurrency')
class TestSlottingConcurrency(BaseCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.database=get_db_name()
        cls.registry=Registry(cls.database)

    def fixture(self, case):
        # Explicit test-only commits, never business-method commits. Each fixture
        # is an isolated company retained in the disposable database as evidence.
        _logger.info('CONCURRENCY fixture start %s',case)
        with self.registry.cursor() as cr:
            env=api.Environment(cr,1,{})
            data=build_case(env,case)
            env.flush_all()
            cr.commit()
            _logger.info('CONCURRENCY fixture committed %s',case)
            return data

    def race(self, data, operations):
        barrier=Barrier(2)
        registry=self.registry

        def worker(index, attempts):
            _logger.info('CONCURRENCY worker start %s',index)
            retries=0
            start=time.monotonic()
            for attempt in range(4):
                cr,env=attempts[attempt]
                try:
                    rec=env['gt.slotting.recommendation'].browse(data['recs'][index])
                    # Establish both RR snapshots before allowing either operation.
                    _=rec.workflow_state
                    if not attempt:
                        _logger.info('CONCURRENCY worker barrier %s',index)
                        barrier.wait(timeout=20)
                    try:
                        result=operations[index](env,rec,data)
                        env.flush_all()
                        cr.commit()
                        return dict(outcome='success',result=result,retries=retries,seconds=time.monotonic()-start)
                    except (SerializationFailure,DeadlockDetected):
                        cr.rollback()
                        retries+=1
                    except ValidationError as exc:
                        cr.rollback()
                        return dict(outcome='blocked',reason=str(exc),retries=retries,seconds=time.monotonic()-start)
                finally:
                    cr.rollback()
            raise AssertionError('Whole-transaction retry budget exhausted')

        with open('.test/warehouse_slotting_advisor/phase_04/thread_diagnostics.txt','w') as diagnostic:
            faulthandler.dump_traceback_later(25,file=diagnostic)
            try:
                with ExitStack() as resources:
                    # Module loading holds Registry._lock on the test runner
                    # thread. Initialize independent cursor transactions here;
                    # thereafter each cursor belongs exclusively to one worker.
                    attempts=[]
                    for index in range(2):
                        batch=[]
                        for attempt in range(4):
                            cr=resources.enter_context(registry.cursor())
                            env=api.Environment(cr,data['users'][index],{'allowed_company_ids':[data['company']]})
                            batch.append((cr,env))
                        attempts.append(batch)
                    with ThreadPoolExecutor(max_workers=2) as pool:
                        futures=[pool.submit(worker,i,attempts[i]) for i in range(2)]
                        return [f.result(timeout=45) for f in futures]
            finally:
                faulthandler.cancel_dump_traceback_later()

    def run_approval_case(self, case):
        data=self.fixture(case)
        result=self.race(data,[lambda env,r,d:r.action_approve()]*2)
        with self.registry.cursor() as cr:
            env=api.Environment(cr,1,{'allowed_company_ids':[data['company']]})
            active=env['gt.slotting.commitment'].search([('warehouse_id','=',data['warehouse']),('state','in',['active','linked'])])
            self.assertEqual(len(active),1)
            self.assertLessEqual(sum(active.mapped('weight')),100)
            if case!='same':
                self.assertEqual(sorted(r['outcome'] for r in result),['blocked','success'])
            self.assertEqual(env['gt.slotting.audit'].search_count([('warehouse_id','=',data['warehouse']),('event_type','=','RECOMMENDATION_APPROVED')]),1)
        self.assertGreaterEqual(sum(r['retries'] for r in result),1)
        _logger.info('PHASE4_CONCURRENCY %s',json.dumps(dict(case=case,results=result,active_commitments=1)))

    def test_P4_T055_same_recommendation(self):
        self.run_approval_case('same')

    def test_P4_T056_competing_source(self):
        self.run_approval_case('source')

    def test_P4_T057_competing_destination(self):
        self.run_approval_case('destination')

    def test_P4_T058_shared_rack(self):
        self.run_approval_case('rack')

    def test_P4_T059_T063_duplicate_transfer(self):
        data=self.fixture('transfer')
        result=self.race(data,[lambda env,r,d:r.action_create_transfer()['res_id']]*2)
        self.assertEqual(result[0]['result'],result[1]['result'])
        with self.registry.cursor() as cr:
            env=api.Environment(cr,1,{})
            transfers=env['stock.picking'].search([('slotting_recommendation_id','=',data['recs'][0])])
            self.assertEqual(len(transfers),1)
            self.assertEqual(transfers.state,'draft')
            self.assertEqual(len(transfers.move_ids),1)
        _logger.info('PHASE4_CONCURRENCY %s',json.dumps(dict(case='transfer',results=result,transfers=1)))

    def test_P4_T060_reservation_approval(self):
        data=self.fixture('reservation')
        result=self.race(data,[lambda env,r,d:r.action_approve(),lambda env,r,d:env['stock.picking'].browse(d['operation']).action_assign()])
        with self.registry.cursor() as cr:
            env=api.Environment(cr,1,{'allowed_company_ids':[data['company']]})
            rec=env['gt.slotting.recommendation'].browse(data['recs'][0])
            reserved=sum(env['stock.picking'].browse(data['operation']).move_line_ids.mapped('quantity_product_uom'))
            self.assertEqual(reserved,25)
            # Approval may precede reservation, but such approval cannot create a
            # transfer or execute after the later unrelated reservation.
            if rec.workflow_state=='approved':
                with self.assertRaises(ValidationError):
                    rec.with_user(data['users'][0]).action_create_transfer()
            else:
                self.assertFalse(rec.commitment_id)
        _logger.info('PHASE4_CONCURRENCY %s',json.dumps(dict(case='reservation',results=result,reserved=reserved)))

    def test_P4_T061_standard_inbound_execution(self):
        data=self.fixture('inbound')
        result=self.race(data,[lambda env,r,d:r.picking_id.button_validate(),lambda env,r,d:env['stock.picking'].browse(d['operation']).button_validate()])
        with self.registry.cursor() as cr:
            env=api.Environment(cr,1,{'allowed_company_ids':[data['company']]})
            rec=env['gt.slotting.recommendation'].browse(data['recs'][0])
            standard=env['stock.picking'].browse(data['operation'])
            self.assertEqual(standard.state,'done')
            # If advisor wins first it is safe at its execution instant; ordinary
            # receipts remain unrestricted afterwards. If receipt wins, advisor
            # must block against the changed physical occupancy.
            if rec.picking_id.state!='done':
                self.assertEqual(result[0]['outcome'],'blocked')
                self.assertEqual(rec.commitment_id.state,'linked')
        _logger.info('PHASE4_CONCURRENCY %s',json.dumps(dict(case='standard_inbound',results=result)))

    def test_P4_T062_T064_rollback_and_snapshot(self):
        with self.registry.cursor() as cr:
            warehouse_id=api.Environment(cr,1,{})['stock.warehouse'].search([],limit=1).id
        with self.registry.cursor() as first, self.registry.cursor() as second:
            first.execute('SELECT slotting_lock_version FROM stock_warehouse WHERE id=%s',[warehouse_id])
            initial=first.fetchone()[0]
            first.execute('UPDATE stock_warehouse SET slotting_lock_version=slotting_lock_version+1 WHERE id=%s',[warehouse_id])
            first.rollback()
            second.execute('SET LOCAL lock_timeout=\'2s\'')
            api.Environment(second,1,{})['gt.slotting.stock.fence']._lock([warehouse_id])
            second.execute('SELECT slotting_lock_version FROM stock_warehouse WHERE id=%s',[warehouse_id])
            self.assertEqual(second.fetchone()[0],initial+1)
            second.rollback()


for _name in list(vars(TestSlottingConcurrency)):
    if _name.startswith('test_P4_'):
        setattr(TestSlottingConcurrency,_name,independent_process(getattr(TestSlottingConcurrency,_name)))
