"""Authorized snapshot analytics. No stock writes, calculation engine or shared cache."""
from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .obligations import Ledger


def _export_with_unknowns(records, field_paths, parent, is_toplevel):
    """Keep native ACL/related-field export checks; replace undefined display metrics.

    A temporary database-ID column preserves row identity across native relational
    expansions. It is removed before returning any exported data.
    """
    records.check_access('read')
    rows = parent([['.id']]+field_paths,_is_toplevel_call=is_toplevel)
    current = None
    result = []
    for row in rows:
        if row[0]:
            current = records.browse(int(row[0]))
        values = row[1:]
        unknown = current._unknown_export_fields() if current else set()
        for index,path in enumerate(field_paths):
            if len(path)==1 and path[0] in unknown:
                values[index] = records.env._('Not available')
        result.append(values)
    return result


class MeasurementReports(models.AbstractModel):
    _inherit = 'gt.slotting.measurement'

    def _store(self, run, live):
        obligations = self.env['gt.slotting.obligations']._collect(run)
        profiles = self.env['gt.slotting.product.profile'].search([
            ('company_id', '=', run.company_id.id), ('product_id', 'in', list({o['product_id'] for o in obligations}))])
        locations = self.env['stock.location'].with_context(active_test=False).search([
            ('id', 'child_of', run.warehouse_id.view_location_id.id)])
        ledger = Ledger(live, {p.product_id.id: p for p in profiles}, {l.id: l for l in locations}, obligations)
        for lid, row in live['bins'].items():
            row['measurements']['profile_type'] = self.env['gt.slotting.location.profile'].browse(row['profile_id']).profile_type if row['profile_id'] else None
            totals = ledger.snapshot(lid)['bin_totals']
            row['measurements']['reporting'] = dict(
                pending=totals.get('pending', dict(volume=0, weight=0)),
                committed=totals.get('approved', dict(volume=0, weight=0)),
                projected_volume=ledger.live['bins'][lid]['occupied_volume'],
                projected_weight=ledger.live['bins'][lid]['occupied_weight'],
                projected_complete=row['complete'] and not ledger.reasons(lid))
        for rid, row in live['racks'].items():
            projected = ledger.live['racks'][rid]['occupied_weight']
            row['measurements']['reporting'] = dict(projected_weight=projected,
                additional_weight=projected-row['occupied_weight'],
                projected_complete=row['complete'] and rid not in ledger.unknown_racks)
        return super()._store(run, live)


class OccupancyReport(models.Model):
    _inherit = 'gt.slotting.occupancy.line'

    volume_limit = fields.Float(compute='_compute_report', aggregator=False)
    weight_limit = fields.Float(compute='_compute_report', aggregator=False)
    remaining_volume = fields.Float(compute='_compute_report', aggregator=False)
    remaining_weight = fields.Float(compute='_compute_report', aggregator=False)
    volume_utilization = fields.Float(compute='_compute_report', aggregator=False)
    weight_utilization = fields.Float(compute='_compute_report', aggregator=False)
    pending_volume = fields.Float(compute='_compute_report', aggregator=False)
    committed_volume = fields.Float(compute='_compute_report', aggregator=False)
    projected_volume = fields.Float(compute='_compute_report', aggregator=False)
    projected_weight = fields.Float(compute='_compute_report', aggregator=False)
    projected_utilization = fields.Float(compute='_compute_report', aggregator=False)
    projected_complete = fields.Boolean(compute='_compute_report')
    capacity_note = fields.Char(compute='_compute_report')
    volume_capacity_known = fields.Boolean(compute='_compute_report')
    weight_capacity_known = fields.Boolean(compute='_compute_report')
    configured_bin = fields.Boolean(compute='_compute_configured_bin',store=True,index=True)

    @api.depends('measurements')
    def _compute_configured_bin(self):
        for r in self:
            r.configured_bin = (r.measurements or {}).get('profile_type') == 'bin'

    @api.depends('measurements', 'complete')
    def _compute_report(self):
        for r in self:
            m = r.measurements or {}
            p = m.get('reporting', {})
            r.volume_capacity_known = m.get('volume_limit') is not None
            r.weight_capacity_known = m.get('weight_limit') is not None
            for key in ('volume_limit', 'weight_limit', 'remaining_volume', 'remaining_weight', 'volume_utilization', 'weight_utilization'):
                r[key] = m.get(key) or 0
            r.pending_volume = p.get('pending', {}).get('volume', 0)
            r.committed_volume = p.get('committed', {}).get('volume', 0)
            r.projected_volume = p.get('projected_volume', 0)
            r.projected_weight = p.get('projected_weight', 0)
            r.projected_complete = bool(p.get('projected_complete'))
            r.projected_utilization = 100 * r.projected_volume / r.volume_limit if r.projected_complete and r.volume_limit > 0 else 0
            r.capacity_note = _('Known snapshot capacity') if r.projected_complete and r.volume_limit > 0 else _('Unknown / incomplete; numeric capacity values are not usable for decisions')

    def _unknown_export_fields(self):
        unknown = set()
        if not self.volume_capacity_known: unknown.update(('volume_limit','remaining_volume'))
        if not self.weight_capacity_known: unknown.update(('weight_limit','remaining_weight'))
        if not self.complete: unknown.update(('remaining_volume','remaining_weight'))
        if not self.complete or self.volume_limit<=0: unknown.add('volume_utilization')
        if not self.complete or self.weight_limit<=0: unknown.add('weight_utilization')
        if not self.projected_complete:
            unknown.update(('pending_volume','committed_volume','projected_volume','projected_weight','projected_utilization'))
        if self.volume_limit<=0: unknown.add('projected_utilization')
        return unknown

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        return _export_with_unknowns(self,fields,super()._export_rows,_is_toplevel_call)


