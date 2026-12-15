import { afterEach, describe, expect, it, vi } from 'vitest'
import {
  buildImageUrl,
  createApiClient,
  normalizeCombinedImages,
  normalizeRebuildResult,
  normalizeXhsImages,
} from '@/api/client'
import { parseInlineReport, parseReport } from '@/pages/AssetsPage.vue'

const jsonResponse = (value: unknown) => new Response(JSON.stringify(value), {
  headers: { 'Content-Type': 'application/json' },
})

afterEach(() => {
  vi.unstubAllGlobals()
})

describe('asset image normalization', () => {
  it('uses imglist as the combined source, deduplicates and marks stale files', () => {
    const images = normalizeCombinedImages({
      ok: true,
      files: [
        'combined_游戏.png', 'combined_游戏.png', '../combined_越界.png',
        'xhs_chart_汽车.png', 'combined_A B.png', null,
      ],
      stale: ['combined_游戏.png', '../combined_越界.png'],
    })

    expect(images).toHaveLength(2)
    expect(images.map(image => image.file)).toEqual(expect.arrayContaining(['combined_A B.png', 'combined_游戏.png']))
    expect(images.map(image => image.title)).toEqual(expect.arrayContaining(['A B', '游戏']))
    expect(images.find(image => image.title === 'A B')).toMatchObject({ platform: 'dy', source: 'imglist', stale: false, modifiedAt: null })
    expect(images.find(image => image.title === '游戏')?.stale).toBe(true)
    expect(images.find(image => image.title === 'A B')?.url).toBe('/file/combined_A%20B.png')
  })

  it('accepts only safe XHS state pngs and applies the ten-minute freshness window', () => {
    const images = normalizeXhsImages([
      { f: 'xhs_chart_汽车.png', t: 1000 },
      { f: 'xhs_chart_旧数据.png', t: 999 },
      { f: 'xhs_chart_无时间.png', t: '1600' },
      { f: 'combined_自选.png', t: 1 },
      { f: '../xhs_chart_越界.png', t: 1 },
      'xhs_chart_明星.png',
      null,
    ], 1600)

    expect(images).toHaveLength(4)
    expect(images.find(image => image.title === '汽车')).toMatchObject({ stale: false, modifiedAt: 1000 })
    expect(images.find(image => image.title === '旧数据')?.stale).toBe(true)
    expect(images.find(image => image.title === '无时间')).toMatchObject({ stale: false, modifiedAt: null })
    expect(images.find(image => image.title === '明星')).toMatchObject({ source: 'state', modifiedAt: null })
    expect(images.every(image => image.url.startsWith('/noteapi/png?f='))).toBe(true)
  })

  it('builds encoded local URLs and rejects invalid names', () => {
    expect(buildImageUrl('xhs', 'xhs_chart_汽车.png')).toBe('/noteapi/png?f=xhs_chart_%E6%B1%BD%E8%BD%A6.png')
    expect(buildImageUrl('dy', 'combined_自选.png')).toBe('/file/combined_%E8%87%AA%E9%80%89.png')
    expect(() => buildImageUrl('xhs', 'combined_自选.png')).toThrow('不合法')
    expect(() => buildImageUrl('dy', 'combined_../自选.png')).toThrow('不合法')
    expect(() => buildImageUrl('dy', 'combined_自选.png?x=1')).toThrow('不合法')
  })

  it('normalizes rebuild responses for the requested platform', () => {
    expect(normalizeRebuildResult({
      ok: true,
      pngs: ['combined_游戏.png', 'combined_游戏.png', '../bad.png', 'xhs_chart_汽车.png'],
      msg: '已生成 2 张合成图',
    }, 'dy')).toEqual({ ok: true, pngs: ['combined_游戏.png'], msg: '已生成 2 张合成图' })
    expect(normalizeRebuildResult({ ok: true, pngs: ['xhs_chart_汽车.png'] }, 'xhs'))
      .toEqual({ ok: true, pngs: ['xhs_chart_汽车.png'] })
    expect(normalizeRebuildResult(null, 'dy')).toEqual({ ok: false, pngs: [] })
  })
})

