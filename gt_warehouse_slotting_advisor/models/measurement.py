"""Batch physical measurements and reusable, conservative placement validation."""
from collections import defaultdict
import math

from odoo import fields, models, _
from odoo.exceptions import AccessError, ValidationError

from .calculations import capacity, finite_positive


class LocationLimits(models.Model):
    _inherit = 'gt.slotting.location.profile'

    volume_limit_known = fields.Boolean(help='Distinguishes an explicitly zero volume limit from missing capacity. Positive limits are always known.')
    weight_limit_known = fields.Boolean(help='Distinguishes an explicitly zero load limit from missing capacity. Positive limits are always known.')
    fixed_load = fields.Float(string='Additional fixed gross load (kg)', help='Measured equipment or handling load not present in quants.')
    fixed_load_known = fields.Boolean(default=True, help='Clear when additional physical load is material but unmeasured.')
    mixing_policy = fields.Selection(selection_add=[('category', 'Same category only')], ondelete={'category': 'set default'})

    def _validate_configuration(self):
        super()._validate_configuration()
        if any(r.fixed_load < 0 for r in self):
            raise ValidationError(_('Fixed physical load cannot be negative.'))


class Measurement(models.AbstractModel):
    _name = 'gt.slotting.measurement'
    _description = 'Physical occupancy and compatibility services'

    def _scope(self, run):
        run.ensure_one()
        run.check_access('read')
        if not self.env.su and (run.company_id not in self.env.companies or run.warehouse_id not in self.env.user.slotting_warehouse_ids):
            raise AccessError(_('Warehouse is outside your advisor scope.'))

    def live_occupancy(self, run_id):
        """Authorized live measurement, never a reservation. Does not write snapshots."""
        run = self.env['gt.slotting.run'].browse(run_id)
        self._scope(run)
        result = self._measure(run, run._locations())
        result['skus'] = {'%s:%s' % key: value for key, value in result['skus'].items()}
        return result

    def _measure(self, run, locations):
        self._scope(run)
        # Count-only completeness audits never reveal hidden quantities or record IDs.
        # An ORM-filtered partial warehouse must not produce a capacity approval.
        self.env['stock.location'].flush_model(['company_id', 'parent_path', 'usage'])
        self.env.cr.execute('''SELECT count(*) FROM stock_location
            WHERE company_id = %s AND parent_path LIKE %s AND usage = 'internal' ''',
            [run.company_id.id, run.warehouse_id.view_location_id.parent_path + '%'])
        if self.env.cr.fetchone()[0] != len(locations):
            raise AccessError(_('Inventory location access is insufficient for a complete warehouse analysis.'))
        quants = self.env['stock.quant'].search([
            ('company_id', '=', run.company_id.id), ('location_id', 'in', locations.ids),
            '|', ('quantity', '!=', 0), ('reserved_quantity', '!=', 0)])
        self.env['stock.quant'].flush_model(['company_id', 'location_id', 'quantity', 'reserved_quantity'])
        self.env.cr.execute('''SELECT count(*) FROM stock_quant WHERE company_id = %s
            AND location_id = ANY(%s) AND (quantity != 0 OR reserved_quantity != 0)''',
            [run.company_id.id, locations.ids])
        if self.env.cr.fetchone()[0] != len(quants):
            raise AccessError(_('Inventory stock access is insufficient for a complete warehouse analysis.'))
        profiles = self.env['gt.slotting.location.profile'].with_context(active_test=True).search([
            ('company_id', '=', run.company_id.id), ('warehouse_id', '=', run.warehouse_id.id)])
        product_profiles = self.env['gt.slotting.product.profile'].with_context(active_test=True).search([
            ('company_id', '=', run.company_id.id), ('product_id', 'in', quants.product_id.ids)])
        pp = {p.product_id.id: p for p in product_profiles}
        lp = {p.location_id.id: p for p in profiles}
        bins, skus, errors = {}, {}, set()
        def issue(code, product=0, location=0, rack=0):
            errors.add((code, product, location, rack))
        for loc in locations:
            profile = lp.get(loc.id)
            bins[loc.id] = dict(location_id=loc.id, profile_id=profile.id if profile else False,
                occupied_weight=0.0, occupied_volume=0.0, complete=True, weight_complete=True,
                product_ids=set(), products={}, reasons=set())
        packages = defaultdict(list)
        for quant in quants:
            product, loc, qty = quant.product_id, quant.location_id, quant.quantity
            b = bins[loc.id]
            key = (product.id, loc.id)
            sku = skus.setdefault(key, dict(physical=0.0, negative=0.0, reserved=0.0, unreserved=0.0,
                unsupported=0.0, executable=0.0, reasons=set(), quant_ids=[], quantity_anomalies=[]))
            sku['quant_ids'].append(quant.id)
            reasons = set()
            reserved = quant.reserved_quantity
            if not math.isfinite(qty) or not math.isfinite(reserved):
                b['complete'] = b['weight_complete'] = False
                reasons.update(('UNKNOWN_PHYSICAL_LOAD', 'UNSUPPORTED_STOCK_CONFIGURATION'))
                sku['quantity_anomalies'].append(dict(quant_id=quant.id, quantity=repr(qty), reserved_quantity=repr(reserved)))
                qty = qty if math.isfinite(qty) else 0
                reserved = reserved if math.isfinite(reserved) else 0
            if qty < 0:
                reasons.add('NEGATIVE_STOCK')
                b['complete'] = b['weight_complete'] = False
            # Never offset physical positive stock using a negative anomaly.
            positive = max(0, qty)
            sku['physical'] += positive
            sku['negative'] += min(0, qty)
            sku['reserved'] += reserved
            b['products'][product.id] = b['products'].get(product.id, 0) + positive
            if positive:
                b['product_ids'].add(product.id)
            profile = pp.get(product.id)
            if reserved > 0:
                reasons.add('RESERVED_STOCK_PRESENT')
            if reserved < 0 or reserved > positive:
                reasons.add('UNSUPPORTED_STOCK_CONFIGURATION')
                b['complete'] = b['weight_complete'] = False
            if product.tracking or quant.lot_id:
                reasons.add('TRACKED_STOCK_PRESENT')
            if quant.owner_id:
                reasons.add('THIRD_PARTY_OWNED_STOCK')
            if quant.package_id:
                reasons.add('PACKAGED_STOCK_PRESENT')
                outer = quant.package_id
                while outer.parent_package_id:
                    outer = outer.parent_package_id
                packages[(outer.id, loc.id)].append(quant)
            if positive:
                for dimension in ('length', 'width', 'height', 'weight', 'volume'):
                    value = getattr(profile, 'effective_' + dimension if dimension in ('weight', 'volume') else dimension, 0) if profile else 0
                    if not finite_positive(value):
                        reasons.add('MISSING_PRODUCT_' + dimension.upper())
                if not profile or profile.readiness != 'ready' or not profile.storage_eligible:
                    reasons.add('UNSUPPORTED_STOCK_CONFIGURATION')
                # Package occupancy is measured once at the outermost container below.
                if not quant.package_id:
                    if profile and finite_positive(profile.effective_weight):
                        b['occupied_weight'] += positive * profile.effective_weight
                    else:
                        b['complete'] = b['weight_complete'] = False
                    if profile and finite_positive(profile.effective_volume):
                        b['occupied_volume'] += positive * profile.effective_volume
                    else:
                        b['complete'] = False
            if reasons:
                # Reservations affect their actual quantity; tracked/owned/packaged or
                # unmeasured quants affect the entire quant. Their union is counted once.
                sku['unsupported'] += positive if reasons - {'RESERVED_STOCK_PRESENT'} else min(positive, max(0, reserved))
            sku['reasons'].update(reasons)
            for code in reasons:
                issue(code, product.id, loc.id)
        # Explicit positive shipping_weight is a gross measurement; package-type dimensions
        # are the standard external dimensions. Never add contained volume or weight again.
        package_records = self.env['stock.package'].browse(list({k[0] for k in packages}))
        package_by_id = {p.id: p for p in package_records}
        length_uom = self.env['product.template']._get_length_uom_id_from_ir_config_parameter()
        weight_uom = self.env['product.template']._get_weight_uom_id_from_ir_config_parameter()
        meter, kg = self.env.ref('uom.product_uom_meter'), self.env.ref('uom.product_uom_kgm')
        package_locations = defaultdict(set)
        for package_id, location_id in packages:
            package_locations[package_id].add(location_id)
        for (package_id, location_id), contents in packages.items():
            package, b = package_by_id[package_id], bins[location_id]
            pt = package.package_type_id
            dims = [pt.packaging_length, pt.width, pt.height] if pt else []
            reliable = len(package_locations[package_id]) == 1 and package.location_id.id == location_id
            volume_known = reliable and len(dims) == 3 and all(finite_positive(x) for x in dims)
            weight_known = reliable and finite_positive(package.shipping_weight)
            if volume_known:
                b['occupied_volume'] += (length_uom._compute_quantity(dims[0], meter, round=False)
                    * length_uom._compute_quantity(dims[1], meter, round=False)
                    * length_uom._compute_quantity(dims[2], meter, round=False))
            if weight_known:
                b['occupied_weight'] += weight_uom._compute_quantity(package.shipping_weight, kg, round=False)
            if not volume_known or not weight_known:
                b['complete'] = False
                b['weight_complete'] &= bool(weight_known)
                issue('UNKNOWN_PACKAGE_OCCUPANCY', location=location_id)
                for quant in contents:
                    skus[(quant.product_id.id, location_id)]['reasons'].add('UNKNOWN_PACKAGE_OCCUPANCY')
        location_errors = defaultdict(set)
        for code, ignored_product, location, ignored_rack in errors:
            location_errors[location].add(code)
        for loc in locations:
            b, profile = bins[loc.id], lp.get(loc.id)
            vl = profile.volume if profile and (profile.volume > 0 or profile.volume_limit_known) else None
            wl = profile.max_weight if profile and (profile.max_weight > 0 or profile.weight_limit_known) else None
            if not profile:
                issue('INVALID_LOCATION_PROFILE', location=loc.id)
            if vl is None or wl is None:
                issue('MISSING_BIN_CAPACITY', location=loc.id)
            if not profile or min(profile.length, profile.width, profile.height) <= 0:
                issue('MISSING_BIN_DIMENSIONS', location=loc.id)
            if not profile or profile.accessibility == 'unknown' or profile.access_seconds <= 0:
                issue('MISSING_ACCESSIBILITY_DATA', location=loc.id)
            if profile:
                b['occupied_weight'] += profile.fixed_load
                if not profile.fixed_load_known:
                    b['complete'] = b['weight_complete'] = False
                    issue('UNKNOWN_PHYSICAL_LOAD', location=loc.id)
            if not b['complete']:
                issue('INCOMPLETE_OCCUPANCY', location=loc.id)
            b['measurements'] = dict(volume_limit=vl, weight_limit=wl,
                occupied_volume=b['occupied_volume'] if b['complete'] else None,
                occupied_weight=b['occupied_weight'] if b['weight_complete'] else None,
                **capacity(vl, wl, b['occupied_volume'], b['occupied_weight'], complete=b['complete'],
                           blocked=not profile or not profile.destination_eligible))
            # Known overload is kept; remaining usable capacity is unknown on incomplete data.
            if not b['complete']:
                b['measurements'].update(remaining_volume=None, remaining_weight=None,
                                         volume_utilization=None, weight_utilization=None)
            b['readiness'] = b['measurements']['readiness']
            if b['readiness'] == 'over':
                issue('BIN_OVER_CAPACITY', location=loc.id)
            b['product_count'] = len(b['product_ids'])
            b['product_ids'] = sorted(b['product_ids'])
            b['reasons'] = sorted(location_errors[loc.id])
        racks = {}
        for profile in profiles.filtered(lambda p: p.profile_type == 'rack'):
            members = [loc.id for loc in locations if loc.parent_path.startswith(profile.location_id.parent_path)]
            load = sum(bins[loc]['occupied_weight'] for loc in members)
            # An internal rack root's fixed load was included with its exact occupancy already.
            if profile.location_id.id not in bins:
                load += profile.fixed_load
            complete = profile.fixed_load_known and all(bins[loc]['weight_complete'] for loc in members)
            limit = profile.max_weight if profile.max_weight > 0 or profile.weight_limit_known else None
            result = capacity(1, limit, 0, load, complete=complete)
            if limit is None:
                issue('MISSING_RACK_LOAD_LIMIT', rack=profile.id)
            if not complete:
                issue('UNKNOWN_PHYSICAL_LOAD', rack=profile.id)
                result.update(remaining_weight=None, weight_utilization=None)
            if result['readiness'] == 'over':
                issue('RACK_OVER_CAPACITY', rack=profile.id)
            racks[profile.id] = dict(profile_id=profile.id, occupied_weight=load, complete=complete,
                readiness=result['readiness'], measurements=dict(weight_limit=limit, member_location_ids=members, **result))
        for (product, location), sku in skus.items():
            sku['unreserved'] = max(0, sku['physical'] - sku['reserved'])
            if not bins[location]['complete']:
                sku['reasons'].add('INCOMPLETE_OCCUPANCY')
            sku['executable'] = sku['physical'] if not sku['reasons'] else 0
            sku['reasons'] = sorted(sku['reasons'])
            bins[location]['measurements'].setdefault('stock_quantities', {})[str(product)] = dict(sku)
        return dict(bins=bins, racks=racks, skus=skus, errors=sorted(errors))

    def _store(self, run, live):
        self.env['gt.slotting.occupancy.line']._store_rows(run, [
            {k: row[k] for k in ('location_id', 'profile_id', 'occupied_weight', 'occupied_volume', 'complete', 'product_count', 'readiness', 'measurements')}
            for row in live['bins'].values()])
        self.env['gt.slotting.rack.line']._store_rows(run, list(live['racks'].values()))
        run._store_exceptions(live['errors'])

    def source_eligibility(self, run_id, product_id, source_id):
        live = self.live_occupancy(run_id)
        if source_id not in live['bins']:
            return dict(eligible=False, reasons=['WAREHOUSE_SCOPE_MISMATCH'], executable=0)
        sku = live['skus'].get('%s:%s' % (product_id, source_id))
        if not sku:
            return dict(eligible=False, reasons=['UNSUPPORTED_STOCK_CONFIGURATION'], executable=0)
        return dict(sku, eligible=sku['executable'] > 0)

    def validate_placement(self, run_id, product_id, quantity, source_id, destination_id, obligations=None):
        """Live full-SKU validator. Obligations are additional product/quantity commitments.

        Caller supplies commitments for future Phase 3 workflows; they are never persisted.
        """
        return self.validate_placements(run_id, [dict(product_id=product_id, quantity=quantity,
            source_id=source_id, destination_id=destination_id, obligations=obligations)])[0]

    def validate_placements(self, run_id, proposals):
        """Batch validation against one live measurement. No capacity commitments are made."""
        if not proposals or len(proposals) > 500:
            raise ValidationError(_('Supply between one and 500 proposals per validation batch.'))
        run = self.env['gt.slotting.run'].browse(run_id)
        self._scope(run)
        run._authorize()  # capacity planning requires planner permission and standard stock access
        live = self._measure(run, run._locations())
        products = {p['product_id'] for p in proposals}
        products.update(o['product_id'] for p in proposals for o in p.get('obligations') or [])
        profiles = self.env['gt.slotting.product.profile'].with_context(active_test=True).search([
            ('company_id', '=', run.company_id.id), ('product_id', 'in', list(products))])
        profile_map = {p.product_id.id: p for p in profiles}
        return [self._validate_placement(run, live, profile_map, **proposal) for proposal in proposals]

    def _validate_placement(self, run, live, profile_map, product_id, quantity, source_id, destination_id, obligations=None, leaf_ids=None, native_inputs=None):
        product = self.env['product.product'].with_context(active_test=False).browse(product_id)
        product.check_access('read')
        # Browse each explicitly, including identical-source requests.
        source = self.env['stock.location'].with_context(active_test=False).browse(source_id)
        destination = self.env['stock.location'].with_context(active_test=False).browse(destination_id)
        source.check_access('read')
        destination.check_access('read')
        reasons, restrictions = set(), []
        if product.company_id and product.company_id != run.company_id:
            reasons.add('WAREHOUSE_SCOPE_MISMATCH')
        if source_id not in live['bins'] or destination_id not in live['bins']:
            return dict(eligible=False, reasons=['WAREHOUSE_SCOPE_MISMATCH'], complete=False)
        if not finite_positive(quantity):
            return dict(eligible=False, reasons=['UNSUPPORTED_STOCK_CONFIGURATION'],
                        required_weight=None, required_volume=None, complete=False)
        if source_id == destination_id:
            reasons.add('INVALID_LOCATION_PROFILE')
        b = live['bins'][destination_id]
        source_sku = live['skus'].get((product_id, source_id), {})
        reasons.update(source_sku.get('reasons', ['UNSUPPORTED_STOCK_CONFIGURATION']))
        if not finite_positive(quantity) or product.uom_id.compare(quantity, source_sku.get('physical', 0)) != 0:
            reasons.add('UNSUPPORTED_STOCK_CONFIGURATION')
        profile = profile_map.get(product_id, self.env['gt.slotting.product.profile'])
        dp = self.env['gt.slotting.location.profile'].browse(b['profile_id'])
        if not profile or profile.readiness != 'ready' or not profile.storage_eligible:
            reasons.add('INVALID_PRODUCT_MEASUREMENTS')
        leaf = destination_id in leaf_ids if leaf_ids is not None else not self.env['stock.location'].with_context(active_test=False).search_count([('location_id', '=', destination_id)])
        if not dp or not dp.destination_eligible or dp.readiness != 'ready' or not destination.active or destination.usage != 'internal' or not leaf:
            reasons.add('INVALID_LOCATION_PROFILE')
        if not b['complete']:
            reasons.add('INCOMPLETE_OCCUPANCY')
        if dp and profile and any(profile[d] > dp[d] for d in ('length', 'width', 'height')):
            reasons.add('INVALID_PRODUCT_MEASUREMENTS')
        # Category restrictions include descendants. Same-category mixing means exact category.
        path = product.categ_id.parent_path or ''
        if dp.category_ids and not any(str(c.id) in path.strip('/').split('/') for c in dp.category_ids):
            reasons.add('CATEGORY_RESTRICTION')
        occupied = dict(b['products'])
        extra_weight = extra_volume = 0.0
        for obligation in obligations or []:
            other = self.env['product.product'].browse(obligation['product_id'])
            other.check_access('read')
            amount = obligation['quantity']
            if not finite_positive(amount) or (other.company_id and other.company_id != run.company_id):
                raise ValidationError(_('Projected obligations require positive quantities and company-consistent products.'))
            op = profile_map.get(other.id, self.env['gt.slotting.product.profile'])
            if not op or op.readiness != 'ready':
                reasons.add('INVALID_PRODUCT_MEASUREMENTS')
            else:
                extra_weight += amount * op.effective_weight
                extra_volume += amount * op.effective_volume
            occupied[other.id] = occupied.get(other.id, 0) + amount
        others = self.env['product.product'].with_context(active_test=False).browse([p for p, qty in occupied.items() if qty > 0])
        if dp.mixing_policy == 'single' and any(p.id != product_id for p in others):
            reasons.add('MIXING_RESTRICTION')
        if dp.mixing_policy == 'category' and any(p.categ_id != product.categ_id for p in others):
            reasons.add('MIXING_RESTRICTION')
        weight = quantity * profile.effective_weight if profile and finite_positive(profile.effective_weight) else None
        volume = quantity * profile.effective_volume if profile and finite_positive(profile.effective_volume) else None
        measures = b['measurements']
        available_w, available_v = measures['remaining_weight'], measures['remaining_volume']
        if available_w is None or available_v is None:
            reasons.add('MISSING_BIN_CAPACITY')
        if weight is None or volume is None:
            reasons.add('INVALID_PRODUCT_MEASUREMENTS')
        elif available_w is not None and available_v is not None and (weight + extra_weight > available_w + 1e-9 or volume + extra_volume > available_v + 1e-9):
            reasons.add('BIN_OVER_CAPACITY')
        source_racks = {rid for rid, rack in live['racks'].items() if source_id in rack['measurements']['member_location_ids']}
        destination_racks = {rid for rid, rack in live['racks'].items() if destination_id in rack['measurements']['member_location_ids']}
        available_rack = None
        if not destination_racks:
            reasons.add('MISSING_RACK_LOAD_LIMIT')
        for rid in destination_racks:
            rack = live['racks'][rid]
            available_rack = rack['measurements']['remaining_weight']
            # Existing source stock already contributes to the same aggregate rack load.
            increment = extra_weight + (0 if rid in source_racks else weight or 0)
            if weight is None:
                reasons.add('UNKNOWN_PHYSICAL_LOAD')
            if not rack['complete'] or available_rack is None:
                reasons.add('UNKNOWN_PHYSICAL_LOAD')
            elif increment > available_rack + 1e-9:
                reasons.add('RACK_OVER_CAPACITY')
        category = destination.storage_category_id
        if category:
            restrictions.append('standard_storage_category:%s' % category.id)
            # Supported native API also applies live standard inbound/forecast restrictions.
            # Native exclusion context is for trusted transfer internals, not public
            # capacity planning. A caller must not hide inbound obligations with it.
            if native_inputs is None:
                if not destination.with_context(exclude_sml_ids=set())._check_can_be_used(
                        product, quantity=quantity, location_qty=occupied.get(product_id, 0)):
                    reasons.add('STORAGE_CATEGORY_RESTRICTION')
            else:
                # Batched equivalent of the verified native loose-product branch. The
                # conservative measured checks below also forbid native outbound credits.
                native = native_inputs[destination_id]
                if category.max_weight < native['forecast_weight'] + product.weight * quantity:
                    reasons.add('STORAGE_CATEGORY_RESTRICTION')
                if category.allow_new_product == 'same' and native['incoming_products'] - {product_id}:
                    reasons.add('STORAGE_CATEGORY_RESTRICTION')
            cat_weight = self.env['product.template']._get_weight_uom_id_from_ir_config_parameter()._compute_quantity(category.max_weight, self.env.ref('uom.product_uom_kgm'), round=False)
            if weight is None or b['occupied_weight'] + weight + extra_weight > cat_weight + 1e-9:
                reasons.add('STORAGE_CATEGORY_RESTRICTION')
            caps = category.product_capacity_ids.filtered(lambda c: c.product_id == product)
            if caps and occupied.get(product_id, 0) + quantity > caps.quantity:
                reasons.add('STORAGE_CATEGORY_RESTRICTION')
            if category.allow_new_product == 'empty' and any(occupied.values()):
                reasons.add('STORAGE_CATEGORY_RESTRICTION')
            if category.allow_new_product == 'same' and any(p.id != product_id for p in others):
                reasons.add('STORAGE_CATEGORY_RESTRICTION')
        return dict(eligible=not reasons, reasons=sorted(reasons), required_weight=weight, required_volume=volume,
            available_bin_weight=available_w, available_bin_volume=available_v, available_rack_load=available_rack,
            restrictions=restrictions, complete=b['complete'] and weight is not None and volume is not None,
            assumptions=['Fixed orientation; no geometric packing guarantee', 'Live measurements are not reservations',
                         'Category descendants accepted; exact category for category mixing', 'Full source SKU only'])
