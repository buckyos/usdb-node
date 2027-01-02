export type Service = 'bitcoin' | 'balance_history' | 'usdb_indexer' | 'usdb_chain'
export type Phase = 'ready' | 'waiting' | 'syncing' | 'starting' | 'stopped' | 'failed' | 'unknown'
export type NodeState =
  | 'unconfigured'
  | 'activation_required'
  | 'not_running'
  | 'stopped'
  | 'starting'
  | 'syncing'
  | 'awaiting_peers'
  | 'ready'
  | 'degraded'
  | 'blocked'
  | 'unknown'
export type Member =
  | 'FIRST_NODE'
  | 'CONNECTED'
  | 'SEED_REQUIRED'
  | 'WAITING_FOR_PEERS'
  | 'SYNCING'
  | 'UNKNOWN'
export type Mining =
  | 'ACTIVE'
  | 'DISABLED'
  | 'WARMING_UP'
  | 'SWITCHING'
  | 'FAILED'
  | 'BLOCKED'
  | 'WAITING'
  | 'UNKNOWN'

type Probe = {
  duration_ms: number
  outcome: 'ok' | 'not_ready' | 'timeout' | 'failed'
  method?: string
  method_ms?: number
}

export type ActivityReport = {
  source: 'monitor' | 'inline' | 'cli'
  timeout_phase?: 'lifecycle' | 'progress' | 'monitor' | 'budget' | 'bitcoin'
  duration_ms: number
  lifecycle_ms: number
  monitor_ms?: number
  lifecycle_probe?: Probe
  progress_probe?: Probe
  startup?: string
  startup_percent?: number
  startup_secs?: number
  snapshot?: string
  snapshot_progress?: { current: number; target: number; unit: 'bytes' | 'utxos' }
  bootstrap?: string
  imported?: number
  background?: { height: number; target: number }
  processes: Partial<Record<Service, {
    state: 'running' | 'created' | 'restarting' | 'exited' | 'dead' | 'paused' | 'removing'
    health?: 'starting' | 'healthy' | 'unhealthy'
    uptime_secs?: number
    restarts?: number
  }>>
}

export type JournalReason = 'JOURNAL_UNSUPPORTED' | 'JOURNAL_PERMISSION' | 'JOURNAL_TIMEOUT'
  | 'JOURNAL_MISSING' | 'JOURNAL_INCOMPLETE' | 'JOURNAL_OUTPUT_LIMIT' | 'JOURNAL_UNAVAILABLE'
export type DiskError = 'io_error' | 'ata_link_error' | 'filesystem_error' | 'filesystem_read_only'
export type DiskObservation =
  | { status: 'available'; at_ms: number; counts: Partial<Record<DiskError, number>>; truncated: boolean }
  | { status: 'unavailable'; at_ms: number; reason: JournalReason }
  | { status: 'inactive' | 'stale' }

export interface Snapshot {
  disk?: DiskObservation
  activity?: ActivityReport
  recovery?: {
    reason: 'RESOURCE_REBUDGET_REQUIRED' | 'RESOURCE_TRANSITION_PENDING' |
      'RESOURCE_CAPACITY_INSUFFICIENT' | 'RESOURCE_PLAN_INVALID' | 'RESOURCE_INVENTORY_UNAVAILABLE'
    action: 'stop_then_up' | 'up' | 'review'
    recorded_bytes: number
    current_bytes: number
    active_services?: string[]
    controller: 'active' | 'inactive' | 'failed' | 'activating' | 'deactivating' | 'unknown'
  }
  diagnostic?:
    | 'RESOURCE_INVALID'
    | 'RESOURCE_UNAVAILABLE'
    | 'BITCOIN_RPC_TIMEOUT'
    | 'BITCOIN_PROBE_TIMEOUT'
    | 'BITCOIN_UNAVAILABLE'
    | 'COLLECTION_TIMEOUT'
  node_id: string
  schema_version: string
  kit_release: string
  observed_at_ms: number
  served_at_ms: number
  scopes: string[]
  state: NodeState
  membership: Member
  incident: 'clear' | 'DEEP_REORG_HALTED' | 'DATA_READ_ONLY' | 'unknown'
  txindex?:
    | { state: 'READY' | 'INDEXING'; index_height: number; core_height: number }
    | { state: 'DISABLED' | 'WAITING' | 'BLOCKED_CONFIG' | 'UNAVAILABLE' }
  bitcoin_history: 'validated' | 'validating' | 'unknown'
  components: Record<
    Service,
    { state: Phase; current: number | null; target: number | null; consensus_ready: boolean | null }
  >
  mining?: { state: Mining; work_available: boolean | null }
  network: {
    bundle: string
    chain_id: number
    network_id: number
    bitcoin_network: string
    genesis_hash: string
    activation_registry_id: string
  }
}

export class RequestError extends Error {
  constructor(public code: string, public id?: string) {
    super(code)
  }
}

const key = 'usdbnode.proof'
export const hasProof = () => !!sessionStorage.getItem(key)
export const forget = () => sessionStorage.removeItem(key)

export async function request<T>(path: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers()
  if (path.endsWith('/snapshot')) {
    headers.set('X-USDBNode-Accept-Snapshot', 'usdbnode.snapshot.v2')
    headers.set('X-USDBNode-Accept-Activity', 'usdbnode.snapshot.v3')
    headers.set('X-USDBNode-Accept-Recovery', 'usdbnode.snapshot.v4')
    headers.set('X-USDBNode-Accept-Txindex', 'usdbnode.snapshot.v6')
    headers.set('X-USDBNode-Accept-Disk', 'usdbnode.snapshot.v5')
  }
  if (init.body) headers.set('Content-Type', 'application/json')
  const proof = sessionStorage.getItem(key)
  if (proof) headers.set('X-USDBNode-Proof', proof)
  const response = await fetch('/api/v1/' + path, {
    cache: 'no-store',
    credentials: 'same-origin',
    redirect: 'error',
    signal: AbortSignal.timeout(6000),
    ...init,
    headers,
  })
  if (!response.ok) {
    const error = await response.json().catch(() => ({}))
    throw new RequestError(error.code || 'HTTP_ERROR', error.request_id)
  }
  return response.status === 204 ? (undefined as T) : await response.json()
}

export async function login(ticket: string) {
  const result = await request<{ proof: string }>('login', {
    method: 'POST',
    body: JSON.stringify({ ticket }),
  })
  sessionStorage.setItem(key, result.proof)
}

export async function logout() {
  try {
    await request('logout', { method: 'POST' })
  } finally {
    forget()
  }
}

export async function observe(signal: AbortSignal) {
  const response = await request<Snapshot>('connections/local/snapshot', {
    signal: AbortSignal.any([signal, AbortSignal.timeout(6000)]),
  })
  if (!['usdbnode.snapshot.v1', 'usdbnode.snapshot.v2', 'usdbnode.snapshot.v3', 'usdbnode.snapshot.v4', 'usdbnode.snapshot.v5', 'usdbnode.snapshot.v6'].includes(response.schema_version))
    throw new RequestError('UNSUPPORTED_VERSION')
  if (
    response.served_at_ms < response.observed_at_ms ||
    response.served_at_ms - response.observed_at_ms > 120_000
  )
    throw new RequestError('OBSERVATION_STALE')
  return response
}