describe('report reader', () => {
  it('parses generated report headings, lists, tables, rules and code as text', () => {
    const blocks = parseReport([
      '# 抖音主题监控', '',
      '- 记录时间：**2026-11-24**',
      '- 口径：`24h`', '',
      '## 增量', '',
      '| 主题 | 新增 |',
      '| :--- | ---: |',
      '| <img src=x onerror=alert(1)> | 12 |', '',
      '---', '',
      '```', '<script>alert(1)</script>', '```',
    ].join('\r\n'))

    expect(blocks).toEqual([
      { type: 'heading', level: 1, text: '抖音主题监控' },
      { type: 'list', items: ['记录时间：**2026-11-24**', '口径：`24h`'] },
      { type: 'heading', level: 2, text: '增量' },
      {
        type: 'table',
        headers: ['主题', '新增'],
        rows: [['<img src=x onerror=alert(1)>', '12']],
        align: ['left', 'right'],
      },
      { type: 'rule' },
      { type: 'code', text: '<script>alert(1)</script>' },
    ])
  })

  it('keeps HTML as text while exposing only bold and inline code semantics', () => {
    expect(parseInlineReport('普通 **重点** 与 *说明*、`代码` <b>原文</b>')).toEqual([
      { type: 'text', text: '普通 ' },
      { type: 'strong', text: '重点' },
      { type: 'text', text: ' 与 ' },
      { type: 'emphasis', text: '说明' },
      { type: 'text', text: '、' },
      { type: 'code', text: '代码' },
      { type: 'text', text: ' <b>原文</b>' },
    ])
    expect(parseInlineReport('')).toEqual([])
  })
})

describe('asset API methods', () => {
  it('reads raw Markdown and uses the exact image and rebuild endpoints', async () => {
    const fetchMock = vi.fn()
      .mockResolvedValueOnce(new Response('# 抖音报表', { headers: { 'Content-Type': 'text/markdown' } }))
      .mockResolvedValueOnce(new Response('# 小红书报表', { headers: { 'Content-Type': 'text/markdown' } }))
      .mockResolvedValueOnce(jsonResponse({ ok: true, files: ['combined_游戏.png'], stale: [] }))
      .mockResolvedValueOnce(jsonResponse({ ok: true, pngs: ['combined_游戏.png'], msg: '完成' }))
      .mockResolvedValueOnce(jsonResponse({ ok: true, pngs: ['xhs_chart_汽车.png'], msg: '完成' }))
      .mockResolvedValueOnce(jsonResponse({ ok: true, pngs: ['xhs_chart_明星.png'] }))
    vi.stubGlobal('fetch', fetchMock)
    const client = createApiClient({ mode: 'local', token: 'must-not-be-sent' })

    await expect(client.loadReport('dy')).resolves.toBe('# 抖音报表')
    await expect(client.loadReport('xhs')).resolves.toBe('# 小红书报表')
    await expect(client.loadImages()).resolves.toMatchObject([{ file: 'combined_游戏.png' }])
    await expect(client.rebuildCharts('dy')).resolves.toMatchObject({ ok: true, pngs: ['combined_游戏.png'] })
    await expect(client.rebuildCharts('xhs', '汽车')).resolves.toMatchObject({ ok: true, pngs: ['xhs_chart_汽车.png'] })
    await expect(client.rebuildCharts('xhs')).resolves.toMatchObject({ ok: true, pngs: ['xhs_chart_明星.png'] })

    expect(fetchMock.mock.calls.map(call => call[0])).toEqual([
      '/file/report.md', '/noteapi/api/report', '/api/imglist',
      '/api/charts', '/noteapi/api/charts', '/noteapi/api/charts',
    ])
    expect(JSON.parse(fetchMock.mock.calls[3][1].body)).toEqual({})
    expect(JSON.parse(fetchMock.mock.calls[4][1].body)).toEqual({ cat: '汽车' })
    expect(JSON.parse(fetchMock.mock.calls[5][1].body)).toEqual({})
    expect(fetchMock.mock.calls[0][1]).toMatchObject({ cache: 'no-store', credentials: 'omit' })
    for (const [, init] of fetchMock.mock.calls) {
      expect(new Headers(init.headers).get('Authorization')).toBeNull()
    }
  })

  it('rejects report, image and rebuild access outside local mode before fetching', async () => {
    const fetchMock = vi.fn()
    vi.stubGlobal('fetch', fetchMock)
    const client = createApiClient({ mode: 'mirror', token: 'secret' })

    await expect(client.loadReport('dy')).rejects.toThrow('只读数据模式')
    await expect(client.loadImages()).rejects.toThrow('只读数据模式')
    await expect(client.rebuildCharts('dy')).rejects.toThrow('只读数据模式')
    expect(fetchMock).not.toHaveBeenCalled()
  })
})
