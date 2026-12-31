// What a recipe + station binding still lacks, as one list a person can work through; no DOM.
// Server validation (errors and warnings) comes first; the rest are gaps the server does not report because
// they are allowed, but leave a check that cannot be recognized or a mapping that can never match.

const checksOf = recipe => recipe.cards.flatMap(card => card.checks.map(check => ({card, check})));
const ID_PREFIX = /^(?:\[[^\]]*\]\s*)?([A-Za-z][\w-]*)(?:\s|：)/;

// The check a server message is about, when it starts with a check id ("dip 的…" / "dip：…").
export function messageCheck(message, ids) {
  const m = ID_PREFIX.exec(message);
  return m && ids.has(m[1]) ? m[1] : null;
}

// The binding object a server message is about ("绑定对象 pen …" / "对象 coupling 的身份…").
export function messageObject(message) {
  const m = /^(?:绑定对象|对象) ([A-Za-z][\w-]*)/.exec(message);
  return m ? m[1] : null;
}

function recognitionObjects(check) {
  const out = new Set();
  for (const cond of check.recognition?.frame || []) {
    const [kind, p] = Object.entries(cond)[0];
    if (kind === 'held') (p.anyOf || p.allOf || []).forEach(o => out.add(o));
    else if (['notHeld', 'pickedUp', 'putDown', 'seen', 'notSeen'].includes(kind)) (p.objects || []).forEach(o => out.add(o));
    else if (kind === 'handMotion') (p.near || []).forEach(o => out.add(o));
    else if (kind === 'contact') [...(p.from || []), ...(p.to || [])].forEach(o => out.add(o));
    else { out.add(p.subject); out.add(p.region?.of); }
  }
  out.delete(undefined);
  return out;
}

// items: {severity: 'error'|'gap'|'note', text, goto: {check, card} | {bindingTab, object} | null}
export function configChecks(recipe, binding, messages = {}) {
  const items = [];
  const all = checksOf(recipe);
  const ids = new Set(all.map(x => x.check.id));
  const cardOf = Object.fromEntries(all.map(({card, check}) => [check.id, card.id]));
  const title = id => {
    const found = all.find(x => x.check.id === id);
    return found ? `${found.card.title.split(' · ')[0]} ${found.check.title || id}` : id;
  };
  const gotoFor = message => {
    const check = messageCheck(message, ids);
    if (check) return {check, card: cardOf[check]};
    const object = messageObject(message);
    if (object) return {bindingTab: /身份/.test(message) ? 'identity' : 'mapping', object};
    if (/recognitionDefaults/.test(message)) return {bindingTab: 'defaults', object: null};
    return null;
  };
  // Server messages name checks by id; show the step title instead ("dip 的…" → "6 蘸漆 的…").
  const readable = m => {
    const check = messageCheck(m, ids);
    return check ? m.replace(check, title(check)) : m;
  };
  for (const m of messages.errors || []) items.push({severity: 'error', text: readable(m), goto: gotoFor(m)});
  for (const m of messages.warnings || []) items.push({severity: 'gap', text: readable(m), goto: gotoFor(m)});

  const mapped = binding.objects || {};
  const candidates = all.filter(({check}) => check.recognition && (check.recognition.evidenceLevel || 'candidate') === 'candidate');
  for (const {card, check} of all) {
    const manualOnly = (check.evidenceSources || []).length && check.evidenceSources.every(s => s === 'manual');
    if (!check.recognition && !manualOnly) {
      items.push({severity: 'gap', text: `${title(check.id)}：未配置识别方式，只能人工确认`, goto: {check: check.id, card: card.id}});
    }
    if (manualOnly) {
      items.push({severity: 'note', text: `${title(check.id)}：按设计只认人工确认`, goto: {check: check.id, card: card.id}});
    }
    const roleTargets = binding.roles?.[check.targets];
    if (check.targets && Array.isArray(roleTargets) && !roleTargets.length) {
      items.push({severity: 'gap', text: `${title(check.id)}：目标角色“${recipe.roles?.[check.targets] || check.targets}”在工位绑定里没有具体位置`,
        goto: {check: check.id, card: card.id}});
    }
  }
  if (candidates.length) {
    const first = candidates[0];
    items.push({severity: 'note', goto: {check: first.check.id, card: first.card.id},
      text: `${candidates.length} 个检查项的识别未验收，结果只作候选、需人工确认：${candidates.map(x => title(x.check.id)).join('、')}`});
  }
  const used = new Set(all.flatMap(({check}) => [...recognitionObjects(check)]));
  for (const [id, spec] of Object.entries(mapped)) {
    if (!(spec.classes || []).length) {
      items.push({severity: 'gap', text: `对象“${recipe.objects?.[id] || id}”已映射到模型 ${spec.model}，但没点选类别：在“对象 → 检测类别”里点选它对应的模型类别，识别时才找得到`,
        goto: {bindingTab: 'mapping', object: id}});
    }
  }
  for (const [id, name] of Object.entries(recipe.objects || {})) {
    if (!used.has(id) && !mapped[id]) {
      items.push({severity: 'note', text: `对象“${name}”没有被任何识别配置使用，也没有映射`, goto: {bindingTab: 'objects', object: id}});
    }
  }
  // Server messages and derived gaps can say the same thing about a check; keep the first one.
  const seen = new Set();
  return items.filter(i => {
    const key = `${i.severity}|${i.text}`;
    if (seen.has(key)) return false;
    seen.add(key);
    return true;
  });
}

export function checkCounts(items) {
  const n = s => items.filter(i => i.severity === s).length;
  return {errors: n('error'), gaps: n('gap'), notes: n('note')};
}

export function checkSummary(items) {
  const {errors, gaps, notes} = checkCounts(items);
  const parts = [errors && `${errors} 个错误`, gaps && `${gaps} 项待补`, notes && `${notes} 条说明`].filter(Boolean);
  return parts.length ? parts.join(' · ') : '没有发现问题';
}

// Autosave timing: save once edits pause; never while a save is in flight.
export const AUTOSAVE_MS = 1500;
