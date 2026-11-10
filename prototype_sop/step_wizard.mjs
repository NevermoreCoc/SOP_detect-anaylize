// New-step guide and new-action form, pure parts: plain-language sentences, mistake checks, applying a step.
// Every way of adding a step goes through here, so a step is never added half configured.

export const MODE_TEXT = {coverage: '每个位置各做一次', count: '累计做够次数'};

const nextId = (prefix, taken) => { let n = 1; while (taken.has(`${prefix}${n}`)) n += 1; return `${prefix}${n}`; };
export const checksOf = recipe => recipe.cards.flatMap(card => card.checks.map(check => ({card, check})));

/** One sentence saying what a step asks for, as the kernel will read it. */
export function sentence(check, {recipe, binding, atoms, subjects}) {
  const titleOf = id => checksOf(recipe).find(x => x.check.id === id)?.check.title || id;
  const targets = (binding.roles?.[check.targets] || []).map(t => binding.targetNames?.[t] || t);
  const atom = atoms[check.atom]?.name || check.atom;
  const unit = atoms[check.atom]?.unit || '次';
  const what = check.requirement?.type === 'count'
    ? `累计做够 ${check.requirement.count} ${unit}「${atom}」`
    : targets.length > 1 ? `对 ${targets.join('、')} 各做一次「${atom}」` : `对 ${targets[0] || '（未指定位置）'} 做「${atom}」`;
  const deps = (check.requires || []).map(d => `${d.from.map(titleOf).map(t => `「${t}」`).join('、')}${d.scope === 'same_target' ? '在同一位置' : ''}完成后`);
  const how = check.recognition ? '由画面识别（结果需复核，验收后才算数）' : (check.evidenceSources || []).includes('manual') ? '只认人工确认' : '目前只能人工确认';
  return `${deps.length ? `${deps.join('，')}，` : '任何时候都可以'}用${subjects[check.subject] || check.subject || '？'}${what}；${how}。`;
}

/** Library actions whose names look like the one being typed (to avoid adding the same action twice). */
export function similarAtoms(name, atoms) {
  const text = String(name || '').trim();
  if (!text) return [];
  return Object.entries(atoms).filter(([, a]) => {
    if (a.name.includes(text) || text.includes(a.name)) return true;
    const shared = [...new Set(text)].filter(ch => a.name.includes(ch) && !/[／/、\s]/.test(ch)).length;
    return shared >= 2 && shared / Math.min(text.length, a.name.length) >= 0.5;
  }).map(([id, a]) => ({id, name: a.name}));
}

/** Mistakes in the new-action form: [message]. */
export function atomErrors(form, library) {
  const errors = [];
  const name = String(form.name || '').trim();
  if (!name) errors.push('请填写动作名称');
  else if (Object.values(library.atoms).some(a => a.name === name)) errors.push(`动作库里已有“${name}”，直接选用即可`);
  if (!String(form.unit || '').trim()) errors.push('请填写计数单位（如 次、处、圈）');
  if (!(form.mode in MODE_TEXT)) errors.push('请选择怎样算完成');
  if (!form.subject && !String(form.subjectName || '').trim()) errors.push('请选择或填写操作对象');
  if (!form.subject && Object.values(library.subjects).includes(String(form.subjectName || '').trim()))
    errors.push(`操作对象“${String(form.subjectName).trim()}”已存在，请直接选择`);
  return errors;
}

const lines = text => String(text || '').split(/[\n,，、;；]+/).map(s => s.trim()).filter(Boolean);

/** The checks a new step may depend on: all existing ones; those of the card it follows come first, pre-ticked. */
export function suggestedRequires(recipe, afterCardId) {
  return recipe.cards.find(c => c.id === afterCardId)?.checks.map(c => c.id) || [];
}

/** {errors, warnings} for the new-step form, before anything is changed. */
export function stepProblems(form, {recipe, binding, atoms}) {
  const errors = [], warnings = [];
  const title = String(form.title || '').trim();
  if (!title) errors.push('请填写工步名称');
  if (!atoms[form.atom]) errors.push('请选择动作');
  if (!form.subject) errors.push('请选择操作对象');
  let targets = [];
  if (form.roleMode === 'new') {
    const name = String(form.newRoleName || '').trim();
    targets = lines(form.newTargets);
    if (!name) errors.push('请给新的位置组起个名字（如“指示器O型圈槽”）');
    else if (Object.values(recipe.roles || {}).includes(name)) errors.push(`位置组“${name}”已存在，请直接选择`);
    if (!targets.length) errors.push('新的位置组至少要有一个具体位置');
    if (new Set(targets).size !== targets.length) errors.push('具体位置的名字不能重复');
  } else if (!recipe.roles?.[form.role]) {
    errors.push('请选择在哪些位置做');
  } else {
    targets = binding.roles?.[form.role] || [];
    if (!targets.length) errors.push('这个位置组还没有对应到工位上的具体位置，请到“对象与工位”补上，或新建位置组');
  }
  if (form.mode === 'count' && !(Number.isInteger(Number(form.count)) && Number(form.count) >= 1)) errors.push('次数须是正整数');
  if (!(form.mode in MODE_TEXT)) errors.push('请选择怎样算完成');
  if (form.cardMode === 'new' && !String(form.cardTitle || '').trim()) errors.push('请填写新卡片的名称');
  if (form.cardMode === 'existing' && !recipe.cards.some(c => c.id === form.card)) errors.push('请选择放进哪张卡片');
  if (form.roleMode !== 'new' && atoms[form.atom] && form.subject) {
    const twin = checksOf(recipe).find(x => x.check.atom === form.atom && x.check.subject === form.subject && x.check.targets === form.role);
    if (twin) errors.push(`和已有的「${twin.check.title || twin.check.id}」动作、对象、位置完全相同，判定时分不清证据属于哪一个。`
      + `要多做几遍，请关掉向导，把「${twin.check.title || twin.check.id}」的完成条件改成累计次数；若是另一个零件，请选或新建对应的位置`);
  }
  const requires = form.requires || [];
  if (form.scope === 'same_target' && requires.length) {
    const overlapping = requires.filter(id => {
      const parent = checksOf(recipe).find(x => x.check.id === id)?.check;
      const parentTargets = binding.roles?.[parent?.targets] || [];
      return form.roleMode !== 'new' && parentTargets.some(t => targets.includes(t));
    });
    if (overlapping.length !== requires.length)
      errors.push('“同一位置完成即可”要求前置步骤和本步做在相同的位置上；位置不同时请选“前面的步骤全部完成”');
  }
  if (!requires.length && recipe.cards.length) warnings.push('没有选前置步骤：任何时候做都算，顺序不会被检查');
  if (form.recognition === 'none') warnings.push('先只能人工确认；之后可在本步的“识别配置”里补上');
  if (form.roleMode === 'new') warnings.push('新建的位置组会同时写进工位绑定；发布时工艺和工位绑定一起出新版本');
  return {errors, warnings};
}