class RackReport(models.Model):
    _inherit = 'gt.slotting.rack.line'

    weight_limit = fields.Float(compute='_compute_report', aggregator=False)
    projected_weight = fields.Float(compute='_compute_report', aggregator=False)
    additional_weight = fields.Float(compute='_compute_report', aggregator=False)
    remaining_weight = fields.Float(compute='_compute_report', aggregator=False)
    weight_utilization = fields.Float(compute='_compute_report', aggregator=False)
    projected_utilization = fields.Float(compute='_compute_report', aggregator=False)
    projected_complete = fields.Boolean(compute='_compute_report')
    descendant_count = fields.Integer(compute='_compute_report')
    capacity_note = fields.Char(compute='_compute_report')
    weight_capacity_known = fields.Boolean(compute='_compute_report')

    @api.depends('measurements', 'complete')
    def _compute_report(self):
        for r in self:
            m = r.measurements or {}
            p = m.get('reporting', {})
            r.weight_limit = m.get('weight_limit') or 0
            r.weight_capacity_known = m.get('weight_limit') is not None
            r.projected_weight = p.get('projected_weight', 0)
            r.additional_weight = p.get('additional_weight', 0)
            r.projected_complete = bool(p.get('projected_complete'))
            r.remaining_weight = r.weight_limit-r.projected_weight if r.projected_complete else 0
            r.weight_utilization = m.get('weight_utilization') or 0
            r.projected_utilization = 100*r.projected_weight/r.weight_limit if r.projected_complete and r.weight_limit > 0 else 0
            r.descendant_count = len(m.get('member_location_ids', []))
            r.capacity_note = _('Configured load estimate; not certified structural safety') if r.projected_complete else _('Unknown / incomplete load; utilization unavailable')

    def _unknown_export_fields(self):
        unknown = set()
        if not self.weight_capacity_known: unknown.update(('weight_limit','remaining_weight'))
        if not self.complete or self.weight_limit<=0: unknown.add('weight_utilization')
        if not self.projected_complete: unknown.update(('projected_weight','additional_weight','remaining_weight','projected_utilization'))
        if self.weight_limit<=0: unknown.add('projected_utilization')
        return unknown

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        return _export_with_unknowns(self,fields,super()._export_rows,_is_toplevel_call)


