// Browser storage is origin-local. Account and workspace are separate tuple fields,
// not concatenated user-provided names, so prefixes cannot match another account.
export function layoutKey(principal: string, id: string) {
  return `studio.layout.1:${JSON.stringify([principal, id])}`
}

const prefix = 'studio.canvas.1:'
export function canvasKey(principal: string, id: string, instance: string | null | undefined, branch: string, scope: string) {
  return prefix + JSON.stringify([principal, id, instance, branch, scope])
}

const trustPrefix = 'studio.view-trust.1:'
export function viewTrustKey(principal: string, id: string, viewId: string) {
  return trustPrefix + JSON.stringify([principal, id, viewId])
}

export function clearStudioSession(principal: string, id?: string) {
  try {
    for (const key of Object.keys(sessionStorage)) {
      if (!key.startsWith(prefix)) continue
      let parts: unknown
      try { parts = JSON.parse(key.slice(prefix.length)) } catch { continue }
      if (Array.isArray(parts) && parts[0] === principal && (id === undefined || parts[1] === id)) {
        sessionStorage.removeItem(key)
      }
    }
    for (const key of Object.keys(localStorage)) {
      if (!key.startsWith(trustPrefix)) continue
      let parts: unknown
      try { parts = JSON.parse(key.slice(trustPrefix.length)) } catch { continue }
      if (Array.isArray(parts) && parts[0] === principal && (id === undefined || parts[1] === id)) {
        localStorage.removeItem(key)
      }
    }
    if (id !== undefined) localStorage.removeItem(layoutKey(principal, id))
  } catch { /* Storage may be disabled by browser policy. */ }
}
