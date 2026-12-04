"""Opt-in native stock tests run with this addon's extensions already loaded.

Select individual methods explicitly. The upstream legacy class is at-install
only, which otherwise runs before a fresh installation loads advisor inheritance.
No upstream test body or assertion is changed.
"""
from odoo.tests import tagged
from odoo.addons.stock.tests.test_move import TestStockMove as _NativeStockMove
from odoo.addons.stock.tests.test_stock_return_picking import TestReturnPicking as _NativeReturn
from odoo.addons.stock.tests.test_inventory import TestInventory as _NativeInventory


@tagged('post_install', '-at_install', '-standard')
class TestNativeStockMove(_NativeStockMove):
    test_in_1 = _NativeStockMove.test_in_1
    test_out_1 = _NativeStockMove.test_out_1
    test_putaway_1 = _NativeStockMove.test_putaway_1
    test_unreserve_1 = _NativeStockMove.test_unreserve_1
    test_mixed_tracking_reservation_1 = _NativeStockMove.test_mixed_tracking_reservation_1
    test_multi_step_update = _NativeStockMove.test_multi_step_update
    test_serial_tracking = _NativeStockMove.test_serial_tracking
    test_move_line_aggregated_product_quantities_two_packages = _NativeStockMove.test_move_line_aggregated_product_quantities_two_packages
    test_scheduled_date_after_backorder = _NativeStockMove.test_scheduled_date_after_backorder


@tagged('post_install','-at_install','-standard')
class TestNativeReturn(_NativeReturn):
    test_return_incoming_picking = _NativeReturn.test_return_incoming_picking


@tagged('post_install','-at_install','-standard')
class TestNativeInventory(_NativeInventory):
    test_inventory_1 = _NativeInventory.test_inventory_1
