"""Phase 3 pure calculations; amounts remain unrounded until presentation."""
import math

VERSION = '3.0.0'


def financial(picks, source_seconds, destination_seconds, policy):
    keys = ('hourly_labor_cost', 'projection_working_days', 'relocation_minutes',
            'additional_expense', 'minimum_benefit', 'maximum_payback_days')
    values = [picks, source_seconds, destination_seconds] + [policy.get(k) for k in keys]
    if any(not isinstance(x, (float, int)) or not math.isfinite(x) or x < 0 for x in values):
        return {'eligible': False, 'reasons': ['INVALID_FINANCIAL_ASSUMPTIONS']}
    if policy['projection_working_days'] <= 0 or policy['maximum_payback_days'] <= 0:
        return {'eligible': False, 'reasons': ['INVALID_FINANCIAL_ASSUMPTIONS']}
    seconds = source_seconds - destination_seconds
    daily_hours = picks * seconds / 3600
    hours = daily_hours * policy['projection_working_days']
    value = hours * policy['hourly_labor_cost']
    labor_hours = policy['relocation_minutes'] / 60
    labor_cost = labor_hours * policy['hourly_labor_cost']
    cost = labor_cost + policy['additional_expense']
    daily_value = daily_hours * policy['hourly_labor_cost']
    payback = cost / daily_value if daily_value > 0 else None
    net = value - cost
    reasons = []
    if seconds <= 0:
        reasons.append('NO_ACCESSIBILITY_IMPROVEMENT')
    if daily_value <= 0:
        reasons.append('NON_POSITIVE_DAILY_BENEFIT')
    if net <= 0:
        reasons.append('NON_POSITIVE_NET_BENEFIT')
    if net < policy['minimum_benefit']:
        reasons.append('MINIMUM_BENEFIT_NOT_MET')
    if payback is not None and payback > policy['maximum_payback_days']:
        reasons.append('MAXIMUM_PAYBACK_EXCEEDED')
    return dict(eligible=not reasons, reasons=reasons, seconds_saved=seconds,
                daily_minutes=daily_hours * 60, projected_hours=hours, labor_value=value,
                labor_hours=labor_hours, labor_cost=labor_cost, relocation_cost=cost,
                daily_value=daily_value, net_benefit=net, payback=payback,
                roi=net / cost * 100 if cost > 0 else None)


def rank_key(candidate):
    f = candidate['financial']
    return (-f['net_benefit'], f['payback'], -f['seconds_saved'],
            -candidate['margin'], candidate['destination_id'])


def deduplicate(obligations):
    """A linked advisor commitment replaces no stock obligation: stock is authoritative.

    Phase 4 adapters must provide standard_keys for ALL represented move components.
    Ambiguous partial links fail closed instead of guessing residual quantities.
    """
    standard = {}
    for o in obligations:
        if o['kind'] == 'pending':
            if o['key'] in standard and standard[o['key']] != o:
                raise ValueError('Conflicting standard obligation identifier')
            standard[o['key']] = o
    result = dict(standard)
    for o in obligations:
        if o['kind'] == 'pending':
            continue
        links = set(o.get('standard_keys', []))
        present = links & standard.keys()
        if present and present != links:
            raise ValueError('Incomplete linked obligation coverage')
        if not present:
            if o['key'] in result and result[o['key']] != o:
                raise ValueError('Conflicting obligation identifier')
            result[o['key']] = o
    return list(result.values())
