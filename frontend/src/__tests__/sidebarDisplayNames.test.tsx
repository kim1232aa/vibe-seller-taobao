/**
 * Workspace sidebar display names: builtin skill slugs and official
 * knowledge file names resolve through i18n (workspace.skillNames /
 * workspace.knowledgeFiles); disk names and IDs stay untouched.
 */
import { describe, it, expect } from 'vitest'
import { render, screen, fireEvent } from '@testing-library/react'
import { I18nextProvider, initReactI18next } from 'react-i18next'
import i18n from 'i18next'
import enTranslation from '../i18n/locales/en/translation.json'
import zhTranslation from '../i18n/locales/zh/translation.json'
import { SkillItem } from '../components/SkillItem'
import { getKnowledgeDisplayName } from '../components/Sidebar'
import type { WsSkill, WsFile } from '../types'

const make = (lng: 'en' | 'zh' = 'zh') => {
  const instance = i18n.createInstance()
  instance.use(initReactI18next).init({
    lng,
    resources: {
      en: { translation: enTranslation },
      zh: { translation: zhTranslation },
    },
    interpolation: { escapeValue: false },
  })
  return instance
}

const skill = (overrides: Partial<WsSkill> = {}): WsSkill => ({
  slug: 'qianniu-shared',
  path: '.claude/skills/qianniu-shared',
  files: [],
  file_count: 0,
  description: '',
  source: 'builtin',
  origin_url: '',
  ...overrides,
})

const file = (name: string, path = `knowledge/project/${name}`): WsFile => ({
  path,
  name,
  size: 0,
})

function renderSkill(inst: ReturnType<typeof make>, s: WsSkill) {
  return render(
    <I18nextProvider i18n={inst}>
      <SkillItem
        skill={s}
        badge={null}
        expanded={false}
        toggleExpanded={() => {}}
        wsSelectedFile={null}
        openWsFile={() => {}}
        deleteWsFile={() => {}}
      />
    </I18nextProvider>,
  )
}

describe('workspace sidebar skill display names', () => {
  it('shows the Chinese name for a mapped builtin skill', () => {
    renderSkill(make('zh'), skill())
    expect(screen.getByText('千牛基础操作')).toBeTruthy()
  })

  it('maps every bundled skills_v2 builtin skill, including the five that were missing', () => {
    const inst = make('zh')
    const cases: Array<[string, string]> = [
      ['qianniu-collect', '千牛商品采集'],
      ['qianniu-detail-studio', '淘宝详情七图工作台'],
      ['qianniu-image-library', '同店图库'],
      ['qianniu-item-manage', '千牛商品管理'],
      ['qianniu-main-image', '千牛素材中心主图补齐'],
    ]
    for (const [slug, zhName] of cases) {
      const { unmount } = renderSkill(inst, skill({ slug }))
      expect(screen.getByText(zhName)).toBeTruthy()
      expect(screen.queryByText(slug)).toBeNull()
      unmount()
    }
  })

  it('covers the whole bundled skills_v2 directory in both locales', () => {
    const slugs = [
      'amazon-ads',
      'amazon-fba-inbound',
      'amazon-image-studio',
      'amazon-invoice',
      'amazon-listing',
      'amazon-reports',
      'amazon-shared',
      'browser-harness',
      'noon-ads',
      'noon-exports',
      'noon-fbn',
      'noon-listing',
      'noon-shared',
      'qianniu-ads',
      'qianniu-buyershow',
      'qianniu-collect',
      'qianniu-detail-studio',
      'qianniu-growth',
      'qianniu-image-library',
      'qianniu-item-manage',
      'qianniu-listing',
      'qianniu-main-image',
      'qianniu-main-image-ops',
      'qianniu-marketing',
      'qianniu-material-center',
      'qianniu-shared',
      'qianniu-store-campaign',
      'qianniu-store-daily',
      'qianniu-store-health',
      'qianniu-store-review',
      'qianniu-store-traffic',
      'qianniu-sycm',
      'qianniu-video-studio',
      'review-collect',
      'save-skill',
    ]
    for (const lng of ['zh', 'en'] as const) {
      const inst = make(lng)
      for (const slug of slugs) {
        expect(inst.t(`workspace.skillNames.${slug}`, { defaultValue: '' }), `${lng} ${slug}`).not.toBe('')
      }
    }
  })

  it('keeps the English slug on screen for custom skills (ids unchanged on disk)', () => {
    renderSkill(make('zh'), skill({ slug: 'my-skill', source: 'custom' }))
    expect(screen.getByText('my-skill')).toBeTruthy()
  })

  it('falls back to the slug for an unmapped builtin instead of a broken key', () => {
    renderSkill(make('zh'), skill({ slug: 'future-skill' }))
    expect(screen.getByText('future-skill')).toBeTruthy()
  })

  it('still shows the raw slug in the title tooltip', () => {
    renderSkill(make('zh'), skill())
    const el = screen.getByText('千牛基础操作')
    expect(el.getAttribute('title')).toBe('qianniu-shared')
  })
})

