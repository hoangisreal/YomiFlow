// One page of a volume's open issues with the line each one flags (GET …/issues/page): the inbox
// and the finished volume page load this instead of every line of the book.
import { keepPreviousData, useQuery } from '@tanstack/react-query'
import { api, unwrap, type Schemas } from '../../api/client'

export type IssuePage = Schemas['IssuePage']
export type IssueItem = Schemas['IssueItem']
export type IssueGroup = 'certain' | 'notebook' | 'guess'

export interface IssueFilter {
  code?: string
  group?: IssueGroup
  limit: number
}

export const issuePageKey = (vid: number, f: IssueFilter) =>
  ['volume', vid, 'issues', 'page', f.code ?? '', f.group ?? '', f.limit] as const

export function useIssuePage(vid: number, f: IssueFilter) {
  return useQuery({
    queryKey: issuePageKey(vid, f),
    queryFn: async () =>
      unwrap(
        await (await api()).GET('/api/v1/volumes/{vid}/issues/page', {
          params: { path: { vid }, query: { code: f.code || undefined, group: f.group, limit: f.limit } },
        }),
      ),
    // "Show more" keeps the rows on screen while the longer page loads.
    placeholderData: keepPreviousData,
  })
}

/** The page without one dismissed finding: only that row and its counts change, nothing is
 *  loaded again. A line leaves `segment_ids` only when the page holds every matching finding. */
export function dropIssue(page: IssuePage, id: number): IssuePage {
  const row = page.items.find((i) => i.issue.id === id)
  if (!row) return page
  const gone = row.issue
  const items = page.items.filter((i) => i.issue.id !== id)
  const sameLine = (code?: string) =>
    items.some((i) => i.issue.segment_id === gone.segment_id && (code === undefined || i.issue.code === code))
  const kinds = page.kinds
    .map((k) =>
      k.code !== gone.code
        ? k
        : { ...k, issues: k.issues - 1, lines: gone.segment_id === null || sameLine(k.code) ? k.lines : k.lines - 1 },
    )
    .filter((k) => k.issues > 0)
  const whole = page.items.length === page.total
  const segment_ids =
    whole && gone.segment_id !== null && !sameLine() ? page.segment_ids.filter((s) => s !== gone.segment_id) : page.segment_ids
  return { ...page, total: page.total - 1, resolvable: page.resolvable - (row.resolvable ? 1 : 0), kinds, segment_ids, items }
}
