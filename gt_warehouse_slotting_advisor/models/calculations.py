"""Pure deterministic calculations. Quantities are in inventory units, kg and m³."""
import math


def classify(events, a=80, b=95):
    if not 0 < a < b < 100:
        raise ValueError('Invalid ABC thresholds')
    total = sum(events.values())
    cumulative = 0
    result = {}
    for product, count in sorted(events.items(), key=lambda item: (-item[1], item[0])):
        before = cumulative * 100 / total if total else 0
        cumulative += count
        result[product] = {
            'abc': ('a' if before < a else 'b' if before < b else 'c') if count > 0 else 'unclassified',
            'event_share': count * 100 / total if total else 0,
            'cumulative_share': cumulative * 100 / total if total else 0,
        }
    return result


def capacity(volume_limit, weight_limit, volume, weight, complete=True, blocked=False, near=80):
    """None means unknown; zero is an explicit limit. Overload always wins."""
    def dimension(limit, used):
        if limit is None or used is None:
            return None, None
        return limit - used, used / limit * 100 if limit > 0 else None
    rv, uv = dimension(volume_limit, volume)
    rw, uw = dimension(weight_limit, weight)
    if any(x is not None and x < -1e-9 for x in (rv, rw)):
        state = 'over'
    elif blocked:
        state = 'blocked'
    elif not complete or any(x is None for x in (volume_limit, weight_limit, volume, weight)):
        state = 'incomplete'
    elif any(abs(x) < 1e-9 for x in (rv, rw)):
        state = 'full'
    elif any(x is not None and x >= near for x in (uv, uw)):
        state = 'near'
    else:
        state = 'available'
    return dict(remaining_volume=rv, remaining_weight=rw, volume_utilization=uv,
                weight_utilization=uw, readiness=state)


def finite_positive(quantity):
    return isinstance(quantity, (int, float)) and math.isfinite(quantity) and quantity > 0
