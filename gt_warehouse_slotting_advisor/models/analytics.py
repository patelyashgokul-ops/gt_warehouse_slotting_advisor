from collections import defaultdict
from datetime import datetime, time, timedelta
import logging
import time as timer

import pytz
from psycopg2.errors import SerializationFailure, DeadlockDetected

from odoo import api, fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .calculations import classify

_logger = logging.getLogger(__name__)
ABC = [('a', 'A — Fast'), ('b', 'B — Medium'), ('c', 'C — Slow'), ('unclassified', 'Unclassified')]
READINESS = [('available', 'Available'), ('near', 'Near Capacity'), ('full', 'Full'),
             ('over', 'Over Capacity'), ('blocked', 'Blocked'), ('incomplete', 'Incomplete Data')]
EXCEPTION_CODES = '''MISSING_PRODUCT_LENGTH MISSING_PRODUCT_WIDTH MISSING_PRODUCT_HEIGHT
MISSING_PRODUCT_WEIGHT MISSING_PRODUCT_VOLUME INVALID_PRODUCT_MEASUREMENTS MISSING_BIN_CAPACITY
MISSING_BIN_DIMENSIONS MISSING_RACK_LOAD_LIMIT INVALID_LOCATION_PROFILE MISSING_ACCESSIBILITY_DATA
NEGATIVE_STOCK UNKNOWN_PACKAGE_OCCUPANCY UNKNOWN_PHYSICAL_LOAD INCOMPLETE_OCCUPANCY BIN_OVER_CAPACITY
RACK_OVER_CAPACITY UNSUPPORTED_STOCK_CONFIGURATION RESERVED_STOCK_PRESENT TRACKED_STOCK_PRESENT
PACKAGED_STOCK_PRESENT THIRD_PARTY_OWNED_STOCK INVALID_UOM_CONVERSION AMBIGUOUS_PICK_OPERATION
INSUFFICIENT_PICK_HISTORY NO_PICK_HISTORY WAREHOUSE_SCOPE_MISMATCH STORAGE_CATEGORY_RESTRICTION
CATEGORY_RESTRICTION MIXING_RESTRICTION'''.split()