class ExecutionReport(models.Model):
    _inherit = 'gt.slotting.recommendation'

    transfer_state = fields.Selection(related='picking_id.state', compute_sudo=False, groups='stock.group_stock_user')
    transfer_created_at = fields.Datetime(related='picking_id.create_date', compute_sudo=False, string='Transfer created at', groups='stock.group_stock_user')
    transfer_completed_at = fields.Datetime(related='picking_id.date_done', compute_sudo=False, groups='stock.group_stock_user')
    approval_to_transfer_hours = fields.Float(compute='_compute_durations', aggregator=False, groups='stock.group_stock_user')
    transfer_to_completion_hours = fields.Float(compute='_compute_durations', aggregator=False, groups='stock.group_stock_user')
    approval_to_completion_hours = fields.Float(compute='_compute_durations', aggregator=False, groups='stock.group_stock_user')
    duration_note = fields.Char(compute='_compute_durations', groups='stock.group_stock_user')

    @api.depends('approved_at', 'picking_id.create_date', 'picking_id.date_done')
    def _compute_durations(self):
        for r in self:
            dates = (r.approved_at, r.transfer_created_at, r.transfer_completed_at)
            for key, a, b in (('approval_to_transfer_hours', dates[0], dates[1]),
                              ('transfer_to_completion_hours', dates[1], dates[2]),
                              ('approval_to_completion_hours', dates[0], dates[2])):
                r[key] = (b-a).total_seconds()/3600 if a and b else 0
            r.duration_note = _('Actual recorded timestamps') if all(dates) else _('Missing timestamps: affected durations are unavailable')

    def _workflow_write(self, values):
        result = super()._workflow_write(values)
        if 'workflow_state' in values:
            summaries = ['Slotting recommendation awaits approval','Approved slotting relocation awaits draft transfer',
                'Slotting relocation requires review','Review deferred slotting recommendation','Slotting relocation cancelled']
            keep = dict(approved='Approved slotting relocation awaits draft transfer',stale='Slotting relocation requires review',
                blocked='Slotting relocation requires review',deferred='Review deferred slotting recommendation')
            for r in self:
                self.env['mail.activity'].sudo().search([('res_model','=',r._name),('res_id','=',r.id),
                    ('summary','in',summaries),('summary','!=',keep.get(r.workflow_state,''))]).unlink()
                if not r.plan_id.recommendation_ids.filtered(lambda c:c.state=='recommended' and c.workflow_state=='pending'):
                    self.env['mail.activity'].sudo().search([('res_model','=','gt.slotting.plan'),('res_id','=',r.plan_id.id),
                        ('summary','=','Slotting recommendation awaits approval')]).unlink()
        return result

    def _unknown_export_fields(self):
        unknown = {'roi'} if not self.roi_defined else set()
        if self.state != 'recommended':
            unknown.update(('seconds_saved','labor_value','relocation_cost','net_benefit',
                            'payback'))
        if not self.snapshot_metrics_known:
            unknown.update(('projected_hours','daily_minutes','projected_hours_snapshot','daily_value_snapshot'))
        if not self.env.user.has_group('stock.group_stock_user'):
            return unknown
        dates = (self.approved_at, self.transfer_created_at, self.transfer_completed_at)
        return unknown | {key for key, a, b in (
            ('approval_to_transfer_hours', dates[0], dates[1]),
            ('transfer_to_completion_hours', dates[1], dates[2]),
            ('approval_to_completion_hours', dates[0], dates[2])) if not (a and b)}

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        return _export_with_unknowns(self, fields, super()._export_rows, _is_toplevel_call)


