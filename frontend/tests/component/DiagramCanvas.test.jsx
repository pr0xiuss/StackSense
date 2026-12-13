import React from 'react';
import { render, act, waitFor, fireEvent } from '@testing-library/react';
import { describe,it,expect,vi } from 'vitest';
import { diagramFixture } from '../diagramFixtures.js';
import { DiagramCanvas, DiagramNode, DiagramEdge, DiagramGroup } from '../../src/components/diagrams/DiagramCanvas.jsx';
const control=vi.hoisted(()=>({init:null,nodes:null,edges:null,camera:{fitView:vi.fn(),setCenter:vi.fn()}}));
vi.mock('@xyflow/react',()=>({ReactFlowProvider:({children})=>children,ReactFlow:({onInit,nodes,edges})=>{control.init=onInit;control.nodes=nodes;control.edges=edges;return <div/>},Controls:()=>null,Handle:()=>null,Position:{Top:'top',Bottom:'bottom'},useReactFlow:()=>control.camera}));
describe('camera initialization and selection',()=>{
  it('reuses routes and prepared node data when selection changes',()=>{
    const value=diagramFixture(),state={base_generation_id:value.descriptor.reference.generation_id,base_digest:value.spec.semantic_digest,collapsed_groups:[],selected_ref:null};
    const props={spec:value.spec,layout:value.layout,viewState:state,onSelect:vi.fn(),onFocus:vi.fn(),onToggleGroup:vi.fn()};
    const {rerender}=render(<DiagramCanvas {...props}/>);
    const data=new Map(control.nodes.map(node=>[node.id,node.data])),edges=control.edges;
    rerender(<DiagramCanvas {...props} viewState={{...state,selected_ref:value.spec.nodes[0].entity}}/>);
    expect(control.edges).toBe(edges);
    control.nodes.forEach(node=>expect(node.data).toBe(data.get(node.id)));
    expect(control.nodes.filter(node=>node.selected).map(node=>node.id)).toEqual([value.spec.nodes[0].id]);
  });
  it('keeps fixed node controls pointer-interactive and stops pane selection clearing',()=>{
    const value=diagramFixture(),item=value.spec.nodes[0],onSelect=vi.fn(),pane=vi.fn();
    const {getByRole}=render(<div onClick={pane}><DiagramNode data={{item,box:{width:240000,height:80000},labels:[],glyphs:new Map(),onSelect}}/></div>);
    const node=getByRole('button');
    expect(node.querySelector('.ss-diagram-icon path')).toBeTruthy();
    expect(getComputedStyle(node).pointerEvents).toBe('auto');
    fireEvent.click(node);
    expect(onSelect).toHaveBeenCalledWith(item.entity);
    expect(pane).not.toHaveBeenCalled();
  });
  it('exposes canonical members for a presentation group',()=>{
    const onSelectGroup=vi.fn(),item={id:'dg:group',label:'Controllers · 2',membership_count:2};
    const {getByRole}=render(<DiagramGroup data={{item,box:{width:240000,height:80000},labels:[],glyphs:new Map(),collapsed:false,onSelectGroup}}/>);
    fireEvent.click(getByRole('button',{name:'Inspect 2 members in Controllers · 2'}));
    expect(onSelectGroup).toHaveBeenCalledWith(item);
  });
  it('does not offer member disclosure without a canonical membership reader',()=>{
    const item={id:'dg:group',label:'Controllers · 2',membership_count:2};
    const {queryByRole}=render(<DiagramGroup data={{item,box:{width:240000,height:80000},labels:[],glyphs:new Map(),collapsed:false}}/>);
    expect(queryByRole('button',{name:/Inspect 2 members/})).not.toBeInTheDocument();
  });
  it('selects the actual relationship without clearing pane selection',()=>{
    const value=diagramFixture(),item=value.spec.edges[0],route=value.layout.routes.find(row=>row.edge_id===item.id),onSelectRelationship=vi.fn(),pane=vi.fn();
    const {getByLabelText}=render(<svg onClick={pane}><DiagramEdge id={item.id} data={{item,route,labels:[],glyphs:new Map(),onSelectRelationship}}/></svg>);
    fireEvent.click(getByLabelText(item.label));
    expect(onSelectRelationship).toHaveBeenCalledWith(item);
    expect(pane).not.toHaveBeenCalled();
  });
  it('renders both directed routes and arrowheads in a three-node chain',()=>{
    const select=vi.fn();
    const routes=[
      {id:'first',start:{x:0,y:0},end:{x:0,y:100000}},
      {id:'second',start:{x:0,y:100000},end:{x:100000,y:100000}},
    ];
    const {container}=render(<svg>{routes.map(route=><DiagramEdge key={route.id} id={route.id} data={{item:{id:route.id,label:route.id},route:{sections:[{start:route.start,bends:[],end:route.end}]},labels:[],glyphs:new Map(),onSelectRelationship:select}}/>)}</svg>);
    const directed=container.querySelectorAll('path[marker-end]');
    expect(directed).toHaveLength(2);
    expect([...directed].map(path=>path.getAttribute('d'))).toEqual(['M 0 0 L 0 100','M 0 100 L 100 100']);
    expect(container.querySelectorAll('marker')).toHaveLength(2);
    expect([...directed].map(path=>path.getAttribute('marker-end'))).toEqual(['url(#arrow-first)','url(#arrow-second)']);
  });
  it('suppresses a late initial fit after the user has selected; explicit focus is one-shot',async()=>{
    const value=diagramFixture(),node=value.spec.nodes[0];
    const state={base_generation_id:value.descriptor.reference.generation_id,base_digest:value.spec.semantic_digest,collapsed_groups:[],selected_ref:node.entity};
    const props={spec:value.spec,layout:value.layout,viewState:state,onSelect:vi.fn(),onFocus:vi.fn(),onToggleGroup:vi.fn()};
    const {rerender}=render(<DiagramCanvas {...props}/>);
    act(()=>control.init());
    expect(control.camera.fitView).not.toHaveBeenCalled();
    const request={id:node.id,sequence:1};
    rerender(<DiagramCanvas {...props} viewState={{...state,focus_visual_id:request}}/>);
    await waitFor(()=>expect(control.camera.setCenter).toHaveBeenCalledTimes(1));
    rerender(<DiagramCanvas {...props} viewState={{...state,selected_ref:null,focus_visual_id:request}}/>);
    expect(control.camera.setCenter).toHaveBeenCalledTimes(1);
    expect(control.camera.fitView).not.toHaveBeenCalled();
  });
});
