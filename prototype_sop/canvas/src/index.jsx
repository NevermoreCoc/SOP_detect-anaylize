// Flow canvas for recipes (React Flow). The page stays vanilla JS: it mounts this with mountCanvas() and gets
// edits back through callbacks. Every recipe change goes through graph_model, so editing here and in the list
// view produce the same `requires`; the server's validation remains authoritative.
import {useCallback, useEffect, useMemo, useRef, useState} from 'react';
import {createRoot} from 'react-dom/client';
import {Background, BaseEdge, Controls, EdgeLabelRenderer, Handle, MiniMap, Panel, Position, ReactFlow,
  ReactFlowProvider, applyNodeChanges, getBezierPath, useNodesInitialized, useReactFlow} from '@xyflow/react';

const READABLE_ZOOM = 0.6;
import '@xyflow/react/dist/style.css';
import './canvas.css';
import * as graph from './graph_model.mjs';

const STATE_NAMES = {active: '进行中', done: '已完成', candidate: '候选待确认', idle: '未检测到', manual: '需人工确认',
  review: '待复核', unsupported: '未配置识别'};

function CheckNode({data}) {
  const {title, cardNo, atom, targets, requirement, recognition, manual, badge, state, readOnly, selected} = data;
  return (
    <div className={`flow-node${state ? ` state-${state}` : ''}${selected ? ' selected' : ''}${badge?.errors ? ' has-error' : ''}`}>
      <Handle type="target" position={Position.Left} isConnectable={!readOnly} />
      <div className="flow-node-title"><span className="flow-card-no">{cardNo}</span>{title}</div>
      <div className="flow-node-meta">{atom} · {requirement}</div>
      {targets.length > 0 && <div className="flow-node-targets">{targets.map(t => <span key={t}>{t}</span>)}</div>}
      <div className="flow-node-badges">
        <span className={recognition ? 'ok' : manual ? 'manual' : 'none'}>{recognition ? '已配置识别' : manual ? '只认人工确认' : '未配置识别'}</span>
        {badge?.errors > 0 && <span className="error">{badge.errors} 个错误</span>}
        {badge?.warnings > 0 && <span className="warn">{badge.warnings} 条提示</span>}
        {state && <span className={`state ${state}`}>{STATE_NAMES[state] || state}</span>}
      </div>
      <Handle type="source" position={Position.Right} isConnectable={!readOnly} />
    </div>
  );
}

function CardFrame({data}) {
  return <div className="flow-card-frame" style={{width: data.w, height: data.h}}><span>{data.title}</span></div>;
}

function PrereqEdge({id, sourceX, sourceY, targetX, targetY, sourcePosition, targetPosition, data, selected}) {
  const [path, labelX, labelY] = getBezierPath({sourceX, sourceY, sourcePosition, targetX, targetY, targetPosition});
  const same = data.scope === 'same_target';
  return (
    <>
      <BaseEdge id={id} path={path} className={same ? 'edge-same' : 'edge-all'} />
      <EdgeLabelRenderer>
        <div className={`flow-edge-label nodrag nopan${same ? ' same' : ''}${data.hint ? ' hint' : ''}`}
             style={{transform: `translate(-50%, -50%) translate(${labelX}px, ${labelY}px)`}} title={data.hint || ''}>
          {selected && !data.readOnly ? (
            <span className="edge-tools">
              {graph.SCOPES.map(scope => (
                <button key={scope} className={scope === data.scope ? 'on' : ''} onClick={() => data.onScope(scope)}>{graph.SCOPE_NAMES[scope]}</button>
              ))}
              <button className="danger" onClick={data.onDelete}>删除</button>
            </span>
          ) : graph.SCOPE_NAMES[data.scope]}
        </div>
      </EdgeLabelRenderer>
    </>
  );
}

const nodeTypes = {check: CheckNode, card: CardFrame};
const edgeTypes = {prereq: PrereqEdge};