class Run(models.Model):
    _name = 'gt.slotting.run'
    _description = 'Warehouse analysis run'
    _order = 'id desc'
    _check_company_auto = True

    name = fields.Char(default='New analysis', required=True)
    company_id = fields.Many2one('res.company', required=True, default=lambda s: s.env.company, index=True)
    warehouse_id = fields.Many2one('stock.warehouse', required=True, check_company=True, index=True)
    policy_id = fields.Many2one('gt.slotting.policy', required=True, check_company=True)
    source_bin_ids = fields.Many2many('stock.location', string='Physical picking source bins', required=True, check_company=True,
                                    help='Explicit exact collection locations; packing and dispatch locations must not be selected.')
    date_start = fields.Date(required=True)
    date_end = fields.Date(required=True, help='Inclusive local date; converted to an exclusive next-day UTC boundary.')
    analysis_tz = fields.Char(default=lambda s: s.env.user.tz or 'UTC', required=True)
    working_days = fields.Integer(required=True, default=1)
    state = fields.Selection([(x, x.title()) for x in ('draft', 'running', 'completed', 'failed', 'cancelled')], default='draft', required=True, index=True, readonly=True)
    requested_by = fields.Many2one('res.users', default=lambda s: s.env.user, readonly=True)
    started_at = fields.Datetime(readonly=True)
    finished_at = fields.Datetime(readonly=True)
    snapshot_at = fields.Datetime(readonly=True)
    configuration = fields.Json(readonly=True)
    source_scope = fields.Json(readonly=True)
    total_products = fields.Integer(readonly=True)
    total_events = fields.Integer(readonly=True)
    quantities_by_uom = fields.Json(readonly=True)
    total_bins = fields.Integer(readonly=True)
    total_racks = fields.Integer(readonly=True)
    blocking_count = fields.Integer(readonly=True)
    warning_count = fields.Integer(readonly=True)
    duration = fields.Float(readonly=True, string='Duration (seconds)')
    failure_summary = fields.Text(readonly=True)
    velocity_ids = fields.One2many('gt.slotting.velocity.line', 'run_id')
    summary_ids = fields.One2many('gt.slotting.product.summary', 'run_id')
    occupancy_ids = fields.One2many('gt.slotting.occupancy.line', 'run_id')
    rack_ids = fields.One2many('gt.slotting.rack.line', 'run_id')
    exception_ids = fields.One2many('gt.slotting.exception', 'run_id')

    def _authorize(self):
        if not self.env.su and not self.env.user.has_group('gt_warehouse_slotting_advisor.group_planner'):
            raise AccessError(_('Only authorized Slotting Planners may execute analysis.'))
        self.check_access('write')
        for run in self:
            if not self.env.su and (run.company_id not in self.env.companies or run.warehouse_id not in self.env.user.slotting_warehouse_ids):
                raise AccessError(_('Warehouse or company is outside your advisor scope.'))

    @api.model_create_multi
    def create(self, vals_list):
        allowed = {'name', 'company_id', 'warehouse_id', 'policy_id', 'source_bin_ids', 'date_start', 'date_end', 'analysis_tz', 'working_days'}
        if any(set(v) - allowed for v in vals_list):
            raise AccessError(_('Analysis output and state are maintained by the analysis service.'))
        clean = self.with_context({k: v for k, v in self.env.context.items() if not k.startswith('default_')})
        records = super(Run, clean).create([dict(v, state='draft', requested_by=self.env.user.id) for v in vals_list])
        records._authorize()
        records._validate_request()
        for record in records.filtered(lambda r: r.name == 'New analysis'):
            super(Run, record).write({'name': 'WSA/%06d' % record.id})
        return records

    def write(self, vals):
        self._authorize()
        allowed = {'name', 'company_id', 'warehouse_id', 'policy_id', 'source_bin_ids', 'date_start', 'date_end', 'analysis_tz', 'working_days'}
        if set(vals) - allowed or any(r.state != 'draft' for r in self):
            raise AccessError(_('Historical calculations and state transitions cannot be edited.'))
        result = super().write(vals)
        self._validate_request()
        return result

    def unlink(self):
        self._authorize()
        if any(r.state != 'draft' for r in self):
            raise AccessError(_('Only draft analysis requests may be deleted.'))
        return super().unlink()

    def _validate_request(self):
        self._check_company()
        for r in self:
            r.policy_id.check_access('read')
            if not r.policy_id.active or r.policy_id.warehouse_id != r.warehouse_id or r.policy_id.company_id != r.company_id:
                raise ValidationError(_('Select an active policy for this warehouse and company.'))
            if not r.source_bin_ids or any(loc.company_id != r.company_id or loc.usage != 'internal'
                    or not loc.parent_path.startswith(r.warehouse_id.lot_stock_id.parent_path) for loc in r.source_bin_ids):
                raise ValidationError(_('Explicitly select internal physical source bins under this warehouse stock hierarchy.'))
            try:
                tz = pytz.timezone(r.analysis_tz)
            except pytz.UnknownTimeZoneError:
                raise ValidationError(_('Select a valid IANA analysis timezone.'))
            today = datetime.now(tz).date()
            if r.date_start > r.date_end or r.date_end >= today:
                raise ValidationError(_('Historical dates must end before today and start no later than the end.'))
            if not 0 < r.working_days <= (r.date_end - r.date_start).days + 1:
                raise ValidationError(_('Working days must be positive and cannot exceed the analysis window.'))

    def _utc_boundaries(self):
        self.ensure_one()
        tz = pytz.timezone(self.analysis_tz)
        def boundary(day):
            midnight = datetime.combine(day, time.min)
            # Some zones change clocks at midnight. Start at the earliest real
            # instant of the civil date, including both occurrences of a fold.
            # A wholly skipped date has the same boundary as the following date.
            for minute in range(24 * 60 + 1):
                local = midnight + timedelta(minutes=minute)
                try:
                    return tz.localize(local, is_dst=None).astimezone(pytz.UTC).replace(tzinfo=None)
                except pytz.AmbiguousTimeError:
                    return min(tz.localize(local, is_dst=dst).astimezone(pytz.UTC).replace(tzinfo=None)
                               for dst in (False, True))
                except pytz.NonExistentTimeError:
                    continue
            raise ValidationError(_('The historical local-date boundary could not be resolved. Select a different analysis timezone.'))
        return tuple(boundary(day) for day in (self.date_start, self.date_end + timedelta(days=1)))

    def action_cancel(self):
        self._authorize()
        if any(r.state != 'draft' for r in self):
            raise ValidationError(_('Only draft runs can be cancelled.'))
        return super().write({'state': 'cancelled'})

    def _open_results(self, model, title):
        self.ensure_one()
        self.check_access('read')
        return dict(type='ir.actions.act_window', name=title, res_model=model,
                    view_mode='list,form', domain=[('run_id', '=', self.id)])

    def action_open_velocity(self):
        return self._open_results('gt.slotting.product.summary', _('Warehouse Product Velocity'))

    def action_open_occupancy(self):
        return self._open_results('gt.slotting.occupancy.line', _('Bin Occupancy'))

    def action_open_racks(self):
        return self._open_results('gt.slotting.rack.line', _('Rack Capacity'))

    def action_open_exceptions(self):
        return self._open_results('gt.slotting.exception', _('Data Quality Exceptions'))

    def action_run(self):
        with self.env.cr.savepoint():
            return self._action_run_transaction()

    def _action_run_transaction(self):
        self.ensure_one()
        self._authorize()
        # Parameterized transaction-scoped advisory lock. No commits in business methods.
        self.env.cr.execute('SELECT pg_try_advisory_xact_lock(%s, %s)', [5402, self.policy_id.id])
        if not self.env.cr.fetchone()[0]:
            raise ValidationError(_('This policy is already being analyzed.'))
        self.env.cr.execute('SELECT id FROM gt_slotting_run WHERE id = %s FOR UPDATE', [self.id])
        self.invalidate_recordset()
        if self.state != 'draft':
            raise ValidationError(_('Create a new run to perform another analysis.'))
        self._validate_request()
        self.policy_id._validate_configuration()
        start = timer.monotonic()
        super().write({'state': 'running', 'started_at': fields.Datetime.now()})
        try:
            # Roll back ALL partial results on a calculation failure, then persist a failed
            # state in the caller's normal transaction. A caller rollback also rolls this back.
            with self.env.cr.savepoint():
                self._execute()
        except (SerializationFailure, DeadlockDetected):
            raise
        except Exception as exc:
            _logger.exception('Slotting run %s failed', self.id)
            super().write({'state': 'failed', 'failure_summary': _('Analysis failed (%s). Review server logs and inventory permissions before creating a new run.') % type(exc).__name__,
                           'finished_at': fields.Datetime.now(), 'duration': timer.monotonic() - start})
        else:
            super().write({'state': 'completed', 'finished_at': fields.Datetime.now(), 'duration': timer.monotonic() - start})
            self.env['gt.slotting.audit']._emit(self, 'ANALYSIS_GENERATED')
        return True

    def _locations(self):
        return self.env['stock.location'].with_context(active_test=False).search([
            ('id', 'child_of', self.warehouse_id.view_location_id.id), ('company_id', '=', self.company_id.id), ('usage', '=', 'internal')])

    def _execute(self):
        locations = self._locations()
        # No elevation: requesters must have standard stock data access.
        for model in ('stock.quant', 'stock.move.line', 'stock.move', 'stock.picking', 'stock.location'):
            self.env[model].check_access('read')
        policy = self.policy_id
        config = {'abc_a': policy.abc_a, 'abc_b': policy.abc_b, 'projection_working_days': policy.projection_working_days,
                  'hourly_labor_cost': policy.hourly_labor_cost, 'relocation_minutes': policy.relocation_minutes,
                  'additional_expense': policy.additional_expense, 'minimum_benefit': policy.minimum_benefit,
                  'maximum_payback_days': policy.maximum_payback_days, 'candidate_count': policy.candidate_count,
                  'currency_id': policy.currency_id.id, 'currency_rounding': policy.currency_id.rounding,
                  'working_days': self.working_days, 'operation_types': policy.picking_type_ids.ids,
                  'operation_type_details': [{'id': t.id, 'name': t.display_name, 'code': t.code} for t in policy.picking_type_ids],
                  'source_bin_details': [{'id': loc.id, 'name': loc.complete_name} for loc in self.source_bin_ids],
                  'timezone': self.analysis_tz, 'near_capacity_percent': 80,
                  'policy_name': policy.name, 'physical_pick_definition': 'completed-picking-product-source-v1',
                  'location_profiles': {str(p.location_id.id): dict(access_seconds=p.access_seconds,
                      accessibility=p.accessibility, length=p.length, width=p.width, height=p.height,
                      rack_id=p.rack_id.id, parent_path=p.location_id.parent_path,active=p.location_id.active,usage=p.location_id.usage,
                      storage_category_id=p.location_id.storage_category_id.id) for p in self.env['gt.slotting.location.profile'].search([
                          ('company_id', '=', self.company_id.id), ('warehouse_id', '=', self.warehouse_id.id)])},
                  'gross_load_assumption': 'Unknown packages block; loose-stock weight excludes fixed rack equipment.'}
        super().write({'configuration': config, 'source_scope': self.source_bin_ids.ids, 'snapshot_at': fields.Datetime.now()})
        service = self.env['gt.slotting.measurement']
        live = service._measure(self, locations)
        self._picking_history(locations, live)
        product_profiles = self.env['gt.slotting.product.profile'].search([
            ('company_id','=',self.company_id.id),('product_id','in',self.summary_ids.product_id.ids)])
        config['product_profile_ready'] = len(product_profiles.filtered(lambda p:p.readiness=='ready'))
        config['product_profile_total'] = self.total_products
        config['product_semantics'] = {str(p.id):dict(uom_id=p.uom_id.id,precision_digits=self.env['decimal.precision'].precision_get('Product Unit'),factor=p.uom_id.factor,
            relative_uom_id=p.uom_id.relative_uom_id.id,relative_factor=p.uom_id.relative_factor) for p in self.summary_ids.product_id}
        config['operation_scope'] = dict(pick_type=self.warehouse_id.pick_type_id.id,pack_type=self.warehouse_id.pack_type_id.id,
            operations=[dict(id=t.id,code=t.code) for t in policy.picking_type_ids])
        config['bin_profile_ready'] = sum(1 for b in live['bins'].values() if b.get('profile_id')
            and self.env['gt.slotting.location.profile'].browse(b['profile_id']).readiness=='ready')
        config['bin_profile_total'] = sum(1 for b in live['bins'].values() if b.get('profile_id'))
        super().write({'configuration':config})
        service._store(self, live)
        super().write({'total_bins': len(live['bins']), 'total_racks': len(live['racks']),
                       'blocking_count': self.env['gt.slotting.exception'].search_count([('run_id', '=', self.id), ('severity', '=', 'blocking')]),
                       'warning_count': self.env['gt.slotting.exception'].search_count([('run_id', '=', self.id), ('severity', '=', 'warning')])})

    def _picking_history(self, locations, live):
        start, end = self._utc_boundaries()
        # Exact stock-source scope, not packing/output/transit legs. Physical pick may be internal.
        sources = self.source_bin_ids
        lines = self.env['stock.move.line'].search([
            ('company_id', '=', self.company_id.id), ('state', '=', 'done'),
            ('picking_id.state', '=', 'done'), ('picking_id.picking_type_id', 'in', self.policy_id.picking_type_ids.ids),
            ('picking_id.picking_type_id.warehouse_id', '=', self.warehouse_id.id),
            ('picking_id.date_done', '>=', start), ('picking_id.date_done', '<', end),
            ('location_id', 'in', sources.ids), ('quantity_product_uom', '>', 0),
            ('move_id.origin_returned_move_id', '=', False), ('move_id.is_inventory', '=', False), ('move_id.is_scrap', '=', False)])
        self.env.flush_all()
        self.env.cr.execute('''SELECT count(*) FROM stock_move_line ml
            JOIN stock_move m ON m.id = ml.move_id JOIN stock_picking p ON p.id = ml.picking_id
            JOIN stock_picking_type pt ON pt.id = p.picking_type_id
            WHERE ml.company_id = %s AND ml.state = 'done' AND p.state = 'done'
            AND pt.id = ANY(%s) AND pt.warehouse_id = %s AND p.date_done >= %s AND p.date_done < %s
            AND ml.location_id = ANY(%s) AND ml.quantity_product_uom > 0
            AND m.origin_returned_move_id IS NULL AND m.is_inventory IS NOT TRUE AND m.is_scrap IS NOT TRUE''',
            [self.company_id.id, self.policy_id.picking_type_ids.ids, self.warehouse_id.id, start, end, sources.ids])
        if self.env.cr.fetchone()[0] != len(lines):
            raise AccessError(_('Picking history access is insufficient for a complete analysis.'))
        events = {}
        unreliable = set()
        issues = set()
        observed_pairs = set()
        for line in lines:
            move = line.move_id
            # Standard packing/dispatch legs are never physical collection analytics.
            if move.picking_type_id == self.warehouse_id.pack_type_id:
                continue
            if move.picking_type_id.code == 'internal' and move.picking_type_id != self.warehouse_id.pick_type_id:
                observed_pairs.add((line.product_id.id, line.location_id.id))
                unreliable.add(line.product_id.id)
                issues.add(('AMBIGUOUS_PICK_OPERATION', line.product_id.id, line.location_id.id, 0))
                continue
            # If a selected physical collection precedes this move, this is a downstream
            # leg even when both operation types and both exact bins were selected.
            ancestors, visited = move.move_orig_ids, set()
            duplicate_leg = False
            while ancestors:
                visited.update(ancestors.ids)
                duplicate_leg |= any(m.picking_type_id in self.policy_id.picking_type_ids
                    and m.picking_type_id == self.warehouse_id.pick_type_id for m in ancestors)
                ancestors = ancestors.move_orig_ids.filtered(lambda m: m.id not in visited)
            if duplicate_leg:
                continue
            # Require a standard customer delivery relationship for internal collections.
            seen, frontier, delivery, ambiguous = set(), move, False, False
            while frontier:
                seen.update(frontier.ids)
                for m in frontier:
                    if m.company_id != self.company_id or m.picking_type_id.warehouse_id != self.warehouse_id or m.origin_returned_move_id or m.is_inventory or m.is_scrap:
                        ambiguous = True
                    elif m.location_dest_id.usage == 'customer' and m.picking_type_id.code == 'outgoing':
                        delivery = True
                # Return relationships are linked to original moves by standard Odoo.
                # They do not invalidate a physical pick that was completed earlier.
                frontier = frontier.move_dest_ids.filtered(lambda m: m.id not in seen and not m.origin_returned_move_id and not m.is_scrap and not m.is_inventory)
            if move.location_dest_id.usage in ('supplier', 'inventory', 'production'):
                continue
            if not delivery or ambiguous:
                observed_pairs.add((line.product_id.id, line.location_id.id))
                unreliable.add(line.product_id.id)
                issues.add(('AMBIGUOUS_PICK_OPERATION', line.product_id.id, line.location_id.id, 0))
                continue
            # Odoo 20 no longer has uom categories; verify common relative-UoM root explicitly.
            def root(uom):
                while uom.relative_uom_id:
                    uom = uom.relative_uom_id
                return uom.id
            if root(line.uom_id) != root(line.product_id.uom_id):
                observed_pairs.add((line.product_id.id, line.location_id.id))
                unreliable.add(line.product_id.id)
                issues.add(('INVALID_UOM_CONVERSION', line.product_id.id, line.location_id.id, 0))
                continue
            key = (line.picking_id.id, line.product_id.id, line.location_id.id)
            value = events.setdefault(key, {'quantity': 0, 'last_pick': line.picking_id.date_done})
            # Already converted and HALF-UP rounded by stock.move.line._compute_quantity_product_uom.
            value['quantity'] += line.quantity_product_uom
        grouped = {}
        counts = defaultdict(int)
        for (picking_id, product, location), value in events.items():
            row = grouped.setdefault((product, location), {'events': 0, 'quantity': 0, 'last_pick': value['last_pick']})
            row['events'] += 1
            row['quantity'] += value['quantity']
            row['last_pick'] = max(row['last_pick'], value['last_pick'])
            counts[product] += 1
        source_ids = set(sources.ids)
        for key in set(live['skus']) | observed_pairs:
            grouped.setdefault(key, {'events': 0, 'quantity': 0})
            counts.setdefault(key[0], 0)
            if key[1] not in source_ids:
                unreliable.add(key[0])
        ranking = classify({p: n if p not in unreliable else 0 for p, n in counts.items()}, self.configuration['abc_a'], self.configuration['abc_b'])
        products = self.env['product.product'].with_context(active_test=False).browse(list(counts))
        by_id = {p.id: p for p in products}
        summary, velocity, uoms = [], [], defaultdict(float)
        quantities = defaultdict(float)
        for (product, location_id), value in grouped.items():
            quantities[product] += value['quantity']
        for product, count in counts.items():
            reliable = 'unreliable' if product in unreliable else 'reliable' if count else 'zero'
            total_qty = quantities[product]
            summary.append(dict(product_id=product, category_name=by_id[product].categ_id.display_name,
                                category_snapshot_id=by_id[product].categ_id.id,
                                uom_id=by_id[product].uom_id.id, uom_name=by_id[product].uom_id.display_name,
                                events=count, quantity=total_qty, history_status=reliable, **ranking[product]))
            if reliable != 'reliable':
                issues.add(('INSUFFICIENT_PICK_HISTORY' if reliable == 'unreliable' else 'NO_PICK_HISTORY', product, 0, 0))
        for (product, location), value in grouped.items():
            qty, n = value['quantity'], value['events']
            velocity.append(dict(product_id=product, location_id=location, uom_id=by_id[product].uom_id.id,
                                 uom_name=by_id[product].uom_id.display_name, category_name=by_id[product].categ_id.display_name,
                                 events=n, quantity=qty, picks_per_day=n / self.working_days,
                                 quantity_per_day=qty / self.working_days, quantity_per_event=qty / n if n else 0,
                                 last_pick=value.get('last_pick'), abc=ranking[product]['abc'],
                                 history_status='unreliable' if product in unreliable else 'reliable' if counts[product] else 'zero'))
            uoms[str(by_id[product].uom_id.id)] += qty
        self.env['gt.slotting.product.summary']._store_rows(self, summary)
        self.env['gt.slotting.velocity.line']._store_rows(self, velocity)
        self._store_exceptions(issues)
        totals = {key: {'quantity': qty, 'uom_name': self.env['uom.uom'].browse(int(key)).display_name}
                  for key, qty in uoms.items()}
        super().write({'total_products': len(counts), 'total_events': len(events), 'quantities_by_uom': totals})

    def _exception(self, code, product=None, location=None, severity='blocking', detail=None, rack=None):
        key = '%s:%s:%s:%s' % (code, product.id if product else 0, location.id if location else 0, rack.id if rack else 0)
        model = self.env['gt.slotting.exception']
        if not model.search_count([('run_id', '=', self.id), ('scope_key', '=', key)]):
            title = dict(model._fields['code'].selection)[code]
            model._store_rows(self, [dict(code=code, product_id=product.id if product else False,
                location_id=location.id if location else False, rack_profile_id=rack.id if rack else False,
                severity=severity, title=title, detail=detail or _('%s. Capacity or relocation decisions are blocked until corrected.') % title,
                corrective_action=_('Review the affected stock and physical profiles, correct the source data, and create a new analysis.'), scope_key=key)])

    def _store_exceptions(self, issues):
        model = self.env['gt.slotting.exception']
        existing = set(model.search([('run_id', '=', self.id)]).mapped('scope_key'))
        labels = dict(model._fields['code'].selection)
        rows = []
        for code, product, location, rack in sorted(set(issues)):
            key = '%s:%s:%s:%s' % (code, product, location, rack)
            if key in existing:
                continue
            existing.add(key)
            detail = _('%s. Review source data; affected physical capacity or relocation eligibility remains blocked until a new analysis.') % labels[code]
            if code == 'AMBIGUOUS_PICK_OPERATION':
                detail = _('The selected operation has no unambiguous same-warehouse customer delivery chain. Its lines were excluded from reliable history.')
            if code == 'NO_PICK_HISTORY':
                detail = _('No eligible physical picks were observed in the selected window. This does not prove slow movement.')
            rows.append(dict(code=code, product_id=product or False, location_id=location or False,
                rack_profile_id=rack or False, severity='warning' if code in ('NO_PICK_HISTORY', 'INSUFFICIENT_PICK_HISTORY') else 'blocking',
                title=labels[code], detail=detail, scope_key=key,
                corrective_action=_('Review stock, selected picking scope and physical profiles. Correct source data and create a new analysis.')))
        model._store_rows(self, rows)


