import math
from psycopg2.errors import UniqueViolation
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.tools import SQL


class CompanyConfigurationFence(models.Model):
    _inherit = 'res.company'

    slotting_configuration_version = fields.Integer(default=0, copy=False, groups='base.group_system')

    def write(self, values):
        if 'slotting_configuration_version' in values:
            raise AccessError(_('The advisor configuration fence is service maintained.'))
        return super().write(values)


class Configuration(models.AbstractModel):
    _name = 'gt.slotting.configuration'
    _description = 'Slotting configuration security'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company, index=True)
    active = fields.Boolean(default=True)
    notes = fields.Text()

    def _auto_init(self):
        result = super()._auto_init()
        resource = {'gt.slotting.policy': 'warehouse_id',
                    'gt.slotting.location.profile': 'location_id',
                    'gt.slotting.product.profile': 'product_id'}.get(self._name)
        if resource:
            # Odoo may log/defer an index-creation failure during upgrade. Existing
            # ambiguous measurements must instead block this registry transaction.
            self.env.cr.execute(SQL('''SELECT 1 FROM %s WHERE active
                GROUP BY company_id, %s HAVING count(*) > 1 LIMIT 1''',
                SQL.identifier(self._table), SQL.identifier(resource)))
            if self.env.cr.fetchone():
                raise ValidationError(_('Existing duplicate active advisor configuration prevents upgrade. '
                    'Use the previous build to review and archive duplicate policies or profiles, then retry. '
                    'Preserve historical analyses and stock transactions.'))
        return result

    def _authorize(self):
        if not self.env.su and not self.env.user.has_group('gt_warehouse_slotting_advisor.group_manager'):
            raise AccessError(_('Only a Slotting Manager may change configuration.'))

    @api.model_create_multi
    def create(self, vals_list):
        self._authorize()
        if any(set(v) & {'create_uid','create_date','write_uid','write_date'} for v in vals_list):
            raise AccessError(_('Audit metadata is maintained by Odoo.'))
        self._lock_companies([v.get('company_id') or self.env.company.id for v in vals_list])
        try:
            with self.env.cr.savepoint():
                records = super().create(vals_list)
                records._validate_configuration()
        except UniqueViolation as exc:
            self._duplicate_configuration_error(exc)
        return records

    def write(self, vals):
        self._authorize()
        if set(vals) & {'create_uid','create_date','write_uid','write_date'}:
            raise AccessError(_('Audit metadata is maintained by Odoo.'))
        self._lock_companies(self.company_id.ids + ([vals['company_id']] if vals.get('company_id') else []))
        try:
            with self.env.cr.savepoint():
                result = super().write(vals)
                self._validate_configuration()
        except UniqueViolation as exc:
            self._duplicate_configuration_error(exc)
        return result

    def _duplicate_configuration_error(self, error):
        expected = {self._table + suffix for suffix in (
            '_active_warehouse_unique', '_active_location_unique', '_active_product_unique')}
        if error.diag.constraint_name in expected:
            raise ValidationError(_('An active profile already exists for this company and resource.')) from error
        raise error

    def unlink(self):
        self._authorize()
        return super().unlink()

    def _validate_configuration(self):
        for r in self:
            for name, field in r._fields.items():
                if field.type in ('float', 'monetary') and not field.compute and not math.isfinite(r[name]):
                    raise ValidationError(_('Measurements and assumptions must be finite numbers.'))
            if not self.env.su and r.company_id not in self.env.companies:
                raise AccessError(_('Company is outside your allowed companies.'))
            if 'warehouse_id' in r._fields and not self.env.su and r.warehouse_id not in self.env.user.slotting_warehouse_ids:
                raise AccessError(_('Warehouse is outside your assigned advisor scope.'))
            if 'warehouse_id' in r._fields and r.warehouse_id.company_id != r.company_id:
                raise ValidationError(_('Warehouse and company must match.'))
        self._check_company()

    def _unique_active(self, field):
        for r in self:
            if r.active and self.with_context(active_test=False).search_count([
                ('id', '!=', r.id), ('active', '=', True), ('company_id', '=', r.company_id.id),
                (field, '=', r[field].id)]):
                raise ValidationError(_('An active profile already exists for this company and resource.'))

    def _lock_companies(self, company_ids):
        # Acquire before inserting company foreign keys. Updating the version makes
        # an old REPEATABLE READ snapshot fail with 40001, including the very first
        # policy/profile in a company with no configured warehouse fence yet.
        # Odoo retries the whole request; no commit or isolated statement retry.
        for company_id in sorted(set(company_ids)):
            if not self.env.su and company_id not in self.env.companies.ids:
                raise AccessError(_('Company is outside your allowed companies.'))
            self.env.cr.execute('''UPDATE res_company SET slotting_configuration_version=
                COALESCE(slotting_configuration_version,0)+1 WHERE id=%s''', [company_id])