/** Copies of the recipe and binding with the new step in place: {recipe, binding, cardId, checkId}. */
export function applyStep(form, {recipe, binding}) {
  const r = structuredClone(recipe), b = structuredClone(binding);
  let role = form.role;
  if (form.roleMode === 'new') {
    role = nextId('role_', new Set(Object.keys(r.roles || {})));
    r.roles = {...r.roles, [role]: String(form.newRoleName).trim()};
    const taken = new Set([...Object.keys(b.targetNames || {}), ...Object.values(b.roles || {}).flat()]);
    const ids = lines(form.newTargets).map(name => { const id = nextId('target_', taken); taken.add(id); b.targetNames = {...b.targetNames, [id]: name}; return id; });
    b.roles = {...b.roles, [role]: ids};
  }
  const checkId = nextId('step-', new Set(checksOf(r).map(x => x.check.id)));
  const check = {id: checkId, title: String(form.title).trim(), atom: form.atom, subject: form.subject, targets: role,
    requirement: form.mode === 'count' ? {type: 'count', count: Number(form.count)} : {type: 'coverage'},
    requires: (form.requires || []).length ? [{from: [...form.requires], scope: form.scope === 'same_target' ? 'same_target' : 'all'}] : []};
  if (String(form.recognition || '').startsWith('copy:')) {
    const source = checksOf(r).find(x => x.check.id === form.recognition.slice(5))?.check.recognition;
    if (source) {
      const {acceptance, ...rest} = structuredClone(source);
      check.recognition = {...rest, evidenceLevel: 'candidate'};
    }
  }
  let cardId = form.card;
  if (form.cardMode === 'new') {
    cardId = nextId('card-', new Set(r.cards.map(c => c.id)));
    const at = r.cards.findIndex(c => c.id === form.after);
    r.cards.splice(at < 0 ? r.cards.length : at + 1, 0, {id: cardId, title: String(form.cardTitle).trim(), note: '', checks: [check]});
  } else {
    r.cards.find(c => c.id === cardId).checks.push(check);
  }
  return {recipe: r, binding: b, cardId, checkId};
}

/** A sensible starting form: the chosen action, after the selected (or last) card, depending on its steps
 *  (or on exactly `requires`, e.g. the step whose “＋ 后续步骤” was clicked). */
export function initialForm({recipe, atoms}, {atom, card, after, requires} = {}) {
  const a = atoms[atom];
  const last = after || recipe.cards.at(-1)?.id;
  return {atom: atom || '', title: a?.name || '', subject: a?.defaultSubject || '', roleMode: 'existing',
    role: Object.keys(recipe.roles || {})[0] || '', newRoleName: '', newTargets: '', mode: a?.defaultMode || 'coverage',
    count: 1, cardMode: card ? 'existing' : 'new', card: card || recipe.cards[0]?.id || '', cardTitle: a?.name || '',
    after: last, requires: requires ? [...requires] : card ? [] : suggestedRequires(recipe, last), scope: 'all', recognition: 'none'};
}

/** Start from an existing step (the node's “复制”): same action, object, positions, completion, prerequisites and
 *  recognition, in the same card. Left unchanged it is refused as a duplicate, so the user changes what differs.
 *  The form holds one prerequisite group: the step's “all” group, else its first one. */
export function formFromCheck({recipe, atoms}, checkId) {
  const found = checksOf(recipe).find(x => x.check.id === checkId);
  if (!found) return initialForm({recipe, atoms});
  const {check, card} = found, group = (check.requires || []).find(g => g.scope === 'all') || (check.requires || [])[0];
  return {...initialForm({recipe, atoms}, {atom: check.atom, card: card.id}), title: `${check.title || atoms[check.atom]?.name || ''}（副本）`,
    subject: check.subject, role: check.targets, mode: check.requirement?.type === 'count' ? 'count' : 'coverage',
    count: check.requirement?.count || 1, requires: group ? [...group.from] : [], scope: group?.scope || 'all',
    recognition: check.recognition ? `copy:${check.id}` : 'none'};
}
