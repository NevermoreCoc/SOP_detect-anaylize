// Flow canvas for recipes (React Flow). The page stays vanilla JS: it mounts this with mountCanvas() and gets
// edits back through callbacks. Every recipe change goes through graph_model, so editing here and in the list
// view produce the same `requires`; the server's validation remains authoritative.
import {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Background, BaseEdge, Controls, EdgeLabelRenderer, Handle, MarkerType, MiniMap, NodeToolbar, Panel, Position, ReactFlow,
  ReactFlowProvider, applyNodeChanges, getSmoothStepPath, useNodesInitialized, useReactFlow} from '@xyflow/react';

const READABLE_ZOOM = 0.55;
import '@xyflow/react/dist/style.css';
import './canvas.css';
import * as graph from './graph_model.mjs';

const STATE_NAMES = {active: '进行中', done: '已完成', candidate: '候选待确认', idle: '未检测到', manual: '需人工确认',
  review: '待复核', unsupported: '未配置识别'};

const SOURCE_NAMES = {ok: '画面识别', manual: '只认人工确认', none: '未配置识别'};
const TONE_COLORS = {ok: '#2f9e6b', manual: '#d68c14', none: '#a3adbd'};
const MAX_TARGETS = 3;

function CheckNode({data}) {
  const {title, atom, targets, requirement, tone, badge, state, readOnly, selected, path, onAction} = data;
  const shown = targets.slice(0, MAX_TARGETS), more = targets.length - shown.length;
  const alert = badge?.errors ? 'error' : badge?.warnings ? 'warn' : '';
  const alertText = [badge?.errors && `${badge.errors} 个错误`, badge?.warnings && `${badge.warnings} 条提示`].filter(Boolean).join('，');
  return (
    <div className={`flow-node tone-${tone}${state ? ` state-${state}` : ''}${selected ? ' selected' : ''}${alert ? ` has-${alert}` : ''}${readOnly ? ' read-only' : ''}${path ? ` path-${path}` : ''}`}>
      {onAction && (
        <NodeToolbar isVisible={selected} position={Position.Top} offset={8} className="flow-node-tools">
          <button onClick={() => onAction('add-after')} title="新增一个以本步骤为前置的工步（打开向导）">＋ 后续步骤</button>
          <button onClick={() => onAction('copy')} title="以本步骤为底稿打开向导，改动位置或对象后添加">复制</button>
          <button className="danger" onClick={() => onAction('delete')} title="删除本步骤（卡片只剩它时删除整张卡片）；Ctrl+Z 可撤销">删除</button>
        </NodeToolbar>
      )}
      <Handle type="target" position={Position.Left} isConnectable={!readOnly} />
      <div className="fn-kicker"><span className="fn-atom">{atom}</span><span>{requirement}</span></div>
      <div className="fn-title" title={title}>{title}</div>
      <div className="fn-targets">
        {shown.map(t => <span key={t}>{t}</span>)}
        {more > 0 && <span className="more" title={targets.slice(MAX_TARGETS).join('、')}>+{more}</span>}
      </div>
      <div className="fn-foot">
        <span className="fn-source"><i />{SOURCE_NAMES[tone]}</span>
        {state && <span className={`fn-state ${state}`}>{STATE_NAMES[state] || state}</span>}
      </div>
      {alert && <span className={`fn-alert ${alert}`} title={alertText}>{badge.errors || '!'}</span>}
      <Handle type="source" position={Position.Right} isConnectable={!readOnly} />
    </div>
  );
}

function CardFrame({data}) {
  const [no, ...rest] = data.title.split(' · ');
  const name = rest.join(' · ');
  return (
    <div className="flow-card-frame" style={{width: data.w, height: data.h}}>
      <div className="flow-card-head">{name ? <><b>{no}</b><span>{name}</span></> : <span>{no}</span>}</div>
    </div>
  );
}

