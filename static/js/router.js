// Query-string routing: ?view=downloads|transcripts|new|settings and ?job=<id>.

export const VIEWS = ['downloads', 'transcripts', 'new', 'settings'];
const JOB_ID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export function isJobId(value) {
  return typeof value === 'string' && JOB_ID.test(value);
}

/** Pure: parse a search string into {view, job}. view is null when unspecified. */
export function parseRoute(search, fallbackView = null) {
  const params = new URLSearchParams(search || '');
  const job = isJobId(params.get('job')) ? params.get('job').toLowerCase() : null;
  let view = params.get('view');
  if (!VIEWS.includes(view)) view = job ? 'transcripts' : (VIEWS.includes(fallbackView) ? fallbackView : null);
  return { view, job: view === 'transcripts' ? job : null };
}

/** Pure: build "?view=…[&job=…]". */
export function buildSearch({ view, job }) {
  const params = new URLSearchParams();
  params.set('view', VIEWS.includes(view) ? view : 'downloads');
  if (job && view === 'transcripts') params.set('job', job);
  return `?${params}`;
}

const listeners = new Set();

export function onRoute(listener) {
  listeners.add(listener);
  return () => listeners.delete(listener);
}

function emit(route, origin) {
  for (const listener of listeners) listener(route, origin);
}

export function currentRoute(fallbackView) {
  return parseRoute(window.location.search, fallbackView);
}

/** Navigate with history.pushState (or replaceState) and notify listeners. */
export function navigate(route, { replace = false } = {}) {
  const search = buildSearch(route);
  if (search !== window.location.search) {
    const method = replace ? 'replaceState' : 'pushState';
    window.history[method]({}, '', `${window.location.pathname}${search}`);
  }
  emit(parseRoute(search), 'navigate');
}

export function startRouter() {
  window.addEventListener('popstate', () => emit(currentRoute('downloads'), 'popstate'));
}