class Snapshot(models.AbstractModel):
    _name = 'gt.slotting.snapshot'
    _description = 'Immutable analysis snapshot'
    _check_company_auto = True
    run_id = fields.Many2one('gt.slotting.run', required=True, ondelete='cascade', index=True, check_company=True)
    company_id = fields.Many2one(related='run_id.company_id', store=True, index=True)
    warehouse_id = fields.Many2one(related='run_id.warehouse_id', store=True, index=True)

    @api.model_create_multi
    def create(self, vals_list):
        raise AccessError(_('Snapshots can only be created by the analysis service.'))

    def write(self, vals):
        raise AccessError(_('Historical snapshots cannot be edited.'))

    def unlink(self):
        raise AccessError(_('Historical snapshots cannot be deleted.'))

    @api.model
    def _store_rows(self, run, rows):
        run._authorize()
        if run.state != 'running':
            raise ValidationError(_('Snapshots require a running analysis.'))
        for offset in range(0, len(rows), 500):
            clean = self.with_context({k: v for k, v in self.env.context.items() if not k.startswith('default_')})
            super(Snapshot, clean).create([dict(row, run_id=run.id) for row in rows[offset:offset + 500]])


class Velocity(models.Model):
    _name = 'gt.slotting.velocity.line'
    _inherit = 'gt.slotting.snapshot'
    _description = 'Product source-bin picking velocity'
    product_id = fields.Many2one('product.product', required=True, check_company=True, index=True)
    location_id = fields.Many2one('stock.location', required=True, check_company=True, index=True)
    category_name = fields.Char()
    uom_id = fields.Many2one('uom.uom')
    uom_name = fields.Char()
    events = fields.Integer(string='Physical pick events')
    quantity = fields.Float(string='Picked quantity (inventory UoM)', aggregator=False)
    picks_per_day = fields.Float()
    quantity_per_day = fields.Float(aggregator=False)
    quantity_per_event = fields.Float(aggregator=False)
    last_pick = fields.Datetime()
    abc = fields.Selection(ABC, index=True)
    history_status = fields.Selection([('reliable', 'Reliable positive history'), ('zero', 'Valid window: no observed picks'), ('unreliable', 'Unreliable history')])
    _unique_bin = models.Constraint('UNIQUE(run_id, product_id, location_id)', 'A product/source bin can occur only once per run.')


