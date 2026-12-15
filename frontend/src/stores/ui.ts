import { defineStore } from 'pinia'
import { ref } from 'vue'

export interface ToastMessage {
  id: number
  text: string
  tone: 'info' | 'success' | 'error'
}
export interface ConfirmOptions {
  title: string
  message: string
  confirmText?: string
  cancelText?: string
  danger?: boolean
}

export const useUiStore = defineStore('ui', () => {
  const toasts = ref<ToastMessage[]>([])
  const confirmation = ref<(ConfirmOptions & { visible: boolean }) | null>(null)
  let resolveConfirmation: ((value: boolean) => void) | null = null
  let sequence = 0

  function notify(text: string, tone: ToastMessage['tone'] = 'info'): void {
    const id = ++sequence
    toasts.value.push({ id, text, tone })
    if (toasts.value.length > 4) toasts.value.shift()
    window.setTimeout(() => dismiss(id), tone === 'error' ? 7000 : 3800)
  }

  function dismiss(id: number): void {
    toasts.value = toasts.value.filter(item => item.id !== id)
  }

  function confirm(options: ConfirmOptions): Promise<boolean> {
    resolveConfirmation?.(false)
    return new Promise(resolve => {
      resolveConfirmation = resolve
      confirmation.value = { ...options, visible: true }
    })
  }

  function answer(value: boolean): void {
    confirmation.value = null
    resolveConfirmation?.(value)
    resolveConfirmation = null
  }

  return { toasts, confirmation, notify, dismiss, confirm, answer }
})
