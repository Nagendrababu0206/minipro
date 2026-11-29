"""Pure occupancy math, independent of OpenCV or model runtime."""

VACANT = 'VACANT'
OCCUPIED = 'OCCUPIED'
UNCERTAIN = 'UNCERTAIN'


def _percentage(part, whole):
    """Percent rounded to one decimal, or None when there is nothing to divide by."""
    return round(part / whole * 100, 1) if whole else None


def summarize(slots):
    """Summarise a list of slot dicts.

    Each slot needs ``slot_id`` and ``classification`` (VACANT / OCCUPIED /
    anything else counts as UNCERTAIN); ``confidence`` is optional. Percentages
    only use classified (vacant + occupied) bays, so uncertain bays never
    inflate either figure, and they are ``None`` when nothing was classified.
    """
    vacant = sum(s.get('classification') == VACANT for s in slots)
    occupied = sum(s.get('classification') == OCCUPIED for s in slots)
    uncertain = len(slots) - vacant - occupied
    classified = vacant + occupied
    confidences = [s.get('confidence', 0.0) for s in slots]
    vacant_slots = [s for s in slots if s.get('classification') == VACANT]
    # sorted() is stable, so equally confident bays keep their detection order.
    ranked_vacant = sorted(vacant_slots, key=lambda s: -s.get('confidence', 0.0))
    return {
        'total_spaces': len(slots),
        'vacant_spaces': vacant,
        'occupied_spaces': occupied,
        'uncertain_spaces': uncertain,
        'occupancy_percentage': _percentage(occupied, classified),
        'vacancy_percentage': _percentage(vacant, classified),
        'average_confidence': round(sum(confidences) / len(slots), 4) if slots else None,
        'detected_slots': slots,
        'recommendations': [
            {'slot_id': s['slot_id'], 'reason': 'Vacant and ranked by detector confidence.'}
            for s in ranked_vacant
        ],
    }
