from odoo.tests import TransactionCase, tagged

from odoo.exceptions import AccessError, ValidationError, UserError





@tagged('post_install', '-at_install', 'slotting_phase1')

class SlottingFixture(TransactionCase):

    @classmethod

    def setUpClass(cls):

        super().setUpClass()

        cls.company = cls.env.company

        cls.other_company = cls.env['res.company'].create({'name': 'Slotting company B'})

        cls.warehouse = cls.env['stock.warehouse'].search([('company_id', '=', cls.company.id)], limit=1)

        cls.warehouse2 = cls.env['stock.warehouse'].create({'name': 'Slotting second', 'code': 'SL2', 'company_id': cls.company.id})

        cls.warehouse_b = cls.env['stock.warehouse'].create({'name': 'Slotting B', 'code': 'SLB', 'company_id': cls.other_company.id})

        cls.users = {}

        for role in ['viewer', 'planner', 'manager', 'operator', 'unauthorized']:

            group = ('gt_warehouse_slotting_advisor.group_' + role if role in ['viewer','planner','manager'] else 'stock.group_stock_user' if role == 'operator' else 'base.group_user')

            cls.users[role] = cls.env['res.users'].create({'name': role, 'login': 'slotting_' + role, 'slotting_warehouse_ids': [(6,0,[cls.warehouse.id,cls.warehouse2.id])], 'company_id': cls.company.id, 'company_ids': [(6, 0, [cls.company.id])], 'group_ids': [(6,0,[cls.env.ref('base.group_user').id, cls.env.ref(group).id])]})

        cls.Policy = cls.env['gt.slotting.policy'].with_user(cls.users['manager'])

        cls.Location = cls.env['gt.slotting.location.profile'].with_user(cls.users['manager'])

        cls.Product = cls.env['gt.slotting.product.profile'].with_user(cls.users['manager'])

        cls.product = cls.env['product.product'].create({'name': 'Shared slotting variant'})

        cls.product_b = cls.env['product.product'].create({'name': 'Private B', 'company_id': cls.other_company.id})

        cls.rack = cls.env['stock.location'].create({'name': 'Rack', 'usage': 'view', 'location_id': cls.warehouse.lot_stock_id.id, 'company_id': cls.company.id})

        cls.bin = cls.env['stock.location'].create({'name': 'Bin', 'usage': 'internal', 'location_id': cls.rack.id, 'company_id': cls.company.id})

        cls.destination = cls.env['stock.location'].create({'name': 'Destination', 'usage': 'internal', 'location_id': cls.rack.id, 'company_id': cls.company.id})



    def policy(self, **kw):

        vals = dict(name='Policy', company_id=self.company.id, warehouse_id=self.warehouse.id, picking_type_ids=[(6,0,[self.warehouse.int_type_id.id])], manager_id=self.users['manager'].id)

        vals.update(kw)

        return self.Policy.create(vals)



    def location(self, **kw):

        vals = dict(company_id=self.company.id, warehouse_id=self.warehouse.id, location_id=self.bin.id)

        vals.update(kw)

        return self.Location.create(vals)



    def profile(self, **kw):

        vals = dict(company_id=self.company.id, product_id=self.product.id)

        vals.update(kw)

        return self.Product.create(vals)



    def rejects(self, callback):

        with self.assertRaises((ValidationError, AccessError, UserError)), self.cr.savepoint():

            callback()