describe('workspace sidebar knowledge file display names', () => {
  it('maps official knowledge files to Chinese (dotted filenames included)', () => {
    const inst = make('zh')
    const t = inst.t.bind(inst)
    expect(getKnowledgeDisplayName(file('taobao-sites.md'), t)).toBe('淘宝常用网址与规范')
    expect(getKnowledgeDisplayName(file('pdd-sites.md'), t)).toBe('拼多多商家后台与报表指南')
    expect(getKnowledgeDisplayName(file('ziniao-browser.md'), t)).toBe('紫鸟浏览器配置与排错')
    expect(getKnowledgeDisplayName(file('CATALOG.md'), t)).toBe('知识库目录与检索规范')
    expect(getKnowledgeDisplayName(file('README.md'), t)).toBe('知识库总览与使用说明')
  })

  it('covers every bundled knowledge file in both locales', () => {
    const names = [
      'taobao-sites.md',
      'taobao-workbenches.md',
      'pdd-sites.md',
      'amazon-sites.md',
      'noon-sites.md',
      'ziniao-block-page.md',
      'ziniao-browser.md',
      'skill-environment.md',
      'CATALOG.md',
      'README.md',
    ]
    for (const lng of ['zh', 'en'] as const) {
      const inst = make(lng)
      const t = inst.t.bind(inst)
      for (const name of names) {
        expect(getKnowledgeDisplayName(file(name), t), `${lng} ${name}`).not.toBeNull()
      }
    }
  })

  it('returns null for an unmapped local file so the filename is shown as-is', () => {
    const inst = make('zh')
    const t = inst.t.bind(inst)
    expect(getKnowledgeDisplayName(file('my-notes.md'), t)).toBeNull()
  })

  it('renders the Chinese name in the sidebar for project knowledge', () => {
    const inst = make('zh')
    const { container } = render(
      <I18nextProvider i18n={inst}>
        <SkillItem
          skill={skill({ slug: 'qianniu-shared', files: [file('taobao-sites.md')] })}
          badge={null}
          expanded
          toggleExpanded={() => {}}
          wsSelectedFile={null}
          openWsFile={() => {}}
          deleteWsFile={() => {}}
        />
      </I18nextProvider>,
    )
    expect(screen.getByText('千牛基础操作')).toBeTruthy()
    expect(container).toBeTruthy()
    // Skill files are not project knowledge — the raw filename stays.
    expect(screen.getByText('taobao-sites.md')).toBeTruthy()
  })

  it('keeps delete working against the real path, not the display name', () => {
    const inst = make('zh')
    const deleted: string[] = []
    render(
      <I18nextProvider i18n={inst}>
        <SkillItem
          skill={skill({ slug: 'qianniu-shared', files: [file('taobao-sites.md', 'knowledge/project/taobao-sites.md')] })}
          badge={null}
          expanded
          toggleExpanded={() => {}}
          wsSelectedFile={null}
          openWsFile={() => {}}
          deleteWsFile={p => deleted.push(p)}
        />
      </I18nextProvider>,
    )
    const del = screen.getAllByTitle('删除')[0]
    fireEvent.click(del)
    expect(deleted).toEqual(['knowledge/project/taobao-sites.md'])
  })
})