function Canvas(props) {
  const {recipe, binding, layout, badges = {}, atomNames = {}, states, readOnly = false, selectedCheck, hints = [],
    onChange, onLayout, onSelect, onMessage, onAddAtom} = props;
  const flow = useReactFlow();
  const initialized = useNodesInitialized();
  const placedView = useRef(false);
  // First view: the whole flow if it stays readable, otherwise a readable zoom from the top (first steps).
  useEffect(() => {
    if (!initialized || placedView.current) return;
    placedView.current = true;
    flow.fitView();
    if (flow.getZoom() < READABLE_ZOOM) flow.setViewport({x: 24, y: 72, zoom: READABLE_ZOOM + 0.1});   // below the toolbar panel
  }, [initialized, flow]);
  const targetNames = binding.targetNames || {};
  const placed = useMemo(() => graph.positions(recipe, layout), [recipe, layout]);
  const checkNodes = useMemo(() => recipe.cards.flatMap(card => card.checks.map(c => {
    const roles = binding.roles?.[c.targets] || [];
    const requirement = c.requirement?.type === 'count' ? `至少 ${c.requirement.count} 次` : `覆盖 ${roles.length} 处`;
    return {
      id: c.id, type: 'check', position: placed[c.id], draggable: !readOnly, deletable: false,
      initialWidth: graph.NODE_W, initialHeight: graph.NODE_H,
      data: {title: c.title || c.id, cardNo: card.title.split(' · ')[0], atom: atomNames[c.atom] || c.atom,
        targets: roles.map(t => targetNames[t] || t), requirement, recognition: !!c.recognition,
        manual: (c.evidenceSources || []).includes('manual'), badge: badges[c.id], state: states?.[c.id],
        readOnly, selected: selectedCheck === c.id},
    };
  })), [recipe, binding, placed, badges, atomNames, states, readOnly, selectedCheck]);
  const [nodes, setNodes] = useState(checkNodes);
  // New props replace positions and data but keep React Flow's measured sizes (nodes stay hidden until measured).
  useEffect(() => setNodes(previous => {
    const measured = Object.fromEntries(previous.map(n => [n.id, n.measured]));
    return checkNodes.map(n => (measured[n.id] ? {...n, measured: measured[n.id]} : n));
  }), [checkNodes]);
  const current = useMemo(() => Object.fromEntries(nodes.map(n => [n.id, n.position])), [nodes]);
  const frames = useMemo(() => graph.cardFrames(recipe, current), [recipe, current]);
  const framesAtDragStart = useRef(frames);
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
  const edges = useMemo(() => graph.edgesOf(recipe).map(e => ({
    id: e.id, source: e.source, target: e.target, type: 'prereq', deletable: !readOnly, selected: e.id === selectedEdge,
    data: {scope: e.scope, readOnly, hint: hintByEdge[e.id],
      onScope: scope => edit(r => graph.setEdgeScope(r, binding, e.source, e.target, scope)),
      onDelete: () => edit(r => graph.removeEdge(r, e.source, e.target))},
  })), [recipe, binding, readOnly, edit, hints, selectedEdge]);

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
    <ReactFlow nodes={[...frameNodes, ...nodes]} edges={edges} nodeTypes={nodeTypes} edgeTypes={edgeTypes}
      onNodesChange={onNodesChange} onNodeDragStart={onNodeDragStart} onNodeDragStop={onNodeDragStop}
      onConnect={onConnect} onConnectEnd={onConnectEnd} isValidConnection={isValidConnection}
      onEdgesChange={onEdgesChange} onEdgesDelete={onEdgesDelete} onNodeClick={(e, n) => n.type === 'check' && onSelect?.(graph.cardOf(recipe, n.id)?.id, n.id)}
      onDragOver={e => { e.preventDefault(); e.dataTransfer.dropEffect = 'copy'; }} onDrop={readOnly ? undefined : onDrop}
      nodesConnectable={!readOnly} edgesFocusable={!readOnly} deleteKeyCode={readOnly ? null : ['Backspace', 'Delete']}
      minZoom={0.2} maxZoom={1.8} proOptions={{hideAttribution: false}}>
      <Background gap={20} />
      <MiniMap pannable zoomable nodeColor={n => n.type === 'card' ? 'transparent' : '#9fb4e8'} />
      <Controls showInteractive={false} />
      {!readOnly && (
        <Panel position="top-left" className="flow-panel">
          <button onClick={() => { onLayout?.({nodes: graph.autoLayout(recipe)}); setTimeout(() => flow.fitView({duration: 300}), 50); }}>自动排布</button>
          <button onClick={() => flow.fitView({duration: 300})}>适应窗口</button>
          <span>从节点右侧拖到另一节点左侧即新增前置；点连线可改“全部／对应位置”或删除</span>
        </Panel>
      )}
    </ReactFlow>
  );
}

/** Mount the canvas into an element; returns {update(props), destroy()}. */
export function mountCanvas(element, props) {
  const root = createRoot(element);
  let current = props;
  const draw = () => root.render(<ReactFlowProvider><Canvas {...current} /></ReactFlowProvider>);
  draw();
  return {update(next) { current = {...current, ...next}; draw(); }, destroy() { root.unmount(); }};
}

export {graph};
