// This module knows atoms, bindings and dependencies, never product names/model IDs.
import {ATOMS} from './library.mjs';
export const checksOf = recipe => recipe.cards.flatMap(card=>card.checks);
export const targetsOf = (recipe,check)=>recipe.bindings[check.targets] || [];

export function validateRecipe(recipe) {
  const errors=[];
  if(recipe.schemaVersion!=='sop.recipe.v1-demo') errors.push('不支持的工艺格式');
  if(!recipe.id || !recipe.bindingId || !Number.isInteger(recipe.version)) errors.push('工艺标识、绑定和版本缺失');
  if(!Array.isArray(recipe.cards)||!recipe.cards.length) return [...errors,'至少需要一张工序卡片'];
  const checks=checksOf(recipe),ids=checks.map(c=>c.id),cardIds=recipe.cards.map(c=>c.id);
  if(new Set(ids).size!==ids.length || new Set(cardIds).size!==cardIds.length) errors.push('卡片或原子实例标识重复');
  const lookup=new Map(checks.map(c=>[c.id,c]));
  for(const c of checks) {
    if(!ATOMS[c.atom]) errors.push(`${c.id} 引用未知动作`);
    const targets=targetsOf(recipe,c);
    if(!targets.length || new Set(targets).size!==targets.length) errors.push(`${c.id} 的目标组必须非空且不重复`);
    if(!c.subject || !['coverage','count'].includes(c.requirement?.type)) errors.push(`${c.id} 的对象或完成条件缺失`);
    if(c.requirement?.type==='count' && (!Number.isInteger(c.requirement.count)||c.requirement.count<1)) errors.push(`${c.id} 的次数必须为正整数`);
    for(const dep of c.requires||[]) {
      if(!['all','same_target'].includes(dep.scope)||!dep.from?.length) errors.push(`${c.id} 的前置条件无效`);
      for(const from of dep.from||[]) if(!lookup.has(from)) errors.push(`${c.id} 的前置实例不存在`);
      if(dep.scope==='same_target') for(const target of targets) {
        const parents=(dep.from||[]).filter(id=>lookup.has(id)&&targetsOf(recipe,lookup.get(id)).includes(target));
        if(parents.length!==1) errors.push(`${c.id} 的目标 ${target} 必须唯一对应一个前置实例`);
      }
    }
  }
  const visiting=new Set(),done=new Set();
  const visit=id=>{if(visiting.has(id)){errors.push('前置条件存在环路');return;} if(done.has(id))return;
    visiting.add(id);for(const dep of lookup.get(id)?.requires||[])for(const from of dep.from||[])if(lookup.has(from))visit(from);
    visiting.delete(id);done.add(id);};
  for(const id of ids)visit(id);
  return [...new Set(errors)];
}

