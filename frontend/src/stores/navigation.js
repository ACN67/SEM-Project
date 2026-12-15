import { onUnmounted, ref, watchEffect } from 'vue'

const encode = encodeURIComponent
export const jobLink = (jobId) => '#/jobs/' + encode(jobId)
export const reportLink = (reportId, versionId) => '#/reports/' + encode(reportId)
  + (versionId ? '/versions/' + encode(versionId) : '')

const discardQuestion = '放弃本次未保存的章节修改？'
let dirtyEditor = false

export function confirmDiscard() {
  return !dirtyEditor || window.confirm(discardQuestion)
}

export function useDraftGuard(dirty) {
  function beforeUnload(event) {
    event.preventDefault()
    event.returnValue = ''
  }
  watchEffect((onCleanup) => {
    if (!dirty.value) return
    dirtyEditor = true
    window.addEventListener('beforeunload', beforeUnload)
    onCleanup(() => {
      dirtyEditor = false
      window.removeEventListener('beforeunload', beforeUnload)
    })
  }, { flush: 'sync' })
}

export function useRoute() {
  const hash = ref(window.location.hash || '#/')
  let position = history.state?.semPosition ?? 0
  function mark(index) {
    history.replaceState({ ...history.state, semPosition: index }, '')
  }
  mark(position)

  function update() {
    const next = window.location.hash || '#/'
    // Native hash links create an entry without our marker. History traversal restores the marker.
    const target = history.state?.semPosition ?? position + 1
    if (history.state?.semPosition == null) mark(target)
    if (next !== hash.value && !confirmDiscard()) {
      history.go(position - target)
      return
    }
    position = target
    if (next === hash.value) return
    hash.value = next
    window.scrollTo(0, 0)
  }
  // Ask before a link creates a history entry, so cancelling also keeps the Forward stack.
  function followLink(event) {
    if (!dirtyEditor || event.defaultPrevented || event.button !== 0
      || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey) return
    const link = event.target.closest?.('a[href]')
    if (!link || link.hasAttribute('download') || (link.target && link.target !== '_self')) return
    const url = new URL(link.href)
    if (url.origin !== location.origin || url.pathname !== location.pathname || url.search !== location.search
      || !url.hash || url.hash === hash.value) return
    event.preventDefault()
    if (!confirmDiscard()) return
    position += 1
    history.pushState({ semPosition: position }, '', url)
    hash.value = url.hash
    window.scrollTo(0, 0)
  }

  document.addEventListener('click', followLink)
  window.addEventListener('hashchange', update)
  onUnmounted(() => {
    document.removeEventListener('click', followLink)
    window.removeEventListener('hashchange', update)
  })
  return hash
}

export function routeFor(hash) {
  try {
    const parts = hash.slice(1).split('/').slice(1).map(decodeURIComponent)
    if (parts.length === 1 && !parts[0]) return { page: 'home' }
    if (parts.length === 2 && parts[0] === 'admin' && parts[1] === 'kb') return { page: 'admin-kb' }
    if (parts.length === 1 && ['demo', 'reports', 'new'].includes(parts[0])) return { page: parts[0] }
    if (parts.length === 2 && parts[0] === 'jobs' && parts[1]) {
      return { page: 'job', jobId: parts[1] }
    }
    if (parts[0] === 'reports' && parts[1]) {
      if (parts.length === 2) return { page: 'reader', reportId: parts[1] }
      if (parts.length === 4 && parts[2] === 'versions' && parts[3]) {
        return { page: 'reader', reportId: parts[1], versionId: parts[3] }
      }
    }
  } catch {
    return { page: 'missing' }
  }
  return { page: 'missing' }
}