class Policy(models.Model):
    _name = 'gt.slotting.policy'
    _inherit = ['gt.slotting.configuration']
    _description = 'Warehouse slotting policy'
    _active_warehouse_unique = models.UniqueIndex('(company_id, warehouse_id) WHERE active',
        'An active policy already exists for this company and warehouse.')

    name = fields.Char(required=True)
    warehouse_id = fields.Many2one('stock.warehouse', required=True, check_company=True)
    picking_type_ids = fields.Many2many('stock.picking.type', string='Physical pick operation types', check_company=True, required=True)
    lookback_days = fields.Integer(default=90, required=True)
    analysis_working_days = fields.Integer(default=65, required=True)
    projection_working_days = fields.Integer(default=250, required=True)
    abc_a = fields.Float(default=80, required=True, string='A cumulative threshold (%)')
    abc_b = fields.Float(default=95, required=True, string='B cumulative threshold (%)')
    candidate_count = fields.Integer(default=3, required=True)
    minimum_benefit = fields.Monetary(default=1, currency_field='currency_id')
    maximum_payback_days = fields.Float(default=90)
    hourly_labor_cost = fields.Monetary(currency_field='currency_id')
    default_access_seconds = fields.Float(default=30, help='Estimated access assumption for later analyses; seconds per physical pick.')
    relocation_minutes = fields.Float(default=10)
    additional_expense = fields.Monetary(currency_field='currency_id')
    currency_id = fields.Many2one(related='company_id.currency_id', readonly=True)
    manager_id = fields.Many2one('res.users', required=True, default=lambda s: s.env.user, check_company=True)
    readiness = fields.Selection([('incomplete','Incomplete'),('ready','Ready')], compute='_compute_readiness')
    @api.depends('hourly_labor_cost')
    def _compute_readiness(self):
        for r in self:
            r.readiness = 'ready' if r.hourly_labor_cost > 0 else 'incomplete'
    scheduled_analysis = fields.Boolean(default=False, help='Optional advisory analysis only. The global scheduled action must also be explicitly enabled.')

    @api.constrains('company_id','warehouse_id','active','picking_type_ids','lookback_days','analysis_working_days','projection_working_days','abc_a','abc_b','candidate_count','minimum_benefit','maximum_payback_days','hourly_labor_cost','relocation_minutes','additional_expense','scheduled_analysis','manager_id','default_access_seconds')
    def _validate_configuration(self):
        super()._validate_configuration()
        self._unique_active('warehouse_id')
        for r in self:
            if not (0 < r.abc_a < r.abc_b < 100):
                raise ValidationError(_('ABC thresholds must satisfy 0 < A < B < 100.'))
            if min(r.lookback_days,r.analysis_working_days,r.projection_working_days) <= 0 or r.analysis_working_days > r.lookback_days:
                raise ValidationError(_('Working days must be positive and analysis working days cannot exceed lookback days.'))
            if r.default_access_seconds <= 0 or not 1 <= r.candidate_count <= 3 or r.minimum_benefit <= 0 or r.maximum_payback_days <= 0 or min(r.hourly_labor_cost,r.relocation_minutes,r.additional_expense) < 0:
                raise ValidationError(_('Invalid financial assumptions or candidate count.'))
            if not r.picking_type_ids or any(t.warehouse_id != r.warehouse_id or t.company_id != r.company_id for t in r.picking_type_ids):
                raise ValidationError(_('Select physical operation types belonging to this warehouse.'))
            if not r.manager_id.has_group('gt_warehouse_slotting_advisor.group_manager') or r.company_id not in r.manager_id.company_ids:
                raise ValidationError(_('Responsible manager must be a Slotting Manager authorized for this company.'))


