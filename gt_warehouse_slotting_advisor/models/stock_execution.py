"""Native stock workflow guards and repeatable-read warehouse write fence.

The fence never changes quant quantities. Standard Odoo alone changes physical
and reserved quantities. Private ContextVars cannot be supplied by RPC context.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import math
import json

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

_SERVICE = ContextVar('slotting_stock_service', default=False)
_EXECUTION = ContextVar('slotting_stock_execution', default=False)
_CANCELLATION = ContextVar('slotting_stock_cancellation', default=False)
_CREATION = ContextVar('slotting_relocation_creation', default=None)


@contextmanager
def stock_service():
    token = _SERVICE.set(True)
    try:
        yield
    finally:
        _SERVICE.reset(token)


@contextmanager
def cancellation_service():
    token = _CANCELLATION.set(True)
    try:
        with stock_service():
            yield
    finally:
        _CANCELLATION.reset(token)


@contextmanager
def relocation_creation(rec):
    # Technical native workflow access must never authorize new advisor links.
    rec._decision_authorize()
    token = _CREATION.set((rec.id, rec.commitment_id.id))
    try:
        with stock_service():
            yield
    finally:
        _CREATION.reset(token)


class WarehouseFenceField(models.Model):
    _inherit = 'stock.warehouse'

    slotting_lock_version = fields.Integer(default=0, copy=False, groups='base.group_system')

    def write(self, values):
        if 'slotting_lock_version' in values:
            raise AccessError(_('The stock transaction fence is service maintained.'))
        return super().write(values)


class StockFence(models.AbstractModel):
    _name = 'gt.slotting.stock.fence'
    _description = 'Transaction scoped stock mutation fence'

    def _lock(self, warehouse_ids):
        # Sorted warehouse rows first. UPDATE both locks and detects a stale RR
        # snapshot: PostgreSQL 40001 must escape to Odoo's whole-request retry.
        # Repeated entry in the same transaction is safe. Never manually commit.
        if not warehouse_ids:
            return
        # SET LOCAL is transaction/savepoint scoped in PostgreSQL. Unlike a
        # Python flag, its marker rolls back together with the acquired row lock.
        # This only avoids reentrant UPDATE hot chains; the actual concurrency
        # protection is still the warehouse row update and PostgreSQL MVCC.
        self.env.cr.execute("SELECT current_setting('gt_slotting.fenced_warehouses', true)")
        held = set(json.loads(self.env.cr.fetchone()[0] or '[]'))
        requested = set(warehouse_ids)
        for warehouse_id in sorted(requested - held):
            self.env.cr.execute('''UPDATE stock_warehouse
                SET slotting_lock_version=COALESCE(slotting_lock_version,0)+1
                WHERE id=%s''', [warehouse_id])
        if requested - held:
            self.env.cr.execute("SELECT set_config('gt_slotting.fenced_warehouses', %s, true)",
                [json.dumps(sorted(held | requested))])

    def _locations(self, location_ids):
        if not location_ids:
            return
        # Count/identity-only internal coordination; no protected data returned.
        self.env.cr.execute('''SELECT DISTINCT w.id FROM stock_warehouse w
            JOIN stock_location root ON root.id=w.view_location_id
            JOIN stock_location l ON l.parent_path LIKE root.parent_path || '%%'
            WHERE l.id=ANY(%s) AND EXISTS
            (SELECT 1 FROM gt_slotting_location_profile p WHERE p.warehouse_id=w.id)
            ORDER BY w.id''', [list(set(location_ids))])
        self._lock([row[0] for row in self.env.cr.fetchall()])

    def _configuration(self):
        # Rare shared configuration changes may affect several warehouses.
        # Serialize them in the same global warehouse order as stock changes.
        self.env.cr.execute('SELECT DISTINCT warehouse_id FROM gt_slotting_location_profile ORDER BY warehouse_id')
        self._lock([row[0] for row in self.env.cr.fetchall()])


class ConfigurationFence(models.AbstractModel):
    _inherit = 'gt.slotting.configuration'

    @api.model_create_multi
    def create(self, vals_list):
        self._authorize()
        self.env['gt.slotting.stock.fence']._configuration()
        return super().create(vals_list)

    def write(self, vals):
        self._authorize()
        self.env['gt.slotting.stock.fence']._configuration()
        return super().write(vals)

    def unlink(self):
        self._authorize()
        self.env['gt.slotting.stock.fence']._configuration()
        return super().unlink()


class LocationFence(models.Model):
    _inherit = 'stock.location'

    @api.model_create_multi
    def create(self, vals_list):
        self.env['gt.slotting.stock.fence']._locations([v['location_id'] for v in vals_list if v.get('location_id')])
        return super().create(vals_list)

    def write(self, vals):
        if {'active','usage','location_id','company_id','storage_category_id'} & vals.keys():
            self.env['gt.slotting.stock.fence']._locations(self.ids + ([vals['location_id']] if vals.get('location_id') else []))
        return super().write(vals)

    def unlink(self):
        self.env['gt.slotting.stock.fence']._locations(self.ids)
        return super().unlink()


class ProductFence(models.Model):
    _inherit = 'product.template'

    def write(self, vals):
        if {'tracking','is_storable','uom_id','weight','volume','categ_id','active'} & vals.keys():
            self.env['gt.slotting.stock.fence']._configuration()
        return super().write(vals)


class ProductVariantFence(models.Model):
    _inherit = 'product.product'

    def write(self, vals):
        if {'tracking','is_storable','uom_id','weight','volume','categ_id','active'} & vals.keys():
            self.env['gt.slotting.stock.fence']._configuration()
        return super().write(vals)


class StorageFence(models.Model):
    _inherit = 'stock.storage.category'

    def write(self, vals):
        self.env['gt.slotting.stock.fence']._configuration()
        return super().write(vals)

    def unlink(self):
        self.env['gt.slotting.stock.fence']._configuration()
        return super().unlink()


class StorageCapacityFence(models.Model):
    _inherit = 'stock.storage.category.capacity'

    @api.model_create_multi
    def create(self, vals_list):
        self.env['gt.slotting.stock.fence']._configuration()
        return super().create(vals_list)

    def write(self, vals):
        self.env['gt.slotting.stock.fence']._configuration()
        return super().write(vals)

    def unlink(self):
        self.env['gt.slotting.stock.fence']._configuration()
        return super().unlink()


class UomFence(models.Model):
    _inherit = 'uom.uom'

    def write(self, vals):
        if {'rounding','relative_uom_id','relative_factor','active'} & vals.keys():
            self.env['gt.slotting.stock.fence']._configuration()
        return super().write(vals)


class ProductCategoryFence(models.Model):
    _inherit = 'product.category'

    def write(self, vals):
        if {'parent_id','name'} & vals.keys():
            self.env['gt.slotting.stock.fence']._configuration()
        return super().write(vals)


class PickingTypeFence(models.Model):
    _inherit = 'stock.picking.type'

    def write(self, vals):
        if {'active','code','company_id','warehouse_id','reservation_method'} & vals.keys():
            self.env['gt.slotting.stock.fence']._lock(self.warehouse_id.ids + ([vals['warehouse_id']] if vals.get('warehouse_id') else []))
        return super().write(vals)


class QuantFence(models.Model):
    _inherit = 'stock.quant'

    @api.model_create_multi
    def create(self, vals_list):
        default_location = self.default_get(['location_id']).get('location_id') if any(not v.get('location_id') for v in vals_list) else None
        self.env['gt.slotting.stock.fence']._locations([v.get('location_id') or default_location
            for v in vals_list if v.get('location_id') or default_location])
        return super().create(vals_list)

    def write(self, values):
        if {'quantity', 'reserved_quantity', 'location_id', 'product_id', 'lot_id', 'package_id', 'owner_id'} & values.keys():
            self.env['gt.slotting.stock.fence']._locations(self.location_id.ids + ([values['location_id']] if values.get('location_id') else []))
        return super().write(values)

    def unlink(self):
        self.env['gt.slotting.stock.fence']._locations(self.location_id.ids)
        return super().unlink()


class Picking(models.Model):
    _inherit = 'stock.picking'

    slotting_recommendation_id = fields.Many2one('gt.slotting.recommendation', check_company=True,
        ondelete='restrict', copy=False, index=True, groups='gt_warehouse_slotting_advisor.group_viewer')
    slotting_commitment_id = fields.Many2one('gt.slotting.commitment', check_company=True,
        ondelete='restrict', copy=False, groups='gt_warehouse_slotting_advisor.group_viewer')
    slotting_relocation = fields.Boolean(compute='_compute_slotting_relocation', compute_sudo=True)
    _one_slotting_transfer = models.Constraint('UNIQUE(slotting_recommendation_id)', 'One transfer per approved recommendation.')
    _one_slotting_commitment = models.Constraint('UNIQUE(slotting_commitment_id)', 'One transfer per capacity commitment.')

    @api.depends('slotting_recommendation_id')
    def _compute_slotting_relocation(self):
        for picking in self:
            picking.slotting_relocation = bool(picking.slotting_recommendation_id)

    def _slotting_linked(self):
        return self.filtered(lambda p: bool(p.sudo().slotting_recommendation_id))

    def _slotting_integrity(self, final=False, done=False):
        for picking in self.sudo():
            rec = picking.slotting_recommendation_id
            if not rec:
                continue
            c = picking.slotting_commitment_id
            if (not c or c != rec.commitment_id or c.recommendation_id != rec
                    or (rec.picking_id and rec.picking_id != picking)
                    or picking.company_id != rec.company_id
                    or picking.picking_type_id != rec.warehouse_id.int_type_id
                    or picking.picking_type_id.code != 'internal'
                    or picking.location_id != rec.source_id or picking.location_dest_id != rec.destination_id
                    or picking.backorder_id or picking.backorder_ids or len(picking.move_ids) != 1):
                raise ValidationError(_('Advisor transfer identity is inconsistent. Manager review is required.'))
            move = picking.move_ids
            if (move.product_id != rec.product_id or move.company_id != rec.company_id
                    or move.uom_id.id != rec.approval_evidence['uom_id']
                    or rec.product_id.uom_id.compare(move.product_qty, rec.quantity)
                    or move.uom_id.compare(move.product_uom_qty, rec.quantity)
                    or move.location_id != rec.source_id or move.location_dest_id != rec.destination_id
                    or move.restrict_partner_id or move.move_orig_ids or move.move_dest_ids
                    or move.is_inventory or move.is_scrap):
                raise ValidationError(_('The approved movement scope cannot be modified.'))
            for line in picking.move_line_ids:
                if (line.move_id != move or line.picking_id != picking or line.product_id != rec.product_id
                        or line.company_id != rec.company_id or line.uom_id != rec.product_id.uom_id
                        or line.location_id != rec.source_id or line.location_dest_id != rec.destination_id
                        or line.lot_id or line.lot_name or line.owner_id or line.package_id or line.result_package_id
                        or not math.isfinite(line.quantity) or line.quantity < 0):
                    raise ValidationError(_('Advisor move lines must retain the approved loose stock and exact locations.'))
            if final or done:
                qty = sum(picking.move_line_ids.mapped('quantity_product_uom'))
                if rec.product_id.uom_id.compare(qty, rec.quantity) or not picking.move_line_ids:
                    raise ValidationError(_('Execute exactly the full approved quantity; partial relocation and excess are prohibited.'))
                if final and any(not l.picked for l in picking.move_line_ids):
                    raise ValidationError(_('All approved stock must be marked picked before execution.'))
                if done and (picking.state != 'done' or move.state != 'done' or any(l.state != 'done' for l in picking.move_line_ids)):
                    raise ValidationError(_('Actual completed inventory evidence is incomplete.'))

    def _slotting_guard(self, final=False):
        self.check_access('write')
        for picking in self._slotting_linked():
            secure = picking.sudo()
            rec = secure.slotting_recommendation_id
            # Stock-only operators get no advisor/financial read privilege. Their
            # actual stock rights, allowed companies and warehouse scope are checked
            # before the narrowly scoped internal validation reads are elevated.
            if not self.env.user.has_group('stock.group_stock_user') or rec.company_id not in self.env.companies or rec.warehouse_id not in self.env.user.slotting_warehouse_ids:
                raise AccessError(_('You are not authorized to execute this warehouse relocation.'))
            picking.move_ids.check_access('write')
            self.env.flush_all()
            self.env['gt.slotting.stock.fence']._lock(rec.warehouse_id.ids)
            self.env.invalidate_all()
            if rec.workflow_state not in ('transfer_created', 'in_progress') or rec.commitment_id.state != 'linked':
                raise ValidationError(_('The advisor approval is inactive or requires review.'))
            picking._slotting_integrity(final=final)
            rec._require_live(secure)

    def _slotting_sync(self):
        for picking in self._slotting_linked():
            rec = picking.sudo().slotting_recommendation_id
            previous = rec.workflow_state
            state = picking.state
            if state == 'done':
                # Native picking completion records date_done after completing its
                # moves. Do not manufacture a timestamp during the move hook.
                if not picking.date_done:
                    continue
                picking._slotting_integrity(done=True)
                target, event = 'completed', 'TRANSFER_COMPLETED'
                if rec.commitment_id.state != 'fulfilled':
                    rec.commitment_id._change({'state': 'fulfilled'})
                    rec._event('COMMITMENT_FULFILLED', actor=self.env.uid)
            elif state == 'cancel':
                if any(m.state != 'cancel' for m in picking.move_ids):
                    raise ValidationError(_('Cancellation evidence is inconsistent.'))
                target, event = 'cancelled', 'TRANSFER_CANCELLED'
                if rec.commitment_id.state in ('active', 'linked'):
                    rec.commitment_id._change(dict(state='released', released_by=self.env.uid,
                        released_at=fields.Datetime.now(), release_reason='Standard transfer cancelled'))
                    rec._event('COMMITMENT_RELEASED', actor=self.env.uid)
            else:
                picking._slotting_integrity()
                if previous in ('stale', 'blocked'):
                    continue
                target = 'transfer_created' if state == 'draft' else 'in_progress'
                event = 'TRANSFER_CONFIRMED'
            if previous != target:
                values = {'workflow_state': target}
                if target == 'completed':
                    values.update(executed_at=picking.date_done, executed_by=self.env.uid,
                        actual_quantity=sum(picking.move_line_ids.mapped('quantity_product_uom')))
                    rec._clear_review_activities()
                rec._workflow_write(values)
                rec._event(event, previous, actor=self.env.uid)

    @api.model_create_multi
    def create(self, vals_list):
        for values in vals_list:
            pair = (values.get('slotting_recommendation_id',self.env.context.get('default_slotting_recommendation_id')),
                values.get('slotting_commitment_id',self.env.context.get('default_slotting_commitment_id')))
            if any(pair) and pair != _CREATION.get():
                raise AccessError(_('Advisor linkage is created only by manager approval services.'))
        return super().create(vals_list)

    def write(self, values):
        linked = self._slotting_linked()
        if not linked and not {'slotting_recommendation_id','slotting_commitment_id'} & values.keys():
            return super().write(values)
        if ({'slotting_recommendation_id', 'slotting_commitment_id'} & values.keys()
                or not _SERVICE.get() and linked and {'company_id', 'picking_type_id', 'location_id', 'location_dest_id', 'backorder_id', 'state'} & values.keys()):
            raise AccessError(_('Approved transfer identity and workflow cannot be assigned directly.'))
        with self.env.cr.savepoint():
            result = super().write(values)
            linked._slotting_integrity()
            return result

    def copy(self, default=None):
        if self._slotting_linked():
            raise AccessError(_('Advisor relocations cannot be duplicated. Generate a fresh recommendation.'))
        return super().copy(default)

    def copy_data(self, default=None):
        if self._slotting_linked():
            raise AccessError(_('Advisor transfer duplication is prohibited.'))
        return super().copy_data(default)

    def unlink(self):
        if self._slotting_linked():
            raise AccessError(_('Advisor transfer history cannot be deleted.'))
        return super().unlink()

    def button_validate(self):
        # Inspect quantities before standard draft auto-fill or backorder wizards.
        linked = self._slotting_linked()
        if not linked:
            return super().button_validate()
        for picking in linked:
            picking._slotting_integrity()
            rec = picking.sudo().slotting_recommendation_id
            if rec.product_id.uom_id.compare(sum(picking.move_line_ids.mapped('quantity_product_uom')), rec.quantity):
                raise ValidationError(_('Record the complete approved quantity before validating.'))
        with self.env.cr.savepoint(), stock_service():
            return super().button_validate()

    def _action_done(self):
        linked = self._slotting_linked()
        if not linked:
            return super()._action_done()
        with self.env.cr.savepoint(), stock_service():
            result = super()._action_done()
            # The authoritative native timestamp now exists. Synchronize in the
            # same transaction so stock, commitments and reporting agree.
            linked._slotting_sync()
            return result

    def action_cancel(self):
        linked = self._slotting_linked()
        if not linked:
            return super().action_cancel()
        if linked and not _CANCELLATION.get():
            raise ValidationError(_('Cancel this relocation from the manager decision wizard with a reason.'))
        for picking in linked:
            if picking.state == 'done':
                raise ValidationError(_('Completed advisor relocations cannot be cancelled.'))
            rec = picking.sudo().slotting_recommendation_id
            if not self.env.user.has_group('gt_warehouse_slotting_advisor.group_manager'):
                raise AccessError(_('A Slotting Manager must cancel an advisor relocation.'))
            picking.check_access('write')
            if rec.company_id not in self.env.companies or rec.warehouse_id not in self.env.user.slotting_warehouse_ids:
                raise AccessError(_('Warehouse is outside your scope.'))
        with self.env.cr.savepoint(), stock_service():
            result = super().action_cancel()
            linked._slotting_sync()
            return result

    def _create_backorder(self, backorder_moves=None, from_manual_backorder=False):
        if self._slotting_linked() and (backorder_moves or from_manual_backorder or any(m.state not in ('done', 'cancel') for m in self._slotting_linked().move_ids)):
            raise ValidationError(_('Advisor backorders and transfer splitting are prohibited.'))
        return super()._create_backorder(backorder_moves, from_manual_backorder)


class Move(models.Model):
    _inherit = 'stock.move'

    def _slotting_pickings(self):
        return self.picking_id._slotting_linked()

    def _slotting_related_commands(self, vals_list):
        """Identify advisor relations before deciding whether a flushing guard is needed.

        Unknown/nested command shapes take the conservative guarded path. Valid
        ordinary chain commands keep native recomputation order unchanged.
        """
        ids = set()
        for values in vals_list:
            for field in ('move_orig_ids','move_dest_ids'):
                commands = values.get(field,[])
                if not isinstance(commands,(list,tuple)):
                    if commands:
                        return True
                    continue
                for command in commands:
                    if type(command) is int:
                        ids.add(command)
                    elif not isinstance(command,(list,tuple)) or not command:
                        return True
                    elif command[0] == 6 and len(command)>2 and isinstance(command[2],(list,tuple)):
                        ids.update(command[2])
                    elif command[0] in (1,2,3,4) and len(command)>1:
                        ids.add(command[1])
                    elif command[0] != 5:
                        return True
        if any(type(i) is not int or i<=0 for i in ids):
            return True
        return bool(self.env['stock.move'].browse(sorted(ids))._slotting_pickings())

    @api.model_create_multi
    def create(self, vals_list):
        if not vals_list:
            return super().create(vals_list)
        defaults = self.default_get(['picking_id','move_orig_ids','move_dest_ids'])
        effective = [dict(defaults,**v) for v in vals_list]
        parents = self.env['stock.picking'].browse([v['picking_id'] for v in effective if v.get('picking_id')])._slotting_linked()
        if not parents and not self._slotting_related_commands(effective):
            return super().create(vals_list)
        if parents and not _SERVICE.get():
            raise AccessError(_('Unrelated moves cannot be added to an advisor transfer.'))
        with self.env.cr.savepoint():
            result = super().create(vals_list)
            if not _SERVICE.get():
                result._slotting_pickings()._slotting_integrity()
            (result.move_orig_ids | result.move_dest_ids)._slotting_pickings()._slotting_integrity()
            return result

    def write(self, values):
        linked = self._slotting_pickings()
        target = self.env['stock.picking'].browse(values.get('picking_id'))._slotting_linked()
        if not linked and not target and not {'move_orig_ids','move_dest_ids'} & values.keys():
            return super().write(values)
        if not linked and not target and not self._slotting_related_commands([values]):
            return super().write(values)
        protected = {'company_id', 'picking_id', 'picking_type_id', 'product_id', 'product_uom_qty', 'uom_id',
            'location_id', 'location_dest_id', 'restrict_partner_id', 'move_orig_ids', 'move_dest_ids', 'is_inventory', 'is_scrap',
            'warehouse_id', 'rule_id', 'route_ids', 'procure_method', 'origin_returned_move_id'}
        if (linked or target) and not _SERVICE.get() and (protected & values.keys() or 'state' in values):
            raise AccessError(_('The approved stock movement cannot be modified.'))
        if linked and any(p.state in ('done', 'cancel') for p in linked) and {'quantity', 'picked', 'move_line_ids'} & values.keys():
            raise AccessError(_('Completed or cancelled relocation stock cannot be edited.'))
        with self.env.cr.savepoint():
            result = super().write(values)
            linked._slotting_integrity()
            (self.move_orig_ids | self.move_dest_ids)._slotting_pickings()._slotting_integrity()
            return result

    def copy(self, default=None):
        if self._slotting_pickings():
            raise AccessError(_('Advisor moves cannot be duplicated.'))
        return super().copy(default)

    def unlink(self):
        if self._slotting_pickings():
            raise AccessError(_('Advisor movement history cannot be deleted.'))
        return super().unlink()

    def _action_confirm(self, merge=True, merge_into=False, create_proc=True):
        linked = self._slotting_pickings()
        if not linked:
            return super()._action_confirm(merge=merge,merge_into=merge_into,create_proc=create_proc)
        with self.env.cr.savepoint(), stock_service():
            linked._slotting_guard()
            result = super()._action_confirm(merge=False if linked else merge, merge_into=merge_into, create_proc=create_proc)
            linked._slotting_sync()
            return result

    def _action_assign(self, force_qty=False):
        linked = self._slotting_pickings()
        if not linked:
            self.env['gt.slotting.stock.fence']._locations((self.location_id | self.location_dest_id).ids)
            return super()._action_assign(force_qty=force_qty)
        with self.env.cr.savepoint(), stock_service():
            self.env['gt.slotting.stock.fence']._locations((self.location_id | self.location_dest_id).ids)
            linked._slotting_guard()
            result = super()._action_assign(force_qty=force_qty)
            linked._slotting_integrity()
            linked._slotting_sync()
            return result

    def _recompute_state(self):
        # Reservation quantity edits legitimately recompute move state. Callers
        # still cannot assign state through public ORM write.
        with stock_service():
            return super()._recompute_state()

    def _action_done(self, cancel_backorder=False):
        linked = self._slotting_pickings()
        if not linked:
            # Preserve native recomputation/backorder order. A flushing savepoint
            # here can change an unrelated picking's stored scheduled date while
            # its completed and backordered moves are still being separated.
            # Ordinary stock still participates in the same transaction fence.
            self.env['gt.slotting.stock.fence']._locations((self.location_id | self.location_dest_id).ids)
            return super()._action_done(cancel_backorder=cancel_backorder)
        with self.env.cr.savepoint(), stock_service():
            self.env['gt.slotting.stock.fence']._locations((self.location_id | self.location_dest_id).ids)
            linked._slotting_guard(final=True)
            token = _EXECUTION.set(True)
            try:
                result = super()._action_done(cancel_backorder=cancel_backorder)
            finally:
                _EXECUTION.reset(token)
            linked._slotting_sync()
            return result

    def _action_cancel(self):
        linked = self._slotting_pickings()
        if linked and not _CANCELLATION.get():
            # Lower level direct cancellation follows the same authorized entry.
            return linked.action_cancel()
        return super()._action_cancel()

    def _split(self, qty, restrict_partner_id=False):
        if self._slotting_pickings():
            raise ValidationError(_('Advisor relocation cannot be split or backordered.'))
        return super()._split(qty, restrict_partner_id)


class MoveLine(models.Model):
    _inherit = 'stock.move.line'

    def _slotting_pickings(self):
        return (self.picking_id | self.move_id.picking_id)._slotting_linked()

    @api.model_create_multi
    def create(self, vals_list):
        if any('move_id' not in v or 'picking_id' not in v for v in vals_list):
            defaults = self.default_get(['move_id','picking_id'])
            vals_list = [dict(defaults, **values) for values in vals_list]
        parents = self.env['stock.picking'].browse([v['picking_id'] for v in vals_list if v.get('picking_id')])
        moves = self.env['stock.move'].browse([v['move_id'] for v in vals_list if v.get('move_id')])
        linked = (parents | moves.picking_id)._slotting_linked()
        if not linked:
            return super().create(vals_list)
        if linked and any(p.state in ('done', 'cancel') for p in linked):
            raise AccessError(_('Completed relocation lines cannot be added.'))
        with self.env.cr.savepoint():
            result = super().create(vals_list)
            actual_linked = result._slotting_pickings()
            if actual_linked and any(p.state in ('done', 'cancel') for p in actual_linked):
                raise AccessError(_('Completed relocation lines cannot be added, including through defaults.'))
            actual_linked._slotting_integrity()
            return result

    def write(self, values):
        linked = self._slotting_pickings()
        target = self.env['stock.picking'].browse(values.get('picking_id'))._slotting_linked()
        target |= self.env['stock.move'].browse(values.get('move_id'))._slotting_pickings()
        if not linked and not target:
            return super().write(values)
        protected = {'move_id', 'picking_id', 'company_id', 'product_id', 'uom_id', 'location_id',
            'location_dest_id', 'lot_id', 'lot_name', 'owner_id', 'package_id', 'result_package_id', 'quant_id'}
        if (linked or target) and not _SERVICE.get() and (protected & values.keys() or 'state' in values):
            raise AccessError(_('Advisor line identity, ownership and locations cannot be modified.'))
        if linked and any(p.state in ('done', 'cancel') for p in linked) and {'quantity', 'picked'} & values.keys():
            raise AccessError(_('Completed relocation quantities cannot be edited.'))
        if linked and 'quantity' in values:
            for picking in linked.sudo():
                rec = picking.slotting_recommendation_id
                if self.env['stock.move.line'].sudo().search_count([
                        ('product_id','=',rec.product_id.id),('location_id','=',rec.source_id.id),
                        ('state','not in',['done','cancel']),('quantity','>',0),
                        ('id','not in',picking.move_line_ids.ids)]):
                    raise ValidationError(_('Unrelated source reservations must be resolved through their own operations.'))
        with self.env.cr.savepoint():
            result = super().write(values)
            linked._slotting_integrity()
            return result

    def copy(self, default=None):
        if self._slotting_pickings():
            raise AccessError(_('Advisor move lines cannot be duplicated.'))
        return super().copy(default)

    def unlink(self):
        linked = self._slotting_pickings()
        if linked and any(p.state == 'done' for p in linked):
            raise AccessError(_('Completed relocation lines cannot be deleted.'))
        return super().unlink()

    def _action_done(self):
        linked = self._slotting_pickings()
        if linked and not _EXECUTION.get():
            raise AccessError(_('Complete advisor movements through the guarded standard stock move workflow.'))
        if linked:
            linked._slotting_integrity(final=True)
        return super()._action_done()
