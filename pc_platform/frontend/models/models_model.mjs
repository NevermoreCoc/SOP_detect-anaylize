// Model registry page, pure parts: metrics, classes, binding-slot compatibility and model replacement metadata.

export const KIND_NAMES = {detector: '框检测', keypoints: '关键点'};
const PALETTE = ['#2563eb', '#d9342b', '#16a34a', '#d97706', '#7c3aed', '#0891b2', '#db2777', '#65a30d', '#9333ea', '#ea580c'];

export const colorOf = cls => PALETTE[cls % PALETTE.length];

export function sizeText(bytes) {
  if (!bytes && bytes !== 0) return '';
  return bytes >= 1 << 20 ? `${(bytes / (1 << 20)).toFixed(1)} MB` : `${Math.max(1, Math.round(bytes / 1024))} KB`;
}

/** [label, value] pairs of the best epoch, judged by the pose metrics for keypoint models. */
export function metricRows(training) {
  const m = training?.metrics;
  if (!m) return [];
  const suffix = m.key?.endsWith('(P)') ? '(P)' : '(B)';
  return [['mAP50-95', 'mAP50-95'], ['mAP50', 'mAP50'], ['精确率', 'precision'], ['召回率', 'recall']]
    .map(([label, key]) => [label, m.best[key + suffix]]).filter(([, v]) => v !== undefined);
}

export function bestMap(training) {
  const m = training?.metrics;
  return m?.key ? m.best[m.key] : undefined;
}

/** Class names the binding's objects take from a detector slot. */
export function requiredClasses(binding, slot) {
  return [...new Set(Object.values(binding?.objects || {}).filter(o => o.model === slot).flatMap(o => o.classes || []))].sort();
}

/** Slots of the binding a model is in, by path or fingerprint. */
export function slotsUsing(binding, model) {
  return Object.entries(binding?.models || {})
    .filter(([, s]) => s.weights && (s.weights === model.path || (model.sha256 && s.sha256 === model.sha256))).map(([slot]) => slot);
}

/** Every slot of the binding taking weights, and whether this model could go there (the service checks again). */
export function slotFits(binding, model) {
  const classes = model.training?.classes;
  return Object.entries(binding?.models || {}).filter(([, s]) => s.kind in KIND_NAMES).map(([slot, s]) => {
    if (s.kind !== model.kind) return {slot, ok: false, reason: `需要${KIND_NAMES[s.kind]}模型`};
    if (s.sha256 && s.sha256 === model.sha256) return {slot, ok: false, reason: '现在用的就是它'};
    if (s.kind === 'detector' && classes) {
      const missing = requiredClasses(binding, slot).filter(c => !classes.includes(c));
      if (missing.length) return {slot, ok: false, reason: `缺类别 ${missing.join('、')}`};
    }
    return {slot, ok: true, reason: ''};
  });
}

/** Where a model is used, telling the published binding from the editor's draft of it. */
export function usage(model, published, draft) {
  const live = slotsUsing(published, model), drafted = slotsUsing(draft, model);
  return [...live.map(slot => drafted.includes(slot) ? `在用：${slot}` : `在用：${slot}（草稿已替换）`),
    ...drafted.filter(slot => !live.includes(slot)).map(slot => `草稿：${slot}`)];
}

/** Videos to tick as training sources by default: those the slot's current model was trained on, if registered. */
export function defaultTrainedOn(binding, slot, videos) {
  const known = new Set(videos.map(v => v.sha256));
  return (binding?.models?.[slot]?.trainedOnVideos || []).filter(v => known.has(v));
}
