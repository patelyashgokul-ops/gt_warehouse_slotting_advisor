"""Independent PostgreSQL transactions, real business operations, whole retry."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from threading import Barrier, Event
import json
import logging
import time
import faulthandler
import functools
import os
from pathlib import Path
import subprocess
import sys

from psycopg2.errors import DeadlockDetected, SerializationFailure, UniqueViolation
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
        phase = 'phase_06' if self.database.startswith('gt_slotting_p6_') else 'phase_05' if self.database.startswith('gt_slotting_p5_') else 'phase_04'
        evidence=Path('.test/warehouse_slotting_advisor')/phase/(method.__name__+'.log')
        evidence.parent.mkdir(parents=True,exist_ok=True)
        result=subprocess.run([sys.executable,str(script),config['config'],self.database,method.__name__],
            capture_output=True,text=True,timeout=110)
        evidence.write_text(result.stdout+'\n'+result.stderr,encoding='utf-8')
        self.assertEqual(result.returncode,0,result.stdout[-3000:]+result.stderr[-6000:])
    return wrapped


@tagged('post_install','-at_install','slotting_concurrency')
class TestSlottingConcurrency(BaseCase):
    @independent_process
    def test_P6_first_profile_configuration_race(self):
        import uuid
        with self.registry.cursor() as cr:
            env=api.Environment(cr,1,{})
            company=env['res.company'].create({'name':'P6 first-profile regression '+uuid.uuid4().hex[:8]})
            product=env['product.product'].create({'name':'P6 duplicate-profile regression'})
            warehouse=env['stock.warehouse'].create(dict(name='P6 profile race warehouse',
                code='P6R',company_id=company.id))
            user=env['res.users'].create(dict(name='P6 configuration manager',login=uuid.uuid4().hex,
                company_id=company.id,company_ids=[(6,0,company.ids)],slotting_warehouse_ids=[(6,0,warehouse.ids)],group_ids=[(6,0,[env.ref('base.group_user').id,
                env.ref('gt_warehouse_slotting_advisor.group_manager').id])]))
            ids=(company.id,product.id,user.id);cr.commit()
        barrier=Barrier(2)
        def worker(index):
            for retry in range(4):
                with self.registry.cursor() as cr:
                    env=api.Environment(cr,ids[2],{'allowed_company_ids':[ids[0]]})
                    try:
                        env['gt.slotting.product.profile'].search_count([('company_id','=',ids[0])])
                        if not retry:barrier.wait(timeout=20)
                        profile=env['gt.slotting.product.profile'].create(dict(company_id=ids[0],product_id=ids[1]))
                        env.flush_all();cr.commit();return dict(outcome='success',id=profile.id,retries=retry)
                    except (SerializationFailure,DeadlockDetected):cr.rollback()
                    except (ValidationError, UniqueViolation):
                        cr.rollback();return dict(outcome='blocked',retries=retry)
            raise AssertionError('Whole-transaction retry exhausted')
        with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(worker,range(2)))
        with self.registry.cursor() as cr:
            env=api.Environment(cr,1,{})
            count=env['gt.slotting.product.profile'].search_count([('company_id','=',ids[0]),('active','=',True)])
        self.assertEqual(count,1,results)
        self.assertEqual(sum(r['outcome']=='success' for r in results),1,results)
        _logger.info('P6_FIRST_PROFILE_RACE %s',json.dumps(dict(workers=results,active_profiles=count)))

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

        def worker(index):
            _logger.info('CONCURRENCY worker start %s',index)
            retries=0
            start=time.monotonic()
            for attempt in range(4):
                with registry.cursor() as cr:
                    env=api.Environment(cr,data['users'][index],{'allowed_company_ids':[data['company']]})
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
            raise AssertionError('Whole-transaction retry budget exhausted')

        phase = 'phase_06' if self.database.startswith('gt_slotting_p6_') else 'phase_04'
        diagnostic_path=Path('.test/warehouse_slotting_advisor')/phase/'thread_diagnostics.txt'
        diagnostic_path.parent.mkdir(parents=True,exist_ok=True)
        with diagnostic_path.open('w') as diagnostic:
            faulthandler.dump_traceback_later(25,file=diagnostic)
            try:
                with ThreadPoolExecutor(max_workers=2) as pool:
                    futures=[pool.submit(worker,i) for i in range(2)]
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
                reason=next(r['reason'] for r in result if r['outcome']=='blocked')
                expected={'source':'SOURCE_ALREADY_COMMITTED','destination':'BIN_OVER_CAPACITY',
                    'rack':'RACK_OVER_CAPACITY','mixing':'MIXING_RESTRICTION'}[case]
                self.assertIn(expected,reason)
                if case=='source':
                    self.assertNotIn('BIN_OVER_CAPACITY',reason)
                if case=='destination':
                    self.assertNotIn('MIXING_RESTRICTION',reason)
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

    def test_P4_T049_committed_mixing(self):
        self.run_approval_case('mixing')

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
        receipt_locked=Event()
        def receive(env,rec,data):
            picking=env['stock.picking'].create(dict(company_id=data['company'],picking_type_id=data['receipt_type'],
                location_id=data['supplier'],location_dest_id=data['destination']))
            product=env['product.product'].browse(data['receipt_product'])
            move=env['stock.move'].create(dict(company_id=data['company'],picking_id=picking.id,
                product_id=product.id,product_uom_qty=60,uom_id=product.uom_id.id,
                location_id=data['supplier'],location_dest_id=data['destination']))
            picking.action_confirm()
            picking.action_assign()  # natural standard entry acquires the fence
            receipt_locked.set()
            move.quantity=60
            move.picked=True
            picking.button_validate()
            return picking.id
        def execute(env,rec,data):
            if not receipt_locked.wait(timeout=20):
                raise AssertionError('Standard receipt did not acquire its stock fence')
            return rec.picking_id.button_validate()
        result=self.race(data,[execute,receive])
        with self.registry.cursor() as cr:
            env=api.Environment(cr,1,{'allowed_company_ids':[data['company']]})
            rec=env['gt.slotting.recommendation'].browse(data['recs'][0])
            standard=env['stock.picking'].browse(result[1]['result'])
            self.assertEqual(standard.state,'done')
            self.assertEqual(result[0]['outcome'],'blocked')
            self.assertNotEqual(rec.picking_id.state,'done')
            self.assertEqual(rec.commitment_id.state,'linked')
            self.assertGreaterEqual(result[0]['retries'],1)
        _logger.info('PHASE4_CONCURRENCY %s',json.dumps(dict(case='standard_inbound',results=result)))

    def test_P4_T062_T064_rollback_and_snapshot(self):
        with self.registry.cursor() as cr:
            warehouse_id=api.Environment(cr,1,{})['stock.warehouse'].search([],limit=1).id
        with self.registry.cursor() as first, self.registry.cursor() as second:
            first.execute('SELECT slotting_lock_version FROM stock_warehouse WHERE id=%s',[warehouse_id])
            initial=first.fetchone()[0]
            api.Environment(first,1,{})['gt.slotting.stock.fence']._lock([warehouse_id])
            first.rollback()
            second.execute('SET LOCAL lock_timeout=\'2s\'')
            api.Environment(second,1,{})['gt.slotting.stock.fence']._lock([warehouse_id])
            second.execute('SELECT slotting_lock_version FROM stock_warehouse WHERE id=%s',[warehouse_id])
            self.assertEqual(second.fetchone()[0],initial+1)
            second.rollback()
        with self.registry.cursor() as first, self.registry.cursor() as second:
            env=api.Environment(first,1,{})
            first.execute('SELECT slotting_lock_version FROM stock_warehouse WHERE id=%s',[warehouse_id])
            initial=first.fetchone()[0]
            with first.savepoint() as savepoint:
                env['gt.slotting.stock.fence']._lock([warehouse_id])
                env['gt.slotting.stock.fence']._lock([warehouse_id])
                first.execute('SELECT slotting_lock_version FROM stock_warehouse WHERE id=%s',[warehouse_id])
                self.assertEqual(first.fetchone()[0],initial+1)
                savepoint.rollback()
            second.execute("SET LOCAL lock_timeout='2s'")
            api.Environment(second,1,{})['gt.slotting.stock.fence']._lock([warehouse_id])
            second.rollback()
            env['gt.slotting.stock.fence']._lock([warehouse_id])
            first.execute('SELECT slotting_lock_version FROM stock_warehouse WHERE id=%s',[warehouse_id])
            self.assertEqual(first.fetchone()[0],initial+1)
            first.rollback()


for _name in list(vars(TestSlottingConcurrency)):
    if _name.startswith('test_P4_'):
        setattr(TestSlottingConcurrency,_name,independent_process(getattr(TestSlottingConcurrency,_name)))
