import logging

from odoo.tests import TransactionCase, tagged
from ..demo.phase2_fixture import create_demo

_logger = logging.getLogger(__name__)


@tagged('post_install', '-at_install', '-standard', 'slotting_demo')
class TestDemo(TransactionCase):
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
