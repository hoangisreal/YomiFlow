import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../../i18n'
import { progressText } from './progress'

// The exact strings the sidecar sends (prescan/phase1.py, translate/run_base.py, pipeline.py,
// services.RetryNotice).
describe('job progress', () => {
  afterEach(() => void i18n.changeLanguage('vi'))

  it('renders the sidecar forms in the app language', async () => {
    await i18n.changeLanguage('en')
    expect(progressText('cảnh 3/10', i18n.t)).toBe('Scene 3 of 10')
    expect(progressText('2/5 Dịch: cảnh 3/10', i18n.t)).toBe('Scene 3 of 10')
    expect(progressText('1/5 Đọc trước: map 4/20', i18n.t)).toBe('Reading chapter 4 of 20')
    expect(progressText('2/6 Dịch: dịch riêng câu lỗi 1/3', i18n.t)).toBe('Retrying failed line 1 of 3')
    expect(progressText('cast list', i18n.t)).toBe('Listing the characters')
    expect(progressText('học 2/5', i18n.t)).toBe('Learning from the translation, batch 2 of 5')
    expect(progressText('reduce', i18n.t)).toBe('Putting the notebook together')
    expect(progressText('chờ giờ thấp điểm DeepSeek (~12 phút)', i18n.t)).toBe('Waiting for DeepSeek off-peak hours (~12 min)')
    await i18n.changeLanguage('vi')
    expect(progressText('map 4/20', i18n.t)).toBe('Đang đọc chương 4/20')
  })

  it('says a step started and a waiting retry, in both languages', async () => {
    // services.RetryNotice and pipeline.py: the line must change at once when the network is
    // down, not sit on "bắt đầu" through the whole backoff (trial report 2026-12-18).
    await i18n.changeLanguage('en')
    expect(progressText('1/5 Đọc trước: bắt đầu', i18n.t)).toBe('Starting…')
    expect(progressText('5/5 Xuất: xong', i18n.t)).toBe('Done')
    expect(progressText('1/5 Đọc trước: mất kết nối tới model, thử lại lần 2/3', i18n.t)).toBe(
      "Can't reach the model, trying again (attempt 2/3)…",
    )
    expect(progressText('model bận, thử lại lần 4/6', i18n.t)).toBe(
      'The model is busy or slow, trying again (attempt 4/6)…',
    )
    await i18n.changeLanguage('vi')
    expect(progressText('1/5 Đọc trước: bắt đầu', i18n.t)).toBe('Đang bắt đầu…')
    expect(progressText('2/5 Dịch: mất kết nối tới model, thử lại lần 2/3', i18n.t)).toBe(
      'Không kết nối được tới model, đang thử lại (lần 2/3)…',
    )
    expect(progressText('model bận, thử lại lần 4/6', i18n.t)).toBe(
      'Model bận hoặc trả lời chậm, đang thử lại (lần 4/6)…',
    )
  })

  it('names a later step that has said nothing yet', async () => {
    // "Starting…" at 97 % read as if the run had begun again (trial 2026-12-22).
    await i18n.changeLanguage('en')
    expect(progressText('5/5 Soát lỗi: bắt đầu', i18n.t)).toBe('Working on “Check issues”…')
    expect(progressText('4/5 Biên tập lại: bắt đầu', i18n.t)).toBe('Working on “Edit wording”…')
    expect(progressText('2/3 Dịch: bắt đầu', i18n.t)).toBe('Working on “Translate”…')
    expect(progressText('5/5 Soát lỗi: tổng duyệt AI', i18n.t)).toBe('AI review in progress…')
    expect(progressText('5/5 Soát lỗi: tự xử lý cảnh báo QA', i18n.t)).toBe('Resolving QA warnings automatically…')
    expect(progressText('5/5 Soát lỗi: dịch lại dòng còn lỗi QA', i18n.t)).toBe('Retranslating lines that still fail QA…')
    expect(progressText('5/5 Soát lỗi: rà nhất quán toàn tập', i18n.t)).toBe(
      'Checking consistency across the volume…',
    )
    expect(progressText('5/5 Soát lỗi: chấm điểm chất lượng', i18n.t)).toBe('Scoring quality…')
    await i18n.changeLanguage('vi')
    expect(progressText('3/5 Soát xưng hô: bắt đầu', i18n.t)).toBe('Đang làm bước “Soát xưng hô”…')
    expect(progressText('5/5 Soát lỗi: tự xử lý cảnh báo QA', i18n.t)).toBe('Đang tự xử lý cảnh báo QA…')
    expect(progressText('5/5 Soát lỗi: dịch lại dòng còn lỗi QA', i18n.t)).toBe('Đang dịch lại các đoạn còn lỗi QA…')
  })

  it('names the nested AI review sub-progress', async () => {
    await i18n.changeLanguage('en')
    expect(progressText('5/5 Soát lỗi: biên tập độc lập', i18n.t)).toBe('Independent re-edit in progress…')
    expect(progressText('5/5 Soát lỗi: biên tập: cảnh 2/5', i18n.t)).toBe('Re-edit: Scene 2 of 5')
    expect(progressText('5/5 Soát lỗi: tự sửa: lượt 1/2: cảnh 2/5', i18n.t)).toBe(
      'Auto-fix: Round 1/2: scene 2 of 5',
    )
    expect(progressText('5/5 Soát lỗi: tự sửa: chấm chương 1/4', i18n.t)).toBe(
      'Auto-fix: Scoring chapter 1 of 4',
    )
    expect(progressText('5/5 Soát lỗi: chấm chương 1/4', i18n.t)).toBe('Scoring chapter 1 of 4')
    expect(progressText('đọc soát phần 2/9', i18n.t)).toBe('Reading part 2 of 9')
    expect(progressText('đọc soát cả tập', i18n.t)).toBe('Reading the whole volume…')
  })

  it('shows any other text as sent', () => {
    expect(progressText('4/5 Kiểm tra: something new', i18n.t)).toBe('something new')
    expect(progressText('đang làm', i18n.t)).toBe('đang làm')
  })
})

it('distinguishes network and quota waits and shows the local retry time', async () => {
  await i18n.changeLanguage('en')
  const time = new Date(1900000000000).toLocaleTimeString()
  expect(progressText('chờ mạng · thử lại @1900000000', i18n.t)).toBe(`Waiting for network · Retrying at ${time}`)
  expect(progressText('chờ hạn mức · thử lại @1900000000', i18n.t)).toBe(`Waiting for quota · Retrying at ${time}`)
  await i18n.changeLanguage('vi')
})