class Dashboard(models.AbstractModel):
    _name = 'gt.slotting.dashboard'
    _description = 'Authorized warehouse management analytics'

    @api.model
    def _authorize(self):
        if not self.env.user.has_group('gt_warehouse_slotting_advisor.group_viewer'):
            raise AccessError(_('Warehouse Slotting Viewer permission is required.'))
        self.env['gt.slotting.run'].check_access('read')

    @api.model
    def get_dashboard(self, filters=None):
        self._authorize()
        f = {} if filters is None else filters
        if not isinstance(f, dict) or set(f)-{'company_id','warehouse_id','run_id','plan_id','date_start','date_end','abc','category_id','workflow_state'}:
            raise ValidationError(_('Invalid dashboard filters.'))
        for key in ('company_id','warehouse_id','run_id','plan_id','category_id'):
            value = f.get(key)
            if value is not None and value is not False and (type(value) is not int or value <= 0):
                raise ValidationError(_('Filter record IDs must be positive integers.'))
        companies = self.env.companies & self.env.user.company_ids
        company = self.env['res.company'].browse(f.get('company_id')) if f.get('company_id') else self.env.company
        if company not in companies:
            raise AccessError(_('Company is outside your authorized scope.'))
        warehouses = self.env.user.with_context(active_test=False).slotting_warehouse_ids.filtered(lambda w: w.company_id == company)
        warehouses.check_access('read')
        latest = self.env['gt.slotting.run'].search([('company_id','=',company.id),('warehouse_id','in',warehouses.ids),
            ('state','=','completed')],order='finished_at desc,id desc',limit=1)
        configured = self.env['gt.slotting.policy'].search([('company_id','=',company.id),('warehouse_id','in',warehouses.ids)],limit=1)
        warehouse = self.env['stock.warehouse'].browse(f['warehouse_id']) if f.get('warehouse_id') else (latest.warehouse_id or configured.warehouse_id or warehouses[:1])
        if warehouse and warehouse not in warehouses:
            raise AccessError(_('Warehouse is outside your authorized scope.'))
        domain = [('company_id','=',company.id), ('warehouse_id','=',warehouse.id or 0), ('state','=','completed')]
        start, end = None, None
        for key in ('date_start','date_end'):
            if f.get(key):
                try:
                    d = fields.Date.to_date(f[key])
                except (ValueError, TypeError):
                    raise ValidationError(_('Invalid analysis date filter.'))
                if key == 'date_start':
                    start = d
                    domain.append(('date_start','>=',d))
                else:
                    end = d
                    domain.append(('date_end','<=',d))
        if start and end and start > end:
            raise ValidationError(_('Analysis start must precede its end.'))
        runs = self.env['gt.slotting.run'].search(domain, order='finished_at desc, id desc', limit=100)
        run = self.env['gt.slotting.run'].browse(f['run_id']) if f.get('run_id') else runs[:1]
        if run:
            run.check_access('read')
            if not self.env['gt.slotting.run'].search_count(domain+[('id','=',run.id)]):
                raise ValidationError(_('Select a completed analysis matching company, warehouse and dates.'))
        plans = self.env['gt.slotting.plan'].search([('run_id','=',run.id or 0)], order='revision desc', limit=100)
        plan = self.env['gt.slotting.plan'].browse(f['plan_id']) if f.get('plan_id') else plans[:1]
        if plan:
            plan.check_access('read')
            if plan.run_id != run:
                raise ValidationError(_('Planning revision must belong to the selected analysis.'))
        abc = f.get('abc')
        if abc and abc not in ('a','b','c','unclassified'):
            raise ValidationError(_('Invalid ABC classification.'))
        state = f.get('workflow_state')
        if state and state not in dict(self.env['gt.slotting.recommendation']._fields['workflow_state'].selection):
            raise ValidationError(_('Invalid recommendation state.'))
        if f.get('category_id'):
            if not run or not run.configuration.get('physical_pick_definition'):
                raise ValidationError(_('Historical category filtering is unavailable without captured category identities.'))
            if not self.env['gt.slotting.product.summary'].search_count([('run_id','=',run.id),('category_snapshot_id','=',f['category_id'])]):
                raise ValidationError(_('Select a product category captured in this analysis.'))
        result = dict(company_id=company.id, warehouse_id=warehouse.id or False, run_id=run.id or False,
            plan_id=plan.id or False, companies=[dict(id=c.id,name=c.name) for c in companies],
            warehouses=[dict(id=w.id,name=w.name if w.active else _('%s (archived)') % w.name) for w in warehouses],
            runs=[dict(id=r.id,name=r.name) for r in runs], plans=[dict(id=p.id,name=p.name) for p in plans],
            empty=not bool(run), kpis=[], abc=[], top_products=[], issues=[], financial=None,
            analysis_at=fields.Datetime.to_string(run.finished_at) if run else None,
            snapshot_at=fields.Datetime.to_string(run.snapshot_at) if run else None,
            plan_stock_snapshot_at=plan.snapshot.get('stock_snapshot_at') if plan else None,
            projection_days=plan.snapshot.get('policy',{}).get('projection_working_days') if plan else None,
            scope_note=_('Analysis snapshots; workflow states and active commitments are current. Refresh does not run analysis.'))
        if not run:
            return result
        summary_domain = [('run_id','=',run.id)]
        rec_domain = [('plan_id','=',plan.id or 0), ('workflow_state','!=','superseded')]
        if abc:
            summary_domain.append(('abc','=',abc))
            rec_domain.append(('abc','=',abc))
        if f.get('category_id'):
            summary_domain.append(('category_snapshot_id','=',f['category_id']))
            rec_domain.append(('category_snapshot_id','=',f['category_id']))
        if state:
            rec_domain.append(('workflow_state','=',state))
        summary = self.env['gt.slotting.product.summary']
        recs = self.env['gt.slotting.recommendation']
        def action(model, domain):
            return dict(type='ir.actions.act_window', res_model=model, view_mode='list,form', domain=domain)
        def card(key, label, value, model, domain, definition):
            result['kpis'].append(dict(key=key,label=label,value=value,action=action(model,domain),definition=definition))
        groups = summary._read_group(summary_domain,['abc'],['__count','events:sum'])
        products = sum(n for _,n,_ in groups)
        events = sum(n or 0 for _,_,n in groups)
        distribution = {cls:(count,picks) for cls,count,picks in groups}
        for cls in ('a','b','c','unclassified'):
            count,picks = distribution.get(cls,(0,0))
            result['abc'].append(dict(key=cls,name=cls.upper() if cls != 'unclassified' else _('Unclassified'),
                products=count,events=picks,product_share=100*count/products if products else None,
                event_share=100*picks/events if events else None,
                action=action(summary._name,summary_domain+[('abc','=',cls)])))
        card('products',_('Analyzed product variants'),products,summary._name,summary_domain,_('One summary per distinct product variant in this warehouse analysis.'))
        card('events',_('Physical pick events'),events,summary._name,summary_domain,_('Sum of warehouse product summaries; source-bin repeated totals are excluded.'))
        card('daily_events',_('Physical picks / working day'),events/run.working_days,summary._name,summary_domain,_('Physical pick events divided by the immutable analysis working days.'))
        bin_domain=[('run_id','=',run.id),('configured_bin','=',True)]
        snapshot_supported=bool(run.configuration.get('physical_pick_definition'))
        card('configured_bins',_('Configured storage bins (snapshot)'),self.env['gt.slotting.occupancy.line'].search_count(bin_domain) if snapshot_supported else None,'gt.slotting.occupancy.line',bin_domain,_('Configured bin profiles captured at analysis time. Legacy snapshots without profile-type metadata have an unavailable count.'))
        card('configured_racks',_('Configured parent racks (snapshot)'),len(run.rack_ids),'gt.slotting.rack.line',[('run_id','=',run.id)],_('Nonoverlapping configured parent rack snapshots in this analysis.'))
        fast_domain=rec_domain+[('abc','=','a'),('state','=','recommended'),('workflow_state','in',['pending','deferred'])]
        fast_products=recs._read_group(fast_domain,[],['product_id:count_distinct'])
        card('fast_movers',_('Class A variants with proposals'),fast_products[0][0] if fast_products else 0,recs._name,fast_domain,_('Distinct Class A variants with eligible proposed relocations in this revision. Several source-bin proposals can refer to the same product.'))
        workflow = dict(recs._read_group(rec_domain,['workflow_state'],['__count']))
        labels = dict(recs._fields['workflow_state'].selection)
        for key in ('pending','approved','transfer_created','in_progress','completed','stale','deferred','blocked'):
            d = rec_domain+[('workflow_state','=',key)]
            if key == 'pending':
                d.append(('state','=','recommended'))
            card(key, labels[key],recs.search_count(d),recs._name,d,_('Current workflow stage in the selected revision; completion requires verified full standard transfer execution.'))
        card('blocked_calculation',_('Physically or financially blocked proposals'),recs.search_count(rec_domain+[('state','=','blocked')]),recs._name,rec_domain+[('state','=','blocked')],_('Selected revision recommendations with blocked calculation eligibility.'))
        for model, rel in (('gt.slotting.occupancy.line','occupancy_ids'),('gt.slotting.rack.line','rack_ids')):
            counts = self.env[model]._read_group([('run_id','=',run.id)],['readiness'],['__count'])
            for readiness, count in counts:
                card(model+readiness, (_('Locations: ') if rel=='occupancy_ids' else _('Racks: '))+dict(self.env[model]._fields['readiness'].selection)[readiness],count,model,
                     [('run_id','=',run.id),('readiness','=',readiness)],_('Physical occupancy at the displayed stock snapshot time; unknown measurements remain incomplete.'))
        bins = run.occupancy_ids.filtered('configured_bin')
        valid = bins.filtered(lambda b:b.complete and (b.measurements or {}).get('volume_limit',0))
        capacity = sum(b.measurements['volume_limit'] for b in valid)
        unprofiled_stock=run.occupancy_ids.filtered(lambda b:not b.configured_bin and b.product_count>0)
        result['capacity'] = dict(volume_utilization=100*sum(valid.mapped('occupied_volume'))/capacity if capacity and snapshot_supported else None,
            complete=snapshot_supported and len(valid)==len(bins) and not unprofiled_stock,
            known_bins=len(valid) if snapshot_supported else None,total_bins=len(bins) if snapshot_supported else None,
            unprofiled_stock_locations=len(unprofiled_stock) if snapshot_supported else None)
        result['readiness'] = dict(product_ready=run.configuration.get('product_profile_ready'),
            product_total=run.configuration.get('product_profile_total'),bin_ready=run.configuration.get('bin_profile_ready'),
            bin_total=run.configuration.get('bin_profile_total'))
        commitment_domain = [('company_id','=',company.id),('warehouse_id','=',warehouse.id),('state','in',['active','linked'])]
        card('commitments',_('Active capacity commitments (live)'),self.env['gt.slotting.commitment'].search_count(commitment_domain),'gt.slotting.commitment',commitment_domain,_('Current approved obligations, across analysis runs; these are advisory capacity commitments, not physical reservations.'))
        result['categories'] = [dict(id=i,name=n) for i,n in summary._read_group([('run_id','=',run.id),('category_snapshot_id','>',0)],['category_snapshot_id','category_name'],[])]
        result['states'] = [dict(key=k,name=v) for k,v in labels.items()]
        result['top_products'] = summary.search(summary_domain,order='events desc, id',limit=10).read(['product_id','events','abc'])
        issue_model=self.env['gt.slotting.exception']
        issue_labels=dict(issue_model._fields['code'].selection)
        def issue_group(code):
            if code.startswith(('MISSING_','INVALID_')): return self.env._('Configuration')
            if code in ('NO_PICK_HISTORY','INSUFFICIENT_PICK_HISTORY'): return self.env._('History coverage')
            if code in ('NEGATIVE_STOCK','UNKNOWN_PACKAGE_OCCUPANCY','UNKNOWN_PHYSICAL_LOAD','INCOMPLETE_OCCUPANCY','BIN_OVER_CAPACITY','RACK_OVER_CAPACITY'): return self.env._('Inventory data and capacity')
            return self.env._('Operational restriction')
        result['issues'] = [dict(code=c,label=issue_labels.get(c,c),group=issue_group(c),count=n,
            action=action('gt.slotting.exception',[('run_id','=',run.id),('code','=',c)]))
            for c,n in issue_model._read_group([('run_id','=',run.id)],['code'],['__count'])]
        financial_codes={'INVALID_FINANCIAL_ASSUMPTIONS','NON_POSITIVE_DAILY_BENEFIT','NON_POSITIVE_NET_BENEFIT','MINIMUM_BENEFIT_NOT_MET','MAXIMUM_PAYBACK_EXCEEDED'}
        financial_issues={}
        for codes,n in recs._read_group(rec_domain+[('state','=','blocked')],['blocking_codes'],['__count']):
            for code in set((codes or '').split()) & financial_codes:
                count,combinations=financial_issues.setdefault(code,[0,[]])
                financial_issues[code][0]+=n
                combinations.append(codes)
        for code,(count,combinations) in sorted(financial_issues.items()):
            result['issues'].append(dict(code='planning:'+code,label=code.replace('_',' ').capitalize(),
                group=_('Financial eligibility'),count=count,action=action(recs._name,rec_domain+[('blocking_codes','in',combinations)])))
        if plan:
            financial = {}
            stages = dict(proposed=[('workflow_state','in',['pending','deferred'])],
                approved=[('workflow_state','in',['approved','transfer_created','in_progress'])],
                completed=[('workflow_state','=','completed')])
            for stage, extra in stages.items():
                stage_domain = rec_domain+[('state','=','recommended')]+extra
                totals = recs._read_group(stage_domain,[],['labor_value:sum','relocation_cost:sum','net_benefit:sum','projected_hours_snapshot:sum','daily_value_snapshot:sum'])
                labor,cost,net,hours,daily = totals[0] if totals else (0,0,0,0,0)
                known = not recs.search_count(stage_domain+[('snapshot_metrics_known','=',False)])
                days = result['projection_days']
                financial[stage] = dict(labor_value=labor or 0, relocation_cost=cost or 0, net_benefit=net or 0,
                    payback=cost/daily if daily and known else None,
                    projected_hours=hours if known else None,
                    action=action(recs._name,stage_domain))
            result['financial'] = dict(currency=plan.currency_id.name, stages=financial,
                label=_('Estimated benefits only; completed relocation estimates are not measured labor savings.'))
        return result


