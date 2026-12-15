"""Label events (CSV from rules, models or manual review) → kernel observations.

The one translation used by the platform API and the demo renderer. A label
adapter (config/adapters) maps a model/business label to an action atom, an
object type and, optionally, the recipe role whose bound targets the action
can be at. The station binding turns that role into physical target options,
so labels never carry physical positions.
"""
import json
from pathlib import Path

from app.kernel import Observation

ADAPTERS = Path(__file__).resolve().parent.parent.parent / 'config/adapters'
LEVELS = ('as_reported', 'candidate')


def load_adapter(path):
    path = Path(path)
    adapter = json.loads(path.read_text(encoding='utf-8'))
    if adapter.get('schemaVersion') != 'sop.label_adapter.v1' or adapter.get('evidenceLevel') not in LEVELS:
        raise ValueError(f'{path.name} 不是有效的标签适配器')
    return adapter


def adapter_errors(adapter, recipe, binding):
    """Roles the adapter names must exist in the recipe and be bound at the station."""
    errors = []
    for label, entry in adapter['labels'].items():
        role = entry.get('targetRole')
        if role is None:
            continue
        if role not in recipe.get('roles', {}):
            errors.append(f'适配器标签 {label} 的目标角色 {role} 不在工艺中')
        elif not binding.get('roles', {}).get(role):
            errors.append(f'适配器标签 {label} 的目标角色 {role} 未在工位绑定中对应物理目标')
    return errors


def event_observation(event, adapter, binding, source, provider, id, trusted=None):
    """One label event as an observation dict (the platform API wire format).

    trusted=None applies the default policy: a candidate-level adapter never
    yields trusted evidence; otherwise manual and rule events are trusted.
    A caller (e.g. a development demo) may override it explicitly.
    """
    mapped = adapter['labels'].get(str(event.label)) if event.label is not None else None
    if trusted is None:
        trusted = adapter['evidenceLevel'] != 'candidate' and event.status in ('manual', 'rule')
    role = (mapped or {}).get('targetRole')
    options = list(binding['roles'].get(role, [])) if role and not event.target_id else []
    return {
        'id': id, 'source': source, 'start_s': event.start_s, 'end_s': event.end_s,
        'action': mapped['action'] if mapped else None, 'subject': mapped['subject'] if mapped else None,
        'target': event.target_id, 'targetOptions': options, 'trusted': bool(trusted),
        'idle': bool(trusted) and event.label in adapter['idleLabels'], 'status': event.status,
        'confidence': event.confidence, 'completed': event.completed, 'units': event.completed_units,
        'provider': provider, 'label': event.label}


def observation_from_dict(d):
    return Observation(
        source=d['source'], start_s=float(d['start_s']), end_s=float(d['end_s']), action=d.get('action'),
        subject=d.get('subject'), target=d.get('target'), trusted=bool(d.get('trusted', True)),
        idle=bool(d.get('idle', False)), status=d.get('status', 'manual'), confidence=d.get('confidence'),
        completed=d.get('completed'), units=d.get('units'), provider=d.get('provider', ''),
        measurement=d.get('measurement'), id=d.get('id'), label=d.get('label'),
        target_options=tuple(d.get('targetOptions') or ()))