@tagged('post_install', '-at_install', 'slotting_phase1')
class TestConfiguration(SlottingFixture):

    def test_P6_product_profiles_require_warehouse_authorization(self):
        own = self.profile()
        foreign = self.env['gt.slotting.product.profile'].create({
            'company_id': self.other_company.id, 'product_id': self.product_b.id})
        groups = [self.env.ref('base.group_user').id,
                  self.env.ref('stock.group_stock_user').id,
                  self.env.ref('base.group_allow_export').id]
        viewer = self.env['res.users'].create(dict(name='P6 unassigned Viewer',
            login='p6_unassigned_profile_viewer', company_id=self.company.id,
            company_ids=[(6, 0, [self.company.id, self.other_company.id])],
            slotting_warehouse_ids=[(6, 0, [])], group_ids=[(6, 0, groups + [
                self.env.ref('gt_warehouse_slotting_advisor.group_viewer').id])]))
        model = self.env['gt.slotting.product.profile'].with_user(viewer).with_context(
            allowed_company_ids=[self.company.id, self.other_company.id])
        self.assertEqual(model.search_count([]), 0)
        self.assertFalse(model._read_group([], ['company_id'], ['__count']))
        for record in (own, foreign):
            with self.assertRaises(AccessError), self.cr.savepoint():
                record.with_env(model.env).read(['product_id', 'weight'])
            with self.assertRaises(AccessError), self.cr.savepoint():
                record.with_env(model.env).export_data(['product_id', 'weight'])
        viewer.write({'slotting_warehouse_ids': [(6, 0, [self.warehouse.id])]})
        self.assertEqual(model.search([('id', '=', own.id)]), own.with_env(model.env))
        self.assertFalse(model.search([('id', '=', foreign.id)]))
        viewer.write({'slotting_warehouse_ids': [(6, 0, [])]})
        self.assertEqual(model.search_count([]), 0)  # revocation invalidates cached rule domains
        manager = self.env['res.users'].create(dict(name='P6 unassigned Manager',
            login='p6_unassigned_profile_manager', company_id=self.company.id,
            company_ids=[(6, 0, [self.company.id])], slotting_warehouse_ids=[(6, 0, [])],
            group_ids=[(6, 0, groups + [self.env.ref('gt_warehouse_slotting_advisor.group_manager').id])]))
        new_product = self.env['product.product'].create({'name': 'P6 profile authorization product'})
        with self.assertRaises(AccessError), self.cr.savepoint():
            self.env['gt.slotting.product.profile'].with_user(manager).create({
                'company_id': self.company.id, 'product_id': new_product.id})
        with self.assertRaises(AccessError), self.cr.savepoint():
            own.with_user(manager).write({'measurement_source': 'Unauthorized change'})

    def test_T02_T06_T07_T26_policy(self):

        p = self.policy()

        self.assertFalse(p.scheduled_analysis)

        self.rejects(lambda: self.policy())

        self.rejects(lambda: p.write({'picking_type_ids': [(6,0,[self.warehouse2.int_type_id.id])]}))

        self.policy(warehouse_id=self.warehouse2.id, picking_type_ids=[(6,0,[self.warehouse2.int_type_id.id])])



    def test_T03_T04_T05_T25_T28_invalid_policy(self):

        p = self.policy()

        for vals in [dict(abc_a=95),dict(abc_b=100),dict(lookback_days=0),dict(analysis_working_days=100),dict(hourly_labor_cost=-1),dict(minimum_benefit=0),dict(maximum_payback_days=0),dict(candidate_count=4),dict(scheduled_analysis=True)]:

            self.rejects(lambda vals=vals: p.write(vals))



    def test_T08_T09_T10_T11_T12_T13_T14_T15_locations(self):

        r = self.location(location_id=self.rack.id, profile_type='rack')

        b = self.location(rack_id=r.id)

        self.assertEqual(b.readiness, 'incomplete')

        self.rejects(lambda: self.location())

        self.rejects(lambda: b.write({'destination_eligible': True}))

        self.rejects(lambda: b.write({'length': -1}))

        self.rejects(lambda: b.write({'warehouse_id': self.warehouse2.id}))

        self.rejects(lambda: r.write({'rack_id': b.id}))

        self.rejects(lambda: b.write({'location_id': self.warehouse.view_location_id.id}))

        b.write(dict(length=1,width=1,height=1,volume=1,max_weight=100,access_seconds=10,accessibility='easy',destination_eligible=True))

        self.assertEqual(b.readiness,'ready')

        self.rejects(lambda: r.write({'destination_eligible': True}))



    def test_T16_T17_T18_products(self):

        p = self.profile()

        self.assertEqual(p.readiness, 'incomplete')

        self.rejects(lambda: self.profile())

        self.rejects(lambda: p.write({'product_id': self.product_b.id}))

        self.rejects(lambda: p.write({'storage_eligible': True}))

        p.write(dict(length=1,width=1,height=1,weight=1,volume=1,measurement_source='Measured',reviewed_date='2026-12-04',storage_requirement='ordinary',storage_eligible=True))

        self.assertEqual(p.readiness,'ready')



    def test_T19_T20_T21_T22_permissions(self):

        p = self.policy()

        for role in ['viewer','planner','unauthorized','operator']:

            self.rejects(lambda role=role: p.with_user(self.users[role]).write({'name': 'Denied'}))

            self.rejects(lambda role=role: self.Policy.with_user(self.users[role]).create({'name': 'Denied'}))

        for role in ['viewer','planner']:

            self.assertEqual(p.with_user(self.users[role]).name, 'Policy')

        self.rejects(lambda: p.with_user(self.users['unauthorized']).read(['name']))

        p.write({'name': 'Managed'})



    def test_T23_T24_company(self):

        p = self.policy()

        self.rejects(lambda: p.write({'company_id': self.other_company.id}))

        foreign = self.env['gt.slotting.product.profile'].create({'company_id': self.other_company.id,'product_id':self.product.id})

        scoped = self.Product.with_context(allowed_company_ids=[self.company.id])

        self.assertFalse(scoped.search([('id','=',foreign.id)]))

        self.rejects(lambda: foreign.with_user(self.users['manager']).read(['product_id']))

        self.rejects(lambda: scoped.create({'company_id':self.other_company.id,'product_id':self.product.id}))



    def test_T27_no_stock_writes(self):

        before = (self.env['stock.quant'].search_count([]), self.env['stock.picking'].search_count([]), self.product.weight, self.product.volume)

        self.policy()

        self.location()

        self.profile()

        self.assertEqual(before, (self.env['stock.quant'].search_count([]), self.env['stock.picking'].search_count([]), self.product.weight, self.product.volume))


    def test_scope_aggregates_exports_and_audit(self):
        p = self.policy()
        self.rejects(lambda: p.write({'create_uid': self.users['viewer'].id}))
        self.rejects(lambda: self.users['manager'].with_user(self.users['manager']).write({'slotting_warehouse_ids': [(5,0,0)]}))
        self.users['manager'].write({'slotting_warehouse_ids': [(6,0,[self.warehouse2.id])]})
        scoped = self.Policy.with_context(allowed_company_ids=[self.company.id])
        self.assertFalse(scoped.search([('id','=',p.id)]))
        self.assertEqual(scoped.search_count([('id','=',p.id)]),0)
        self.assertFalse(scoped._read_group([('id','=',p.id)], ['warehouse_id'], ['__count']))
        self.rejects(lambda: p.export_data(['name','warehouse_id/name']))

    def test_leaf_and_rack_overlap(self):
        parent = self.env['stock.location'].create({'name':'Internal parent','usage':'internal','location_id':self.rack.id,'company_id':self.company.id})
        self.env['stock.location'].create({'name':'Child','usage':'internal','location_id':parent.id,'company_id':self.company.id})
        vals=dict(location_id=parent.id,length=1,width=1,height=1,volume=1,max_weight=100,access_seconds=10,accessibility='easy',destination_eligible=True)
        self.rejects(lambda: self.location(**vals))
        r=self.location(location_id=self.rack.id,profile_type='rack')
        self.rejects(lambda: self.location(location_id=parent.id,profile_type='rack'))
        b=self.location(rack_id=r.id)
        self.rejects(lambda: r.write({'active':False}))

    def test_standard_measurements_and_finite_values(self):
        self.product.write({'weight':2,'volume':0.5})
        p=self.profile(physical_source='standard')
        self.assertAlmostEqual(p.effective_weight,2)
        self.assertAlmostEqual(p.effective_volume,0.5)
        self.rejects(lambda: p.write({'length':float('inf')}))
