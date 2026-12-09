"""Guards for front-end bugs that a Python-only suite would never notice."""
from pathlib import Path

STATIC = Path(__file__).parents[1] / 'parkvision' / 'static'


def test_card_lookup_does_not_use_css_escape_with_get_element_by_id():
    # CSS.escape('places:abc') -> 'places\\:abc', which getElementById never matches,
    # so clicking a marker or result row silently failed to scroll to its card.
    source = (STATIC / 'parking_map.js').read_text(encoding='utf-8-sig')
    assert 'CSS.escape' not in source


def test_no_encoding_damage_in_map_script():
    source = (STATIC / 'parking_map.js').read_text(encoding='utf-8-sig')
    assert "join(' ? ')" not in source and '�' not in source
