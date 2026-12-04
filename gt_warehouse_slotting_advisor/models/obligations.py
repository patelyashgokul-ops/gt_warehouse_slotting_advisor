"""Read-only standard inbound adapter and per-scenario capacity ledger."""
from copy import deepcopy
import math

from odoo import models, _
from odoo.exceptions import AccessError, ValidationError

from .planning_math import deduplicate


class Obligations(models.AbstractModel):
    _name = 'gt.slotting.obligations'
    _description = 'Pending capacity obligations (no reservations)'

    def _approved_commitments(self, run):
        commitments = self.env['gt.slotting.commitment'].search([
            ('company_id', '=', run.company_id.id), ('warehouse_id', '=', run.warehouse_id.id),
            ('state', 'in', ['active', 'linked'])])
        return [dict(key='commitment:%s' % c.id, kind='approved', commitment_id=c.id,
            recommendation_id=c.recommendation_id.id, product_id=c.product_id.id,
            quantity=c.quantity, source_id=c.source_id.id, destination_id=c.destination_id.id,
            picking_id=c.picking_id.id) for c in commitments]

    def _collect(self, run, exclude_recommendation=None):
        run._authorize()
        root = run.warehouse_id.view_location_id
        moves = self.env['stock.move'].search([
            ('company_id', '=', run.company_id.id), ('state', 'not in', ['done', 'cancel']),
            '|', ('location_dest_id', 'child_of', root.id),
            ('move_line_ids.location_dest_id', 'child_of', root.id)])
        # Compare counts without elevating any record read: hidden inputs invalidate planning.
        self.env.flush_all()
        self.env.cr.execute('''SELECT count(*) FROM stock_move m JOIN stock_location l
            ON l.id=m.location_dest_id WHERE m.company_id=%s
            AND m.state NOT IN ('done','cancel') AND (l.parent_path LIKE %s OR EXISTS
            (SELECT 1 FROM stock_move_line ml JOIN stock_location dl ON dl.id=ml.location_dest_id
             WHERE ml.move_id=m.id AND dl.parent_path LIKE %s))''',
            [run.company_id.id, root.parent_path + '%', root.parent_path + '%'])
        if len(moves) != self.env.cr.fetchone()[0]:
            raise AccessError(_('Pending inventory access is incomplete.'))
        lines = self.env['stock.move.line'].search([('move_id', 'in', moves.ids)])
        self.env.cr.execute('SELECT count(*) FROM stock_move_line WHERE move_id=ANY(%s)', [moves.ids])
        if len(lines) != self.env.cr.fetchone()[0]:
            raise AccessError(_('Pending move-line access is incomplete.'))
        # A hidden parent destination cannot silently disappear from the hierarchy map.
        (moves.location_dest_id | lines.location_dest_id | moves.location_id | lines.location_id).check_access('read')
        by_move = {}
        for line in lines:
            by_move.setdefault(line.move_id.id, []).append(line)
        result = []
        for move in moves:
            if not math.isfinite(move.product_qty) or move.product_qty < 0:
                raise ValidationError(_('Invalid pending demand requires inventory review.'))
            represented = 0.0
            for line in by_move.get(move.id, []):
                qty = line.quantity_product_uom
                if not math.isfinite(qty) or qty < 0:
                    raise ValidationError(_('Negative pending quantities require inventory review.'))
                if qty > 0:
                    result.append(dict(key='sml:%s' % line.id, kind='pending', move_id=move.id,
                        product_id=line.product_id.id, quantity=qty, source_id=line.location_id.id,
                        destination_id=line.location_dest_id.id,
                        unsupported=bool(line.result_package_id or line.package_id or line.owner_id)))
                    represented += qty
            # A live move's quantity is reserved/picked, NOT already physically received.
            # Done partials have been split to done moves; remaining demand is on backorders.
            residual = max(0.0, move.product_qty - represented)
            if residual:
                result.append(dict(key='move:%s:residual' % move.id, kind='pending', move_id=move.id,
                    product_id=move.product_id.id, quantity=residual, source_id=move.location_id.id,
                    destination_id=move.location_dest_id.id, unsupported=False))
        commitments = self._approved_commitments(run)
        # A genuine linked active commitment owns its entire movement obligation.
        # Stable foreign keys, never origin/name matching; demand is integrity-protected.
        linked = {c['picking_id'] for c in commitments if c.get('picking_id')}
        excluded_moves = set(moves.filtered(lambda m: m.picking_id.id in linked).ids)
        if exclude_recommendation:
            commitments = [c for c in commitments if c['recommendation_id'] != exclude_recommendation.id]
        return deduplicate([o for o in result if o['move_id'] not in excluded_moves] + commitments)


