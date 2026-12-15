import { afterEach, describe, expect, it } from 'vitest'
import { createApp, h, nextTick, ref, type App } from 'vue'
import ModalDialog from '@/components/ModalDialog.vue'

let mounted: App | null = null

afterEach(() => {
  mounted?.unmount()
  mounted = null
  document.body.innerHTML = ''
  document.body.classList.remove('modal-open')
})

describe('弹窗页面滚动锁', () => {
  it('只在弹窗打开时锁定页面，并在关闭或卸载后恢复滚动', async () => {
    const open = ref(false)
    const host = document.createElement('div')
    document.body.append(host)
    mounted = createApp({
      render: () => h(ModalDialog, { open: open.value, title: '测试弹窗' }, {
        default: () => h('p', '弹窗内容'),
      }),
    })
    mounted.mount(host)
    await nextTick()

    expect(document.body.querySelector('.modal-backdrop')).toBeNull()
    expect(document.body.classList.contains('modal-open')).toBe(false)

    open.value = true
    await nextTick()
    expect(document.body.querySelector('.modal-backdrop')).not.toBeNull()
    expect(document.body.classList.contains('modal-open')).toBe(true)

    open.value = false
    await nextTick()
    expect(document.body.querySelector('.modal-backdrop')).toBeNull()
    expect(document.body.classList.contains('modal-open')).toBe(false)

    open.value = true
    await nextTick()
    mounted.unmount()
    mounted = null
    expect(document.body.classList.contains('modal-open')).toBe(false)
  })
})