class SummaryCategory(models.Model):
    _inherit = 'gt.slotting.product.summary'
    category_snapshot_id = fields.Integer(index=True, help='Category identity captured when analysis was generated; zero means legacy unknown.')


class RecommendationCategory(models.Model):
    _inherit = 'gt.slotting.recommendation'
    category_snapshot_id = fields.Integer(index=True)
    projected_hours_snapshot = fields.Float(string='Projected labor hours (snapshot)')
    daily_value_snapshot = fields.Float(string='Daily estimated labor value (snapshot)')
    snapshot_metrics_known = fields.Boolean(help='False on legacy rows without independently stored raw portfolio measures.')
    labor_value = fields.Monetary(currency_field='currency_id',aggregator=False)
    relocation_cost = fields.Monetary(currency_field='currency_id',aggregator=False)
    net_benefit = fields.Monetary(currency_field='currency_id',aggregator=False)


class PlanActivities(models.Model):
    _name = 'gt.slotting.plan'
    _inherit = ['gt.slotting.plan','mail.thread','mail.activity.mixin']
    labor_value = fields.Monetary(currency_field='currency_id',aggregator=False)
    relocation_cost = fields.Monetary(currency_field='currency_id',aggregator=False)
    net_benefit = fields.Monetary(currency_field='currency_id',aggregator=False)


