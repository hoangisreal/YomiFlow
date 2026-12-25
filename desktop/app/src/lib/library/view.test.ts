import { expect, it } from 'vitest'
import { parseView } from './view'

it('reads a stored view and survives a damaged one', () => {
  expect(parseView('{"sort":"name","layout":"list","folded":[3,"x"]}')).toEqual({
    sort: 'name',
    layout: 'list',
    folded: [3],
  })
  const fresh = { sort: 'recent', layout: 'grid', folded: [] }
  for (const raw of [null, '', '{', 'null', '[]', '{"sort":"nope","layout":1,"folded":2}']) {
    expect(parseView(raw)).toEqual(fresh)
  }
})
