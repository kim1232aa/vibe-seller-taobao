export const SCAN_POLL_MS = 1500

let connected = false
const listeners = new Set<(jobId?: string) => void>()

export function isScanSseConnected() {
  return connected
}

export function setScanSseConnected(value: boolean) {
  if (connected === value) return
  connected = value
  for (const notify of listeners) notify()
}

export function publishScanProgress(jobId: string) {
  for (const notify of listeners) notify(jobId)
}

export function watchScanProgress(jobId: string, signal: AbortSignal) {
  let pending = false
  let wake: (() => void) | undefined
  const notify = (changedJob?: string) => {
    if (changedJob && changedJob !== jobId) return
    pending = true
    wake?.()
  }
  const stop = () => {
    listeners.delete(notify)
    wake?.()
  }
  listeners.add(notify)
  signal.addEventListener('abort', stop, { once: true })

  return {
    stop: () => {
      signal.removeEventListener('abort', stop)
      stop()
    },
    wait: async () => {
      if (!pending && !signal.aborted) {
        await new Promise<void>(resolve => {
          const timer = connected ? undefined : setTimeout(() => wake?.(), SCAN_POLL_MS)
          wake = () => {
            clearTimeout(timer)
            wake = undefined
            resolve()
          }
        })
      }
      pending = false
    },
  }
}
