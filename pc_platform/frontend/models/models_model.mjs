// Model library page, pure parts: metrics, classes, conversion state and which objects use a model.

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

export const STATE_NAMES = {queued: '排队中', running: '转换中', done: '已转好', failed: '转换失败', missing: '该边缘端没有',
  files: '已拷贝·待转换', onnx: '仅 ONNX', unknown: '连不上'};

/** 目标边缘端上这个模型的显示文字：区分已转好、转换中、手动拷贝（只有 pt / 只有 onnx）与没收到。 */
export function targetStateText(target) {
  const state = target?.state, files = target?.files || {};
  if (state === 'files' || state === 'onnx'
      || (target?.manual && !['done', 'queued', 'running', 'failed'].includes(state))) {
    if (files.onnx && !files.pt) return '仅 ONNX（缺 pt）';
    if (files.pt && files.onnx) return '已拷贝 pt+onnx';
    if (files.pt) return '已拷贝 pt';
    return '已拷贝';
  }
  return STATE_NAMES[state] || state || '状态未知';
}

/** PC 模型库里有哪些文件：pt、pt+onnx，或只有 onnx（缺 .pt，无法转换）。 */
export function pcFilesText(model) {
  const files = model?.files || {pt: model?.exists !== false, onnx: !!model?.onnxPath};
  if (files.pt && files.onnx) return 'pt + onnx';
  if (files.pt) return 'pt';
  if (files.onnx) return '仅 onnx（缺 .pt，无法转换）';
  return '无文件';
}

/** 目标上已有 .pt 且不在转换中/已转好时，可以触发一次转换（手动拷贝的 pt 也能转）。 */
export function canConvert(target) {
  if (!target || !(target.files || {}).pt) return false;
  return !['queued', 'running', 'done', 'unknown'].includes(target.state);
}

/** One line about the 边缘端 conversions of a model: how many are done and whether any failed. */
export function conversionText(model) {
  const targets = Object.values(model?.conversions || {});
  if (!targets.length) return '还没送到边缘端转换';
  const done = targets.filter(t => t.state === 'done').length;
  const failed = targets.filter(t => t.state === 'failed' || t.state === 'missing').length;
  const busy = targets.filter(t => t.state === 'queued' || t.state === 'running').length;
  const copied = targets.filter(t => t.state === 'files' || t.state === 'onnx').length;
  const offline = targets.filter(t => t.state === 'unknown').length;
  const parts = [];
  if (done) parts.push(`已转好 ${done} 台`);
  if (busy) parts.push(`${busy} 台转换中`);
  if (offline) parts.push(`${offline} 台连不上`);
  if (copied) parts.push(`${copied} 台已拷贝未转换`);
  if (failed) parts.push(`${failed} 台未成功`);
  return parts.join(' · ');
}

/** 对象可选的模型：模型库里已在至少一台边缘端上转换成功（送到了边缘端）的模型。
 *  绑定里已有的其它模型位置不算候选——旧权重（outputs/ 下的训练产物）不会再出现在选择列表里。 */
export function selectable(kind, models) {
  return (models || []).filter(m => m.kind === kind && m.exists && m.files?.pt !== false
    && (m.converted || []).length);
}

/** 模型库里还没在边缘端上转换成功的模型（新上传只进了 PC、或转换中/失败）：
 *  下拉里以禁用项列出，让用户看得见新模型，也知道要先在模型管理里送到边缘端并转换。 */
export function pending(kind, models) {
  return (models || []).filter(m => (!m.kind || m.kind === kind) && m.exists && m.files?.pt !== false
    && !(m.converted || []).length);
}

/** Slots of the binding a model is in, by path or fingerprint. */
export function slotsUsing(binding, model) {
  return Object.entries(binding?.models || {})
    .filter(([, s]) => s.weights && (s.weights === model.path || (model.sha256 && s.sha256 === model.sha256))).map(([slot]) => slot);
}

/** Objects pointed at this model, telling the published binding from the editor's draft of it. */
export function objectsUsing(binding, model) {
  const slots = new Set(slotsUsing(binding, model));
  return Object.entries(binding?.objects || {}).filter(([, o]) => slots.has(o.model)).map(([id]) => id);
}

export function usage(model, published, draft) {
  const live = objectsUsing(published, model), drafted = objectsUsing(draft, model);
  return [...live.map(id => drafted.includes(id) ? `在用：${id}` : `在用：${id}（草稿已改）`),
    ...drafted.filter(id => !live.includes(id)).map(id => `草稿：${id}`)];
}
