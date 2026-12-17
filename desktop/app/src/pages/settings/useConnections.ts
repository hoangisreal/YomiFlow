import { useQuery } from '@tanstack/react-query'
import { api, unwrap } from '../../api/client'

// Display order of the catalog groups (llm/catalog.py), shared by the list and the pickers.
export const GROUPS = ['official', 'gateway', 'custom', 'local', 'plan'] as const

export function useConnections() {
  return useQuery({
    queryKey: ['connections'],
    queryFn: async () => unwrap(await (await api()).GET('/api/v1/connections')),
  })
}
