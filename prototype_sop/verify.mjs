// Contract checks for the demo's completion decisions; no model accuracy claims.
import assert from 'node:assert/strict';
import {readFile,writeFile} from 'node:fs/promises';
import {checksOf,validateRecipe,evaluateRun} from './engine.mjs';
import {simulate,adaptReference} from './adapters.mjs';
const recipes={};for(const id of ['oil-tank','cover'])recipes[id]=JSON.parse(await readFile(new URL(`recipes/${id}.json`,import.meta.url),'utf8'));
const checks=[];
function verify(name,action){action();checks.push(name);}
const finish=(recipe,run)=>evaluateRun(recipe,{...run,closed:true});
for(const [id,recipe] of Object.entries(recipes)){
  verify(`${id}: shared engine normal completion`,()=>{assert.deepEqual(validateRecipe(recipe),[]);assert.equal(finish(recipe,simulate(recipe)).complete,true);});
  for(const caseName of ['repeat','missing','early','unknown'])verify(`${id}: ${caseName} cannot complete`,()=>assert.equal(finish(recipe,simulate(recipe,caseName)).complete,false));
}
verify('changing card layout does not rewrite dependency graph',()=>{
  const recipe=structuredClone(recipes['oil-tank']);recipe.cards.reverse();assert.equal(finish(recipe,simulate(recipe)).complete,true);
});
verify('duplicate frame/occurrence cannot become second inspection circle',()=>{
  const run=simulate(recipes['oil-tank']),circles=run.events.filter(e=>e.action==='inspect.orbit');circles[1].occurrenceId=circles[0].occurrenceId;
  const result=finish(recipes['oil-tank'],run);assert.equal(result.complete,false);assert.equal(result.cards.find(c=>c.id==='inspect').checks[0].units,1);
});
verify('one position installed permits tightening it before another is installed',()=>{
  const recipe=recipes['oil-tank'],run=simulate(recipe);
  const installB=run.events.find(e=>e.action==='assemble.install'&&e.subject==='coupling_assembly'&&e.target==='coupling_B');
  const tightenA=run.events.find(e=>e.action==='fastener.tighten'&&e.target==='coupling_A');
  const installA=run.events.find(e=>e.action==='assemble.install'&&e.subject==='coupling_assembly'&&e.target==='coupling_A');
  tightenA.startS=installA.endS+.1;tightenA.endS=installA.endS+.3;
  assert.ok(tightenA.endS<installB.startS);assert.equal(finish(recipe,run).complete,true);
});
verify('replay from another cycle or binding cannot fill cards',()=>{
  const recipe=recipes['cover'],run=simulate(recipe);run.events[0].runId='other-run';run.events[1].bindingId='other-station';assert.equal(finish(recipe,run).complete,false);
});
verify('events from another recipe version cannot silently fill current version',()=>{
  const recipe=structuredClone(recipes['cover']),run=simulate(recipe);recipe.version++;assert.equal(finish(recipe,run).complete,false);
});
verify('tightening without torque verification is not numerical torque proof',()=>{
  const recipe=recipes['cover'],run=simulate(recipe);for(const e of run.events)delete e.measurement;assert.equal(finish(recipe,run).complete,false);
});
verify('dependency cycle is rejected',()=>{
  const recipe=structuredClone(recipes['cover']);recipe.cards[0].checks[0].requires=[{from:['mark-bolts'],scope:'all'}];assert.ok(validateRecipe(recipe).includes('前置条件存在环路'));
});
verify('two instances of one action remain independent',()=>{
  const recipe=recipes['cover'],run=simulate(recipe);assert.equal(checksOf(recipe).filter(c=>c.atom==='assemble.install').length,2);assert.equal(finish(recipe,run).complete,true);
});
const payload=await (await fetch('http://127.0.0.1:8767/api/reference')).json();
verify('real LSTM adapter cannot promote class segments to completed sites',()=>{
  const result=finish(recipes['oil-tank'],adaptReference(recipes['oil-tank'],payload,'lstm_candidate'));
  assert.equal(result.complete,false);assert.equal(result.cards.filter(c=>c.status==='complete').length,0);
});
verify('manual marking reference retains missing earlier tightening evidence',()=>{
  const result=finish(recipes['oil-tank'],adaptReference(recipes['oil-tank'],payload,'manual_reference'));
  assert.equal(result.complete,false);const mark=result.cards.find(c=>c.id==='mark');assert.equal(mark.checks.find(c=>c.id==='dip').completed,true);assert.equal(mark.checks.find(c=>c.id==='mark-sites').completed,false);
});
verify('blank CSV confidence becomes null at the common event interface',()=>{
  const run=adaptReference(recipes['oil-tank'],payload,'manual_reference');
  assert.ok(run.events.length>0);assert.ok(run.events.every(e=>e.confidence===null||typeof e.confidence==='number'));
  assert.equal(run.events[0].confidence,null);
});
verify('additional independent dips remain in the ledger, distinct from duplicate frames',()=>{
  const result=finish(recipes['oil-tank'],adaptReference(recipes['oil-tank'],payload,'manual_reference'));
  assert.equal(result.logs.filter(e=>e.action==='tool.dip'&&e.decision==='extra').length,2);
  assert.equal(result.logs.filter(e=>e.action==='tool.dip'&&e.decision==='duplicate').length,0);
});
verify('real oil-tank reference cannot be relabeled as cover observations',()=>{
  const result=finish(recipes['cover'],adaptReference(recipes['cover'],payload,'manual_reference'));assert.equal(result.complete,false);assert.ok(result.logs.every(e=>e.decision==='rejected'));
});
const result={role:'prototype_contract_checks',passed:checks.length,checks,independent_model_accuracy:null};
await writeFile(new URL('verification.json',import.meta.url),JSON.stringify(result,null,2));console.log(JSON.stringify(result));