class Summary(models.Model):
    _name = 'gt.slotting.product.summary'
    _inherit = 'gt.slotting.snapshot'
    _description = 'Product warehouse velocity summary'
    product_id = fields.Many2one('product.product', required=True, check_company=True, index=True)
    category_name = fields.Char()
    uom_id = fields.Many2one('uom.uom')
    uom_name = fields.Char()
    events = fields.Integer()
    quantity = fields.Float(aggregator=False)
    event_share = fields.Float(aggregator=False)
    cumulative_share = fields.Float(aggregator=False)
    abc = fields.Selection(ABC, index=True)
    history_status = fields.Selection([('reliable', 'Reliable'), ('zero', 'No observed picks'), ('unreliable', 'Unreliable')])
    _unique_product = models.Constraint('UNIQUE(run_id, product_id)', 'A product can occur only once per warehouse run.')


class Occupancy(models.Model):
    _name = 'gt.slotting.occupancy.line'
    _inherit = 'gt.slotting.snapshot'
    _description = 'Exact location occupancy snapshot'
    location_id = fields.Many2one('stock.location', required=True, check_company=True, index=True)
    profile_id = fields.Many2one('gt.slotting.location.profile', check_company=True)
    occupied_weight = fields.Float(string='Known occupied load (kg)')
    occupied_volume = fields.Float(string='Known occupied volume (m³)')
    complete = fields.Boolean()
    product_count = fields.Integer()
    readiness = fields.Selection(READINESS, index=True)
    measurements = fields.Json(help='Null values mean unknown. Remaining capacity is an analytical estimate, not a reservation.')
    _unique_location = models.Constraint('UNIQUE(run_id, location_id)', 'One occupancy snapshot per exact location.')


