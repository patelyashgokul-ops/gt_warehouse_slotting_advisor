"""Opt-in native stock tests run with this addon's extensions already loaded.

Select individual methods explicitly. The upstream legacy class is at-install
only, which otherwise runs before a fresh installation loads advisor inheritance.
No upstream test body or assertion is changed.
"""
from odoo.tests import tagged
from odoo.addons.stock.tests.test_move import TestStockMove as _NativeStockMove


@tagged('post_install', '-at_install', '-standard')
class TestNativeStockMove(_NativeStockMove):
    pass
