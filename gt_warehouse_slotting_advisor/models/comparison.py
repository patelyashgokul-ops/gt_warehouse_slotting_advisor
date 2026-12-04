"""Fixed-cohort, baseline-demand-weighted estimated effort comparisons."""
from markupsafe import Markup

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError


def effort_metrics(baseline_events, followup_events, baseline_seconds, followup_seconds, baseline_days, followup_days):
    """Pure arithmetic; arguments are already validated cohort totals."""
    bavg = baseline_seconds/baseline_events if baseline_events else None
    favg = followup_seconds/followup_events if followup_events else None
    bdaily = baseline_seconds/baseline_days
    fdaily = followup_seconds/followup_days
    return dict(baseline_events=baseline_events, followup_events=followup_events,
        baseline_daily_events=baseline_events/baseline_days, followup_daily_events=followup_events/followup_days,
        baseline_seconds_per_pick=bavg, followup_seconds_per_pick=favg,
        baseline_daily_seconds=bdaily, followup_daily_seconds=fdaily,
        effort_per_pick_improvement=100*(bavg-favg)/bavg if bavg and favg is not None else None,
        daily_effort_improvement=100*(bdaily-fdaily)/bdaily if bdaily else None)


class Comparison(models.Model):
    _name = 'gt.slotting.comparison'
    _inherit = 'gt.slotting.plan.snapshot'
    _description = 'Immutable estimated picking effort comparison'
    _order = 'id desc'

    name = fields.Char(required=True)
    baseline_id = fields.Many2one('gt.slotting.run', required=True, check_company=True, ondelete='restrict')
    followup_id = fields.Many2one('gt.slotting.run', required=True, check_company=True, ondelete='restrict')
    recommendation_ids = fields.Many2many('gt.slotting.recommendation')
    line_ids = fields.One2many('gt.slotting.comparison.line','comparison_id')
    generated_by = fields.Many2one('res.users', required=True)
    generated_at = fields.Datetime(required=True)
    status = fields.Selection([('comparable','Comparable estimated effort')], required=True)
    methodology = fields.Text(required=True)
    warnings = fields.Text()
    included_products = fields.Integer()
    baseline_events = fields.Integer()
    followup_events = fields.Integer()
    baseline_daily_events = fields.Float(aggregator=False)
    followup_daily_events = fields.Float(aggregator=False)
    baseline_seconds_per_pick = fields.Float(aggregator=False)
    followup_seconds_per_pick = fields.Float(aggregator=False)
    baseline_daily_seconds = fields.Float(aggregator=False)
    followup_daily_seconds = fields.Float(aggregator=False)
    effort_per_pick_improvement = fields.Float(aggregator=False)
    daily_effort_improvement = fields.Float(aggregator=False)
    normalized_daily_seconds_saved = fields.Float(aggregator=False)
    normalized_improvement = fields.Float(aggregator=False)
    effort_chart = fields.Html(compute='_compute_effort_chart', string='Estimated access effort comparison')

    @api.depends('baseline_seconds_per_pick', 'followup_seconds_per_pick')
    def _compute_effort_chart(self):
        for comparison in self:
            values = (comparison.baseline_seconds_per_pick, comparison.followup_seconds_per_pick)
            maximum = max(values) or 1
            rows = []
            for label, value in zip((_('Baseline'), _('Follow-up')), values):
                rows.append(Markup(
                    '<div class="wsa_effort_row"><strong>%s</strong>'
                    '<div class="wsa_effort_track"><span style="width:%.4f%%"></span></div>'
                    '<span>%.2f %s</span></div>') % (label, 100 * value / maximum, value, _('seconds per physical pick')))
            comparison.effort_chart = Markup(
                '<div class="o_slotting_comparison_chart"><h3>%s</h3>%s<p>%s</p></div>') % (
                    _('Estimated access seconds per physical pick'), Markup('').join(rows),
                    _('Each window uses its observed event mix. The normalized improvement below fixes baseline product demand. Configured access times are estimates, not measured picking durations.'))

    @api.model
    def _prepare(self, baseline, followup, recommendations):
        baseline._authorize()
        followup._authorize()
        baseline.ensure_one()
        followup.ensure_one()
        recommendations.check_access('read')
        if baseline.state != 'completed' or followup.state != 'completed':
            raise ValidationError(_('Comparison unavailable: both analyses must be completed.'))
        if baseline.company_id != followup.company_id or baseline.warehouse_id != followup.warehouse_id:
            raise ValidationError(_('Comparison unavailable: use the same company and warehouse.'))
        if baseline.date_end >= followup.date_start or min(baseline.working_days,followup.working_days) <= 0:
            raise ValidationError(_('Comparison unavailable: use nonoverlapping chronological windows and positive working days.'))
        bconf, fconf = baseline.configuration, followup.configuration
        if not bconf.get('physical_pick_definition') or bconf.get('physical_pick_definition') != fconf.get('physical_pick_definition'):
            raise ValidationError(_('Comparison unavailable: compatible physical pick definitions were not captured.'))
        for key in ('operation_types','operation_scope','timezone','hourly_labor_cost','currency_id'):
            if bconf.get(key) != fconf.get(key):
                raise ValidationError(_('Comparison requires review: incompatible operation, timezone or financial assumptions.'))
        if sorted(baseline.source_scope) != sorted(followup.source_scope):
            raise ValidationError(_('Comparison requires review: physical source scope changed.'))
        if not recommendations or len(recommendations.product_id) != len(recommendations):
            raise ValidationError(_('Select one verified completed relocation per product in a fixed cohort.'))
        b_end = baseline._utc_boundaries()[1]
        f_start = followup._utc_boundaries()[0]
        for rec in recommendations:
            if rec.company_id != baseline.company_id or rec.warehouse_id != baseline.warehouse_id or rec.workflow_state != 'completed':
                raise ValidationError(_('Only completed relocations in this warehouse may be compared.'))
            rec.picking_id.check_access('read')
            rec.picking_id.move_ids.check_access('read')
            rec.picking_id.move_line_ids.check_access('read')
            rec.picking_id._slotting_integrity(done=True)
            if not rec.executed_at or rec.executed_at != rec.picking_id.date_done or not b_end <= rec.picking_id.date_done < f_start:
                raise ValidationError(_('All included transfers must complete after baseline and before follow-up begins.'))
            if rec.source_id.id not in baseline.source_scope or rec.destination_id.id not in followup.source_scope:
                raise ValidationError(_('Relocation locations must belong to the common analyzed source scope.'))
        bp, fp = bconf.get('location_profiles',{}), fconf.get('location_profiles',{})
        if not bp or bp != fp:
            raise ValidationError(_('Comparison requires review: accessibility or physical layout assumptions changed or are unknown.'))
        b_lines = self.env['gt.slotting.velocity.line'].search([('run_id','=',baseline.id),('product_id','in',recommendations.product_id.ids)])
        f_lines = self.env['gt.slotting.velocity.line'].search([('run_id','=',followup.id),('product_id','in',recommendations.product_id.ids)])
        rows = []
        for product in recommendations.product_id:
            if (not bconf.get('product_semantics',{}).get(str(product.id)) or
                    bconf['product_semantics'].get(str(product.id)) != fconf.get('product_semantics',{}).get(str(product.id))):
                raise ValidationError(_('Comparison unavailable: captured inventory UoM semantics are unknown or incompatible.'))
            bl = b_lines.filtered(lambda l:l.product_id==product)
            fl = f_lines.filtered(lambda l:l.product_id==product)
            if not bl or not fl or any(l.history_status != 'reliable' for l in bl|fl) or not sum(bl.mapped('events')) or not sum(fl.mapped('events')):
                raise ValidationError(_('Comparison unavailable: every cohort product needs reliable positive picking history in both windows.'))
            if len((bl|fl).uom_id) != 1:
                raise ValidationError(_('Comparison unavailable: inventory UoM changed.'))
            def seconds(lines):
                value = 0
                for l in lines:
                    p = bp.get(str(l.location_id.id),{})
                    if p.get('accessibility') == 'unknown' or p.get('access_seconds',0) <= 0:
                        raise ValidationError(_('Comparison unavailable: reliable source accessibility is missing.'))
                    value += l.events*p['access_seconds']
                return value
            be, fe = sum(bl.mapped('events')), sum(fl.mapped('events'))
            bs, fs = seconds(bl), seconds(fl)
            metrics = effort_metrics(be,fe,bs,fs,baseline.working_days,followup.working_days)
            metrics['normalized_daily_seconds_saved'] = be/baseline.working_days*(bs/be-fs/fe)
            rows.append(dict(product_id=product.id, uom_id=bl.uom_id.id, **metrics))
        totals = effort_metrics(sum(r['baseline_events'] for r in rows),sum(r['followup_events'] for r in rows),
            sum(r['baseline_daily_seconds'] for r in rows)*baseline.working_days,
            sum(r['followup_daily_seconds'] for r in rows)*followup.working_days,baseline.working_days,followup.working_days)
        totals['normalized_daily_seconds_saved'] = sum(r['normalized_daily_seconds_saved'] for r in rows)
        totals['normalized_improvement'] = 100*totals['normalized_daily_seconds_saved']/totals['baseline_daily_seconds'] if totals['baseline_daily_seconds'] else None
        return totals, rows

    @api.model
    def _generate(self, baseline, followup, recommendations):
        with self.env.cr.savepoint():
            totals, rows = self._prepare(baseline,followup,recommendations)
            result = self._insert(baseline,[dict(name='%s → %s' % (baseline.name,followup.name),
                baseline_id=baseline.id,followup_id=followup.id,recommendation_ids=[(6,0,recommendations.ids)],
                generated_by=self.env.uid,generated_at=fields.Datetime.now(),status='comparable',
                included_products=len(rows), **totals,
                methodology=_('Estimated effort = physical pick events × snapshot access seconds. Fixed cohort. Normalized saving = sum per product of baseline daily events × (baseline average access seconds − follow-up average access seconds). Percent uses baseline cohort daily estimated effort. Demand mix is fixed to baseline.'),
                warnings=_('Configured access seconds are estimates, not measured employee cycle durations. This comparison does not establish causation. Strict cohort: all selected products must have valid history; no product is silently excluded.'),
                snapshot=dict(baseline_configuration=baseline.configuration,followup_configuration=followup.configuration,
                    baseline_dates=[str(baseline.date_start),str(baseline.date_end)],followup_dates=[str(followup.date_start),str(followup.date_end)],
                    baseline_working_days=baseline.working_days,followup_working_days=followup.working_days,
                    relocation_ids=recommendations.ids,metrics=totals,lines=rows))])
            self.env['gt.slotting.comparison.line']._insert(baseline,[dict(comparison_id=result.id,
                product_id=r['product_id'],snapshot=r,baseline_events=r['baseline_events'],followup_events=r['followup_events'],
                baseline_seconds_per_pick=r['baseline_seconds_per_pick'],followup_seconds_per_pick=r['followup_seconds_per_pick'],
                normalized_daily_seconds_saved=r['normalized_daily_seconds_saved']) for r in rows])
            self.env['gt.slotting.audit']._emit(baseline,'COMPARISON_GENERATED',data=dict(
                comparison_id=result.id,followup_run_id=followup.id,product_count=len(rows)))
            return result