export function evaluateRun(recipe,run) {
  const validation=validateRecipe(recipe);
  if(validation.length)return {valid:false,errors:validation,cards:[],logs:[],complete:false};
  const checks=checksOf(recipe),lookup=new Map(checks.map(c=>[c.id,c]));
  const states=new Map(checks.map(c=>[c.id,{id:c.id,covered:[],units:0,records:[],review:[],completed:false,completedAt:null}]));
  const logs=[],seen=new Set();
  const completedBefore=(id,time,target=null)=>{
    const state=states.get(id),check=lookup.get(id);
    if(target && check.requirement.type==='coverage')return state.records.some(r=>r.target===target && r.endS<=time);
    return state.completedAt!==null && state.completedAt<=time;
  };
  const prerequisites=(check,event)=>{
    const missing=[];
    for(const dep of check.requires||[]) {
      const parents=dep.scope==='same_target'?dep.from.filter(id=>targetsOf(recipe,lookup.get(id)).includes(event.target)):dep.from;
      for(const id of parents)if(!completedBefore(id,event.startS,dep.scope==='same_target'?event.target:null))missing.push(id);
    }
    return missing;
  };
  const events=[...(run.events||[])].sort((a,b)=>a.endS-b.endS);
  for(const e of events) {
    const entry={...e,decision:'pending',message:''};logs.push(entry);
    if(e.runId!==run.id || e.recipeId!==recipe.id || e.recipeVersion!==recipe.version || e.bindingId!==recipe.bindingId){entry.decision='rejected';entry.message='运行、版本或工位绑定不匹配';continue;}
    if(!Number.isFinite(e.startS)||!Number.isFinite(e.endS)||e.startS>e.endS){entry.decision='rejected';entry.message='事件时间无效';continue;}
    const family=checks.filter(c=>c.atom===e.action && c.subject===e.subject);
    const candidates=family.filter(c=>targetsOf(recipe,c).includes(e.target));
    if(e.verdict!=='confirmed' || !e.target || !e.occurrenceId || !e.evidence?.length) {
      entry.message='候选缺少已确认的完成、位置或独立事件证据';
      for(const c of candidates.length?candidates:family)states.get(c.id).review.push(entry.message);
      continue;
    }
    if(!candidates.length){entry.decision='ignored';entry.message='没有匹配的对象与目标绑定';continue;}
    const dedup=[e.runId,e.action,e.subject,e.target,e.occurrenceId].join('|');
    if(seen.has(dedup)){entry.decision='duplicate';entry.message='同一次动作的重复事件，不重复计数';continue;}
    const open=candidates.filter(c=>!states.get(c.id).completed);
    const ready=open.filter(c=>prerequisites(c,e).length===0);
    if(!open.length){seen.add(dedup);entry.decision='extra';entry.message='该实例要求已满足；额外动作保留，不扩充完成要求';continue;}
    if(ready.length!==1){entry.message=ready.length?'多个实例同时匹配，需要明确阶段':'缺少发生在本动作之前的前置完成证据';
      for(const c of open)states.get(c.id).review.push(entry.message);continue;}
    const c=ready[0],state=states.get(c.id);
    if(c.requirement.type==='count' && (!Number.isInteger(e.units)||e.units<1)){entry.message='次数必须来自明确的独立完成数量';state.review.push(entry.message);continue;}
    if(c.params?.torqueVerification && !['manual','device'].includes(e.measurement?.verification)){
      entry.message='紧固动作不能确认实际扭矩，缺少人工或测量确认';state.review.push(entry.message);continue;}
    if(c.params?.torqueVerification && e.measurement.valueNm!==c.params.targetTorqueNm){entry.message='扭矩确认值与卡片参数不符';state.review.push(entry.message);continue;}
    seen.add(dedup);state.records.push(e);
    if(!state.covered.includes(e.target))state.covered.push(e.target);
    state.units+=c.requirement.type==='count'?e.units:0;
    state.completed=c.requirement.type==='coverage'?targetsOf(recipe,c).every(t=>state.covered.includes(t)):state.units>=c.requirement.count;
    if(state.completed)state.completedAt=e.endS;
    entry.decision='accepted';entry.checkId=c.id;entry.message=`已记录 ${c.id}`;
  }
  const cards=recipe.cards.map(card=>{
    const items=card.checks.map(c=>({...states.get(c.id),atom:c.atom,requirement:c.requirement,targets:targetsOf(recipe,c),
      status:states.get(c.id).completed?'complete':states.get(c.id).review.length?'review':states.get(c.id).records.length?'partial':run.closed?'missing':'waiting'}));
    const status=items.every(s=>s.completed)?'complete':items.some(s=>s.status==='review')?'review':items.some(s=>s.status==='partial')?'partial':run.closed?'missing':'waiting';
    return {id:card.id,status,checks:items};
  });
  return {valid:true,errors:[],cards,logs,complete:!!run.closed && cards.every(c=>c.status==='complete'),
    role:run.source==='simulation'?'simulated_execution':'evidence_review',recipeVersion:recipe.version};
}
