import { ApiError } from '../api/client.js'

export function createPoll(load, { value, error, active, interval = 3000 }) {
  let controller
  let timer
  let generation = 0

  function stop() {
    generation += 1
    clearTimeout(timer)
    controller?.abort()
  }

  function start() {
    stop()
    const current = generation
    async function tick() {
      controller = new AbortController()
      let again = false
      try {
        const next = await load(controller.signal)
        if (current !== generation) return
        value(next)
        again = active(next)
      } catch (cause) {
        if (current !== generation || cause.name === 'AbortError') return
        error(cause)
        again = !(cause instanceof ApiError) || cause.status >= 500 || cause.status === 429
      }
      if (again && current === generation) timer = setTimeout(tick, interval)
    }
    return tick()
  }

  return { start, stop }
}
