// Keep the current page usable when the browser disables session storage.
const memory = new Map()
export const tabSession = {
  get(name) {
    try {
      return sessionStorage.getItem(name) ?? memory.get(name)
    } catch {
      return memory.get(name)
    }
  },
  set(name, value) {
    memory.set(name, value)
    try {
      sessionStorage.setItem(name, value)
    } catch {
      // The in-memory value remains available until the tab reloads.
    }
  },
  delete(name) {
    memory.delete(name)
    try {
      sessionStorage.removeItem(name)
    } catch {
      // Storage is unavailable.
    }
  },
}
