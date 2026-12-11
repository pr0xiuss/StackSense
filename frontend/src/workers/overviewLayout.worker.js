import ELK from 'elkjs/lib/elk.bundled.js';
import { separateNetwork } from './networkSpacing.js';
import { packDisconnected } from './packDisconnected.js';

// A worker per active view allows the caller to cancel obsolete ELK work by
// terminating it when the diagram, scope, or component changes.
self.addEventListener('message', async ({ data }) => {
  try {
    const laidOut = await new ELK().layout(data);
    const result = data.layoutOptions?.['elk.algorithm'] === 'stress' ? separateNetwork(laidOut) : packDisconnected(laidOut);
    self.postMessage({ result });
  } catch {
    self.postMessage({ error: 'layout_failed' });
  }
});
