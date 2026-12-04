"""Test-only process runner; initializes Odoo before starting concurrent requests."""
import os
from pathlib import Path
import sys
import unittest

if __name__ == '__main__':
    configuration,database,method=sys.argv[1:]
    if not database.startswith(('gt_slotting_p4_','gt_slotting_p5_','gt_slotting_p6_')):
        raise RuntimeError('Only disposable gt_slotting_p4/p5/p6 databases are allowed.')
    core=Path(os.environ.get('SLOTTING_ODOO_SOURCE', Path(__file__).resolve().parents[3]/'odoo-20.0'))
    sys.path.insert(0,str(core))
    os.environ['SLOTTING_CONCURRENCY_CHILD']='1'
    from odoo.tools import config
    config.parse_config(['-c',configuration,'-d',database,'--no-http'],setup_logging=True)
    from odoo.orm.registry import Registry
    registry=Registry(database)
    from odoo.addons.gt_warehouse_slotting_advisor.tests.test_concurrency import TestSlottingConcurrency
    result=unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite([TestSlottingConcurrency(method)]))
    sys.exit(0 if result.wasSuccessful() else 1)
