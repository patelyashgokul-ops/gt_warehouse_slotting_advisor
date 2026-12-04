import logging

from odoo.tests import TransactionCase, tagged
from ..demo.phase2_fixture import create_demo
from ..demo.phase3_fixture import create_planning_demo

_logger = logging.getLogger(__name__)


@tagged('post_install', '-at_install', '-standard', 'slotting_demo')
class TestDemo(TransactionCase):
    def test_optional_phase3_advisory_demo(self):
        plan = create_planning_demo(self.env)
        self.assertEqual(plan.state,'completed')
        usb = plan.recommendation_ids.filtered(lambda r:r.product_id.name=='USB Cable' and r.picks_per_day==0.5)
        self.assertEqual(usb.state,'recommended')
        self.assertEqual(len(usb.candidate_ids),3)
        _logger.info('PHASE3_OPTIONAL_DEMO plan=%s recommended=%s blocked=%s',plan.name,plan.recommended_count,plan.blocked_count)

    def test_optional_isolated_demo_fixture(self):
        run = create_demo(self.env)
        self.assertEqual(run.state, 'completed')
        self.assertEqual(run.total_products, 8)
        self.assertEqual(run.total_events, 21)
        self.assertEqual(set(run.summary_ids.mapped('abc')), {'a', 'b', 'c', 'unclassified'})
        self.assertTrue(run.rack_ids.filtered(lambda r: r.readiness == 'over'))
        self.assertTrue(run.occupancy_ids.filtered(lambda r: r.readiness == 'full'))
        self.assertTrue({'MISSING_PRODUCT_WEIGHT', 'MISSING_PRODUCT_LENGTH', 'RESERVED_STOCK_PRESENT',
                         'TRACKED_STOCK_PRESENT', 'PACKAGED_STOCK_PRESENT', 'THIRD_PARTY_OWNED_STOCK'} <= set(run.exception_ids.mapped('code')))
        _logger.info('SLOTTING_DEMO run=%s products=%s events=%s ABC=%s', run.name, run.total_products,
                     run.total_events, run.summary_ids.read(['product_id', 'events', 'abc']))
