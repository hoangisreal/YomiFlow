import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../../i18n'
import { issueText } from './issueText'

const NOTEBOOK = 'sổ tay có thể sai, xem cặp này ở trang Sổ tay'
// What the core's qa/ stores (tests/contract/test_issue_text.py checks that every message it can
// write has a form), and the same finding in English.
const SAMPLES: [string, string][] = [
  ['Chưa có bản dịch (sẽ giữ tiếng Anh khi xuất).', 'Not translated yet (the export keeps the original).'],
  [
    'Chưa có bản dịch (sẽ giữ tiếng Anh khi xuất). Lần thử cuối: HTTP 503',
    'Not translated yet (the export keeps the original). Last try: HTTP 503',
  ],
  [
    'Bản dịch thiếu nội dung: thiếu một lời thoại của đoạn gốc',
    'Text missing from the translation: a spoken line of the original is gone',
  ],
  ['Còn sót tiếng Anh: the, and', 'English left over: the, and'],
  ['Tỷ lệ độ dài VI/EN = 3.10 bất thường', 'Unusual length: the translation is 3.10 times the original'],
  ['Dấu ngoặc kép lệch cặp: 1 mở, 0 đóng', 'Quote marks do not pair up: 1 opening, 0 closing'],
  ['Thiếu thuật ngữ đã chốt: guild hall → hội quán', 'Confirmed term missing: guild hall → hội quán'],
  ['rin→ken: dùng “chị” nhưng bảng xưng hô là tớ/cậu', 'rin→ken: says “chị” but the address table has tớ/cậu'],
  [
    `Cặp xưng hô rin→ken: Biên tập muốn dùng “anh, em” ở 4 đoạn nhưng sổ tay ghi tớ/cậu — ${NOTEBOOK}`,
    'Pair rin→ken: the editing pass wanted “anh, em” in 4 lines but the notebook has tớ/cậu. The notebook may be wrong: see this pair on the Notebook page',
  ],
  [
    `Cặp xưng hô rin→ken: bản dịch chủ ý dùng tôi/cậu trong hầu hết lời thoại nhưng sổ tay ghi tao/mày — ${NOTEBOOK}`,
    'Pair rin→ken: the translation uses tôi/cậu on purpose in most of their lines but the notebook has tao/mày. The notebook may be wrong: see this pair on the Notebook page',
  ],
  ['3#1 rin>ken cố ý dùng tôi/cậu', '3#1 rin>ken uses tôi/cậu on purpose'],
  [
    `Cặp xưng hô rin→ken bị dịch khác sổ tay ở 5 đoạn — ${NOTEBOOK}`,
    'Pair rin→ken is translated differently from the notebook in 5 lines. The notebook may be wrong: see this pair on the Notebook page',
  ],
]

describe('issueText', () => {
  afterEach(async () => {
    await i18n.changeLanguage('vi')
  })

  it.each(SAMPLES)('%s', async (stored, english) => {
    await i18n.changeLanguage('en')
    expect(issueText(stored, i18n.t)).toBe(english)
    await i18n.changeLanguage('vi')
    expect(issueText(stored, i18n.t)).toBe(stored)
  })

  it('words why a line has no translation', async () => {
    await i18n.changeLanguage('en')
    const stored = 'Chưa có bản dịch (sẽ giữ tiếng Anh khi xuất). Lần thử cuối: '
    expect(issueText(`${stored}thiếu đoạn này`, i18n.t)).toMatch(/Last try: the model skipped this line$/)
    expect(issueText(`${stored}unknown placeholder t1`, i18n.t)).toMatch(/Last try: the original has no tag t1$/)
  })

  it("words the validator's own tag problems in the app's language", async () => {
    const stored = 'Thẻ định dạng sai: missing t1, t2; </t3> closes the wrong placeholder'
    await i18n.changeLanguage('vi')
    expect(issueText(stored, i18n.t)).toBe('Thẻ định dạng sai: thiếu t1, t2; </t3> đóng sai thẻ')
    await i18n.changeLanguage('en')
    expect(issueText(stored, i18n.t)).toBe('Broken formatting tags: missing t1, t2; </t3> closes the wrong tag')
  })

  it('shows a message it does not know as stored', async () => {
    await i18n.changeLanguage('en')
    expect(issueText('Một lời nhắn mới', i18n.t)).toBe('Một lời nhắn mới')
  })
})