class ComparisonLine(models.Model):
    _name = 'gt.slotting.comparison.line'
    _inherit = 'gt.slotting.plan.snapshot'
    _description = 'Fixed comparison product cohort snapshot'
    comparison_id = fields.Many2one('gt.slotting.comparison',required=True,check_company=True,ondelete='restrict')
    product_id = fields.Many2one('product.product',required=True,check_company=True)
    baseline_events = fields.Integer()
    followup_events = fields.Integer()
    baseline_seconds_per_pick = fields.Float(aggregator=False)
    followup_seconds_per_pick = fields.Float(aggregator=False)
    normalized_daily_seconds_saved = fields.Float()


class ComparisonWizard(models.TransientModel):
    _name = 'gt.slotting.comparison.wizard'
    _description = 'Validate comparable warehouse analysis windows'
    warehouse_id = fields.Many2one('stock.warehouse',required=True)
    baseline_id = fields.Many2one('gt.slotting.run',required=True)
    followup_id = fields.Many2one('gt.slotting.run',required=True)
    recommendation_ids = fields.Many2many('gt.slotting.recommendation',required=True)
    validation = fields.Text(readonly=True)

    def _validate(self):
        self.ensure_one()
        self.check_access('write')
        if self.warehouse_id != self.baseline_id.warehouse_id or self.warehouse_id != self.followup_id.warehouse_id:
            raise ValidationError(_('Both analyses must match the selected warehouse.'))
        return self.env['gt.slotting.comparison']._prepare(self.baseline_id,self.followup_id,self.recommendation_ids)

    def action_validate(self):
        totals, rows = self._validate()
        self.write({'validation':_('Comparable cohort: %s products. Estimated normalized seconds saved per day: %s. Review assumptions before generation.') % (len(rows),round(totals['normalized_daily_seconds_saved'],4))})
        return dict(type='ir.actions.act_window',res_model=self._name,res_id=self.id,view_mode='form',target='new')

    def action_generate(self):
        self._validate()
        comparison = self.env['gt.slotting.comparison']._generate(self.baseline_id,self.followup_id,self.recommendation_ids)
        return dict(type='ir.actions.act_window',res_model=comparison._name,res_id=comparison.id,view_mode='form')
