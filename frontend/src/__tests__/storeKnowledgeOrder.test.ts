import { expect, it } from 'vitest'
import { orderStoreReferences as sort } from '../lib/storeMarkets'

it('puts platform-specific guides ahead of shared and other stores’ guides without hiding files', () => {
  const files = ['amazon-sites.md', 'skill-environment.md', 'noon-sites.md', 'taobao-sites.md', 'pdd-sites.md']
  expect(sort(files, x => x, ['pdd'])).toEqual(['pdd-sites.md', 'skill-environment.md', 'amazon-sites.md', 'noon-sites.md', 'taobao-sites.md'])
  expect(sort(files, x => x, ['amazon'])[0]).toBe('amazon-sites.md')
  expect(sort(files, x => x, []).slice(0, 2)).toEqual(['taobao-sites.md', 'pdd-sites.md'])
  expect(files[0]).toBe('amazon-sites.md')
})

it('recognizes Qianniu playbooks as belonging to both Taobao and Tmall shops', () => {
  expect(sort(['amazon-ads', 'browser-harness', 'qianniu-growth'], x => x, ['tmall'])).toEqual(['qianniu-growth', 'browser-harness', 'amazon-ads'])
})
