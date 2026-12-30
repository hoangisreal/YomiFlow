import { useQuery, useQueryClient } from '@tanstack/react-query'
import { api, unwrap, type Schemas } from '../../api/client'

type Conn = Schemas['ConnectionView']

// Display order of the catalog groups (llm/catalog.py), shared by the list and the pickers.
export const GROUPS = ['official', 'gateway', 'custom', 'local', 'plan'] as const

export function useConnections() {
  return useQuery({
    queryKey: ['connections'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/connections')),
  })
}

/** Which store keeps the keys, and whether it can take one now. */
export function useSecretStore() {
  return useQuery({
    queryKey: ['secrets'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/secrets')),
  })
}

// Which connections can list their models: OpenAI-compatible endpoints (GET /models), codex's
// local catalog and ACP agents (the models a session offers). All free, so the list loads on its own.
export function canList(conn: Conn | undefined): boolean {
  if (!conn || conn.status !== 'ready') return false
  if (conn.kind === 'acp_agent' || conn.kind === 'plan_cli') return true
  return Boolean(conn.base_url) && (conn.kind === 'api_key' || conn.kind === 'local')
}

/** The models a connection offers, or why it refused (a wrong key…). One request per provider
 * however many places show it; kept for 10 minutes, or until its key changes. */
export function useModelList(conn: Conn | undefined, enabled = true) {
  const id = conn?.id ?? ''
  return useQuery({
    queryKey: ['models', id],
    enabled: enabled && canList(conn),
    staleTime: 10 * 60_000,
    retry: false,
    queryFn: async () =>
      unwrap(await (await api()).GET('/api/v1/connections/{conn_id}/models', { params: { path: { conn_id: id } } })),
  })
}

/** When this page last changed the connection's key (0: not since it opened): what the old key
 * was told before then no longer says anything. */
export function useKeyChangedAt(id: string): number {
  return useQuery({ queryKey: ['key-changed', id], queryFn: () => 0, initialData: 0, staleTime: Infinity }).data
}

/** Call once a key was saved or removed: asks the provider again and dates older answers. */
export function useKeyChanged(id: string): () => void {
  const qc = useQueryClient()
  return () => {
    qc.setQueryData(['key-changed', id], Date.now())
    void qc.invalidateQueries({ queryKey: ['connections'] })
    void qc.invalidateQueries({ queryKey: ['models', id] })
  }
}
