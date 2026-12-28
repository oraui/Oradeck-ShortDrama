"""Resolve only explicitly selected, registered character forms to their owner."""
from collections import defaultdict

from models.asset_variant import AssetVariant
from services.video.asset_resolver import normalize_selected_variant_ids, variant_selection_ids


async def direction_name_bindings(facts):
    selected = {}
    identifiers = set()
    for shot in facts['shots']:
        choices = normalize_selected_variant_ids(shot.get('variants'))
        cast = {asset['id']: asset['name'] for asset in shot.get('assets', []) if asset['type'] == 1}
        pairs = [(asset_id, identifier) for asset_id in cast
                 for identifier in variant_selection_ids(choices.get(asset_id)) if identifier is not None]
        selected[shot['sequence']] = (cast, pairs)
        identifiers.update(identifier for _, identifier in pairs)
    forms = {row.id: row for row in await AssetVariant.filter(id__in=list(identifiers))} if identifiers else {}
    bindings = {}
    for sequence, (cast, pairs) in selected.items():
        owners = defaultdict(set)
        for asset_id, identifier in pairs:
            form = forms.get(identifier)
            # A selected id is not proof of ownership: verify its real asset FK.
            if form is None or form.asset_id != asset_id:
                continue
            canonical = cast[asset_id]
            owners[form.name].add(canonical)
            owners[f'{canonical}#{form.name}'].add(canonical)
        # Exact canonical names take precedence; ambiguous form names stay invalid.
        bindings[sequence] = {name: next(iter(names)) for name, names in owners.items()
                              if len(names) == 1 and name not in cast.values()}
    return bindings


def canonical_direction_names(plan, bindings):
    """Normalize identity only; never copy poses, positions or boundary actions.

    The original candidate retains its form labels in the model receipt. Modern
    vs historical costume instructions stay in the actual scene prompt and refs.
    Unknown suffixes, unselected forms and ambiguous names are never stripped.
    """
    normalized = plan.model_copy(deep=True)
    for shot in normalized.shots:
        mapping = bindings.get(shot.sequence, {})
        for state in [*shot.start_states, *shot.end_states]:
            state.name = mapping.get(state.name, state.name)
    return normalized
