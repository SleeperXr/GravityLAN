import { defineStore } from 'pinia';
import { computed, ref } from 'vue';
import { api, createScanSocket } from '@/api/client';
import type { Device, DeviceGroup, MacConflictGroup, ScanProgress, Subnet } from '@/types';

/** Scan states that mean the scan is still going (the backend sends 'devices_updated' mid-scan). */
export const SCAN_ACTIVE: ScanProgress['status'][] = ['running', 'discovering', 'identifying', 'devices_updated'];

/** Pause before the scan stream is opened again after it broke; doubles while the server stays away */
const RECONNECT_MIN_MS = 2_000;
const RECONNECT_MAX_MS = 60_000;

/** Inventory shared by the dashboard, the sidebar counts and the editors. */
export const useNetworkStore = defineStore('network', () => {
  const devices = ref<Device[]>([]);
  /** Devices hidden from the dashboard; only the orbit map may show them (`ui.orbit_visibility`) */
  const hiddenDevices = ref<Device[]>([]);
  const groups = ref<DeviceGroup[]>([]);
  const subnets = ref<Subnet[]>([]);
  const macConflicts = ref<MacConflictGroup[]>([]);
  const isLoading = ref(true);
  const loaded = ref(false);
  const error = ref<string | null>(null);
  /** When the inventory last loaded successfully, for the overview's freshness note */
  const lastUpdated = ref<Date | null>(null);
  const scanProgress = ref<ScanProgress | null>(null);
  let scanSocket: WebSocket | null = null;
  let reconnectTimer: ReturnType<typeof setTimeout> | undefined;
  let reconnectDelay = RECONNECT_MIN_MS;
  let inflight: Promise<void> | null = null;

  const totalCount = computed(() => devices.value.length);
  const onlineCount = computed(() => devices.value.filter((d) => d.is_online).length);
  const offlineCount = computed(() => totalCount.value - onlineCount.value);
  const agentCount = computed(() => devices.value.filter((d) => d.has_agent).length);
  const isScanning = computed(() => !!scanProgress.value && SCAN_ACTIVE.includes(scanProgress.value.status));
  const sortedGroups = computed(() => [...groups.value].sort((a, b) => (a.sort_order || 0) - (b.sort_order || 0)));

  /** Devices, groups, subnets and open MAC conflicts. `silent` keeps the current view while reloading. */
  function loadData(silent = false): Promise<void> {
    if (inflight) return inflight;
    if (!silent && !loaded.value) isLoading.value = true;
    inflight = (async () => {
      try {
        const [devs, grps, subs, conflicts] = await Promise.all([
          api.getDevices(true),
          api.getGroups(),
          api.getSubnetsList().catch(() => subnets.value),
          api.getMacConflicts().catch(() => macConflicts.value),
        ]);
        devices.value = devs.filter((d) => !d.is_hidden);
        hiddenDevices.value = devs.filter((d) => d.is_hidden);
        groups.value = grps;
        subnets.value = subs;
        macConflicts.value = Array.isArray(conflicts) ? conflicts : [];
        loaded.value = true;
        lastUpdated.value = new Date();
        error.value = null;
      } catch (err) {
        error.value = err instanceof Error ? err.message : String(err);
      } finally {
        isLoading.value = false;
        inflight = null;
      }
    })();
    return inflight;
  }

  /** Reload only the open MAC conflict groups. */
  async function loadMacConflicts(): Promise<void> {
    try {
      const conflicts = await api.getMacConflicts();
      macConflicts.value = Array.isArray(conflicts) ? conflicts : [];
    } catch {
      // keep previous list on transient failure
    }
  }

  /** First load after sign-in, plus the current scan state. */
  async function fetchInventory(showLoading = true) {
    await loadData(!showLoading);
    api.getScanStatus().then((st) => (scanProgress.value = st)).catch(() => {});
  }

  function patchDevice(id: number, data: Partial<Device>) {
    const all = [...devices.value, ...hiddenDevices.value].map((d) => (d.id === id ? { ...d, ...data } : d));
    devices.value = all.filter((d) => !d.is_hidden);
    hiddenDevices.value = all.filter((d) => d.is_hidden);
  }

  function markScanStarted(subnet: string) {
    scanProgress.value = {
      status: 'running',
      current_subnet: subnet,
      hosts_scanned: 0,
      hosts_total: 0,
      devices_found: 0,
      message: '',
      timestamp: new Date().toISOString(),
    };
  }

  async function stopScan() {
    await api.stopScan().catch(() => {});
    scanProgress.value = await api.getScanStatus().catch(() => scanProgress.value);
  }

  function connectScanStream() {
    if (scanSocket && scanSocket.readyState <= WebSocket.OPEN) return;
    clearTimeout(reconnectTimer);
    const socket = createScanSocket((progress) => {
      scanProgress.value = progress;
      const status = String(progress.status).toLowerCase();
      if (status === 'completed' || status === 'devices_updated') void loadData(true);
    });
    scanSocket = socket;
    socket.onopen = () => (reconnectDelay = RECONNECT_MIN_MS);
    socket.onclose = () => {
      if (scanSocket !== socket) return; // closed on purpose, or already replaced
      scanSocket = null;
      scheduleReconnect();
    };
  }

  /** The stream broke (server restart, sleeping laptop): open it again, with what was missed meanwhile. */
  function scheduleReconnect() {
    clearTimeout(reconnectTimer);
    const timer = setTimeout(async () => {
      let current: ScanProgress;
      try {
        // Asked first: with an expired session this shows the login screen instead of retrying for good
        current = await api.getScanStatus();
      } catch {
        if (reconnectTimer === timer) scheduleReconnect();
        return;
      }
      if (reconnectTimer !== timer) return; // signed out meanwhile, perhaps in again
      scanProgress.value = current;
      connectScanStream();
      void loadData(true);
    }, reconnectDelay);
    reconnectTimer = timer;
    reconnectDelay = Math.min(reconnectDelay * 2, RECONNECT_MAX_MS);
  }

  function disconnectScanStream() {
    clearTimeout(reconnectTimer);
    reconnectTimer = undefined;
    reconnectDelay = RECONNECT_MIN_MS;
    const socket = scanSocket;
    scanSocket = null;
    socket?.close();
  }

  return {
    devices,
    hiddenDevices,
    groups,
    sortedGroups,
    subnets,
    macConflicts,
    isLoading,
    loaded,
    lastUpdated,
    error,
    scanProgress,
    totalCount,
    onlineCount,
    offlineCount,
    agentCount,
    isScanning,
    loadData,
    loadMacConflicts,
    fetchInventory,
    patchDevice,
    markScanStarted,
    stopScan,
    connectScanStream,
    disconnectScanStream,
  };
});
