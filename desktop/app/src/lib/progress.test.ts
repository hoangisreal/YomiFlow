import { afterEach, describe, expect, it } from 'vitest'
import i18n from '../i18n'
import { progressText } from './progress'

// The exact strings the sidecar sends (prescan/phase1.py, translate/engine.py, pipeline.py).
describe('job progress', () => {
  afterEach(() => void i18n.changeLanguage('vi'))

  it('renders the sidecar forms in the app language', async () => {
    await i18n.changeLanguage('en')
    expect(progressText('cảnh 3/10', i18n.t)).toBe('Scene 3 of 10')
    expect(progressText('2/5 Dịch: cảnh 3/10', i18n.t)).toBe('Scene 3 of 10')
    expect(progressText('1/5 Đọc trước: map 4/20', i18n.t)).toBe('Reading chapter 4 of 20')
    expect(progressText('cast list', i18n.t)).toBe('Listing the characters')
    expect(progressText('reduce', i18n.t)).toBe('Putting the notebook together')
    expect(progressText('chờ giờ thấp điểm DeepSeek (~12 phút)', i18n.t)).toBe('Waiting for DeepSeek off-peak hours (~12 min)')
    await i18n.changeLanguage('vi')
    expect(progressText('map 4/20', i18n.t)).toBe('Đang đọc chương 4/20')
  })

  it('shows any other text as sent', () => {
    expect(progressText('4/5 Kiểm tra: something new', i18n.t)).toBe('something new')
    expect(progressText('đang làm', i18n.t)).toBe('đang làm')
  })
})