class LocationProfile(models.Model):
    _name = 'gt.slotting.location.profile'
    _inherit = ['gt.slotting.configuration']
    _description = 'Rack and bin profile'
    _active_location_unique = models.UniqueIndex('(company_id, location_id) WHERE active',
        'An active profile already exists for this company and location.')
    _rec_name = 'location_id'

    warehouse_id = fields.Many2one('stock.warehouse', required=True, check_company=True)
    location_id = fields.Many2one('stock.location', required=True, check_company=True)
    profile_type = fields.Selection([('rack','Rack'),('bin','Bin')], required=True, default='bin')
    rack_id = fields.Many2one('gt.slotting.location.profile', check_company=True)
    destination_eligible = fields.Boolean()
    accessibility = fields.Selection([('easy','Easy'),('normal','Normal'),('difficult','Difficult'),('unknown','Unknown')], default='unknown', required=True)
    access_seconds = fields.Float(string='Access seconds per pick')
    length = fields.Float(string='Usable length (m)')
    width = fields.Float(string='Usable width (m)')
    height = fields.Float(string='Usable height (m)')
    volume = fields.Float(string='Usable volume (m³)')
    max_weight = fields.Float(string='Supported gross load (kg)')
    category_ids = fields.Many2many('product.category', string='Allowed product categories')
    mixing_policy = fields.Selection([('single','Single SKU'),('mixed','Mixed SKUs')], default='single', required=True)
    readiness = fields.Selection([('incomplete','Incomplete'),('ready','Ready')], compute='_compute_readiness')

    @api.depends('length','width','height','volume','max_weight','accessibility','access_seconds')
    def _compute_readiness(self):
        for r in self:
            r.readiness = 'ready' if min(r.length,r.width,r.height,r.volume,r.max_weight,r.access_seconds)>0 and r.accessibility != 'unknown' else 'incomplete'

    @api.constrains('company_id','warehouse_id','location_id','profile_type','rack_id','destination_eligible','active','length','width','height','volume','max_weight','access_seconds','accessibility')
    def _validate_configuration(self):
        super()._validate_configuration()
        self._unique_active('location_id')
        for r in self:
            loc = r.location_id
            if loc.company_id != r.company_id or not loc.parent_path or not r.warehouse_id.view_location_id.id in [int(x) for x in loc.parent_path.split('/') if x]:
                raise ValidationError(_('Location must explicitly belong to this company and warehouse hierarchy.'))
            if min(r.length,r.width,r.height,r.volume,r.max_weight,r.access_seconds)<0 or (min(r.length,r.width,r.height)>0 and r.volume > r.length*r.width*r.height+1e-9):
                raise ValidationError(_('Measurements must be nonnegative and usable volume cannot exceed dimensions.'))
            if r.profile_type == 'rack' and (loc.usage not in ('view','internal') or r.rack_id or r.destination_eligible):
                raise ValidationError(_('Racks must be internal or view parents and cannot be destinations or rack members.'))
            if r.profile_type == 'bin' and loc.usage != 'internal':
                raise ValidationError(_('Bins must be internal locations.'))
            if r.destination_eligible and (not r.active or not loc.active or self.env['stock.location'].with_context(active_test=False).search_count([('location_id','=',loc.id)]) or r.readiness != 'ready'):
                raise ValidationError(_('Eligible destinations must be active, complete leaf bins.'))
            if r.rack_id and (not r.rack_id.active or r.rack_id.profile_type != 'rack' or r.rack_id.warehouse_id != r.warehouse_id or r.rack_id.company_id != r.company_id or r.rack_id.location_id == loc or not loc.parent_path.startswith(r.rack_id.location_id.parent_path)):
                raise ValidationError(_('Rack membership must follow the same warehouse location hierarchy.'))
            if r.active and r.profile_type == 'rack':
                for other in self.search([('active','=',True),('profile_type','=','rack'),('id','!=',r.id),('warehouse_id','=',r.warehouse_id.id)]):
                    if loc.parent_path.startswith(other.location_id.parent_path) or other.location_id.parent_path.startswith(loc.parent_path):
                        raise ValidationError(_('Configured racks cannot overlap.'))
            members = self.search([('rack_id','=',r.id),('active','=',True)])
            if members and (not r.active or r.profile_type != 'rack' or any(m.company_id != r.company_id or m.warehouse_id != r.warehouse_id or m.location_id == loc or not m.location_id.parent_path.startswith(loc.parent_path) for m in members)):
                raise ValidationError(_('Remove active rack memberships before changing this rack.'))


