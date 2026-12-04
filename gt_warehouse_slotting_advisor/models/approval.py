"""Controlled decisions. No public context flag authorizes a service write."""
import logging
import uuid

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError
from odoo.fields import Domain

from .planning import Protected

_logger = logging.getLogger(__name__)
ACTIVE = ('active', 'linked')


class Audit(models.Model):
    _name = 'gt.slotting.audit'
    _description = 'Application protected slotting event'
    _order = 'id desc'
    _check_company_auto = True

    company_id = fields.Many2one('res.company', required=True, index=True)
    warehouse_id = fields.Many2one('stock.warehouse', required=True, check_company=True, index=True)
    run_id = fields.Many2one('gt.slotting.run', check_company=True, ondelete='restrict')
    plan_id = fields.Many2one('gt.slotting.plan', check_company=True, ondelete='restrict')
    recommendation_id = fields.Many2one('gt.slotting.recommendation', check_company=True, ondelete='restrict', index=True)
    revision = fields.Integer()
    commitment_id = fields.Many2one('gt.slotting.commitment', check_company=True, ondelete='restrict')
    picking_id = fields.Many2one('stock.picking', check_company=True, ondelete='restrict')
    event_type = fields.Char(required=True, index=True)
    actor_id = fields.Many2one('res.users', required=True, ondelete='restrict')
    occurred_at = fields.Datetime(required=True)
    previous_state = fields.Char()
    new_state = fields.Char()
    reason = fields.Text()
    data = fields.Json()
    operation_id = fields.Char(required=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Audit events can only be created by controlled business services.'))

    def write(self, vals):
        raise AccessError(_('Audit history cannot be edited.'))

    def unlink(self):
        raise AccessError(_('Audit history cannot be deleted.'))

    @api.model
    def _emit(self, record, event, previous=None, reason=None, data=None, actor=None):
        # Private method: only vetted service call sites. Elevation supplies append-only
        # storage, never arbitrary business permission or public record access.
        rec = record if record._name == 'gt.slotting.recommendation' else None
        plan = rec.plan_id if rec else record if record._name == 'gt.slotting.plan' else None
        run = plan.run_id if plan else record
        clean = self.sudo().with_context({})
        return super(Audit, clean).create(dict(company_id=record.company_id.id,
            warehouse_id=record.warehouse_id.id, run_id=run.id, plan_id=plan.id if plan else False,
            recommendation_id=rec.id if rec else False, revision=plan.revision if plan else 0,
            commitment_id=rec.commitment_id.id if rec else False,
            picking_id=rec.picking_id.id if rec else False, event_type=event,
            actor_id=actor or self.env.uid, occurred_at=fields.Datetime.now(),
            previous_state=previous, new_state=rec.workflow_state if rec else record.state,
            reason=reason, data=data or {}, operation_id=str(uuid.uuid4())))


class Commitment(models.Model):
    _name = 'gt.slotting.commitment'
    _description = 'Approved full-source capacity obligation'
    _check_company_auto = True
    _rec_name = 'recommendation_id'

    recommendation_id = fields.Many2one('gt.slotting.recommendation', required=True, check_company=True, ondelete='restrict', index=True)
    revision = fields.Integer(required=True)
    company_id = fields.Many2one('res.company', required=True, index=True)
    warehouse_id = fields.Many2one('stock.warehouse', required=True, check_company=True, index=True)
    product_id = fields.Many2one('product.product', required=True, check_company=True, ondelete='restrict')
    uom_id = fields.Many2one('uom.uom', required=True, ondelete='restrict')
    source_id = fields.Many2one('stock.location', required=True, check_company=True, ondelete='restrict')
    destination_id = fields.Many2one('stock.location', required=True, check_company=True, ondelete='restrict')
    source_rack_id = fields.Many2one('gt.slotting.location.profile', check_company=True, ondelete='restrict')
    destination_rack_id = fields.Many2one('gt.slotting.location.profile', check_company=True, ondelete='restrict')
    quantity = fields.Float(required=True)
    volume = fields.Float(required=True)
    weight = fields.Float(required=True)
    rack_weight = fields.Float(string='Additional rack load (kg)')
    picking_id = fields.Many2one('stock.picking', check_company=True, ondelete='restrict')
    state = fields.Selection([(v, v.title()) for v in ('active', 'linked', 'fulfilled', 'released', 'cancelled')], required=True, index=True)
    released_by = fields.Many2one('res.users', ondelete='restrict')
    released_at = fields.Datetime()
    release_reason = fields.Text()
    _one_revision = models.Constraint('UNIQUE(recommendation_id)', 'A recommendation has exactly one commitment history.')
    _one_source = models.UniqueIndex("(company_id, warehouse_id, product_id, source_id) WHERE state IN ('active','linked')", 'This source SKU is already committed.')

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Only approval may create a capacity commitment.'))

    def write(self, vals):
        raise AccessError(_('Commitments are maintained by the relocation lifecycle.'))

    def unlink(self):
        raise AccessError(_('Commitment history cannot be deleted.'))

    @api.model
    def _acquire(self, rec, evidence):
        rec._decision_authorize()
        cap = evidence['physical']
        profiles = {p.location_id.id:p for p in self.env['gt.slotting.location.profile'].with_context(active_test=True).search([
            ('company_id','=',rec.company_id.id),('location_id','in',[rec.source_id.id,rec.destination_id.id])])}
        source_rack = profiles[rec.source_id.id].rack_id
        destination_rack = profiles[rec.destination_id.id].rack_id
        return super(Commitment, self.sudo().with_context({})).create(dict(
            recommendation_id=rec.id, revision=rec.plan_id.revision, company_id=rec.company_id.id,
            warehouse_id=rec.warehouse_id.id, product_id=rec.product_id.id, uom_id=rec.product_id.uom_id.id,
            source_id=rec.source_id.id, destination_id=rec.destination_id.id, quantity=rec.quantity,
            source_rack_id=source_rack.id, destination_rack_id=destination_rack.id,
            rack_weight=0 if source_rack==destination_rack else cap['required_weight'],
            volume=cap['required_volume'], weight=cap['required_weight'], state='active'))

    def _change(self, values):
        return super(Commitment, self.sudo().with_context({})).write(values)


class RecommendationApproval(models.Model):
    _name = 'gt.slotting.recommendation'
    _inherit = ['gt.slotting.recommendation', 'mail.thread', 'mail.activity.mixin']

    workflow_state = fields.Selection([(v, v.replace('_', ' ').title()) for v in (
        'pending', 'approved', 'transfer_created', 'in_progress', 'completed', 'rejected',
        'deferred', 'stale', 'blocked', 'cancelled', 'superseded')], default='pending', required=True, index=True, copy=False)
    commitment_id = fields.Many2one('gt.slotting.commitment', check_company=True, ondelete='restrict', copy=False)
    picking_id = fields.Many2one('stock.picking', check_company=True, ondelete='restrict', copy=False)
    approved_by = fields.Many2one('res.users', ondelete='restrict', copy=False)
    approved_at = fields.Datetime(copy=False)
    approval_evidence = fields.Json(copy=False)
    validation_evidence = fields.Json(copy=False)
    validation_at = fields.Datetime(copy=False)
    decision_reason = fields.Text(copy=False)
    decided_by = fields.Many2one('res.users', ondelete='restrict', copy=False)
    decided_at = fields.Datetime(copy=False)
    review_date = fields.Date(copy=False)
    executed_at = fields.Datetime(copy=False)
    executed_by = fields.Many2one('res.users', ondelete='restrict', copy=False)
    actual_quantity = fields.Float(copy=False)
    uom_id = fields.Many2one('uom.uom', compute='_compute_review_details')
    age_days = fields.Integer(compute='_compute_review_details')
    my_warehouse = fields.Boolean(compute='_compute_review_details', search='_search_my_warehouse')
    audit_ids = fields.One2many('gt.slotting.audit', 'recommendation_id')

    def _compute_review_details(self):
        for rec in self:
            rec.uom_id = (rec.snapshot.get('product') or {}).get('uom_id')
            rec.age_days = max(0, (fields.Datetime.now() - rec.plan_id.generated_at).days)
            rec.my_warehouse = rec.warehouse_id in self.env.user.slotting_warehouse_ids

    @api.model
    def _search_my_warehouse(self, operator, value):
        if operator == 'in':
            value = True in value
        return Domain('warehouse_id', 'in' if value else 'not in', self.env.user.slotting_warehouse_ids.ids)

    def _workflow_write(self, values):
        # Skip immutable snapshot write override only at private lifecycle call sites.
        return super(Protected, self).write(values)

    def _decision_authorize(self, manager=True):
        self.ensure_one()
        self.check_access('read')
        group = 'group_manager' if manager else 'group_planner'
        if not self.env.user.has_group('gt_warehouse_slotting_advisor.' + group):
            raise AccessError(_('This decision requires an authorized Slotting Manager.' if manager else 'Planner access required.'))
        if self.company_id not in self.env.companies or self.warehouse_id not in self.env.user.slotting_warehouse_ids:
            raise AccessError(_('Company or warehouse is outside your authorized scope.'))

    def _fence(self):
        self.env.flush_all()
        self.env['gt.slotting.stock.fence']._lock(self.warehouse_id.ids)
        self.env.invalidate_all()

    def _event(self, event, previous=None, reason=None, data=None, actor=None):
        return self.env['gt.slotting.audit']._emit(self, event, previous, reason, data, actor)

    def _review_activity(self, summary, deadline=None):
        if not self.plan_id.run_id.policy_id.notify_manager:
            return
        manager = self.plan_id.run_id.policy_id.manager_id
        if (not manager or not manager.active or not manager.has_group('gt_warehouse_slotting_advisor.group_manager')
                or self.company_id not in manager.company_ids or self.warehouse_id not in manager.slotting_warehouse_ids):
            return
        todo = self.env.ref('mail.mail_activity_data_todo')
        # Summarize newly generated proposals once per revision. Workflow decisions
        # retain individual activities with an exact record/deadline.
        target = self.plan_id if summary == 'Slotting recommendation awaits approval' else self
        existing = self.env['mail.activity'].sudo().search([('res_model','=',target._name),
            ('res_id','=',target.id),('activity_type_id','=',todo.id),('user_id','=',manager.id),('summary','=',summary)],limit=1)
        if not existing:
            # Generic operational text only; never put financial assumptions in notifications.
            target.sudo().with_context({}).activity_schedule('mail.mail_activity_data_todo', user_id=manager.id,
                summary=summary, date_deadline=deadline or fields.Date.today())
        elif deadline and existing.date_deadline != fields.Date.to_date(deadline):
            existing.write({'date_deadline':deadline})

    def _live_evidence(self, picking=None):
        evidence = self._revalidate_live(picking=picking)
        unrelated_lines = self.env['stock.move.line'].search_count([
            ('product_id','=',self.product_id.id),('location_id','=',self.source_id.id),
            ('state','not in',['done','cancel']),('quantity','>',0),
            ('id','not in',picking.move_line_ids.ids if picking else [])])
        if unrelated_lines:
            evidence['reasons'].append('UNRELATED_RESERVATION_PRESENT')
        others = self.env['gt.slotting.commitment'].search([
            ('warehouse_id', '=', self.warehouse_id.id), ('state', 'in', ACTIVE),
            ('recommendation_id', '!=', self.id)])
        for other in others:
            if (other.source_id == self.source_id and other.product_id == self.product_id):
                evidence['reasons'].append('SOURCE_ALREADY_COMMITTED')
            if other.source_id == self.destination_id or other.destination_id == self.source_id:
                evidence['reasons'].append('UNSUPPORTED_RELOCATION_CHAIN')
        if self.product_id.tracking or not self.product_id.is_storable:
            evidence['reasons'].append('UNSUPPORTED_PRODUCT')
        for location in (self.source_id, self.destination_id):
            if (not location.active or location.usage != 'internal' or location.company_id != self.company_id
                    or not location.parent_path.startswith(self.warehouse_id.view_location_id.parent_path)
                    or self.env['stock.location'].with_context(active_test=False).search_count([('location_id','=',location.id)])):
                evidence['reasons'].append('INVALID_LIVE_LOCATION_SCOPE')
        policy = self.plan_id.run_id.policy_id
        if not policy.active or policy.company_id != self.company_id or policy.warehouse_id != self.warehouse_id:
            evidence['reasons'].append('INVALID_LIVE_POLICY')
        evidence['reasons'] = sorted(set(evidence['reasons']))
        evidence['eligible'] = not evidence['reasons']
        return evidence

    def _require_live(self, picking=None):
        result = self._live_evidence(picking)
        if not result['eligible']:
            _logger.warning('Slotting validation blocked recommendation=%s reasons=%s', self.id, result['reasons'])
            raise ValidationError(_('Relocation requires review: %s') % ', '.join(result['reasons']))
        return result

    def action_revalidate(self):
        self._decision_authorize(manager=False)
        with self.env.cr.savepoint():
            self._fence()
            evidence = self._live_evidence(self.picking_id if self.picking_id and self.picking_id.state not in ('done', 'cancel') else None)
            values = dict(validation_evidence=evidence, validation_at=fields.Datetime.now())
            previous = self.workflow_state
            if not evidence['eligible'] and self.workflow_state not in ('completed', 'cancelled', 'rejected', 'superseded'):
                values['workflow_state'] = 'stale'
            self._workflow_write(values)
            self._event('RECOMMENDATION_REVALIDATED' if evidence['eligible'] else 'REVALIDATION_FAILED', previous, data=evidence)
            if not evidence['eligible']:
                self._review_activity('Slotting relocation requires review')
        return True

    def action_approve(self, comment=None):
        self._decision_authorize()
        with self.env.cr.savepoint():
            self._fence()
            if self.workflow_state == 'approved':
                if not self.commitment_id or self.commitment_id.state != 'active':
                    raise ValidationError(_('Approval commitment is inconsistent. Reconcile this record.'))
                return True
            if self.state != 'recommended' or self.workflow_state not in ('pending', 'deferred'):
                raise ValidationError(_('Only a pending or explicitly reviewed deferred recommendation may be approved.'))
            if not self.plan_id.is_latest:
                raise ValidationError(_('Approve the latest recommendation revision.'))
            evidence = self._require_live()
            commitment = self.env['gt.slotting.commitment']._acquire(self, evidence)
            previous = self.workflow_state
            self._workflow_write(dict(workflow_state='approved', commitment_id=commitment.id,
                approved_by=self.env.uid, approved_at=fields.Datetime.now(), approval_evidence=dict(
                    revision=self.plan_id.revision, product_id=self.product_id.id, quantity=self.quantity,
                    uom_id=self.product_id.uom_id.id, source_id=self.source_id.id,
                    destination_id=self.destination_id.id, live=evidence), decision_reason=comment,
                validation_evidence=evidence, validation_at=fields.Datetime.now()))
            self._event('COMMITMENT_CREATED', previous)
            self._event('RECOMMENDATION_APPROVED', previous, reason=comment, data=evidence)
            self._review_activity('Approved slotting relocation awaits draft transfer')
        return True

    def _reason(self, reason):
        if not isinstance(reason, str) or len(reason.strip()) < 5:
            raise ValidationError(_('Provide a meaningful reason (at least five characters).'))
        return reason.strip()

    def _decline(self, state, reason, review_date=None):
        self._decision_authorize()
        reason = self._reason(reason)
        with self.env.cr.savepoint():
            self._fence()
            if self.workflow_state not in ('pending', 'deferred', 'stale', 'blocked') or self.commitment_id or self.picking_id:
                raise ValidationError(_('Resolve the active relocation through cancellation first.'))
            previous = self.workflow_state
            self._workflow_write(dict(workflow_state=state, decision_reason=reason, decided_by=self.env.uid,
                decided_at=fields.Datetime.now(), review_date=review_date))
            self._event('RECOMMENDATION_' + state.upper(), previous, reason)
            if state == 'deferred' and review_date:
                self._review_activity('Review deferred slotting recommendation', review_date)
        return True

    def action_reject(self, reason=None):
        return self._decline('rejected', reason)

    def action_defer(self, reason=None, review_date=None):
        return self._decline('deferred', reason, review_date)

    def action_create_transfer(self):
        self._decision_authorize()
        with self.env.cr.savepoint():
            self._fence()
            if self.picking_id:
                self.picking_id.check_access('read')
                return self.action_open_transfer()
            if self.workflow_state != 'approved' or self.commitment_id.state != 'active':
                raise ValidationError(_('A current approval and active commitment are required.'))
            self._require_live()
            picking_type = self.warehouse_id.int_type_id
            if not picking_type.active or picking_type.code != 'internal' or picking_type.warehouse_id != self.warehouse_id or picking_type.company_id != self.company_id:
                raise ValidationError(_('Configure a valid warehouse internal operation type.'))
            # No elevation: the manager also needs standard Inventory create rights.
            from .stock_execution import relocation_creation
            with relocation_creation(self):
                try:
                    picking = self.env['stock.picking'].with_context({}, allowed_company_ids=self.env.companies.ids).create(dict(
                        company_id=self.company_id.id, picking_type_id=picking_type.id,
                        location_id=self.source_id.id, location_dest_id=self.destination_id.id,
                        origin=self.name, slotting_recommendation_id=self.id,
                        slotting_commitment_id=self.commitment_id.id,
                        move_ids=[(0, 0, dict(product_id=self.product_id.id, product_uom_qty=self.quantity,
                            uom_id=self.product_id.uom_id.id, company_id=self.company_id.id,
                            location_id=self.source_id.id, location_dest_id=self.destination_id.id))]))
                except Exception:
                    _logger.warning('Advisor draft creation failed recommendation=%s', self.id, exc_info=True)
                    raise
            if picking.state != 'draft':
                raise ValidationError(_('The relocation transfer must remain draft.'))
            self.commitment_id._change(dict(picking_id=picking.id, state='linked'))
            self._workflow_write(dict(picking_id=picking.id, workflow_state='transfer_created'))
            self._clear_review_activities()
            picking._slotting_integrity()
            self._event('TRANSFER_CREATED', 'approved')
            return self.action_open_transfer()

    def action_open_transfer(self):
        self.ensure_one()
        self.check_access('read')
        self.picking_id.check_access('read')
        return dict(type='ir.actions.act_window', res_model='stock.picking', res_id=self.picking_id.id, view_mode='form')

    def action_cancel(self, reason=None):
        self._decision_authorize()
        reason = self._reason(reason)
        with self.env.cr.savepoint():
            self._fence()
            if self.workflow_state == 'cancelled':
                return True
            if self.workflow_state == 'completed' or (self.picking_id and self.picking_id.state == 'done'):
                raise ValidationError(_('Completed relocation history cannot be cancelled.'))
            if self.picking_id and self.picking_id.state != 'cancel':
                from .stock_execution import cancellation_service
                with cancellation_service():
                    self.picking_id.action_cancel()
            if self.picking_id and any(m.state != 'cancel' for m in self.picking_id.move_ids):
                raise ValidationError(_('Outstanding stock obligations must be cancelled first.'))
            if self.commitment_id.state in ACTIVE:
                self.commitment_id._change(dict(state='released', released_by=self.env.uid,
                    released_at=fields.Datetime.now(), release_reason=reason))
                self._event('COMMITMENT_RELEASED', reason=reason)
            previous = self.workflow_state
            self._workflow_write(dict(workflow_state='cancelled', decision_reason=reason,
                decided_by=self.env.uid, decided_at=fields.Datetime.now()))
            self._event('RECOMMENDATION_CANCELLED', previous, reason)
            self._review_activity('Slotting relocation cancelled')
        return True

    def action_reconcile(self):
        self._decision_authorize()
        with self.env.cr.savepoint():
            self._fence()
            if self.picking_id:
                try:
                    with self.env.cr.savepoint():
                        self.picking_id._slotting_sync()
                except ValidationError:
                    self._workflow_write(dict(workflow_state='blocked', validation_at=fields.Datetime.now(),
                        validation_evidence=dict(eligible=False,reasons=['INCONSISTENT_STOCK_EVIDENCE'])))
                    self._event('TRANSFER_EXECUTION_BLOCKED', reason='Inconsistent standard inventory evidence')
                    self._review_activity('Slotting relocation requires review')
            elif self.workflow_state == 'approved' and self.commitment_id.state != 'active':
                raise ValidationError(_('Approval has no active capacity obligation.'))
            self._event('STATUS_RECONCILED')
        return True

    def _clear_review_activities(self):
        self.env['mail.activity'].sudo().search([('res_model','=','gt.slotting.recommendation'),('res_id','=',self.id),
            ('summary','in',['Slotting recommendation awaits approval','Approved slotting relocation awaits draft transfer',
                'Slotting relocation requires review','Review deferred slotting recommendation','Slotting relocation cancelled'])]).unlink()


class DecisionWizard(models.TransientModel):
    _name = 'gt.slotting.decision'
    _description = 'Manager relocation decision'

    recommendation_id = fields.Many2one('gt.slotting.recommendation', required=True)
    decision = fields.Selection([(v, v.title()) for v in ('approve', 'reject', 'defer', 'cancel')], required=True)
    reason = fields.Text(string='Reason / manager comment')
    review_date = fields.Date()
    quantity = fields.Float(related='recommendation_id.quantity', readonly=True, compute_sudo=False)
    source_id = fields.Many2one(related='recommendation_id.source_id', readonly=True, compute_sudo=False)
    destination_id = fields.Many2one(related='recommendation_id.destination_id', readonly=True, compute_sudo=False)
    currency_id = fields.Many2one(related='recommendation_id.currency_id', readonly=True, compute_sudo=False)
    net_benefit = fields.Monetary(related='recommendation_id.net_benefit', readonly=True, compute_sudo=False)
    latest_validation = fields.Json(related='recommendation_id.validation_evidence', readonly=True, compute_sudo=False)
    uom_id = fields.Many2one(related='recommendation_id.uom_id', readonly=True, compute_sudo=False)

    @api.model_create_multi
    def create(self, vals_list):
        with self.env.cr.savepoint():
            records = super().create(vals_list)
            for wizard in records:
                wizard.recommendation_id._decision_authorize()
            return records

    def write(self, values):
        with self.env.cr.savepoint():
            result = super().write(values)
            for wizard in self:
                wizard.recommendation_id._decision_authorize()
            return result

    def action_apply(self):
        self.ensure_one()
        rec = self.recommendation_id
        if self.decision == 'approve':
            rec.action_approve(self.reason)
        elif self.decision == 'reject':
            rec.action_reject(self.reason)
        elif self.decision == 'defer':
            rec.action_defer(self.reason, self.review_date)
        elif self.decision == 'cancel':
            rec.action_cancel(self.reason)
        return {'type': 'ir.actions.act_window_close'}