class Ledger:
    """Never releases outgoing bin/rack capacity. Same-rack incoming has zero rack delta."""

    def __init__(self, live, profiles, locations, obligations):
        self.live = deepcopy(live)
        self.profiles = profiles
        self.locations = locations
        self.obligations = []
        self.simulated_count = 0
        self._bin_kinds = {}
        self._rack_kinds = {}
        self._bin_totals = {}
        self._racks_by_location = {}
        for rid, rack in live['racks'].items():
            for lid in rack['measurements']['member_location_ids']:
                self._racks_by_location.setdefault(lid,set()).add(rid)
        self.unknown_bins = set()
        self.unknown_racks = set()
        self.rack_source_coverage = {}
        for obligation in obligations:
            self.add(obligation)

    def rack_ids(self, location):
        return self._racks_by_location.get(location, set())

    def add(self, obligation):
        self.obligations.append(dict(obligation))
        dest = obligation['destination_id']
        source = obligation['source_id']
        product = obligation['product_id']
        qty = obligation['quantity']
        kind = obligation['kind']
        self.simulated_count += kind == 'simulated'
        self._bin_kinds.setdefault(dest,set()).add(kind)
        for rid in self.rack_ids(dest):
            self._rack_kinds.setdefault(rid,set()).add(kind)
        profile = self.profiles.get(product)
        reliable = profile and profile.readiness == 'ready' and not obligation.get('unsupported')
        loc = self.locations.get(dest)
        # Parent destinations cannot be assigned arbitrarily to a leaf. Block all descendants.
        targets = [dest] if dest in self.live['bins'] else []
        children = [lid for lid, child in self.locations.items()
                    if loc and child.parent_path.startswith(loc.parent_path)]
        if len(children) > 1 or dest not in self.live['bins']:
            self.unknown_bins.update(children)
            for lid in children:
                self.unknown_racks.update(self.rack_ids(lid))
            return
        if not reliable:
            self.unknown_bins.update(targets)
            self.unknown_racks.update(self.rack_ids(dest))
            return
        weight, volume = qty * profile.effective_weight, qty * profile.effective_volume
        totals = self._bin_totals.setdefault(dest, {})
        total = totals.setdefault(kind, dict(volume=0,weight=0))
        total['volume'] += volume
        total['weight'] += weight
        for lid in targets:
            b = self.live['bins'][lid]
            b['occupied_weight'] += weight
            b['occupied_volume'] += volume
            b['products'][product] = b['products'].get(product, 0) + qty
            m = b['measurements']
            for key, delta in [('remaining_weight', weight), ('remaining_volume', volume)]:
                if m[key] is not None:
                    m[key] -= delta
        for rid in self.rack_ids(dest):
            r = self.live['racks'][rid]
            increment = weight
            if rid in self.rack_ids(source):
                if kind == 'simulated':
                    # Selected full-source stock is verified physical stock already
                    # included in the rack. Pending demand never releases that load.
                    increment = 0
                else:
                    coverage_key = (product, source)
                    remaining = self.rack_source_coverage.setdefault(coverage_key,
                        self.live['skus'].get(coverage_key, {}).get('physical', 0))
                    covered = min(remaining, qty)
                    self.rack_source_coverage[coverage_key] -= covered
                    increment = (qty - covered) * profile.effective_weight
            r['occupied_weight'] += increment
            if r['measurements']['remaining_weight'] is not None:
                r['measurements']['remaining_weight'] -= increment

    def reasons(self, destination):
        return ['UNKNOWN_INBOUND_CAPACITY'] if (destination in self.unknown_bins or
            self.rack_ids(destination) & self.unknown_racks) else []

    def kinds(self, destination):
        result = set(self._bin_kinds.get(destination, set()))
        for rid in self.rack_ids(destination):
            result.update(self._rack_kinds.get(rid,set()))
        return result

    def snapshot(self, destination):
        # Global records remain identifiable in the immutable plan's pending/simulated
        # arrays. Prefix captures exactly which simulated allocations existed here.
        return dict(destination_id=destination, rack_ids=sorted(self.rack_ids(destination)),
            bin_totals=deepcopy(self._bin_totals.get(destination, {})),
            simulated_prefix=self.simulated_count,
            references='plan.snapshot.pending plus plan.snapshot.simulated[:simulated_prefix], filtered by destination/rack scope')
