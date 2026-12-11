// Standalone Vite development fixture; never imported by the product bundle.
import React, { useMemo, useState } from 'react';
import { createRoot } from 'react-dom/client';
import '@xyflow/react/dist/style.css';
import '../../src/styles/diagram-workspace.css';
import './fixture.css';
import { OverviewCanvas } from '../../src/components/intelligence/OverviewCanvas.jsx';

const definitions = [
  ['web', 'Web application', 'frontend_application'], ['mobile', 'Mobile application', 'frontend_application'],
  ['gateway', 'API gateway', 'service'], ['app', 'Application boundary', 'application'], ['auth', 'Authentication', 'service'],
  ['orders', 'Orders', 'service'], ['payments', 'Payments', 'service'],
  ['database', 'Order database', 'database'], ['broker', 'Message broker', 'message_broker'],
];
const nodes = definitions.map(([id, name, kind]) => ({ id, name, kind, entity: { id }, ...(['auth', 'orders', 'payments'].includes(id) ? { group_id: 'app-boundary' } : {}) }));
const groups = [{ id: 'app-boundary', label: 'Application boundary', container: { id: 'app' } }];
const connections = [ ['web', 'gateway'], ['mobile', 'gateway'], ['gateway', 'auth'], ['gateway', 'orders'], ['orders', 'payments'], ['orders', 'database'], ['orders', 'broker'] ];
const edges = connections.map(([source_visual_id, target_visual_id], index) => ({ source_visual_id, target_visual_id, members: [{ relationship: { id: `fixture-${index}` }, kind: 'calls', status: 'confirmed' }] }));
const templates = ['system_overview', 'component_architecture', 'dependency_map', 'data_flow'];
const labels = { system_overview: 'System Overview', component_architecture: 'Component Architecture', dependency_map: 'Dependency Map', data_flow: 'Data Flow' };
const componentDefinitions = [
  ['order-controller', 'Order controller', 'controller'], ['payment-controller', 'Payment controller', 'controller'], ['webhook-controller', 'Webhook controller', 'controller'],
  ['order-manager', 'Order manager', 'service'], ['payment-processor', 'Payment processor', 'service'], ['fulfillment', 'Fulfillment', 'service'],
  ['order-repository', 'Order repository', 'repository'], ['payment-repository', 'Payment repository', 'repository'], ['order-model', 'Order model', 'model'],
];
const flowDefinitions = [
  ['user-input', 'User input', 'frontend_application'], ['events', 'External events', 'external_service'],
  ['validation', 'Validation', 'service'], ['processing', 'Business processing', 'service'], ['aggregation', 'Data aggregation', 'service'],
  ['user-db', 'User database', 'database'], ['order-db', 'Order database', 'database'], ['payment', 'Payment gateway', 'external_service'], ['notification', 'Notifications', 'external_service'],
];
function fixtureGraph(template) {
  if (template === 'dependency_map') {
    const links = [['web', 'orders'], ['orders', 'auth'], ['orders', 'payments'], ['orders', 'database'], ['orders', 'broker'], ['orders', 'gateway']];
    return { nodes: nodes.filter(node => !['app', 'mobile'].includes(node.id)), edges: links.map(([source_visual_id, target_visual_id], index) => ({ source_visual_id, target_visual_id, members: [{ relationship: { id: `dependency-${index}` }, kind: 'depends_on', status: 'confirmed' }] })), groups: [], compoundGroups: [] };
  }
  if (template === 'system_overview') return { nodes: nodes.filter(node => node.id !== 'app'), edges, groups, compoundGroups: [{ id: 'clients', label: 'Client applications', category: 'application', memberIds: ['web', 'mobile'] }, { id: 'app-boundary', label: 'Application boundary', memberIds: ['auth', 'orders', 'payments'] }] };
  const component = template === 'component_architecture';
  const nextNodes = (component ? componentDefinitions : flowDefinitions).map(([id, name, kind]) => ({ id, name, kind, entity: { id } }));
  const pairs = component
    ? [['order-controller', 'order-manager'], ['payment-controller', 'payment-processor'], ['webhook-controller', 'fulfillment'], ['order-manager', 'order-repository'], ['payment-processor', 'payment-repository'], ['fulfillment', 'order-model']]
    : [['user-input', 'validation', 'produces'], ['events', 'validation', 'produces'], ['validation', 'processing', 'produces'], ['processing', 'aggregation', 'produces'], ['processing', 'user-db', 'persists_to'], ['processing', 'order-db', 'persists_to'], ['aggregation', 'payment', 'produces'], ['aggregation', 'notification', 'produces']];
  const nextEdges = pairs.map(([source_visual_id, target_visual_id, kind = 'calls'], index) => ({ source_visual_id, target_visual_id, members: [{ relationship: { id: `${template}-${index}` }, kind, status: 'confirmed' }] }));
  const compoundGroups = component
    ? [{ id: 'service', label: 'Order service', memberIds: nextNodes.map(item => item.id) }]
    : [{ id: 'sources', label: 'Data sources', category: 'application', memberIds: ['user-input', 'events'] }, { id: 'processing', label: 'Data processing', memberIds: ['validation', 'processing', 'aggregation'] }, { id: 'stores', label: 'Data stores', category: 'persistence', memberIds: ['user-db', 'order-db'] }, { id: 'outputs', label: 'Data outputs', category: 'application', memberIds: ['payment', 'notification'] }];
  return { nodes: nextNodes, edges: nextEdges, groups: [], compoundGroups };
}

