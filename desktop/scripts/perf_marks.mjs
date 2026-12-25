// Reads WebKit's marks (style, layout, painting, compositing …) out of a sysprof capture, for
// `perf_app.mjs --profile`. `sysprof-cat` prints them too, but takes minutes for one run.
//
// The format (sysprof-capture-types.h): a file header, then frames of any kind, each with its length.
const FILE_HEADER = 256
const FRAME = { length: 0, pid: 4, time: 8, type: 16 }
const MARK = { type: 10, duration: 24, group: 32, name: 56, end: 96 }
const PAGE = 'WebKit (Web)' // marks of the process that draws the page
const WHOLE = 'LayerTreeHostRenderingUpdate' // one frame on the page's thread
const MS = 1e6

const text = (buffer, from, to) => {
  const end = buffer.indexOf(0, from)
  return buffer.toString('utf8', from, end === -1 || end > to ? to : end)
}

export function pageMarks(capture) {
  const marks = []
  for (let at = FILE_HEADER; at + 24 <= capture.length; ) {
    const length = capture.readUInt16LE(at + FRAME.length)
    if (length < 24) break // a frame that was never finished
    if (capture[at + FRAME.type] === MARK.type && text(capture, at + MARK.group, at + MARK.name) === PAGE) {
      const start = Number(capture.readBigInt64LE(at + FRAME.time))
      const duration = Number(capture.readBigInt64LE(at + MARK.duration))
      marks.push({ name: text(capture, at + MARK.name, at + MARK.end), start, end: start + duration })
    }
    at += length
  }
  return marks
}

function sum(marks) {
  const all = new Map()
  for (const { name, start, end } of marks) {
    const one = all.get(name) ?? { name, ms: 0, count: 0, longest: 0 }
    one.ms += (end - start) / MS
    one.count += 1
    one.longest = Math.max(one.longest, (end - start) / MS)
    all.set(name, one)
  }
  return [...all.values()].sort((a, b) => b.ms - a.ms)
}

/** For each step the costliest marks, and what its longest frame was made of. Marks nest, so their
 * times do not add up. */
export function breakdown(capture, steps, top = 12) {
  const marks = pageMarks(capture)
  if (!marks.length) return 'no marks from WebKit: is this WebKitGTK built with sysprof?'
  const lines = []
  for (const { name, from, to } of steps) {
    const during = marks.filter((m) => m.start >= from && m.start < to)
    lines.push(`== ${name}, ${((to - from) / 1e9).toFixed(1)} s`)
    for (const m of sum(during).slice(0, top)) {
      lines.push(`${m.ms.toFixed(0).padStart(7)} ms  ${String(m.count).padStart(5)} ×  longest ${m.longest.toFixed(0).padStart(4)}  ${m.name}`)
    }
    const whole = during.filter((m) => m.name === WHOLE).sort((a, b) => b.end - b.start - (a.end - a.start))[0]
    if (!whole) continue
    const within = sum(during.filter((m) => m !== whole && m.start >= whole.start && m.end <= whole.end)).slice(0, 8)
    const parts = within.map((m) => `${m.name} ${m.ms.toFixed(0)} (${m.count})`).join(', ')
    lines.push(`  longest frame ${((whole.end - whole.start) / MS).toFixed(0)} ms: ${parts}`)
  }
  return lines.join('\n')
}
