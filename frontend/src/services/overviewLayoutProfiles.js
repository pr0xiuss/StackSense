// Local preview profiles affect presentation only; they do not change C2 data.
const BASE = {
  'elk.algorithm': 'layered',
  'elk.edgeRouting': 'ORTHOGONAL',
  'elk.spacing.nodeNode': '70',
  'elk.layered.spacing.nodeNodeBetweenLayers': '100',
};

export const OVERVIEW_LAYOUT_PROFILES = Object.freeze({
  system_overview: { ...BASE, 'elk.direction': 'DOWN', 'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX', 'elk.spacing.nodeNode': '56', 'elk.layered.spacing.nodeNodeBetweenLayers': '72' },
  component_architecture: { ...BASE, 'elk.direction': 'DOWN', 'elk.layered.nodePlacement.strategy': 'BRANDES_KOEPF', 'elk.spacing.nodeNode': '64', 'elk.layered.spacing.nodeNodeBetweenLayers': '86' },
  dependency_map: { 'elk.algorithm': 'stress', 'elk.randomSeed': '42', 'elk.stress.desiredEdgeLength': '300', 'elk.spacing.nodeNode': '90' },
  data_flow: { ...BASE, 'elk.direction': 'RIGHT', 'elk.layered.nodePlacement.strategy': 'NETWORK_SIMPLEX', 'elk.layered.spacing.nodeNodeBetweenLayers': '135' },
});

export function overviewLayoutProfile(template) {
  return OVERVIEW_LAYOUT_PROFILES[template] || OVERVIEW_LAYOUT_PROFILES.system_overview;
}