function Fixture() {
  const [template, setTemplate] = useState(templates[0]);
  const [selection, setSelection] = useState(null);
  const fixture = useMemo(() => fixtureGraph(template), [template]);
  const spec = useMemo(() => ({ template, nodes: fixture.nodes, edges: fixture.edges, groups: fixture.groups }), [template, fixture]);
  const scope = useMemo(() => ({ members: fixture.nodes, compoundGroups: fixture.compoundGroups }), [fixture]);
  const selectedNode = fixture.nodes.find(node => node.entity.id === selection?.id);
  const outgoing = selectedNode ? fixture.edges.filter(edge => edge.source_visual_id === selectedNode.id) : [];
  return <div className="fixture-shell"><aside className="fixture-sidebar"><strong>◈ &nbsp;StackSense</strong><nav aria-label="Illustrative navigation"><span>⌂ &nbsp; Dashboard</span><span>▣ &nbsp; Projects</span><span>◴ &nbsp; Analysis</span><span>◇ &nbsp; Architecture</span><span className="fixture-active">&nbsp; &nbsp; Diagrams</span><span>⊙ &nbsp; Findings</span><span>▤ &nbsp; Evidence</span><span>▧ &nbsp; Reports</span></nav><small>Illustrative fixture only</small></aside><main className="local-diagram-workspace fixture-main">
    <div className="fixture-breadcrumb">Projects &nbsp; › &nbsp; Example architecture &nbsp; › &nbsp; Diagrams</div>
    <h1>Architecture Diagrams <small>· development fixture</small></h1>
    <nav className="overview-detail-switch" aria-label="Fixture templates">{templates.map(item => <button key={item} aria-pressed={item === template} onClick={() => { setTemplate(item); setSelection(null); }}>{labels[item]}</button>)}</nav>
    <div className="diagram-workspace-grid"><section className="diagram-workspace-main"><header className="diagram-workspace-heading"><div><h2>{labels[template]}</h2><p>Representative architecture · illustrative test data</p></div></header>
      <OverviewCanvas spec={spec} scope={scope} onSelect={setSelection} onSelectGroup={() => {}} onSelectRelationship={setSelection} onShowDetails={() => {}} />
      <footer className="diagram-workspace-footer">{fixture.nodes.length} entities · {fixture.edges.length} illustrative fixture relationships</footer></section>
      <aside className="diagram-workspace-inspector"><div className="diagram-inspector-heading">{selectedNode ? 'Selected Entity' : selection ? 'Selected Relationship' : 'Diagram Inspector'}</div><h3>{selectedNode?.name || (selection?.members ? 'Recorded relationship' : 'Select a diagram element')}</h3>{selectedNode && <><span className="diagram-kind-badge">{selectedNode.kind.replaceAll('_', ' ')}</span><div className="diagram-inspector-section"><strong>Connections ({outgoing.length})</strong>{outgoing.map(edge => <div className="diagram-inspector-connection" key={edge.target_visual_id}>→ {fixture.nodes.find(node => node.id === edge.target_visual_id)?.name}</div>)}</div></>}<div className="diagram-inspector-section"><strong>Source</strong><p>Illustrative fixture only. No repository records are used.</p></div></aside></div>
  </main></div>;
}

if (import.meta.env.DEV) {
  document.body.style.cssText = 'margin:0;background:#09131f;color:#eaf2fc;font-family:Inter,system-ui,sans-serif';
  createRoot(document.getElementById('root')).render(<Fixture />);
}