class ProductProfile(models.Model):
    _name = 'gt.slotting.product.profile'
    _inherit = ['gt.slotting.configuration']
    _description = 'Product variant physical profile'
    _rec_name = 'product_id'
    _active_product_unique = models.UniqueIndex('(company_id, product_id) WHERE active',
        'An active profile already exists for this company and product.')

    product_id = fields.Many2one('product.product', required=True, check_company=True)
    storage_eligible = fields.Boolean()
    length = fields.Float(string='Unit length (m)')
    width = fields.Float(string='Unit width (m)')
    height = fields.Float(string='Unit height (m)')
    weight = fields.Float(string='Unit weight override (kg)', help='Explicit company-specific measurement per inventory unit.')
    volume = fields.Float(string='Unit volume override (m³)')
    physical_source = fields.Selection([('override','Company override'),('standard','Standard product')], default='override', required=True)
    effective_weight = fields.Float(compute='_compute_effective', string='Effective unit weight (kg)')
    effective_volume = fields.Float(compute='_compute_effective', string='Effective unit volume (m³)')

    @api.depends('physical_source','weight','volume','product_id.weight','product_id.volume')
    def _compute_effective(self):
        for r in self:
            if r.physical_source == 'standard':
                template = r.product_id.product_tmpl_id
                r.effective_weight = template._get_weight_uom_id_from_ir_config_parameter()._compute_quantity(r.product_id.weight, self.env.ref('uom.product_uom_kgm'), round=False)
                r.effective_volume = template._get_volume_uom_id_from_ir_config_parameter()._compute_quantity(r.product_id.volume, self.env.ref('uom.product_uom_cubic_meter'), round=False)
            else:
                r.effective_weight, r.effective_volume = r.weight, r.volume

    measurement_source = fields.Char()
    storage_requirement = fields.Selection([('ordinary','Ordinary'),('special','Special / unsupported'),('unknown','Unknown')], default='unknown', required=True)
    reviewed_date = fields.Date()
    readiness = fields.Selection([('incomplete','Incomplete'),('ready','Ready')], compute='_compute_readiness')

    @api.depends('length','width','height','effective_weight','effective_volume','measurement_source','storage_requirement','reviewed_date')
    def _compute_readiness(self):
        for r in self:
            r.readiness = 'ready' if min(r.length,r.width,r.height,r.effective_weight,r.effective_volume)>0 and r.measurement_source and r.reviewed_date and r.storage_requirement == 'ordinary' else 'incomplete'

    @api.constrains('company_id','product_id','active','length','width','height','weight','volume','storage_eligible','measurement_source','reviewed_date','storage_requirement','physical_source')
    def _validate_configuration(self):
        super()._validate_configuration()
        self._unique_active('product_id')
        for r in self:
            if min(r.length,r.width,r.height,r.weight,r.volume)<0 or (min(r.length,r.width,r.height)>0 and r.volume > r.length*r.width*r.height+1e-9):
                raise ValidationError(_('Measurements must be nonnegative and volume cannot exceed fixed-orientation dimensions.'))
            if r.storage_eligible and r.readiness != 'ready':
                raise ValidationError(_('Storage eligibility requires complete reviewed ordinary-storage measurements.'))


class SlottingUserScope(models.Model):
    _inherit = 'res.users'

    slotting_warehouse_ids = fields.Many2many('stock.warehouse', string='Authorized slotting warehouses', help='Explicit advisor scope; does not grant standard stock permissions.')

    def write(self, vals):
        if 'slotting_warehouse_ids' in vals and not self.env.su and not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only administrators may assign warehouse scope.'))
        result = super().write(vals)
        if 'slotting_warehouse_ids' in vals:
            # Odoo 20 caches evaluated access domains within the transaction.
            # Revocation must invalidate a domain evaluated before the scope change.
            self.env['ir.access']._clear_caches()
        return result

    @api.model_create_multi
    def create(self, vals_list):
        if any('slotting_warehouse_ids' in vals for vals in vals_list) and not self.env.su and not self.env.user.has_group('base.group_system'):
            raise AccessError(_('Only administrators may assign warehouse scope.'))
        return super().create(vals_list)
