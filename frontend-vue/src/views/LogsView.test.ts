import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { flushPromises, mount } from '@vue/test-utils';
import { createPinia } from 'pinia';
import { createMemoryHistory, createRouter } from 'vue-router';
import LogsView from './LogsView.vue';
import { api } from '@/api/client';

vi.mock('@/composables/usePageTour', () => ({ usePageTour: () => {} }));

/** A stand-in for the log stream: the test pushes messages through `onmessage`. */
class FakeSocket {
  static last: FakeSocket | null = null;
  onopen: (() => void) | null = null;
  onclose: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  constructor(public url: string) {
    FakeSocket.last = this;
  }
  close() {}
  send(msg: object) {
    this.onmessage?.({ data: JSON.stringify(msg) });
  }
}

const line = (seq: number) => ({ seq, line: `2026-11-15T08:45:${String(seq % 60).padStart(2, '0')}.000Z [INFO] [-] app.x: line ${seq}` });
const range = (from: number, to: number) => Array.from({ length: to - from + 1 }, (_, i) => line(from + i));

async function mountLogs() {
  const router = createRouter({ history: createMemoryHistory(), routes: [{ path: '/logs', component: LogsView }] });
  await router.push('/logs');
  await router.isReady();
  const wrapper = mount(LogsView, { global: { plugins: [router, createPinia()] } });
  await flushPromises();
  return wrapper;
}

/** The messages are shown once per frame */
async function nextFrame() {
  await vi.advanceTimersByTimeAsync(20);
  await flushPromises();
}

const shown = (wrapper: Awaited<ReturnType<typeof mountLogs>>) => wrapper.findAll('[role="log"] > div.grid').map((row) => row.text().match(/line (\d+)/)?.[1]);

describe('LogsView', () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.stubGlobal('WebSocket', FakeSocket);
    // The test runs the frame-based batching on timers
    vi.stubGlobal('requestAnimationFrame', (fn: () => void) => window.setTimeout(fn, 16));
    vi.stubGlobal('cancelAnimationFrame', (id: number) => window.clearTimeout(id));
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
    vi.restoreAllMocks();
  });

  it('opens with the newest lines at once, newest on top, and adds new ones on top', async () => {
    // Regression: the history came line by line and the view re-rendered for each, building up for many seconds
    const wrapper = await mountLogs();
    FakeSocket.last!.send({ history: range(1, 200), more: false });
    await nextFrame();
    expect(shown(wrapper)).toHaveLength(200);
    expect(shown(wrapper).slice(0, 2)).toEqual(['200', '199']);

    FakeSocket.last!.send(line(201));
    FakeSocket.last!.send(line(200)); // already there: not twice
    await nextFrame();
    expect(shown(wrapper).slice(0, 2)).toEqual(['201', '200']);
    expect(shown(wrapper)).toHaveLength(201);
    expect(wrapper.text()).toContain('The server keeps nothing older.');
  });

  it('loads older lines below the oldest on demand', async () => {
    const older = vi.spyOn(api, 'getLogHistory').mockResolvedValue({ lines: range(81, 100), more: false });
    const wrapper = await mountLogs();
    FakeSocket.last!.send({ history: range(101, 300), more: true });
    await nextFrame();

    const button = wrapper.findAll('button').find((b) => b.text().includes('Load older lines'));
    expect(button).toBeDefined();
    await button!.trigger('click');
    await flushPromises();
    expect(older).toHaveBeenCalledWith(101);
    expect(shown(wrapper)).toHaveLength(220);
    expect(shown(wrapper).at(-1)).toBe('81');
    expect(wrapper.findAll('button').some((b) => b.text().includes('Load older lines'))).toBe(false);
  });

  it('keeps older lines read on demand when the next live line comes in', async () => {
    vi.spyOn(api, 'getLogHistory').mockResolvedValue({ lines: range(1, 100), more: false, stream: 's1' });
    const wrapper = await mountLogs();
    FakeSocket.last!.send({ history: range(101, 600), more: true, stream: 's1' });
    await nextFrame();
    await wrapper.findAll('button').find((b) => b.text().includes('Load older lines'))!.trigger('click');
    await flushPromises();
    FakeSocket.last!.send(line(601));
    await nextFrame();
    expect(shown(wrapper)).toHaveLength(601);
    expect(shown(wrapper).at(-1)).toBe('1');
  });

  it('starts over when the backend restarted, whose numbers mean other lines', async () => {
    const wrapper = await mountLogs();
    FakeSocket.last!.send({ history: range(1, 50), more: false, stream: 'old' });
    await nextFrame();
    FakeSocket.last!.send({ history: [{ seq: 1, line: '2026-11-15T09:00:00.000Z [INFO] [-] app.x: line 999' }], more: false, stream: 'new' });
    await nextFrame();
    expect(shown(wrapper)).toEqual(['999']);
  });

  it('does not bring back lines cleared while older ones were loading', async () => {
    let answer: (page: { lines: { seq: number; line: string }[]; more: boolean }) => void = () => {};
    vi.spyOn(api, 'getLogHistory').mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const wrapper = await mountLogs();
    FakeSocket.last!.send({ history: range(101, 300), more: true, stream: 's1' });
    await nextFrame();
    await wrapper.findAll('button').find((b) => b.text().includes('Load older lines'))!.trigger('click');
    await wrapper.find('button[aria-label="Clear"]').trigger('click');
    answer({ lines: range(81, 100), more: true });
    await flushPromises();
    expect(shown(wrapper)).toEqual([]);
  });
});
