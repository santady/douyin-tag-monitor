export interface ExportLegendItem {
  name: string
  color: string
  dashed?: boolean
}

interface SvgPngOptions {
  title?: string
  legend?: ExportLegendItem[]
  width?: number
  /** 导出图不画峰值/里程碑标注（页面上的标注只给人看，不进图片） */
  hideAnnotations?: boolean
}

function safeFilename(value: string): string {
  return value.replace(/[\\/:*?"<>|\u0000-\u001f]/g, '-').trim() || 'trend'
}

/** Render the accessible SVG chart to a self-contained PNG without external assets. */
export async function downloadSvgAsPng(
  source: SVGSVGElement,
  filename: string,
  options: SvgPngOptions = {},
): Promise<boolean> {
  if (!source.viewBox.baseVal.width || !source.viewBox.baseVal.height) return false
  const clone = source.cloneNode(true) as SVGSVGElement
  // 双保险：无论调用方的渲染状态如何，导出前都把标注节点从副本里摘掉
  if (options.hideAnnotations) clone.querySelectorAll('.annotations').forEach(node => node.remove())
  const svgNs = 'http://www.w3.org/2000/svg'
  const baseHeight = source.viewBox.baseVal.height
  const titleHeight = options.title ? 42 : 0
  // 图例直接画在绘图区左上角（用户 2026-12-12 定），不再向下扩展画布
  // 画布按真实内容边界裁切：手机端线尾标签按 18px 排版，右侧留白很宽，固定取 viewBox 宽会把 24 点挤到左边。
  // 只量文字元素（线尾标签 / 坐标轴文字），不量背景矩形，否则永远量到整张画布。
  let contentWidth = source.viewBox.baseVal.width
  try {
    let right = 0
    const measure = (node: Element) => {
      try {
        const box = (node as SVGGraphicsElement).getBBox()
        right = Math.max(right, box.x + box.width)
      } catch {
        // 单个元素无布局时跳过
      }
    }
    source.querySelectorAll('.axis-labels text, .axis-labels .axis-name').forEach(measure)
    // 线尾直标也要算进右边界，否则导出图会把标签切掉
    source.querySelectorAll('.series-tag').forEach(measure)
    if (right > 0) contentWidth = Math.max(320, right + 10)
  } catch {
    // 无布局信息时退回 viewBox 尺寸
  }
  const contentHeight = baseHeight
  const exportHeight = Math.round(contentHeight + titleHeight)
  const exportWidth = Math.round(contentWidth)
  clone.setAttribute('xmlns', svgNs)
  clone.setAttribute('viewBox', `0 0 ${exportWidth} ${exportHeight}`)
  clone.setAttribute('width', String(exportWidth))
  clone.setAttribute('height', String(exportHeight))
  clone.removeAttribute('tabindex')
  clone.removeAttribute('aria-describedby')

  const style = document.createElementNS(svgNs, 'style')
  // 导出字号跟随屏幕但封顶 12px：手机屏幕用 14px 排版，导出图按 12px 画才不会显得字太大
  const tagFontPx = (() => {
    const element = source.querySelector('.series-tag')
    if (!element) return 12
    const size = Number.parseFloat(getComputedStyle(element).fontSize)
    return Number.isFinite(size) && size > 0 ? Math.min(10, size) : 10
  })()
  style.textContent = `
    :root { --trend-surface:#ffffff; --trend-ink:#173330; --trend-muted:#77847d; --trend-grid:#ddded2; --trend-amber:#d79a43; --trend-coral:#cf6b58; --trend-teal:#2f8378; --trend-gold:#aa7430; }
    text { font-family: "Noto Sans SC UI", "Microsoft YaHei UI", "Microsoft YaHei", sans-serif; }
    .grid line { stroke:#ddded2; stroke-width:1; stroke-dasharray:3 6; opacity:.75; }
    .axis-labels { fill:#77847d; font-size:11px; }
    .axis-labels .axis-name { fill:#173330; font-size:11px; font-weight:600; }
    .series { opacity:.9; }
    .series-line { stroke-width:2.5; stroke-linecap:round; stroke-linejoin:round; }
    /* 线尾标签用曲线自己的颜色（用户 2026-12-12 定）：颜色来自元素的 inline style，fill 要跟着 currentColor 走；
       标签不带白色描边底（用户同日要求背景透明），靠排版避让保证不压线 */
    .series-tag { fill:currentColor; font-size:${tagFontPx}px; font-weight:700; }
    .series-point { stroke:#ffffff; stroke-width:1.5; }
    .series-bar { opacity:.88; }
    .crosshair-line { stroke:#173330; stroke-width:1; stroke-dasharray:4 4; opacity:.55; }
    .crosshair-line.horizontal { opacity:.25; }
    .crosshair circle { stroke:#ffffff; stroke-width:2; }
    .short-state rect { fill:#f7ead2; }
    .short-state text { fill:#89591d; font-size:11px; }
    .empty-state text { fill:#173330; font-size:15px; font-weight:600; }
    .empty-state .empty-hint { fill:#77847d; font-size:12px; font-weight:400; }
  `
  clone.insertBefore(style, clone.firstChild)
  const background = document.createElementNS(svgNs, 'rect')
  background.setAttribute('width', String(exportWidth))
  background.setAttribute('height', String(exportHeight))
  background.setAttribute('fill', '#ffffff')
  clone.insertBefore(background, style.nextSibling)

  if (options.title) {
    const group = document.createElementNS(svgNs, 'g')
    group.setAttribute('transform', 'translate(0 30)')
    const title = document.createElementNS(svgNs, 'text')
    title.setAttribute('x', String(Math.round(exportWidth / 2)))
    title.setAttribute('y', '0')
    title.setAttribute('text-anchor', 'middle')
    title.setAttribute('fill', '#173330')
    title.setAttribute('font-size', '18')
    title.setAttribute('font-weight', '700')
    title.textContent = options.title.slice(0, 80)
    group.appendChild(title)
    clone.appendChild(group)
  }

  if (options.legend?.length) {
    const group = document.createElementNS(svgNs, 'g')
    const rowHeight = 24
    // 上下层叠（用户 2026-12-12 定）：一条线一行，不再左右并排，横向不再铺开
    const legendX = 88
    const legendY = options.title ? 58 : 20
    const measure = (value: string) =>
      Array.from(value).reduce((sum, ch) => sum + (/[\u4e00-\u9fa5]/.test(ch) ? 12 : 6.9), 0)
    const rows = options.legend.map(item => ({
      item,
      name: `${item.name.slice(0, 25)}${item.name.length > 25 ? '…' : ''}`,
    }))
    const nameWidth = Math.max(...rows.map(row => measure(row.name)))
    // 半透明底：图例叠在网格线/曲线之上，不垫底会糊在一起看不清
    const plate = document.createElementNS(svgNs, 'rect')
    plate.setAttribute('x', String(legendX - 10))
    plate.setAttribute('y', String(legendY - 15))
    plate.setAttribute(
      'width',
      String(Math.min(exportWidth - legendX - 6, 32 + nameWidth + 16)),
    )
    plate.setAttribute('height', String(rows.length * rowHeight + 6))
    plate.setAttribute('rx', '6')
    plate.setAttribute('fill', '#ffffff')
    plate.setAttribute('fill-opacity', '0.92')
    group.appendChild(plate)
    rows.forEach((row, index) => {
      const itemGroup = document.createElementNS(svgNs, 'g')
      itemGroup.setAttribute('transform', `translate(${legendX} ${legendY + index * rowHeight})`)
      const sample = document.createElementNS(svgNs, 'line')
      sample.setAttribute('x1', '0')
      sample.setAttribute('x2', '24')
      sample.setAttribute('y1', '0')
      sample.setAttribute('y2', '0')
      sample.setAttribute('stroke', row.item.color)
      sample.setAttribute('stroke-width', '2.5')
      if (row.item.dashed) sample.setAttribute('stroke-dasharray', '7 6')
      const label = document.createElementNS(svgNs, 'text')
      label.setAttribute('x', '32')
      label.setAttribute('y', '4')
      label.setAttribute('fill', '#173330')
      label.setAttribute('font-size', '12')
      label.textContent = row.name
      itemGroup.append(sample, label)
      group.appendChild(itemGroup)
    })
    clone.appendChild(group)
  }

  const serialized = new XMLSerializer().serializeToString(clone)
  const blob = new Blob([serialized], { type: 'image/svg+xml;charset=utf-8' })
  const objectUrl = URL.createObjectURL(blob)
  try {
    const image = new Image()
    image.src = objectUrl
    await image.decode()
    const width = options.width || 1600
    const canvas = document.createElement('canvas')
    canvas.width = width
    canvas.height = Math.round(width * exportHeight / exportWidth)
    const context = canvas.getContext('2d')
    if (!context) return false
    context.fillStyle = '#ffffff'
    context.fillRect(0, 0, canvas.width, canvas.height)
    context.drawImage(image, 0, 0, canvas.width, canvas.height)
    const png = await new Promise<Blob | null>(resolve => canvas.toBlob(resolve, 'image/png'))
    if (!png) return false
    const pngUrl = URL.createObjectURL(png)
    try {
      const link = document.createElement('a')
      link.href = pngUrl
      link.download = `${safeFilename(filename)}.png`
      link.click()
    } finally {
      setTimeout(() => URL.revokeObjectURL(pngUrl), 1000)
    }
    return true
  } catch {
    return false
  } finally {
    URL.revokeObjectURL(objectUrl)
  }
}
