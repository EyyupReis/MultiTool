// Scheduler status service: polls GET /api/scheduler (2 s while downloads run or a power
// action is pending, slower otherwise) and emits 'scheduler' with the latest status.

import { get, post } from './api.js';
import { isActive } from './logic/downloads.js';
import { emit, on, state } from './state.js';

export const sched = { status: null, available: true };

let timer = null;
let inFlight = false;

function nextDelay() {
  if (!sched.available) return 30000;
  if (sched.status?.pending_action) return 2000;
  if ((state.downloads || []).some(isActive)) return 2000;
  return 10000;
}

export async function refreshScheduler() {
  if (inFlight) return sched.status;
  inFlight = true;
  try {
    sched.status = await get('/api/scheduler');
    sched.available = true;
  } catch (error) {
    // 404 = older backend: keep quiet and check again rarely.
    if (error.status === 404) sched.available = false;
    sched.status = null;
  } finally {
    inFlight = false;
  }
  emit('scheduler', sched.status);
  return sched.status;
}

function loop(delay) {
  clearTimeout(timer);
  timer = setTimeout(async () => {
    await refreshScheduler();
    loop(nextDelay() * (document.hidden && !sched.status?.pending_action ? 3 : 1));
  }, delay);
}

export function startSchedulerPolling() {
  loop(0);
  // Downloads becoming active should switch to fast polling right away.
  let wasActive = false;
  on('downloads', list => {
    const active = (list || []).some(isActive);
    if (active && !wasActive) loop(300);
    wasActive = active;
  });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) loop(100); });
}

export async function cancelPendingAction() {
  await post('/api/scheduler/cancel-action');
  return refreshScheduler();
}

export async function setQueueRunning(running) {
  const result = await post(`/api/downloads/${running ? 'start-queue' : 'stop-queue'}`);
  refreshScheduler();
  return result;
}