class CandidateReport(models.Model):
    _inherit = 'gt.slotting.candidate'
    labor_value = fields.Monetary(currency_field='currency_id',aggregator=False)
    relocation_cost = fields.Monetary(currency_field='currency_id',aggregator=False)
    net_benefit = fields.Monetary(currency_field='currency_id',aggregator=False)

    def _unknown_export_fields(self):
        return {'roi'} if not self.roi_defined else set()

    def _export_rows(self, fields, *, _is_toplevel_call=True):
        return _export_with_unknowns(self, fields, super()._export_rows, _is_toplevel_call)


class RunActivities(models.Model):
    _name = 'gt.slotting.run'
    _inherit = ['gt.slotting.run','mail.thread','mail.activity.mixin']

    def _action_run_transaction(self):
        result = super()._action_run_transaction()
        policy = self.policy_id
        manager = policy.manager_id
        if (self.state == 'completed' and policy.notify_manager and manager.active
                and manager.has_group('gt_warehouse_slotting_advisor.group_manager')
                and self.company_id in manager.company_ids and self.warehouse_id in manager.slotting_warehouse_ids):
            capacity_alerts = len(self.exception_ids.filtered(
                lambda e: e.code in ('BIN_OVER_CAPACITY', 'RACK_OVER_CAPACITY')))
            summary = (_('Warehouse analysis complete; %s capacity exceptions require review') % capacity_alerts
                if capacity_alerts else _('Warehouse analysis complete; review results and capacity exceptions'))
            self.sudo().with_context({}).activity_schedule('mail.mail_activity_data_todo',user_id=manager.id,
                summary=summary)
        return result


class WarehouseSummaryReport(models.AbstractModel):
    _name = 'report.gt_warehouse_slotting_advisor.warehouse_summary'
    _description = 'Authorized printable warehouse improvement summary'

    @api.model
    def _get_report_values(self, docids, data=None):
        if not isinstance(docids,list) or not docids or len(docids)>20 or any(type(i) is not int or i<=0 for i in docids):
            raise ValidationError(_('Select between one and twenty authorized analyses.'))
        dashboard=self.env['gt.slotting.dashboard']
        dashboard._authorize()
        runs=self.env['gt.slotting.run'].browse(docids)
        runs.check_access('read')
        metrics=[dashboard.get_dashboard(dict(company_id=r.company_id.id,warehouse_id=r.warehouse_id.id,run_id=r.id)) for r in runs]
        return dict(doc_ids=docids,doc_model='gt.slotting.run',docs=runs,metrics=metrics)