class Rack(models.Model):
    _name = 'gt.slotting.rack.line'
    _inherit = 'gt.slotting.snapshot'
    _description = 'Aggregate rack load snapshot'
    profile_id = fields.Many2one('gt.slotting.location.profile', required=True, check_company=True)
    occupied_weight = fields.Float(string='Known occupied load (kg)')
    complete = fields.Boolean()
    readiness = fields.Selection(READINESS, index=True)
    measurements = fields.Json()
    _unique_rack = models.Constraint('UNIQUE(run_id, profile_id)', 'One load snapshot per rack.')


class ExceptionLine(models.Model):
    _name = 'gt.slotting.exception'
    _inherit = 'gt.slotting.snapshot'
    _description = 'Analysis data-quality exception'
    product_id = fields.Many2one('product.product', check_company=True)
    location_id = fields.Many2one('stock.location', check_company=True)
    rack_profile_id = fields.Many2one('gt.slotting.location.profile', check_company=True)
    code = fields.Selection([(c, c.replace('_', ' ').capitalize()) for c in EXCEPTION_CODES], required=True, index=True)
    severity = fields.Selection([('information', 'Information'), ('warning', 'Warning'), ('blocking', 'Blocking')], required=True, index=True)
    title = fields.Char(required=True)
    detail = fields.Text()
    corrective_action = fields.Text()
    detected_at = fields.Datetime(default=fields.Datetime.now)
    scope_key = fields.Char(required=True)
    acknowledged = fields.Boolean(default=False)
    responsible_id = fields.Many2one('res.users')
    _unique_scope = models.Constraint('UNIQUE(run_id, scope_key)', 'Repeated exceptions are deduplicated within a run.')

    def action_acknowledge(self):
        self.check_access('write')
        if not self.env.su and not self.env.user.has_group('gt_warehouse_slotting_advisor.group_manager'):
            raise AccessError(_('Only Slotting Managers may acknowledge exceptions.'))
        return super(Snapshot, self).write({'acknowledged': True, 'responsible_id': self.env.user.id})