function PrereqEdge({id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, selected, markerEnd}) {
  const [path, labelX, labelY] = getSmoothStepPath({sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition,
    borderRadius: 10, offset: 18});
  const same = data.scope === 'same_target', tools = selected && !data.readOnly;
  const label = tools || same || data.hint;
  return (
    <>
      <BaseEdge id={id} path={path} markerEnd={markerEnd} className={same ? 'edge-same' : 'edge-all'} interactionWidth={18} />
      {label && (
        <EdgeLabelRenderer>
          <div className={`flow-edge-label nodrag nopan${same ? ' same' : ''}${data.hint ? ' hint' : ''}${data.dim ? ' dim' : ''}`}
               style={{transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`}} title={data.hint || ''}>
            {tools ? (
              <span className="edge-tools">
                {graph.SCOPES.map(scope => (
                  <button key={scope} className={scope === data.scope ? 'on' : ''} onClick={() => data.onScope(scope)}>{graph.SCOPE_NAMES[scope]}</button>
                ))}
                <button className="danger" onClick={data.onDelete}>删除</button>
              </span>
            ) : data.hint && !same ? '可省' : graph.SCOPE_NAMES[data.scope]}
          </div>
        </EdgeLabelRenderer>
      )}
    </>
  );
}

const nodeTypes = {check: CheckNode, card: CardFrame};
const edgeTypes = {prereq: PrereqEdge};

function Canvas(props) {
  const {recipe, binding, layout, badges = {}, atomNames = {}, states, readOnly = false, selectedCheck, hints = [],
    onChange, onLayout, onSelect, onDeselect, onMessage, onAddAtom, onNodeAction, flowId} = props;
  const flow = useReactFlow();
  const initialized = useNodesInitialized();
  const placedView = useRef(false);
  const [help, setHelp] = useState(false);
  const targetNames = binding.targetNames || {};
  const chain = useMemo(() => {
    if (!selectedCheck || !graph.checksOf(recipe).some(c => c.id === selectedCheck)) return null;
    const {up, down} = graph.lineage(recipe, selectedCheck);
    return {up: new Set([...up, selectedCheck]), down: new Set([...down, selectedCheck])};
  }, [recipe, selectedCheck]);
  const pathOf = id => !chain || id === selectedCheck ? '' : chain.up.has(id) ? 'up' : chain.down.has(id) ? 'down' : 'dim';
  const placed = useMemo(() => graph.positions(recipe, layout), [recipe, layout]);
  const checkNodes = useMemo(() => recipe.cards.flatMap(card => card.checks.map(c => {
    const roles = binding.roles?.[c.targets] || [];
    const requirement = c.requirement?.type === 'count' ? `累计 ${c.requirement.count} 次` : `每处一次 · ${roles.length} 处`;
    const tone = c.recognition ? 'ok' : (c.evidenceSources || []).includes('manual') ? 'manual' : 'none';
    return {
      id: c.id, type: 'check', position: placed[c.id], draggable: !readOnly, deletable: false,
      initialWidth: graph.NODE_W, initialHeight: graph.NODE_H,
      data: {title: c.title || c.id, atom: atomNames[c.atom] || c.atom, targets: roles.map(t => targetNames[t] || t),
        requirement, tone, badge: badges[c.id], state: states?.[c.id], readOnly, selected: selectedCheck === c.id,
        path: pathOf(c.id), onAction: readOnly || !onNodeAction ? null : action => onNodeAction(action, c.id)},
    };
  })), [recipe, binding, placed, badges, atomNames, states, readOnly, selectedCheck, chain, onNodeAction]);
  const [nodes, setNodes] = useState(checkNodes);
  // New props replace positions and data but keep React Flow's measured sizes (nodes stay hidden until measured).
  useEffect(() => setNodes(previous => {
    const measured = Object.fromEntries(previous.map(n => [n.id, n.measured]));
    return checkNodes.map(n => (measured[n.id] ? {...n, measured: measured[n.id]} : n));
  }), [checkNodes]);
  const current = useMemo(() => Object.fromEntries(nodes.map(n => [n.id, n.position])), [nodes]);
  const frames = useMemo(() => graph.cardFrames(recipe, current), [recipe, current]);
  const framesAtDragStart = useRef(frames);
  // First view: the whole flow if it stays readable, otherwise a readable zoom from the top-left (first steps).
  useEffect(() => {
    if (!initialized || placedView.current || !frames.length) return;
    placedView.current = true;
    flow.fitView({padding: 0.06});
    if (flow.getZoom() >= READABLE_ZOOM) return;
    const zoom = READABLE_ZOOM + 0.1, x0 = Math.min(...frames.map(f => f.x)), y0 = Math.min(...frames.map(f => f.y));
    flow.setViewport({x: 20 - x0 * zoom, y: 56 - y0 * zoom, zoom});   // below the toolbar
  }, [initialized, flow, frames]);
  const hintByEdge = Object.fromEntries(hints.filter(h => h.edge).map(h => [h.edge, h.text]));

  const edit = useCallback(change => {
    const next = structuredClone(recipe);
    const result = change(next);
    if (result?.ok === false) { onMessage?.(result.reason); return; }
    onChange?.(next);
  }, [recipe, onChange, onMessage]);

  // Edges are derived from the recipe, so selection is kept here (React Flow reports it via onEdgesChange).
  const [selectedEdge, setSelectedEdge] = useState(null);
  const onEdgesChange = useCallback(changes => {
    for (const c of changes) if (c.type === 'select') setSelectedEdge(current => c.selected ? c.id : current === c.id ? null : current);
  }, []);
  // Edge looks: on the selected step's chain (blue) or off it (faded); in replay, out of a finished step (green),
  // with moving dashes into the step in progress.
  const edges = useMemo(() => graph.edgesOf(recipe).map(e => {
    const onChain = !!chain && ((chain.up.has(e.source) && chain.up.has(e.target)) || (chain.down.has(e.source) && chain.down.has(e.target)));
    const done = states?.[e.source] === 'done';
    const color = e.id === selectedEdge || onChain ? '#3158bf' : done ? '#2f9e6b' : e.scope === 'same_target' ? '#c58a2c' : '#8795ab';
    return {
      id: e.id, source: e.source, target: e.target, type: 'prereq', deletable: !readOnly, selected: e.id === selectedEdge,
      className: [onChain && 'on-chain', chain && !onChain && 'dim', done && 'from-done'].filter(Boolean).join(' '),
      animated: done && states?.[e.target] === 'active',
      markerEnd: {type: MarkerType.ArrowClosed, width: 14, height: 14, color},
      data: {scope: e.scope, readOnly, hint: hintByEdge[e.id], dim: !!chain && !onChain,
        onScope: scope => edit(r => graph.setEdgeScope(r, binding, e.source, e.target, scope)),
        onDelete: () => edit(r => graph.removeEdge(r, e.source, e.target))},
    };
  }), [recipe, binding, readOnly, edit, hints, selectedEdge, chain, states]);

  const frameNodes = frames.map(f => ({id: `card:${f.id}`, type: 'card', position: {x: f.x, y: f.y}, data: f,
    width: f.w, height: f.h, measured: {width: f.w, height: f.h},
    draggable: false, selectable: false, connectable: false, deletable: false, zIndex: -1, focusable: false}));

  const onNodesChange = useCallback(changes => {
    setNodes(ns => applyNodeChanges(changes.filter(c => c.type !== 'remove' && !String(c.id).startsWith('card:')), ns));
  }, []);

  const onNodeDragStart = useCallback(() => { framesAtDragStart.current = frames; }, [frames]);
  const onNodeDragStop = useCallback((event, node) => {
    const center = {x: node.position.x + graph.NODE_W / 2, y: node.position.y + graph.NODE_H / 2};
    const into = graph.cardAt(framesAtDragStart.current, center), from = graph.cardOf(recipe, node.id)?.id;
    const nextLayout = {nodes: {...current, [node.id]: node.position}};
    onLayout?.(nextLayout);
    if (into && into !== from) {
      const moved = structuredClone(recipe);
      if (graph.moveCheck(moved, node.id, into)) onChange?.(moved);
      else onMessage?.('卡片至少保留一个检查项，不能移出最后一个');
    }
  }, [recipe, current, onLayout, onChange, onMessage]);

  const isValidConnection = useCallback(c => graph.canConnect(recipe, binding, c.source, c.target, 'all').ok,
    [recipe, binding]);
  const onConnect = useCallback(c => edit(r => {
    const verdict = graph.canConnect(r, binding, c.source, c.target, 'all');
    if (verdict.ok) graph.addEdge(r, c.source, c.target, 'all');
    return verdict;
  }), [binding, edit]);
  const onConnectEnd = useCallback((event, state) => {
    // Explain a refused connection instead of silently dropping it.
    if (state?.toNode && state.fromNode && !state.isValid && state.toNode.type === 'check') {
      const verdict = graph.canConnect(recipe, binding, state.fromNode.id, state.toNode.id, 'all');
      if (!verdict.ok) onMessage?.(verdict.reason);
    }
  }, [recipe, binding, onMessage]);
  const onEdgesDelete = useCallback(removed => edit(r => { for (const e of removed) graph.removeEdge(r, e.source, e.target); }), [edit]);

  const onDrop = useCallback(event => {
    event.preventDefault();
    let payload = null;
    try { payload = JSON.parse(event.dataTransfer.getData('text/plain')); } catch { return; }
    if (!payload?.atom) return;
    const point = flow.screenToFlowPosition({x: event.clientX, y: event.clientY});
    onAddAtom?.(payload.atom, graph.cardAt(frames, point), {x: point.x - graph.NODE_W / 2, y: point.y - graph.NODE_H / 2});
  }, [flow, frames, onAddAtom]);

  return (
    <ReactFlow id={flowId} nodes={[...frameNodes, ...nodes]} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
      onNodesChange={onNodesChange} onNodeDragStart={onNodeDragStart} onNodeDragStop={onNodeDragStop}
      onConnect={onConnect} onConnectEnd={onConnectEnd} isValidConnection={isValidConnection}
      onEdgesChange={onEdgesChange} onEdgesDelete={onEdgesDelete} onNodeClick={(e, n) => n.type === 'check' && onSelect?.(graph.cardOf(recipe, n.id)?.id, n.id)}
      onPaneClick={() => onDeselect?.()}
      onDragOver={e => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; }} onDrop={readOnly ? undefined : onDrop}
      nodesConnectable={!readOnly} edgesFocusable={!readOnly} deleteKeyCode={readOnly ? null : ['Backspace', 'Delete']}
      minZoom={0.2} maxZoom={1.8} proOptions={{hideAttribution: false}}>
      <Background gap={22} size={1.4} color="#d3dbe6" />
      <MiniMap pannable zoomable className="flow-minimap" nodeBorderRadius={6}
        nodeColor={n => n.type === 'card' ? 'transparent' : TONE_COLORS[n.data?.tone] || '#a3adbd'}
        nodeStrokeColor={n => n.type === 'card' ? '#c9d3e3' : 'transparent'} />
      <Controls showInteractive={false} className="flow-controls" />
      {!readOnly && (
        <Panel position="top-left" className="flow-toolbar">
          <button onClick={() => { onLayout?.({nodes: graph.autoLayout(recipe)}); setTimeout(() => flow.fitView({padding: 0.06, duration: 300}), 50); }}
            title="按先后关系从左往右重新排列（只影响显示）">自动排布</button>
          <button onClick={() => flow.fitView({padding: 0.06, duration: 300})} title="让整条流程装进画布">适应窗口</button>
          <button className={`icon${help ? ' on' : ''}`} onClick={() => setHelp(open => !open)} aria-expanded={help} title="画布操作说明">?</button>
          {help && (
            <div className="flow-help" role="note">
              <p>连线：从节点<b>右侧</b>圆点拖到另一节点，表示“先完成前者”。</p>
              <p>改连线：点选连线，可切换“全部／对应位置”，或删除。</p>
              <p>移动：拖动节点；拖进另一张卡片即改到那张卡片。</p>
              <p>新增：把左侧动作拖到卡片里，会打开新增工步向导；选中节点后，上方也有“＋ 后续步骤／复制／删除”。</p>
              <p>查看关系：选中节点后，它的前置链和后续链高亮，其余变淡；点空白处取消。</p>
            </div>
          )}
        </Panel>
      )}
    </ReactFlow>
  );
}

let mounted = 0;

/** Mount the canvas into an element; returns {update(props), destroy()}. Each mount gets its own flow id, so the
 *  editor's and the replay's canvases on one page never share marker or handle ids. */
export function mountCanvas(element, props) {
  const root = createRoot(element), flowId = `sop-flow-${++mounted}`;
  let current = props;
  const draw = () => root.render(<ReactFlowProvider><Canvas {...current} flowId={flowId} /></ReactFlowProvider>);
  draw();
  return {update(next) { current = {...current, ...next}; draw(); }, destroy() { root.unmount(); }};
}

export {graph};
