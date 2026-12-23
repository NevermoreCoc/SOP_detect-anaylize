// Regression comparison page, pure parts: names, change wording, which rows deserve attention.

export const RESULT = {PASS: '证据满足本配置', FAIL: '发现流程异常', INDETERMINATE: '证据不足，需要复核'};
export const NODE_STATE = {done: '已完成', review: '待复核', candidate: '候选', manual: '待人工确认', unsupported: '无识别',
  idle: '未开始'};
export const PURPOSE = {training: '训练', tuning: '调参', test: '测试'};

const sec = t => t === null || t === undefined ? '—' : `${Number(t).toFixed(1)} 秒`;
export const pct = x => x === null || x === undefined ? '—' : `${(x * 100).toFixed(x >= 0.9995 || x === 0 ? 0 : 1)}%`;

/** One node row's state with its completion time, as shown in a cell. */
export function cell(side) {
  if (!side) return '（没有这个节点）';
  return `${NODE_STATE[side.state] || side.state}${side.completedAt !== null && side.completedAt !== undefined ? ` · ${sec(side.completedAt)}` : ''}`;
}

/** What changed in a node row, in words; '' when nothing did. */
export function changeText(row) {
  switch (row.change) {
    case 'added': return '候选新增的节点';
    case 'removed': return '候选去掉的节点';
    case 'state': return row.direction === 'more' ? '更接近完成' : row.direction === 'less' ? '离完成更远' : '状态不同';
    case 'time': return row.shift_s === undefined ? '完成与否不同' : `完成时刻${row.shift_s > 0 ? '晚' : '早'} ${Math.abs(row.shift_s).toFixed(1)} 秒`;
    default: return '';
  }
}

/** Checks whose observations differ: unmatched intervals, or matched ones that moved more than `tolerance`. */
export function observationDiffs(observations, tolerance = 0.5) {
  return observations.map(o => ({...o, moved: o.matched.filter(m => Math.abs(m.startShift_s) > tolerance || Math.abs(m.endShift_s) > tolerance)}))
    .filter(o => o.onlyA.length || o.onlyB.length || o.moved.length);
}

/** Frame rows, the least agreeing first; `changed` when any frame differs. */
export function frameRows(frames) {
  return (frames || []).map(f => ({...f, changed: Boolean(f.onlyIn || f.trueToFalse || f.falseToTrue || f.becameUnknown || f.becameKnown)}))
    .sort((a, b) => (b.changed - a.changed) || ((a.knownAgreement ?? 2) - (b.knownAgreement ?? 2)) || a.check.localeCompare(b.check));
}

/** Short tags for a finished case: [{text, tone}] with tone ok | warn | bad. */
export function caseTags(summary) {
  if (summary.identical) return [{text: '结果完全一致', tone: 'ok'}];
  const tags = [];
  if (summary.verdictChanged) tags.push({text: '整体结论变化', tone: 'bad'});
  if (summary.nodesChanged) tags.push({text: `${summary.nodesChanged} 个检查项变化`, tone: 'warn'});
  if (summary.moreDone) tags.push({text: `${summary.moreDone} 个更接近完成`, tone: 'ok'});
  if (summary.lessDone) tags.push({text: `${summary.lessDone} 个离完成更远`, tone: 'bad'});
  const only = summary.observationsOnlyA + summary.observationsOnlyB;
  if (only) tags.push({text: `片段：基准独有 ${summary.observationsOnlyA}，候选独有 ${summary.observationsOnlyB}`, tone: 'warn'});
  if (summary.issuesAdded || summary.issuesRemoved) tags.push({text: `问题：新增 ${summary.issuesAdded}，消失 ${summary.issuesRemoved}`, tone: 'warn'});
  if (summary.lowestAgreement && summary.lowestAgreement.knownAgreement < 1)
    tags.push({text: `逐帧一致率最低 ${pct(summary.lowestAgreement.knownAgreement)}（${summary.lowestAgreement.check}）`, tone: 'warn'});
  if (!tags.length) tags.push({text: '只有逐帧条件有细微变化', tone: 'warn'});
  return tags;
}

/** Progress of a case's two runs, in words. */
export function runProgress(status) {
  const one = s => s.status === 'done' ? '完成' : s.status === 'missing' ? '已删除'
    : s.status === 'failed' ? `失败：${s.error || ''}` : s.status === 'running'
    ? `${s.stage === 'facts' ? '提取画面信息' : s.stage === 'preview' ? '生成预览' : s.stage === 'recognize' ? '识别' : s.stage === 'judge' ? '判定' : '准备'} ${Math.round((s.progress || 0) * 100)}%`
    : '排队中';
  return {a: one(status.baselineRun), b: one(status.candidateRun)};
}
